"""Offline coverage for native notification eligibility. No user profile or real sends."""

import io
import json
import secrets
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

from committee import wake, web
from committee.clients import bridge, codex_route, desktop
from committee.config import Settings
from committee.core import Team
from committee.errors import Rejected
from dev.exercises.simulation import lead
from dev.tests.support import serve
from dev.tests.test_native import call, link, member_info


def test_check_wake_is_self_only_before_binding_without_receipts(tmp_path, monkeypatch):
    with serve(tmp_path / "self.db") as (team, client):
        existing = link(team, "codex")
        lead(team, "send", to="codex", body="existing")
        wake.finish(team, wake.reserve(team, "codex"), False)
        candidate = str(uuid4())
        before = team.state()
        seen = []
        monkeypatch.setattr(desktop, "codex_program", lambda: "test-only")
        monkeypatch.setattr(codex_route, "lookup", lambda _, uid: seen.append(uid) or "local")

        def check(**args):
            reply = client.post(
                "/mcp",
                headers={"Authorization": "", "Accept": "application/json, text/event-stream"},
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "check_wake",
                        "arguments": args,
                        "_meta": {"threadId": candidate},
                    },
                },
            )
            return reply.raise_for_status().json()["result"]

        assert check()["isError"] and not seen
        monkeypatch.setattr(desktop, "client_type", lambda *_: "codex")
        assert check(conversation_id=existing.target)["isError"] and not seen
        result = check()
        assert result["structuredContent"]["route"] == "local"
        assert candidate not in str(result) and existing.target not in str(result)
        assert seen == [candidate]
        after = team.state()
        for key in ("revision", "members", "deliveries", "timeline", "link_requests"):
            assert before[key] == after[key]


def exchange(target, reply):
    process = SimpleNamespace(
        stdin=io.BytesIO(),
        stdout=io.BytesIO(
            b'{"id":1,"result":{}}\n{"method":"notice"}\n'
            + json.dumps({"id": 2, **reply}).encode()
            + b"\n"
        ),
    )
    outcome = codex_route._exchange(process, target)
    commands = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
    assert [c["method"] for c in commands] == ["initialize", "initialized", "thread/read"]
    assert commands[-1]["params"] == {"threadId": target, "includeTurns": False}
    return outcome


def test_metadata_only_exact_address_no_host_guessing():
    uid = str(uuid4())
    for digit in "78":
        target = uid[:14] + digit + uid[15:]
        thread = {"id": target, "name": "private", "preview": "private"}
        assert exchange(target, {"result": {"thread": thread}}) == "local"
        assert exchange(target, {"error": {"message": "thread not loaded: " + target}}) == "not_local"
        assert exchange(target, {"result": {"thread": {**thread, "ephemeral": True}}}) == "not_local"
        assert exchange(target, {"result": {"thread": {"id": str(uuid4())}}}) == "check_failed"
        assert exchange(target, {"error": {"message": "private"}}) == "check_failed"


@pytest.mark.parametrize("script", ["print('bad response')", "import time; time.sleep(20)"])
def test_broken_probe_fails_closed_and_reaps_child(monkeypatch, script):
    popen = subprocess.Popen
    children = []

    def fake(command, **kwargs):
        assert command == ["test-only", "app-server", "--stdio"]
        children.append(popen([sys.executable, "-I", "-c", script], **kwargs))
        return children[0]

    monkeypatch.setattr(subprocess, "Popen", fake)
    assert codex_route.lookup("test-only", str(uuid4()), timeout=0.6) == "check_failed"
    assert len(children) == 1 and children[0].poll() is not None


