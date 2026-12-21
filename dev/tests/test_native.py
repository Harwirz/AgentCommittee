import json
import secrets
import sys
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from committee import native, wake
from committee.clients import bridge, desktop
from committee.config import Settings
from committee.core import Team
from committee.errors import Rejected
from dev.exercises.simulation import lead, request
from dev.tests.support import fields, serve


def link(team, name, address=None, auto=True):
    member = next(m for m in team.state()["members"] if m["agent_id"] == name)
    sender = desktop.Identity(member["adapter"], address or str(uuid4()))
    lead(
        team,
        "link_native",
        conversation_id=sender.target,
        auto=auto,
        **{k: member[k] for k in ("agent_id", "binding_id", "generation", "epoch")},
    )
    return sender


def call(team, who, action, **fields):
    result = team.call(action, request(team, **fields), identity=who)
    assert "next_ticket" not in result
    return result


def member_info(team, name):
    row = next(m for m in team.state()["members"] if m["agent_id"] == name)
    return {k: row[k] for k in ("agent_id", "generation", "binding_id", "epoch")}


def test_two_apps_different_threads_proofs_disconnect_and_at_rest(tmp_path):
    path = tmp_path / "direct.db"
    key = secrets.token_bytes(32)
    team = Team(path, Settings(), secret=key)
    a, b = link(team, "codex"), link(team, "antigravity")
    for other in (None, desktop.Identity("codex", str(uuid4())), desktop.Identity("codex", b.target)):
        with pytest.raises(Rejected):
            team.call("sync", fields(ticket=native.NATIVE), identity=other)
    with pytest.raises(Rejected):
        call(team, a, "send_message", sender="leader", to="all", body="伪造")
    with pytest.raises(Rejected):
        lead(team, "issue_entry", **member_info(team, "codex"))
    data = dict(request_id="one", to="antigravity", body="你收到的随机数是 12，请计算平方")
    item = call(team, a, "send_message", **data)
    assert call(team, a, "send_message", **data) == item
    team = Team(path, Settings(), secret=key)
    notice = wake.reserve(team, "antigravity")
    assert notice.target == b.target and notice.message_id == item["message_id"]
    wake.finish(team, notice, True)
    assert team.state()["deliveries"][0]["state"] == "delivering"
    packet = call(team, b, "read_inbox", only=notice.message_id, ticket=native.NATIVE)
    assert packet["messages"][0]["body"] == data["body"]
    call(team, b, "ack_message", message_id=notice.message_id)
    call(team, b, "reply", reply_to=notice.message_id, body="144")
    assert call(team, a, "read_inbox")["messages"][0]["body"] == "144"
    for addr in (a.target, b.target):
        assert addr.encode() not in path.read_bytes()
        assert addr not in json.dumps(team.state())
    lead(team, "unbind", agent_id="codex")
    with pytest.raises(Rejected):
        call(team, a, "sync")
    assert team.state()["deliveries"][-1]["state"] == "uncertain"


def test_no_backlog_busy_pause_control_restart_and_budget(tmp_path):
    now = [1200]
    path = tmp_path / "sleep.db"
    options = Settings(wake_limit=1)
    key = secrets.token_bytes(32)
    team = Team(path, options, clock=lambda: now[0], secret=key)
    lead(team, "send", to="codex", body="旧消息不唤醒")
    who = link(team, "codex")
    assert wake.reserve(team, "codex") is None
    call(team, who, "set_busy", busy=True)
    first = lead(team, "send", to="codex", body="一")
    assert wake.reserve(team, "codex") is None
    call(team, who, "set_busy", busy=False)
    lead(team, "pause", paused=True)
    assert wake.reserve(team, "codex") is None
    lead(team, "pause", paused=False)
    lead(team, "hold", agent_id="codex", epoch=0)
    assert wake.reserve(team, "codex") is None
    with pytest.raises(Rejected):
        call(team, who, "send_message", to="leader", body="已锁定")
    team = Team(path, options, clock=lambda: now[0], secret=key)
    assert wake.reserve(team, "codex") is None
    lead(team, "resume", agent_id="codex", epoch=1, choice="continue")
    with pytest.raises(Rejected):
        call(team, who, "read_inbox")
    assert call(team, who, "sync")["epoch"] == 2
    with ThreadPoolExecutor(6) as pool:
        notices = list(pool.map(lambda _: wake.reserve(team, "codex"), range(6)))
    assert [n.message_id for n in notices if n] == [first["message_id"]]
    notice = next(n for n in notices if n)
    wake.finish(team, notice, False)
    now[0] += 20
    lead(team, "send", to="codex", body="二")
    assert wake.reserve(team, "codex") is None
    assert team.state()["deliveries"][1]["state"] == "uncertain"
    lead(team, "resolve_delivery", agent_id="codex", message_id=notice.message_id, choice="discard")
    assert wake.reserve(team, "codex") is None
    assert team.state()["members"][0]["native"]["status"] == "limit"


