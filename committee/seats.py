"""Chair-controlled native seat changes. All mutations use the line transaction."""

import json
import secrets

from pydantic import Field

from . import binding, groups, mail, rules
from .contracts import Key, LinkTarget, Number
from .errors import require
from .store import encode


class Seat(LinkTarget):
    version: Number


class Release(Seat):
    reason: str = Field(default="", max_length=240)
    summary: str = Field(default="", max_length=4000)
    references: list[Key] = Field(default_factory=list, max_length=8)


class Replace(Release):
    proposal: Key
    remind: bool = False
    auto: bool = True


class Transfer(Seat):
    message_id: Key
    forward: bool


ACTIONS = {"release_seat": Release, "replace_seat": Replace, "transfer_mail": Transfer}


def log(
    db,
    now,
    name,
    action,
    *,
    actor="leader",
    old=None,
    new=None,
    before=None,
    after=None,
    reason=None,
    message=None,
):
    db.execute(
        """INSERT INTO seat_events(at,after_seq,member,actor,action,previous_generation,
               generation,old_suffix,suffix,reason,message_id)
        VALUES(?,COALESCE((SELECT max(seq) FROM messages),0),?,?,?,?,?,?,?,?,?)""",
        (now, name, actor, action, old, new, before, after, reason, message),
    )


def suffix(db, name):
    row = db.execute(
        """SELECT COALESCE(suffix,old_suffix) FROM seat_events WHERE member=? AND action IN
        ('connect','reconnect','replace','join','disconnect') ORDER BY n DESC LIMIT 1""",
        (name,),
    ).fetchone()
    return row[0] if row else None


def term(db, name):
    return db.execute("SELECT * FROM seat_terms WHERE member=?", (name,)).fetchone()


def applications(db, line_id):
    return [
        dict(row)
        for row in db.execute(
            """SELECT n,at,member,suffix,replacing,action FROM seat_applications
        WHERE proposal IN (SELECT proposal FROM seat_applications WHERE line_id=?) ORDER BY n""",
            (line_id,),
        )
    ]


def requested(db, now, proposal, targets):
    for t in targets:
        candidates = list(t.get("candidates", {}))
        lid = candidates[0] if len(candidates) == 1 else t.get("line_id")
        db.execute(
            """INSERT INTO seat_applications(at,line_id,proposal,member,suffix,replacing,action)
            VALUES(?,?,?,?,?,?,'requested')""",
            (now, lid, proposal, t["agent_id"], t["conversation_id"][-8:], bool(t.get("replace"))),
        )


def decided(db, now, prefix, proposal, selected, approved):
    # A request with several possible lines has no owner until the chair chooses.
    table = prefix + "seat_applications"
    db.execute(
        f"""INSERT INTO {table}(at,line_id,proposal,member,suffix,replacing,action)
        SELECT ?,COALESCE(?,line_id),proposal,member,suffix,replacing,?
        FROM {table} WHERE proposal=? AND action='requested'""",
        (now, selected if approved else None, "approved" if approved else "declined", proposal),
    )


def cancel_request(db, now, prefix, proposal, reason):
    table = prefix + "seat_applications"
    db.execute(
        f"""INSERT INTO {table}(at,line_id,proposal,member,suffix,replacing,action)
        SELECT ?,line_id,proposal,member,suffix,replacing,? FROM {table}
        WHERE proposal=? AND action='requested'""",
        (now, reason, proposal),
    )
    db.execute(f"DELETE FROM {prefix}link_requests WHERE id=?", (proposal,))


def end_applications(db, now, prefix, lid):
    pending = db.execute(
        f"""SELECT DISTINCT r.id, r.expires FROM {prefix}link_requests r
        JOIN {prefix}seat_applications a ON a.proposal=r.id WHERE a.line_id=?""",
        (lid,),
    ).fetchall()
    for row in pending:
        cancel_request(db, now, prefix, row["id"], "expired" if row["expires"] <= now else "closed")


def check(db, data):
    slot = db.execute("SELECT * FROM line_slot").fetchone()
    require(
        not slot["detached"] and slot["version"] == data["version"], "stale", "连线已变，请刷新后核对"
    )
    row = binding.member(db, data["agent_id"])
    require(
        all(row[k] == data[k] for k in ("binding_id", "generation", "epoch")),
        "stale",
        "席位或控制代次已变，请刷新后核对",
    )
    return row


