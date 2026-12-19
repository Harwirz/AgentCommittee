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


def reserve(team, adapter, *, eligible=None):
    """Only a new position can be notified. Outstanding receipts block this recipient."""
    with team.store.transaction() as db:
        now = team.clock()
        team._expire(db, now)
        return reserve_in(db, team, adapter, now, eligible=eligible)


def reserve_in(db, team, adapter, now, *, eligible=None, inline_binding=None):
    """The external queue and a verified in-turn hook compete for the same position."""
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
        if adapter == "codex":
            active = native.turn_active(row, row["epoch"], now)
            if inline_binding is None and active:
                continue
            if inline_binding is not None and (not active or row["binding_id"] != inline_binding):
                continue
        # A probe must still cover this binding and message at reservation time.
        if eligible is not None and not eligible(row):
            continue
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
        status = "in_turn" if inline_binding else "dispatching"
        db.execute(
            "INSERT INTO native_wakes VALUES(?,?,?,?,?)",
            (notice.message_id, name, notice.position, now, status),
        )
        db.execute("UPDATE native_links SET last_wake=?,status=? WHERE agent_id=?", (now, status, name))
        team.store.changed(db)
        return notice
    return None


_FAILURE_NOTES = {
    "not_local": "Codex 本机队列找不到目标聊天，请核实原窗口",
    "timeout": "Codex 通知超时，请核实原窗口",
    "access": "无法运行 Codex 通知程序，请检查安装与权限",
    "rejected": "Codex 未接受通知，请核实原窗口",
}


def finish(team, notice, success, *, failure=None):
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
                """UPDATE delivery SET state='uncertain',note=?
                 WHERE message_id=? AND recipient=? AND position=? AND state='delivering'""",
                (_FAILURE_NOTES.get(failure, "通知结果未知，请核实原窗口"), *address),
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
        f"AgentCommittee · {project} 有新消息。请用 read_inbox(only={number}) 查收，"
        "用 ack_message 确认，按需回复。"
    )


def _dispatch(program, args, *, diagnose=False):
    try:
        result = subprocess.run(
            [program, *args],
            check=False,
            shell=False,
            timeout=15,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE if diagnose else subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return "timeout"
    except OSError:
        return "access"
    except subprocess.SubprocessError:
        return "unknown"
    if result.returncode == 0:
        return "sent"
    # Keep only a category. CLI diagnostics may include paths and chat IDs.
    error = (result.stderr or b"")[-4096:].lower()
    if any(part in error for part in (b"no rollout found", b"thread not loaded", b"thread not found")):
        return "not_local"
    return "rejected"


def transmit(program, args):
    return _dispatch(program, args) == "sent"


def queue_codex(team, program, checks):
    if not program:
        return

    def eligible(row):
        check = checks.get(row["binding_id"])
        return check and check.status == "local" and check.matches(row)

    entry = reserve(team, "codex", eligible=eligible)
    if entry:
        outcome = _dispatch(
            program,
            [
                "queue",
                "--thread",
                entry.target,
                "--message",
                reminder(team.settings.project_id, entry.message_id),
            ],
            diagnose=True,
        )
        finish(team, entry, outcome == "sent", failure=outcome)
