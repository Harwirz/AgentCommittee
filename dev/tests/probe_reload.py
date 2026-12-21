"""Measure board subscriptions using a local synthetic provider and temporary Codex profiles."""

import json
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

from committee.clients import board_setup, codex_board
from dev.tests import probe_codex as probe
from dev.tests.support import serve


def measure(address_ready):
    with tempfile.TemporaryDirectory(prefix="committee-reload-") as name:
        root = Path(name).resolve()
        with probe.fixed_model() as model, serve(root / "synthetic.db") as (team, leader):
            work, env = probe.isolated_profile(root, team, leader, model)
            project = work / ".codex/config.toml"
            user = root / "codex/config.toml"
            enabled = project.read_bytes(), user.read_bytes()
            project.write_bytes(board_setup._project(enabled[0], False))
            if not address_ready:
                user.write_bytes(enabled[1].split(board_setup.START)[0])
            attempts = []
            attach = codex_board.attach

            def watch(lines, target):
                attempts.append(target)
                return attach(lines, target)

            results = {}
            original = None

            def scenario(request, wait):
                nonlocal original

                def start():
                    new = request(
                        "thread/start",
                        cwd=str(work),
                        modelProvider="local_test",
                        model="synthetic",
                        ephemeral=False,
                    )
                    assert new["modelProvider"] == "local_test"
                    return new["thread"]["id"]

                def resume():
                    new = request(
                        "thread/resume",
                        threadId=original,
                        cwd=str(work),
                        modelProvider="local_test",
                        model="synthetic",
                    )
                    assert new["thread"]["id"] == original and new["modelProvider"] == "local_test"

                def turn(tid, step):
                    model.calls.clear()
                    before = attempts.count(tid)
                    model.release = threading.Event()
                    turn_id = request(
                        "turn/start",
                        threadId=tid,
                        effort="persistent",
                        input=[{"type": "text", "text": "isolated readiness check"}],
                    )["turn"]["id"]
                    until = time.monotonic() + 12
                    while not model.calls and time.monotonic() < until:
                        time.sleep(0.025)
                    assert model.calls
                    if step == "same_turn":
                        time.sleep(0.4)
                        results["before"] = attempts.count(tid) > before
                        user.write_bytes(enabled[1])
                        project.write_bytes(enabled[0])
                        time.sleep(2)
                    else:
                        time.sleep(0.8)
                    results[step] = attempts.count(tid) > before
                    model.release.set()
                    done = wait(lambda m: m.get("method") == "turn/completed")["params"]["turn"]
                    assert done["id"] == turn_id and done["status"] == "completed"

                if original is None:
                    original = start()
                    turn(original, "same_turn")
                    turn(original, "next_turn")
                    request("config/mcpServer/reload")
                    turn(original, "reload_mcp")
                    resume()
                    turn(original, "resume")
                    turn(start(), "new_thread")
                    request("thread/unsubscribe", threadId=original)
                    time.sleep(3)
                    results["unloaded_after_3s"] = original not in request("thread/loaded/list")["data"]
                    resume()
                    turn(original, "unsubscribe_resume")
                else:
                    resume()
                    turn(original, "reopen_process")

            with patch.object(probe, "ROUNDS", 0), patch.object(codex_board, "attach", watch):
                probe.run_probe(work, env, team, leader, model, scenario)
                probe.run_probe(work, env, team, leader, model, scenario)
            print(json.dumps({"address_ready": address_ready, **results}))
            assert not results["before"] and results["new_thread"] and results["reopen_process"]
            assert not team.state()["messages"] and not team.receivers


if __name__ == "__main__":
    for registered in [False, True]:
        measure(registered)
