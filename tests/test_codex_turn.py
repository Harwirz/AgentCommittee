"""Only throwaway teams, synthetic chat IDs and local HTTP. Never notify a desktop."""

import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from committee import codex_route, codex_turn, desktop, wake
from committee.config import Settings
from committee.core import Team
from committee.errors import Rejected
from committee.simulation import lead
from tests import test_lines as routes
from tests.support import serve
from tests.test_native import call, link, member_info


def setting(team, mode, expected="queue", who="codex"):
    return lead(team, "set_turn_mode", mode=mode, expected_mode=expected, **member_info(team, who))


def native(team):
    return next(m["native"] for m in team.state()["members"] if m["agent_id"] == "codex")


def event(who, stage="PostToolUse", turn="round-1", **kw):
    return codex_turn.Checkpoint(session=who.target, turn=turn, stage=stage, **kw)


def tick(team, who, stage="PostToolUse", turn="round-1", **kw):
    return codex_turn.handle(team, who, event(who, stage, turn, **kw))


def sleep(team, who, duration=90000, tool="clocksleep"):
    return tick(team, who, "PreToolUse", tool=tool, duration_ms=duration).get("hookSpecificOutput", {})


def send(team, peer):
    return call(team, peer, "send_message", to="codex", body="PRIVATE-BODY")["message_id"]


@pytest.fixture
def connected(tmp_path):
    now = [1_800_000_000.0]
    team = Team(tmp_path / "demo.db", Settings(), clock=lambda: now[0])
    return team, link(team, "codex"), link(team, "antigravity"), now


def test_opt_in_and_stale_controls(connected):
    team, who, peer, _ = connected
    assert native(team)["turn_mode"] == "queue"
    assert not tick(team, who, "UserPromptSubmit") and not sleep(team, who)
    assert not native(team)["hook_seen"]
    with pytest.raises(Rejected):
        setting(team, "quick", who="antigravity")
    setting(team, "work")
    with pytest.raises(Rejected):
        setting(team, "quick")
    assert not sleep(team, who) and native(team)["turn_active"]
    setting(team, "quick", "work")
    assert not native(team)["turn_active"]
    assert not sleep(team, who, 1400)
    for name in codex_turn.SLEEP_TOOLS:
        result = sleep(team, who, tool=name)
        assert result["updatedInput"] == {"duration_ms": 15000}
        assert result["permissionDecision"] == "allow"
        assert "read_inbox" not in result["additionalContext"]
    with pytest.raises(Rejected):
        sleep(team, who, tool="shell")
    with pytest.raises(ValidationError):
        event(who, body="private")
    with pytest.raises(ValidationError):
        sleep(team, who, duration=True)
    lead(team, "set_wake", auto=False, **member_info(team, "codex"))
    assert not native(team)["turn_active"] and not sleep(team, who)
    with pytest.raises(Rejected):
        setting(team, "work", "quick")
    setting(team, "queue", "quick")
    lead(team, "set_wake", auto=True, **member_info(team, "codex"))
    mid = send(team, peer)
    assert not tick(team, who) and wake.reserve(team, "codex").message_id == mid


@pytest.mark.parametrize("stage", ["Stop", "Interrupt"])
def test_end_releases_next_turn_without_interrupting_newer_work(connected, stage):
    team, who, peer, _ = connected
    setting(team, "work")
    tick(team, who, "UserPromptSubmit")
    tick(team, who, "UserPromptSubmit", "round-2")
    mid = send(team, peer)
    assert not tick(team, who, stage)
    assert not tick(team, who) and not wake.reserve(team, "codex")
    assert native(team)["turn_active"]
    assert not tick(team, who, stage, "round-2")
    assert not native(team)["turn_active"]
    assert wake.reserve(team, "codex").message_id == mid
    assert not tick(team, who, "PostToolUse", "round-3")


def test_expired_or_lost_stop_and_restart(tmp_path):
    path, secret, now = tmp_path / "restart.db", secrets.token_bytes(32), [1_800_000_000.0]

    def open_team():
        return Team(path, Settings(), clock=lambda: now[0], secret=secret)

    team = open_team()
    who, peer = link(team, "codex"), link(team, "antigravity")
    setting(team, "quick")
    key = str(uuid4())
    tick(team, who, "UserPromptSubmit", key)
    assert key not in json.dumps(team.state()) and key.encode() not in path.read_bytes()
    assert native(team)["turn_active"]
    team = open_team()
    assert not native(team)["hook_seen"] and not native(team)["turn_active"]
    assert native(team)["turn_mode"] == "quick"
    tick(team, who, "UserPromptSubmit")
    mid = send(team, peer)
    assert not wake.reserve(team, "codex")
    now[0] += codex_turn.ACTIVE_SECONDS + 1
    assert wake.reserve(team, "codex").message_id == mid
    assert not tick(team, who)


