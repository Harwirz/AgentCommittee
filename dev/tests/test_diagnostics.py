import asyncio
import re
from contextlib import AsyncExitStack

import pytest

from committee import launcher
from committee.config import Settings
from committee.core import Team
from committee.errors import Rejected
from dev.exercises.simulation import lead
from dev.tests.support import Mock, Wire, new_id, serve


def test_probe_only_claims_its_random_message(tmp_path, monkeypatch):
    clipboard = []
    with serve(tmp_path / "probe.db") as (team, leader):
        lead(team, "send", to="codex", body="常规任务不应被联调领取")
        monkeypatch.setattr(launcher, "copy", clipboard.append)
        monkeypatch.setattr(launcher, "key", lambda _: leader.headers["Authorization"].split()[1])
        launcher.probe(team.settings, "codex")
        assert len(clipboard) == 1
        status = team.state()["members"][0]["probe"]
        assert status["rx"] not in clipboard[0] and status["tx"] in clipboard[0]
        code = re.search("acp_[a-f0-9]{32}", clipboard[0]).group()

        async def verify():
            async with AsyncExitStack() as stack:
                wire = await Wire(team.settings.origin).start(stack)
                info = await wire.session.call_tool("connection_check", {})
                assert info.structuredContent["service_id"] == team.service_id
                assert "members" not in info.structuredContent
                await wire.call("pair", code=code)
                await wire.call("send_message", to="leader", body="M0-TX-" + status["tx"])
                message = (await wire.call("read_inbox", only=status["message_id"]))["messages"]
                assert len(message) == 1 and message[0]["body"] == "M0-RX-" + status["rx"]
                await wire.call("ack_message", message_id=status["message_id"])
                await wire.call("reply", reply_to=status["message_id"], body="M0-ACK-" + status["rx"])

        asyncio.run(verify())
        state = team.state()
        current = state["members"][0]
        assert all(current["probe"][k] for k in ("sent", "acked", "replied"))
        assert current["counts"]["queued"] == 1
        assert code not in str(state) and code.encode() not in team.store.path.read_bytes()
        lead(team, "unbind", agent_id="codex")
        assert team.state()["members"][0]["probe"] is None


def test_requeue_advances_position_even_after_reconnect(group):
    team, a, b = group
    item = b("send_message", to="codex", body="检查")
    rid = new_id()
    first = a("read_inbox", request_id=rid)
    assert a("read_inbox", request_id=rid) == first
    with pytest.raises(Rejected, match="请求号"):
        a("read_inbox", request_id=rid, after=1)
    assert first["messages"][0]["id"] == item["message_id"]
    a.team = team = Team(team.store.path, team.settings)
    assert team.state()["deliveries"][0]["state"] == "uncertain"
    assert a("read_inbox")["messages"] == []
    lead(team, "resolve_delivery", message_id=item["message_id"], agent_id="codex", choice="requeue")
    second = a("read_inbox", after=first["cursor"])
    assert second["cursor"] > first["cursor"] and second["messages"][0]["id"] == item["message_id"]
    with pytest.raises(Rejected, match="已失效"):
        a("read_inbox", request_id=rid)


def test_expired_ack_never_redelivers_automatically(tmp_path):
    now = 1000
    team = Team(tmp_path / "team.db", Settings(receipt_seconds=10), clock=lambda: now)
    a = Mock(team, "codex")
    item = lead(team, "send", to="codex", body="执行一次")
    a("read_inbox")
    now += 11
    team.maintain()
    assert team.state()["deliveries"][0]["state"] == "uncertain"
    assert a("read_inbox")["messages"] == []
    a("ack_message", message_id=item["message_id"])
    assert team.state()["deliveries"][0]["state"] == "acked"
    with pytest.raises(Rejected):
        lead(
            team, "resolve_delivery", agent_id="codex", message_id=item["message_id"], choice="requeue"
        )


def test_empty_inbox_distinguishes_an_earlier_receipt_from_no_delivery(group):
    team, a, b = group
    item = lead(team, "send", to="codex", body="不应出现在收件历史摘要")
    assert len(a.collect()) == 1
    batch = a("read_inbox")
    assert not batch["messages"] and "不重复投递" in batch["note"]
    status = a("sync")
    recent = status["recent_receipts"]
    assert recent[0]["message_id"] == item["message_id"] and recent[0]["state"] == "acked"
    assert "不应出现在" not in str(status)
    assert b("sync")["recent_receipts"] == []
    a.pair()
    assert a("sync")["recent_receipts"] == []