@pytest.fixture
def route(tmp_path, monkeypatch):
    path = tmp_path / "temporary.db"
    secret = secrets.token_bytes(32)
    state = SimpleNamespace(status="not_local", lookups=[], commands=[])
    state.reopen = lambda: Team(path, Settings(), secret=secret)
    state.team = state.reopen()
    state.identity = link(state.team, "codex")

    def lookup(program, address):
        assert program == "test-only"
        state.lookups.append(address)
        return state.status

    def send(program, args, **kwargs):
        assert program == "test-only"
        state.commands.append(args)
        return "sent"

    monkeypatch.setattr(desktop, "codex_program", lambda: "test-only")
    monkeypatch.setattr(codex_route, "lookup", lookup)
    monkeypatch.setattr(wake, "_dispatch", send)
    state.driver = bridge.Driver(state.team, tmp_path)
    return state


def overview(route):
    return web.overview(route.team, route.driver.channels())["members"][0]


@pytest.mark.parametrize("status", ["not_local", "check_failed"])
def test_unavailable_target_stays_queued_and_original_can_collect(route, status):
    route.status = status
    team, driver = route.team, route.driver
    assert overview(route)["native"]["route"] == "checking"
    driver.tick()
    assert overview(route)["native"]["route"] == status
    assert not web.overview(team, driver.channels())["wake_channels"]["codex"]
    assert overview(route)["timing"] == "manual"
    assert not team.state()["messages"]
    peer = link(team, "antigravity", auto=False)
    mid = call(team, peer, "send_message", to="codex", body="message")["message_id"]
    before = team.state()
    for _ in range(3):
        driver.tick()
    after = team.state()
    assert len(route.lookups) == 2
    assert not route.commands
    assert after["timeline"] == before["timeline"]
    assert after["revision"] == before["revision"]
    assert after["deliveries"][0]["state"] == "queued"
    assert after["deliveries"][0]["notified_at"] is None
    assert after["members"][0]["native"]["last_wake"] is None
    assert route.identity.target not in str(driver.channels())
    assert route.identity.target not in str(overview(route))
    packet = call(team, route.identity, "read_inbox", only=mid)
    assert packet["messages"][0]["body"] == "message"
    call(team, route.identity, "ack_message", message_id=mid)
    driver.tick()
    assert after["members"][0]["native"]["auto"] and not route.commands
    assert team.state()["deliveries"][0]["state"] == "acked"


def test_local_route_dispatches_exactly_once_after_check(route):
    route.status = "local"
    team, driver = route.team, route.driver
    driver.tick()
    assert overview(route)["native"]["route"] == "local"
    assert web.overview(team, driver.channels())["wake_channels"]["codex"]
    mid = lead(team, "send", to="codex", body="NEVER IN COMMAND")["message_id"]
    wake.queue_codex(team, driver.program, driver.checks)  # new position not covered
    assert not route.commands
    driver.tick()
    driver.tick()
    assert len(route.commands) == 1
    args = route.commands[0]
    assert args[:4] == ["queue", "--thread", route.identity.target, "--message"]
    assert mid in args[4] and "NEVER IN COMMAND" not in str(args) and "--resume" not in args
    text = args[4]
    assert len(text) <= 90 and text.count(mid) == 1
    assert "AgentCommittee · demo" in text and f"read_inbox(only={mid})" in text
    assert "ack_message" in text and "按需回复" in text
    assert "ticket" not in text and "request_id" not in text
    assert team.state()["deliveries"][0]["state"] == "delivering"
    assert team.state()["deliveries"][0]["acked_at"] is None


def test_pending_lookup_failure_recovers_once_without_another_send(route):
    team = route.team
    now = [team.clock()]
    team.clock = lambda: now[0]
    route.status = "check_failed"
    route.driver.tick()
    now[0] += 60
    route.driver.tick()
    assert len(route.lookups) == 1  # no work, no recurring process
    mid = lead(team, "send", to="codex", body="after-check")["message_id"]
    route.driver.tick()
    assert len(route.lookups) == 2 and not route.commands
    route.status = "local"
    now[0] += 2
    route.driver.tick()
    assert not route.commands
    now[0] += 2
    route.driver.tick()
    now[0] += 40
    route.driver.tick()
    assert len(route.commands) == 1 and mid in route.commands[0][-1]


