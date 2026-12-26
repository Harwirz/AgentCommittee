"""Explicit leader-approved mappings. No history or app configuration is accessed here."""

import hmac
import json
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import adapters, binding, contracts, groups, routing, seats
from .errors import Rejected, require
from .store import encode, remember

ACTIONS = {"link_native", "unlink_native", "set_wake", "set_turn_mode", "decide_link"}
# Compatibility hint only for clients that cached the v1 schema with a required
# ticket field. This value carries no authority. New clients simply omit the field.
NATIVE = "native_session_v1"


def key(team, purpose):
    return hmac.digest(
        team._secret, ("native/v1/" + team.settings.project_id + "/" + purpose).encode(), "sha256"
    )


def fingerprint(team, target):
    return hmac.digest(key(team, "index"), target.encode(), "sha256").hex()


def _context(team, row):
    return encode([team.settings.project_id, row["binding_id"], row["generation"]]).encode()


def seal(team, row, target):
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(key(team, "address")).encrypt(nonce, target.encode(), _context(team, row))


def open_target(team, row, adapter):
    sealed = row["sealed_target"]
    try:
        target = (
            AESGCM(key(team, "address")).decrypt(sealed[:12], sealed[12:], _context(team, row)).decode()
        )
    except (ValueError, InvalidTag, UnicodeError) as exc:
        raise Rejected("address", "无法读取已登记的聊天地址，请由委员长重新核对") from exc
    target = adapters.address(adapter, target)
    require(fingerprint(team, target) == row["target_hash"], "address", "聊天地址已改变")
    return target


def link_for(db, name):
    return db.execute("SELECT * FROM native_links WHERE agent_id=?", (name,)).fetchone()


def tail(team, db, row):
    if not row["binding_id"]:
        return None
    previous = seats.suffix(db, row["id"])
    if previous:
        return previous
    # Older installations have no seat log until the first change.
    link = link_for(db, row["id"])
    return open_target(team, link, row["adapter"])[-8:] if link else None


