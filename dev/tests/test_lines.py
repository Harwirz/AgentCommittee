"""Run against temporary stores and synthetic identities only. Never send desktop notices."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from committee import wake
from committee.authority import Principal
from committee.clients import bridge
from committee.config import Settings
from committee.core import Team
from committee.errors import Rejected
from committee.lines import Lines
from committee.protocol import Identity
from dev.tests.support import fields, new_id, serve


def directory(path):
    return Lines(Team(path / "project.db", Settings(), secret=b"line-tests-only"))


def endpoint(name):
    return Identity(name, str(uuid4()))


def act(lines, action, line_id=None, **data):
    return lines.admin(action, fields(line_id=line_id, **data))


def call(lines, actor, action, **data):
    return lines.call(action, fields(**data), identity=actor)


def invite(lines, a, b=None):
    return call(lines, a, "connect", peer_conversation_id=b.target if b else None)["proposal"]


def pair(lines, name, *, slot="new", auto=False):
    a, b = endpoint("codex"), endpoint("antigravity")
    proposal = invite(lines, a, b)
    result = act(lines, "decide_link", slot, proposal=proposal, name=name, approve=True, auto=auto)
    return result["line_id"], a, b


def edit(lines, action, line, **data):
    if action in ("delete_line", "end_line"):
        data.setdefault("confirm", line)
    return act(lines, action, line, version=lines.state(line)["line"]["version"], **data)


def test_two_pairs_remain_independent_after_restart_and_reuse(tmp_path):
    lines = directory(tmp_path)
    x, a, b = pair(lines, "第一段")
    y, c, d = pair(lines, "第二段")
    assert x != y and len(lines.state(x)["lines"]) == 2
    assert call(lines, d, "connect")["status"] == "linked"
    with pytest.raises(Rejected):
        invite(lines, a, d)
    with pytest.raises(Rejected):
        call(lines, c, "read_inbox", line_id=x)
    with ThreadPoolExecutor(2) as pool:
        ids = list(
            pool.map(
                lambda p: call(
                    lines, p[0], "send_message", to="antigravity", body=p[1], request_id="same"
                )["message_id"],
                [(a, "X-only"), (c, "Y-only")],
            )
        )
    lines = directory(tmp_path)
    assert len(lines.teams) == 2
    assert "X-only" not in json.dumps(lines.state(y)) and "Y-only" not in json.dumps(lines.state(x))
    assert [m["body"] for m in call(lines, d, "read_inbox")["messages"]] == ["Y-only"]
    with pytest.raises(Rejected):
        call(lines, d, "ack_message", message_id=ids[0])
    call(lines, d, "ack_message", message_id=ids[1])
    with pytest.raises(Rejected):
        act(lines, "send", body="ambiguous", to="all")
    edit(lines, "end_line", x)
    assert lines.state(x)["deliveries"][0]["state"] == "invalid"
    for actor in [a, b]:
        with pytest.raises(Rejected):
            call(lines, actor, "read_inbox")
    with pytest.raises(Rejected):
        act(lines, "send", x, body="stale", to="all")
    assert call(lines, d, "reply", reply_to=ids[1], body="Y reply")
    z, _, e = pair(lines, "第三段")
    assert len(lines.teams) == 2 and z not in (x, y)
    assert not call(lines, e, "read_inbox")["messages"]
    assert not lines.state(z)["messages"] and len(lines.state(y)["messages"]) == 2
    assert lines.export(x)["messages"][0]["body"] == "X-only"


def test_one_chat_one_pair_concurrent_decisions_and_disconnected_seat(tmp_path):
    lines = directory(tmp_path)
    a, b, c = endpoint("codex"), endpoint("antigravity"), endpoint("antigravity")
    one, two = invite(lines, b, a), invite(lines, c, a)

    def decide(proposal):
        try:
            return act(lines, "decide_link", "new", proposal=proposal, approve=True)["line_id"]
        except Rejected as exc:
            assert exc.code == "duplicate"

    with ThreadPoolExecutor(2) as pool:
        winners = list(filter(None, pool.map(decide, [one, two])))
    assert len(winners) == 1 and len(lines.state()["lines"]) == 1
    line = winners[0]
    call(lines, a, "disconnect")
    assert len(lines.state(line)["line"]["linked"]) == 1
    # Temporarily disconnected is still reserved. Cannot reassign that conversation.
    other = act(lines, "create_line", name="另一个")["line_id"]
    proposal = invite(lines, a)
    with pytest.raises(Rejected):
        act(lines, "decide_link", other, proposal=proposal, approve=True)
    act(lines, "decide_link", line, proposal=proposal, approve=True)
    assert len(lines.state(line)["line"]["linked"]) == 2


def test_single_endpoint_join_and_task_isolation(tmp_path):
    lines = directory(tmp_path)
    x, a, b = pair(lines, "一")
    y = act(lines, "create_line", name="二")["line_id"]
    c, d = endpoint("codex"), endpoint("antigravity")
    for actor in (c, d):
        act(lines, "decide_link", y, proposal=invite(lines, actor), approve=True)
    assert not lines.state(y)["link_requests"]
    task = act(
        lines,
        "create_task",
        x,
        title="本连线任务",
        instruction="测试",
        acceptance=["一"],
        to="codex",
        reviewer="antigravity",
    )
    with pytest.raises(Rejected):
        call(lines, c, "get_task", task_id=task["task_id"])
    with pytest.raises(Rejected):
        edit(lines, "end_line", x)
    assert not call(lines, d, "read_inbox")["messages"] and not lines.state(y)["tasks"]


def test_named_join_only_original_seat_wins_and_stays_ticketless(tmp_path):
    lines = directory(tmp_path)
    other = act(lines, "create_line", name="别的工作")["line_id"]
    line = act(lines, "create_line", name="自然语言处理")["line_id"]
    a, rival, b = endpoint("codex"), endpoint("codex"), endpoint("antigravity")
    pending = [call(lines, who, "connect", line_name="自然语言处理") for who in (a, rival, b)]
    for invitation in pending:
        assert invitation["status"] == "pending" and line not in str(invitation)
    with pytest.raises(Rejected):
        call(lines, a, "sync")
    assert not lines.state(line)["line"]["bound"]
    for wrong in (other, None, "new"):
        with pytest.raises(Rejected):
            act(lines, "decide_link", wrong, proposal=pending[0]["proposal"], approve=True)

    def confirm(i):
        try:
            act(lines, "decide_link", line, proposal=pending[i]["proposal"], approve=True)
            return i
        except Rejected as exc:
            assert exc.code == "stale"

    with ThreadPoolExecutor(3) as pool:
        winners = list(pool.map(confirm, (0, 1, 2)))
    assert winners[2] == 2 and winners.count(None) == 1
    winner, loser = (a, rival) if winners[0] == 0 else (rival, a)
    lines = directory(tmp_path)
    with pytest.raises(Rejected):
        call(lines, loser, "sync")
    assert call(lines, winner, "connect", line_name="自然语言处理")["status"] == "linked"
    with pytest.raises(Rejected):
        call(lines, winner, "connect", line_name="别的工作")
    for sender, receiver in [(winner, b), (b, winner)] * 2:
        result = call(lines, sender, "send_message", to=receiver.source, body="免票测试")
        batch = call(lines, receiver, "read_inbox", only=result["message_id"])
        assert [m["id"] for m in batch["messages"]] == [result["message_id"]]
        receipt = call(lines, receiver, "ack_message", message_id=result["message_id"])
        assert all("next_ticket" not in response for response in (result, batch, receipt))
    assert not lines.state(other)["messages"]


def test_named_join_never_falls_back_to_renamed_recreated_or_unrelated_line(tmp_path):
    lines = directory(tmp_path)
    a = endpoint("codex")
    x = act(lines, "create_line", name="同名")["line_id"]
    y = act(lines, "create_line", name="同名")["line_id"]
    with pytest.raises(Rejected):
        call(lines, a, "connect", line_name="同名", peer_conversation_id=str(uuid4()))
    pending = call(lines, a, "connect", line_name="同名")
    card = lines.state()["link_requests"][0]
    assert card["line_name"] == "同名" and set(card["candidates"]) == {x, y}
    assert a.target not in str(card)
    edit(lines, "rename_line", x, name="改名")
    edit(lines, "rename_line", x, name="同名")
    edit(lines, "end_line", y)
    z = act(lines, "create_line", name="同名")["line_id"]
    for invalid in (x, y, z):
        with pytest.raises(Rejected):
            act(lines, "decide_link", invalid, proposal=pending["proposal"], approve=True)
    unknown = call(lines, a, "connect", line_name="同")
    assert unknown.keys() == pending.keys() and not lines.state()["link_requests"][0]["candidates"]
    with pytest.raises(Rejected):
        act(lines, "decide_link", x, proposal=unknown["proposal"], approve=True)
    assert not lines.state(x)["line"]["bound"] and not lines.state(z)["line"]["bound"]


def test_history_is_scoped_versioned_readonly_and_deletable(tmp_path):
    lines = directory(tmp_path)
    x, a, b = pair(lines, "甲")
    y, c, d = pair(lines, "乙")
    act(lines, "send", x, body="only X", to="all")
    act(lines, "send", y, body="only Y", to="all")
    for action, data in [("delete_line", {}), ("archive_line", {"archived": True})]:
        with pytest.raises(Rejected):
            edit(lines, action, y, **data)
    edit(lines, "end_line", y)
    old = lines.state(y)["line"]
    edit(lines, "rename_line", y, name="改过的名字")
    with pytest.raises(Rejected):
        act(lines, "delete_line", y, version=old["version"], confirm=y)
    edit(lines, "archive_line", y, archived=True)
    lines = directory(tmp_path)
    assert lines.state(y)["line"]["archived"] and lines.state(y)["line"]["name"] == "改过的名字"
    assert lines.state("auto")["line"]["id"] == x
    out = json.dumps(lines.export(y))
    assert "only Y" in out and all(
        item not in out
        for item in [
            "only X",
            x,
            c.target,
            d.target,
            "binding_id",
            "link_requests",
            "ticket",
            "sealed_target",
        ]
    )
    edit(lines, "archive_line", y, archived=False)
    with pytest.raises(Rejected):
        edit(lines, "delete_line", y, confirm=x)
    request = fields(line_id=y, version=lines.state(y)["line"]["version"], confirm=y)
    with pytest.raises(Rejected):
        lines.admin("delete_line", request, operator=Principal("member", "codex"))
    result = lines.admin("delete_line", request)
    assert lines.admin("delete_line", request) == result
    with pytest.raises(Rejected):
        lines.export(y)
    assert len(lines.state(x)["lines"]) == 1
    assert call(lines, b, "read_inbox")["messages"][0]["body"] == "only X"


def test_http_scope_and_durable_history_delete(tmp_path):
    with serve(tmp_path / "ui.db") as (_, client):

        def post(action, **data):
            return client.post("/api/" + action, json=fields(**data)).raise_for_status().json()

        x = post("create_line", name="A")["line_id"]
        y = post("create_line", name="B")["line_id"]
        post("send", line_id=y, to="all", body="only Y")
        post("send", line_id=x, to="all", body="only X")
        assert "only Y" not in client.get("/api/state", params={"line_id": x}).text
        assert client.get("/api/state", params={"line_id": "gone"}).status_code == 404
        assert (
            client.get("/api/lines/" + y + "/export", headers={"Authorization": ""}).status_code == 401
        )
        post("end_line", line_id=y, version=1, confirm=y)
        record = client.get("/api/lines/" + y + "/export").raise_for_status().json()
        assert record["messages"][0]["body"] == "only Y"
        post("delete_line", line_id=y, version=2, confirm=y)
        assert client.get("/api/lines/" + y + "/export").status_code == 404
        assert client.get("/api/state").json()["line"]["id"] == x


def test_wakes_are_routed_independently_and_receipts_follow_original_store(tmp_path, monkeypatch):
    lines = directory(tmp_path)
    x, a, b = pair(lines, "A", auto=True)
    y, c, d = pair(lines, "B", auto=True)
    driver = bridge.Driver(lines.primary, tmp_path)
    driver.teams = lambda: lines.teams
    driver.program = "fake"
    driver.secret = b"0" * 32
    monkeypatch.setattr(bridge.codex_route, "lookup", lambda *_: "local")
    notices = []
    monkeypatch.setattr(
        wake,
        "queue_codex",
        lambda team, program, checks: notices.append((team.store.path, set(checks))),
    )
    driver.tick()
    assert len(notices) == 2 and len(driver.checks) == 2
    assert notices[0][1].isdisjoint(notices[1][1])
    for chat in (a, c):
        call(lines, chat, "send_message", to="antigravity", body="消息")

    def poll(report=None):
        nonce = new_id() + "0" * 12
        packet = bridge.encrypt(
            driver.secret, driver.ctx, {"nonce": nonce, "time": int(lines.clock()), "report": report}
        )
        result = driver.poll(packet)
        return nonce, bridge.decrypt(driver.secret, driver.ctx + "/" + nonce, result["packet"])

    nonce, one = poll()
    other, two = poll()
    assert one["target"] == b.target and two["target"] == d.target
    poll({"id": other, "ok": False})
    poll({"id": nonce, "ok": True})
    assert lines.state(x)["deliveries"][0]["state"] == "delivering"
    assert lines.state(y)["deliveries"][0]["state"] == "uncertain"
    driver.close()


def test_direct_pair_same_chat_and_failed_second_endpoint_are_atomic(tmp_path):
    lines = directory(tmp_path)
    a, b = endpoint("codex"), endpoint("antigravity")
    request = fields(name="两个地址", endpoints={"codex": a.target, "antigravity": b.target})
    result = lines.admin("create_line", request)
    assert lines.admin("create_line", request) == result
    for actor in (a, b):
        assert call(lines, actor, "sync")["agent_id"] == actor.source
    free = endpoint("codex")
    for invalid in (b.target, free.target, "bad-id"):
        with pytest.raises(Rejected):
            act(
                lines,
                "create_line",
                name="失败",
                endpoints={"codex": free.target, "antigravity": invalid},
            )
        with pytest.raises(Rejected):
            call(lines, free, "sync")
    assert len(lines.state()["lines"]) == 1
    edit(lines, "end_line", result["line_id"])
    fresh = act(lines, "create_line", name="新连线", endpoints=request["endpoints"])
    assert fresh != result and not call(lines, a, "read_inbox")["messages"]
    for team in lines.teams:
        for identity in (a, b):
            assert identity.target.encode() not in team.store.path.read_bytes()


def test_waiting_reader_cannot_cross_line_or_stall_other_pair(tmp_path, monkeypatch):
    import threading

    from committee import mail

    lines = directory(tmp_path)
    x, a, b = pair(lines, "A")
    y, c, d = pair(lines, "B")
    started = threading.Event()
    original = mail.claim

    def claim(*args):
        started.set()
        return original(*args)

    monkeypatch.setattr(mail, "claim", claim)
    with ThreadPoolExecutor(2) as pool:
        waiting = pool.submit(call, lines, a, "read_inbox", wait_seconds=3)
        assert started.wait(2)
        assert pool.submit(call, lines, c, "send_message", to="antigravity", body="即时消息").result(1)
        edit(lines, "end_line", x)
        act(lines, "create_line", name="C", endpoints={"codex": a.target, "antigravity": b.target})
        call(lines, b, "send_message", to="codex", body="新连线的消息")
        with pytest.raises(Rejected):
            waiting.result(2)
    assert call(lines, a, "read_inbox")["messages"][0]["body"] == "新连线的消息"
    assert call(lines, d, "read_inbox")["messages"][0]["body"] == "即时消息"


def test_single_use_proofs_are_scoped_to_line_even_with_same_request_id(tmp_path):
    lines = directory(tmp_path)
    x = act(lines, "create_line", name="A")["line_id"]
    old = act(lines, "issue_pair", x, agent_id="codex", request_id="pair")["code"]
    edit(lines, "end_line", x)
    y = act(lines, "create_line", name="B")["line_id"]
    new = act(lines, "issue_pair", y, agent_id="codex", request_id="pair")["code"]
    assert old != new
    with pytest.raises(Rejected):
        lines.call("pair", fields(code=old))
    assert lines.call("pair", fields(code=new))["agent_id"] == "codex"


@pytest.mark.parametrize("managed", [False, True])
def test_mcp_over_loopback_two_pairs_and_spoofed_destination(tmp_path, monkeypatch, managed):
    from committee.clients import desktop

    if managed and sys.platform != "win32":
        pytest.skip("Windows account")
    with serve(tmp_path / "four.db", managed=managed) as (_, client):

        def rpc(actor, name, **data):
            # Same metadata validation and HTTP transport as native calls, with
            # only the local socket's process classification stubbed out.
            monkeypatch.setattr(desktop, "client_type", lambda *_: actor.source)
            meta = (
                {"threadId": actor.target}
                if actor.source == "codex"
                else {
                    "antigravity.google/conversation_id": actor.target,
                    "antigravity.google/root_conversation_id": actor.target,
                }
            )
            reply = (
                client.post(
                    "/mcp",
                    headers={"Authorization": "", "Accept": "application/json, text/event-stream"},
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": name, "_meta": meta, "arguments": fields(**data)},
                    },
                )
                .raise_for_status()
                .json()["result"]
            )
            return reply

        pairs = []
        for _ in range(2):
            a, b = endpoint("codex"), endpoint("antigravity")
            proposal = rpc(a, "connect", peer_conversation_id=b.target)["structuredContent"]["proposal"]
            line = (
                client.post(
                    "/api/decide_link",
                    json=fields(line_id="new", proposal=proposal, approve=True, auto=False),
                )
                .raise_for_status()
                .json()
            )
            pairs.append((line["line_id"], a, b))
        assert len({item["name"] for item in client.get("/api/state").json()["lines"]}) == 2
        for i, (_, a, _b) in enumerate(pairs):
            if managed:
                assert rpc(a, "send_message", to="antigravity", body="premature")["isError"]
                rules = rpc(a, "get_rules")["structuredContent"]["rules"]
                assert rules["revision"] == pairs[i][0] + ".v1"
                assert rules["markdown"]
            assert not rpc(a, "send_message", to="antigravity", body=f"per-line-{i}")["isError"]
        for i, (_, a, b) in enumerate(pairs):
            assert rpc(b, "read_inbox", line_id=pairs[1 - i][0])["isError"]
            result = rpc(b, "read_inbox")["structuredContent"]
            if managed:
                assert result["rules"]["revision"] == pairs[i][0] + ".v1"
            inbox = result["messages"]
            assert [m["body"] for m in inbox] == [f"per-line-{i}"]
            assert not rpc(b, "ack_message", message_id=inbox[0]["id"])["isError"]
            assert not rpc(b, "reply", reply_to=inbox[0]["id"], body=f"ack-{i}")["isError"]
            assert rpc(a, "read_inbox")["structuredContent"]["messages"][0]["body"] == f"ack-{i}"


def test_migration_never_assigns_old_delivery_to_later_recipient(tmp_path):
    from committee import history
    from dev.exercises.simulation import SimulatedMember, lead

    team = Team(tmp_path / "v8.db", Settings())
    a = SimulatedMember(team, "codex")
    b = SimulatedMember(team, "antigravity")
    early = a("send_message", to="antigravity", body="历史第一组")["message_id"]
    lead(team, "unbind", agent_id="codex")
    lead(team, "unbind", agent_id="antigravity")
    a.pair()
    b.pair()
    assert b.collect()[0]["id"] == early
    b("send_message", to="codex", body="历史第二组")
    lead(team, "unbind", agent_id="codex")
    lead(team, "unbind", agent_id="antigravity")
    with team.store.transaction() as db:
        db.execute("UPDATE line_slot SET legacy=1")
        before = history.capture(team, db)
    lines = Lines(team)
    history.migrate(team)
    records = [lines.export(item["id"]) for item in lines.state()["lines"]]
    assert len(records) == 2
    original = next(r for r in records if r["messages"][0]["id"] == early)
    assert original["deliveries"][0]["generation"] != original["messages"][0]["sender_generation"]
    assert not team.state()["messages"]
    for key in history.COLLECTIONS:
        assert sorted(json.dumps(x, sort_keys=True) for r in records for x in r[key]) == sorted(
            json.dumps(x, sort_keys=True) for x in before[key]
        )
    line, c, d = pair(lines, "新的双端连线")
    assert not lines.state(line)["messages"]
    assert not call(lines, c, "read_inbox")["messages"]
    assert not call(lines, d, "read_inbox")["messages"]


def test_failed_history_close_rolls_back_both_endpoints_and_mail(tmp_path, monkeypatch):
    from committee import history

    lines = directory(tmp_path)
    x, a, b = pair(lines, "不完整的保存")
    call(lines, a, "send_message", to="antigravity", body="仍在待收")

    def reject(*_):
        raise RuntimeError("模拟磁盘故障")

    monkeypatch.setattr(history, "save", reject)
    with pytest.raises(RuntimeError, match="模拟磁盘故障"):
        edit(lines, "end_line", x)
    assert len(lines.state(x)["line"]["linked"]) == 2
    assert call(lines, b, "read_inbox")["messages"][0]["body"] == "仍在待收"
