"""Durable per-recipient delivery. Call only inside the caller's transaction."""

import secrets

from . import approvals, groups, routing
from .errors import require


def uid(prefix):
    return prefix + "-" + secrets.token_hex(6)


def next_position(db):
    db.execute("UPDATE project SET queue_head=queue_head+1")
    return db.execute("SELECT queue_head FROM project").fetchone()[0]


def enqueue(
    db,
    now,
    sender,
    to,
    body,
    *,
    kind="message",
    reply_to=None,
    task_id=None,
    version=None,
    expires_in=None,
    workflow=False,
    to_type=None,
):
    system = kind in ("handoff", "probe")
    targets, roles = routing.resolve(
        db,
        sender,
        to,
        personal=to_type == "member" or (workflow and to not in ("all", "leader")) or system,
        system=system,
    )
    if task_id and not workflow:
        from . import tasks

        tasks.require_audience(db, task_id, version, sender, targets)
    mid = uid("M")
    db.execute(
        """INSERT INTO messages(id,sent_at,sender,audience,kind,body,reply_to,task_id,version,expires,sender_generation)
        VALUES(?,?,?,?,?,?,?,?,?,?,(SELECT generation FROM members WHERE id=?))""",
        (
            mid,
            now,
            sender,
            to,
            kind,
            body,
            reply_to,
            task_id,
            version,
            now + expires_in if expires_in else None,
            sender,
        ),
    )
    routing.record(db, mid, sender, targets, roles)
    if targets and sender != "leader" and not workflow and approvals.submit(db, mid, targets):
        return {
            "message_id": mid,
            "delivery_status": "pending_approval",
            "next": "等待委员长审批，尚未投递。无需重发或轮询，sync 可查看近期审批结果。",
        }
    return release(db, mid, targets)


def release(db, mid, targets):
    # Allocate on release so a recipient with an advanced cursor cannot miss it.
    position = next_position(db)
    db.executemany(
        "INSERT INTO delivery(message_id,recipient,position) VALUES(?,?,?)",
        [(mid, r, position) for r in targets],
    )
    result = {"message_id": mid, "delivery_status": "queued" if targets else "leader_visible"}
    if db.execute("SELECT 1 FROM seat_mail WHERE message_id=?", (mid,)).fetchone():
        result.update(
            handoff_pending=True, next="消息已留待委员长确认交接，尚未交给新对话。请勿重复发送。"
        )
    return result


def decide(db, now, data):
    mid = data["message_id"]
    targets = approvals.decide(db, now, mid, data["approve"])
    if not targets:
        return {"message_id": mid, "delivery_status": "rejected"}
    routing.validate_approval(db, mid, targets)
    return release(db, mid, targets)


def reply_target(db, actor, message_id, now):
    if actor != "leader":
        receipt = db.execute(
            """SELECT d.state FROM delivery d JOIN members m ON m.id=d.recipient
            WHERE message_id=? AND recipient=? AND d.generation=m.generation""",
            (message_id, actor),
        ).fetchone()
        require(receipt and receipt["state"] in ("claimed", "acked"), "message", "消息不可用", 404)
    msg = db.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()
    require(msg, "message", "消息不可用", 404)
    if actor == "leader":
        require(
            not db.execute(
                "SELECT 1 FROM message_approvals WHERE message_id=? AND state<>'approved'",
                (message_id,),
            ).fetchone(),
            "approval",
            "尚未放行的消息不能引用回复",
        )
    require(not msg["expires"] or msg["expires"] > now, "expired", "消息已过期")
    if groups.expanded(db) or msg["audience"] in {"heads", *groups.OFFICES}:
        if actor != "leader":
            groups.require_retry(db, message_id, actor)
        if actor == msg["sender"]:
            recipients = db.execute(
                "SELECT recipient,stale,recipient_no FROM message_routes WHERE message_id=?",
                (message_id,),
            ).fetchall()
            require(len(recipients) == 1, "audience", "请新建消息并确认收件人，不能重新广播")
            require(not recipients[0]["stale"], "stale", "原收件权限已变化，请重新发起")
            target = recipients[0]["recipient"]
            require(
                target == "leader"
                or groups._entry(db, target)["member_no"] == recipients[0]["recipient_no"],
                "stale",
                "原收件人已变化，请重新选择",
            )
        else:
            target = msg["sender"]
            require(
                target == "leader"
                or groups._entry(db, target)["generation"] == msg["sender_generation"],
                "stale",
                "原发件人已更换，请核对后重新发起",
            )
    elif msg["audience"] == "all":
        target = "all"
    elif actor == msg["sender"]:
        target = msg["audience"]
    else:
        target = msg["sender"]
    return target, msg["task_id"], msg["version"]


def recover(db):
    # A restart also ends the exception for prompts already past their deadline.
    db.execute("UPDATE native_wakes SET status='sent' WHERE status='awaiting_read'")
    db.execute("UPDATE native_wakes SET status='in_turn' WHERE status='turn_late'")
    db.execute("UPDATE native_wakes SET status='pushed' WHERE status='push_late'")
    return db.execute("""UPDATE delivery SET state='uncertain',note='服务重启，先核对接收情况'
                      WHERE state IN ('delivering','claimed')""").rowcount