def test_approval_queued_once_then_real_receipt_only(connected):
    team, who, peer, now = connected
    setting(team, "quick")
    lead(team, "set_approval_mode", mode="manual", expected_revision=0)
    tick(team, who, "UserPromptSubmit")
    mid = send(team, peer)
    assert not tick(team, who) and not wake.reserve(team, "codex")
    assert mid not in str(sleep(team, who))
    lead(team, "decide_message", message_id=mid, approve=False)
    assert not tick(team, who)
    mid = send(team, peer)
    lead(team, "decide_message", message_id=mid, approve=True)
    with ThreadPoolExecutor(6) as pool:
        results = list(
            pool.map(lambda i: wake.reserve(team, "codex") if i % 2 else tick(team, who), range(16))
        )
    notices = [r for r in results if r]
    assert len(notices) == 1
    assert notices[0] == {
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": wake.reminder("demo", mid),
        }
    }
    row = team.state()["deliveries"][0]
    assert row["state"] == "delivering" and row["wake_status"] == "in_turn"
    assert row["claimed_at"] is None and row["acked_at"] is None
    now[0] += team.settings.receipt_seconds + 1
    assert not wake.reserve(team, "codex")
    assert team.state()["deliveries"][0]["state"] == "uncertain"
    assert team.state()["deliveries"][0]["wake_status"] == "turn_late"
    assert not sleep(team, who)
    assert not call(team, who, "read_inbox")["messages"]
    assert call(team, who, "read_inbox", only=mid)["messages"][0]["body"] == "PRIVATE-BODY"
    assert not tick(team, who) and not wake.reserve(team, "codex")
    call(team, who, "ack_message", message_id=mid)
    assert team.state()["deliveries"][0]["state"] == "acked"
    assert team.state()["deliveries"][0]["wake_status"] == "in_turn"


def test_sleep_only_shortens_when_allowed_and_pending_notice_is_immediate(connected):
    team, who, peer, _ = connected
    setting(team, "quick")
    mid = send(team, peer)
    lead(team, "pause", paused=True)
    assert not sleep(team, who)
    lead(team, "pause", paused=False)
    call(team, who, "set_busy", busy=True)
    assert not sleep(team, who)
    call(team, who, "set_busy", busy=False)
    output = sleep(team, who)
    assert output["updatedInput"] == {"duration_ms": 1}
    assert output["additionalContext"] == wake.reminder("demo", mid)
    assert not tick(team, who)
    lead(team, "hold", agent_id="codex", epoch=member_info(team, "codex")["epoch"])
    assert not sleep(team, who) and not native(team)["turn_active"]
    lead(team, "unbind", agent_id="codex")
    with pytest.raises(Rejected):
        tick(team, who)
    with pytest.raises(Rejected):
        link(team, "codex")  # Unbinding does not release the chair's hold.


def test_replacement_never_inherits_quick_mode(connected):
    team, who, _, _ = connected
    setting(team, "quick")
    assert sleep(team, who)
    lead(team, "unbind", agent_id="codex")
    link(team, "codex")
    assert native(team)["turn_mode"] == "queue"
    with pytest.raises(Rejected):
        tick(team, who)


def test_two_lines_never_consume_each_others_delivery(tmp_path):
    lines = routes.directory(tmp_path)
    x, a, b = routes.pair(lines, "first", auto=True)
    y, c, d = routes.pair(lines, "second", auto=True)
    for line in (x, y):
        row = next(m for m in lines.state(line)["members"] if m["agent_id"] == "codex")
        details = {k: row[k] for k in ("agent_id", "epoch", "generation", "binding_id")}
        with pytest.raises(Rejected):
            routes.act(lines, "set_turn_mode", mode="work", expected_mode="queue", **details)
        routes.act(lines, "set_turn_mode", line, mode="work", expected_mode="queue", **details)
    first = routes.call(lines, b, "send_message", to="codex", body="first")["message_id"]
    second = routes.call(lines, d, "send_message", to="codex", body="second")["message_id"]
    assert not lines.checkpoint(routes.endpoint("codex"), event(a))
    with pytest.raises(Rejected):
        lines.checkpoint(a, event(c))
    with pytest.raises(Rejected):
        lines.checkpoint(b, event(b))
    for actor, mid, other in ((a, first, second), (c, second, first)):
        reply = json.dumps(lines.checkpoint(actor, event(actor)))
        assert mid in reply and other not in reply
        assert not lines.checkpoint(actor, event(actor))


