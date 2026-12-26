"""Route authenticated native endpoints to the correct committee and member."""

import hmac
import json
import re
import secrets
import threading

from pydantic import Field

from . import adapters, binding, groups, history, native, rules, seats
from .authority import OWNER, require_chair
from .config import Label
from .contracts import Command, DecideLink, Key
from .core import ADMIN, Team
from .errors import Rejected, require
from .notification import claim_permit
from .store import digest, encode


class Create(Command):
    name: Label
    endpoints: dict[Key, Label] | None = None
    auto: bool = True
    workspace: str | None = Field(default=None, max_length=2048)
    prefer_direct: bool = True


class Change(Command):
    version: int = Field(ge=1)


class Rename(Change):
    name: Label


class SetWorkspace(Change):
    workspace: str | None = Field(max_length=2048)


class Archive(Change):
    archived: bool


class Confirm(Change):
    confirm: Key


class Decision(DecideLink):
    remind: bool = False
    name: Label | None = None


ACTIONS = {
    **rules.ACTIONS,
    **seats.ACTIONS,
    "create_line": Create,
    "rename_line": Rename,
    "set_workspace": SetWorkspace,
    "archive_line": Archive,
    "end_line": Confirm,
    "delete_line": Confirm,
    "decide_link": Decision,
}


def current(db):
    slot = dict(db.execute("SELECT * FROM line_slot").fetchone())
    seats = db.execute(
        """SELECT id,adapter,binding_id,code_hash,control FROM members
           WHERE binding_id IS NOT NULL OR code_hash IS NOT NULL OR control<>'team'"""
    ).fetchall()
    count, last = db.execute("SELECT count(*),max(sent_at) FROM messages").fetchone()
    pending = db.execute("SELECT count(*) FROM message_approvals WHERE state='pending'").fetchone()[0]
    tasks = db.execute("SELECT count(*) FROM tasks").fetchone()[0]
    used = bool(
        slot["name"]
        or seats
        or count
        or tasks
        or db.execute("SELECT 1 FROM timeline LIMIT 1").fetchone()
        or db.execute("SELECT 1 FROM seat_terms LIMIT 1").fetchone()
    )
    return {
        "id": slot["id"],
        "version": slot["version"],
        "join_revision": slot["join_revision"],
        "name": slot["name"] or "连线 · " + history.stamp(slot["created"]),
        "created": slot["created"],
        "last": last or slot["created"],
        "ended": None,
        "archived": False,
        "message_count": count,
        "pending_approvals": pending,
        "task_count": tasks,
        "source": "line",
        "bound": [s["id"] for s in seats if s["binding_id"]],
        "linked": [
            s[0]
            for s in db.execute(
                "SELECT agent_id FROM native_links JOIN members m ON m.id=agent_id WHERE NOT m.link_paused"
            )
        ],
        "bound_groups": sorted({s["adapter"] for s in seats if s["binding_id"]}),
        "connected_groups": [
            r[0]
            for r in db.execute(
                """SELECT DISTINCT m.adapter FROM native_links n
                   JOIN members m ON n.agent_id=m.id WHERE NOT m.link_paused ORDER BY m.adapter"""
            )
        ],
        "empty": not used,
        "detached": bool(slot["detached"]),
        "vacant": [r[0] for r in db.execute("SELECT member FROM seat_terms WHERE status='vacant'")],
        "workspace": slot["workspace"],
        "prefer_direct": bool(slot["prefer_direct"]),
    }


def histories(db):
    for row in db.execute("SELECT " + history.SUMMARY + " FROM line_history"):
        yield {
            **dict(row),
            "archived": bool(row["archived"]),
            "last": row["ended"],
            "bound": [],
            "linked": [],
            "bound_groups": [],
            "connected_groups": [],
            "empty": False,
        }


def content(db, line_id):
    row = db.execute("SELECT record FROM line_history WHERE id=?", (line_id,)).fetchone()
    require(row, "line", "这条连线不存在或已删除", 404)
    return json.loads(row[0])


