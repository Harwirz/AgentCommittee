"""Synthetic seats across real SQLite upgrades, restarts and directory transactions."""

import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

from committee import native, seats
from committee.errors import Rejected
from committee.lines import Lines
from dev.tests.support import fields
from dev.tests.test_lines import act, call, directory, edit, endpoint, pair
from dev.tests.test_seats import apply_for, receive, seat, takeover
from dev.tests.test_storage import account


@pytest.fixture
def isolated_account(tmp_path, monkeypatch):
    if sys.platform != "win32":
        pytest.skip("Windows credential protection")
    for key in ("USERPROFILE", "APPDATA", "HOME"):
        monkeypatch.setenv(key, str(tmp_path))
    return account(tmp_path, monkeypatch)


def test_upgrade_live_v14_before_first_replacement(tmp_path):
    # Build the legacy schema from its original migrations, without any new seat tables.
    before = directory(tmp_path / "fixture").primary
    previous, peer, successor = endpoint("codex"), endpoint("antigravity"), endpoint("codex")
    with closing(sqlite3.connect(tmp_path / "project.db")) as db:
        db.create_function("committee_now", 0, lambda: 100)
        for version in range(1, 15):
            script = Path(__file__).parents[2] / "committee/schema" / f"{version:03}.sql"
            db.executescript(script.read_text(encoding="utf8"))
        db.execute("PRAGMA user_version=14")
        db.execute("INSERT INTO project(id,queue_head) VALUES ('demo',600)")
        db.execute("UPDATE line_slot SET name='Research'")
        lid = db.execute("SELECT id FROM line_slot").fetchone()[0]
        for who in (previous, peer):
            member = dict(binding_id="B-" + who.source, generation=7)
            target = native.fingerprint(before, who.target)
            db.execute(
                "INSERT INTO members(id,adapter,binding_id,generation,target_hash) VALUES(?,?,?,7,?)",
                (who.source, who.source, member["binding_id"], target),
            )
            db.execute(
                """INSERT INTO native_links(agent_id,binding_id,generation,target_hash,sealed_target,
                    linked_at,synced_epoch,after_position) VALUES(?,?,7,?,?,100,0,0)""",
                (who.source, member["binding_id"], target, native.seal(before, member, who.target)),
            )
        db.executemany(
            """INSERT INTO messages(id,sent_at,sender,audience,kind,body,sender_generation)
            VALUES(?,?,'codex','antigravity','message',?,7)""",
            [(f"M-{n}", 100 + n, f"v14 message {n}") for n in range(1, 601)],
        )
        db.execute(
            """INSERT INTO delivery(message_id,recipient,position,state,generation,epoch)
            SELECT id,audience,seq,CASE WHEN seq=600 THEN 'queued' ELSE 'acked' END,7,0 FROM messages"""
        )
        db.commit()

    lines = directory(tmp_path)
    assert call(lines, previous, "connect")["status"] == "linked"
    assert receive(lines, peer, "M-600")["sender_generation"] == 7
    history = lines.export(lid)
    proposal = apply_for(lines, successor)
    act(lines, "replace_seat", lid, **seat(lines, lid), proposal=proposal, references=["M-600"])
    fresh = directory(tmp_path)
    [ref] = call(fresh, successor, "sync")["handoff"]["references"]
    assert ref["body"] == "v14 message 600"
    after = fresh.export(lid)
    [event] = [e for e in after["seat_events"] if e["action"] == "replace"]
    assert event["old_suffix"] == previous.target[-8:] and event["previous_generation"] == 7
    assert event["after_seq"] == len(history["messages"]) == 600
    assert after["messages"] == history["messages"] and after["deliveries"] == history["deliveries"]
    assert call(fresh, peer, "connect")["status"] == "linked"


def test_pending_application_survives_split_and_expiry_is_recorded_once(isolated_account):
    upgrade, legacy = isolated_account
    lid, first, _ = pair(legacy, "Research")
    declined = apply_for(legacy, endpoint("codex"))
    act(legacy, "decide_link", lid, proposal=declined, approve=False)
    pending = apply_for(legacy, endpoint("codex"))
    expected = legacy.export(lid)["seat_applications"]
    lines = Lines(upgrade.open())
    assert lines.export(lid)["seat_applications"] == expected
    [request] = lines.state(lid)["link_requests"]
    assert request["id"] == pending
    lines.primary.clock = lines.primary.store.clock = lambda: request["expires"] + 1
    lines.maintain()
    lines.maintain()
    again = Lines(upgrade.open())
    assert call(again, first, "connect")["status"] == "linked"
    assert not again.state(lid)["link_requests"]
    actions = [r["action"] for r in again.export(lid)["seat_applications"] if r["replacing"]]
    assert actions == ["requested", "declined", "requested", "expired"]


