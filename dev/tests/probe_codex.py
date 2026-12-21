"""Optional local compatibility probe: python -m dev.tests.probe_codex.

Runs an installed Windows Store Codex against a fixed loopback model, a new
temporary profile and a test service. Accepts no conversation, URL or API key.
Only the synthetic read/ack operations below can receive a test tool grant.
COMMITTEE_PROBE_WORKING=1 holds the first inference open during delivery.
COMMITTEE_PROBE_LATE=1 binds the thread after its first subscription.
COMMITTEE_PROBE_PLUGIN=1 registers a temporary plugin instead of a project MCP.
"""

import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4

from committee import wake
from committee.clients import board_setup, desktop
from committee.clients.plugin_catalog import Catalog
from committee.storage.layout import RULES
from dev.exercises.simulation import lead
from dev.tests.support import fields, serve
from dev.tests.test_native import call, link

DELAY = 90000
ROUNDS = 3


def operation(index, mid):
    return ("read_inbox", {"only": mid}) if index == 1 else ("ack_message", {"message_id": mid})


class LocalModel(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"data":[],"models":[]}')

    def do_POST(self):
        model = self.server
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        index = len(model.calls)
        model.calls.append((time.monotonic(), str(request["input"])))
        if hasattr(model, "release"):
            model.release.wait(10)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()

        def event(kind, **body):
            data = json.dumps({"type": kind, **body})
            self.wfile.write(f"event: {kind}\ndata: {data}\n\n".encode())
            self.wfile.flush()

        ref = str(index)
        response = dict(id="resp_" + ref, object="response", model="synthetic")
        event("response.created", response={**response, "status": "in_progress", "output": []})
        if index == 3 * ROUNDS:
            item = dict(
                type="message",
                id="msg_" + ref,
                role="assistant",
                content=[{"type": "output_text", "text": "ok", "annotations": []}],
                status="completed",
            )
        else:
            phase = index % 3
            namespace, name, args = "clock", "sleep", {"duration_ms": DELAY}
            if index == 0 and getattr(model, "working", False):
                name, args = "curr_time", {}
            if phase:
                assert model.number in model.calls[-1][1]
                name, part = operation(phase, model.number)
                namespace = "mcp__agentcommittee"
                args = fields(**part)
                model.expected[phase] = args
            item = dict(
                type="function_call",
                namespace=namespace,
                name=name,
                arguments=json.dumps(args),
                call_id="call_" + ref,
                id="fc_" + ref,
                status="completed",
            )
        event("response.output_item.done", output_index=0, item=item)
        event("response.completed", response={**response, "status": "completed", "output": [item]})
        self.close_connection = True


@contextmanager
def fixed_model():
    with ThreadingHTTPServer(("127.0.0.1", 0), LocalModel) as server:
        server.calls = []
        server.number = None
        server.expected = {}
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(3)


def isolated_profile(root, team, leader, model):
    work, home, data = root / "lab", root / "codex", root / "data"
    for path in (work / ".codex", work / ".git", home, data):
        path.mkdir(parents=True)
    assert team.settings.port not in (8765, 8766) and team.settings.origin.startswith(
        "http://127.0.0.1:"
    )
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "WINDIR",
            "SYSTEMROOT",
            "SYSTEMDRIVE",
            "COMSPEC",
            "PATH",
            "PATHEXT",
            "TEMP",
            "TMP",
            "PROCESSOR_ARCHITECTURE",
            "NUMBER_OF_PROCESSORS",
            "USERNAME",
            "PROGRAMFILES",
            "PROGRAMDATA",
        }
    }
    env.update(
        CODEX_HOME=str(home),
        HOME=str(root),
        USERPROFILE=str(root),
        LOCALAPPDATA=str(root),
        APPDATA=str(root),
        NO_PROXY="127.0.0.1,localhost",
        HTTP_PROXY="http://127.0.0.1:1",
        HTTPS_PROXY="http://127.0.0.1:1",
    )
    (home / "config.toml").write_text(
        f"""model_provider = "local_test"
model = "synthetic"
sandbox_mode = "read-only"
[model_providers.local_test]
name = "Synthetic loopback model"
base_url = "http://127.0.0.1:{model.server_port}/v1"
wire_api = "responses"
requires_openai_auth = false
request_max_retries = 0
stream_max_retries = 0
[analytics]
enabled = false
[projects.{json.dumps(str(work))}]
trust_level = "trusted"
""",
        encoding="utf-8",
    )
    if team.library and os.environ.get("COMMITTEE_PROBE_PLUGIN") == "1":
        # Only the loopback port in a disposable copy changes. There is no
        # project fallback that could hide a missing or broken plugin.
        source = Path(__file__).resolve().parents[2] / "plugins"
        copy = root / "plugins"
        shutil.copytree(source / "codex", copy / "codex")
        shutil.copytree(source / ".agents", copy / ".agents")
        manifest = copy / "codex/.mcp.json"
        config = json.loads(manifest.read_bytes())
        config["mcpServers"]["agentcommittee"]["url"] = team.settings.origin + "/mcp"
        manifest.write_text(json.dumps(config), encoding="utf8")
        program = client_program()
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(desktop, "codex_program", lambda: program),
        ):
            catalog = Catalog(root)
            catalog.add()
            assert catalog.verified_cache()
        print("Registered temporary catalog, no project MCP.")
    else:
        (work / ".codex/config.toml").write_text(
            f'[mcp_servers.agentcommittee]\nurl="{team.settings.origin}/mcp"\n', encoding="utf-8"
        )
    if team.library:
        data = team.library.layout.legacy
    else:
        (data / "leader.key").write_text(leader.headers["Authorization"].split()[1], encoding="ascii")
    with (
        patch.dict(os.environ, {"CODEX_HOME": str(home)}),
        patch.object(board_setup, "Settings", lambda: team.settings),
    ):
        board_setup.configure(data, work, True)
    return work, env


