"""Resolve a communication intent exactly once, before approval and before any notification."""

import hmac
import json
from bisect import bisect_left
from collections import defaultdict

from . import groups
from .errors import require
from .store import digest, encode


def origin_id(db, actor):
    line = db.execute("SELECT id FROM line_slot").fetchone()[0]
    return digest(encode([line, actor["binding_id"], actor["generation"]]))[:32]


def reserve_write(db, primary, attached, identity, actor, rid):
    # This marker and the line write commit or roll back together. Including
    # the verified native origin keeps independent windows' request IDs separate.
    raw = encode(["native-write/v1", identity.source, identity.target, rid]).encode()
    tag = hmac.digest(primary._secret, raw, "sha256").hex()
    origin = origin_id(db, actor)
    schema = "directory" if attached else "main"
    db.execute(
        f"INSERT OR IGNORE INTO {schema}.native_write_receipts SELECT ?,id,? FROM main.line_slot",
        (tag, origin),
    )
    match = db.execute(
        f"SELECT origin FROM {schema}.native_write_receipts WHERE request_tag=?", (tag,)
    ).fetchone()
    require(match and match[0] == origin, "request_conflict", "旧请求属于其他接线，请核实原操作结果")


def check_expected(db, data):
    for name, revision in (data.get("expected_links") or {}).items():
        row = db.execute("SELECT link_revision FROM members WHERE id=?", (name,)).fetchone()
        require(row and row[0] == revision, "stale", "接线状态已变化，请核对当前收件人")
    for name, generation in (data.get("expected_seats") or {}).items():
        m = db.execute("SELECT generation FROM members WHERE id=?", (name,)).fetchone()
        require(m and m[0] == generation, "stale", "收件对话已变化，请刷新并重新核对草稿")
    if data.get("expected_heads"):
        current = groups.revisions(db)
        for group, revision in data["expected_heads"].items():
            require(current.get(group) == revision, "stale", "组长已变更，请核对实际收件人")


def check_person(db, data):
    """A reused storage key alone is no longer an unambiguous personal address."""
    name = data.get("to")
    if not name or name in ("leader", "all") or not groups.expanded(db):
        return
    if data.get("to_type") != "member" and name in {*groups.LABELS, *groups.OFFICES, "heads"}:
        return
    if name not in (data.get("expected_seats") or {}):
        previous = db.execute(
            """SELECT 1 FROM member_terms h JOIN members m ON h.member=m.id
               WHERE m.id=? AND h.generation<>m.generation LIMIT 1""",
            (name,),
        ).fetchone()
        require(not previous, "stale", "这个席位已换过人，请核对名册并附上 expected_seats")


def _head(db, group, heads):
    name = heads[group]["head_id"]
    require(
        name and groups.available(groups._entry(db, name)),
        "unavailable",
        f"{groups.LABELS[group]} 组长未接通、被接管或尚未完成交接，请核对接线",
    )
    return name


def resolve(db, sender, to, *, personal=False, system=False):
    """The returned audience is a set of actual member IDs, never aliases."""
    people = {r[0] for r in db.execute("SELECT id FROM members")}
    grouped = groups.expanded(db)
    roles = set()
    if to == "leader" and not personal:
        require(sender != "leader", "recipient", "请指定收件委员", 422)
        return set(), roles
    if to == "all" and not personal:
        require(not grouped, "audience", "多人连线请点名，或由委员长发给两位组长", 403)
        return people - {sender}, roles
    if not personal and to in {"heads", *groups.OFFICES}:
        require(to not in people, "choice", "旧委员标识与职务冲突，请点名并指定 to_type=member")
        require(to != "heads" or sender == "leader", "audience", "仅委员长可一起联系两位组长", 403)
        roles = set(groups.LABELS) if to == "heads" else {groups.OFFICES[to]}
        heads = groups.offices(db)
        if sender != "leader":
            current = groups._entry(db, sender)
            require(
                current["adapter"] in roles or current["head_id"] == sender,
                "audience",
                "跨组联系须经两位组长，请先联系本组组长",
                403,
            )
        targets = {_head(db, g, heads) for g in roles}
    else:
        require(to in people, "recipient", "请从当前可联系的委员中选择", 422)
        if grouped and not personal and to in groups.LABELS:
            require(
                groups.offices(db)[to]["head_id"] == to,
                "choice",
                "原席位与组长已不同，请用 to_type=member 指定委员或使用组长职务",
            )
            roles.add(to)
        targets = {to}
    for name in targets:
        require(name != sender, "recipient", "请选择其他委员", 422)
        if not system:
            groups.require_route(db, sender, name)
    return targets, roles


