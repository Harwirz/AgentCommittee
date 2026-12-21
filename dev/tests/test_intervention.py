import re

import pytest

from committee import trial
from committee.errors import Rejected
from dev.exercises.simulation import request
from dev.tests.support import serve


def test_directed_intervention_is_repeatable_and_changes_only_the_result(tmp_path):
    path = tmp_path / "trial.sqlite3"
    tickets = {}
    with serve(path) as (team, client):
        with pytest.raises(Rejected, match="已完成"):
            trial.prepare(client)
        for name in ("codex", "antigravity"):
            sample = team.admin("probe", request(team, agent_id=name))
            with team.store.transaction() as db:
                # A fresh pairing with a separate request is tested elsewhere.
                assert (
                    db.execute("SELECT count(*) FROM probes WHERE agent_id=?", (name,)).fetchone()[0]
                    == 1
                )
            code = re.search("acp_[0-9a-f]{32}", sample["prompt"])[0]
            ticket = team.call("pair", request(team, code=code))["next_ticket"]
            for action, params in [
                ("send_message", dict(to="leader", body="M0-TX-" + sample["tx"])),
                ("read_inbox", dict(only=sample["message_id"])),
                ("ack_message", dict(message_id=sample["message_id"])),
                ("reply", dict(reply_to=sample["message_id"], body="M0-ACK-" + sample["rx"])),
            ]:
                ticket = team.call(action, request(team, ticket=ticket, **params))["next_ticket"]
            tickets[name] = ticket
        prompt = trial.prepare(client)
        assert trial.prepare(client) == prompt
        assert len(team.state()["messages"]) == 8
        first = team.service_id
        assert all(secret not in prompt for secret in tickets.values())
    with serve(path) as (team, client):
        assert first != team.service_id
        assert trial.prepare(client) == prompt
        for index, member in enumerate(team.state()["members"]):
            name = member["agent_id"]
            record = trial.latest(team.state(), member)
            other = trial.latest(team.state(), team.state()["members"][1 - index])
            assert record["state"] == "queued" and record["result"] is None
            assert record["number"] not in prompt
            ticket = tickets[name]
            own = team.call("read_inbox", request(team, ticket=ticket, only=record["id"]))
            message = own["messages"][0]
            assert record["number"] in message["body"] and other["number"] not in message["body"]
            confirm = team.call(
                "ack_message", request(team, ticket=own["next_ticket"], message_id=record["id"])
            )
            actual = record["input"] + 7 - index
            team.call(
                "reply",
                request(
                    team,
                    ticket=confirm["next_ticket"],
                    reply_to=record["id"],
                    body="M0-RESULT-" + record["number"] + "=" + str(actual),
                ),
            )
            assert trial.latest(team.state(), member)["result"] == actual
        assert trial.prepare(client) == prompt
        assert len(team.state()["messages"]) == 10
