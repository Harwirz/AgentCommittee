"""Seat changes with synthetic clocks, synthetic bindings and no external notification calls."""

import pytest

from committee import wake
from committee.clients import codex_board
from committee.config import Settings
from committee.core import Team
from committee.errors import Rejected
from committee.lines import Lines
from dev.tests.test_lines import act, call, endpoint, pair
from dev.tests.test_seats import apply_for, join, receive, seat, takeover


@pytest.fixture
def research(tmp_path):
    now = [1_800_000_000.0]
    lines = Lines(Team(tmp_path / "seats.db", Settings(), clock=lambda: now[0]))
    lid, codex, gravity = pair(lines, "Research", auto=True)
    return lines, lid, codex, gravity, now


def replace(lines, lid, successor, **data):
    proposal = apply_for(lines, successor)
    act(lines, "replace_seat", lid, **seat(lines, lid, successor.source), proposal=proposal, **data)


def test_replacement_proposal_is_scoped_to_original_candidates_and_deadline(research):
    lines, lid, a, b, now = research
    new = endpoint(a.source)
    proposal = apply_for(lines, new)
    later, c, _ = pair(lines, "Research")
    with pytest.raises(Rejected):
        act(lines, "replace_seat", later, **seat(lines, later), proposal=proposal)
    with pytest.raises(Rejected):
        act(lines, "replace_seat", lid, **seat(lines, lid, b.source), proposal=proposal)
    now[0] += lines.settings.pair_seconds + 1
    with pytest.raises(Rejected, match="过期"):
        act(lines, "replace_seat", lid, **seat(lines, lid), proposal=proposal)
    assert call(lines, a, "sync") and call(lines, c, "sync")
    fresh = apply_for(lines, new)
    act(lines, "replace_seat", later, **seat(lines, later), proposal=fresh)
    with pytest.raises(Rejected):
        act(lines, "replace_seat", lid, **seat(lines, lid), proposal=fresh)
    takeover(lines, new)
    assert call(lines, a, "sync")
    with pytest.raises(Rejected):
        call(lines, c, "sync")


def test_stale_controls_and_handoff_cannot_follow_successor(research):
    lines, lid, a, b, _ = research
    new = endpoint(a.source)

    def available():
        return {m["agent_id"]: m["available"] for m in call(lines, b, "list_members")["members"]}

    original = seat(lines, lid)
    call(lines, a, "set_busy", busy=True)
    with pytest.raises(Rejected, match="忙碌"):
        act(lines, "release_seat", lid, **original)
    call(lines, a, "set_busy", busy=False)
    act(lines, "release_seat", lid, **original)
    assert not available()[a.source]
    join(lines, lid, new)
    assert not available()[a.source]
    with pytest.raises(Rejected):
        act(lines, "hold", lid, agent_id=a.source, epoch=original["epoch"])
    handoff = call(lines, new, "sync")["handoff"]["id"]
    epoch = seat(lines, lid)["epoch"]
    act(lines, "hold", lid, agent_id=a.source, epoch=epoch)
    with pytest.raises(Rejected, match="接管"):
        act(lines, "release_seat", lid, **seat(lines, lid))
    with pytest.raises(Rejected):
        call(lines, new, "sync", accept_handoff=handoff)
    act(lines, "resume", lid, agent_id=a.source, epoch=epoch + 1, choice="continue")
    with pytest.raises(Rejected):
        call(lines, new, "sync", accept_handoff=handoff)
    takeover(lines, new)
    assert available()[a.source]
    third = endpoint(a.source)
    replace(lines, lid, third)
    assert call(lines, third, "sync")["handoff"]["id"] != handoff
    with pytest.raises(Rejected):
        call(lines, third, "sync", accept_handoff=handoff)
    with pytest.raises(Rejected):
        call(lines, new, "sync")
    assert not available()[a.source]


def test_approval_and_reference_boundaries_survive_replacement(research):
    lines, lid, a, b, now = research
    other, stranger, _ = pair(lines, "Other")
    foreign = call(lines, stranger, "send_message", to=b.source, body="other line")["message_id"]
    direct = act(lines, "send", lid, to=a.source, body="only codex")["message_id"]
    accepted = call(lines, a, "send_message", to=b.source, body="approved")["message_id"]
    receive(lines, b, accepted)
    short = call(lines, b, "send_message", to=a.source, body="temporary", expires_in=3)["message_id"]
    act(lines, "set_approval_mode", lid, mode="manual", expected_revision=0)
    pending = call(lines, b, "send_message", to=a.source, body="not approved")["message_id"]
    new = endpoint(b.source)
    proposal = apply_for(lines, new)
    options = seat(lines, lid, b.source)
    for mid in (foreign, direct, pending):
        with pytest.raises(Rejected, match="引用"):
            act(lines, "replace_seat", lid, **options, proposal=proposal, references=[mid])
        assert seat(lines, lid, b.source) == options
    act(
        lines, "replace_seat", lid, **options, proposal=proposal, references=[short, accepted, accepted]
    )
    now[0] += 4
    handoff = call(lines, new, "sync")["handoff"]
    assert [m["id"] for m in handoff["references"]] == [accepted]
    with pytest.raises(Rejected):
        act(lines, "decide_message", lid, message_id=pending, approve=True)
    assert lines.state(lid)["messages"][-1]["approval"] == "invalid"
    takeover(lines, new)
    for action, args in (
        ("ack_message", {"message_id": accepted}),
        ("reply", {"reply_to": accepted, "body": "late"}),
    ):
        with pytest.raises(Rejected):
            call(lines, new, action, **args)
    assert (
        call(lines, new, "send_message", to=a.source, body="new")["delivery_status"]
        == "pending_approval"
    )
    assert not lines.state(other)["seat_mail"]


