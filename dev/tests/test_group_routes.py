"""End-to-end line transactions with synthetic native identities and isolated SQLite stores."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from itertools import permutations, product
from pathlib import Path

import pytest

from committee import native, wake
from committee.authority import Principal
from committee.clients import codex_board
from committee.config import Member, Settings
from committee.core import Team
from committee.errors import Rejected
from committee.protocol import COMMANDS
from dev.exercises.simulation import SimulatedMember, lead
from dev.tests.support import fields
from dev.tests.test_lines import act, call, directory, edit, endpoint, pair
from dev.tests.test_seats import receive, seat, takeover


def join(lines, lid, group):
    who = endpoint(group)
    pending = call(lines, who, "connect", line_name="Research", add=True)
    item = act(lines, "decide_link", lid, proposal=pending["proposal"], approve=True, auto=True)
    return item["agent_id"], who


def person(lines, lid, name):
    return next(m for m in lines.state(lid)["members"] if m["agent_id"] == name)


def office(lines, lid, group):
    return next(g for g in lines.state(lid)["groups"] if g["group_id"] == group)


def appointment(lines, lid, name):
    target = seat(lines, lid, name)
    target.pop("version")
    revision = office(lines, lid, person(lines, lid, name)["group_id"])["head_revision"]
    return fields(line_id=lid, **target, expected_revision=revision)


def change(lines, lid, name):
    if not person(lines, lid, name)["is_head"]:
        return lines.admin("appoint_head", appointment(lines, lid, name))


def rename(lines, lid, name, alias):
    revision = person(lines, lid, name)["profile_revision"]
    return act(lines, "rename_member", lid, agent_id=name, alias=alias, expected_revision=revision)


@pytest.fixture()
def council(tmp_path):
    lines = directory(tmp_path)
    lid, c, a = pair(lines, "Research", auto=True)
    party = {"codex": c, "antigravity": a}
    for adapter in ("codex", "antigravity") * 2:
        name, who = join(lines, lid, adapter)
        party[name] = who
    return lines, lid, party


def test_each_actual_route_for_every_head_pair(council):
    lines, lid, party = council
    cg, ag = (
        [name for name, who in party.items() if who.source == g] for g in ("codex", "antigravity")
    )
    total = 0
    for c, a in product(cg, ag):
        change(lines, lid, c)
        change(lines, lid, a)
        allowed = 0
        for source, dest in permutations(party, 2):
            permitted = party[source].source == party[dest].source or {source, dest} == {c, a}
            data = dict(to=dest, to_type="member", body=source + " → " + dest)
            if permitted:
                post = call(lines, party[source], "send_message", **data)
                msg = receive(lines, party[dest], post["message_id"])
                assert msg["scope"] == ("cross" if {source, dest} == {c, a} else party[source].source)
                assert list(msg["recipient_labels"]) == [dest]
                allowed += 1
            else:
                with pytest.raises(Rejected, match="跨组"):
                    call(lines, party[source], "send_message", **data)
        assert allowed == 14
        total += allowed
    view = lines.state(lid)
    assert len(view["messages"]) == len(view["deliveries"]) == total == 126
    assert all(r["state"] == "acked" for r in view["deliveries"])
    assert not wake.reserve(lines.primary, "codex")
    assert not wake.reserve(lines.primary, "antigravity")


def test_aliases_directory_personal_and_role_targets_survive_restarts(council, tmp_path):
    lines, lid, people = council
    x = "codex_2"
    first = fields(line_id=lid, agent_id=x, alias="  模型 A  ", expected_revision=1)
    assert "rename_member" not in COMMANDS and "appoint_head" not in COMMANDS
    with pytest.raises(Rejected):
        lines.admin("rename_member", first, operator=Principal("member", x))
    assert lines.admin("rename_member", first) == lines.admin("rename_member", first)
    for alias in (
        "模型 ａ",
        "组长",
        "委员长",
        "委员２",
        "A 7",
        "codex_head",
        "@C1",
        "a\u202eb",
        "a" * 17,
    ):
        with pytest.raises(Rejected):
            rename(lines, lid, "codex", alias)
    rename(lines, lid, "antigravity", "模型 A")
    before = call(lines, people[x], "send_message", to="codex_3", to_type="member", body="私下核对")
    directed = act(lines, "send", lid, to=x, to_type="member", body="给 C2 的个人消息")
    rename(lines, lid, x, "试验")
    a = change(lines, lid, x)
    with pytest.raises(Rejected):
        act(lines, "rename_member", lid, agent_id=x, alias="迟到", expected_revision=1)
    with pytest.raises(Rejected):
        call(lines, people["codex"], "send_message", to="antigravity_head", body="越权")
    with pytest.raises(Rejected):
        act(lines, "send", lid, to="codex", body="旧席位与职务有歧义")
    with pytest.raises(Rejected):
        act(lines, "send", lid, to="all", body="不能扩大")
    assert a["head_id"] == x
    lines = directory(tmp_path)
    assert person(lines, lid, x)["alias"] == "试验" and person(lines, lid, x)["is_head"]
    read = receive(lines, people["codex_3"], before["message_id"])
    assert read["sender_label"] == "Codex 委员2 · 模型 A" and not read["sender_head"]
    own = receive(lines, people[x], directed["message_id"])
    assert own["recipient_labels"][x] == "Codex 委员2 · 模型 A"
    contacts = call(lines, people[x], "list_members")
    assert {m["agent_id"] for m in contacts["members"]} == {"codex", x, "codex_3", "antigravity"}
    ordinary = call(lines, people["codex"], "list_members")
    assert all(m["group_id"] == "codex" for m in ordinary["members"])
    assert not any(p.target in json.dumps(contacts) for p in people.values())
    post = act(lines, "send", lid, to="heads", body="请分别给出结论")
    for name, who in people.items():
        mail = call(lines, who, "read_inbox", only=post["message_id"])["messages"]
        assert bool(mail) == (name in {x, "antigravity"})
        if mail:
            assert list(mail[0]["recipient_numbers"]) == [name]
            reply = call(lines, who, "reply", reply_to=post["message_id"], body="收到")
            assert reply["delivery_status"] == "leader_visible"
    assert rename(lines, lid, x, "")["alias"] == ""


def test_approval_queue_claim_and_idempotency_after_aba_change(council):
    lines, lid, people = council
    c, a = people["codex"], people["antigravity"]
    normal = act(lines, "send", lid, to="codex", to_type="member", body="个人消息")
    request = fields(to="antigravity_head", body="职务消息")
    sent = lines.call("send_message", request, identity=c)
    retry_read = fields(only=sent["message_id"])
    assert lines.call("read_inbox", retry_read, identity=a)["messages"]
    queued = act(lines, "send", lid, to="heads", body="两边独立收件")
    act(lines, "set_approval_mode", lid, mode="manual", expected_revision=0)
    pending = call(lines, c, "send_message", to="antigravity_head", body="待批")
    same_group = call(lines, c, "send_message", to="codex_2", to_type="member", body="组内待批")
    old = office(lines, lid, "codex")["head_revision"]
    change(lines, lid, "codex_2")
    change(lines, lid, "codex")
    assert lines.call("send_message", request, identity=c) == sent
    with pytest.raises(Rejected):
        act(lines, "send", lid, to="heads", expected_heads={"codex": old}, body="旧草稿")
    with pytest.raises(Rejected):
        lines.call("read_inbox", retry_read, identity=a)
    call(lines, a, "ack_message", message_id=sent["message_id"])
    with pytest.raises(Rejected):
        call(lines, a, "reply", reply_to=sent["message_id"], body="不可冒用旧职务")
    with pytest.raises(Rejected):
        act(lines, "decide_message", lid, message_id=pending["message_id"], approve=True)
    act(lines, "decide_message", lid, message_id=same_group["message_id"], approve=True)
    assert receive(lines, people["codex_2"], same_group["message_id"])
    assert receive(lines, c, normal["message_id"])
    assert not call(lines, c, "read_inbox", only=queued["message_id"])["messages"]
    assert receive(lines, a, queued["message_id"])
    args = dict(agent_id="codex", message_id=queued["message_id"])
    with pytest.raises(Rejected, match="重新发起"):
        act(lines, "resolve_delivery", lid, choice="requeue", **args)
    act(lines, "resolve_delivery", lid, choice="discard", **args)
    assert sum(m["body"] == "职务消息" for m in lines.state(lid)["messages"]) == 1


def test_concurrent_appointments_have_one_winner_and_no_silent_failover(council):
    lines, lid, people = council
    proposals = [appointment(lines, lid, name) for name in ["codex_2", "codex_3"]]

    def apply(request):
        try:
            return lines.admin("appoint_head", request)
        except Rejected as e:
            assert e.code == "stale"
            return None

    with ThreadPoolExecutor(2) as pool:
        result = list(pool.map(apply, proposals))
    assert result.count(None) == 1
    winner = next(x["head_id"] for x in result if x)
    assert office(lines, lid, "codex")["head_id"] == winner
    with pytest.raises(Rejected, match="先在本组委任"):
        act(lines, "release_seat", lid, **seat(lines, lid, winner))
    call(lines, people[winner], "disconnect")
    with pytest.raises(Rejected):
        act(lines, "send", lid, to="heads", body="不能只发一边")
    with pytest.raises(Rejected):
        call(lines, people["antigravity"], "send_message", to="codex_head", body="暂停")
    assert office(lines, lid, "codex")["head_id"] == winner
    assert not lines.state(lid)["messages"]
    assert not wake.reserve(lines.primary, "antigravity")


def test_replace_gets_next_number_and_archive_is_line_local(council, tmp_path):
    lines, lid, party = council
    x = "codex_2"
    rename(lines, lid, x, "原始")
    who = party[x]
    post = call(lines, who, "send_message", to="leader", body="保留旧署名")
    request = fields(line_id=lid, agent_id=x, alias="迟到的改名", expected_revision=2)
    old = seat(lines, lid, x)
    new = endpoint("codex")
    proposal = call(lines, new, "connect", line_name="Research", replace=True, member_id=x)
    act(lines, "replace_seat", lid, proposal=proposal["proposal"], **old)
    takeover(lines, new)
    with pytest.raises(Rejected):
        lines.admin("rename_member", request)
    with pytest.raises(Rejected):
        act(
            lines,
            "send",
            lid,
            to=x,
            to_type="member",
            body="旧草稿",
            expected_seats={x: old["generation"]},
        )
    with pytest.raises(Rejected):
        act(lines, "reply", lid, reply_to=post["message_id"], body="不能把旧引用发送给新人")
    assert person(lines, lid, x)["member_no"] == 4 and person(lines, lid, x)["alias"] == ""
    assert rename(lines, lid, x, "复算")["alias"] == "复算"
    assert rename(lines, lid, "codex_3", "原始")
    lines = directory(tmp_path)
    assert person(lines, lid, x)["member_no"] == 4
    assert lines.state(lid)["messages"][0]["sender_label"] == "Codex 委员2 · 原始"
    change(lines, lid, x)
    edit(lines, "end_line", lid)
    archive = lines.export(lid)
    assert next(m for m in archive["members"] if m["agent_id"] == x)["is_head"]
    assert "复算" in json.dumps(archive, ensure_ascii=False)
    assert not any(p.target in json.dumps(archive) for p in [*party.values(), new])
    second, _, _ = pair(lines, "Research")
    assert second != lid
    fresh = lines.state(second)
    assert len(fresh["members"]) == 2 and not fresh["messages"]
    assert all(m["member_no"] == 1 and m["is_head"] and not m["alias"] for m in fresh["members"])
    with lines.primary.store.transaction(write=False) as db:
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    assert directory(tmp_path).export(lid)["messages"] == archive["messages"]


def test_old_all_reply_never_adds_new_contacts_and_unrelated_unbind_is_local(tmp_path):
    lines = directory(tmp_path)
    lid, c, a = pair(lines, "Research")
    old = call(lines, c, "send_message", to="all", body="发给原来的委员")
    receive(lines, a, old["message_id"])
    act(lines, "set_approval_mode", lid, mode="manual", expected_revision=0)
    before = call(lines, c, "send_message", to="all", body="仅旧两人")
    x, extra = join(lines, lid, "codex")
    y, other = join(lines, lid, "antigravity")
    reply = call(lines, a, "reply", reply_to=old["message_id"], body="只回复原发件人")
    act(lines, "decide_message", lid, message_id=reply["message_id"], approve=True)
    assert receive(lines, c, reply["message_id"])
    assert not call(lines, extra, "read_inbox")["messages"]
    act(lines, "release_seat", lid, **seat(lines, lid, x))
    act(lines, "decide_message", lid, message_id=before["message_id"], approve=True)
    assert receive(lines, a, before["message_id"])["body"] == "仅旧两人"
    assert not call(lines, other, "read_inbox")["messages"]
    assert not lines.state(lid)["line"]["detached"]
    assert person(lines, lid, y)["binding_id"]
    assert call(lines, c, "sync") and call(lines, a, "sync")


def test_v14_upgrade_584_messages_no_replay_no_guessed_numbers(tmp_path):
    # Build an actual schema-15 database. Only the two UUIDs below are valid here.
    template = directory(tmp_path / "template").primary
    c, a = endpoint("codex"), endpoint("antigravity")
    with closing(sqlite3.connect(tmp_path / "project.db")) as db:
        db.create_function("committee_now", 0, lambda: 101)
        for i in range(1, 16):
            migration = Path(__file__).parents[2] / "committee/schema" / f"{i:03}.sql"
            db.executescript(migration.read_text(encoding="utf8"))
        db.execute("PRAGMA user_version=15")
        db.execute("INSERT INTO project(id,queue_head) VALUES('demo',584)")
        db.execute("UPDATE line_slot SET name='Research'")
        lid = db.execute("SELECT id FROM line_slot").fetchone()[0]
        for who, gen in ((c, 3), (a, 1)):
            m = {"binding_id": "B-" + who.source, "generation": gen}
            target = native.fingerprint(template, who.target)
            db.execute(
                "INSERT INTO members(id,adapter,binding_id,generation,target_hash) VALUES(?,?,?,?,?)",
                (who.source, who.source, m["binding_id"], gen, target),
            )
            db.execute(
                """INSERT INTO native_links(agent_id,binding_id,generation,target_hash,sealed_target,
                   linked_at,synced_epoch,after_position,auto,during_turn) VALUES(?,?,?,?,?,100,0,584,1,0)""",
                (who.source, m["binding_id"], gen, target, native.seal(template, m, who.target)),
            )
        db.executemany(
            """INSERT INTO seat_events(at,after_seq,member,actor,action,previous_generation,generation)
               VALUES(100,?,?,'leader',?,?,?)""",
            [
                (0, "codex", "connect", None, 1),
                (0, "antigravity", "connect", None, 1),
                (130, "codex", "release", 1, None),
                (134, "codex", "join", None, 3),
            ],
        )
        db.executemany(
            """INSERT INTO messages(id,sent_at,sender,audience,kind,body,sender_generation)
               VALUES(?,?,'antigravity','codex','message',?,1)""",
            [(f"M-{i}", 100 + i, f"archive {i}") for i in range(1, 585)],
        )
        db.execute(
            """INSERT INTO delivery(message_id,recipient,position,state,generation,epoch)
               SELECT id,audience,seq,'acked',CASE WHEN seq<129 THEN 1 ELSE 3 END,0 FROM messages"""
        )
        db.commit()
    lines = directory(tmp_path)
    old = lines.state(lid)
    assert person(lines, lid, c.source)["member_no"] == 2
    assert person(lines, lid, c.source)["prefer_direct"] == 0
    assert len(old["messages"]) == 584
    assert old["messages"][129]["recipient_numbers"]["codex"] == 1
    assert old["messages"][130]["recipient_numbers"]["codex"] is None
    assert old["messages"][134]["recipient_numbers"]["codex"] == 2
    name, new = join(lines, lid, "codex")
    assert person(lines, lid, name)["member_no"] == 3
    rename(lines, lid, c.source, "保留记录")
    change(lines, lid, name)
    lines = directory(tmp_path)
    assert old["messages"] == lines.state(lid)["messages"]
    assert not lines.export(lid)["native_wakes"]
    for who in (c, a, new):
        assert not call(lines, who, "read_inbox")["messages"]
        assert not wake.reserve(lines.primary, who.source)
    fresh = act(lines, "send", lid, to="codex_head", body="新消息")
    item = wake.reserve(lines.primary, "codex")
    assert item.message_id == fresh["message_id"] and item.target == new.target
    assert not wake.reserve(lines.primary, "codex")


def pause_args(lines, lid, name, paused):
    args = seat(lines, lid, name)
    args.pop("version")
    return fields(
        line_id=lid,
        **args,
        paused=paused,
        expected_revision=person(lines, lid, name)["link_revision"],
    )


@pytest.mark.parametrize("name", ["codex_2", "antigravity_2"])
def test_chair_can_pause_and_resume_same_verified_chat(council, tmp_path, name):
    lines, lid, people = council
    who = people[name]
    rename(lines, lid, name, "按需协助")
    before = person(lines, lid, name)
    msg = act(lines, "send", lid, to=name, to_type="member", body="暂停前在队列中")
    stream = codex_board.attach(lines, who.target) if who.source == "codex" else None
    req = pause_args(lines, lid, name, True)
    assert lines.admin("set_link_paused", req) == lines.admin("set_link_paused", req)
    after = person(lines, lid, name)
    assert after["link_paused"] and after["native"]["auto"] and after["timing"] == "paused"
    assert name not in lines.state(lid)["line"]["linked"]
    if stream:
        assert not codex_board.take(*stream)[0]
    assert not wake.reserve(lines.primary, who.source)
    with pytest.raises(Rejected):
        call(lines, who, "read_inbox", only=msg["message_id"])
    with pytest.raises(Rejected):
        act(lines, "send", lid, to=name, to_type="member", body="暂停后")
    with pytest.raises(Rejected):
        call(lines, who, "send_message", to="leader", body="暂停中")
    with pytest.raises(Rejected):
        change(lines, lid, name)
    lines = directory(tmp_path)
    assert person(lines, lid, name)["link_paused"]
    assert not wake.reserve(lines.primary, who.source)
    lines.admin("set_link_paused", pause_args(lines, lid, name, False))
    resumed = person(lines, lid, name)
    for key in ("binding_id", "member_no", "generation", "alias", "prefer_direct", "wake_enabled"):
        assert resumed[key] == before[key]
    assert resumed["native"]["linked_at"] == before["native"]["linked_at"]
    assert name in lines.state(lid)["line"]["linked"]
    with pytest.raises(Rejected, match="接线状态已变化"):
        act(
            lines,
            "send",
            lid,
            to=name,
            body="断开前的草稿",
            expected_links={name: before["link_revision"]},
        )
    assert receive(lines, who, msg["message_id"])["body"] == "暂停前在队列中"
    actions = [e["action"] for e in lines.export(lid)["seat_events"]]
    assert actions.count("pause_link") == actions.count("resume_link") == 1
    lines.admin("set_link_paused", pause_args(lines, lid, name, True))
    resume = pause_args(lines, lid, name, False)
    call(lines, who, "disconnect")
    with pytest.raises(Rejected):
        lines.admin("set_link_paused", resume)
    assert not person(lines, lid, name)["native"]


def test_paused_head_and_inflight_route_cannot_resurrect(council):
    lines, lid, people = council
    mid = call(lines, people["antigravity"], "send_message", to="codex_head", body="待跨组领取")[
        "message_id"
    ]
    notice = wake.reserve(lines.primary, "codex")
    assert notice.message_id == mid
    lines.admin("set_link_paused", pause_args(lines, lid, "codex", True))
    wake.finish(lines.primary, notice, True)
    with pytest.raises(Rejected):
        act(lines, "send", lid, to="heads", body="不能部分投递")
    act(lines, "send", lid, to="antigravity_head", body="只选可用的一组")
    lines.admin("set_link_paused", pause_args(lines, lid, "codex", False))
    assert not call(lines, people["codex"], "read_inbox", only=mid)["messages"]
    assert not wake.reserve(lines.primary, "codex")
    item = next(m for m in lines.state(lid)["deliveries"] if m["message_id"] == mid)
    assert item["state"] == "uncertain" and item["route_stale"]


def test_successive_handoffs_cannot_select_another_persons_unshared_records(council):
    lines, lid, people = council
    slot = "codex_2"
    authored = call(lines, people[slot], "send_message", to="leader", body="前一位委员发出的原文")
    sent = act(lines, "send", lid, to=slot, to_type="member", body="给前一位的定向消息")
    receive(lines, people[slot], sent["message_id"])
    new = endpoint("codex")
    proposal = call(lines, new, "connect", line_name="Research", replace=True, member_id=slot)
    act(lines, "replace_seat", lid, **seat(lines, lid, slot), proposal=proposal["proposal"])
    takeover(lines, new)
    for note in (authored, sent):
        with pytest.raises(Rejected, match="引用"):
            act(lines, "release_seat", lid, **seat(lines, lid, slot), references=[note["message_id"]])
    assert call(lines, new, "sync")["agent_id"] == slot


def test_reserved_office_and_unused_template_do_not_steal_mail(tmp_path):
    options = Settings()
    options.members.append(Member(agent_id="codex_head", adapter="codex"))
    team = Team(tmp_path / "custom.db", options)
    c = SimulatedMember(team, "codex")
    a = SimulatedMember(team, "antigravity")
    with pytest.raises(Rejected, match="冲突"):
        lead(team, "send", to="codex_head", body="不能自动选错人")
    c("send_message", to="all", body="只给已接入的委员")
    assert a.collect()[0]["body"] == "只给已接入的委员"
    newcomer = SimulatedMember(team, "codex_head")
    assert not newcomer.collect()
    lead(team, "send", to="codex_head", to_type="member", body="明确点名")
    assert newcomer.collect()[0]["body"] == "明确点名"


@pytest.mark.parametrize("same_line", [False, True])
def test_write_retry_is_scoped_to_original_conversation_and_attachment(tmp_path, same_line):
    lines = directory(tmp_path)
    x, c, _ = pair(lines, "Research")
    old_id, sender = join(lines, x, "codex")
    origin = call(lines, sender, "list_members")["origin"]
    assert origin == call(lines, sender, "sync")["origin"]
    data = fields(
        request_id="old-job",
        to="codex",
        to_type="member",
        body="只发到甲线",
        expected_seats={"codex": 1},
        expected_heads={"codex": 1},
        expected_links={"codex": 1},
    )
    post = lines.call("send_message", data, identity=sender)
    assert lines.call("send_message", data, identity=sender) == post
    receive(lines, c, post["message_id"])
    act(lines, "release_seat", x, **seat(lines, x, old_id))
    target = x if same_line else pair(lines, "Research")[0]
    pending = call(lines, sender, "connect", line_name="Research", add=True)
    act(lines, "decide_link", target, proposal=pending["proposal"], approve=True)
    lines = directory(tmp_path)
    assert call(lines, sender, "sync")["origin"] != origin
    with pytest.raises(Rejected, match="旧请求"):
        lines.call("send_message", data, identity=sender)
    with pytest.raises(Rejected, match="发送方接线"):
        call(lines, sender, "send_message", to="leader", expected_origin=origin, body="未提交的旧草稿")
    assert len(lines.state(target)["messages"]) == int(same_line)
    # Another conversation may use the exact same client-generated request ID.
    call(lines, c, "send_message", to="leader", request_id="old-job", body="另一个独立请求")


def test_reconnecting_an_ordinary_member_is_not_an_appointment(council):
    lines, lid, people = council
    for name in ("codex_2", "codex_3"):
        call(lines, people[name], "disconnect")
    act(lines, "release_seat", lid, **seat(lines, lid, "codex"))
    assert office(lines, lid, "codex")["head_id"] is None
    c2 = people["codex_2"]
    pending = call(lines, c2, "connect", line_name="Research")
    act(lines, "decide_link", lid, proposal=pending["proposal"], approve=True)
    assert not person(lines, lid, "codex_2")["is_head"]
    with pytest.raises(Rejected, match="跨组"):
        call(lines, c2, "send_message", to="antigravity_head", body="未委任")
    change(lines, lid, "codex_2")
    assert call(lines, c2, "send_message", to="antigravity_head", body="已委任")


def test_reused_personal_slot_needs_a_fresh_generation(council):
    lines, lid, people = council
    x = "codex_2"
    new = endpoint("codex")
    pending = call(lines, new, "connect", line_name="Research", member_id=x, replace=True)
    act(lines, "replace_seat", lid, **seat(lines, lid, x), proposal=pending["proposal"])
    takeover(lines, new)
    source = people["codex_3"]
    args = dict(to=x, to_type="member", body="只有新委员可见")
    with pytest.raises(Rejected, match="换过人"):
        call(lines, source, "send_message", **args)
    roster = call(lines, source, "list_members")
    m = next(m for m in roster["members"] if m["agent_id"] == x)
    post = call(
        lines,
        source,
        "send_message",
        **args,
        expected_origin=roster["origin"],
        expected_seats={x: m["generation"]},
        expected_links={x: m["link_revision"]},
    )
    assert receive(lines, new, post["message_id"])["body"] == args["body"]
    errors = []
    for mid in (post["message_id"], "M-000000000000"):
        with pytest.raises(Rejected) as denied:
            call(lines, people["antigravity"], "reply", reply_to=mid, body="不可窥探")
        errors.append((denied.value.public(), denied.value.status))
    assert errors[0] == errors[1]


def test_previous_chat_read_and_disconnect_requests_stay_on_original_line(tmp_path):
    lines = directory(tmp_path)
    x, _, _ = pair(lines, "Research")
    old_id, caller = join(lines, x, "codex")
    old_origin = call(lines, caller, "sync")["origin"]
    read, leave = fields(), fields()
    old = act(lines, "send", x, to=old_id, to_type="member", body="原来的消息")
    [msg] = lines.call("read_inbox", read, identity=caller)["messages"]
    assert msg["id"] == old["message_id"]
    call(lines, caller, "ack_message", message_id=msg["id"])
    lines.call("disconnect", leave, identity=caller)
    act(lines, "release_seat", x, **seat(lines, x, old_id))
    y, _, _ = pair(lines, "Research")
    prop = call(lines, caller, "connect", line_name="Research", add=True)
    added = act(lines, "decide_link", y, proposal=prop["proposal"], approve=True)
    new = act(lines, "send", y, to=added["agent_id"], to_type="member", body="新线的消息")
    for action, data in [("read_inbox", read), ("disconnect", leave)]:
        with pytest.raises(Rejected, match="旧请求"):
            lines.call(action, data, identity=caller)
    with pytest.raises(Rejected, match="接线已变"):
        call(lines, caller, "disconnect", expected_origin=old_origin)
    assert receive(lines, caller, new["message_id"])["body"] == "新线的消息"


def test_old_office_mail_does_not_block_unrelated_personal_notifications(council):
    lines, lid, _ = council
    previous = act(lines, "send", lid, to="codex_head", body="换人前未投递的联络")
    change(lines, lid, "codex_2")
    personal = act(lines, "send", lid, to="codex", to_type="member", body="继续本人工作")
    blocked = next(
        r for r in lines.state(lid)["deliveries"] if r["message_id"] == previous["message_id"]
    )
    assert blocked["route_stale"] and blocked["state"] == "uncertain"
    assert wake.reserve(lines.primary, "codex").message_id == personal["message_id"]


def test_actual_unconfirmed_notification_still_blocks_another_wake(council):
    lines, lid, _ = council
    previous = act(lines, "send", lid, to="codex_head", body="换人前已通知")
    notice = wake.reserve(lines.primary, "codex")
    assert notice.message_id == previous["message_id"]
    change(lines, lid, "codex_2")
    claim = act(lines, "send", lid, to="codex", to_type="member", body="仍需核实")
    now = lines.primary.clock() + 100
    lines.primary.clock = lambda: now
    assert not wake.reserve(lines.primary, "codex")
    act(
        lines,
        "resolve_delivery",
        lid,
        agent_id="codex",
        message_id=previous["message_id"],
        choice="discard",
    )
    assert wake.reserve(lines.primary, "codex").message_id == claim["message_id"]
