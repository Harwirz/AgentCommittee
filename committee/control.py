"""Delivery gates are atomic with dequeue. External work is never stopped by a chat lock."""

from . import approvals, binding, mail, tasks
from .errors import require


def hold(db, now, actor, source):
    name = actor["id"]
    if actor["control"] == "team" or (source == "leader" and actor["holder"] != "leader"):
        db.execute(
            """UPDATE members SET control='holding',epoch=epoch+1,held_at=?,holder=?,
            resume_requested=0 WHERE id=?""",
            (now, source, name),
        )
        db.execute(
            """UPDATE delivery SET state='uncertain',note='接管前已经发出，请核实'
                    WHERE recipient=? AND state IN ('delivering','claimed')""",
            (name,),
        )
        db.execute("UPDATE members SET control='held' WHERE id=?", (name,))
        db.execute(
            "INSERT INTO controls SELECT id,epoch,?,'hold',? FROM members WHERE id=?",
            (source, now, name),
        )
    return {
        "agent_id": name,
        "control": "held",
        "epoch": binding.member(db, name)["epoch"],
        "dispatch_stopped": True,
        "prior_work_stopped": None,
    }


def gate(db, actor, action):
    if action in {"hold_self", "request_resume", "ack_message", "list_members"}:
        return
    require(actor["control"] == "team", "held", "已接管，团队收发暂停")
    if action != "sync":
        require(
            actor["ticket_epoch"] == actor["epoch"],
            "control",
            "控制代次已变，请先调用 sync 核对积压与版本",
        )
    if action == "read_inbox":
        require(not db.execute("SELECT paused FROM project").fetchone()[0], "paused", "全组已暂停派发")


def sync(db, actor):
    name = actor["id"]
    queue = db.execute(
        "SELECT count(*) FROM ready_delivery WHERE recipient=? AND state='queued'", (name,)
    ).fetchone()[0]
    changes = [
        tasks.decode(row)
        for row in db.execute(
            """SELECT id,title,state,assignee,reviewer,version,acceptance FROM tasks
           WHERE (assignee=? OR reviewer=?) AND state NOT IN ('completed','cancelled')
           ORDER BY updated_at DESC""",
            (name, name),
        )
    ]
    receipts = [
        dict(row)
        for row in db.execute(
            """SELECT message_id,state,claimed_at,acked_at FROM delivery
               WHERE recipient=? AND generation=? AND epoch=? AND state IN ('claimed','acked','uncertain')
               ORDER BY position DESC LIMIT 5""",
            (name, actor["generation"], actor["epoch"]),
        )
    ]
    return {
        "agent_id": name,
        "epoch": actor["epoch"],
        "queued": queue,
        "current_tasks": changes,
        "recent_receipts": receipts,
        "recent_approvals": approvals.recent(db, actor),
        "next": "先领取积压并核对当前任务。新收件为空时也要核对未完成事项，已确认消息不会自动重发。不要重复执行已提交的工作。",
    }


def resume(db, now, actor, settings, data):
    name = actor["id"]
    require(actor["control"] == "held", "state", "成员不在接管中")
    choice = data["choice"]
    # Validate the preview inside the same transaction as the bulk operation.
    if choice != "continue" or data["expected_revision"] is not None:
        revision = db.execute("SELECT revision FROM project").fetchone()[0]
        require(
            data["expected_revision"] == revision,
            "preview",
            "请重新打开恢复面板，核对最新积压和任务后再确认",
        )
    require((choice == "reassign") == bool(data["to"]), "recipient", "改派时需指定新成员", 422)
    if choice == "reassign":
        binding.member(db, data["to"])
        require(data["to"] != name, "recipient", "请选择另一位成员", 422)
    service = tasks.Tasks(db, now, settings)
    if choice != "continue":
        assigned = db.execute(
            """SELECT * FROM tasks WHERE assignee=?
            AND state NOT IN ('completed','cancelled') ORDER BY depth""",
            (name,),
        ).fetchall()
        for row in assigned:
            if tasks.find(db, row["id"])["state"] in tasks.FINAL:
                continue
            if choice == "terminate":
                service.admin("cancel", {"task_id": row["id"], "version": row["version"]})
            else:
                reviewer = name if data["to"] == row["reviewer"] else row["reviewer"]
                service.revise(row, {"to": data["to"], "reviewer": reviewer}, "恢复时改派")
    db.execute(
        """UPDATE members SET control='team',epoch=epoch+1,holder=NULL,held_at=NULL,
               resume_requested=0 WHERE id=?""",
        (name,),
    )
    db.execute(
        "INSERT INTO controls SELECT id,epoch,'leader',?,? FROM members WHERE id=?",
        ("resume_" + choice, now, name),
    )
    return {"agent_id": name, "control": "team", "epoch": binding.member(db, name)["epoch"]}


def resolve(db, now, data):
    mid, name = data["message_id"], data["agent_id"]
    row = db.execute(
        """SELECT m.*,d.state FROM messages m JOIN delivery d ON m.id=d.message_id
                WHERE m.id=? AND d.recipient=?""",
        (mid, name),
    ).fetchone()
    require(row and row["state"] == "uncertain", "receipt", "仅处理待核实的投递")
    state = "invalid"
    if data["choice"] == "requeue":
        require(not row["expires"] or row["expires"] > now, "expired", "消息已过期")
        if row["task_id"]:
            current = tasks.current(db, row["task_id"], row["version"])
            require(current["state"] != "blocked", "blocked", "相关任务已阻塞")
        state = "queued"
    db.execute(
        """UPDATE delivery SET state=?,note='组长已核实',generation=NULL,epoch=NULL,claimed_at=NULL,
               notified_at=NULL,position=?
               WHERE message_id=? AND recipient=?""",
        (state, mail.next_position(db), mid, name),
    )
    return {"message_id": mid, "delivery_status": state}


def admin(db, now, settings, action, data):
    if action == "pause":
        db.execute("UPDATE project SET paused=?", (data["paused"],))
        return {"paused": data["paused"]}
    if action == "resolve_delivery":
        return resolve(db, now, data)
    actor = binding.member(db, data["agent_id"])
    require(actor["epoch"] == data["epoch"], "control", "控制代次已变，请刷新状态")
    if action == "hold":
        return hold(db, now, actor, "leader")
    return resume(db, now, actor, settings, data)
