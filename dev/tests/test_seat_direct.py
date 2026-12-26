"""A replacement on a live Codex turn, using loopback streams and synthetic identities."""

import json
from threading import Event

import pytest

from committee import wake
from committee.clients import codex_board, desktop
from committee.errors import Rejected
from dev.tests.support import fields, serve
from dev.tests.test_codex_board import native, subscribe
from dev.tests.test_lines import act, call, directory, endpoint, pair
from dev.tests.test_native import member_info
from dev.tests.test_seats import apply_for, receive, seat, takeover


@pytest.mark.parametrize("remind", [False, True], ids=["silent", "numbered-handoff"])
def test_presubscribed_successor_gets_only_its_own_turn_and_forwarded_mail(
    tmp_path, monkeypatch, remind
):
    clock = [1_800_000_000.0]
    old, new, peer = endpoint("codex"), endpoint("codex"), endpoint("antigravity")
    closed = {old.target: Event(), new.target: Event()}
    leave = codex_board.Board.leave

    def observe_close(board, target, stream):
        leave(board, target, stream)
        closed[target].set()

    monkeypatch.setattr(codex_board.Board, "leave", observe_close)
    monkeypatch.setattr(desktop, "client_type", lambda *_: "codex")
    with serve(tmp_path / "direct.db", clock=lambda: clock[0]) as (team, leader):

        def admin(action, **data):
            return leader.post("/api/" + action, json=fields(**data)).raise_for_status().json()

        def rpc(actor, action, **data):
            # Run the actual MCP transport so each call wakes the event stream.
            monkeypatch.setattr(desktop, "identify", lambda *_: actor)
            result = (
                leader.post(
                    "/mcp",
                    headers={"Authorization": "", "Accept": "application/json, text/event-stream"},
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": action, "arguments": fields(**data)},
                    },
                )
                .raise_for_status()
                .json()["result"]
            )
            assert not result["isError"], result
            return result["structuredContent"]

        def route():
            line = leader.get("/api/state").raise_for_status().json()["line"]
            assert line["id"] == lid
            return dict(line_id=lid, version=line["version"], **member_info(team, "codex"))

        def expect_notice(mid):
            assert not wake.reserve(team, "codex")
            assert next(events) == "event: notification"
            event = json.loads(next(events).removeprefix("data: "))
            assert next(events) == ""
            assert event["recipient"] == new.target and event["turn_id"] == new_turn["turn_id"]
            assert mid in event["post"]["text_preview"]
            assert not any(value in str(event) for value in (old.target, peer.target, "PRIVATE"))
            assert not wake.reserve(team, "codex")

        lid = admin(
            "create_line", name="Research", endpoints={old.source: old.target, peer.source: peer.target}
        )["line_id"]
        request = call(team, old, "send_message", to=peer.source, body="PRIVATE review")["message_id"]
        receive(team, peer, request)
        with subscribe(leader, new) as (events, new_turn):
            # The successor's turn is already open when the chair approves it.
            assert not native(team)["turn_connected"]
            with subscribe(leader, old) as (_, old_turn):
                assert native(team)["turn_active"]
                candidate = rpc(new, "connect", line_name="Research", replace=True)
                assert candidate["status"] == "pending"
                [pending] = leader.get("/api/state").raise_for_status().json()["link_requests"]
                assert pending["id"] == candidate["proposal"] and pending["turn_waiting"] is True
                assert new.target not in str(pending) and new_turn["turn_id"] not in str(pending)
                options = {"remind": True} if remind else {}
                switch = fields(
                    **route(), proposal=candidate["proposal"], summary="PRIVATE notes", **options
                )
                # A lost HTTP response cannot produce another role change or another reminder.
                for _ in range(2):
                    result = admin("replace_seat", **switch)
                    assert bool(result.get("handoff_reminder")) is remind
                assert native(team)["turn_connected"]
                assert new_turn["turn_id"] != old_turn["turn_id"]
                with pytest.raises(Rejected):
                    call(team, old, "sync")

                late = rpc(peer, "reply", reply_to=request, body="PRIVATE late answer")["message_id"]
                early = rpc(peer, "send_message", to=new.source, body="PRIVATE new work")["message_id"]
                for args in ({}, {"only": early}, {"only": late}):
                    with pytest.raises(Rejected, match="交接"):
                        call(team, new, "read_inbox", **args)
                notices = [m for m in team.state()["messages"] if m["kind"] == "handoff"]
                pushes = []
                if remind:
                    [notice] = notices
                    assert notice["sender"] == "leader" and notice["audience"] == new.source
                    mid = notice["id"]
                    expect_notice(mid)
                    pushes.append(mid)
                    [item] = rpc(new, "read_inbox", only=mid)["messages"]
                    assert (
                        item["kind"] == "handoff" and item["id"] == mid and "PRIVATE" not in str(item)
                    )
                    assert rpc(new, "ack_message", message_id=mid)["delivery_status"] == "acked"
                    clock[0] += team.settings.wake_gap + 1
                else:
                    assert not notices
                summary = rpc(new, "sync")["handoff"]
                assert summary["summary"] == "PRIVATE notes"
                assert not wake.reserve(team, "codex")
                assert [
                    d["message_id"] for d in team.state()["deliveries"] if d["wake_status"]
                ] == pushes
                with pytest.raises(Rejected, match="交接"):
                    call(team, new, "read_inbox", only=early)
                rpc(new, "sync", accept_handoff=summary["id"])
                expect_notice(early)
                receive(team, new, early)

            # Closing the old turn cannot invalidate the new seat or release its queue.
            assert closed[old.target].wait(5)
            assert native(team)["turn_active"]
            assert not call(team, new, "read_inbox", only=late)["messages"]
            clock[0] += team.settings.wake_gap + 1
            fresh = rpc(peer, "send_message", to=new.source, body="PRIVATE after switch")["message_id"]
            expect_notice(fresh)
            receive(team, new, fresh)
            clock[0] += team.settings.wake_gap + 1
            admin("transfer_mail", **route(), message_id=late, forward=True)
            expect_notice(late)

        # Even a disconnect after push but before receipt does not enqueue a second prompt.
        assert closed[new.target].wait(5)
        assert not native(team)["turn_connected"]
        clock[0] += team.settings.wake_gap + 1
        assert not wake.reserve(team, "codex")
        assert receive(team, new, late)["reply_to"] == request
        wakes = leader.get(f"/api/lines/{lid}/export").raise_for_status().json()["native_wakes"]
        assert [(w["message_id"], w["status"]) for w in wakes] == [
            (mid, "pushed") for mid in (*pushes, early, fresh, late)
        ]
        queued = rpc(peer, "send_message", to=new.source, body="PRIVATE next turn")["message_id"]
        notice = wake.reserve(team, "codex")
        assert notice and notice.message_id == queued and notice.target == new.target
        assert not wake.reserve(team, "codex")