def configure(team, db, now, action, data, *, replacing=False, source="leader"):
    if action == "decide_link":
        return decide(team, db, now, data)
    name = data["agent_id"]
    row = binding.member(db, name)
    profile = adapters.ADAPTERS[row["adapter"]]
    require(profile.normalize, "adapter", "此入口不支持原生连线")
    require(not data.get("auto") or profile.native_wake, "adapter", "此入口尚未验证定向通知")
    require(
        all(row[k] == data[k] for k in ("binding_id", "generation", "epoch")),
        "binding",
        "绑定或控制代次已变",
    )
    previous = link_for(db, name)
    if action == "unlink_native":
        require(previous, "link", "当前没有原生连线")
        seats.log(
            db,
            now,
            name,
            "disconnect",
            actor=source,
            old=row["generation"],
            before=open_target(team, previous, row["adapter"])[-8:],
        )
        # Keep preferences on this member across unlink/reconnect, never on a
        # line-wide fallback that could change another chat's delivery.
        db.execute(
            "UPDATE members SET prefer_direct=?,wake_enabled=? WHERE id=?",
            (previous["during_turn"], previous["auto"], name),
        )
        # Retain the original manual binding and any intervention lock. Stopping
        # the route is not permission to reclaim a possibly delivered message.
        db.execute("DELETE FROM native_links WHERE agent_id=?", (name,))
        groups.disconnected(db, now, name)
        db.execute(
            """UPDATE delivery SET state='uncertain',note='连线已断开，请先核实回执'
            WHERE recipient=? AND state IN ('claimed','delivering')""",
            (name,),
        )
        return {"agent_id": name, "linked": False}
    if action == "set_turn_mode":
        require(previous and row["adapter"] == "codex", "adapter", "仅适用于已连线的 Codex 原聊天")
        require(turn_mode(previous) == data["expected_mode"], "stale", "收件方式已变化，请重新核对")
        require(data["mode"] == "queue" or previous["auto"], "wake", "请先开启自动唤醒")
        db.execute(
            "UPDATE native_links SET during_turn=? WHERE agent_id=?",
            (data["mode"] == "direct", name),
        )
        db.execute("UPDATE members SET prefer_direct=? WHERE id=?", (data["mode"] == "direct", name))
        return {"agent_id": name, "turn_mode": data["mode"]}
    if action == "set_wake":
        require(previous, "link", "请先指定原聊天")
        db.execute("UPDATE native_links SET auto=?,status=NULL WHERE agent_id=?", (data["auto"], name))
        db.execute("UPDATE members SET wake_enabled=? WHERE id=?", (data["auto"], name))
        return {"agent_id": name, "auto": data["auto"]}
    require(not previous, "linked", "请先断开当前连线，不能直接替换原聊天")
    require(not row["busy"] and row["control"] == "team", "control", "请先核对当前工作或接管状态")
    require(not row["code_hash"] and not row["ticket_scope"], "pending", "请先核实未使用的接入指令")
    require(
        not db.execute(
            "SELECT 1 FROM receipt_barriers WHERE recipient=?",
            (name,),
        ).fetchone(),
        "receipt",
        "请先核实上一次投递",
    )
    target = adapters.address(row["adapter"], data["conversation_id"])
    fp = fingerprint(team, target)
    require(
        not row["target_hash"] or row["target_hash"] == fp,
        "rebind",
        "新的聊天必须先解绑，避免继承旧窗口的工作权限",
    )
    require(
        not db.execute("SELECT 1 FROM members WHERE target_hash=? AND id<>?", (fp, name)).fetchone(),
        "duplicate",
        "同一个聊天不能绑定两位成员",
    )
    arrival = seats.term(db, name)
    allow_wake = data["auto"] and row["wake_enabled"] != 0
    if arrival and arrival["status"] == "vacant":
        # Never turn a muted seat back on through re-pairing, even from an old tab.
        allow_wake = allow_wake and bool(arrival["wake_enabled"])
    reconnect = bool(row["binding_id"])
    if not reconnect:
        db.execute(
            "UPDATE members SET generation=generation+1,binding_id=? WHERE id=?",
            ("B-" + secrets.token_hex(12), name),
        )
        row = binding.member(db, name)
    direct = row["prefer_direct"]
    if direct is None:
        direct = db.execute("SELECT prefer_direct FROM line_slot").fetchone()[0]
    db.execute(
        """UPDATE members SET ticket_hash=NULL,ticket_until=0,ticket_epoch=NULL,
             ticket_scope=NULL,target_hash=?,prefer_direct=?,wake_enabled=? WHERE id=?""",
        (fp, direct, allow_wake, name),
    )
    db.execute(
        """INSERT INTO native_links(agent_id,binding_id,generation,target_hash,sealed_target,
            linked_at,synced_epoch,after_position,auto,during_turn)
            SELECT ?,?,?,?,?,?,?,queue_head,?,? FROM project""",
        (
            name,
            row["binding_id"],
            row["generation"],
            fp,
            seal(team, row, target),
            now,
            row["epoch"],
            allow_wake,
            direct,
        ),
    )
    seats.connected(db, now, row, target[-8:], replacing=replacing, reconnect=reconnect)
    groups.connected(db, now, name)
    return {
        "agent_id": name,
        "linked": True,
        "generation": row["generation"],
        "binding_id": row["binding_id"],
    }


def authenticate(team, db, identity):
    row = db.execute(
        """SELECT m.*,n.synced_epoch,n.linked_at FROM members m JOIN native_links n
        ON n.agent_id=m.id AND n.binding_id=m.binding_id AND n.generation=m.generation
        WHERE m.adapter=? AND n.target_hash=?""",
        (identity.source, fingerprint(team, identity.target)),
    ).fetchone()
    require(row, "native_identity", "当前原生聊天未获此项目授权，请在委员长控制台核对连线", 403)
    return {**dict(row), "ticket_epoch": row["synced_epoch"], "ticket_scope": None}


