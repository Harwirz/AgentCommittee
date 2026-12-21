import re

import pytest

from committee import launcher, trial
from committee.config import Settings
from committee.core import Team
from committee.errors import Rejected
from dev.exercises.simulation import lead, request
from dev.tests.support import Mock, new_id, serve


def ticket(prompt):
    return re.search("act_[a-f0-9]{40}", prompt)[0]


def identity(team, name):
    member = next(m for m in team.state()["members"] if m["agent_id"] == name)
    return {k: member[k] for k in ("agent_id", "binding_id", "generation", "epoch")}


def test_new_turn_needs_leader_and_sync(group):
    team, a, _ = group
    ref = identity(team, "codex")
    rid = new_id()
    old = a.ticket
    issued = lead(team, "issue_entry", **ref, request_id=rid)
    assert [m["entry_pending"] for m in team.state()["members"]] == [True, False]
    first = ticket(issued["prompt"])
    assert issued == lead(team, "issue_entry", **ref, request_id=rid)
    assert first.encode() not in team.store.path.read_bytes()
    assert first not in str(team.state())
    with pytest.raises(Rejected, match="凭证"):
        team.call("list_members", request(team, ticket=old))
    with pytest.raises(Rejected, match="先调用"):
        team.call("read_inbox", request(team, ticket=first))
    with pytest.raises(Rejected, match="没有该操作"):
        team.call("issue_entry", request(team, ticket=first, **ref))
    a.ticket = first
    assert a("sync")["agent_id"] == "codex"
    assert not team.state()["members"][0]["entry_pending"]
    with pytest.raises(Rejected, match="凭证"):
        team.call("sync", request(team, ticket=first))
    a("send_message", to="antigravity", body="新一轮")
    assert ref == identity(team, "codex")
    a.pair()
    with pytest.raises(Rejected, match="绑定"):
        lead(team, "issue_entry", **ref)
    assert len(team.state()["messages"]) == 1


def test_entry_expiry_and_control_epoch(tmp_path):
    now = 100
    team = Team(tmp_path / "one.db", Settings(pair_seconds=30), clock=lambda: now)
    a = Mock(team, "codex")
    ref = identity(team, "codex")
    a.ticket = ticket(lead(team, "issue_entry", **ref)["prompt"])
    now += 31
    assert not team.state()["members"][0]["entry_pending"]
    with pytest.raises(Rejected, match="凭证"):
        a("sync")
    a.ticket = ticket(lead(team, "issue_entry", **ref)["prompt"])
    lead(team, "hold", agent_id="codex", epoch=0)
    assert not team.state()["members"][0]["entry_pending"]
    with pytest.raises(Rejected, match="接管"):
        lead(team, "issue_entry", **identity(team, "codex"))
    lead(team, "resume", agent_id="codex", epoch=1, choice="continue")
    with pytest.raises(Rejected, match="接管"):
        a("sync")


def test_entry_restricts_to_one_test_and_consumes_approval(tmp_path, monkeypatch, capsys):
    clip = []
    with serve(tmp_path / "entry.db") as (team, leader):
        membership = {}
        for name in ("codex", "antigravity"):
            sample = lead(team, "probe", agent_id=name)
            code = re.search("acp_[0-9a-f]{32}", sample["prompt"])[0]
            key = team.call("pair", request(team, code=code))["next_ticket"]
            for action, args in [
                ("send_message", dict(to="leader", body="M0-TX-" + sample["tx"])),
                ("read_inbox", dict(only=sample["message_id"])),
                ("ack_message", dict(message_id=sample["message_id"])),
                ("reply", dict(reply_to=sample["message_id"], body="M0-ACK-" + sample["rx"])),
            ]:
                key = team.call(action, request(team, ticket=key, **args))["next_ticket"]
            membership[name] = identity(team, name)
        trial.prepare(leader)
        ordinary = lead(team, "send", to="codex", body="此消息不可通过测试票领取")["message_id"]
        with pytest.raises(Rejected, match="仅可补领"):
            lead(team, "issue_entry", **membership["codex"], only=ordinary)
        monkeypatch.setattr(launcher, "copy", clip.append)
        monkeypatch.setattr(launcher, "key", lambda _: leader.headers["Authorization"].split()[1])
        launcher.entry(team.settings, "codex")
        key = ticket(clip[0])
        sample = trial.latest(team.state(), team.state()["members"][0])
        assert sample["number"] not in clip[0] and key not in str(capsys.readouterr())
        for action, args in [
            ("read_inbox", {}),
            ("read_inbox", dict(only=ordinary)),
            ("sync", {}),
            ("send_message", dict(to="antigravity", body="额外操作")),
        ]:
            with pytest.raises(Rejected, match="仅允许"):
                team.call(action, request(team, ticket=key, **args))
        item = sample["id"]
        step = team.call("read_inbox", request(team, ticket=key, only=item))
        assert step["messages"][0]["id"] == item
        step = team.call("ack_message", request(team, ticket=step["next_ticket"], message_id=item))
        # Lost the reply step. Issue a scoped one-use replacement. No second delivery.
        launcher.entry(team.settings, "codex")
        assert "只调用一次 reply" in clip[-1]
        assert sample["number"] in clip[-1]
        with pytest.raises(Rejected, match="凭证"):
            team.call("reply", request(team, ticket=step["next_ticket"], reply_to=item, body="无效"))
        reply = request(team, ticket=ticket(clip[-1]), reply_to=item, body="私人内容")
        with pytest.raises(Rejected, match="原编号"):
            team.call("reply", reply)
        reply["body"] = "M0-RESULT-" + sample["number"] + "=" + str(sample["input"] + 4)
        done = team.call("reply", reply)
        assert done["complete"] and "next_ticket" not in done
        with pytest.raises(Rejected, match="仅可补领"):
            lead(team, "issue_entry", **membership["codex"], only=item)
        with pytest.raises(Rejected, match="凭证"):
            team.call("reply", reply)
        assert trial.latest(team.state(), team.state()["members"][0])["result"] == sample["input"] + 4
        assert team.state()["members"][0]["counts"]["queued"] == 1
        launcher.entry(team.settings, "codex")
        fresh = ticket(clip[-1])
        assert team.call("sync", request(team, ticket=fresh))["queued"] == 1
