"""Synthetic original chats only. No native wake helpers or real profiles."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from committee import native, wake
from committee.authority import OWNER, Principal
from committee.clients import codex_board, codex_route
from committee.errors import Rejected
from dev.tests.support import fields
from dev.tests.test_lines import act, call, directory, edit, endpoint, pair


def seat(lines, lid, who="codex"):
    s = lines.state(lid)
    m = next(m for m in s["members"] if m["agent_id"] == who)
    return dict(
        version=s["line"]["version"],
        **{k: m[k] for k in ("agent_id", "binding_id", "epoch", "generation")},
    )


def apply_for(lines, who, name="Research"):
    result = call(lines, who, "connect", line_name=name, replace=True)
    assert result["status"] == "pending" and "line_id" not in result
    return result["proposal"]


def join(lines, lid, who, name="Research"):
    pending = call(lines, who, "connect", line_name=name)
    act(lines, "decide_link", lid, proposal=pending["proposal"], approve=True)


def receive(lines, who, mid):
    [message] = call(lines, who, "read_inbox", only=mid)["messages"]
    call(lines, who, "ack_message", message_id=mid)
    return message


def takeover(lines, who):
    s = call(lines, who, "sync")
    key = s["handoff"]["id"]
    return call(lines, who, "sync", accept_handoff=key)


def test_replace_in_place_and_quarantine_late_reply(tmp_path):
    d = directory(tmp_path)
    lid, a, b = pair(d, "Research")
    c = endpoint("codex")
    original = call(d, a, "send_message", to=b.source, body="review")["message_id"]
    receive(d, b, original)
    old = call(d, b, "send_message", to=a.source, body="old queue")["message_id"]
    prop = apply_for(d, c)
    expect = seat(d, lid)
    peer = seat(d, lid, b.source)
    with pytest.raises(Rejected):
        act(d, "decide_link", lid, proposal=prop, approve=True)
    with pytest.raises(Rejected):
        call(d, c, "sync")
    req = fields(
        line_id=lid,
        **expect,
        proposal=prop,
        reason="Rotate",
        summary="Review only",
        references=[original],
    )
    with pytest.raises(Rejected):
        d.admin("replace_seat", req, operator=Principal("member", "codex"))
    assert call(d, a, "sync")
    first = d.admin("replace_seat", req)
    assert first == d.admin("replace_seat", req)
    assert seat(d, lid)["generation"] > expect["generation"]
    assert seat(d, lid, b.source)["binding_id"] == peer["binding_id"]
    with pytest.raises(Rejected):
        call(d, a, "sync")
    late = call(d, b, "reply", reply_to=original, body="late answer")["message_id"]
    new = call(d, b, "send_message", to=c.source, body="new")["message_id"]
    with pytest.raises(Rejected, match="交接"):
        call(d, c, "read_inbox")
    d = directory(tmp_path)
    info = call(d, c, "sync")["handoff"]
    assert info["summary"] == "Review only" and info["references"][0]["id"] == original
    assert "old queue" not in str(info)
    takeover(d, c)
    assert not call(d, c, "read_inbox", only=old)["messages"]
    assert not call(d, c, "read_inbox", only=late)["messages"]
    assert receive(d, c, new)["body"] == "new"
    for mid, forward in [(late, True), (old, False)]:
        act(d, "transfer_mail", lid, **seat(d, lid), message_id=mid, forward=forward)
    assert receive(d, c, late)["reply_to"] == original
    assert not call(d, c, "read_inbox")["messages"]
    assert not call(d, b, "sync").get("handoff")
    history = d.export(lid)
    assert [x["action"] for x in history["seat_events"]].count("replace") == 1
    assert not any(k.target in json.dumps(history) for k in (a, b, c))
    edit(d, "end_line", lid)
    assert len(d.export(lid)["seat_events"]) > len(history["seat_events"])


def test_release_preserves_peer_while_vacant(tmp_path):
    d = directory(tmp_path)
    lid, a, b = pair(d, "Research")
    c = endpoint(a.source)
    pending = apply_for(d, c)
    act(d, "release_seat", lid, **seat(d, lid), summary="No side effects")
    assert d.state(lid)["line"]["linked"] == [b.source]
    assert not d.state(lid)["line"]["detached"]
    with pytest.raises(Rejected):
        act(d, "replace_seat", lid, **seat(d, lid), proposal=pending)
    mid = call(d, b, "send_message", to=a.source, body="in gap")["message_id"]
    join(d, lid, c)
    assert call(d, c, "sync")["handoff"]["summary"] == "No side effects"
    takeover(d, c)
    assert not call(d, c, "read_inbox", only=mid)["messages"]
    with pytest.raises(Rejected):
        call(d, a, "send_message", to=b.source, body="stale")
    assert call(d, b, "sync")


def test_concurrent_and_failed_swaps(tmp_path, monkeypatch):
    d = directory(tmp_path)
    lid, a, b = pair(d, "Research")
    opts = seat(d, lid)
    rivals = [endpoint(a.source) for _ in range(2)]
    proposals = [apply_for(d, r) for r in rivals]
    with monkeypatch.context() as patch:

        def fail(*args):
            raise RuntimeError("injected")

        patch.setattr(native, "seal", fail)
        with pytest.raises(RuntimeError):
            act(d, "replace_seat", lid, **opts, proposal=proposals[0])
    assert seat(d, lid) == opts and call(d, a, "sync")

    def swap(p):
        try:
            act(d, "replace_seat", lid, **opts, proposal=p)
            return True
        except Rejected:
            return False

    with ThreadPoolExecutor(2) as pool:
        out = list(pool.map(swap, proposals))
    assert sum(out) == 1
    takeover(d, rivals[out.index(True)])
    with pytest.raises(Rejected):
        call(d, rivals[out.index(False)], "sync")
    assert call(d, b, "sync")


def test_successive_applications_and_retirement_are_auditable(tmp_path):
    d = directory(tmp_path)
    lid, old, peer = pair(d, "Research")
    who = endpoint(old.source)
    one, two = apply_for(d, who), apply_for(d, who)
    assert one != two
    assert [p["id"] for p in d.state(lid)["link_requests"]] == [two]
    with pytest.raises(Rejected):
        act(d, "replace_seat", lid, **seat(d, lid), proposal=one)
    assert call(d, old, "sync") and call(d, peer, "sync")
    edit(d, "end_line", lid)
    after = d.export(lid)
    assert not d.state(lid)["link_requests"]
    assert [r["action"] for r in after["seat_applications"] if r["replacing"]] == [
        "requested",
        "superseded",
        "requested",
        "closed",
    ]
    assert any(
        r["action"] == "failed" and r["reason"] == "replace_seat / proposal"
        for r in after["seat_events"]
    )
    pair(d, "Research")
    fresh = directory(tmp_path)
    assert fresh.export(lid)["seat_applications"] == after["seat_applications"]


def test_handoff_reread_is_scoped_to_current_term_and_draft_targets_are_checked(tmp_path):
    d = directory(tmp_path)
    lid, a, b = pair(d, "Research")
    first = seat(d, lid)
    original = call(d, a, "send_message", to=b.source, body="first term")["message_id"]
    c = endpoint(a.source)
    act(
        d,
        "replace_seat",
        lid,
        **first,
        proposal=apply_for(d, c),
        references=[original],
        summary="Selected evidence",
    )
    takeover(d, c)
    reread = call(d, c, "sync", include_handoff=True)["handoff"]
    assert reread["status"] == "active" and reread["references"][0]["id"] == original
    assert not call(d, b, "sync", include_handoff=True).get("handoff")
    for action, kwargs in [
        ("send", dict(to=a.source)),
        ("reply", dict(reply_to=original)),
        ("publish", dict(to="all")),
    ]:
        with pytest.raises(Rejected, match="草稿"):
            act(d, action, lid, body="unsent", expected_seats={a.source: first["generation"]}, **kwargs)
    assert len(d.state(lid)["messages"]) == 1
    act(d, "release_seat", lid, **seat(d, lid))
    e = endpoint(a.source)
    join(d, lid, e)
    takeover(d, e)
    assert not call(d, e, "sync", include_handoff=True)["handoff"]["references"]
    assert receive(d, b, original)["body"] == "first term"


def test_approval_granted_after_gap_cannot_skip_transfer(tmp_path):
    d = directory(tmp_path)
    lid, a, b = pair(d, "Research")
    act(d, "set_approval_mode", lid, mode="manual", expected_revision=0)
    act(d, "release_seat", lid, **seat(d, lid))
    item = call(d, b, "send_message", to=a.source, body="please review")
    assert item["delivery_status"] == "pending_approval"
    c = endpoint(a.source)
    join(d, lid, c)
    takeover(d, c)
    mid = item["message_id"]
    act(d, "decide_message", lid, message_id=mid, approve=True)
    assert not call(d, c, "read_inbox", only=mid)["messages"]
    assert d.state(lid)["seat_mail"] == [dict(message_id=mid, recipient=a.source)]
    act(d, "transfer_mail", lid, **seat(d, lid), message_id=mid, forward=True)
    assert receive(d, c, mid)["body"] == "please review"


@pytest.mark.parametrize("vacate", [False, True])
def test_codex_queue_preference_cooldown_and_probe_do_not_cross_seats(tmp_path, vacate):
    d = directory(tmp_path)
    lid, old, peer = pair(d, "Research", auto=True)
    team = d.primary
    now = [team.clock()]
    team.clock = team.store.clock = d.clock = lambda: now[0]
    opts = seat(d, lid)
    opts.pop("version")
    act(d, "set_turn_mode", lid, mode="queue", expected_mode="direct", **opts)
    previous = call(d, peer, "send_message", to=old.source, body="old")["message_id"]
    notice = wake.reserve(team, "codex")
    assert notice.target == old.target
    old_check = codex_route.Check(
        notice.binding_id, now[0], notice.epoch, "old", notice.position, "local", 0, 0
    )
    wake.finish(team, notice, True)
    receive(d, old, previous)
    board = codex_board.Board(d, "demo", lambda: False)
    candidate = endpoint(old.source)
    stream = codex_board.Stream()
    board.enter(candidate.target, stream)
    if vacate:
        act(d, "release_seat", lid, **seat(d, lid))
        proposal = call(d, candidate, "connect", line_name="Research")["proposal"]
        change = fields(line_id=lid, proposal=proposal, approve=True, remind=True)
        board.admin("decide_link", change, OWNER)
    else:
        proposal = apply_for(d, candidate)
        change = fields(line_id=lid, proposal=proposal, **seat(d, lid), remind=True)
        board.admin("replace_seat", change, OWNER)
    assert stream.subscription
    link = next(m["native"] for m in d.state(lid)["members"] if m["agent_id"] == "codex")
    assert link["turn_connected"] and not link["turn_active"] and link["turn_mode"] == "queue"
    assert codex_board.take(*stream.subscription) == (None, team.settings.wake_gap)
    assert not wake.reserve(team, "codex")
    now[0] += team.settings.wake_gap + 1
    assert not wake.reserve(team, "codex", eligible=old_check.matches)
    assert not codex_board.take(*stream.subscription)[0]
    reminder = wake.reserve(team, "codex")
    assert reminder.target == candidate.target and reminder.binding_id != notice.binding_id
    wake.finish(team, reminder, True)
    assert receive(d, candidate, reminder.message_id)["kind"] == "handoff"
    takeover(d, candidate)
    now[0] += team.settings.wake_gap + 1
    fresh = call(d, peer, "send_message", to=old.source, body="new")["message_id"]
    assert not codex_board.take(*stream.subscription)[0]
    assert wake.reserve(team, "codex").message_id == fresh


def test_manual_handoff_supersedes_unclaimed_reminder_only(tmp_path):
    d = directory(tmp_path)
    lid, old, b = pair(d, "Research", auto=True)
    new = endpoint("codex")
    old_mid = call(d, b, "send_message", to=old.source, body="before")["message_id"]
    act(d, "replace_seat", lid, **seat(d, lid), proposal=apply_for(d, new), remind=True)
    fresh = call(d, b, "send_message", to=new.source, body="after")["message_id"]
    takeover(d, new)
    [msg] = call(d, new, "read_inbox")["messages"]
    assert msg["id"] == fresh
    assert d.state(lid)["seat_mail"] == [{"message_id": old_mid, "recipient": "codex"}]
    [item] = [m for m in d.state(lid)["messages"] if m["kind"] == "handoff"]
    assert not call(d, new, "read_inbox", only=item["id"])["messages"]