def publish(leader, lid, marker):
    state = leader.get("/api/state").raise_for_status().json()
    doc = leader.get(f"/api/lines/{lid}/rules").raise_for_status().json()
    result = (
        leader.post(
            "/api/publish_rules",
            json=fields(
                line_id=lid,
                version=state["line"]["version"],
                base_version=doc["current"]["version"],
                draft_hash=doc["draft_hash"],
                markdown=f"# Synthetic test\n\n{marker}",
            ),
        )
        .raise_for_status()
        .json()
    )
    assert result["published"] == doc["current"]["version"] + 1


def until(check):
    limit = time.monotonic() + 7
    while not check():
        if time.monotonic() >= limit:
            raise TimeoutError("Missing test signal during inference")
        time.sleep(0.02)


def exchange(proc, work, team, leader, model, scenario=None):
    inbox = queue.Queue()

    def reader():
        for line in proc.stdout:
            inbox.put(json.loads(line))

    threading.Thread(target=reader, daemon=True).start()

    def write(**payload):
        proc.stdin.write(json.dumps(payload).encode() + b"\n")
        proc.stdin.flush()

    def request(method, **params):
        seq = uuid4().hex
        write(method=method, id=seq, params=params)
        return wait(lambda m: m.get("id") == seq)["result"]

    def wait(check):
        until = time.monotonic() + 20
        while time.monotonic() < until:
            item = inbox.get(timeout=max(0.01, until - time.monotonic()))
            if "error" in item:
                raise RuntimeError("Codex rejected the synthetic test request")
            if "method" in item and "id" in item:
                assert item["method"] == "mcpServer/elicitation/request"
                p = item["params"]
                assert model.number and p["threadId"] == target and p["turnId"] == turn
                assert p["serverName"] == "agentcommittee"
                meta = p["_meta"]
                assert meta["codex_approval_kind"] == "mcp_tool_call"
                phase = (len(model.calls) - 1) % 3
                assert phase in (1, 2) and (model.number, phase) not in granted
                name, extra = operation(phase, model.number)
                args = meta["tool_params"]
                assert meta["tool_name"] == name and args == expected[phase]
                assert all(args[k] == v for k, v in extra.items())
                granted.add((model.number, phase))
                write(id=item["id"], result={"action": "accept", "content": {}})
            if item.get("method") == "turn/started":
                starts.append(item["params"]["turn"]["id"])
            if check(item):
                return item
        raise TimeoutError("The test thread did not progress")

    starts, granted = [], set()
    expected = model.expected
    request(
        "initialize",
        clientInfo={"name": "committee_local_probe", "version": "1.0"},
        capabilities={"experimentalApi": True},
    )
    write(method="initialized", params={})
    if scenario is not None:
        return scenario(request, wait)
    new = request(
        "thread/start", cwd=str(work), modelProvider="local_test", model="synthetic", ephemeral=False
    )
    assert new["modelProvider"] == "local_test"
    target = new["thread"]["id"]
    UUID(target)
    late = os.environ.get("COMMITTEE_PROBE_LATE") == "1"
    if not late:
        link(team, "codex", address=target)
    sender = link(team, "antigravity", auto=False)
    lead(team, "set_approval_mode", mode="manual", expected_revision=0)
    lid = leader.get("/api/state").raise_for_status().json()["line"]["id"]
    model.working = os.environ.get("COMMITTEE_PROBE_WORKING") == "1"
    if model.working:
        model.release = threading.Event()
    publish(leader, lid, "TEST-ORIGINAL-POLICY")
    turn = request(
        "turn/start",
        threadId=target,
        effort="persistent",
        input=[{"type": "text", "text": "Synthetic clock test"}],
    )["turn"]["id"]
    released = []
    for cycle in range(ROUNDS):
        working = model.working and cycle == 0
        if working:
            until(lambda: model.calls and (late or team.receivers))
        else:
            sleeping = wait(
                lambda m: m.get("method") == "item/started" and m["params"]["item"]["type"] == "sleep"
            )
            assert sleeping["params"]["item"]["durationMs"] == DELAY
        if late and cycle == 0:
            from dev.tests.test_native import member_info

            assert not team.receivers
            leader.post(
                "/api/link_native",
                json=fields(
                    line_id=lid, conversation_id=target, auto=True, **member_info(team, "codex")
                ),
            ).raise_for_status()
        assert any(m["native"].get("turn_active") for m in team.state()["members"] if m["native"])
        if cycle == 1:
            publish(leader, lid, "TEST-UPDATED-POLICY")
            (model.line_dir / RULES).write_text("# TEST-UNPUBLISHED-DRAFT", encoding="utf8")
        assert call(team, sender, "get_rules")["rules"]["version"] == (3 if cycle else 2)
        mid = call(team, sender, "send_message", to="codex", body=f"synthetic-body-{cycle}")[
            "message_id"
        ]
        model.number = mid
        time.sleep(0.4)
        assert len(model.calls) == 3 * cycle + 1 and len(team.state()["deliveries"]) == cycle
        released.append(time.monotonic())
        leader.post(
            "/api/decide_message", json=fields(line_id=lid, message_id=mid, approve=True)
        ).raise_for_status()
        assert not wake.reserve(team, "codex")
        if working:
            until(lambda: team.state()["deliveries"][0]["wake_status"] == "pushed")
            assert len(model.calls) == 1
            model.release.set()
    done = wait(lambda m: m.get("method") == "turn/completed")["params"]["turn"]
    assert done["id"] == turn and done["status"] == "completed" and starts == [turn]
    assert not request("thread/queue/list", threadId=target)["data"]
    deliveries = team.state()["deliveries"]
    assert len(deliveries) == ROUNDS and len(model.calls) == 3 * ROUNDS + 1
    for i, row in enumerate(deliveries):
        assert row["state"] == "acked" and row["wake_status"] == "pushed"
        at, text = model.calls[3 * i + 1]
        assert row["message_id"] in text and f"synthetic-body-{i}" not in text
        assert f"synthetic-body-{i}" in model.calls[3 * i + 2][1]
        marker = "TEST-UPDATED-POLICY" if i else "TEST-ORIGINAL-POLICY"
        assert marker in model.calls[3 * i + 2][1]
        if i:
            assert row["notified_at"] - deliveries[i - 1]["notified_at"] >= team.settings.wake_gap
        print(
            f"{i + 1}  release to notice {at - released[i]:.3f}s, push to ack {row['acked_at'] - row['notified_at']:.3f}s"
        )
    assert not any("TEST-UNPUBLISHED-DRAFT" in text for _, text in model.calls)
    summary = leader.get("/api/state").raise_for_status().json()["rules"]
    assert summary["received"]["codex"]["version"] == summary["version"] == 3
    print("Verified one turn, no queue entries, two policy versions, no draft.")
    print("First delivery:", "working" if model.working else "sleeping", "late binding:", late)


