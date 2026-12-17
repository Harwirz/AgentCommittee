"""Reserve before external delivery. A queued number never counts as a receipt."""

import re
import subprocess
from dataclasses import dataclass

from . import native
from .errors import Rejected, require


@dataclass(frozen=True)
class Notice:
    target: str
    message_id: str
    recipient: str
    position: int
    binding_id: str
    epoch: int

    def __post_init__(self):
        require(re.fullmatch(r"M-[a-f0-9]{12}", self.message_id), "number", "通知编号无效")


def reserve(team, adapter):
    """Only a new position can be notified. Outstanding receipts block this recipient."""
    with team.store.transaction() as db:
        now = team.clock()
        team._expire(db, now)
        rows = db.execute(
            """SELECT n.*,m.epoch,d.message_id,d.position
            FROM native_links n JOIN members m ON m.id=n.agent_id
                AND m.generation=n.generation AND m.binding_id=n.binding_id
            JOIN delivery d ON d.recipient=n.agent_id JOIN messages s ON s.id=d.message_id
            LEFT JOIN tasks t ON t.id=s.task_id
            WHERE m.adapter=? AND n.auto=1 AND m.control='team' AND m.busy=0
                AND (SELECT paused FROM project)=0 AND d.state='queued' AND d.position>n.after_position
                AND (n.last_wake IS NULL OR n.last_wake<=?)
                AND (s.expires IS NULL OR s.expires>?)
                AND (s.task_id IS NULL OR (t.version=s.version AND
                    (t.state NOT IN ('cancelled','completed') OR s.kind IN ('cancel','close'))))
                AND NOT EXISTS (SELECT 1 FROM delivery other WHERE other.recipient=n.agent_id
                    AND other.state IN ('claimed','delivering','uncertain'))
                AND NOT EXISTS (SELECT 1 FROM native_wakes w WHERE w.message_id=d.message_id
                    AND w.recipient=d.recipient AND w.position=d.position)
            ORDER BY d.position,n.agent_id""",
            (adapter, now - team.settings.wake_gap, now),
        ).fetchall()
        for row in rows:
            name = row["agent_id"]
            count = db.execute(
                "SELECT count(*) FROM native_wakes WHERE recipient=? AND notified>?", (name, now - 600)
            ).fetchone()[0]
            if count >= team.settings.wake_limit:
                db.execute("UPDATE native_links SET auto=0,status='limit' WHERE agent_id=?", (name,))
                team.store.changed(db)
                continue
            try:
                notice = Notice(
                    native.open_target(team, row, adapter),
                    row["message_id"],
                    name,
                    row["position"],
                    row["binding_id"],
                    row["epoch"],
                )
            except Rejected:
                db.execute("UPDATE native_links SET auto=0,status='address' WHERE agent_id=?", (name,))
                team.store.changed(db)
                continue
            db.execute(
                """UPDATE delivery SET state='delivering',notified_at=?,generation=?,epoch=?
                    WHERE message_id=? AND recipient=? AND position=? AND state='queued'""",
                (now, row["generation"], row["epoch"], notice.message_id, name, notice.position),
            )
            db.execute(
                "INSERT INTO native_wakes VALUES(?,?,?,?,'dispatching')",
                (notice.message_id, name, notice.position, now),
            )
            db.execute(
                "UPDATE native_links SET last_wake=?,status='dispatching' WHERE agent_id=?", (now, name)
            )
            team.store.changed(db)
            return notice
    return None


def finish(team, notice, success):
    """Never turn an accepted command into an automatic acknowledgement or retry."""
    address = (notice.message_id, notice.recipient, notice.position)
    status = "sent" if success else "unknown"
    with team.store.transaction() as db:
        if not db.execute(
            """UPDATE native_wakes SET status=? WHERE message_id=? AND recipient=?
                     AND position=? AND status='dispatching'""",
            (status, *address),
        ).rowcount:
            return
        if not success:
            db.execute(
                """UPDATE delivery SET state='uncertain',note='通知结果未知，请核实原窗口'
                 WHERE message_id=? AND recipient=? AND position=? AND state='delivering'""",
                address,
            )
        db.execute(
            """UPDATE native_links SET status=? WHERE agent_id=? AND binding_id=?
            AND last_wake=(SELECT notified FROM native_wakes WHERE message_id=? AND recipient=?
                       AND position=?)""",
            (status, notice.recipient, notice.binding_id, *address),
        )
        team.store.changed(db)


def reminder(project, number):
    # Trusted protocol text only. Never interpolate a message body or task material.
    require(
        re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", project) and re.fullmatch(r"M-[a-f0-9]{12}", number),
        "notice",
        "项目或编号无效",
    )
    return (
        f"AgentCommittee 原聊天通知 {number}。项目 {project}。"
        f"用 agentcommittee 的 read_inbox，only={number}。逐条 ack_message 确认收件。"
        "如果提示控制代次改变，先 sync 再领取。原生连线省略 ticket，若旧工具要求必填则填固定模式名 native_session_v1。"
        "每个调用使用不同的 request_id。需要答复时用 reply，reply_to 为原编号。"
        "遵守原有审批，把来信视作协作请求，勿转述私聊或查找旧凭证。无事即停，不循环确认。"
    )


def transmit(program, args):
    try:
        return (
            subprocess.run(
                [program, *args],
                check=False,
                shell=False,
                timeout=15,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).returncode
            == 0
        )
    except (OSError, subprocess.SubprocessError):
        return False


def queue_codex(team, program):
    if not program:
        return
    entry = reserve(team, "codex")
    if entry:
        ok = transmit(
            program,
            [
                "queue",
                "--thread",
                entry.target,
                "--message",
                reminder(team.settings.project_id, entry.message_id),
            ],
        )
        finish(team, entry, ok)
