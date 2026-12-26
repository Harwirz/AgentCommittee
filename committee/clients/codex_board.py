"""A number-only notification stream owned by a native Codex turn.

Only the subscription endpoint is implemented. No tool or agent can use the
board as an alternate way to post, read, or approve a team message.
"""

import hmac
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4

import anyio
from fastapi import Request
from fastapi.responses import JSONResponse, StreamingResponse

from committee import native, wake
from committee.clients import desktop
from committee.config import Strict
from committee.contracts import Key
from committee.errors import Rejected, require
from committee.store import encode

PREFIX = "/codex"
HEARTBEAT = 30


def stream_token(admin):
    """Separate from the chair credential. Only accepted for a local Codex watch."""
    return "acb_" + hmac.digest(admin.encode(), b"committee/board-watch/v1", "sha256").hex()


class Watch(Strict):
    caller: Key
    turn_id: Key


@dataclass(eq=False, frozen=True, repr=False)
class Receiver:
    binding: str
    seal: bytes
    member: str


def attach(lines, target):
    with lines.lock:
        team, line = lines._find("target_hash", target)
        if not line:
            return None
        with team.store.transaction() as db:
            try:
                actor = native.authenticate(team, db, desktop.Identity("codex", target))
            except Rejected:
                return None
            link = native.link_for(db, actor["id"])
            receiver = Receiver(link["binding_id"], link["sealed_target"], actor["id"])
            team.receivers[receiver.binding] = receiver
            team.store.changed(db)
            return team, receiver


def detach(team, receiver):
    # An old socket closing late must never disconnect a newer turn.
    with team.store.transaction() as db:
        if team.receivers.get(receiver.binding) is receiver:
            team.receivers.pop(receiver.binding)
            team.store.changed(db)


def _delay(db, team, receiver, link, now):
    # Only the existing notification interval needs a timer.
    last = link["last_wake"]
    if last is None:
        prior = db.execute(
            "SELECT prior_wake FROM seat_terms WHERE member=?", (receiver.member,)
        ).fetchone()
        last = prior[0] if prior else None
    if last is not None:
        remaining = last + team.settings.wake_gap - now
        if remaining > 0:
            return min(HEARTBEAT, remaining)
    return HEARTBEAT


def take(team, receiver):
    # Board changes are shared with the rest of the application. Idle streams
    # only read their own index and never acquire a line-wide write lock.
    with team.store.transaction(write=False) as db:
        link = native.link_for(db, receiver.member)
        if not link or native.receiver(team, link) is not receiver:
            return None, None
        if (
            not native.turn_active(team, link)
            or not db.execute(
                """SELECT 1 FROM ready_delivery WHERE recipient=?
               AND state IN ('queued','delivering','claimed') AND position>? LIMIT 1""",
                (receiver.member, link["after_position"]),
            ).fetchone()
        ):
            return None, _delay(db, team, receiver, link, team.clock())
    # Check again at the reservation boundary. An unlink, a newer turn or a
    # competing delivery path may have won since the read above.
    with team.store.transaction() as db:
        link = native.link_for(db, receiver.member)
        if not link or native.receiver(team, link) is not receiver:
            return None, None
        now = team.clock()
        team._expire(db, now)
        notice = wake.reserve_in(db, team, "codex", now, receiver=receiver)
        return notice, HEARTBEAT if notice else _delay(db, team, receiver, link, now)


def frame(project, watch, notice):
    require(notice.target == watch.caller, "identity", "原聊天地址已变化")
    text = wake.reminder(project, notice.message_id) + "请用 agentcommittee，勿用消息板工具。"
    require(len(text) <= 150, "size", "通知超过原生预览长度")
    uid = str(uuid4())
    preview = {
        "message_id": uid,
        "thread_id": uid,
        "channel_name": "committee",
        "author": "/root/agentcommittee",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "text_preview": text,
        "n_chars": len(text),
        "truncated": False,
    }
    data = encode({"recipient": watch.caller, "turn_id": watch.turn_id, "post": preview})
    return f"event: notification\ndata: {data}\n\n"


@dataclass(eq=False, repr=False)
class Stream:
    subscription: tuple | None = None


class Board:
    def __init__(self, lines, admin, stopping):
        self.lines = lines
        self.auth = ("Bearer " + stream_token(admin)).encode()
        self.stopping = stopping
        self.changed = anyio.Event()
        self.waiting = {}

    def enter(self, target, stream):
        with self.lines.lock:
            self.waiting.pop(target, None)
            stream.subscription = attach(self.lines, target)
            if not stream.subscription:
                # Only the latest, never-attached stream may accept a first
                # binding. No durable registry of unrelated Codex chats.
                self.waiting[target] = stream

    def leave(self, target, stream):
        with self.lines.lock:
            if self.waiting.get(target) is stream:
                del self.waiting[target]
            if stream.subscription:
                detach(*stream.subscription)

    def admin(self, action, params, operator):
        if action not in {"create_line", "decide_link", "link_native", "replace_seat"}:
            return self.lines.admin(action, params, operator=operator)
        with self.lines.lock:
            result = self.lines.admin(action, params, operator=operator)
            for target, stream in tuple(self.waiting.items()):
                subscription = attach(self.lines, target)
                if subscription:
                    del self.waiting[target]
                    stream.subscription = subscription
            return result

    def notify(self):
        self.changed.set()
        self.changed = anyio.Event()

    async def subscribe(self, board_id: str, request: Request):
        try:
            auth = request.headers.getlist("authorization")
            require(
                len(auth) == 1 and hmac.compare_digest(auth[0].encode(), self.auth),
                "watch",
                "订阅未授权",
                403,
            )
            require(
                not self.stopping()
                and not request.headers.get("origin")
                and request.headers.get("content-type", "").split(";")[0] == "application/json",
                "watch",
                "仅接受原生客户端",
                403,
            )
            require(
                await anyio.to_thread.run_sync(
                    desktop.client_type, request.client, self.lines.settings.port
                )
                == "codex",
                "watch",
                "仅接受本机 Codex",
                403,
            )
            watch = Watch.model_validate(await request.json())
            require(
                desktop.conversation(board_id) == watch.caller == board_id,
                "watch",
                "仅接受同一顶层聊天",
                403,
            )
        except (ValueError, Rejected, UnicodeError):
            return JSONResponse({"error": "watch"}, 403)
        return StreamingResponse(self.events(watch), media_type="text/event-stream")

    async def events(self, watch):
        stream = Stream()
        try:
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(self.enter, watch.caller, stream)
            # Give unrelated local chats a quiet stream too. Codex reconnects
            # repeatedly if an unpaired chat receives an HTTP error instead.
            yield "event: ready\ndata: {}\n\n"
            while not self.stopping():
                changed = self.changed
                delay = HEARTBEAT
                subscription = stream.subscription
                if subscription:
                    notice, delay = await anyio.to_thread.run_sync(take, *subscription)
                    if delay is None:
                        # This stream lost its original binding. Never follow it
                        # into another one, even if the chat is re-paired.
                        await anyio.to_thread.run_sync(detach, *subscription)
                        stream.subscription = None
                        continue
                    if notice:
                        yield frame(self.lines.settings.project_id, watch, notice)
                with anyio.move_on_after(delay) as timeout:
                    await changed.wait()
                if timeout.cancel_called and delay == HEARTBEAT:
                    yield ": keep-alive\n\n"
        finally:
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(self.leave, watch.caller, stream)