def references(db, name, ids, now, *, preparing=False):
    items = []
    generation = binding.member(db, name)["generation"] if preparing else None
    for mid in ids:
        row = db.execute(
            """SELECT m.id,m.seq,m.sender,m.sent_at,m.body,m.kind,m.task_id,m.version
               FROM messages m LEFT JOIN message_approvals a ON a.message_id=m.id
               LEFT JOIN delivery d ON d.message_id=m.id AND d.recipient=?
               WHERE m.id=? AND (a.state IS NULL OR a.state='approved')
               AND (m.expires IS NULL OR m.expires>?) AND m.kind NOT IN ('probe','handoff')
               AND ((m.sender=? AND (? IS NULL OR m.sender_generation=?))
                    OR (d.state='acked' AND (? IS NULL OR d.generation=?)))""",
            (name, mid, now, name, generation, generation, generation, generation),
        ).fetchone()
        if preparing:
            require(row, "reference", "只可引用本席位已发出或确认收件且仍有效的消息")
        if row:
            items.append(dict(row))
    return items


def release(db, now, data, row, old_suffix):
    name = row["id"]
    require(row["binding_id"] and row["target_hash"], "seat", "请选择已绑定的原聊天")
    require(row["control"] == "team" and not row["busy"], "control", "请先结束接管或忙碌状态")
    require(
        not db.execute(
            """SELECT 1 FROM delivery WHERE recipient=? AND state IN ('claimed','delivering','uncertain')""",
            (name,),
        ).fetchone(),
        "receipt",
        "请先在未决事项核实在途投递，避免重复执行",
    )
    require(
        not db.execute(
            "SELECT 1 FROM jobs WHERE owner=? AND state IN ('running','unknown')", (name,)
        ).fetchone(),
        "job",
        "请先核实该成员的运行中或状态未知作业",
    )
    db.execute(
        """UPDATE delivery SET state='invalid',note='原席位已解除，交接提醒失效'
                  WHERE recipient=? AND state='queued' AND message_id IN
                  (SELECT reminder FROM seat_terms WHERE member=?)""",
        (name, name),
    )
    ids = list(dict.fromkeys(data["references"]))
    references(db, name, ids, now, preparing=True)
    groups.releasing(db, now, name)
    db.execute(
        """INSERT OR REPLACE INTO seat_terms(member,handoff_id,status,cutoff,summary,refs,prepared_at,
                                          wake_enabled,prior_wake)
           VALUES(?,?,'vacant',COALESCE((SELECT max(seq) FROM messages),0),?,?,?,
                  COALESCE((SELECT auto FROM native_links WHERE agent_id=?),0),
                  (SELECT max(notified) FROM native_wakes WHERE recipient=?))""",
        (name, "H-" + secrets.token_hex(12), data["summary"].strip(), encode(ids), now, name, name),
    )
    db.execute(
        """INSERT OR IGNORE INTO seat_mail SELECT message_id,recipient FROM delivery
           WHERE recipient=? AND state='queued'""",
        (name,),
    )
    db.execute(
        """UPDATE tasks SET state='pending',accepted_generation=NULL,accepted_epoch=NULL,
           reason='席位已变更，等待接任者重新接受',updated_at=?,deadline=NULL
           WHERE assignee=? AND state='running'""",
        (now, name),
    )
    binding.revoke(db, name)
    db.execute("UPDATE members SET epoch=epoch+1 WHERE id=?", (name,))
    db.execute("UPDATE line_slot SET version=version+1")
    if not data.get("proposal"):
        log(db, now, name, "release", old=row["generation"], before=old_suffix, reason=data["reason"])


def connected(db, now, row, tail, *, replacing=False, reconnect=False):
    name = row["id"]
    prior = term(db, name)
    if prior and prior["status"] == "vacant":
        # Include mail written while vacant, even if approved after the new binding.
        db.execute(
            """UPDATE seat_terms SET status='waiting',cutoff=COALESCE((SELECT max(seq) FROM messages),0)
            WHERE member=?""",
            (name,),
        )
        if replacing:
            return
        action = "join"
    else:
        action = "reconnect" if reconnect else "connect"
    log(db, now, name, action, new=row["generation"], after=tail)