def seen(db, actor, now, action):
    db.execute("UPDATE members SET last_seen=? WHERE id=?", (now, actor["id"]))
    db.execute(
        """UPDATE native_links SET verified_at=?, synced_epoch=CASE WHEN ? THEN ?
              ELSE synced_epoch END WHERE agent_id=? AND binding_id=?""",
        (now, action == "sync", actor["epoch"], actor["id"], actor["binding_id"]),
    )


def turn_mode(link):
    return "direct" if link["during_turn"] else "queue"


def receiver(team, link):
    # A temporary unlink may retain the binding ID, but never the sealed address.
    active = team.receivers.get(link["binding_id"])
    if active is not None and active.seal == link["sealed_target"]:
        return active
    return None


def turn_active(team, link):
    return bool(link["auto"] and link["during_turn"] and receiver(team, link) is not None)


def line_limit(team, db, now):
    # Preserve the maximum total notification volume of the original two seats
    # as the roster grows. An individual member's limit is checked separately.
    return (
        db.execute("SELECT count(*) FROM native_wakes WHERE notified>?", (now - 600,)).fetchone()[0]
        >= 2 * team.settings.wake_limit
    )


def public(team, db, row):
    link = link_for(db, row["id"])
    if not link:
        return None
    pending = (
        db.execute(
            "SELECT 1 FROM seat_terms WHERE member=? AND status='waiting'", (row["id"],)
        ).fetchone()
        is not None
    )
    status = link["status"]
    if status == "line_limit" and (
        not line_limit(team, db, team.clock())
        or not db.execute(
            "SELECT 1 FROM ready_delivery WHERE recipient=? AND state='queued' AND position>?",
            (row["id"], link["after_position"]),
        ).fetchone()
    ):
        status = None
    return {
        "awaiting_handoff": pending,
        "auto": bool(link["auto"]),
        "verified_at": link["verified_at"],
        "linked_at": link["linked_at"],
        "after_position": link["after_position"],
        "last_wake": link["last_wake"],
        "status": status,
        "sync_needed": link["synced_epoch"] != row["epoch"],
        **(
            {
                "turn_mode": turn_mode(link),
                "turn_active": not pending and turn_active(team, link),
                "turn_connected": receiver(team, link) is not None,
            }
            if row["adapter"] == "codex"
            else {}
        ),
    }


def _request_cipher(team):
    return AESGCM(key(team, "proposal"))


def _request_targets(team, row):
    data = row["addresses"]
    try:
        return json.loads(_request_cipher(team).decrypt(data[:12], data[12:], row["id"].encode()))
    except (InvalidTag, ValueError) as exc:
        raise Rejected("proposal", "申请已失效，请重新发起") from exc


def proposals(team, db, now, waiting=None):
    result = []
    for row in db.execute("SELECT * FROM link_requests WHERE expires>? ORDER BY created", (now,)):
        try:
            targets = _request_targets(team, row)
        except Rejected:
            continue
        named = {}
        if "line_name" in targets[0]:
            named = {
                **({"replace": True} if targets[0].get("replace") else {}),
                **({"add": True} if targets[0].get("add") else {}),
                **({"needs_member": True} if targets[0].get("needs_member") else {}),
                "line_name": targets[0]["line_name"],
                "candidates": {key: seat["version"] for key, seat in targets[0]["candidates"].items()},
            }
        result.append(
            {
                "id": row["id"],
                "expires": row["expires"],
                "line_id": targets[0].get("line_id"),
                **named,
                **(
                    {"turn_waiting": targets[0]["conversation_id"] in waiting}
                    if waiting is not None
                    and len(targets) == 1
                    and (
                        targets[0].get("adapter") == "codex"
                        or any(
                            m.agent_id == targets[0]["agent_id"] and m.adapter == "codex"
                            for m in team.settings.members
                        )
                    )
                    else {}
                ),
                "targets": [
                    {"agent_id": t["agent_id"], "suffix": t["conversation_id"][-8:]} for t in targets
                ],
            }
        )
    return result


