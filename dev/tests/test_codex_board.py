"""Fresh databases and synthetic peers. These checks never send a desktop prompt."""

import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest

from committee import wake
from committee.clients import codex_board as board
from committee.clients import codex_route, desktop
from committee.config import Settings
from committee.core import Team
from committee.errors import Rejected
from committee.lines import Lines
from dev.exercises.simulation import lead
from dev.tests import test_lines as routes
from dev.tests.support import fields, serve
from dev.tests.test_native import call, link, member_info


def setting(team, mode, expected="direct", who="codex"):
    return lead(team, "set_turn_mode", mode=mode, expected_mode=expected, **member_info(team, who))


def native(team):
    return next(m["native"] for m in team.state()["members"] if m["agent_id"] == "codex")


def send(team, peer):
    return call(team, peer, "send_message", to="codex", body="PRIVATE-BODY")["message_id"]


@pytest.fixture
def connected(tmp_path):
    now = [1_800_000_000.0]
    team = Team(tmp_path / "demo.db", Settings(), clock=lambda: now[0])
    return Lines(team), team, link(team, "codex"), link(team, "antigravity"), now


def test_single_recipient_mode_and_stale_controls(connected):
    lines, team, who, peer, _ = connected
    assert native(team)["turn_mode"] == "direct"
    assert not native(team)["turn_connected"]
    assert not board.attach(lines, peer.target)
    assert not board.attach(lines, str(uuid4()))
    stream = board.attach(lines, who.target)
    assert native(team)["turn_active"]
    with pytest.raises(Rejected):
        setting(team, "queue", who="antigravity")
    setting(team, "queue")
    assert native(team)["turn_connected"] and not native(team)["turn_active"]
    with pytest.raises(Rejected):
        setting(team, "direct")
    lead(team, "set_wake", auto=False, **member_info(team, "codex"))
    mid = send(team, peer)
    with pytest.raises(Rejected):
        setting(team, "direct", "queue")
    assert not board.take(*stream)[0] and not wake.reserve(team, "codex")
    lead(team, "set_wake", auto=True, **member_info(team, "codex"))
    assert not board.take(*stream)[0]
    assert wake.reserve(team, "codex").message_id == mid
    setting(team, "direct", "queue")
    assert not board.take(*stream)[0]  # Never re-send an already reserved reminder.


def test_late_disconnect_cannot_replace_new_turn_or_new_binding(connected):
    lines, team, who, peer, _ = connected
    first = board.attach(lines, who.target)
    second = board.attach(lines, who.target)
    board.detach(*first)
    assert board.take(*first) == (None, None) and native(team)["turn_active"]
    old = member_info(team, "codex")
    lead(team, "unlink_native", **old)
    link(team, "codex", address=who.target)
    assert member_info(team, "codex") == old and not native(team)["turn_connected"]
    assert board.take(*second) == (None, None)
    third = board.attach(lines, who.target)
    board.detach(*second)
    assert native(team)["turn_active"]
    lead(team, "unbind", agent_id="codex")
    new = link(team, "codex")
    mid = send(team, peer)
    assert not board.attach(lines, who.target)
    assert board.take(*third) == (None, None)
    notice, _ = board.take(*board.attach(lines, new.target))
    assert notice.target == new.target and notice.message_id == mid


def test_restart_forgets_active_turn_and_never_reissues_outstanding_notice(tmp_path):
    path, secret = tmp_path / "restart.db", secrets.token_bytes(32)

    def open_team():
        return Team(path, Settings(), secret=secret)

    team = open_team()
    lines = Lines(team)
    who, peer = link(team, "codex"), link(team, "antigravity")
    mid = send(team, peer)
    assert board.take(*board.attach(lines, who.target))[0].message_id == mid
    assert who.target not in json.dumps(team.state()) and who.target.encode() not in path.read_bytes()
    team = open_team()
    assert not native(team)["turn_connected"] and native(team)["turn_mode"] == "direct"
    assert team.state()["deliveries"][0]["state"] == "uncertain"
    assert not board.take(*board.attach(Lines(team), who.target))[0]
    assert not wake.reserve(team, "codex") and not call(team, who, "read_inbox", only=mid)["messages"]


