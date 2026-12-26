"""The server can verify matching nonces, never which window the operator saw."""

import secrets

from . import binding, mail
from .errors import require


def issue(db, now, settings, name, code):
    row = binding.member(db, name)
    require(row["control"] == "team", "held", "接管中无法联调")
    require(not db.execute("SELECT paused FROM project").fetchone()[0], "paused", "请先恢复全组派发")
    pairing = binding.issue(db, name, code, now + settings.pair_seconds)
    tx, rx = secrets.token_hex(6), secrets.token_hex(6)
    item = mail.enqueue(
        db, now, "leader", name, "M0-RX-" + rx, kind="probe", expires_in=settings.pair_seconds + 300
    )
    db.execute(
        "INSERT INTO probes VALUES(?,?,?,?,?)",
        (name, pairing["generation"], tx, item["message_id"], now),
    )
    return {**pairing, "tx": tx, "rx": rx, "message_id": item["message_id"]}


def status(db, row):
    identity = (row["id"], row["generation"])
    test = db.execute(
        """SELECT p.*,m.body,d.state,d.generation AS claimed_by FROM probes p
        JOIN messages m ON m.id=p.message_id JOIN delivery d ON d.message_id=m.id
        WHERE p.agent_id=? AND p.generation=? AND d.recipient=p.agent_id""",
        identity,
    ).fetchone()
    if not test:
        return None

    def sent(kind, body, ref):
        return bool(
            db.execute(
                """SELECT 1 FROM messages WHERE sender=? AND sender_generation=?
           AND audience='leader' AND kind=? AND body=? AND reply_to IS ?""",
                (*identity, kind, body, ref),
            ).fetchone()
        )

    rx = test["body"].removeprefix("M0-RX-")
    return {
        "sent": sent("message", "M0-TX-" + test["tx"], None),
        "acked": test["state"] == "acked" and test["claimed_by"] == row["generation"],
        "replied": sent("reply", "M0-ACK-" + rx, test["message_id"]),
        "tx": test["tx"],
        "rx": rx,
        "message_id": test["message_id"],
        "started_at": test["started_at"],
    }


def prompt(project, sample):
    return (
        "本窗口是委员长选定的 M0 测试窗口。只调用 agentcommittee MCP。"
        "Antigravity 可用 call_mcp_tool，ServerName=agentcommittee，"
        "仅允许按需读取 ~/.gemini/antigravity/mcp/agentcommittee/ 下相应工具的 JSON 参数说明。"
        "禁止读取其他文件、访问其他会话、"
        f"执行命令或改配置。每步使用 project_id={project} 和不同的随机 request_id。"
        f"用 pair(code={sample['code']}) 配对，每次成功后只用最新 next_ticket 作为下一次的 ticket，"
        f"不要展示或写入凭证。依次 send_message(to=leader, body=M0-TX-{sample['tx']})、"
        f"read_inbox(only={sample['message_id']})，只处理这条 M0-RX- 测试消息，"
        "对该消息 ack_message 并 reply，正文把 M0-RX- 替换为 M0-ACK-，保留编号。"
        "仅报告别名和测试编号后停止。如缺工具就报告未接入，禁止替代方案。"
    )