def describe(team, db, addresses):
    targets = []
    complete = True
    for name, address in addresses:
        actor = binding.member(db, name)
        link = link_for(db, name)
        complete = complete and bool(link and link["target_hash"] == fingerprint(team, address))
        targets.append(
            {
                "agent_id": actor["id"],
                "adapter": actor["adapter"],
                "epoch": actor["epoch"],
                "generation": actor["generation"],
                "binding_id": actor["binding_id"],
                "conversation_id": address,
            }
        )
    return targets, complete


def resolve_existing(team, db, addresses):
    """A configured adapter selects a group, never an impersonatable sender."""
    routes = []
    for default, target in addresses:
        adapter = binding.member(db, default)["adapter"]
        owner = db.execute(
            "SELECT id,adapter FROM members WHERE target_hash=?", (fingerprint(team, target),)
        ).fetchone()
        if owner:
            require(owner["adapter"] == adapter, "identity", "聊天入口与原连线不符", 403)
            routes.append((owner["id"], target))
        else:
            routes.append((default, target))
    return routes


def connect(team, identity, params, *, resolve=None):
    """Only propose a route. A signed-in leader must activate it."""
    rid, data = team._validate({"connect": contracts.Connect}, "connect", params)
    require(identity, "identity", "需要核实原聊天", 403)
    name = data.get("line_name")
    replacing = data.get("replace", False)
    adding = data.get("add", False)
    member_id = data.get("member_id")
    require(not adding or not (replacing or member_id), "choice", "新增委员不能同时指定替换对象", 422)
    require(
        name or not (replacing or adding or member_id), "choice", "入组或接替申请必须指定连线名称", 422
    )
    if not adding:
        data.pop("add", None)
    if member_id is None:
        data.pop("member_id", None)
    if not replacing:
        data.pop("replace", None)  # Preserve fingerprints from earlier clients.
    if name is None:
        data.pop("line_name", None)  # Preserve request fingerprints from older clients.
    else:
        require(resolve, "choice", "请通过连线控制台所在的服务申请")
        require(
            not data["peer_conversation_id"] and not data["peer_agent"],
            "choice",
            "按名称接入只申请当前聊天，不要同时指定对方",
            422,
        )
    origin = adapters.address(identity.source, identity.target)
    sources = [m for m in team.settings.members if m.adapter == identity.source]
    require(sources, "choice", "当前入口未在本项目中配置")
    addresses = [(sources[0].agent_id, origin)]
    require(not data["peer_agent"] or data["peer_conversation_id"], "choice", "请指定对方会话 ID")
    if data["peer_conversation_id"]:
        peers = [
            m
            for m in team.settings.members
            if m.agent_id != sources[0].agent_id
            and (not data["peer_agent"] or m.agent_id == data["peer_agent"])
        ]
        require(len(peers) == 1, "choice", "无法唯一确定对方，请明确指定成员别名")
        addresses.append(
            (peers[0].agent_id, adapters.address(peers[0].adapter, data["peer_conversation_id"]))
        )
        require(addresses[0][1] != addresses[1][1], "duplicate", "两个端点需要不同的聊天")
    owner = fingerprint(team, origin)
    with team.store.transaction() as db:
        now = team.clock()
        team._expire(db, now)

        def create():
            # Resolve after the idempotency check. Replaying an approved join must
            # return its original receipt even though this address is now occupied.
            if resolve:
                targets, complete = resolve(addresses, name, replacing, adding, member_id)
            else:
                targets, complete = describe(team, db, resolve_existing(team, db, addresses))
            if not name and len(sources) > 1:
                # A preconfigured multi-seat adapter is just as ambiguous as a
                # dynamic roster. An already reserved chat can reconnect itself.
                known = (
                    targets[0].get("line_id")
                    if resolve
                    else db.execute("SELECT 1 FROM members WHERE target_hash=?", (owner,)).fetchone()
                )
                require(known, "choice", "请指定连线名称和要接入的委员")
            if complete:
                return {"status": "linked", "agent_id": targets[0]["agent_id"]}
            previous = db.execute("SELECT id FROM link_requests WHERE owner=?", (owner,)).fetchone()
            if previous:
                seats.cancel_request(db, now, "", previous["id"], "superseded")
            require(
                db.execute("SELECT count(*) FROM link_requests").fetchone()[0] < 16,
                "limit",
                "请先在委员长控制台核实待确认的连线",
            )
            code = "L-" + secrets.token_hex(8)
            nonce = secrets.token_bytes(12)
            payload = nonce + _request_cipher(team).encrypt(
                nonce, encode(targets).encode(), code.encode()
            )
            deadline = now + team.settings.pair_seconds
            db.execute(
                "INSERT INTO link_requests VALUES (?,?,?,?,?)",
                (code, now, deadline, owner, payload),
            )
            seats.requested(db, now, code, targets)
            team.store.changed(db)
            return {
                "status": "pending",
                "proposal": code,
                "until": deadline,
                "next": "请在控制台核对连线名称和本端会话尾号。确认前不能收发，无需粘贴凭证。"
                if name
                else "请在本机委员长控制台核对会话尾号并确认连线。无需粘贴凭证。",
            }

        return remember(db, "connect/" + owner, rid, data, create)


