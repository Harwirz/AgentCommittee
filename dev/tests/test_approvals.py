"""Member correspondence is moderated before the inbox and wake paths diverge."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from committee import wake
from committee.authority import Principal
from committee.config import Member, Settings
from committee.core import Team
from committee.errors import Rejected
from committee.protocol import COMMANDS
from dev.exercises.simulation import lead
from dev.tests.support import Mock, fields
from dev.tests.test_lines import act, call, directory, edit, pair
from dev.tests.test_workflow import create, result


def mode(team, value="manual", revision=0):
    return lead(team, "set_approval_mode", mode=value, expected_revision=revision)


def decide(team, mid, approve=True, **params):
    return lead(team, "decide_message", message_id=mid, approve=approve, **params)


def test_queue_precedes_even_targeted_read_and_wake_and_survives_restart(tmp_path):
    lines = directory(tmp_path)
    x, a, b = pair(lines, "逐条", auto=True)
    y, c, d = pair(lines, "自由", auto=True)
    assert lines.state(x)["approval_mode"] == "auto"
    act(lines, "set_approval_mode", x, mode="manual", expected_revision=0)
    pending = call(lines, a, "send_message", to=b.source, body="只在审核通过后可见")
    mid = pending["message_id"]
    assert pending["delivery_status"] == "pending_approval"
    assert not lines.state(x)["deliveries"]
    assert not wake.reserve(lines.primary, b.source)
    assert not call(lines, b, "read_inbox", only=mid)["messages"]
    assert not call(lines, b, "sync")["recent_approvals"]
    assert call(lines, a, "sync")["recent_approvals"][0]["state"] == "pending"
    with pytest.raises(Rejected):
        call(lines, b, "ack_message", message_id=mid)
    with pytest.raises(Rejected):
        call(lines, b, "reply", reply_to=mid, body="猜编号")
    with pytest.raises(Rejected):
        act(lines, "reply", x, reply_to=mid, body="未发布")
    assert mid not in str(lines.state(y))
    assert call(lines, c, "send_message", to=d.source, body="照常")["delivery_status"] == "queued"
    assert call(lines, d, "read_inbox")["messages"][0]["body"] == "照常"
    lines = directory(tmp_path)
    assert lines.state(x)["line"]["pending_approvals"] == 1
    assert lines.state(x)["approval_mode"] == "manual"
    with pytest.raises(Rejected):
        act(lines, "decide_message", y, message_id=mid, approve=True)
    act(lines, "decide_message", x, message_id=mid, approve=True)
    notice = wake.reserve(lines.primary, b.source)
    assert notice.message_id == mid and notice.target == b.target
    assert not wake.reserve(lines.primary, b.source)
    assert call(lines, b, "read_inbox", only=mid)["messages"][0]["id"] == mid
    call(lines, b, "ack_message", message_id=mid)
    reply = call(lines, b, "reply", reply_to=mid, body="回复也待审批")
    assert reply["delivery_status"] == "pending_approval"
    act(lines, "decide_message", x, message_id=reply["message_id"], approve=False)
    assert not wake.reserve(lines.primary, a.source)
    assert not call(lines, a, "read_inbox")["messages"]
    assert call(lines, b, "sync")["recent_approvals"][0]["state"] == "rejected"
    assert [m["approval"] for m in lines.export(x)["messages"]] == ["approved", "rejected"]


def test_manual_to_auto_does_not_flush_old_messages_or_lose_them_behind_a_cursor(group):
    team, a, b = group
    before = a("send_message", to="antigravity", body="切换之前")
    mode(team)
    item = dict(to="all", kind="finding", body="先到后批", request_id="exact")
    pending = a("send_message", **item)
    assert a("send_message", **item) == pending
    mid = pending["message_id"]
    mode(team, "auto", 1)
    assert a("send_message", **item) == pending
    after = a("send_message", to="antigravity", body="正常收发")
    batch = b("read_inbox")
    assert [m["id"] for m in batch["messages"]] == [before["message_id"], after["message_id"]]
    assert decide(team, mid, request_id="once") == decide(team, mid, request_id="once")
    assert [m["id"] for m in b("read_inbox", after=batch["cursor"])["messages"]] == [mid]
    assert len(team.state()["deliveries"]) == 3
    assert not b("read_inbox")["messages"]
    with pytest.raises(Rejected, match="设置已经变化"):
        mode(team, "manual", 0)


def test_only_chair_can_decide_and_exactly_one_concurrent_decision_wins(group):
    team, a, b = group
    assert not {"set_approval_mode", "decide_message"} & COMMANDS.keys()
    mode(team)
    mid = a("send_message", to="all", body="竞争")["message_id"]
    data = fields(message_id=mid, approve=True)
    with pytest.raises(Rejected, match="委员长"):
        team.admin("decide_message", data, operator=Principal("member", "codex"))
    with pytest.raises(Rejected):
        a("decide_message", message_id=mid, approve=True)
    with pytest.raises(Rejected):
        a("send_message", to="all", body="不能绕开", workflow=True)

    def try_decision(choice):
        try:
            return decide(team, mid, choice)["delivery_status"]
        except Rejected as exc:
            assert exc.code == "approval"

    with ThreadPoolExecutor(4) as pool:
        outcomes = list(pool.map(try_decision, (True, False, True, False)))
    assert outcomes.count(None) == 3
    assert len(b.collect()) == int("queued" in outcomes)
    assert len([e for e in team.state()["timeline"] if e["category"] == "approval"]) == 1


def test_leader_and_task_traffic_bypass_but_task_chat_still_waits(group):
    team, a, b = group
    mode(team)
    assert a("send_message", to="leader", body="请裁决")["delivery_status"] == "leader_visible"
    leader = lead(team, "send", to="codex", body="指令")
    assert a.collect()[0]["id"] == leader["message_id"]
    assert a("reply", reply_to=leader["message_id"], body="收到")["delivery_status"] == "leader_visible"
    task = create(team)
    a("respond_task", **task, decision="accept")
    pending = a("send_message", **task, to="all", kind="disagreement", body="讨论")
    assert pending["delivery_status"] == "pending_approval"
    assert result(a, task)["delivery_status"] == "queued"
    received = b.collect()
    assert any(m["kind"] == "result" for m in received)
    assert all(m["id"] != pending["message_id"] for m in received)
    lead(team, "cancel", **task)
    with pytest.raises(Rejected):
        decide(team, pending["message_id"])
    assert (
        next(m for m in team.state()["messages"] if m["id"] == pending["message_id"])["approval"]
        == "invalid"
    )


def test_expiry_hold_pause_and_original_binding_are_respected(tmp_path):
    now = [100]
    team = Team(tmp_path / "checks.db", Settings(), clock=lambda: now[0])
    a, b = Mock(team, "codex"), Mock(team, "antigravity")
    mode(team)
    expired = a("send_message", to="antigravity", body="过期", expires_in=1)["message_id"]
    now[0] += 2
    team.maintain()
    assert team.state()["messages"][0]["approval"] == "invalid"
    with pytest.raises(Rejected):
        decide(team, expired)
    mid = a("send_message", to="all", body="接管")["message_id"]
    locked = a("hold_self")
    with pytest.raises(Rejected, match="接管"):
        decide(team, mid)
    lead(team, "resume", agent_id="codex", epoch=locked["epoch"], choice="continue")
    a("sync")
    lead(team, "pause", paused=True)
    decide(team, mid)
    with pytest.raises(Rejected, match="暂停"):
        b("read_inbox")
    lead(team, "pause", paused=False)
    assert [m["id"] for m in b.collect()] == [mid]
    old = a("send_message", to="antigravity", body="旧绑定")["message_id"]
    b.pair()
    with pytest.raises(Rejected):
        decide(team, old)
    assert not b.collect()


def test_broadcast_is_one_decision_and_never_expands_on_restart(tmp_path):
    path = tmp_path / "broadcast.db"
    roster = Settings().members + [Member(agent_id="third", adapter="codex")]
    team = Team(path, Settings(members=roster))
    a = Mock(team, "codex")
    mode(team)
    mid = a("send_message", to="all", body="群发")["message_id"]
    roster.append(Member(agent_id="fourth", adapter="antigravity"))
    team = Team(path, Settings(members=roster))
    decide(team, mid)
    assert {d["recipient"] for d in team.state()["deliveries"]} == {"antigravity", "third"}


def test_ended_line_preserves_history_without_carrying_moderation_forward(tmp_path):
    lines = directory(tmp_path)
    x, a, b = pair(lines, "旧")
    act(lines, "set_approval_mode", x, mode="manual", expected_revision=0)
    mid = call(lines, a, "send_message", to=b.source, body="未放行")["message_id"]
    edit(lines, "end_line", x)
    assert lines.export(x)["messages"][0]["approval"] == "invalid"
    y, _, _ = pair(lines, "新")
    assert lines.state(y)["approval_mode"] == "auto"
    assert not lines.state(y)["line"]["pending_approvals"]
    assert mid not in str(lines.state(y))
    for line in (x, y):
        with pytest.raises(Rejected):
            act(lines, "decide_message", line, message_id=mid, approve=True)
