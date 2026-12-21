from dataclasses import replace

import pytest

from committee.config import Settings
from committee.core import Team
from committee.errors import Rejected
from committee.notification import Route, take_number
from dev.exercises.demo import demo_settings
from dev.exercises.simulation import SimulatedMember, lead


def target(team):
    m = team.state()["members"][0]
    return Route(team.settings.project_id, m["agent_id"], m["binding_id"], m["generation"], m["epoch"])


@pytest.mark.parametrize("name", ["codex", "antigravity"])
def test_manual_mode_never_redirects_or_steers(tmp_path, name):
    team = Team(tmp_path / "team.db", Settings())
    peer = SimulatedMember(team, name)
    row = next(m for m in team.state()["members"] if m["agent_id"] == name)
    route = Route("demo", name, row["binding_id"], row["generation"], row["epoch"])
    item = lead(team, "send", to=name, body="新条件")["message_id"]
    assert row["timing"] == "manual"
    assert take_number(team, route, item) is None
    assert take_number(team, route, item, simulate=True) is None
    peer("set_busy", busy=True)
    assert next(m for m in team.state()["members"] if m["agent_id"] == name)["timing"] == "next_turn"
    assert take_number(team, route, item) is None
    assert team.state()["deliveries"][0]["state"] == "queued"
    peer("set_busy", busy=False)
    assert [m["id"] for m in peer.collect()] == [item]
    assert take_number(team, route, item) is None


def test_hold_during_notification(tmp_path):
    team = Team(tmp_path / "stage.db", demo_settings())
    a = SimulatedMember(team, "codex")
    mid = lead(team, "send", to="codex", body="不可出现在唤醒提示中的消息正文")["message_id"]
    route = target(team)
    for invalid in (
        replace(route, project_id="other"),
        replace(route, epoch=9),
        replace(route, generation=88),
        replace(route, binding_id="unrelated"),
    ):
        with pytest.raises(Rejected):
            take_number(team, invalid, mid, simulate=True)
    lead(team, "pause", paused=True)
    assert take_number(team, route, mid, simulate=True) is None
    with pytest.raises(Rejected, match="暂停"):
        a("read_inbox")
    lead(team, "pause", paused=False)
    assert take_number(team, route, mid, simulate=True) == mid
    assert take_number(team, route, mid, simulate=True) is None
    assert team.state()["deliveries"][0]["state"] == "delivering"
    with pytest.raises(Rejected):
        a("ack_message", message_id=mid)
    a("hold_self")
    with pytest.raises(Rejected):
        take_number(team, route, mid, simulate=True)
    with pytest.raises(Rejected):
        a("read_inbox")
    assert team.state()["deliveries"][0]["state"] == "uncertain"
    lead(team, "resume", agent_id="codex", choice="continue", epoch=1)
    a("sync")
    assert a.collect() == []
    lead(team, "resolve_delivery", agent_id="codex", message_id=mid, choice="requeue")
    assert a.collect()[0]["id"] == mid


def test_disconnect_after_wake_requires_reconciliation(tmp_path):
    team = Team(tmp_path / "team.db", demo_settings())
    a = SimulatedMember(team, "codex")
    first = lead(team, "send", to="codex", body="一")["message_id"]
    last = lead(team, "send", to="codex", body="二")["message_id"]
    route = target(team)
    assert take_number(team, route, first, simulate=True) == first
    assert a("read_inbox", only=first)["messages"][0]["id"] == first
    a("ack_message", message_id=first)
    assert take_number(team, route, last, simulate=True) == last
    a.team = team = Team(team.store.path, team.settings)
    assert [d["state"] for d in team.state()["deliveries"]] == ["acked", "uncertain"]
    assert take_number(team, route, last, simulate=True) is None
    assert a.collect() == []
