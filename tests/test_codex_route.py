"""Offline coverage for native notification eligibility. No user profile or real sends."""

import io
import json
import secrets
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

from committee import bridge, codex_route, desktop, wake, web
from committee.config import Settings
from committee.core import Team
from committee.simulation import lead
from tests.test_native import call, link, member_info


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
    assert team.state()["deliveries"][0]["state"] == "delivering"
    assert team.state()["deliveries"][0]["acked_at"] is None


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
