import asyncio
from contextlib import AsyncExitStack

import pytest

from committee.config import Settings
from committee.core import Team
from committee.errors import Rejected
from dev.tests.support import Mock, Wire, fields, new_id, serve


async def exchange(leader, url):
    async with AsyncExitStack() as stack:
        windows = [await Wire(url).start(stack) for _ in range(4)]
        agents = windows[:2]
        others = windows[2:]
        names = ["codex", "antigravity"]
        tools = {t.name for t in (await agents[0].session.list_tools()).tools}
        assert {"pair", "send_message", "read_inbox", "ack_message"} <= tools
        assert not {"issue_pair", "unbind", "close", "resume"} & tools
        for name, target, other in zip(names, agents, others, strict=True):
            issue = leader.post("/api/issue_pair", json=fields(agent_id=name))
            issue.raise_for_status()
            code = issue.json()["code"]
            identity = await target.call("pair", code=code)
            assert identity["agent_id"] == name
            with pytest.raises(ValueError, match="invalid_code"):
                await other.call("pair", code=code)
            with pytest.raises(ValueError, match="invalid_ticket"):
                await other.call("read_inbox", ticket="act_" + new_id())

        for i, sender in enumerate(agents):
            recipient = agents[1 - i]
            nonce = new_id()
            rid = new_id()
            original = sender.ticket
            content = {"to": names[1 - i], "body": nonce, "request_id": rid}
            sent = await sender.call("send_message", **content)
            assert sent["delivery_status"] == "queued"
            assert sent == await sender.call("send_message", **content)
            with pytest.raises(ValueError, match="request_conflict"):
                await sender.call("send_message", **{**content, "body": "different"})
            with pytest.raises(ValueError, match="invalid_ticket"):
                await others[i].call("read_inbox", ticket=original)
            with pytest.raises(ValueError, match="project"):
                await recipient.call("read_inbox", project_id="unrelated")
            batch = await recipient.call("read_inbox")
            assert [m["body"] for m in batch["messages"]] == [nonce]
            assert batch["messages"][0]["sender"] == names[i]
            assert not (await recipient.call("read_inbox"))["messages"]
            state = leader.get("/api/state").json()
            assert state["deliveries"][-1]["state"] == "claimed"
            receipt = await recipient.call("ack_message", message_id=sent["message_id"])
            assert receipt["delivery_status"] == "acked"
            await recipient.call("reply", reply_to=sent["message_id"], body="收到 " + nonce)
            reply = (await sender.call("read_inbox"))["messages"][0]
            assert reply["reply_to"] == sent["message_id"]
            await sender.call("ack_message", message_id=reply["id"])
        return agents[0].ticket


def test_live_mcp_four_clients_and_restart(tmp_path):
    db = tmp_path / "test.sqlite"
    with serve(db) as (team, leader):
        ticket = asyncio.run(exchange(leader, team.settings.origin))
        state = leader.get("/api/state").json()
        assert len(state["messages"]) == 4
        assert all(d["state"] == "acked" for d in state["deliveries"])
        assert ticket not in str(state)
        assert ticket.encode() not in db.read_bytes()
    with serve(db) as (team, leader):
        assert len(leader.get("/api/state").json()["messages"]) == 4
        fresh = team.call("list_members", fields(ticket=ticket))["next_ticket"]
        leader.post("/api/unbind", json=fields(agent_id="codex")).raise_for_status()
        with pytest.raises(Rejected, match="凭证"):
            team.call("read_inbox", fields(ticket=fresh))


def test_expiry_and_rebind(tmp_path):
    now = 1000
    team = Team(tmp_path / "probe.db", Settings(), clock=lambda: now)
    code = team.admin("issue_pair", fields(agent_id="codex"))["code"]
    now += 301
    with pytest.raises(Rejected, match="配对"):
        team.call("pair", fields(code=code))
    target = Mock(team, "codex")
    before = target.ticket
    target.pair()
    with pytest.raises(Rejected, match="凭证"):
        team.call("list_members", fields(ticket=before))
    now += 1801
    with pytest.raises(Rejected, match="凭证"):
        target("read_inbox")
    with pytest.raises(Rejected, match="独立数据库"):
        Team(tmp_path / "probe.db", Settings(project_id="other"))


def test_browser_boundary(tmp_path):
    with serve(tmp_path / "security.db") as (team, leader):
        assert leader.get("/api/state", headers={"Authorization": "Bearer fake"}).status_code == 401
        assert leader.get("/api/state", headers={"X-Committee": "0"}).status_code == 403
        assert leader.get("/api/state", headers={"Host": "untrusted.local"}).status_code == 421
        assert (
            leader.post("/mcp", headers={"Origin": "https://example.org"}, json={}).status_code == 403
        )
        assert (
            leader.post("/api/send", json=fields(to="all", body="test", sender="leader")).status_code
            == 422
        )
        assert (
            leader.post("/api/send", json=fields(to="all", body="acp_" + new_id())).status_code == 422
        )
        assert not team.state()["messages"]