def test_mcp_checks_process_thread_and_envelope(tmp_path, monkeypatch):
    with serve(tmp_path / "wire.db") as (team, client):
        who, peer = link(team, "codex"), link(team, "antigravity")
        setting(team, "quick")
        mid = send(team, peer)

        def post(meta, **extra):
            args = {**event(who).model_dump(exclude_none=True), **extra}
            result = (
                client.post(
                    "/mcp",
                    headers={"Authorization": "", "Accept": "application/json, text/event-stream"},
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": "codex_checkpoint", "arguments": args, "_meta": meta},
                    },
                )
                .raise_for_status()
                .json()["result"]
            )
            assert not result["isError"]
            return json.loads(result["content"][0]["text"])

        real = {"threadId": who.target}
        assert post(real) == {}
        monkeypatch.setattr(desktop, "client_type", lambda *_: "codex")
        assert post({}) == post({"threadId": str(uuid4())}) == {}
        assert post(real, session=str(uuid4())) == post(real, prompt="not allowed") == {}
        assert post(real, stage="PreToolUse", tool="other", duration_ms=60000) == {}
        assert not native(team)["hook_seen"]
        assert mid in str(post(real))
        assert not post(real)


def test_hook_payload_is_minimal():
    root = Path(__file__).parents[1] / "plugins" / "codex"
    hooks = json.loads((root / "hooks/hooks.json").read_bytes())["hooks"]
    assert set(hooks) == {"UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "Interrupt"}
    for stage, entries in hooks.items():
        [item] = entries
        [hook] = item["hooks"]
        assert (hook["type"], hook["server"], hook["tool"]) == (
            "mcp_tool",
            "agentcommittee",
            "codex_checkpoint",
        )
        expected = dict(stage=stage, session="${session_id}", turn="${turn_id}")
        if stage == "PreToolUse":
            expected.update(tool="${tool_name}", duration_ms="${tool_input.duration_ms}")
        assert hook["input"] == expected
        assert codex_turn.HANDOFF_BUDGET < hook["timeout"] <= 1


def test_slow_handoff_is_rolled_back_without_sending(connected, monkeypatch):
    from types import SimpleNamespace

    team, who, peer, _ = connected
    setting(team, "work")
    mid = send(team, peer)
    moments = iter([2, 0, 2])
    monkeypatch.setattr(codex_turn, "time", SimpleNamespace(monotonic=lambda: next(moments)))
    assert codex_turn.handle(team, who, event(who), deadline=1) == {}
    with pytest.raises(Rejected, match="超时"):
        codex_turn.handle(team, who, event(who), deadline=1)
    assert not native(team)["turn_active"]
    assert team.state()["deliveries"][0]["state"] == "queued"
    assert wake.reserve(team, "codex").message_id == mid


def test_no_cli_probe_during_active_turn_and_fresh_check_after_stop(connected, monkeypatch):
    team, who, peer, _ = connected
    setting(team, "quick")
    seen = []
    monkeypatch.setattr(codex_route, "lookup", lambda _, addr: seen.append(addr) or "local")
    checks = codex_route.refresh(team, "dummy", {})
    assert seen == [who.target]
    tick(team, who, "UserPromptSubmit")
    mid = send(team, peer)
    assert codex_route.refresh(team, "dummy", checks) == checks
    assert seen == [who.target] and not wake.reserve(team, "codex")
    tick(team, who, "Stop")
    assert codex_route.refresh(team, "dummy", checks) != checks and len(seen) == 2
    assert wake.reserve(team, "codex").message_id == mid


def test_budget_disables_shortening_too(tmp_path):
    now = [1_800_000_000.0]
    team = Team(tmp_path / "budget.db", Settings(wake_limit=1), clock=lambda: now[0])
    who, peer = link(team, "codex"), link(team, "antigravity")
    setting(team, "quick")
    mid = send(team, peer)
    assert mid in str(tick(team, who))
    call(team, who, "read_inbox", only=mid)
    call(team, who, "ack_message", message_id=mid)
    now[0] += team.settings.wake_gap + 1
    send(team, peer)
    assert not sleep(team, who)
    assert native(team)["status"] == "limit" and not native(team)["auto"]
    assert not tick(team, who)
