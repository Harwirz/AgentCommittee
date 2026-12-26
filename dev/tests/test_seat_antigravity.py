"""Antigravity seat changes with an in-memory Sidecar and synthetic native chats."""

import secrets
from types import SimpleNamespace

import pytest

from committee import wake
from committee.clients import bridge, codex_board, desktop
from committee.config import Settings
from committee.core import Team
from committee.errors import Rejected
from committee.lines import Lines
from dev.tests.test_codex_board import native, send
from dev.tests.test_lines import act, call, endpoint, pair
from dev.tests.test_native import member_info
from dev.tests.test_seats import apply_for, receive, seat, takeover


def test_busy_top_level_conversation_gets_one_bounded_hint(tmp_path, monkeypatch):
    now = [1_800_000_000.0]
    settings = Settings()
    chat, child = endpoint("antigravity"), endpoint("antigravity")
    number = "M-123456abcdef"
    monkeypatch.setattr(bridge, "time", SimpleNamespace(time=lambda: now[0]))
    monkeypatch.setattr(wake, "transmit", lambda *_: True)
    event = dict(
        hookEventName="PreInvocation",
        invocationNum=0,
        conversationId=chat.target,
        rootConversationId=chat.target,
    )
    assert bridge.send_number("fake", tmp_path, chat.target, number)
    now[0] += settings.receipt_seconds + 1
    assert not bridge.hint(settings, tmp_path, dict(event, conversationId=child.target))
    assert not bridge.hint(settings, tmp_path, dict(event, invocationNum=1))
    hint = bridge.hint(settings, tmp_path, event)
    text = hint["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert text.count(number) == 1 and "交接" in text and "sync" in text
    assert not bridge.hint(settings, tmp_path, event)
    assert bridge.send_number("fake", tmp_path, chat.target, number)
    now[0] += bridge.HINT_SECONDS + 1
    assert not bridge.hint(settings, tmp_path, event)
    assert not list(tmp_path.glob("hint-*.json"))


@pytest.fixture
def handoff(tmp_path, monkeypatch):
    now = [1_800_000_000.0]
    team = Team(tmp_path / "handoff.db", Settings(), clock=lambda: now[0])
    lines = Lines(team)
    lid, peer, old = pair(lines, "Research", auto=True)
    monkeypatch.setattr(desktop, "codex_program", lambda: None)
    driver = bridge.Driver(team, tmp_path)
    driver.secret = secrets.token_bytes(32)

    def poll(report=None):
        nonce = secrets.token_hex(16)
        payload = {"nonce": nonce, "time": int(now[0]), "report": report}
        response = driver.poll(bridge.encrypt(driver.secret, driver.ctx, payload))
        data = bridge.decrypt(driver.secret, driver.ctx + "/" + nonce, response["packet"])
        assert data.pop("time") == int(now[0])
        return nonce, data

    yield lines, lid, peer, old, endpoint(old.source), now, poll
    driver.close()


@pytest.mark.parametrize("vacate", [False, True], ids=["replace", "release-then-join"])
def test_sidecar_handoff_keeps_the_same_codex_turn(handoff, tmp_path, monkeypatch, vacate):
    lines, lid, peer, old, new, now, poll = handoff
    team = lines.primary
    peer_info = member_info(team, peer.source)
    stream = codex_board.attach(lines, peer.target)
    first = send(lines, old)
    assert codex_board.take(*stream)[0].message_id == first
    # Keep the peer's receipt outstanding while changing only the other side.
    options = dict(**seat(lines, lid, old.source), summary="PRIVATE handoff")
    if vacate:
        act(lines, "release_seat", lid, **options)
        assert native(team)["turn_active"]
        proposal = call(lines, new, "connect", line_name="Research")["proposal"]
        result = act(lines, "decide_link", lid, proposal=proposal, approve=True, remind=True)
    else:
        result = act(lines, "replace_seat", lid, **options, proposal=apply_for(lines, new), remind=True)
    assert result["handoff_reminder"]
    assert member_info(team, peer.source) == peer_info and native(team)["turn_active"]
    receive(lines, peer, first)
    work = call(lines, peer, "send_message", to=new.source, body="PRIVATE work")["message_id"]
    [reminder] = [m for m in team.state()["messages"] if m["kind"] == "handoff"]
    number = reminder["id"]
    nonce, item = poll()
    assert item == {"target": new.target, "number": number}
    sent = []
    monkeypatch.setattr(wake, "transmit", lambda program, args: sent.append(args) or True)
    assert bridge.send_number("fake", tmp_path, item["target"], item["number"])
    assert sent == [["send-message", new.target, number]]

    def hook(chat):
        event = {
            "hookEventName": "PreInvocation",
            "invocationNum": 0,
            "conversationId": chat.target,
            "rootConversationId": chat.target,
        }
        return bridge.hint(team.settings, tmp_path, event)

    assert not hook(old)
    text = hook(new)["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert text.count(number) == 1 and "PRIVATE" not in text and not hook(new)
    assert not poll({"id": nonce, "ok": True})[1]
    with pytest.raises(Rejected):
        call(lines, old, "read_inbox", only=number)
    assert receive(lines, new, number)["kind"] == "handoff"
    now[0] += team.settings.wake_gap + 1
    assert not poll()[1]
    with pytest.raises(Rejected, match="交接"):
        call(lines, new, "read_inbox", only=work)
    summary = call(lines, new, "sync")["handoff"]
    assert summary["summary"] == "PRIVATE handoff"
    call(lines, new, "sync", accept_handoff=summary["id"])
    nonce, item = poll()
    assert item == {"target": new.target, "number": work}
    assert not poll({"id": nonce, "ok": True})[1]
    receive(lines, new, work)
    reply = call(lines, new, "reply", reply_to=work, body="reviewed")["message_id"]
    assert not wake.reserve(team, peer.source)
    notice = codex_board.take(*stream)[0]
    assert notice.message_id == reply and notice.binding_id == peer_info["binding_id"]
    assert receive(lines, peer, reply)["body"] == "reviewed"
    codex_board.detach(*stream)


def test_late_sidecar_report_does_not_complete_the_successor_reminder(handoff):
    lines, lid, peer, old, new, now, poll = handoff
    before = call(lines, peer, "send_message", to=old.source, body="old")["message_id"]
    previous, item = poll()
    assert item == {"target": old.target, "number": before}
    options = dict(**seat(lines, lid, old.source), proposal=apply_for(lines, new), remind=True)
    with pytest.raises(Rejected, match="投递"):
        act(lines, "replace_seat", lid, **options)
    # The recipient can acknowledge before the Sidecar reports its send result.
    receive(lines, old, before)
    act(lines, "replace_seat", lid, **options)
    assert not poll()[1]
    now[0] += lines.settings.wake_gap + 1
    current, item = poll()
    number = item["number"]
    assert item["target"] == new.target and number != before
    assert not poll({"id": previous, "ok": False})[1]
    snapshot = lines.state(lid)
    link = next(m["native"] for m in snapshot["members"] if m["agent_id"] == new.source)
    assert link["awaiting_handoff"] and link["status"] == "dispatching"
    deliveries = {d["message_id"]: d for d in snapshot["deliveries"]}
    assert deliveries[before]["state"] == "acked"
    assert deliveries[number]["state"] == "delivering"
    assert deliveries[number]["wake_status"] == "dispatching"
    assert not poll({"id": current, "ok": False})[1]
    after = call(lines, peer, "send_message", to=new.source, body="next")["message_id"]
    now[0] += lines.settings.wake_gap + 1
    assert not poll()[1]
    deliveries = {d["message_id"]: d for d in lines.state(lid)["deliveries"]}
    assert deliveries[number]["state"] == "uncertain" and deliveries[after]["state"] == "queued"
    # Manual confirmation retires the uncertain reminder, without replaying either notice.
    assert takeover(lines, new)["handoff_accepted"]
    nonce, item = poll()
    assert item == {"target": new.target, "number": after}
    assert not poll({"id": nonce, "ok": True})[1]
    assert receive(lines, new, after)["body"] == "next"


@pytest.mark.parametrize(
    "case",
    ["unread", "restart", "late_restart", "failed", "unreported", "resumed", "claimed", "ordinary"],
)
def test_late_sidecar_reminder_has_one_numbered_first_read(handoff, case):
    lines, lid, peer, old, new, now, poll = handoff
    team = lines.primary

    def reopen():
        return Lines(Team(team.store.path, team.settings, clock=team.clock, secret=team._secret))

    options = dict(**seat(lines, lid, old.source), proposal=apply_for(lines, new))
    act(lines, "replace_seat", lid, **options, remind=case != "ordinary")
    if case == "ordinary":
        assert takeover(lines, new)["handoff_accepted"]
        call(lines, peer, "send_message", to=new.source, body="ordinary work")
    [message] = lines.state(lid)["messages"]
    number = message["id"]
    nonce, item = poll()
    assert item == {"target": new.target, "number": number}
    if case != "unreported":
        assert not poll({"id": nonce, "ok": case != "failed"})[1]
    if case == "claimed":
        assert call(lines, new, "read_inbox", only=number)["messages"]
    if case == "restart":
        lines = reopen()
    now[0] += lines.settings.receipt_seconds + 1
    lines.maintain()
    if case == "late_restart":
        lines = reopen()
    if case == "resumed":
        epoch = seat(lines, lid, new.source)["epoch"]
        act(lines, "hold", lid, agent_id=new.source, epoch=epoch)
        act(lines, "resume", lid, agent_id=new.source, epoch=epoch + 1, choice="continue")
        assert call(lines, new, "sync")["epoch"] == epoch + 2
    assert not wake.reserve(lines.primary, new.source)
    [delivery] = lines.state(lid)["deliveries"]
    assert delivery["state"] == "uncertain"
    assert (delivery["claimed_at"] is not None) == (case == "claimed")
    if case != "unread":
        assert not call(lines, new, "read_inbox", only=number)["messages"]
        return
    with pytest.raises(Rejected):
        call(lines, old, "read_inbox", only=number)
    with pytest.raises(Rejected, match="交接"):
        call(lines, new, "read_inbox")
    assert not call(lines, peer, "read_inbox", only=number)["messages"]
    assert [m["id"] for m in call(lines, new, "read_inbox", only=number)["messages"]] == [number]
    assert not call(lines, new, "read_inbox", only=number)["messages"]
    assert call(lines, new, "ack_message", message_id=number)["delivery_status"] == "acked"
    assert not poll()[1]
    [attempt] = lines.export(lid)["native_wakes"]
    assert attempt["message_id"] == number and attempt["status"] == "sent"
