import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from committee.config import Member, Settings
from committee.core import Team
from committee.errors import Rejected
from dev.exercises.simulation import lead
from dev.tests.support import Mock, fields, new_id


def create(team, assignee="codex", **kwargs):
    request = dict(
        to=assignee,
        reviewer="antigravity" if assignee == "codex" else "codex",
        title="检查空数组",
        instruction="执行均值测试",
        acceptance=["记录实际异常"],
    )
    result = lead(team, "create_task", **{**request, **kwargs})
    return {"task_id": result["task_id"], "version": result["version"]}


def result(actor, task):
    return actor(
        "submit_result",
        **task,
        summary="已测试",
        artifacts=["lab/mean.py"],
        evidence=["mean([]) 抛出 ValueError"],
    )


def test_idempotency_and_scope(group):
    team, a, b = group
    rid = new_id()
    parent = create(team, request_id=rid)
    assert create(team, request_id=rid) == parent
    with pytest.raises(Rejected, match="相同请求号"):
        create(team, "antigravity", request_id=rid)
    issue = dict(
        request_id=new_id(),
        parent_task_id=parent["task_id"],
        parent_version=1,
        to="antigravity",
        title="找失败用例",
        instruction="给出最短输入",
        acceptance=["有证据"],
    )
    one = a("delegate_task", **issue)
    assert a("delegate_task", **issue) == one
    assert len(team.state()["tasks"]) == 2
    assert one["delivery_status"] == "queued"
    with pytest.raises(Rejected, match="相同请求号"):
        a("delegate_task", **{**issue, "title": "改变任务"})
    with pytest.raises(Rejected, match="验收条件"):
        a("delegate_task", **{**issue, "request_id": new_id(), "parent_version": 2})
    with pytest.raises(Rejected, match="需提供"):
        b("respond_task", task_id=one["task_id"], version=1, decision="reject")
    notice = b(
        "respond_task", task_id=one["task_id"], version=1, decision="reject", reason="缺独立环境"
    )
    assert notice["state"] == "blocked"
    assert any(m["body"].endswith("缺独立环境") for m in a.collect())
    assert team.state()["tasks"][1]["blocker"] == "reject"


def test_control_blocks_both_directions_and_stale_execution(group):
    team, a, b = group
    task = create(team)
    a("respond_task", **task, decision="accept")
    hold = lead(team, "hold", agent_id="codex", epoch=0)
    assert hold["dispatch_stopped"] and hold["prior_work_stopped"] is None
    for tool, params in [
        ("send_message", dict(to="antigravity", body="不应发布")),
        ("read_inbox", {}),
        ("submit_result", dict(**task, summary="不应发布")),
        ("get_task", dict(task_id=task["task_id"])),
    ]:
        with pytest.raises(Rejected, match="接管"):
            a(tool, **params)
    assert {"agent_id": "codex", "available": False} in b("list_members")["members"]
    b("send_message", to="codex", body="待处理")
    assert a("request_resume")["control"] == "held"
    with pytest.raises(Rejected):
        a("resume", agent_id="codex", epoch=1, choice="continue")
    with pytest.raises(Rejected, match="控制代次"):
        lead(team, "resume", agent_id="codex", epoch=0, choice="continue")
    lead(team, "resume", agent_id="codex", epoch=hold["epoch"], choice="continue")
    with pytest.raises(Rejected, match="sync"):
        result(a, task)
    assert a("sync")["queued"] == 2
    assert "待处理" in [m["body"] for m in a.collect()]
    with pytest.raises(Rejected, match="代次"):
        result(a, task)
    a("respond_task", **task, decision="accept")
    result(a, task)
    assert "不应发布" not in json.dumps(team.state(), ensure_ascii=False)


def test_hold_after_claim_ack_is_only_status(group):
    team, a, b = group
    message = b("send_message", to="codex", body="检查")
    batch = a("read_inbox")
    assert len(batch["messages"]) == 1
    a("hold_self")
    assert team.state()["deliveries"][0]["state"] == "uncertain"
    a("ack_message", message_id=message["message_id"])
    assert team.state()["deliveries"][0]["state"] == "acked"
    with pytest.raises(Rejected, match="接管"):
        a("reply", reply_to=message["message_id"], body="不允许")