def test_approved_once_then_only_authenticated_native_receipts(connected):
    lines, team, who, peer, now = connected
    stream = board.attach(lines, who.target)
    lead(team, "set_approval_mode", mode="manual", expected_revision=0)
    mid = send(team, peer)
    assert not board.take(*stream)[0] and not wake.reserve(team, "codex")
    lead(team, "decide_message", message_id=mid, approve=False)
    assert not board.take(*stream)[0]
    mid = send(team, peer)
    lead(team, "decide_message", message_id=mid, approve=True)
    with ThreadPoolExecutor(6) as pool:
        results = list(
            pool.map(
                lambda i: wake.reserve(team, "codex") if i % 2 else board.take(*stream)[0], range(16)
            )
        )
    assert [n.message_id for n in results if n] == [mid]
    row = team.state()["deliveries"][0]
    assert row["state"] == "delivering" and row["wake_status"] == "pushed"
    assert row["claimed_at"] is row["acked_at"] is None
    now[0] += team.settings.receipt_seconds + 1
    assert not board.take(*stream)[0]
    row = team.state()["deliveries"][0]
    assert row["state"] == "uncertain" and row["wake_status"] == "push_late"
    assert not call(team, who, "read_inbox")["messages"]
    assert call(team, who, "read_inbox", only=mid)["messages"][0]["body"] == "PRIVATE-BODY"
    assert not board.take(*stream)[0] and not wake.reserve(team, "codex")
    call(team, who, "ack_message", message_id=mid)
    row = team.state()["deliveries"][0]
    assert row["state"] == "acked" and row["wake_status"] == "pushed"


def test_busy_pause_hold_and_cooldown(connected):
    lines, team, who, peer, now = connected
    stream = board.attach(lines, who.target)
    mid = send(team, peer)
    lead(team, "pause", paused=True)
    assert not board.take(*stream)[0]
    lead(team, "pause", paused=False)
    call(team, who, "set_busy", busy=True)
    assert not board.take(*stream)[0]
    call(team, who, "set_busy", busy=False)
    lead(team, "hold", agent_id="codex", epoch=0)
    assert not board.take(*stream)[0]
    lead(team, "resume", agent_id="codex", epoch=1, choice="continue")
    assert board.take(*stream)[0].message_id == mid
    with pytest.raises(Rejected):
        call(team, who, "read_inbox", only=mid)
    call(team, who, "sync")
    call(team, who, "read_inbox", only=mid)
    call(team, who, "ack_message", message_id=mid)
    mid = send(team, peer)
    assert board.take(*stream) == (None, team.settings.wake_gap)
    now[0] += team.settings.wake_gap
    assert board.take(*stream)[0].message_id == mid


def test_no_cli_probe_while_stream_can_push(connected, monkeypatch):
    lines, team, who, peer, _ = connected
    seen = []
    monkeypatch.setattr(codex_route, "lookup", lambda _, addr: seen.append(addr) or "local")
    checks = codex_route.refresh(team, "dummy", {})
    assert seen == [who.target]
    stream = board.attach(lines, who.target)
    mid = send(team, peer)
    assert codex_route.refresh(team, "dummy", checks) == checks and not wake.reserve(team, "codex")
    assert seen == [who.target]
    board.detach(*stream)
    assert codex_route.refresh(team, "dummy", checks) != checks and len(seen) == 2
    assert wake.reserve(team, "codex").message_id == mid