def client_program():
    if (
        not __debug__
        or sys.platform != "win32"
        or Path(os.environ.get("CONDA_PREFIX", "")).name.lower() != "quantum"
    ):
        raise RuntimeError("Use normal Python in the Windows Quantum environment")
    cmd = desktop.codex_program()
    if not cmd or not desktop.is_codex(Path(cmd)):
        raise RuntimeError("The Windows Store Codex client is required")
    return cmd


def run_probe(work, env, team, leader, model, scenario=None):
    cmd = client_program()
    with subprocess.Popen(
        [cmd, "app-server", "--stdio"],
        env=env,
        cwd=work,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    ) as proc:
        try:
            return exchange(proc, work, team, leader, model, scenario)
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.terminate()


def main():
    with tempfile.TemporaryDirectory(prefix="committee-native-test-") as name:
        root = Path(name).resolve()
        driver = SimpleNamespace(tick=lambda: None, close=lambda: None, channels=dict)
        with (
            fixed_model() as model,
            serve(root / "synthetic.db", driver=driver, managed=True) as (primary, leader),
        ):
            work, env = isolated_profile(root, primary, leader, model)
            lid = (
                leader.post("/api/create_line", json=fields(name="Synthetic"))
                .raise_for_status()
                .json()["line_id"]
            )
            (team,) = driver.teams()
            model.line_dir = primary.library.layout.line_dir(lid)
            run_probe(work, env, team, leader, model)


if __name__ == "__main__":
    main()
