import pytest

from committee.config import Member, Settings
from committee.core import Team
from committee.errors import Rejected
from dev.exercises.simulation import SimulatedMember, lead
from dev.tests.support import new_id


def original():
    return Settings(
        members=[
            Member(agent_id="astra", adapter="codex"),
            Member(agent_id="carbon", adapter="antigravity"),
        ]
    )


def test_switch_default_aliases_preserves_history_routes_and_locks(tmp_path):
    path = tmp_path / "test.db"
    team = Team(path, original())
    left, right = [SimulatedMember(team, m.agent_id) for m in team.settings.members]
    nonce = new_id()
    text = "astra and carbon are historical text"
    first = left("send_message", request_id=nonce, to="carbon", body=text)
    assert right.collect()[0]["body"] == text
    right("hold_self")
    lead(team, "send", to="carbon", body="积压")
    before = team.state()
    service = Team(path, Settings())
    after = service.state()
    assert [m["agent_id"] for m in after["members"]] == ["codex", "antigravity"]
    assert all(m["target_model"] is None and m["actual_model"] == "未核实" for m in after["members"])
    for key in ("binding_id", "generation", "control", "epoch", "counts"):
        assert [m[key] for m in after["members"]] == [m[key] for m in before["members"]]
    assert after["messages"][0]["body"] == text
    assert after["messages"][0]["sender"] == "codex"
    assert after["messages"][0]["id"] == first["message_id"]
    assert {m["recipient"] for m in after["deliveries"]} == {"antigravity"}
    left.team = right.team = service
    assert left("send_message", request_id=nonce, to="carbon", body=text) == first
    with pytest.raises(Rejected):
        left("send_message", request_id=nonce, to="antigravity", body=text)
    with pytest.raises(Rejected):
        left("send_message", to="carbon", body=text)
    with service.store.transaction() as db:
        assert not db.execute("pragma foreign_key_check").fetchall()
        assert db.execute("select actor from controls").fetchone()[0] == "antigravity"
        assert (
            db.execute("select holder from members where id='antigravity'").fetchone()[0]
            == "antigravity"
        )
    lead(service, "resume", agent_id="antigravity", epoch=1, choice="continue")
    assert right("sync")["agent_id"] == "antigravity"
    assert right.collect()[0]["body"] == "积压"
    assert Team(path, Settings()).state()["revision"] == service.state()["revision"]


def test_custom_routes_remain_untouched(tmp_path):
    path = tmp_path / "custom.db"
    options = original()
    options.members[0].agent_id = "custom"
    Team(path, options)
    with pytest.raises(Rejected):
        Team(path, Settings())
    assert [m["agent_id"] for m in Team(path, options).state()["members"]] == ["custom", "carbon"]
