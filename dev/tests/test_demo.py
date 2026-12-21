import json

from dev.exercises.demo import build


def test_mean_scenario_in_both_directions(tmp_path):
    team, report = build(tmp_path)
    assert [(row["assignee"], row["reviewer"]) for row in report] == [
        ("codex", "antigravity"),
        ("antigravity", "codex"),
    ]
    state = team.state()
    reviews = {m["id"] for m in state["messages"] if m["kind"] == "review"}
    assert reviews
    assert all(d["state"] == "acked" for d in state["deliveries"] if d["message_id"] in reviews)
    assert len(state["tasks"]) == 6
    assert len(state["results"]) == 8
    assert len([r for r in state["reviews"] if r["verdict"] == "return"]) == 2
    for row in report:
        assert row["state"] == "completed" and row["version"] == 2
        folder = tmp_path / (row["assignee"] + "-writes")
        before, after, second = [
            json.loads((folder / (step + ".json")).read_text(encoding="utf-8"))
            for step in ("before", "after", "review")
        ]
        assert before["passed"] == 4 and before["checks"][-1]["actual"] == "ZeroDivisionError"
        assert (
            after == second and after["passed"] == 5 and after["checks"][-1]["actual"] == "ValueError"
        )
    for result in state["results"]:
        for ref in result["artifacts"]:
            assert (tmp_path / ref).is_file()