def test_dequeue_hold_race(group):
    team, a, b = group
    for i in range(12):
        message = b("send_message", to="codex", body=f"信件 {i}")
        barrier = Barrier(2)

        def claim(barrier=barrier):
            barrier.wait()
            try:
                return a("read_inbox")["messages"]
            except Rejected as e:
                assert e.code == "held"
                return []

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(claim)
            barrier.wait()
            lead(team, "hold", agent_id="codex", epoch=2 * i)
            claimed = future.result(timeout=5)
        d = next(d for d in team.state()["deliveries"] if d["message_id"] == message["message_id"])
        assert d["state"] == ("uncertain" if claimed else "queued")
        with pytest.raises(Rejected, match="接管"):
            a("read_inbox")
        if claimed:
            a("ack_message", message_id=d["message_id"])
        lead(team, "resume", agent_id="codex", epoch=2 * i + 1, choice="continue")
        a("sync")
        a.collect()


def test_restart_keeps_hold_and_filters_obsolete_tasks(tmp_path):
    now = 10000
    path = tmp_path / "team.db"
    team = Team(path, Settings(), clock=lambda: now)
    a = Mock(team, "codex")
    stale = create(team)
    survivor = create(team)
    a("respond_task", **survivor, decision="accept")
    a("hold_self")
    lead(team, "cancel", **stale)
    lead(team, "revise", **survivor, acceptance=["仅 ValueError"])
    lead(team, "send", to="codex", body="到期丢弃", expires_in=1)
    now += 2
    a.team = team = Team(path, Settings(), clock=lambda: now)
    with pytest.raises(Rejected, match="接管"):
        a("read_inbox")
    lead(team, "resume", agent_id="codex", epoch=1, choice="continue")
    changes = a("sync")
    assert [(t["id"], t["version"]) for t in changes["current_tasks"]] == [(survivor["task_id"], 2)]
    messages = a.collect()
    assert [(m["kind"], m["version"]) for m in messages] == [("cancel", 1), ("revision", 2)]
    with pytest.raises(Rejected, match="已结束"):
        a("respond_task", **stale, decision="accept")
    with pytest.raises(Rejected, match="验收条件"):
        result(a, survivor)
    survivor["version"] = 2
    a("respond_task", **survivor, decision="accept")
    assert result(a, survivor)["has_evidence"]


@pytest.mark.parametrize("choice", ["reassign", "terminate"])
def test_resume_uses_explicit_leader_choice(group, choice):
    team, a, _ = group
    create(team)
    a("hold_self")
    lead(
        team,
        "resume",
        agent_id="codex",
        choice=choice,
        expected_revision=team.state()["revision"],
        epoch=1,
        to="antigravity" if choice == "reassign" else None,
    )
    task = team.state()["tasks"][0]
    assert task["state"] == ("pending" if choice == "reassign" else "cancelled")
    if choice == "reassign":
        assert (task["assignee"], task["reviewer"], task["version"]) == ("antigravity", "codex", 2)


def test_insufficient_evidence_dispute_and_budget(group):
    team, a, b = group
    task = create(team, max_rework=1)
    a("respond_task", **task, decision="accept")
    for unsafe in ("../outside.txt", "/root/key", "C:\\secrets", "https://example.org/result"):
        with pytest.raises(Rejected):
            a("submit_result", **task, summary="无效引用", artifacts=[unsafe])
    stub = a("submit_result", **task, summary="只报退出码为 0")
    assert not stub["has_evidence"]
    with pytest.raises(Rejected, match="证据"):
        b("review_result", **task, result_id=stub["result_id"], verdict="pass", comment="先通过")
    with pytest.raises(Rejected, match="复核通过"):
        lead(team, "close", **task)
    b("review_result", **task, result_id=stub["result_id"], verdict="return", comment="请补充证据")
    task["version"] += 1
    a("respond_task", **task, decision="accept")
    proof = result(a, task)
    with pytest.raises(Rejected, match="仅指定"):
        a("review_result", **task, result_id=proof["result_id"], verdict="pass", comment="自己复核")
    b(
        "review_result",
        **task,
        result_id=proof["result_id"],
        verdict="dispute",
        comment="与验收条件冲突",
    )
    assert team.state()["tasks"][0]["blocker"] == "dispute"
    lead(team, "return_task", **task, comment="重做")
    assert team.state()["tasks"][0]["blocker"] == "budget"


