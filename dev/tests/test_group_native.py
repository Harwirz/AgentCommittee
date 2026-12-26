"""Native member groups, with synthetic conversations and no desktop delivery."""

import json
import secrets
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from committee import native, wake
from committee.authority import OWNER, Principal
from committee.clients import bridge, codex_board, desktop
from committee.config import Member, Settings
from committee.core import Team
from committee.errors import Rejected
from committee.lines import Lines
from dev.tests.support import fields
from dev.tests.test_lines import act, call, directory, edit, endpoint, pair
from dev.tests.test_seats import receive, seat, takeover


def request(lines, who, name="Research", **args):
    pending = call(lines, who, "connect", line_name=name, add=True, **args)
    assert set(pending) == {"status", "proposal", "until", "next"}
    assert pending["status"] == "pending"
    return pending["proposal"]


def admit(lines, lid, who, **options):
    proposal = request(lines, who)
    result = act(lines, "decide_link", lid, proposal=proposal, approve=True, **options)
    return result["agent_id"]


def profile(lines, lid, name):
    return next(m for m in lines.state(lid)["members"] if m["agent_id"] == name)


def route(lines, lid, name):
    data = seat(lines, lid, name)
    data.pop("version")
    return data


def direct(lines, lid, name, text="private"):
    return act(lines, "send", lid, to=name, to_type="member", body=text)["message_id"]


def test_group_management_requires_active_line_and_audits_only_its_chair(tmp_path):
    lines = directory(tmp_path)
    lid, _, _ = pair(lines, "Research")
    extra = admit(lines, lid, endpoint("codex"))
    rename = fields(agent_id=extra, alias="alias", expected_revision=0)
    appoint = fields(**route(lines, lid, extra), expected_revision=0)
    previous = lines.state(lid)["seat_events"]
    for action, data in (("rename_member", rename), ("appoint_head", appoint)):
        with pytest.raises(Rejected, match="指定当前连线"):
            lines.admin(action, data)
        request = dict(data, line_id=lid)
        with pytest.raises(Rejected):
            lines.admin(action, request, operator=Principal("member", "codex"))
        with pytest.raises(Rejected):
            lines.admin(action, dict(request, project_id="other"))
        assert lines.state(lid)["seat_events"] == previous
        with pytest.raises(Rejected) as exc:
            lines.admin(action, request)
        assert exc.value.code == "stale"
        previous = lines.state(lid)["seat_events"]
        assert previous[-1]["action"] == "failed" and previous[-1]["reason"] == action + " / stale"
    assert len([e for e in previous if e["action"] == "failed"]) == 2
    edit(lines, "end_line", lid)
    closed = lines.state(lid)["seat_events"]
    with pytest.raises(Rejected, match="活动连线"):
        lines.admin("rename_member", dict(rename, line_id=lid))
    assert lines.state(lid)["seat_events"] == closed


def test_simultaneous_add_is_private_atomic_and_scoped_to_one_line(tmp_path, monkeypatch):
    lines = directory(tmp_path)
    untouched, _, _ = pair(lines, "Other")
    lid, c1, a1 = pair(lines, "Research", auto=True)
    new = [endpoint(adapter) for adapter in ("codex", "codex", "antigravity", "antigravity")]
    proposals = [request(lines, who, request_id="join") for who in new]
    before = lines.state(lid)
    assert len(before["members"]) == 2
    assert len(before["link_requests"]) == 4 and all(p["add"] for p in before["link_requests"])
    for who in new:
        assert who.target not in json.dumps(before)
        with pytest.raises(Rejected):
            call(lines, who, "sync")

    def approve(pair):
        index, proposal = pair
        req = fields(line_id=lid, proposal=proposal, approve=True)
        result = lines.admin("decide_link", req)
        assert lines.admin("decide_link", req) == result
        assert request(lines, new[index], request_id="join") == proposal
        return result["agent_id"]

    with pytest.raises(Rejected):
        lines.admin(
            "decide_link",
            fields(line_id=lid, proposal=proposals[0], approve=True),
            operator=Principal("member", "codex"),
        )
    for wrong in (untouched, "new"):
        with pytest.raises(Rejected):
            act(lines, "decide_link", wrong, proposal=proposals[0], approve=True)
    with monkeypatch.context() as sub:

        def broken(*_):
            raise RuntimeError("synthetic failure")

        sub.setattr(native, "seal", broken)
        with pytest.raises(RuntimeError, match="synthetic failure"):
            approve((0, proposals[0]))
    assert len(lines.state(lid)["members"]) == 2
    with ThreadPoolExecutor(max_workers=4) as pool:
        names = list(pool.map(approve, enumerate(proposals)))
    assert len(set(names)) == 4
    lines = directory(tmp_path)
    state = lines.state(lid)
    assert not state["link_requests"] and len(state["members"]) == 6
    assert len(lines.state(untouched)["members"]) == 2
    assert set(state["line"]["linked"]) == {"codex", "antigravity", *names}
    assert set(state["line"]["connected_groups"]) == {"codex", "antigravity"}
    for who, name in zip([c1, a1, *new], ["codex", "antigravity", *names], strict=True):
        assert call(lines, who, "connect") == {"status": "linked", "agent_id": name}
        assert call(lines, who, "connect", line_name="Research")["agent_id"] == name
        assert call(lines, who, "sync")["agent_id"] == name
        assert profile(lines, lid, name)["adapter"] == who.source
    for group in ("codex", "antigravity"):
        roster = [p for p in state["members"] if p["adapter"] == group]
        assert sorted(person["member_no"] for person in roster) == [1, 2, 3]
        assert [person["agent_id"] for person in roster if person["is_head"]] == [group]
    logs = lines.export(lid)["seat_applications"]
    for who, name in zip(new, names, strict=True):
        events = [e for e in logs if e["suffix"] == who.target[-8:]]
        assert [e["action"] for e in events] == ["requested", "approved"]
        assert all(e["member"] == name for e in events)
    assert all(who.target not in json.dumps(logs) for who in new)


