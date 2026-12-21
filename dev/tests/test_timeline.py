import asyncio
import json
import sqlite3
from contextlib import AsyncExitStack
from pathlib import Path

import pytest

from committee import monitor
from committee.config import Settings
from committee.core import Team
from dev.exercises.simulation import lead
from dev.tests.support import Wire, new_id, serve


def test_receipts_requeue_restart_idempotent_private(group):
    team, left, right = group
    rid = new_id()
    msg = left("send_message", to=right.name, body="团队测试", request_id=rid)
    assert msg == left("send_message", to=right.name, body="团队测试", request_id=rid)
    right("read_inbox")
    fresh = Team(team.store.path, team.settings)
    right.team = fresh
    lead(
        fresh,
        "resolve_delivery",
        agent_id=right.name,
        choice="requeue",
        **{"message_id": msg["message_id"]},
    )
    assert right.collect()[0]["id"] == msg["message_id"]
    before = fresh.state()["timeline"]
    assert [e["state"] for e in before] == [None, "claimed", "uncertain", "queued", "claimed", "acked"]
    assert all(e["ref"] == msg["message_id"] for e in before)
    assert [e["n"] for e in before] == sorted({e["n"] for e in before})
    assert not any(
        x in json.dumps(before, ensure_ascii=False)
        for x in [rid, left.ticket, right.ticket, "团队测试"]
    )
    with pytest.raises(RuntimeError), fresh.store.transaction() as db:
        db.execute("UPDATE project SET paused=1")
        raise RuntimeError("abort")
    assert Team(team.store.path, team.settings).state()["timeline"] == before


def test_control_history_and_no_duplicate_events(group):
    team, a, b = group
    lead(team, "pause", paused=True)
    lead(team, "pause", paused=True)
    lead(team, "pause", paused=False)
    a("hold_self")
    a("request_resume")
    lead(team, "resume", agent_id=a.name, epoch=1, choice="continue")
    assert [(r["category"], r["state"], r["member"]) for r in team.state()["timeline"]] == [
        ("dispatch", "pause", None),
        ("dispatch", "resume", None),
        ("control", "hold", a.name),
        ("request", "request", a.name),
        ("control", "resume_continue", a.name),
    ]


def test_rebuild_legacy_without_inventing_timestamps(tmp_path):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    for version in range(1, 8):
        file = Path(__file__).parents[2] / "committee" / "schema" / f"{version:03}.sql"
        db.executescript(file.read_text(encoding="utf-8"))
    db.execute("PRAGMA user_version=7")
    db.execute("INSERT INTO project(id) VALUES('demo')")
    db.execute("INSERT INTO members(id,adapter) VALUES('codex','codex')")
    for i in range(2):
        db.execute(
            """INSERT INTO messages(id,sent_at,sender,audience,kind,body)
                      VALUES(?,100,'leader','codex','message','旧消息')""",
            (f"M-{i}",),
        )
    db.execute(
        "INSERT INTO delivery(message_id,recipient,state,claimed_at,acked_at) VALUES('M-0','codex','acked',105,106)"
    )
    db.execute("INSERT INTO delivery(message_id,recipient,state) VALUES('M-1','codex','invalid')")
    db.commit()
    db.close()
    state = Team(path, Settings(), clock=lambda: 200).state()
    assert [(e["ref"], e["at"], e["legacy"]) for e in state["timeline"]] == [
        ("M-0", 100, 1),
        ("M-1", 100, 1),
        ("M-0", 105, 1),
        ("M-0", 106, 1),
        ("M-1", 200, 2),
    ]
    assert Team(path, Settings()).state()["timeline"] == state["timeline"]


async def app_contract(origin, private):
    async with AsyncExitStack() as stack:
        client = await Wire(origin).start(stack)
        session = client.session
        tool = next(t for t in (await session.list_tools()).tools if t.name == "open_monitor")
        assert tool.meta["ui"]["resourceUri"] == monitor.URI
        assert {e["type"] for e in tool.meta["com.google.antigravity/ui"]["entrypoints"]} == {
            "aux_pane",
            "global",
        }
        result = await session.call_tool(tool.name, {})
        assert not result.isError and result.structuredContent == {"url": origin + "/#monitor"}
        assert (await session.call_tool(tool.name, {"url": "https://example.org/"})).isError
        resources = await session.list_resources()
        assert [str(r.uri) for r in resources.resources] == [monitor.URI]
        page = await session.read_resource(monitor.URI)
        assert page.contents[0].mimeType == monitor.MIME
        assert origin + "/#monitor" in page.contents[0].text
        for secret in private:
            assert secret not in str((result, tool, page))


def test_monitor_resource_has_no_team_data_or_leader_token(tmp_path):
    with serve(tmp_path / "app.db") as (team, leader):
        private = new_id()
        lead(team, "send", to="codex", body=private)
        before = team.state()["revision"]
        asyncio.run(
            app_contract(team.settings.origin, [private, leader.headers["Authorization"].split()[1]])
        )
        assert team.state()["revision"] == before
        assert leader.get("/mcp").status_code == 405
        navigation = {
            "sec-fetch-mode": "navigate",
            "sec-fetch-dest": "document",
            "sec-fetch-user": "?1",
            "sec-fetch-site": "cross-site",
        }
        assert leader.get("/", headers=navigation).status_code == 200
        assert leader.get("/", headers={**navigation, "sec-fetch-dest": "iframe"}).status_code == 403
        assert leader.get("/api/state", headers=navigation).status_code == 403
        assert leader.get("/assets/app.js", headers=navigation).status_code == 403
        assert leader.post("/browser/challenge", json={}, headers=navigation).status_code == 403