def test_approved_message_waits_out_a_long_turn_and_only_original_chat_can_read_once(route):
    team = route.team
    now = [team.clock()]
    team.clock = lambda: now[0]
    route.status = "local"
    sender = link(team, "antigravity", auto=False)
    lead(team, "set_approval_mode", mode="manual", expected_revision=0)
    first, second = [
        call(team, sender, "send_message", to="codex", body=body)["message_id"]
        for body in ("private test payload", "rejected test payload")
    ]
    route.driver.tick()
    assert not route.commands and not team.state()["deliveries"]
    lead(team, "decide_message", message_id=second, approve=False)
    lead(team, "decide_message", message_id=first, approve=True)
    route.driver.tick()
    assert len(route.commands) == 1
    assert first in route.commands[0][-1] and "payload" not in str(route.commands)
    assert team.state()["deliveries"][0]["wake_status"] == "sent"
    now[0] += 360
    team.maintain()
    assert team.state()["deliveries"][0]["wake_status"] == "awaiting_read"
    assert not call(team, route.identity, "read_inbox")["messages"]
    assert not call(team, sender, "read_inbox", only=first)["messages"]
    assert not call(team, route.identity, "read_inbox", only=second)["messages"]
    later = lead(team, "send", to="codex", body="later")["message_id"]
    route.driver.tick()
    assert len(route.commands) == 1
    batch = call(team, route.identity, "read_inbox", only=first)
    assert [m["id"] for m in batch["messages"]] == [first]
    assert team.state()["deliveries"][0]["wake_status"] == "sent"
    assert not call(team, route.identity, "read_inbox", only=first)["messages"]
    call(team, route.identity, "ack_message", message_id=first)
    route.driver.tick()
    assert len(route.commands) == 2 and later in route.commands[-1][-1]
    assert first not in route.commands[-1][-1]


@pytest.mark.parametrize(
    "case", ["expired", "held", "failed", "claimed", "discard", "restart", "late_restart"]
)
def test_delayed_number_never_replays_or_bypasses_a_stop(route, case):
    team = route.team
    now = [team.clock()]
    team.clock = lambda: now[0]
    mid = lead(team, "send", to="codex", body="one", expires_in=350 if case == "expired" else None)[
        "message_id"
    ]
    notice = wake.reserve(team, "codex")
    wake.finish(team, notice, case != "failed")
    if case == "restart":
        team = route.reopen()
        team.clock = lambda: now[0]
    if case == "claimed":
        assert call(team, route.identity, "read_inbox", only=mid)["messages"]
    now[0] += 310
    team.maintain()
    if case == "late_restart":
        team = route.reopen()
        team.clock = lambda: now[0]
    if case == "held":
        lead(team, "hold", agent_id="codex", epoch=0)
        lead(team, "resume", agent_id="codex", epoch=1, choice="continue")
        call(team, route.identity, "sync")
    if case == "discard":
        lead(team, "resolve_delivery", agent_id="codex", message_id=mid, choice="discard")
    now[0] += 60
    assert not call(team, route.identity, "read_inbox", only=mid)["messages"]
    assert not wake.reserve(team, "codex")


def test_previous_attempt_stays_uncertain_through_restart_and_route_changes(route, tmp_path):
    team = route.team
    lead(team, "send", to="codex", body="already tried")
    wake.finish(team, wake.reserve(team, "codex"), False)
    lead(team, "send", to="codex", body="later")
    before = team.state()
    for status in ("not_local", "local"):
        route.status = status
        fresh = route.reopen()
        driver = bridge.Driver(fresh, tmp_path)
        driver.tick()
        driver.tick()
        current = web.overview(fresh, driver.channels())
        assert current["members"][0]["timing"] == "manual"
        assert current["members"][0]["native"]["route"] == status
        assert current["revision"] == before["revision"]
        assert current["timeline"] == before["timeline"]
        assert current["deliveries"] == before["deliveries"]
        assert [r["state"] for r in current["deliveries"]] == ["uncertain", "queued"]
        assert not route.commands