@pytest.mark.parametrize("group", ["codex", "antigravity"])
def test_member_id_selects_the_exact_replacement_and_vacancy(tmp_path, group):
    lines = directory(tmp_path)
    lid, c1, a1 = pair(lines, "Research")
    extra, fresh = endpoint(group), endpoint(group)
    name = admit(lines, lid, extra)
    old = seat(lines, lid, name)
    with pytest.raises(Rejected):
        request(lines, extra)
    with pytest.raises(Rejected):
        request(lines, fresh, replace=True)
    with pytest.raises(Rejected):
        call(lines, fresh, "connect", add=True)
    with pytest.raises(Rejected):
        request(lines, fresh, member_id=name)
    with pytest.raises(Rejected):
        act(lines, "unbind", lid, agent_id=name)
    pending = call(lines, fresh, "connect", line_name="Research", replace=True)
    [choice] = lines.state(lid)["link_requests"]
    assert choice["needs_member"] and not choice["candidates"] and name not in str(pending)
    with pytest.raises(Rejected):
        act(lines, "replace_seat", lid, proposal=pending["proposal"], **old)
    proposal = call(lines, fresh, "connect", line_name="Research", replace=True, member_id=name)
    with pytest.raises(Rejected):
        act(lines, "replace_seat", lid, proposal=proposal["proposal"], **seat(lines, lid, group))
    act(lines, "replace_seat", lid, proposal=proposal["proposal"], **old)
    takeover(lines, fresh)
    assert profile(lines, lid, name)["member_no"] == 3
    assert call(lines, fresh, "sync")["agent_id"] == name
    with pytest.raises(Rejected):
        call(lines, extra, "sync")
    act(lines, "release_seat", lid, **seat(lines, lid, name))
    assert not lines.state(lid)["line"]["detached"]
    proposal = call(lines, extra, "connect", line_name="Research", member_id=name)
    act(lines, "decide_link", lid, proposal=proposal["proposal"], approve=True)
    takeover(lines, extra)
    assert profile(lines, lid, name)["member_no"] == 4
    assert call(lines, c1, "sync")["agent_id"] == "codex"
    assert call(lines, a1, "sync")["agent_id"] == "antigravity"


def test_named_add_checks_line_context_and_does_not_revive_a_closed_line(tmp_path):
    lines = directory(tmp_path)
    x, _, _ = pair(lines, "Research")
    y, _, _ = pair(lines, "Research")
    actor = endpoint("codex")
    proposal = request(lines, actor)
    assert set(lines.state(x)["link_requests"][0]["candidates"]) == {x, y}
    for name in ("Other", "Research"):
        edit(lines, "rename_line", x, name=name)
    edit(lines, "end_line", y)
    z, _, _ = pair(lines, "Research")
    for stale in (x, y, z):
        with pytest.raises(Rejected):
            act(lines, "decide_link", stale, proposal=proposal, approve=True)
    member = admit(lines, x, actor)
    assert call(lines, actor, "sync")["agent_id"] == member
    assert len(lines.state(z)["members"]) == 2
    edit(lines, "end_line", x)
    assert member in {m["agent_id"] for m in lines.export(x)["members"]}
    fresh, _, _ = pair(lines, "Research")
    assert len(lines.state(fresh)["members"]) == 2
    assert all(m["member_no"] == 1 for m in lines.state(fresh)["members"])


