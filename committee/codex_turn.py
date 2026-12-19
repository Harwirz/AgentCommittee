"""An opt-in, number-only handoff at a native Codex tool boundary."""

import time
from typing import Literal

from pydantic import Field

from . import native, wake
from .config import Strict
from .contracts import Key
from .errors import require
from .store import digest

QUICK_MS = 15_000
ACTIVE_SECONDS = 180
# Leave headroom for MCP transport within the plugin's one-second timeout.
HANDOFF_BUDGET = 0.75
SLEEP_TOOLS = {"clocksleep", "clock.sleep", "clock__sleep"}


class Checkpoint(Strict):
    """内部插件事件。仅供 Codex 钩子调用，模型不要主动调用。"""

    stage: Literal["UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "Interrupt"]
    session: Key
    turn: Key
    tool: str | None = Field(default=None, max_length=48)
    duration_ms: int | None = Field(default=None, ge=1, le=43_200_000, strict=True)


def handle(team, identity, event, deadline=None):
    # Only the authenticated socket peer and MCP metadata select a conversation.
    # The hook session (which may be a parent) is a consistency check, never an address.
    require(identity.source == "codex" and event.session == identity.target, "identity", "会话不符")
    entering_sleep = event.stage == "PreToolUse"
    if entering_sleep:
        require(event.tool in SLEEP_TOOLS and event.duration_ms, "tool", "仅支持时钟休眠")
    elif event.tool is not None or event.duration_ms is not None:
        return {}

    with team.store.transaction() as db:
        if deadline is not None and time.monotonic() >= deadline:
            return {}
        actor = native.authenticate(team, db, identity)
        member = actor["id"]
        link = native.link_for(db, member)
        mode = link["turn_mode"]
        if mode == "queue" or not link["auto"]:
            return {}
        now = team.clock()
        key = digest(event.turn)
        if event.stage in ("Stop", "Interrupt"):
            if link["turn_key"] == key:
                db.execute(
                    """UPDATE native_links SET turn_key=NULL,turn_epoch=NULL,turn_until=NULL
                       WHERE agent_id=?""",
                    (member,),
                )
                team.store.changed(db)
            return {}
        if (
            actor["control"] != "team"
            or actor["busy"]
            or db.execute("SELECT paused FROM project").fetchone()[0]
        ):
            return {}
        active = native.turn_active(link, actor["epoch"], now)
        if active and link["turn_key"] != key and event.stage != "UserPromptSubmit":
            return {}
        if link["turn_key"] == key and link["turn_epoch"] != actor["epoch"]:
            return {}

        # Hold the normal queue only while the original chat is checking in.
        # A lost Stop, a crashed client or an untrusted plugin must not strand mail.
        db.execute(
            """UPDATE native_links SET turn_key=?,turn_epoch=?,turn_until=?,hook_seen=?
               WHERE agent_id=?""",
            (key, actor["epoch"], now + ACTIVE_SECONDS, now, member),
        )
        if not active or link["turn_key"] != key:
            team.store.changed(db)
        if event.stage == "UserPromptSubmit" or (entering_sleep and mode != "quick"):
            return {}
        team._expire(db, now)
        notice = wake.reserve_in(db, team, "codex", now, inline_binding=actor["binding_id"])
        out = {}
        if notice:
            require(notice.target == identity.target, "identity", "原聊天地址已变化")
            out["additionalContext"] = wake.reminder(team.settings.project_id, notice.message_id)
        # A blocked delivery prevents all further notifications. Let the
        # user's original sleep stand until the outstanding issue clears.
        if (
            entering_sleep
            and not notice
            and (
                not native.link_for(db, member)["auto"]
                or db.execute(
                    """SELECT 1 FROM delivery WHERE recipient=?
                   AND state IN ('delivering','claimed','uncertain')""",
                    (member,),
                ).fetchone()
            )
        ):
            return {}
        if entering_sleep:
            # Only this exact local clock tool can be shortened. Never wait inside
            # a hook. Native sleep remains interruptible by a user message.
            desired = 1 if notice else QUICK_MS
            if event.duration_ms > desired:
                out.update(permissionDecision="allow", updatedInput={"duration_ms": desired})
                if not notice:
                    out["additionalContext"] = (
                        f"本次休眠为快速收件分段，原计划 {event.duration_ms / 1000:g} 秒。"
                        "请按实际经过时间和用户最新指令继续原任务。无来信时不报告检查，不主动轮询。"
                    )
        # Roll back a slow reservation instead of recording a late hook as delivered.
        require(deadline is None or time.monotonic() < deadline, "timeout", "本轮通知超时")
        return {"hookSpecificOutput": {"hookEventName": event.stage, **out}} if out else {}
