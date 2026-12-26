"""Shared transaction boundary for the leader, genuine MCP calls and simulations."""

import re
import secrets
import time
from pathlib import Path

from . import approvals, binding, control, handoff, mail, native, probe, rules, seats, tasks
from .adapters import ADAPTERS, timing
from .authority import OWNER, require_chair
from .config import Settings
from .contracts import ADMIN as COMMON_ADMIN
from .contracts import TOOLS as COMMON_TOOLS
from .contracts import parse
from .errors import require
from .store import Store, encode, remember, scoped_write
from .task_types import TASK_ADMIN, TASK_TOOLS

ADMIN = COMMON_ADMIN | TASK_ADMIN
TOOLS = COMMON_TOOLS | TASK_TOOLS


class Team:
    def __init__(
        self,
        path: Path,
        settings: Settings,
        *,
        clock=time.time,
        secret: bytes | None = None,
        recover=True,
    ):
        self.settings = settings
        self.clock = clock
        self.service_id = secrets.token_hex(4)
        self.store = Store(path, settings, clock)
        self._secret = secret or secrets.token_bytes(32)
        # Ephemeral native subscription owners. Changes take place under the
        # same write transaction as dispatch. Nothing to restore after a crash.
        self.receivers = {}
        self.library = None
        if not recover:
            return
        with self.store.transaction() as db:
            if mail.recover(db):
                self.store.changed(db)
            self._expire(db, self.clock())

    def _validate(self, registry, action, params):
        fields = parse(registry, action, params)
        require(fields.pop("project_id") == self.settings.project_id, "project", "项目不匹配", 403)
        rid = fields.pop("request_id")
        available = {k: v for k, v in fields.items() if k not in ("ticket", "code")}
        require(
            not re.search(r"ac[ptlwbn]_[A-Za-z0-9_-]{12,}", encode([rid, available])),
            "credential",
            "请勿公开凭证",
            422,
        )
        return rid, fields

    def admin(self, action, params, *, operator=OWNER, initialize_rules=False):
        rid, data = self._validate(ADMIN, action, params)
        if data.get("expected_seats") is None:
            data.pop("expected_seats", None)  # Preserve idempotency for older consoles.
        with self.store.transaction() as db:
            now = self.clock()
            principal = require_chair(
                operator,
                project=self.settings.project_id,
                action=action,
                task=data.get("task_id"),
                now=now,
            )
            # Compatibility clients can start a line by sending its first message.
            # Version the insert in the same transaction, after chair authorization.
            if initialize_rules:
                rules.initialize(db, now)
            self._expire(db, now)
            # The same client request ID may be used again on a new line.
            # A retired pair's manual proofs must never become valid again.
            line = db.execute("SELECT id FROM line_slot").fetchone()[0]
            scoped_id = line + "/" + rid
            code = binding.pairing_code(self._secret, self.settings.project_id, scoped_id)
            if action == "issue_entry":
                ticket = handoff.entry_ticket(self._secret, self.settings.project_id, scoped_id)

            def execute():
                if action in native.ACTIONS:
                    return native.configure(self, db, now, action, data)
                if action == "issue_entry":
                    require(
                        not native.link_for(db, data["agent_id"]),
                        "linked",
                        "原聊天已连线，无需本轮凭证",
                    )
                    return handoff.issue(db, now, self.settings, data, ticket)
                if action in {"issue_pair", "probe"}:
                    require(
                        not seats.term(db, data["agent_id"]), "seat", "交接席位仅支持已核实的原聊天接入"
                    )
                if action == "probe":
                    return probe.issue(db, now, self.settings, data["agent_id"], code)
                if action == "issue_pair":
                    return binding.issue(db, data["agent_id"], code, now + self.settings.pair_seconds)
                if action == "unbind":
                    row = binding.member(db, data["agent_id"])
                    seats.log(
                        db,
                        now,
                        row["id"],
                        "unbind",
                        old=row["generation"],
                        before=native.tail(self, db, row),
                    )
                    return binding.revoke(db, data["agent_id"])
                if action == "set_approval_mode":
                    return approvals.set_mode(db, data)
                if action == "decide_message":
                    return mail.decide(db, now, data)
                if action in ("hold", "resume", "pause", "resolve_delivery"):
                    return control.admin(db, now, self.settings, action, data)
                if action in TASK_ADMIN:
                    return tasks.Tasks(db, now, self.settings).admin(action, data)
                post = data.copy()
                expected = post.pop("expected_seats", None)
                if expected is not None:
                    require(
                        all(
                            binding.member(db, name)["generation"] == gen
                            for name, gen in expected.items()
                        ),
                        "stale",
                        "收件对话已变化，请刷新并重新核对草稿",
                    )
                return self._post(db, now, "leader", action, post)

            result = remember(db, principal, rid, [action, data], execute)
            self.store.changed(db)
            if action == "issue_entry":
                return {**result, "prompt": handoff.prompt(self.settings.project_id, result, ticket)}
            if action == "probe":
                return {
                    **result,
                    "prompt": probe.prompt(self.settings.project_id, {**result, "code": code}),
                }
            if action == "issue_pair":
                return {**result, "code": code}
            return result

    def call(self, action, params, *, identity=None, expected_line=None):
        if action == "connect":
            return native.connect(self, identity, params)
        if action == "disconnect":
            return native.disconnect(self, identity, params)
        rid, data = self._validate(TOOLS, action, params)
        proof = data.pop("code" if action == "pair" else "ticket")
        direct = action != "pair" and proof in (None, native.NATIVE)
        if direct:
            require(identity is not None, "native_identity", "请连接原聊天或使用单次凭证", 401)
        initial_route = None
        stop = time.monotonic() + data.get("wait_seconds", 0)
        while True:
            with self.store.transaction() as db:
                now = self.clock()
                if expected_line:
                    require(
                        db.execute("SELECT id FROM line_slot").fetchone()[0] == expected_line,
                        "line",
                        "连线已结束，请重新核对当前会话",
                    )
                self._expire(db, now)
                if action == "pair":
                    actor = binding.redeem(db, proof, now)
                    result = {
                        "agent_id": actor["id"],
                        "project_id": self.settings.project_id,
                        "binding_id": actor["binding_id"],
                        "generation": actor["generation"],
                        "mode": "manual",
                        "control": actor["control"],
                        "epoch": actor["epoch"],
                    }
                else:
                    if direct:
                        actor = native.authenticate(self, db, identity)
                        route = tuple(
                            actor[k] for k in ("binding_id", "generation", "epoch", "linked_at")
                        )
                        require(
                            initial_route in (None, route), "control", "绑定或控制代次已变，请重新同步"
                        )
                        initial_route = route
                    else:
                        actor = binding.authenticate(db, proof, now)
                    result = self._member_call(
                        db, now, actor, action, rid, data, time.monotonic() < stop, direct
                    )
                if result is not None:
                    if direct:
                        if (
                            action in {"sync", "read_inbox", "get_task", "list_members"}
                            and actor["control"] == "team"
                            and (action == "sync" or actor["ticket_epoch"] == actor["epoch"])
                        ):
                            result = {**result, **rules.receive(db, actor, now)}
                        native.seen(db, actor, now, action)
                        self.store.changed(db)
                        return result
                    auth = handoff.advance(db, actor, action, now, self.settings.ticket_seconds)
                    self.store.changed(db)
                    return {**result, **auth}
            # A bounded long poll never holds a database lock while waiting.
            time.sleep(min(0.2, max(0, stop - time.monotonic())))

    def _member_call(self, db, now, actor, action, rid, data, waiting, direct):
        control.gate(db, actor, action)
        seats.gate(db, actor, action, data, direct)
        handoff.check(db, actor, action, data)
        if action == "get_rules":
            require(direct, "native_identity", "议事准则仅供已确认的原聊天取得。", 403)
            return rules.receive(db, actor, now, explicit=True, known=data["known_revision"])
        if action == "sync":
            extra = seats.sync(db, actor, now, data["accept_handoff"], direct, data["include_handoff"])
            return {**control.sync(db, actor), **extra}
        if action == "get_task":
            return tasks.detail(db, data["task_id"], actor["id"])
        if action == "list_members":
            return {
                "members": [
                    {"agent_id": r["id"], "available": r["control"] == "team" and not r["pending_seat"]}
                    for r in db.execute("""SELECT id,control,EXISTS(SELECT 1 FROM seat_terms
                        WHERE member=members.id AND status!='active') AS pending_seat FROM members ORDER BY id""")
                ]
            }

        def execute():
            if direct:
                rules.before_write(db, actor, action)
            if action == "read_inbox":
                batch = mail.claim(db, actor, data["after"], data["limit"], now, data["only"])
                if waiting and not batch["ids"]:
                    return None
                return batch
            if action == "hold_self":
                return control.hold(db, now, actor, actor["id"])
            if action == "request_resume":
                require(actor["control"] == "held", "state", "当前没有接管锁")
                db.execute("UPDATE members SET resume_requested=1 WHERE id=?", (actor["id"],))
                return {"control": "held", "requested": True}
            if action == "set_busy":
                db.execute("UPDATE members SET busy=? WHERE id=?", (data["busy"], actor["id"]))
                return {"busy": data["busy"]}
            if action in TASK_TOOLS:
                return tasks.Tasks(db, now, self.settings).member(action, actor, data)
            if action == "ack_message":
                return mail.ack(db, actor, data["message_id"], now)
            return self._post(db, now, actor["id"], action, data)

        # Re-pairing must not execute a lost write twice. Bind receipts to the window,
        # while rejecting reuse of that request ID by a different binding of the same member.
        principal = "agent/" + actor["id"]
        payload = scoped_write(actor["binding_id"], action, data)
        result = remember(db, principal, rid, payload, execute)
        if action == "hold_self":
            current = binding.member(db, actor["id"])
            require(
                current["control"] == "held" and current["epoch"] == result["epoch"],
                "control",
                "旧接管回执已经失效，请先核实当前控制状态",
            )
        if action == "request_resume":
            require(actor["control"] == "held", "state", "当前没有接管锁")
        if action == "read_inbox" and result is not None:
            require(result["epoch"] == actor["epoch"], "control", "收件凭证所属控制代次已改变")
            messages = []
            for i, mid in enumerate(result["ids"]):
                row = db.execute(
                    """SELECT m.*,d.position FROM messages m JOIN delivery d ON m.id=d.message_id
                    WHERE m.id=? AND d.recipient=? AND d.state IN ('claimed','acked')
                    AND d.generation=? AND d.epoch=?""",
                    (mid, actor["id"], actor["generation"], actor["epoch"]),
                ).fetchone()
                require(
                    row
                    and (not row["expires"] or row["expires"] > now)
                    and ("positions" not in result or result["positions"][i] == row["position"]),
                    "stale",
                    "本批次已失效，请重新领取",
                )
                if row["task_id"]:
                    require(
                        tasks.find(db, row["task_id"], actor["id"])["version"] == row["version"],
                        "version",
                        "任务已换版，请重新领取",
                    )
                messages.append(dict(row))
            batch = {"cursor": result["cursor"], "messages": messages}
            if not messages:
                batch["note"] = (
                    "本次没有匹配的待收消息。已领取和已确认内容不重复投递，请按 sync 核对未完成事项。"
                )
            return batch
        return result

    def _post(self, db, now, sender, action, data):
        if action == "reply":
            to, task_id, version = mail.reply_target(db, sender, data["reply_to"], now)
            require(version == data["version"], "version", "需核对原消息版本")
            if task_id:
                tasks.current(db, task_id, version, sender)
            return mail.enqueue(
                db,
                now,
                sender,
                to,
                data["body"],
                reply_to=data["reply_to"],
                task_id=task_id,
                version=version,
                kind="reply",
            )
        if data["task_id"]:
            task = tasks.current(db, data["task_id"], data["version"], sender)
            require(
                not task["parent_id"] or data["to"] in {"leader", task["reviewer"], task["assignee"]},
                "audience",
                "定向委派不可转至其他范围",
                403,
            )
        else:
            require(data["version"] is None, "task", "版本号必须关联任务")
        return mail.enqueue(db, now, sender, **data)

    def _expire(self, db, now):
        if (
            binding.expire(db, now)
            + db.execute("DELETE FROM link_requests WHERE expires<=?", (now,)).rowcount
            + mail.expire(db, now, self.settings.receipt_seconds)
            + approvals.expire(db, now)
            + tasks.expire(db, now)
        ):
            self.store.changed(db)

    def maintain(self):
        with self.store.transaction() as db:
            self._expire(db, self.clock())

    def state(self):
        with self.store.transaction(write=False) as db:
            return self.snapshot(db)

    def snapshot(self, db):
        """Read a consistent public view, including inside an atomic line close."""
        roster = []
        project = dict(db.execute("SELECT * FROM project").fetchone())
        now = self.clock()
        for config in self.settings.members:
            row = binding.member(db, config.agent_id)
            link = native.public(self, db, row)
            counts = {
                r[0]: r[1]
                for r in db.execute(
                    "SELECT state,count(*) FROM ready_delivery WHERE recipient=? GROUP BY state",
                    (config.agent_id,),
                )
            }
            roster.append(
                {
                    **config.model_dump(),
                    "capabilities": ADAPTERS[config.adapter].capabilities(),
                    "actual_model": "未核实",
                    "native": link,
                    "suffix": native.tail(self, db, row),
                    "has_seat": bool(row["target_hash"]),
                    "timing": timing(row, now, project["paused"], link),
                    "review_entry": (row["ticket_scope"] or "").startswith("R-"),
                    "entry_pending": (
                        (row["ticket_scope"] == "sync" or (row["ticket_scope"] or "").startswith("R-"))
                        and row["ticket_epoch"] == row["epoch"]
                        and row["control"] == "team"
                        and row["ticket_until"] > now
                    ),
                    "counts": counts,
                    "probe": probe.status(db, row),
                    **{
                        k: row[k]
                        for k in (
                            "generation",
                            "binding_id",
                            "last_seen",
                            "ticket_until",
                            "code_until",
                            "epoch",
                            "control",
                            "held_at",
                            "busy",
                            "resume_requested",
                        )
                    },
                }
            )
        return {
            **project,
            "title": self.settings.title,
            "service_id": self.service_id,
            "now": now,
            "limits": {
                "max_rework": self.settings.max_rework,
                "max_depth": self.settings.max_depth,
                "timeout_minutes": self.settings.timeout_minutes,
                "pair_seconds": self.settings.pair_seconds,
                "receipt_seconds": self.settings.receipt_seconds,
            },
            "members": roster,
            "link_requests": native.proposals(self, db, now),
            "messages": approvals.history(db),
            "seat_events": [dict(r) for r in db.execute("SELECT * FROM seat_events ORDER BY n")],
            "seat_terms": [dict(r) for r in db.execute("SELECT * FROM seat_terms ORDER BY member")],
            "seat_mail": [dict(r) for r in db.execute("SELECT * FROM seat_mail ORDER BY rowid")],
            "deliveries": [
                dict(r)
                for r in db.execute(
                    """SELECT d.*,w.status AS wake_status FROM delivery d
                       LEFT JOIN native_wakes w USING(message_id,recipient,position)"""
                )
            ],
            "timeline": [dict(r) for r in db.execute("SELECT * FROM timeline ORDER BY n")],
            **tasks.snapshot(db),
        }
