"""Isolated checks for optional short sessions. No system clipboard, models or real data."""

import re
from concurrent.futures import ThreadPoolExecutor
from time import sleep

import pytest

from committee.errors import Rejected
from dev.exercises import lab
from dev.exercises.simulation import lead, request
from dev.tests.support import Mock, serve


def exercise(team):
    return lead(
        team,
        "create_task",
        to="codex",
        reviewer="antigravity",
        title=lab.TITLE,
        instruction="EXERCISE.md NEVER-COPY-TEAM-BODY",
        acceptance=lab.CRITERIA,
    )["task_id"]


def test_bounded_lab_turns_wait_for_actual_work(tmp_path, monkeypatch, capsys):
    with serve(tmp_path / "lab.db") as (team, leader):
        a, b = Mock(team, "codex"), Mock(team, "antigravity")
        root = exercise(team)
        for peer in (a, b):
            peer.collect()
        lead(team, "revise", task_id=root, version=1, acceptance=lab.CRITERIA + [lab.FINAL])
        inputs = iter(["Y", "", ""])
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))
        copied = []
        lab.start(leader, copied.append)
        assert len(copied) == 2
        for peer, prompt in zip((a, b), copied, strict=True):
            assert "本轮授权限时验收" in prompt and "交换分工" in prompt and root in prompt
            assert "NEVER-COPY" not in prompt and "wait_seconds=20" in prompt
            peer.ticket = re.search(r"act_[a-f0-9]{40}", prompt)[0]
            assert peer.ticket not in capsys.readouterr().out and peer.ticket not in str(team.state())
            assert peer("sync")["agent_id"] == peer.name
            assert [m["kind"] for m in peer.collect()] == ["revision"]
        # No new credential, window or message relay is needed for a waiting call.
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(b, "read_inbox", wait_seconds=4)
            sleep(0.15)
            assert not future.done()
            receipt = a("respond_task", task_id=root, version=2, decision="accept")
            msg = future.result(timeout=3)["messages"]
        assert [m["id"] for m in msg] == [receipt["message_id"]]
        b("ack_message", message_id=receipt["message_id"])
        old = b.ticket
        assert not b("read_inbox", wait_seconds=1)["messages"]
        assert old != b.ticket and b("list_members")["members"][0]["available"]
        assert len(team.state()["tasks"]) == 1


def test_lab_refuses_wrong_project_or_uncertain_member_before_issuing(tmp_path):
    with serve(tmp_path / "reject.db") as (team, leader):
        a, b = Mock(team, "codex"), Mock(team, "antigravity")
        root = exercise(team)
        initial = team.state()
        with pytest.raises(Rejected, match="demo"):
            lab.check_round({**initial, "id": "other"})
        a("read_inbox")
        with pytest.raises(Rejected, match="未确认"):
            lab.handoff(leader, initial, "codex", include_swap=True)
        a("hold_self")
        with pytest.raises(Rejected):
            lab.handoff(leader, initial, "antigravity", include_swap=True)
        assert {"agent_id": "codex", "available": False} in b("list_members")["members"]
        lead(team, "revise", task_id=root, version=1, acceptance=["unexpected work"])
        with pytest.raises(Rejected, match="不一致"):
            lab.check_round(team.state())
        assert not any(m["entry_pending"] for m in team.state()["members"])


def test_final_review_resumes_only_reviewer(tmp_path, monkeypatch):
    with serve(tmp_path / "review.db") as (team, leader):
        a, b = Mock(team, "codex"), Mock(team, "antigravity")
        first = lead(
            team,
            "create_task",
            to="antigravity",
            reviewer="codex",
            title=lab.SWAP_TITLE,
            instruction=lab.INSTRUCTIONS,
            acceptance=lab.CRITERIA,
        )
        root = first["task_id"]
        lead(team, "revise", task_id=root, version=1, acceptance=[*lab.CRITERIA, lab.FINAL])
        b.collect()
        b("respond_task", task_id=root, version=2, decision="accept")
        b(
            "submit_result",
            task_id=root,
            version=2,
            summary="演练",
            artifacts=["mean.py"],
            evidence=["验证"],
        )
        monkeypatch.setattr("builtins.input", lambda _: "")
        copied = []
        lab.start(leader, copied.append)
        assert len(copied) == 1 and "最后的独立复核" in copied[0] and "codex" in copied[0]
        assert b("sync")["agent_id"] == "antigravity"
        a.ticket = re.search("act_[a-f0-9]{40}", copied[0])[0]
        assert a("sync")["agent_id"] == "codex"
        assert len(a.collect()) == 3