def _scope(source, target):
    if "leader" in (source, target):
        return "chair"
    if source not in groups.LABELS or target not in groups.LABELS:
        return "legacy"
    return source if source == target else "cross"


def _signature(rows, heads, name):
    if name == "leader":
        return ("leader", None, "委员长", False)
    m = rows[name]
    group = m["adapter"]
    return (
        group,
        m["member_no"],
        groups.label(group, m["member_no"], m["alias"]),
        heads.get(group, {}).get("head_id") == name,
    )


INSERT = """INSERT INTO message_routes
    (message_id,recipient,scope,sender_no,sender_label,sender_head,recipient_no,recipient_label,
     recipient_head,codex_revision,antigravity_revision) VALUES(?,?,?,?,?,?,?,?,?,?,?)"""


def record(db, mid, sender, targets, roles):
    heads = groups.offices(db)
    multiple = groups.expanded(db)
    rows = {r["id"]: r for r in db.execute("SELECT id,adapter,member_no,alias FROM members")}
    source, *author = _signature(rows, heads, sender)
    for name in sorted(targets or {"leader"}):
        dest, *recipient = _signature(rows, heads, name)
        scope = _scope(source, dest)
        relevant = {dest} & roles
        if scope == "cross" and multiple:
            relevant.update(groups.LABELS)
        stamps = [heads[g]["head_revision"] if g in relevant else None for g in groups.LABELS]
        db.execute(INSERT, (mid, name, scope, *author, *recipient, *stamps))


def backfill(db):
    """Migrate only evidenced identities. Delivery generation may belong to a later handoff."""
    if not db.execute("SELECT 1 FROM messages LIMIT 1").fetchone():
        return
    adapters = {r[0]: r[1] for r in db.execute("SELECT id,adapter FROM members")}
    adapters["leader"] = "leader"
    numbers = {
        (r["member"], r["generation"]): r["member_no"] for r in db.execute("SELECT * FROM member_terms")
    }
    # after_seq is the last message before this change. A later recipient may
    # have inherited a message, so a delivery alone cannot attest its original owner.
    changes = defaultdict(list)
    for r in db.execute(
        """SELECT member,after_seq,generation FROM seat_events
           WHERE action IN ('connect','reconnect','join','replace','release','end','unbind')
           ORDER BY after_seq,n"""
    ):
        changes[r["member"]].append((r["after_seq"], r["generation"]))
    actual = defaultdict(set)
    for r in db.execute("SELECT message_id,recipient FROM delivery"):
        actual[r["message_id"]].add(r["recipient"])
    for r in db.execute("SELECT message_id,recipients FROM message_approvals"):
        actual[r["message_id"]].update(json.loads(r["recipients"]))
    for m in db.execute("SELECT seq,id,sender,audience,sender_generation FROM messages"):
        mid = m["id"]
        people = actual[mid]
        if not people and m["audience"] in adapters:
            people.add(m["audience"])
        source = adapters.get(m["sender"])
        n = numbers.get((m["sender"], m["sender_generation"]))
        for target in people:
            dest = adapters.get(target)
            events = changes[target]
            idx = bisect_left(events, m["seq"], key=lambda item: item[0])
            dest_no = numbers.get((target, events[idx - 1][1])) if idx else None
            db.execute(
                INSERT,
                (
                    mid,
                    target,
                    _scope(source, dest),
                    n,
                    groups.label(source, n) if n else None,
                    None,
                    dest_no,
                    groups.label(dest, dest_no) if dest_no else None,
                    None,
                    None,
                    None,
                ),
            )
    if groups.expanded(db):
        seal(db)