def expire(db, now, receipt_seconds):
    changed = db.execute(
        """UPDATE delivery SET state=CASE WHEN state='queued' THEN 'invalid' ELSE 'uncertain' END,note='已过期'
        WHERE state IN ('queued','claimed','delivering')
        AND message_id IN (SELECT id FROM messages WHERE expires<=?)""",
        (now,),
    ).rowcount
    # A busy chat can outlast the receipt window. Sidecar gets this exception
    # only for the current handoff number, never for ordinary work. A failure,
    # interrupted delivery or previous claim cannot qualify.
    db.execute(
        """UPDATE native_wakes SET status=CASE status
              WHEN 'in_turn' THEN 'turn_late' WHEN 'pushed' THEN 'push_late'
              ELSE 'awaiting_read' END
           WHERE (message_id,recipient,position) IN (
             SELECT d.message_id,d.recipient,d.position FROM delivery d
             JOIN members m ON m.id=d.recipient
             WHERE d.state='delivering' AND d.claimed_at IS NULL AND d.notified_at<=?
               AND (m.adapter='codex' OR (m.adapter='antigravity' AND EXISTS (
                 SELECT 1 FROM seat_terms s WHERE s.member=d.recipient
                   AND s.status='waiting' AND s.reminder=d.message_id
               )))
           ) AND status IN ('sent','in_turn','pushed')""",
        (now - receipt_seconds,),
    )
    return (
        changed
        + db.execute(
            """UPDATE delivery SET state='uncertain',note='超过回执期限，请核实'
        WHERE (state='claimed' AND claimed_at<=?) OR (state='delivering' AND notified_at<=?)""",
            (now - receipt_seconds, now - receipt_seconds),
        ).rowcount
    )


def claim(db, actor, after, limit, now, only=None):
    # A late numbered prompt may complete its original first read. This never
    # releases an uncertain item into a general poll or wakes the chat again.
    late = None
    # Only a verified native identity includes linked_at. A ticket returns a
    # bare members row and cannot use this path.
    linked_at = dict(actor).get("linked_at") if only else None
    if linked_at is not None:
        late = db.execute(
            """SELECT d.position FROM delivery d JOIN native_wakes w
               USING(message_id,recipient,position)
               JOIN messages m ON m.id=d.message_id LEFT JOIN tasks t ON t.id=m.task_id
               WHERE d.recipient=? AND d.message_id=? AND d.state='uncertain'
               AND w.status IN ('awaiting_read','turn_late','push_late') AND d.claimed_at IS NULL
               AND d.generation=? AND d.epoch=? AND w.notified>=?
               AND (m.task_id IS NULL OR t.state NOT IN ('blocked','cancelled','completed')
                    OR m.kind IN ('cancel','close'))""",
            (actor["id"], only, actor["generation"], actor["epoch"], linked_at),
        ).fetchone()
    rows = db.execute(
        """SELECT m.id,d.position FROM ready_delivery d JOIN messages m ON m.id=d.message_id
        LEFT JOIN tasks t ON t.id=m.task_id
        WHERE d.recipient=? AND (d.state='queued' OR
            (d.state='delivering' AND d.generation=? AND d.epoch=?) OR
            (d.state='uncertain' AND d.position=?))
        AND d.position>? AND (m.expires IS NULL OR m.expires>?)
        AND (? IS NULL OR m.id=?) AND (m.task_id IS NULL OR m.version=t.version)
        ORDER BY d.position LIMIT ?""",
        (
            actor["id"],
            actor["generation"],
            actor["epoch"],
            late[0] if late else None,
            after,
            now,
            only,
            only,
            limit,
        ),
    ).fetchall()
    db.executemany(
        """UPDATE delivery SET state='claimed',generation=?,epoch=?,claimed_at=?,
                  note=CASE WHEN state='uncertain' THEN '原聊天已按原编号领取' ELSE note END
        WHERE message_id=? AND recipient=? AND state IN ('queued','delivering','uncertain')""",
        [(actor["generation"], actor["epoch"], now, m["id"], actor["id"]) for m in rows],
    )
    if late and rows:
        db.execute(
            """UPDATE native_wakes SET status=CASE status
                   WHEN 'turn_late' THEN 'in_turn' WHEN 'push_late' THEN 'pushed'
                   ELSE 'sent' END
               WHERE message_id=? AND recipient=? AND position=?""",
            (only, actor["id"], late[0]),
        )
    return {
        "ids": [m["id"] for m in rows],
        "cursor": rows[-1]["position"] if rows and not only else after,
        "epoch": actor["epoch"],
        "positions": [m["position"] for m in rows],
    }


def ack(db, actor, mid, now):
    receipt = db.execute(
        """SELECT * FROM delivery WHERE message_id=? AND recipient=?""", (mid, actor["id"])
    ).fetchone()
    require(
        receipt
        and receipt["generation"] == actor["generation"]
        and receipt["claimed_at"] is not None
        and receipt["state"] in ("claimed", "acked", "uncertain"),
        "receipt",
        "不能确认其他窗口或尚未领取的消息",
        403,
    )
    db.execute(
        """UPDATE delivery SET state='acked',acked_at=COALESCE(acked_at,?)
        WHERE message_id=? AND recipient=?""",
        (now, mid, actor["id"]),
    )
    return {"message_id": mid, "delivery_status": "acked"}