@pytest.mark.parametrize("managed", [True, False], ids=["managed", "legacy-secondary"])
def test_approval_reserves_directory_before_reading_application(isolated_account, monkeypatch, managed):
    upgrade, lines = isolated_account
    if managed:
        lines = Lines(upgrade.open())
    else:
        pair(lines, "Other")
    lid, peer, old = pair(lines, "Research", auto=True)
    successor = endpoint(old.source)
    proposal = apply_for(lines, successor)
    decide = seats.decided
    calls = []

    def compete(db, now, prefix, request, selected, approved):
        # Simulate the independent maintenance writer between checking the proposal
        # and saving the decision. It must wait for this entire transaction.
        with closing(sqlite3.connect(lines.primary.store.path, timeout=0)) as writer:
            try:
                writer.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as error:
                assert "locked" in str(error)
                calls.append(request)
            return decide(db, now, prefix, request, selected, approved)

    monkeypatch.setattr(seats, "decided", compete)
    request = fields(line_id=lid, **seat(lines, lid, old.source), proposal=proposal, remind=True)
    result = lines.admin("replace_seat", request)
    assert lines.admin("replace_seat", request) == result
    assert calls == [proposal]
    lines.maintain()
    assert call(lines, peer, "sync")
    assert takeover(lines, successor)["handoff_accepted"]
    record = lines.export(lid)
    assert sum(e["action"] == "replace" for e in record["seat_events"]) == 1
    assert sum(m["kind"] == "handoff" for m in record["messages"]) == 1


def test_managed_replacement_rolls_back_with_directory_and_retries(isolated_account, monkeypatch):
    upgrade, _ = isolated_account
    lines = Lines(upgrade.open())
    lid, peer, old = pair(lines, "Research")
    next_chat = endpoint("antigravity")
    proposal = apply_for(lines, next_chat)
    prior = seat(lines, lid, old.source)
    ref = fields(line_id=lid, **prior, proposal=proposal, summary="private-to-this-seat")
    original_update = lines.library.update

    def interrupt(db, action, selected):
        original_update(db, action, selected)
        raise RuntimeError("before cross-database commit")

    with monkeypatch.context() as patch:
        patch.setattr(lines.library, "update", interrupt)
        with pytest.raises(RuntimeError, match="cross-database"):
            lines.admin("replace_seat", ref)

    reopened = Lines(upgrade.open())
    assert seat(reopened, lid, old.source) == prior
    assert call(reopened, old, "connect")["status"] == "linked"
    assert [p["id"] for p in reopened.state(lid)["link_requests"]] == [proposal]
    assert not reopened.state(lid)["seat_terms"]
    result = reopened.admin("replace_seat", ref)
    ready = Lines(upgrade.open())
    assert ready.admin("replace_seat", ref) == result
    assert call(ready, peer, "connect")["status"] == "linked"
    with pytest.raises(Rejected):
        call(ready, old, "sync")
    assert takeover(ready, next_chat)["handoff_accepted"]
    assert not call(Lines(upgrade.open()), next_chat, "sync").get("handoff")
    assert not ready.state(lid)["link_requests"]
    assert sum(e["action"] == "replace" for e in ready.export(lid)["seat_events"]) == 1
    assert b"private-to-this-seat" not in upgrade.layout.index.read_bytes()


def test_closed_line_owns_change_log_after_reuse_and_delete(isolated_account):
    upgrade, _ = isolated_account
    lines = Lines(upgrade.open())
    lid, old, peer = pair(lines, "Research")
    new = endpoint(old.source)
    proposal = apply_for(lines, new)
    act(lines, "replace_seat", lid, **seat(lines, lid), proposal=proposal, reason="audit-token-a43")
    takeover(lines, new)
    edit(lines, "end_line", lid)
    edit(lines, "archive_line", lid, archived=True)
    other, _, _ = pair(lines, "Research")
    lines = Lines(upgrade.open())
    record = lines.export(lid)
    assert "audit-token-a43" in json.dumps(record["seat_events"])
    assert all(who.target not in json.dumps(record) for who in (old, new, peer))
    # Initial pairing had no assigned line ID until approval. Its request belongs here too.
    assert sum(r["action"] == "requested" for r in record["seat_applications"]) == 3
    assert [r["action"] for r in record["seat_applications"] if r["replacing"]] == [
        "requested",
        "approved",
    ]
    assert "audit-token-a43" not in json.dumps(lines.state(other))
    unrelated = lines.export(other)["seat_applications"]
    assert not any(r["replacing"] for r in unrelated)
    edit(lines, "delete_line", lid)
    after = Lines(upgrade.open())
    with pytest.raises(Rejected):
        after.export(lid)
    with after.primary.store.transaction(write=False) as db:
        assert db.execute("SELECT count(*) FROM seat_applications").fetchone()[0] == len(unrelated)
    assert unrelated == after.export(other)["seat_applications"]
    assert after.state(other)["line"]["id"] == other
