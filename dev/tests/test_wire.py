"""Run task negotiation on real HTTP, distinct from native client acceptance."""

import asyncio
from contextlib import AsyncExitStack

import pytest

from dev.tests.support import Wire, fields, new_id, serve


async def scenario(url, leader):
    async def receive(client, expected):
        messages = (await client.call("read_inbox"))["messages"]
        assert [m["kind"] for m in messages] == expected
        for message in messages:
            await client.call("ack_message", message_id=message["id"])

    def post(action, **args):
        return leader.post("/api/" + action, json=fields(**args)).raise_for_status().json()

    async with AsyncExitStack() as stack:
        clients = {}
        for name in ("codex", "antigravity"):
            peer = clients[name] = await Wire(url).start(stack)
            code = post("issue_pair", agent_id=name)["code"]
            assert (await peer.call("pair", code=code))["agent_id"] == name
        a, b = clients.values()
        with pytest.raises(ValueError, match="invalid"):
            await a.call("send_message", to="antigravity", sender="leader", body="伪造")
        with pytest.raises(ValueError, match="unknown_action"):
            await b.call("resume", agent_id="codex", choice="continue", epoch=0)
        original = asyncio.create_task(a.call("read_inbox", wait_seconds=5))
        await asyncio.sleep(0.1)
        post("hold", agent_id="codex", epoch=0)
        with pytest.raises(ValueError, match="held"):
            await asyncio.wait_for(original, timeout=3)
        post("resume", agent_id="codex", epoch=1, choice="continue")
        await a.call("sync")
        for actor, reviewer in (("codex", "antigravity"), ("antigravity", "codex")):
            work, peer = clients[actor], clients[reviewer]
            nonce = new_id()
            polling = asyncio.create_task(work.call("read_inbox", wait_seconds=4))
            await asyncio.sleep(0.1)
            task = post(
                "create_task",
                title="检查均值 " + nonce,
                instruction="跑边界用例",
                acceptance=["有最小失败输入"],
                to=actor,
                reviewer=reviewer,
            )
            ref = {"task_id": task["task_id"], "version": 1}
            batch = await asyncio.wait_for(polling, timeout=3)
            assert any(m["id"] == task["message_id"] for m in batch["messages"])
            for m in batch["messages"]:
                await work.call("ack_message", message_id=m["id"])
            assert nonce in (await peer.call("get_task", task_id=ref["task_id"]))["title"]
            await work.call("respond_task", decision="accept", **ref)
            child = await work.call(
                "delegate_task",
                parent_task_id=ref["task_id"],
                parent_version=1,
                title="独立核查",
                to=reviewer,
                instruction="检查测试记录",
                acceptance=["有证据"],
            )
            await receive(peer, ["task", "response", "task"])
            await peer.call(
                "respond_task",
                task_id=child["task_id"],
                version=1,
                decision="reject",
                reason="测试环境不可用",
            )
            await receive(work, ["response"])
            post("cancel", task_id=child["task_id"], version=1)
            await receive(peer, ["cancel"])
            await receive(work, ["cancel"])
            epoch = (await work.call("hold_self"))["epoch"]
            await peer.call("send_message", to=actor, body="更新后再执行")
            with pytest.raises(ValueError, match="held"):
                await work.call("send_message", to=reviewer, body="不应出现")
            post("revise", **ref, acceptance=["空数组抛出 ValueError"])
            assert (await work.call("request_resume"))["control"] == "held"
            post("resume", agent_id=actor, epoch=epoch, choice="continue")
            await work.call("sync")
            await receive(work, ["message", "revision"])
            with pytest.raises(ValueError, match="version"):
                await work.call("submit_result", **ref, summary="旧版")
            ref["version"] = 2
            await work.call("respond_task", decision="accept", **ref)
            result = await work.call(
                "submit_result",
                **ref,
                summary="模拟验证摘要",
                artifacts=["lab/mean.py"],
                evidence=["演示用例结果引用"],
            )
            await receive(peer, ["revision", "response", "result"])
            await peer.call(
                "review_result",
                **ref,
                result_id=result["result_id"],
                verdict="pass",
                comment="已核对消息契约",
            )
            await receive(work, ["review"])
            closed = post("close", **ref)
            assert closed["state"] == "completed"
            for client in (work, peer):
                notices = (await client.call("read_inbox"))["messages"]
                assert [m["id"] for m in notices] == [closed["message_id"]]
                await client.call("ack_message", message_id=closed["message_id"])
        assert [t["state"] for t in leader.get("/api/state").json()["tasks"]] == [
            "completed",
            "cancelled",
            "completed",
            "cancelled",
        ]


def test_full_task_api_over_mcp(tmp_path):
    with serve(tmp_path / "wire.db") as (team, leader):
        asyncio.run(scenario(team.settings.origin, leader))