def test_handoff_reminder_cannot_unmute_a_seat(tmp_path):
    lines = directory(tmp_path)
    lid, old, _ = pair(lines, "Research", auto=False)
    new = endpoint(old.source)
    result = act(
        lines,
        "replace_seat",
        lid,
        **seat(lines, lid),
        proposal=apply_for(lines, new),
        remind=True,
        auto=True,
    )
    assert not result.get("handoff_reminder")
    assert not lines.state(lid)["messages"]
    assert not native(lines.primary)["auto"]
    assert not wake.reserve(lines.primary, "codex")
    assert takeover(lines, new)["handoff_accepted"]


def test_queue_preference_routes_only_the_handoff_number_to_the_new_chat(tmp_path):
    lines = directory(tmp_path)
    lid, old, peer = pair(lines, "Research", auto=True)
    team = lines.primary
    act(
        lines,
        "set_turn_mode",
        lid,
        **member_info(team, old.source),
        expected_mode="direct",
        mode="queue",
    )
    new = endpoint(old.source)
    act(lines, "replace_seat", lid, **seat(lines, lid), proposal=apply_for(lines, new), remind=True)
    [reminder] = lines.state(lid)["messages"]
    assert reminder["kind"] == "handoff"
    business = call(lines, peer, "send_message", to=new.source, body="PRIVATE pending")["message_id"]
    subscription = codex_board.attach(lines, new.target)
    assert native(team)["turn_connected"] and native(team)["turn_mode"] == "queue"
    assert not codex_board.take(*subscription)[0]
    notice = wake.reserve(team, "codex")
    assert notice and notice.message_id == reminder["id"] and notice.target == new.target
    wake.finish(team, notice, True)
    receive(lines, new, notice.message_id)
    with pytest.raises(Rejected, match="交接"):
        call(lines, new, "read_inbox", only=business)
    assert takeover(lines, new)["handoff_accepted"]
    assert receive(lines, new, business)["body"] == "PRIVATE pending"
