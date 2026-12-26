"""The member contract is independent of desktop products and never grants chair access."""

from uuid import uuid4

import pytest

from committee.adapters import ADAPTERS, Adapter
from committee.authority import Principal
from committee.config import Member, Settings
from committee.core import Team
from committee.errors import Rejected, require
from committee.protocol import COMMANDS, Identity, MemberPort
from dev.exercises.simulation import lead, request


def test_owner_permission_cannot_be_claimed_by_a_member(group):
    team, actor, _ = group
    data = request(team, paused=True)
    team.admin("pause", data)
    previous = team.state()["revision"]
    for principal in [
        Principal("member", actor.name),
        Principal("member", "owner"),
        Principal("human", "leader"),
    ]:
        with pytest.raises(Rejected, match="人类委员长"):
            team.admin("pause", data, operator=principal)
    for action in (
        "pause",
        "issue_pair",
        "resolve_delivery",
        "decide_link",
        "hold",
        "resume",
        "stop",
        "close",
        "state",
    ):
        assert action not in COMMANDS
        with pytest.raises(Rejected, match="成员操作"):
            MemberPort(team.call).call(action, data)
    assert team.state()["revision"] == previous


def test_explicit_peer_when_roster_ambiguous_and_protocol_independent(tmp_path, monkeypatch):
    def validate_stub(name):
        require(name.startswith("room-") and name[5:].isdecimal(), "address", "测试地址无效")
        return name

    # No vendor application, plugins or network access. Only an in-memory fake transport.
    monkeypatch.setitem(ADAPTERS, "test", Adapter("模拟新协议", normalize=validate_stub))
    settings = Settings()
    settings.members.append(Member(agent_id="test_member", adapter="test"))
    team = Team(tmp_path / "ports.db", settings)
    port = MemberPort(team.call)
    codex = Identity("codex", str(uuid4()))
    foreign = Identity("test", "room-789")

    def connect(**params):
        return port.call("connect", request(team, **params), identity=codex)

    with pytest.raises(Rejected, match="明确指定"):
        connect(peer_conversation_id=foreign.target)
    with pytest.raises(Rejected, match="测试地址"):
        connect(peer_agent="test_member", peer_conversation_id=codex.target)
    proposal = connect(peer_agent="test_member", peer_conversation_id=foreign.target)
    with pytest.raises(Rejected, match="定向通知"):
        lead(team, "decide_link", proposal=proposal["proposal"], approve=True)
    assert not any(m["native"] for m in team.state()["members"])
    lead(team, "decide_link", proposal=proposal["proposal"], approve=True, auto=False)
    mid = port.call(
        "send_message", request(team, to="test_member", body="触发合约测试"), identity=codex
    )
    msg = port.call("read_inbox", request(team), identity=foreign)["messages"][0]
    assert msg["sender"] == "codex" and msg["id"] == mid["message_id"]
    assert (
        port.call("ack_message", request(team, message_id=msg["id"]), identity=foreign)[
            "delivery_status"
        ]
        == "acked"
    )
    assert not team.state()["members"][1]["native"]