class Lines:
    """The launcher holds the project lock. Only this directory can assign seats.

    One normal Team database per simultaneously active committee. The primary store
    owns browser access and the shared invitation inbox. Finished records stay
    in the same store, outside the live domain. No user text becomes a path.
    """

    def __init__(self, primary):
        self.primary = primary
        self.service_id = primary.service_id
        self.settings = primary.settings
        self.clock = primary.clock
        path = primary.store.path
        self.folder = path.with_name(path.name + ".lines")
        self.lock = threading.RLock()
        self.library = primary.library
        if self.library:
            self.teams = self.library.load()
            self._check_owners()
            return
        self.teams = (primary,)
        history.migrate(primary)
        if self.folder.exists():
            self._safe_folder()
            for file in sorted(self.folder.iterdir()):
                if re.fullmatch(r"[0-9a-f]{24}\.sqlite3", file.name):
                    require(not file.is_symlink() and file.is_file(), "line", "连线数据文件异常")
                    self._add(file)
        self._check_owners()

    def _safe_folder(self):
        require(
            not self.folder.is_symlink()
            and self.folder.resolve() == self.folder.parent.resolve() / self.folder.name,
            "line",
            "连线目录异常",
        )

    def _add(self, file):
        secret = hmac.digest(self.primary._secret, ("slot/" + file.stem).encode(), "sha256")
        team = Team(file, self.settings, clock=self.clock, secret=secret)
        team.service_id = self.service_id
        self.teams = (*self.teams, team)
        return team

    def _check_owners(self):
        # Refuse ambiguous routes on restart, including temporarily disconnected seats.
        for team in self.teams:
            with team.store.transaction(write=False) as db:
                rows = db.execute("""SELECT n.*,m.adapter FROM native_links n JOIN members m
                                     ON m.id=n.agent_id""").fetchall()
            for row in rows:
                target = native.open_target(team, row, row["adapter"])
                self._available(team, target)

    def _indexed(self):
        entries = {}
        for team in self.teams:
            with team.store.transaction(write=False) as db:
                for line in (current(db), *histories(db)):
                    require(line["id"] not in entries, "line", "连线编号冲突")
                    entries[line["id"]] = (team, line)
        if self.library:
            entries.update(self.library.retired)
        return entries

    def _new(self, entries):
        for team, line in entries.values():
            if line["empty"]:
                return team, line
        if self.library:
            team = self.library.create()
            self.teams = (*self.teams, team)
            with team.store.transaction(write=False) as db:
                return team, current(db)
        self._safe_folder()
        self.folder.mkdir(exist_ok=True)
        file = self.folder / (secrets.token_hex(12) + ".sqlite3")
        file.touch(exist_ok=False)
        team = self._add(file)
        with team.store.transaction(write=False) as db:
            return team, current(db)

    def _lookup(self, entries, line_id):
        if line_id is None:
            return next(iter(entries.values()))
        require(isinstance(line_id, str) and line_id in entries, "line", "这条连线不存在或已删除", 404)
        return entries[line_id]

    def state(self, line_id=None, *, waiting=None):
        with self.lock:
            entries = self._indexed()
            lines = [entry for _, entry in entries.values() if not entry["empty"]]
            lines.sort(
                key=lambda entry: (entry["archived"], entry["ended"] is not None, -entry["last"])
            )
            if line_id == "auto":
                line_id = next((entry["id"] for entry in lines if not entry["archived"]), None)
            team, line = self._lookup(entries, line_id)
            if line["ended"] is None:
                view = team.state()
                if self.library and not line["empty"]:
                    with team.store.transaction(write=False) as db:
                        view["rules"] = rules.summary(db)
            else:
                with team.store.transaction(write=False) as db:
                    view = {
                        **content(db, line["id"]),
                        "id": self.settings.project_id,
                        "title": self.settings.title,
                        "now": self.clock(),
                        "service_id": self.service_id,
                        "revision": line["version"],
                        "paused": False,
                        "limits": {},
                    }
                published = view.pop("rules_history", [])
                if published:
                    view["rules"] = {
                        "version": published[-1]["version"],
                        "published_at": published[-1]["published_at"],
                        "received": {},
                    }
            # Show pending proposals from the global inbox, not another conversation's data.
            with self.primary.store.transaction(write=False) as db:
                proposals = native.proposals(self.primary, db, self.clock(), waiting)
                view["seat_applications"] = seats.applications(db, line["id"])
            return {**view, "lines": lines, "line": line, "link_requests": proposals}

    def document(self, line_id, selection=None):
        with self.lock:
            team, line = self._lookup(self._indexed(), line_id)
            require(self.library and not line["empty"], "line", "请选择本机连线。")
            with team.store.transaction(write=False) as db:
                if line["ended"] is not None:
                    return {
                        **rules.view(content(db, line_id).get("rules_history", []), selection),
                        "read_only": True,
                    }
                archive = rules.versions(db)
                result = rules.view(archive, selection)
                try:
                    text, etag = rules.draft(self.library.layout.line_dir(line_id))
                except (OSError, Rejected):
                    return {
                        **result,
                        "read_only": True,
                        "file_error": "文件不可读取，请检查 UTF-8 编码、字数和文件路径。已发布版本仍然有效。",
                    }
                return {**result, "read_only": False, "draft": text, "draft_hash": etag}

    def export(self, line_id):
        with self.lock:
            team, line = self._lookup(self._indexed(), line_id)
            require(not line["empty"], "line", "尚未创建连线")
            with team.store.transaction(write=False) as db:
                record = history.capture(team, db) if line["ended"] is None else content(db, line_id)
            with self.primary.store.transaction(write=False) as db:
                applications = seats.applications(db, line_id)
            return {
                "seat_applications": applications,
                "format": "committee.line.v1",
                "project_id": self.settings.project_id,
                "line": {k: v for k, v in line.items() if k != "workspace"},
                "exported": self.clock(),
                **record,
            }

    def revision(self):
        total = sum(team.store.revision() for team in self.teams)
        return f"{self.primary.store.revision()}-{total}" if self.library else total

    def maintain(self):
        if self.library:
            self.primary.maintain()
        for team in self.teams:
            team.maintain()

    def claim(self, data, proof):
        team, _ = self._find("binding_id", data.get("binding_id"))
        return claim_permit(team, data, proof)

    def _find(self, field, value):
        # Field names come only from internal call sites. The destination Team
        # authenticates again inside the actual operation (including long polls).
        found = None
        if isinstance(value, str):
            for team in self.teams:
                key = native.fingerprint(team, value) if field == "target_hash" else value
                with team.store.transaction(write=False) as db:
                    rows = db.execute(
                        f"SELECT line_slot.id FROM line_slot,members WHERE members.{field}=?", (key,)
                    ).fetchmany(2)
                if rows:
                    require(len(rows) == 1 and found is None, "duplicate", "原聊天已被重复绑定")
                    found = team, rows[0][0]
        return found or (self.primary, None)

    def _available(self, team, address):
        owner, line_id = self._find("target_hash", address)
        require(not line_id or owner is team, "duplicate", "原聊天已在另一条连线中，请先解绑原连线")

    def _named(self, name, address, owner, replacing, adding, member_id):
        """Snapshot eligible seats, without disclosing names or membership to the applicant."""
        template, target = address
        adapter = next(m.adapter for m in self.settings.members if m.agent_id == template)
        agent = member_id or template
        candidates = {}
        needs_member = False
        for team in self.teams:
            if owner and team is not owner:
                continue
            with team.store.transaction(write=False) as db:
                line = current(db)
                if line["empty"] or line["detached"] or line["name"] != name:
                    continue
                if adding:
                    # Additions do not contend with other concurrent additions.
                    # Renaming, ending or changing the workspace invalidates them.
                    candidates[line["id"]] = {"version": line["join_revision"]}
                    continue
                if owner:
                    [(resolved, _)] = native.resolve_existing(team, db, [address])
                    if member_id and resolved != member_id:
                        continue
                    agent = resolved
                elif not member_id and self._multiple(db, adapter):
                    needs_member = True
                    continue
                actor = db.execute(
                    "SELECT * FROM members WHERE id=? AND adapter=?", (agent, adapter)
                ).fetchone()
                if not actor or owner and actor["target_hash"] != native.fingerprint(team, target):
                    continue
                if replacing:
                    if not actor["target_hash"] or owner:
                        continue
                elif actor["binding_id"] and not owner:
                    continue
                candidates[line["id"]] = {
                    "version": line["version"],
                    **{k: actor[k] for k in ("generation", "epoch", "binding_id")},
                }
                if owner:
                    link = native.link_for(db, agent)
                    if link and link["target_hash"] == native.fingerprint(team, target):
                        return [{"agent_id": agent}], True
        require(not owner or candidates, "linked", "当前聊天已占用其他连线，请先在控制台核对")
        return [
            {
                "agent_id": agent,
                "adapter": adapter,
                "conversation_id": target,
                "line_name": name,
                **({"replace": True} if replacing else {}),
                **({"add": True} if adding else {}),
                **({"needs_member": True} if needs_member and not candidates else {}),
                "line_id": next(iter(candidates)) if owner else None,
                "candidates": candidates,
            }
        ], False

    @staticmethod
    def _multiple(db, adapter):
        return db.execute("SELECT count(*) FROM members WHERE adapter=?", (adapter,)).fetchone()[0] > 1

    def _resolve(self, addresses, line_name=None, replacing=False, adding=False, member_id=None):
        owners = {self._find("target_hash", target) for _, target in addresses}
        owners.discard((self.primary, None))
        require(len(owners) <= 1, "duplicate", "两段聊天已分属不同的连线")
        if line_name is not None:
            require(not (adding or replacing) or not owners, "linked", "请用尚未占用席位的新聊天申请")
            return self._named(
                line_name,
                addresses[0],
                next(iter(owners))[0] if owners else None,
                replacing,
                adding,
                member_id,
            )
        if not owners:
            return [
                {"agent_id": name, "conversation_id": target, "line_id": None}
                for name, target in addresses
            ], False
        team, line_id = owners.pop()
        with team.store.transaction(write=False) as db:
            addresses = native.resolve_existing(team, db, addresses)
            targets, complete = native.describe(team, db, addresses)
            for item in targets:
                item["line_id"] = line_id
                row = binding.member(db, item["agent_id"])
                require(
                    row["target_hash"] or not self._multiple(db, row["adapter"]),
                    "choice",
                    "请按连线名称申请，明确要接入或接替的委员",
                )
                require(
                    not row["target_hash"]
                    or row["target_hash"] == native.fingerprint(team, item["conversation_id"]),
                    "linked",
                    "这条连线已有另一段聊天，请先解绑",
                )
            return targets, complete

    def call(self, action, params, *, identity=None):
        with self.lock:
            if action == "connect":
                return native.connect(self.primary, identity, params, resolve=self._resolve)
            if action == "pair" or params.get("ticket") not in (None, native.NATIVE):
                code = action == "pair"
                proof = params.get("code" if code else "ticket")
                team, line_id = self._find(
                    "code_hash" if code else "ticket_hash",
                    digest(proof) if isinstance(proof, str) else None,
                )
            elif identity:
                team, line_id = self._find("target_hash", identity.target)
                require(line_id, "native_identity", "当前原生聊天未连接，请在委员长控制台核对连线", 403)
            else:
                team, line_id = self.primary, None
            if action == "disconnect":
                return team.call(action, params, identity=identity, directory_team=self.primary)
        # Never hold the directory lock during a member's bounded long poll.
        return team.call(
            action, params, identity=identity, expected_line=line_id, directory_team=self.primary
        )

    def admin(self, action, params, *, operator=OWNER):
        require(isinstance(params, dict), "invalid", "无效的连线参数", 422)
        fields = dict(params)
        line_id = fields.pop("line_id", None)
        with self.lock:
            entries = self._indexed()
            if action in ACTIONS or action in groups.MANAGEMENT:
                try:
                    if action in groups.MANAGEMENT:
                        require(line_id, "line", "请指定当前连线")
                        team, line = self._lookup(entries, line_id)
                        require(
                            line["ended"] is None and not line["empty"] and not line["detached"],
                            "closed",
                            "请指定活动连线",
                        )
                        return team.admin(action, fields, operator=operator)
                    return self._manage(entries, action, fields, line_id, operator)
                except Rejected as exc:
                    if (
                        operator == OWNER
                        and (action in seats.ACTIONS or action in groups.MANAGEMENT)
                        and isinstance(line_id, str)
                        and line_id in entries
                        and fields.get("project_id") == self.settings.project_id
                    ):
                        self._log_failure(entries[line_id], action, fields.get("agent_id"), exc.code)
                    raise
            team, line = self._lookup(entries, line_id)
            require(line["ended"] is None, "closed", "已解绑的连线仅供查阅")
            if action in {"set_approval_mode", "decide_message", "set_turn_mode"}:
                require(line_id and not line["empty"], "line", "请指定当前连线")
            if line_id is None:
                require(
                    not any(
                        not entry["empty"] and entry["ended"] is None and slot is not team
                        for slot, entry in entries.values()
                    ),
                    "choice",
                    "有多条连线，请在控制台指定操作对象",
                )
            if action in {"link_native", "issue_pair", "probe", "unbind"}:
                rid, data = team._validate(ADMIN, action, fields)
                require(action == "unbind" or not line["detached"], "detached", "请先解绑整条连线")
                if action == "link_native":
                    with team.store.transaction(write=False) as db:
                        actor = binding.member(db, data["agent_id"])
                    self._available(team, adapters.address(actor["adapter"], data["conversation_id"]))
                elif action == "unbind":
                    with team.store.transaction(write=False) as db:
                        require(not groups.expanded(db), "choice", "请在对应委员菜单中单独解除绑定")
                    # Older single-seat M0 clients only. Never silently unbind a peer.
                    if line["bound"] != [data["agent_id"]]:
                        return team.admin(action, fields, operator=operator)
                    return self._manage(
                        entries,
                        "end_line",
                        {
                            "request_id": rid,
                            "project_id": self.settings.project_id,
                            "version": line["version"],
                            "confirm": line["id"],
                        },
                        line["id"],
                        operator,
                    )
                else:
                    require(
                        data["agent_id"] not in line["bound"],
                        "linked",
                        "已配对，切换聊天请先解绑整条连线",
                    )
            first = bool(self.library and line["empty"])
            result = team.admin(action, fields, operator=operator, initialize_rules=first)
            if first:
                self.library.provision(team, line["id"])
            return result

    def _log_failure(self, entry, action, name, code):
        team, line = entry
        if line["ended"] is not None or line["empty"] or line["detached"] or not isinstance(name, str):
            return
        with team.store.transaction() as db:
            if db.execute("SELECT id FROM members WHERE id=?", (name,)).fetchone():
                seats.log(db, self.clock(), name, "failed", reason=action + " / " + code)
                team.store.changed(db)

    def _manage(self, entries, action, fields, line_id, operator):
        rid, data = self.primary._validate(ACTIONS, action, fields)
        now = self.clock()
        require_chair(operator, project=self.settings.project_id, action=action, task=None, now=now)
        if action == "decide_link" and not data["remind"]:
            data.pop("remind")  # Keep older approval retries byte-compatible.
        fingerprint = digest(encode([action, line_id, data]))
        for slot in (self.primary,) if self.library else self.teams:
            with slot.store.transaction(write=False) as db:
                retry = db.execute("SELECT * FROM line_receipts WHERE request_id=?", (rid,)).fetchone()
            if retry:
                require(retry["digest"] == fingerprint, "request_conflict", "请求号已用于其他操作")
                return json.loads(retry["result"])

        decision = action == "decide_link"
        decline = decision and not data["approve"]
        if data.get("workspace") is not None:
            from .storage.layout import local_folder

            require(self.library, "project", "只有本机服务可以记录项目。")
            data["workspace"] = str(local_folder(data["workspace"]))
        create = action == "create_line" or (decision and not decline and line_id == "new")
        if create:
            require(line_id in (None, "new"), "choice", "新连线不能覆盖已有连线")
            if decision:
                # A missing/expired invitation must not allocate a database.
                with self.primary.store.transaction(write=False) as db:
                    row = db.execute(
                        "SELECT * FROM link_requests WHERE id=? AND expires>?",
                        (data["proposal"], now),
                    ).fetchone()
                    require(row, "proposal", "申请已失效")
                    require(
                        "line_name" not in native._request_targets(self.primary, row)[0],
                        "choice",
                        "按名称申请只能接入已有连线",
                    )
            team, line = self._new(entries)  # no occupied slot is ever reused
        else:
            require(decision or line_id, "line", "请选择连线")
            team, line = self._lookup(entries, None if decline else line_id)
        shared = self.library or decision or action in {"replace_seat", "end_line", "delete_line"}
        directory = self.primary.store.path if shared and team is not self.primary else None
        prefix = "directory." if directory else "main."
        with team.store.transaction(directory=directory) as db:
            if create:
                name = data.get("name")
                if not name:
                    base = "连线 · " + history.stamp(now)
                    used = {entry["name"] for _, entry in entries.values() if not entry["empty"]}
                    name = base
                    suffix = 2
                    while name in used:
                        name = f"{base} ({suffix})"
                        suffix += 1
                db.execute(
                    "UPDATE line_slot SET name=?,created=?,workspace=?,prefer_direct=?",
                    (name, now, data.get("workspace"), data.get("prefer_direct", True)),
                )
                if self.library:
                    rules.initialize(db, now)
                if data.get("endpoints") is not None:
                    self._pair(team, db, data["endpoints"], data["auto"], now)
            extra = {}
            if action in seats.ACTIONS:
                require(line["ended"] is None and not line["empty"], "closed", "请指定活动连线")
                member = seats.check(db, data)
                if action == "transfer_mail":
                    seats.transfer(db, now, data, member)
                    if data["forward"]:
                        extra = {"delivery_status": "queued"}
                elif action == "release_seat":
                    seats.release(db, now, data, member, native.tail(team, db, member))
                else:
                    extra = self._decide(
                        team, db, line, data, now, selected=line_id, prefix=prefix, replacement=member
                    )
            elif action in rules.ACTIONS:
                require(
                    self.library and line["ended"] is None and not line["empty"],
                    "closed",
                    "仅能修改当前活动连线的准则。",
                )
                require(data["version"] == line["version"], "stale", "连线已变，请重新核对。")
                extra = rules.change(db, self.library.layout.line_dir(line["id"]), action, data, now)
            elif decision:
                extra = self._decide(team, db, line, data, now, selected=line_id, prefix=prefix)
            elif not create:
                if action == "end_line":
                    seats.end_applications(db, now, prefix, line["id"])
                self._edit(team, db, line, action, data, now)
            result = {"line_id": line["id"], **extra} if not decline else {}
            if decision:
                result["approved"] = data["approve"]
            if action == "delete_line":
                db.execute(f"DELETE FROM {prefix}native_write_receipts WHERE line_id=?", (line["id"],))
                db.execute(
                    f"""DELETE FROM {prefix}seat_applications WHERE proposal IN
                 (SELECT proposal FROM {prefix}seat_applications WHERE line_id=?)""",
                    (line["id"],),
                )
            if self.library:
                self.library.update(db, action, line["id"])
            receipt_table = "directory.line_receipts" if self.library else "line_receipts"
            db.execute(f"INSERT INTO {receipt_table} VALUES(?,?,?)", (rid, fingerprint, encode(result)))
            team.store.changed(db)
        if self.library:
            self.library.committed(self, team, action, line["id"])
            if create or (decision and not decline and line["empty"]):
                self.library.provision(team, line["id"])
        return result

    def _pair(self, team, db, endpoints, auto, now):
        require(len(endpoints) == 2, "choice", "请填写两端原聊天 ID，或留空后用插件配对")
        addresses = []
        for name, raw in endpoints.items():
            member = binding.member(db, name)
            target = adapters.address(member["adapter"], raw)
            self._available(team, target)
            addresses.append((name, target))
        targets, _ = native.describe(team, db, addresses)
        native.approve(team, db, now, targets, auto)

    def _decide(self, team, db, line, data, now, *, selected, prefix, replacement=None):
        # Consume the proposal, revoke the old authority, and attach its successor atomically.
        table = prefix + "link_requests"
        row = db.execute(
            f"SELECT * FROM {table} WHERE id=? AND expires>?", (data["proposal"], now)
        ).fetchone()
        require(row, "proposal", "连线申请已过期或处理过")
        extra = {}
        approved = replacement is not None or data["approve"]
        if approved:
            require(line["ended"] is None, "closed", "已解绑的连线不可再次配对")
            require(not line["detached"], "detached", "请先解绑整条连线")
            targets = native._request_targets(self.primary, row)
            require(
                bool(targets[0].get("replace")) == (replacement is not None),
                "choice",
                "接替申请须由委员长单独确认换绑",
            )
            for target in targets:
                self._available(team, target["conversation_id"])
            if "line_name" in targets[0]:
                target = targets[0]
                seat = target["candidates"].get(selected)
                adding = target.get("add", False)
                require(
                    seat
                    and selected == line["id"]
                    and target["line_name"] == line["name"]
                    and seat["version"] == line["join_revision" if adding else "version"],
                    "stale",
                    "连线不匹配或已变化，请核对名称并重新申请",
                )
                if adding:
                    require(not data.get("remind"), "handoff", "新增委员不接收交接提醒")
                    address = target["conversation_id"]
                    require(self._find("target_hash", address)[1] is None, "duplicate", "聊天已被占用")
                    member = groups.add(db, now, target["adapter"])
                    targets, _ = native.describe(team, db, [(member, address)])
                    # The actual member ID exists only now. Give the request and
                    # approval the same identity without retaining a route.
                    db.execute(
                        f"UPDATE {prefix}seat_applications SET member=? WHERE proposal=?",
                        (member, data["proposal"]),
                    )
                    extra["agent_id"] = member
                else:
                    # Compare the original per-seat binding in native.approve. Confirming
                    # the other end may succeed in parallel, but never replaces this seat.
                    targets = [
                        {
                            **seat,
                            "agent_id": target["agent_id"],
                            "conversation_id": target["conversation_id"],
                        }
                    ]
            elif "line_id" not in targets[0]:
                require(
                    team is self.primary or self.library and team._secret == self.primary._secret,
                    "stale",
                    "请重新发起连线",
                )
            elif targets[0]["line_id"]:
                require(targets[0]["line_id"] == line["id"], "stale", "原连线已变，请重新发起")
            else:
                # Previously unbound chats can only occupy explicitly selected,
                # vacant seats. No identity can replace an existing participant.
                require(
                    all(t["agent_id"] not in line["bound"] for t in targets),
                    "linked",
                    "所选连线已有成员，请新建连线或选择空位",
                )
                require(
                    all(
                        not self._multiple(db, binding.member(db, t["agent_id"])["adapter"])
                        for t in targets
                    ),
                    "choice",
                    "本组有多位委员，请按连线名称新增或明确指定空位",
                )
                targets, _ = native.describe(
                    team, db, [(t["agent_id"], t["conversation_id"]) for t in targets]
                )
            if replacement is not None:
                [target] = targets
                name = replacement["id"]
                require(
                    target["agent_id"] == name
                    and all(target[k] == replacement[k] for k in ("generation", "binding_id", "epoch")),
                    "stale",
                    "申请对应的席位已变更",
                )
                address = target["conversation_id"]
                require(self._find("target_hash", address)[1] is None, "duplicate", "接任聊天已被占用")
                tail = native.tail(team, db, replacement)
                seats.release(db, now, data, replacement, tail)
                [entry], _ = native.describe(team, db, [(name, address)])
                result = native.configure(
                    team, db, now, "link_native", {**entry, "auto": data["auto"]}, replacing=True
                )
                seats.log(
                    db,
                    now,
                    name,
                    "replace",
                    old=replacement["generation"],
                    new=result["generation"],
                    before=tail,
                    after=address[-8:],
                    reason=data["reason"],
                )
            else:
                native.approve(team, db, now, targets, data["auto"])
            if data.get("remind"):
                require(
                    len(targets) == 1
                    and (replacement is not None or targets[0]["agent_id"] in line["vacant"]),
                    "handoff",
                    "请指定接任原对话的席位",
                )
                extra = seats.remind(db, now, targets[0]["agent_id"])
        seats.decided(db, now, prefix, data["proposal"], line["id"], approved)
        db.execute(f"DELETE FROM {table} WHERE id=?", (data["proposal"],))
        return extra

    @staticmethod
    def _edit(team, db, line, action, data, now):
        require(not line["empty"], "line", "请先创建连线")
        require(line["version"] == data["version"], "stale", "连线已变，请刷新后核对")
        line_id = line["id"]
        if action in ("delete_line", "end_line"):
            require(data["confirm"] == line_id, "confirm", "请再次确认所选连线")
        if action == "set_workspace":
            require(line["ended"] is None, "closed", "不能修改已结束连线的项目。")
            db.execute("UPDATE line_slot SET workspace=?,version=version+1", (data["workspace"],))
        elif action == "rename_line":
            table = "line_slot" if line["ended"] is None else "line_history"
            db.execute(
                f"UPDATE {table} SET name=?,version=version+1 WHERE id=?", (data["name"], line_id)
            )
        elif action == "end_line":
            require(line["ended"] is None, "closed", "连线已解绑")
            history.finish(team, db, line, now)
        else:
            require(line["ended"] is not None, "live", "请先解绑整条连线")
            if action == "archive_line":
                db.execute(
                    "UPDATE line_history SET archived=?,version=version+1 WHERE id=?",
                    (data["archived"], line_id),
                )
            elif action == "delete_line":
                db.execute("DELETE FROM line_history WHERE id=?", (line_id,))