def test_wait_cycle_and_timeout(tmp_path):
    now = 10000
    team = Team(tmp_path / "team.db", Settings(timeout_minutes=1), clock=lambda: now)
    a, b = Mock(team, "codex"), Mock(team, "antigravity")
    first, second = create(team), create(team, "antigravity")
    a("respond_task", **first, decision="accept")
    b("respond_task", **second, decision="accept")
    a("respond_task", **first, decision="wait", reason="等第二项", wait_for=second["task_id"])
    b("respond_task", **second, decision="wait", reason="等第一项", wait_for=first["task_id"])
    assert [t["blocker"] for t in team.state()["tasks"]] == ["cycle", "cycle"]
    create(team)
    now += 61
    team.maintain()
    assert team.state()["tasks"][-1]["blocker"] == "timeout"


def test_depth_budget_and_rejected_dependencies_stop_without_extra_children(tmp_path):
    team = Team(tmp_path / "limited.db", Settings(max_depth=1))
    a, b = Mock(team, "codex"), Mock(team, "antigravity")
    root = create(team)
    first = a(
        "delegate_task",
        to="antigravity",
        parent_task_id=root["task_id"],
        parent_version=1,
        title="一次委派",
        instruction="核对原始样例",
        acceptance=["输出实际结果"],
    )
    denied = b(
        "delegate_task",
        to="codex",
        parent_task_id=first["task_id"],
        parent_version=1,
        title="超出层级",
        instruction="继续分派",
        acceptance=["记录结论"],
    )
    assert denied["state"] == "blocked" and denied["reason"] == "depth"
    state = team.state()
    assert len(state["tasks"]) == 2 and state["tasks"][-1]["blocker"] == "depth"
    assert "超出层级" not in str(state["messages"])
    with pytest.raises(Rejected, match="阻塞"):
        b(
            "delegate_task",
            to="codex",
            parent_task_id=first["task_id"],
            parent_version=1,
            title="再次尝试",
            instruction="继续分派",
            acceptance=["记录结论"],
        )
    lead(team, "revise", **root, acceptance=["组长修订目标"])
    assert team.state()["tasks"][-1]["state"] == "cancelled"


def test_no_close_on_unresolved_job_or_child(group):
    team, a, b = group
    ref = create(team)
    a("respond_task", **ref, decision="accept")
    a("record_job", job_id="running-job", state="running", ref="local/result", **ref)
    child = a(
        "delegate_task",
        to="antigravity",
        parent_task_id=ref["task_id"],
        parent_version=1,
        title="待处理",
        instruction="独立计算",
        acceptance=["证据"],
    )
    proof = result(a, ref)
    params = dict(**ref, result_id=proof["result_id"], verdict="pass", comment="测试")
    with pytest.raises(Rejected, match="外部作业"):
        b("review_result", **params)
    lead(team, "resolve_job", job_id="running-job", state="ended", ref="verified/report")
    with pytest.raises(Rejected, match="委派"):
        b("review_result", **params)
    lead(team, "cancel", task_id=child["task_id"], version=1)
    b("review_result", **params)
    assert lead(team, "close", **ref)["state"] == "completed"


def test_private_scopes_and_approved_statement(tmp_path, caplog):
    settings = Settings()
    settings.members.append(Member(agent_id="third", adapter="mock", target_model="模拟"))
    team = Team(tmp_path / "team.db", settings)
    a, b, c = (Mock(team, n) for n in ("codex", "antigravity", "third"))
    parent = create(team)
    for peer in (a, b, c):
        peer.collect()
    child = a(
        "delegate_task",
        to="antigravity",
        title="定向",
        instruction="独立测试",
        acceptance=["结果"],
        parent_task_id=parent["task_id"],
        parent_version=1,
    )
    b.collect()
    b("reply", reply_to=child["message_id"], body="定向回复", version=1)
    assert c.collect() == []
    with pytest.raises(Rejected):
        c("get_task", task_id=child["task_id"])
    with pytest.raises(Rejected):
        c("reply", reply_to=child["message_id"], body="第三方回复", version=1)
    with pytest.raises(Rejected):
        b("send_message", to="all", body="不允许扩大", task_id=child["task_id"], version=1)
    markers = [secrets.token_hex(20) for _ in range(2)]
    for p, s in zip((a, b), markers, strict=True):
        p.private.append(s)
    a("hold_self")
    lead(team, "publish", to="all", body="空数组应抛出 ValueError")
    public = c.collect()
    assert [m["body"] for m in public] == ["空数组应抛出 ValueError"]
    for s in markers:
        assert s not in json.dumps(team.state()) and s not in caplog.text
        assert s.encode() not in team.store.path.read_bytes() and s not in str(public)