def test_old_direct_turn_is_closed_and_new_turn_requires_acknowledged_handoff(research):
    lines, lid, a, b, now = research
    new = endpoint(a.source)
    old_stream = codex_board.attach(lines, a.target)
    first = call(lines, b, "send_message", to=a.source, body="before cut")["message_id"]
    assert codex_board.take(*old_stream)[0].message_id == first
    with pytest.raises(Rejected, match="投递"):
        act(lines, "release_seat", lid, **seat(lines, lid))
    call(lines, a, "read_inbox", only=first)
    with pytest.raises(Rejected, match="投递"):
        act(lines, "release_seat", lid, **seat(lines, lid))
    now[0] += lines.settings.receipt_seconds + 1
    lines.maintain()
    assert lines.state(lid)["deliveries"][0]["state"] == "uncertain"
    with pytest.raises(Rejected, match="投递"):
        act(lines, "release_seat", lid, **seat(lines, lid))
    call(lines, a, "ack_message", message_id=first)
    inquiry = call(lines, a, "send_message", to=b.source, body="review")["message_id"]
    receive(lines, b, inquiry)
    replace(lines, lid, new)
    new_stream = codex_board.attach(lines, new.target)
    late = call(lines, b, "reply", reply_to=inquiry, body="for old seat")["message_id"]
    fresh = call(lines, b, "send_message", to=new.source, body="for new seat")["message_id"]
    assert codex_board.take(*old_stream) == (None, None)
    codex_board.detach(*old_stream)
    assert not codex_board.take(*new_stream)[0]
    takeover(lines, new)
    notice = codex_board.take(*new_stream)[0]
    assert notice.target == new.target and notice.message_id == fresh
    assert not wake.reserve(lines.primary, a.source)
    receive(lines, new, fresh)
    now[0] += lines.settings.wake_gap + 1
    assert not codex_board.take(*new_stream)[0]
    act(lines, "transfer_mail", lid, **seat(lines, lid), message_id=late, forward=True)
    assert codex_board.take(*new_stream)[0].message_id == late
    receive(lines, new, late)
    with pytest.raises(Rejected):
        act(lines, "transfer_mail", lid, **seat(lines, lid), message_id=late, forward=True)


def test_approval_in_vacancy_and_late_transfer_respect_cursor_and_expiry(research):
    lines, lid, a, b, now = research
    new = endpoint(b.source)
    act(lines, "release_seat", lid, **seat(lines, lid, b.source))
    expires = call(lines, a, "send_message", to=b.source, body="expires", expires_in=1)["message_id"]
    act(lines, "set_approval_mode", lid, mode="manual", expected_revision=0)
    gap = call(lines, a, "send_message", to=b.source, body="written during vacancy")["message_id"]
    join(lines, lid, new)
    takeover(lines, new)
    act(lines, "decide_message", lid, message_id=gap, approve=True)
    now[0] += 2
    lines.maintain()
    assert not wake.reserve(lines.primary, b.source)
    assert not call(lines, new, "read_inbox")["messages"]
    opts = seat(lines, lid, b.source)
    with pytest.raises(Rejected):
        act(lines, "transfer_mail", lid, **opts, message_id=expires, forward=True)
    current = act(lines, "send", lid, to=b.source, body="current")["message_id"]
    batch = call(lines, new, "read_inbox")
    assert [m["id"] for m in batch["messages"]] == [current]
    call(lines, new, "ack_message", message_id=current)
    act(lines, "transfer_mail", lid, **opts, message_id=gap, forward=True)
    after = call(lines, new, "read_inbox", after=batch["cursor"])
    assert [m["id"] for m in after["messages"]] == [gap]


@pytest.mark.parametrize("job_state", ["running", "unknown"])
def test_unresolved_work_blocked_then_successor_must_accept_task(research, job_state):
    lines, lid, a, b, _ = research
    new = endpoint(a.source)
    created = act(
        lines,
        "create_task",
        lid,
        title="Audit",
        instruction="Check",
        acceptance=["proof"],
        to=a.source,
        reviewer=b.source,
    )
    task = {"task_id": created["task_id"], "version": created["version"]}
    call(lines, a, "respond_task", **task, decision="accept")
    call(lines, a, "record_job", **task, job_id="one", ref="worker", state=job_state)
    with pytest.raises(Rejected, match="作业"):
        replace(lines, lid, new)
    assert call(lines, a, "get_task", task_id=task["task_id"])["state"] == "running"
    act(lines, "resolve_job", lid, job_id="one", state="ended", ref="confirmed")
    replace(lines, lid, new)
    with pytest.raises(Rejected, match="交接"):
        call(lines, new, "respond_task", **task, decision="accept")
    assert takeover(lines, new)["current_tasks"][0]["state"] == "pending"
    with pytest.raises(Rejected):
        call(lines, new, "submit_result", **task, summary="premature")
    with pytest.raises(Rejected):
        call(lines, a, "submit_result", **task, summary="old")
    call(lines, new, "respond_task", **task, decision="accept")
    with pytest.raises(Rejected):
        call(lines, new, "record_job", **task, job_id="one", ref="worker", state="running")
    result = call(
        lines,
        new,
        "submit_result",
        **task,
        summary="complete",
        artifacts=["ok.txt"],
        evidence=["proof"],
    )
    assert result["state"] == "review"
    assert (
        call(lines, b, "get_task", task_id=task["task_id"])["results"][0]["id"] == result["result_id"]
    )