def seal(db):
    """Pin pre-expansion cross-group traffic to the original two offices."""
    revs = groups.revisions(db)
    db.execute(
        """UPDATE message_routes SET codex_revision=COALESCE(codex_revision,?),
           antigravity_revision=COALESCE(antigravity_revision,?)
           WHERE scope='cross' AND stale=0""",
        (revs["codex"], revs["antigravity"]),
    )


def isolate_new_slot(db, name, now):
    """Old static rosters could direct mail and root assignments to unused extra slots."""
    db.execute(
        """UPDATE message_routes SET stale=1 WHERE recipient=? AND message_id IN
           (SELECT id FROM messages WHERE kind NOT IN ('probe','handoff'))""",
        (name,),
    )
    db.execute(
        """UPDATE delivery SET state='invalid',note='入组前的原始记录，未投递'
           WHERE recipient=? AND state='queued' AND message_id IN
           (SELECT message_id FROM message_routes WHERE recipient=? AND stale=1)""",
        (name, name),
    )
    db.execute(
        """UPDATE message_approvals SET state='invalid',decided_at=?,reason='原席位尚未入组'
           WHERE state='pending' AND message_id IN
           (SELECT message_id FROM message_routes WHERE recipient=? AND stale=1)""",
        (now, name),
    )
    db.execute("UPDATE versions SET assignee_generation=0 WHERE assignee=?", (name,))
    db.execute("UPDATE versions SET reviewer_generation=0 WHERE reviewer=?", (name,))


def freeze(db, now, reason, *, group=None, endpoint=None, revoked=False):
    """Retire only affected routes, including pending approvals. Never move another delivery."""
    if group:
        match = "codex_revision" if group == "codex" else "antigravity_revision"
        db.execute(f"UPDATE message_routes SET stale=1 WHERE stale=0 AND {match} IS NOT NULL")
    else:
        db.execute(
            """UPDATE message_routes SET stale=1 WHERE stale=0
               AND (codex_revision IS NOT NULL OR antigravity_revision IS NOT NULL)
               AND (recipient=? OR message_id IN (SELECT id FROM messages WHERE sender=?))""",
            (endpoint, endpoint),
        )
    db.execute(
        """UPDATE message_approvals SET state='invalid',decided_at=?,reason=?
           WHERE state='pending' AND message_id IN (SELECT message_id FROM message_routes WHERE stale=1)""",
        (now, reason),
    )
    db.execute(
        """UPDATE delivery SET state=CASE WHEN ? AND recipient=? AND state='queued'
               THEN 'invalid' ELSE 'uncertain' END,note=?
           WHERE state IN ('queued','delivering') AND EXISTS(
             SELECT 1 FROM message_routes r WHERE r.message_id=delivery.message_id
               AND r.recipient=delivery.recipient AND r.stale=1)""",
        (revoked, endpoint, reason + "，请核对后重新发起"),
    )


def validate_approval(db, mid, targets):
    if not groups.expanded(db):
        return
    sender = db.execute("SELECT sender FROM messages WHERE id=?", (mid,)).fetchone()[0]
    frozen = {
        r[0] for r in db.execute("SELECT recipient FROM message_routes WHERE message_id=?", (mid,))
    }
    require(frozen == set(targets), "stale", "原收件人不完整，请重新核对")
    for name in targets:
        groups.require_retry(db, mid, name)
        groups.require_route(db, sender, name)


def decorate(messages, rows):
    """Use send-time labels even after a rename, transfer or reassignment."""
    items = {m["id"]: m for m in messages}
    for row in rows:
        m = items.get(row["message_id"])
        if m is None:
            continue
        m["scope"] = row["scope"]
        m["sender_no"] = row["sender_no"]
        m["sender_label"] = row["sender_label"]
        m["sender_head"] = row["sender_head"]
        name = row["recipient"]
        m.setdefault("recipient_labels", {})[name] = row["recipient_label"]
        m.setdefault("recipient_numbers", {})[name] = row["recipient_no"]
    return messages