def transfer(db, now, data, row):
    name, mid = row["id"], data["message_id"]
    item = db.execute(
        """SELECT m.*,t.version AS current_version,t.state AS task_state FROM seat_mail h
         JOIN messages m ON m.id=h.message_id LEFT JOIN tasks t ON t.id=m.task_id
         WHERE h.message_id=? AND h.recipient=?""",
        (mid, name),
    ).fetchone()
    require(item, "transfer", "这条交接消息已处理或已失效")
    if data["forward"]:
        groups.require_retry(db, mid, name)
        if item["task_id"] and groups.expanded(db):
            from . import tasks

            tasks.find(db, item["task_id"], name)
        require(row["binding_id"] and row["control"] == "team", "seat", "请先确认接任的对话并结束接管")
        require(not item["expires"] or item["expires"] > now, "expired", "该消息已过期")
        if item["task_id"]:
            require(
                item["version"] == item["current_version"]
                and item["task_state"] not in ("completed", "cancelled", "blocked"),
                "version",
                "原任务已结束、阻塞或换版",
            )
        db.execute("UPDATE project SET queue_head=queue_head+1")
        db.execute(
            """UPDATE delivery SET position=(SELECT queue_head FROM project),note='委员长确认交接'
            WHERE message_id=? AND recipient=? AND state='queued'""",
            (mid, name),
        )
        db.execute("DELETE FROM seat_mail WHERE message_id=? AND recipient=?", (mid, name))
    else:
        db.execute(
            """UPDATE delivery SET state='invalid',note='委员长选择保留记录，不交接'
            WHERE message_id=? AND recipient=? AND state='queued'""",
            (mid, name),
        )
    log(db, now, name, "forward" if data["forward"] else "discard", new=row["generation"], message=mid)


def remind(db, now, name):
    """One numbered chair reminder, no summary or other content on the wake path."""
    row = term(db, name)
    require(
        row and row["status"] == "waiting" and not row["reminder"],
        "handoff",
        "接任状态已变化，请核对当前席位",
    )
    link = db.execute("SELECT auto FROM native_links WHERE agent_id=?", (name,)).fetchone()
    if not link or not link["auto"]:
        return {}
    receipt = mail.enqueue(
        db,
        now,
        "leader",
        name,
        "请先确认本条收件，用 sync 阅读交接和准则。核对后用新请求号调用 sync，accept_handoff 填 handoff.id。"
        "只汇报交接情况，勿自行执行旧任务。",
        kind="handoff",
    )
    db.execute("UPDATE seat_terms SET reminder=? WHERE member=?", (receipt["message_id"], name))
    return {"delivery_status": "queued", "handoff_reminder": True}


def gate(db, actor, action, data, direct):
    entry = term(db, actor["id"])
    if entry and entry["status"] != "active":
        # The ordinary inbox, old queued work, and other numbers stay closed.
        if (
            direct
            and entry["reminder"]
            and (
                (action == "read_inbox" and data["only"] == entry["reminder"])
                or (action == "ack_message" and data["message_id"] == entry["reminder"])
            )
        ):
            return
        require(
            action in ("sync", "get_rules", "hold_self", "request_resume", "list_members"),
            "handoff_required",
            "请先用 sync 阅读交接，再用 sync 的 accept_handoff 确认交接",
        )


def sync(db, actor, now, token, direct, include):
    name = actor["id"]
    entry = term(db, name)
    if token:
        require(
            direct and entry and token == entry["handoff_id"] and entry["status"] != "vacant",
            "stale",
            "交接已变更，请重新同步",
        )
        if entry["status"] == "waiting":
            require(
                entry["seen_epoch"] == actor["epoch"], "handoff_required", "请先用 sync 阅读本次交接"
            )
            rules.before_write(db, actor, "accept_handoff")
            db.execute(
                "UPDATE seat_terms SET status='active',accepted_at=? WHERE member=?", (now, name)
            )
            # A manual confirmation can arrive before the reminder. Retire only
            # this control notice, without fabricating a receipt for it.
            db.execute(
                """UPDATE delivery SET state='invalid',note='已确认交接，无需继续提醒'
                WHERE recipient=? AND message_id=? AND state NOT IN ('invalid','acked')""",
                (name, entry["reminder"]),
            )
            log(db, now, name, "accept", actor=name, new=actor["generation"])
        return {"handoff_accepted": True}
    if not entry or entry["status"] == "vacant" or (entry["status"] == "active" and not include):
        return {}
    require(direct, "native_identity", "请在新接入的原聊天中核对交接")
    if entry["status"] == "waiting":
        db.execute("UPDATE seat_terms SET seen_epoch=? WHERE member=?", (actor["epoch"], name))
    return {
        "handoff": {
            "status": entry["status"],
            "id": entry["handoff_id"],
            "summary": entry["summary"],
            "references": references(db, name, json.loads(entry["refs"]), now),
        },
        "next": "核对交接摘要、所引历史和准则。用新的 request_id 调用 sync，accept_handoff 填交接 id。确认交接不代表接受任务或获得额外权限。"
        if entry["status"] == "waiting"
        else "这是已确认的交接记录。以最新任务和准则为准，勿重复执行旧工作。",
    }
