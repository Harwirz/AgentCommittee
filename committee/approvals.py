"""Per-line moderation of member correspondence, inside the mail transaction."""

import json

from .errors import require
from .store import encode


def set_mode(db, data):
    # An old browser tab must not undo an intervening policy change.
    changed = db.execute(
        """UPDATE project SET approval_mode=?,approval_revision=approval_revision+1
           WHERE approval_revision=?""",
        (data["mode"], data["expected_revision"]),
    ).rowcount
    require(changed, "stale", "审批设置已经变化，请刷新后再选择")
    return {"approval_mode": data["mode"], "approval_revision": data["expected_revision"] + 1}


def submit(db, mid, targets):
    if db.execute("SELECT approval_mode FROM project").fetchone()[0] == "auto":
        return False
    # Freeze the audience now. Adding a member cannot expand an old broadcast.
    db.execute(
        "INSERT INTO message_approvals(message_id,recipients) VALUES(?,?)",
        (mid, encode(sorted(targets))),
    )
    return True


def decide(db, now, mid, approve):
    """Resolve once. The caller issues deliveries only for the returned audience."""
    row = db.execute(
        """SELECT a.recipients,m.sender_generation,m.expires,m.task_id,m.version,
                  s.generation,s.control,t.version AS current_version,t.state
           FROM message_approvals a JOIN messages m ON m.id=a.message_id
           JOIN members s ON s.id=m.sender LEFT JOIN tasks t ON t.id=m.task_id
           WHERE a.message_id=? AND a.state='pending'""",
        (mid,),
    ).fetchone()
    require(row, "approval", "消息已处理或已失效，请查看最新队列")
    if approve:
        require(row["generation"] == row["sender_generation"], "stale", "发件人已换绑")
        require(row["control"] == "team", "held", "发件人已被接管，请恢复后再通过")
        require(row["expires"] is None or row["expires"] > now, "expired", "消息已过期")
        if row["task_id"]:
            require(
                row["version"] == row["current_version"]
                and row["state"] not in ("completed", "cancelled"),
                "version",
                "任务已结束或换版，不能再放行",
            )
    db.execute(
        "UPDATE message_approvals SET state=?,decided_at=? WHERE message_id=?",
        ("approved" if approve else "rejected", now, mid),
    )
    return json.loads(row["recipients"]) if approve else []


def expire(db, now):
    return db.execute(
        """UPDATE message_approvals SET state='invalid',decided_at=?,reason='消息已过期'
           WHERE state='pending' AND EXISTS
           (SELECT 1 FROM messages WHERE id=message_id AND expires<=?)""",
        (now, now),
    ).rowcount


def invalidate_task(db, task_id, reason):
    db.execute(
        """UPDATE message_approvals SET state='invalid',decided_at=committee_now(),reason=?
           WHERE state='pending' AND message_id IN (SELECT id FROM messages WHERE task_id=?)""",
        (reason, task_id),
    )


def recent(db, actor):
    return [
        dict(r)
        for r in db.execute(
            """SELECT a.message_id,a.state,a.decided_at
               FROM message_approvals a JOIN messages m ON m.id=a.message_id
               WHERE m.sender=? AND m.sender_generation=?
               ORDER BY COALESCE(a.decided_at,m.sent_at) DESC,m.seq DESC LIMIT 10""",
            (actor["id"], actor["generation"]),
        )
    ]


def history(db):
    return [
        dict(r)
        for r in db.execute(
            """SELECT m.*,a.state AS approval,a.decided_at AS approval_at,a.reason AS approval_reason
               FROM messages m LEFT JOIN message_approvals a ON a.message_id=m.id ORDER BY m.seq"""
        )
    ]