def test_lost_external_receipt_cannot_rerun(group):
    team, a, b = group
    task = create(team)
    a("respond_task", **task, decision="accept")
    job = dict(job_id="job-001", ref="run-001", **task)
    a("record_job", **job, state="running")
    a("record_job", **job, state="unknown")
    with pytest.raises(Rejected, match="核实"):
        a("record_job", **{**job, "job_id": "job-002"}, state="running")
    a("hold_self")
    a.team = b.team = team = Team(team.store.path, team.settings)
    assert team.state()["jobs"][0]["state"] == "unknown"
    lead(team, "resume", agent_id="codex", choice="continue", epoch=1)
    a("sync")
    with pytest.raises(Rejected, match="核实"):
        a("respond_task", **task, decision="accept")
    lead(team, "resolve_job", job_id="job-001", ref="reviewed/output", state="ended")
    a("respond_task", **task, decision="accept")
    with pytest.raises(Rejected, match="重跑"):
        a("record_job", **job, state="running")
    assert len(team.state()["jobs"]) == 1 and team.state()["jobs"][0]["state"] == "ended"


def test_same_session_proof_is_consumed_once(group):
    team, a, _ = group
    ticket = a.ticket

    def send(idx):
        try:
            team.call("send_message", fields(ticket=ticket, to="antigravity", body=str(idx)))
        except Rejected as exc:
            return exc.code
        return "ok"

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(send, range(6)))
    assert results.count("ok") == 1 and results.count("invalid_ticket") == 5
    assert len(team.state()["messages"]) == 1


def test_stale_preview_cannot_cancel_or_reassign_new_arrivals(group):
    team, a, _ = group
    create(team)
    a("hold_self")
    snapshot = team.state()["revision"]
    create(team)
    for params in ({"choice": "terminate"}, {"choice": "reassign", "to": "antigravity"}):
        with pytest.raises(Rejected, match="最新积压"):
            lead(team, "resume", agent_id="codex", epoch=1, expected_revision=snapshot, **params)
    assert team.state()["members"][0]["control"] == "held"
    assert all(t["state"] == "pending" and t["assignee"] == "codex" for t in team.state()["tasks"])


def test_reassign_direct_request_preserves_audience(tmp_path):
    options = Settings()
    options.members.append(Member(agent_id="third", adapter="mock", target_model="模拟"))
    team = Team(tmp_path / "team.db", options)
    a, b, c = (Mock(team, n) for n in ("codex", "antigravity", "third"))
    parent = create(team)
    c.collect()
    child = a(
        "delegate_task",
        parent_task_id=parent["task_id"],
        parent_version=1,
        to="antigravity",
        title="定向请求",
        instruction="核对一个数",
        acceptance=["复算"],
    )
    ref = {"task_id": child["task_id"], "version": 1}
    with pytest.raises(Rejected, match="原参与者"):
        lead(team, "reassign", **ref, to="third", reviewer="codex")
    b("hold_self")
    lead(
        team,
        "resume",
        agent_id="antigravity",
        epoch=1,
        choice="reassign",
        to="codex",
        expected_revision=team.state()["revision"],
    )
    b("sync")
    child = b("get_task", task_id=ref["task_id"])
    assert (child["assignee"], child["reviewer"], child["version"]) == ("codex", "antigravity", 2)
    a("send_message", to="antigravity", task_id=ref["task_id"], version=2, body="仅原参与者")
    assert b.collect()[-1]["body"] == "仅原参与者"
    assert c.collect() == []
    with pytest.raises(Rejected):
        c("get_task", task_id=ref["task_id"])