def submitted(team):
    a, b = Mock(team, "codex"), Mock(team, "antigravity")
    root = exercise(team)
    lead(team, "revise", task_id=root, version=1, acceptance=[*lab.CRITERIA, lab.FINAL])
    a.collect()
    a("respond_task", task_id=root, version=2, decision="accept")
    result = a(
        "submit_result",
        task_id=root,
        version=2,
        summary="NEVER-COPY-RESULT",
        artifacts=["mean.py"],
        evidence=["NEVER-COPY-EVIDENCE"],
    )
    return (
        a,
        b,
        dict(task_id=root, version=2, result_id=result["result_id"], comment="based on my test"),
    )


@pytest.mark.parametrize("verdict", ["pass", "return", "dispute"])
def test_review_only_ticket_is_not_a_general_entry(tmp_path, verdict, capsys):
    with serve(tmp_path / "one.db") as (team, leader):
        a, b, fields = submitted(team)
        copied = []
        with pytest.raises(Rejected, match="无法补交"):
            lab.finish_review(leader, copied.append)
        b.collect()
        lab.finish_review(leader, copied.append)
        with pytest.raises(Rejected, match="无法补交"):
            lab.finish_review(leader, copied.append)
        assert len(copied) == 1 and "NEVER-COPY" not in copied[0]
        assert fields["task_id"] in copied[0] and fields["result_id"] in copied[0]
        ticket = re.search("act_[a-f0-9]{40}", copied[0])[0]
        assert (
            ticket not in capsys.readouterr().out
            and ticket.encode() not in team.store.path.read_bytes()
        )
        assert team.state()["members"][1]["entry_pending"]
        assert a("sync")["agent_id"] == "codex"
        with pytest.raises(Rejected, match="凭证"):
            b("sync")
        params = request(team, ticket=ticket, **fields, verdict=verdict)
        for action, args in [
            ("sync", {}),
            ("read_inbox", {}),
            ("hold_self", {}),
            ("send_message", {"body": "leak", "to": "leader"}),
        ]:
            with pytest.raises(Rejected, match="仅允许"):
                team.call(action, request(team, ticket=ticket, **args))
        for changed in [{"version": 1}, {"task_id": "T-other"}, {"result_id": "R-other"}]:
            with pytest.raises(Rejected):
                team.call("review_result", {**params, **changed})
        response = team.call("review_result", params)
        assert response["complete"] and "next_ticket" not in response
        with pytest.raises(Rejected, match="凭证"):
            team.call("review_result", params)
        assert len(team.state()["reviews"]) == 1 and team.state()["reviews"][0]["verdict"] == verdict
        assert not team.state()["members"][1]["entry_pending"]
        with pytest.raises(Rejected):
            lab.finish_review(leader, copied.append)


@pytest.mark.parametrize("change", ["revise", "hold", "rebind", "expired", "pause", "inbox"])
def test_late_review_checks_control_and_current_version(group, change):
    team, _, _ = group
    _, b, fields = submitted(team)
    b.collect()
    member = team.state()["members"][1]
    identity = {k: member[k] for k in ("agent_id", "epoch", "binding_id", "generation")}
    issued = lead(team, "issue_entry", **identity, only=fields["result_id"])
    ticket = re.search("act_[a-f0-9]{40}", issued["prompt"])[0]
    if change == "revise":
        lead(team, "revise", task_id=fields["task_id"], version=2, acceptance=["new"])
    elif change == "hold":
        lead(team, "hold", agent_id="antigravity", epoch=member["epoch"])
    elif change == "rebind":
        b.pair()
    elif change == "expired":
        team.clock = lambda: issued["expires_at"] + 1
    elif change == "pause":
        lead(team, "pause", paused=True)
    else:
        lead(team, "send", to="antigravity", body="new")
    with pytest.raises(Rejected):
        team.call("review_result", request(team, ticket=ticket, **fields, verdict="pass"))
    assert not team.state()["reviews"]