def test_static_template_ids_are_not_used_to_guess_an_existing_member(tmp_path):
    settings = Settings()
    settings.members.append(Member(agent_id="analyst", adapter="codex"))
    team = Team(tmp_path / "template.sqlite3", settings)
    lines = Lines(team)
    lid = act(lines, "create_line", name="Research")["line_id"]
    actor = endpoint("codex")
    with pytest.raises(Rejected, match="请指定连线"):
        call(lines, actor, "connect")
    first = call(lines, actor, "connect", line_name="Research", member_id="analyst")
    act(lines, "decide_link", lid, proposal=first["proposal"], approve=True)
    assert call(lines, actor, "connect")["agent_id"] == "analyst"
    assert call(lines, actor, "sync")["agent_id"] == "analyst"
    spoofed = desktop.Identity("antigravity", actor.target)
    with pytest.raises(Rejected):
        call(lines, spoofed, "connect")
    call(lines, actor, "disconnect")
    resume = call(lines, actor, "connect")
    act(lines, "decide_link", lid, proposal=resume["proposal"], approve=True)
    assert call(lines, actor, "sync")["agent_id"] == "analyst"
    assert not profile(lines, lid, "codex")["binding_id"]


def test_simultaneous_codex_streams_keep_preferences_and_original_routes(tmp_path, monkeypatch):
    lines = directory(tmp_path)
    lid, c1, _ = pair(lines, "Research", auto=True)
    team = lines.primary
    act(lines, "set_turn_mode", lid, mode="queue", expected_mode="direct", **route(lines, lid, "codex"))
    c2, c3 = endpoint("codex"), endpoint("codex")
    board = codex_board.Board(lines, "demo", lambda: False)
    streams = [codex_board.Stream() for _ in range(3)]
    for who, stream in zip((c1, c2, c3), streams, strict=True):
        board.enter(who.target, stream)
    names = []
    for who in (c2, c3):
        proposal = request(lines, who)
        [pending] = lines.state(lid, waiting=board.waiting)["link_requests"]
        assert pending["turn_waiting"] is True
        req = fields(line_id=lid, proposal=proposal, approve=True)
        names.append(board.admin("decide_link", req, OWNER)["agent_id"])
    second, third = names
    assert all(stream.subscription for stream in streams)
    assert not profile(lines, lid, "codex")["native"]["turn_active"]
    assert all(profile(lines, lid, n)["native"]["turn_active"] for n in names)
    mid = direct(lines, lid, second)
    with monkeypatch.context() as sub:
        reserved = []
        original = wake.reserve_in

        def trace(*args, **kwargs):
            reserved.append(kwargs.get("receiver"))
            return original(*args, **kwargs)

        sub.setattr(wake, "reserve_in", trace)
        assert not codex_board.take(*streams[2].subscription)[0]
        assert not reserved
    with ThreadPoolExecutor(max_workers=4) as pool:
        future = [pool.submit(codex_board.take, *s.subscription) for s in streams]
        other = pool.submit(wake.reserve, team, "codex")
    assert not other.result()
    [notice] = [op.result()[0] for op in future if op.result()[0]]
    assert (notice.target, notice.message_id) == (c2.target, mid)
    assert not call(lines, c3, "read_inbox", only=mid)["messages"]
    assert receive(lines, c2, mid)["body"] == "private"
    act(lines, "set_wake", lid, auto=False, **route(lines, lid, second))
    call(lines, c2, "disconnect")
    assert codex_board.take(*streams[1].subscription) == (None, None)
    with pytest.raises(Rejected):
        request(lines, c2)
    pending = call(lines, c2, "connect")
    act(lines, "decide_link", lid, proposal=pending["proposal"], approve=True)
    assert not profile(lines, lid, second)["native"]["auto"]
    assert not profile(lines, lid, second)["native"]["turn_connected"]
    assert profile(lines, lid, third)["native"]["turn_active"]
    state = directory(tmp_path).state(lid)
    modes = {
        m["agent_id"]: m["native"]["turn_mode"] for m in state["members"] if m["adapter"] == "codex"
    }
    assert modes == {"codex": "queue", second: "direct", third: "direct"}
    assert state["line"]["prefer_direct"]