def test_two_lines_do_not_share_settings_or_notifications(tmp_path):
    lines = routes.directory(tmp_path)
    x, a, b = routes.pair(lines, "first", auto=True)
    y, c, d = routes.pair(lines, "second", auto=True)
    row = next(m for m in lines.state(x)["members"] if m["agent_id"] == "codex")
    details = {k: row[k] for k in ("agent_id", "epoch", "generation", "binding_id")}
    with pytest.raises(Rejected):
        routes.act(lines, "set_turn_mode", mode="queue", expected_mode="direct", **details)
    routes.act(lines, "set_turn_mode", x, mode="queue", expected_mode="direct", **details)
    left = board.attach(lines, a.target)
    right = board.attach(lines, c.target)
    first = routes.call(lines, b, "send_message", to="codex", body="first")["message_id"]
    second = routes.call(lines, d, "send_message", to="codex", body="second")["message_id"]
    assert board.take(*right)[0].message_id == second
    assert not board.take(*left)[0] and not board.take(*right)[0]
    routes.act(lines, "set_turn_mode", x, mode="direct", expected_mode="queue", **details)
    assert board.take(*left)[0].message_id == first
    assert first not in str(lines.state(y)["messages"])


def test_stream_also_obeys_budget(tmp_path):
    now = [1800000000.0]
    team = Team(tmp_path / "budget.db", Settings(wake_limit=1), clock=lambda: now[0])
    lines = Lines(team)
    who, peer = link(team, "codex"), link(team, "antigravity")
    stream = board.attach(lines, who.target)
    mid = send(team, peer)
    assert board.take(*stream)[0].message_id == mid
    call(team, who, "read_inbox", only=mid)
    call(team, who, "ack_message", message_id=mid)
    now[0] += team.settings.wake_gap + 1
    send(team, peer)
    assert not board.take(*stream)[0]
    assert native(team)["status"] == "limit" and not native(team)["auto"]


def headers(leader):
    return {"Authorization": "Bearer " + board.stream_token(leader.headers["Authorization"].split()[1])}


@contextmanager
def subscribe(leader, who):
    payload = dict(caller=who.target, turn_id=str(uuid4()))
    url = f"/codex/v1/boards/{who.target}/notifications"
    with leader.stream("POST", url, json=payload, headers=headers(leader)) as response:
        assert response.status_code == 200
        events = response.iter_lines()
        assert [next(events) for _ in range(3)] == ["event: ready", "data: {}", ""]
        yield events, payload


def test_wire_authorization_and_scoped_number_only(tmp_path, monkeypatch):
    with serve(tmp_path / "wire.db") as (team, leader):
        who, peer = link(team, "codex"), link(team, "antigravity")
        url = f"/codex/v1/boards/{who.target}"
        watch = url + "/notifications"
        payload = dict(caller=who.target, turn_id=str(uuid4()))
        auth = headers(leader)
        assert leader.get("/api/state", headers=auth).status_code == 401
        assert leader.post(watch, json=payload, headers=auth).status_code == 403
        monkeypatch.setattr(desktop, "client_type", lambda *_: "codex")
        assert leader.post(watch, json=payload).status_code == 403
        assert (
            leader.post(
                watch, json=payload, headers={**auth, "Origin": team.settings.origin}
            ).status_code
            == 403
        )
        for invalid in ({"caller": peer.target}, {"text": "private"}, {"turn_id": None}):
            assert leader.post(watch, json={**payload, **invalid}, headers=auth).status_code == 403
        assert (
            leader.post(url + "/call", json={"text": "NOT A COMMAND"}, headers=auth).status_code == 403
        )
        assert not team.state()["messages"]
        lead(team, "set_approval_mode", mode="manual", expected_revision=0)
        mid = send(team, peer)
        lid = leader.get("/api/state").json()["line"]["id"]
        with subscribe(leader, who) as (events, watch):
            assert native(team)["turn_active"] and not team.state()["deliveries"]
            leader.post(
                "/api/decide_message", json=fields(line_id=lid, message_id=mid, approve=True)
            ).raise_for_status()
            assert next(events) == "event: notification"
            raw = next(events)
            assert not any(v in raw for v in ("PRIVATE-BODY", peer.target, "acl_", "acb_"))
            data = json.loads(raw.removeprefix("data: "))
            assert data["recipient"] == who.target and data["turn_id"] == watch["turn_id"]
            post = data["post"]
            assert post["author"] == "/root/agentcommittee" and post["channel_name"] == "committee"
            assert mid in post["text_preview"] and post["n_chars"] <= 150 and not post["truncated"]
            assert not next(events)
            assert not wake.reserve(team, "codex")
            row = team.state()["deliveries"][0]
            assert row["state"] == "delivering" and row["wake_status"] == "pushed"
            assert row["claimed_at"] is row["acked_at"] is None
            assert who.target not in json.dumps(leader.get("/api/state").json())
            assert watch["turn_id"] not in json.dumps(team.state())


