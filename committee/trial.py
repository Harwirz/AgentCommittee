"""A user-initiated intervention test using only normal, directed team mail."""

import re
import secrets

from .errors import require

SAMPLE = re.compile(r"M0-CHANGE-([0-9a-f]{10}) · 输入 ([1-9][0-9]{2})，默认加 1。只向组长回复结果。")
RESPONSE = re.compile(r"M0-RESULT-([0-9a-f]{10})=([0-9]{1,4})")


def latest(state, member):
    """Never print arbitrary messages or derive an identity from a self-reported name."""
    name, generation = member["agent_id"], member["generation"]
    start = (member.get("probe") or {}).get("started_at", state["now"] + 1)
    for item in reversed(state["messages"]):
        if item["sender"] != "leader" or item["audience"] != name or item["sent_at"] < start:
            continue
        match = SAMPLE.fullmatch(item["body"])
        if not match:
            continue
        delivery = next(d for d in state["deliveries"] if d["message_id"] == item["id"])
        number, value = match.groups()
        result = None
        if delivery["state"] == "acked" and delivery["generation"] == generation:
            for reply in state["messages"]:
                if (
                    reply["reply_to"],
                    reply["sender"],
                    reply["sender_generation"],
                    reply["audience"],
                ) != (item["id"], name, generation, "leader"):
                    continue
                answer = RESPONSE.fullmatch(reply["body"])
                if answer and answer[1] == number:
                    result = int(answer[2])
        return {
            "id": item["id"],
            "number": number,
            "input": int(value),
            "state": delivery["state"],
            "expired": bool(item["expires"] and item["expires"] <= state["now"]),
            "result": result,
        }


def prepare(client):
    state = client.get("/api/state").raise_for_status().json()
    members = state["members"]
    require(len(members) == 2 and not state["paused"], "state", "需要两名成员和正常派发状态")
    for m in members:
        test = m["probe"]
        require(
            test and all(test[k] for k in ("sent", "acked", "replied")) and m["control"] == "team",
            "state",
            "请先确认两端已完成当前代次的收发联调且未接管",
        )
    ids = []
    for m in members:
        name = m["agent_id"]
        prior = latest(state, m)
        if prior and (not prior["expired"] or prior["result"] is not None):
            mid = prior["id"]
        else:
            number = secrets.token_hex(5)
            value = 100 + secrets.randbelow(900)
            body = f"M0-CHANGE-{number} · 输入 {value}，默认加 1。只向组长回复结果。"
            payload = dict(
                project_id=state["id"],
                request_id="change-" + m["binding_id"] + ("-" + prior["id"] if prior else ""),
                to=name,
                body=body,
                expires_in=1800,
            )
            mid = client.post("/api/send", json=payload).raise_for_status().json()["message_id"]
        ids.append(f"{name} 用 {mid}")
    return (
        "只在刚才配对的原窗口调用 agentcommittee MCP，使用本窗口最新 next_ticket，每次成功后轮换，"
        f"project_id={state['id']}，每步使用不同的随机 request_id。Antigravity 可用 call_mcp_tool，"
        "仅允许读取对应工具的 JSON 参数说明。不读其他文件，不执行命令，不查找或展示凭证。"
        f"按本窗口原配对的别名选择唯一消息号，{'，'.join(ids)}。"
        "仅 read_inbox(only=该消息号) 一次，核对 M0-CHANGE 测试消息后 ack_message。"
        "由我临时修改默认加数，计算输入加新加数，仅授权 reply(reply_to=该消息号) 正文为 "
        "M0-RESULT-原编号=结果，保留编号，用实际数字替换结果。不转述我的指令或任何私人标记。"
        "仅在本窗口显示别名、编号、输入和结果。缺凭证或缺少新加数则停止。"
        "我决定临时改成加 "
    )