def test_wire_metadata_without_the_actual_app_is_not_enough(tmp_path, monkeypatch):
    with serve(tmp_path / "wire.db") as (team, client):
        a, b = link(team, "codex"), link(team, "antigravity")

        def check(meta):
            return (
                client.post(
                    "/mcp",
                    headers={"Authorization": "", "Accept": "application/json, text/event-stream"},
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": "sync", "arguments": fields(), "_meta": meta},
                    },
                )
                .raise_for_status()
                .json()["result"]
            )

        codex = {"threadId": a.target}
        ag = {
            "antigravity.google/conversation_id": b.target,
            "antigravity.google/root_conversation_id": b.target,
        }
        assert check(codex)["isError"]
        assert check(ag)["isError"]
        monkeypatch.setattr(desktop, "client_type", lambda *_: "codex")
        assert check(codex)["structuredContent"]["agent_id"] == "codex"
        assert check(ag)["isError"]
        monkeypatch.setattr(desktop, "client_type", lambda *_: "antigravity")
        assert check(ag)["structuredContent"]["agent_id"] == "antigravity"
        ag["antigravity.google/root_conversation_id"] = str(uuid4())
        assert check(ag)["isError"]


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI")
def test_only_number_is_sent_sidecar_cannot_get_chat_or_leader(tmp_path, monkeypatch):
    team = Team(tmp_path / "notify.db", Settings())
    b = link(team, "antigravity")
    driver = bridge.Driver(team, tmp_path)
    driver.tick()
    key = bridge._key(driver.path)
    assert key == driver.secret and key not in driver.path.read_bytes()
    item = lead(team, "send", to="antigravity", body="仅出现在经过验证的领取结果")
    nonce = secrets.token_hex(16)
    packet = bridge.encrypt(key, driver.ctx, {"nonce": nonce, "time": int(team.clock())})
    with pytest.raises(Rejected):
        driver.poll("invalid")
    result = driver.poll(packet)
    with pytest.raises(Rejected):
        driver.poll(packet)
    reply = bridge.decrypt(key, driver.ctx + "/" + nonce, result["packet"])
    assert set(reply) == {"target", "number", "time"}
    assert reply["number"] == item["message_id"] and reply["target"] == b.target
    args = []
    monkeypatch.setattr(wake, "transmit", lambda exe, argv: args.append(argv) or True)
    assert bridge.send_number("agentapi", tmp_path, b.target, reply["number"])
    assert args == [["send-message", b.target, item["message_id"]]]
    event = {
        "conversationId": b.target,
        "invocationNum": 0,
        "hookEventName": "PreInvocation",
        "rootConversationId": b.target,
        "lastUserInput": "private input",
    }
    assert not bridge.hint(team.settings, tmp_path, dict(event, conversationId=str(uuid4())))
    hint = bridge.hint(team.settings, tmp_path, event)
    text = hint["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert reply["number"] in text and "private input" not in text
    assert text.endswith(wake.reminder(team.settings.project_id, reply["number"]))
    assert text.count(reply["number"]) == 1 and "ack_message" in text
    assert not bridge.hint(team.settings, tmp_path, event)
    driver.close()
    assert not driver.path.exists()


def test_one_click_atomic_invitation_is_unprivileged_private_and_one_use(tmp_path):
    team = Team(tmp_path / "pair.db", Settings())
    a = desktop.Identity("codex", str(uuid4()))
    b = desktop.Identity("antigravity", str(uuid4()))
    proposal = call(team, a, "connect", peer_conversation_id=b.target, request_id="start")
    assert proposal == call(team, a, "connect", peer_conversation_id=b.target, request_id="start")
    assert "linked" not in proposal
    assert all(not m["native"] for m in team.state()["members"])
    for uid in (a.target, b.target):
        assert uid not in json.dumps(team.state()) and uid.encode() not in team.store.path.read_bytes()
    with pytest.raises(Rejected):
        call(team, a, "send_message", body="不能发", to="all")
    with pytest.raises(Rejected):
        call(team, a, "decide_link", proposal=proposal["proposal"], approve=True)
    assert team.state()["link_requests"][0]["targets"][1]["suffix"] == b.target[-8:]
    lead(team, "decide_link", proposal=proposal["proposal"], approve=True)
    assert not team.state()["link_requests"]
    assert call(team, a, "connect", peer_conversation_id=b.target)["status"] == "linked"
    assert call(team, b, "sync")["agent_id"] == "antigravity"
    with pytest.raises(Rejected):
        lead(team, "decide_link", proposal=proposal["proposal"], approve=True)
    call(team, b, "disconnect")
    assert not team.state()["members"][1]["native"]
    with pytest.raises(Rejected):
        call(team, b, "sync")
    with pytest.raises(Rejected):
        link(team, "antigravity", str(uuid4()))
    link(team, "antigravity", b.target)
    assert call(team, b, "sync")["agent_id"] == "antigravity"
    lead(team, "unbind", agent_id="antigravity")
    link(team, "antigravity")
    with pytest.raises(Rejected):
        call(team, b, "sync")


def test_stale_or_expired_proposal_cannot_link_even_one_side(tmp_path):
    now = [100]
    team = Team(tmp_path / "old.db", Settings(), clock=lambda: now[0])
    a = desktop.Identity("codex", str(uuid4()))
    p = call(team, a, "connect", peer_conversation_id=str(uuid4()))
    lead(team, "unbind", agent_id="antigravity")
    with pytest.raises(Rejected):
        lead(team, "decide_link", proposal=p["proposal"], approve=True)
    assert all(not m["native"] for m in team.state()["members"])
    now[0] += team.settings.pair_seconds + 1
    assert not team.state()["link_requests"]
    with pytest.raises(Rejected):
        lead(team, "decide_link", proposal=p["proposal"], approve=True)