def test_two_top_level_antigravity_chats_keep_independent_delivery_reports(tmp_path, monkeypatch):
    now = [1_800_000_000.0]
    team = Team(tmp_path / "bridge.db", Settings(), clock=lambda: now[0])
    lines = Lines(team)
    lid, _, a1 = pair(lines, "Research", auto=True)
    a2 = endpoint("antigravity")
    name = admit(lines, lid, a2)
    monkeypatch.setattr(desktop, "codex_program", lambda: None)
    driver = bridge.Driver(team, tmp_path)
    driver.secret = secrets.token_bytes(32)

    def poll(report=None):
        nonce = secrets.token_hex(16)
        payload = {"nonce": nonce, "time": int(now[0]), "report": report}
        result = driver.poll(bridge.encrypt(driver.secret, driver.ctx, payload))
        data = bridge.decrypt(driver.secret, driver.ctx + "/" + nonce, result["packet"])
        assert data.pop("time") == int(now[0])
        return nonce, data

    one = direct(lines, lid, a1.source)
    two = direct(lines, lid, name)
    first, info1 = poll()
    second, info2 = poll()
    assert info1 == {"target": a1.target, "number": one}
    assert info2 == {"target": a2.target, "number": two}
    assert not poll({"id": second, "ok": False})[1]
    assert not poll({"id": first, "ok": True})[1]
    deliveries = {d["message_id"]: d for d in lines.state(lid)["deliveries"]}
    assert deliveries[one]["state"] == "delivering" and deliveries[two]["state"] == "uncertain"
    assert not call(lines, a2, "read_inbox", only=one)["messages"]
    assert receive(lines, a1, one)["body"] == "private"
    with pytest.raises(Rejected):
        desktop.antigravity_thread(
            {
                "antigravity.google/conversation_id": a2.target,
                "antigravity.google/root_conversation_id": a1.target,
            }
        )
    now[0] += 10
    three = direct(lines, lid, a1.source)
    late, info3 = poll()
    assert info3 == {"target": a1.target, "number": three}
    now[0] += 61
    assert not poll({"id": late, "ok": True})[1]
    current = next(d for d in lines.state(lid)["deliveries"] if d["message_id"] == three)
    assert current["wake_status"] == "dispatching" and current["state"] == "delivering"
    driver.close()


def test_line_budget_preserves_other_members_queue_and_individual_wake_flag(tmp_path):
    now = [1_800_000_000.0]
    team = Team(tmp_path / "budget.db", Settings(wake_limit=1), clock=lambda: now[0])
    lines = Lines(team)
    lid, _, _ = pair(lines, "Research", auto=True)
    c2 = endpoint("codex")
    name = admit(lines, lid, c2)
    for adapter in ("codex", "antigravity"):
        mid = direct(lines, lid, adapter)
        notice = wake.reserve(team, adapter)
        assert notice.message_id == mid
        wake.finish(team, notice, True)
    stream = codex_board.attach(lines, c2.target)
    next_mid = direct(lines, lid, name)
    assert not codex_board.take(*stream)[0]
    current = profile(lines, lid, name)
    assert current["native"]["status"] == "line_limit" and current["native"]["auto"]
    assert current["counts"]["queued"] == 1
    now[0] += 601
    assert codex_board.take(*stream)[0].message_id == next_mid
    assert not wake.reserve(team, "codex")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows account")
def test_managed_committee_reload_and_extra_member_consent(tmp_path, monkeypatch):
    from dev.tests.test_storage import account

    up, _ = account(tmp_path, monkeypatch)
    lines = Lines(up.open())
    lid, _, _ = pair(lines, "Research", auto=True)
    other = endpoint("antigravity")
    name = admit(lines, lid, other)
    previous = route(lines, lid, name)
    with pytest.raises(Rejected, match="准则"):
        call(lines, other, "send_message", to="leader", body="not yet")
    assert call(lines, other, "get_rules")["rules"]["revision"] == lid + ".v1"
    restarted = Lines(up.open())
    assert route(restarted, lid, name) == previous
    assert call(restarted, other, "connect")["agent_id"] == name
    assert call(restarted, other, "send_message", to="leader", body="ready")
    assert other.target not in json.dumps(restarted.export(lid))