def test_auto_release_from_antigravity_wakes_existing_subscription(tmp_path, monkeypatch):
    with serve(tmp_path / "auto.db") as (team, client):
        who, peer = link(team, "codex"), link(team, "antigravity")
        monkeypatch.setattr(desktop, "client_type", lambda *_: "codex")
        with subscribe(client, who) as (events, _):
            monkeypatch.setattr(desktop, "client_type", lambda *_: "antigravity")
            meta = {
                "antigravity.google/conversation_id": peer.target,
                "antigravity.google/root_conversation_id": peer.target,
            }
            msg = fields(to="codex", body="Synthetic team message")
            rpc = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "send_message", "arguments": msg, "_meta": meta},
            }
            for _ in range(2):
                response = client.post(
                    "/mcp",
                    json=rpc,
                    headers={"Authorization": "", "Accept": "application/json, text/event-stream"},
                )
                result = response.raise_for_status().json()["result"]
                assert not result["isError"]
            assert next(events) == "event: notification"
            data = next(events)
            assert result["structuredContent"]["message_id"] in data and msg["body"] not in data
            [record] = team.state()["deliveries"]
            assert record["wake_status"] == "pushed" and record["state"] == "delivering"
            assert not wake.reserve(team, "codex")


def test_deprecated_hook_cannot_modify_sleep_or_reserve(tmp_path, monkeypatch):
    assert not (Path(__file__).parents[2] / "plugins/codex/hooks/hooks.json").exists()
    with serve(tmp_path / "retired.db") as (team, client):
        who, peer = link(team, "codex"), link(team, "antigravity")
        mid = send(team, peer)
        monkeypatch.setattr(desktop, "client_type", lambda *_: "codex")
        headers = {"Authorization": "", "Accept": "application/json, text/event-stream"}

        def rpc(method, **params):
            return (
                client.post(
                    "/mcp",
                    headers=headers,
                    json=dict(jsonrpc="2.0", id=1, method=method, params=params),
                )
                .raise_for_status()
                .json()["result"]
            )

        tools = {t["name"] for t in rpc("tools/list")["tools"]}
        assert not {"codex_checkpoint", "set_turn_mode"} & tools
        args = dict(
            stage="PreToolUse",
            session=who.target,
            turn=str(uuid4()),
            tool="clocksleep",
            duration_ms=90000,
        )
        result = rpc(
            "tools/call", name="codex_checkpoint", arguments=args, _meta={"threadId": who.target}
        )
        assert not result["isError"] and json.loads(result["content"][0]["text"]) == {}
        assert not native(team)["turn_connected"] and wake.reserve(team, "codex").message_id == mid


def test_only_latest_unpaired_subscription_accepts_first_link(tmp_path):
    from committee.authority import OWNER

    team = Team(tmp_path / "streams.db", Settings())
    service = board.Board(Lines(team), "synthetic", lambda: False)
    target = str(uuid4())
    old, new, other = board.Stream(), board.Stream(), board.Stream()
    service.enter(target, old)
    service.enter(target, new)
    service.enter(str(uuid4()), other)
    service.leave(target, old)

    def bind():
        service.admin(
            "link_native",
            fields(conversation_id=target, auto=True, **member_info(team, "codex")),
            OWNER,
        )

    bind()
    assert new.subscription and not old.subscription and not other.subscription
    first = new.subscription
    lead(team, "unlink_native", **member_info(team, "codex"))
    bind()
    assert board.take(*first) == (None, None) and not native(team)["turn_connected"]
    service.leave(target, new)
    assert len(service.waiting) == 1