def decide(team, db, now, data):
    row = db.execute(
        "SELECT * FROM link_requests WHERE id=? AND expires>?", (data["proposal"], now)
    ).fetchone()
    require(row, "proposal", "连线申请已过期或处理过")
    if data["approve"]:
        targets = _request_targets(team, row)
        require("line_name" not in targets[0], "choice", "请在控制台确认指定连线")
        approve(team, db, now, targets, data["auto"])
    seats.decided(db, now, "", data["proposal"], None, data["approve"])
    db.execute("DELETE FROM link_requests WHERE id=?", (data["proposal"],))
    return {"approved": data["approve"]}


def approve(team, db, now, targets, auto):
    for target in targets:
        prev = link_for(db, target["agent_id"])
        actor = binding.member(db, target["agent_id"])
        require(
            all(actor[k] == target[k] for k in ("generation", "epoch", "binding_id")),
            "stale",
            "连线申请之后绑定或控制代次已改变",
        )
        if prev:
            require(
                prev["target_hash"] == fingerprint(team, target["conversation_id"]),
                "linked",
                "已有其他聊天连接，切换前请先解绑",
            )
        else:
            configure(team, db, now, "link_native", {**target, "auto": auto})


def disconnect(team, identity, params, *, directory_team=None):
    rid, data = team._validate({"disconnect": contracts.Disconnect}, "disconnect", params)
    require(identity, "identity", "需要核实原聊天", 403)
    primary = directory_team or team
    directory = primary.store.path if primary is not team else None
    with team.store.transaction(directory=directory) as db:
        actor = authenticate(team, db, identity)
        require(
            data["expected_origin"] in (None, routing.origin_id(db, actor)),
            "stale",
            "当前接线已变，请重新核对",
        )
        routing.reserve_write(db, primary, bool(directory), identity, actor, rid)
        target = {k: actor[k] for k in ("epoch", "binding_id", "generation")}
        target["agent_id"] = actor["id"]
        result = remember(
            db,
            "agent/" + actor["id"],
            rid,
            ["disconnect", target, actor["linked_at"]],
            lambda: configure(team, db, team.clock(), "unlink_native", target, source=actor["id"]),
        )
        team.store.changed(db)
    return result