def test_control_changed_between_check_and_dispatch(route):
    team, driver = route.team, route.driver
    route.status = "local"
    lead(team, "send", to="codex", body="a")
    driver.checks = codex_route.refresh(team, driver.program, {})
    lead(team, "hold", agent_id="codex", epoch=0)
    lead(team, "resume", agent_id="codex", epoch=1, choice="continue")
    assert overview(route)["native"]["route"] == "checking"
    wake.queue_codex(team, driver.program, driver.checks)
    assert not route.commands
    route.status = "not_local"
    driver.tick()
    assert not route.commands and len(route.lookups) == 2
    lead(team, "set_wake", auto=False, **member_info(team, "codex"))
    driver.tick()
    assert not driver.checks and not route.commands


def test_explicit_replacement_only_after_leader_reconciles_old_attempt(route):
    team, driver = route.team, route.driver
    old = route.identity
    new = desktop.Identity("codex", str(uuid4()))
    peer = link(team, "antigravity", auto=False)
    mid = call(team, peer, "send_message", to="codex", body="old")["message_id"]
    wake.finish(team, wake.reserve(team, "codex"), False)
    before = team.state()
    proposal = call(team, new, "connect")["proposal"]
    with pytest.raises(Rejected, match="解绑"):
        lead(team, "decide_link", proposal=proposal, approve=True)
    assert team.state()["deliveries"] == before["deliveries"]
    lead(team, "resolve_delivery", agent_id="codex", message_id=mid, choice="discard")
    lead(team, "unbind", agent_id="codex")
    with pytest.raises(Rejected):
        call(team, old, "sync")
    with pytest.raises(Rejected):
        lead(team, "decide_link", proposal=proposal, approve=True)
    proposal = call(team, new, "connect")["proposal"]
    lead(team, "decide_link", proposal=proposal, approve=True)
    assert call(team, new, "read_inbox")["messages"] == []
    assert member_info(team, "antigravity")["binding_id"] == before["members"][1]["binding_id"]
    route.status = "local"
    driver.tick()
    assert not route.commands
    fresh = call(team, peer, "send_message", to="codex", body="new")["message_id"]
    driver.tick()
    assert len(route.commands) == 1 and route.commands[0][2] == new.target
    assert mid not in str(route.commands) and fresh in str(route.commands)
    with pytest.raises(Rejected):
        call(team, old, "read_inbox", only=fresh)
    assert call(team, new, "read_inbox", only=fresh)["messages"][0]["body"] == "new"
    call(team, new, "ack_message", message_id=fresh)
    assert [d["state"] for d in team.state()["deliveries"]] == ["invalid", "acked"]


@pytest.mark.parametrize(
    ("failure", "note"),
    [
        (b"invalid thread-store request: no rollout found for thread id ", "找不到目标聊天"),
        (b"unexpected CLI error ", "未接受通知"),
        (PermissionError("private"), "安装与权限"),
        (subprocess.TimeoutExpired("private", 15), "通知超时"),
    ],
)
def test_cli_failure_records_only_sanitized_category(tmp_path, monkeypatch, failure, note):
    team = Team(tmp_path / "dispatch.db", Settings())
    identity = link(team, "codex")
    lead(team, "send", to="codex", body="test")

    def failed(args, **kwargs):
        assert args[2:4] == ["--thread", identity.target]
        if isinstance(failure, Exception):
            raise failure
        return subprocess.CompletedProcess(
            args, 1, stderr=failure + identity.target.encode() + b"private"
        )

    monkeypatch.setattr(desktop, "codex_program", lambda: "test-only")
    monkeypatch.setattr(codex_route, "lookup", lambda *_: "local")
    monkeypatch.setattr(subprocess, "run", failed)
    bridge.Driver(team, tmp_path).tick()
    status = team.state()
    assert status["deliveries"][0]["state"] == "uncertain"
    assert note in status["deliveries"][0]["note"]
    assert note in status["timeline"][-1]["note"]
    for value in (identity.target, "private"):
        assert value not in str(status) and value.encode() not in team.store.path.read_bytes()
