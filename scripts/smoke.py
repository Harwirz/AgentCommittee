"""Exercise only the extracted portable, with a disposable Windows profile on a free port."""

import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from uuid import uuid4

import httpx

from committee import __version__, launcher
from committee.clients import desktop
from committee.clients.plugin_catalog import PLUGIN_VERSION
from committee.config import Settings
from scripts.release import ROOT

NAME = f"AgentCommittee-{__version__}"


def temporary_profile(folder):
    user = folder / "test-user"
    user.mkdir()
    win = Path(os.environ["SYSTEMROOT"])
    paths = [win, win / "System32"]
    codex = desktop.codex_program()
    if codex:
        paths.append(Path(codex).parent)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(
            (
                "CONDA",
                "_CONDA",
                "PYTHON",
                "CODEX",
                "CHATGPT",
                "OPENAI",
                "ANTIGRAVITY",
                "GOOGLE_",
                "GEMINI",
            )
        )
    }
    env.update(
        PATH=os.pathsep.join(map(str, paths)),
        COMMITTEE_NONINTERACTIVE="1",
        USERPROFILE=str(user),
        HOME=str(user),
        CODEX_HOME=str(user / ".codex"),
        LOCALAPPDATA=str(user / "Local"),
        APPDATA=str(user / "Roaming"),
    )
    (user / ".codex").mkdir()
    return user, env, codex


def check(archive, scratch):
    assert (
        archive.with_suffix(".zip.sha256").read_text().split()[0]
        == hashlib.sha256(archive.read_bytes()).hexdigest()
    )
    with zipfile.ZipFile(archive) as z:
        assert not z.testzip()
        for name in z.namelist():
            assert (scratch / name).resolve().is_relative_to(scratch.resolve())
            assert name.startswith(NAME + "/") and "/lab/output/" not in name
            assert Path(name).suffix.lower() not in {
                ".key",
                ".db",
                ".dpapi",
                ".sqlite3",
                ".log",
                ".env",
            }
        z.extractall(scratch)
    folder = scratch / NAME
    assert [item.name for item in folder.glob("*.cmd")] == ["AgentCommittee.cmd"]
    assert (folder / "tools/Stop.cmd").is_file()
    app = folder / "runtime/AgentCommittee.exe"
    user, env, cli = temporary_profile(scratch)
    local = user / "Local" / "AgentCommittee"
    data = local / "demo"
    cmd = str(Path(env["SYSTEMROOT"]) / "System32/cmd.exe")

    def run(*args, text="", cwd=folder):
        proc = subprocess.run(
            args, input=text.encode(), env=env, cwd=cwd, capture_output=True, timeout=90, check=False
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Process failed, status {proc.returncode}, {Path(args[0]).name}")
        assert b"acl_" not in proc.stdout + proc.stderr and b"acb_" not in proc.stdout + proc.stderr
        return proc.stdout.decode("utf8")

    assert "launcher-ready" in run(app, "--launcher-check")
    assert "登记" in run(app, "setup", text="0\n")
    if cli:
        assert "已登记" in run(cmd, "/d", "/c", r"tools\Connect.cmd", text="1\nY\n")
        plugin = user / ".gemini/config/plugins/committee"
        assert (plugin / "plugin.json").exists()
        cache = user / ".codex/plugins/cache/committee-local/agent-committee" / PLUGIN_VERSION
        assert (cache / ".mcp.json").exists()
        try:
            assert "插件已更新" in run(cmd, "/d", "/c", r"tools\Connect.cmd", text="5\nY\n")
            assert not (cache / "hooks/hooks.json").exists()
            user_config = user / ".codex/config.toml"
            lab_config = folder / "lab/.codex/config.toml"
            before = user_config.read_bytes(), lab_config.read_bytes()
            assert b"agent_message_board" not in before[1]
            assert "已更新" in run(cmd, "/d", "/c", r"tools\Connect.cmd", text="6\n\nY\n")
            assert b"acb_" in user_config.read_bytes() and b"acb_" not in lab_config.read_bytes()
            assert b"agent_message_board = true" in lab_config.read_bytes()
            assert "已更新" in run(cmd, "/d", "/c", r"tools\Connect.cmd", text="7\n\nY\n")
            assert before == (user_config.read_bytes(), lab_config.read_bytes())
            event_id = str(uuid4())
            incoming = json.dumps(
                dict(
                    hookEventName="PreInvocation",
                    invocationNum=0,
                    conversationId=event_id,
                    rootConversationId=event_id,
                    lastUserInput="PRIVATE_NOT_READ",
                )
            )

            def hint():
                result = run(cmd, "/d", "/c", r"scripts\notify.cmd", "hint", text=incoming, cwd=plugin)
                assert "PRIVATE_NOT_READ" not in result
                return json.loads(result)

            assert not hint()
            marker = data / ("hint-" + hashlib.sha256(event_id.encode()).hexdigest() + ".json")
            marker.write_text(json.dumps(dict(id="M-abcdef123456", expires=time.time() + 90)))
            assert "M-abcdef123456" in str(hint()) and not marker.exists()
            assert not hint()
        finally:
            assert "已撤销" in run(cmd, "/d", "/c", r"tools\Connect.cmd", text="3\n")
        assert not plugin.exists() and not (data / "client.cmd").exists()
        print("Verified two isolated registrations, hook and removal")
    else:
        print("Codex desktop unavailable, skipped isolated installer")
    output = run(app, "demo")
    assert output.count("4/5") == 2 and output.count("5/5") == 2 and "6 项已完成" in output
    print("Offline mean simulations passed in both orientations")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        options = Settings(port=sock.getsockname()[1])
    config = scratch / "isolated.json"
    config.write_text(options.model_dump_json(), encoding="utf8")
    for iteration in range(2):
        server = subprocess.Popen(
            [app, "serve", "--config", config],
            env=env,
            cwd=folder,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            with httpx.Client(base_url=options.origin, trust_env=False, timeout=4) as client:
                for _ in range(100):
                    assert server.poll() is None
                    try:
                        if (data / "leader.key").exists() and client.get("/").status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.2)
                else:
                    raise TimeoutError("Isolated service unavailable")
                assert "findLine" in client.get("/").text
                assert client.get("/assets/lines.js").is_success
                for asset in ("onboarding.js", "rules.js", "settings.js"):
                    assert client.get("/assets/" + asset).is_success
                assert client.get("/assets/timeline.js").status_code == 404
                assert client.get("/api/state").status_code == 401
                payload = {
                    "jsonrpc": "2.0",
                    "method": "tools/call",
                    "id": 1,
                    "params": {"name": "open_monitor", "arguments": {}},
                }
                reply = (
                    client.post(
                        "/mcp", headers={"Accept": "application/json, text/event-stream"}, json=payload
                    )
                    .raise_for_status()
                    .json()
                )
                assert reply["result"]["structuredContent"] == {"url": options.origin + "/#monitor"}
                listing = (
                    client.post(
                        "/mcp",
                        headers={"Accept": "application/json, text/event-stream"},
                        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                    )
                    .raise_for_status()
                    .json()
                )
                names = {tool["name"] for tool in listing["result"]["tools"]}
                assert "check_wake" in names and not {"codex_checkpoint", "set_turn_mode"} & names
                assert (
                    "get_rules" in names
                    and not {"publish_rules", "save_rules", "restore_rules"} & names
                )
                client.headers.update(
                    {
                        "Authorization": "Bearer " + launcher.key(data),
                        "X-Committee": "1",
                    }
                )

                def post(name, **params):
                    return (
                        client.post(
                            "/api/" + name,
                            json={"project_id": "demo", "request_id": uuid4().hex, **params},
                        )
                        .raise_for_status()
                        .json()
                    )

                if not iteration:
                    post("send", to="all", body="打包后验证")
                state = client.get("/api/state?line_id=auto").raise_for_status().json()
                assert len(state["messages"]) == 1 and len(state["deliveries"]) == 2
                path = "/api/lines/" + state["line"]["id"] + "/rules"
                doc = client.get(path).raise_for_status().json()
                assert doc["current"]["version"] == (2 if iteration else 1)
                assert state["messages"][0]["rules_version"] == 1
                if not iteration:
                    assert (
                        post(
                            "publish_rules",
                            line_id=state["line"]["id"],
                            version=state["line"]["version"],
                            base_version=1,
                            draft_hash=doc["draft_hash"],
                            markdown="# 打包后发布的准则",
                        )["published"]
                        == 2
                    )
                else:
                    assert doc["current"]["markdown"] == "# 打包后发布的准则"
                    assert doc["read_only"] == bool(cli)
                mid = state["messages"][0]["id"]
                closed = bool(iteration and cli)
                events = state["timeline"]
                assert [e["category"] for e in events] == ["message"] + (
                    ["receipt", "receipt"] if closed else []
                )
                assert all(e["ref"] == mid for e in events)
                assert all(e["state"] == "invalid" for e in events[1:])
                assert {d["recipient"] for d in state["deliveries"]} == {"codex", "antigravity"}
                assert all(
                    d["message_id"] == mid and d["state"] == ("invalid" if closed else "queued")
                    for d in state["deliveries"]
                )
                assert state["messages"][0]["body"] == "打包后验证"
                if iteration:
                    assert state["line"]["message_count"] == 1
                    if cli:
                        assert state["line"]["ended"] is not None
                    address = "/api/lines/" + state["line"]["id"] + "/export"
                    log = client.get(address).raise_for_status().json()
                    assert log["messages"] == state["messages"]
                    assert [item["version"] for item in log["rules_history"]] == [1, 2]
                    assert "link_requests" not in log
                if cli and not iteration:
                    # No mail is sent after binding. Test only an empty, temporary local profile.
                    target = str(uuid4())
                    person = state["members"][0]
                    post(
                        "link_native",
                        conversation_id=target,
                        auto=True,
                        **{k: person[k] for k in ("agent_id", "generation", "binding_id", "epoch")},
                    )
                    for _ in range(60):
                        check = client.get("/api/state").raise_for_status().json()
                        if check["members"][0]["native"]["route"] != "checking":
                            break
                        time.sleep(0.2)
                    assert check["members"][0]["native"]["route"] == "not_local"
                    assert not check["wake_channels"]["codex"] and target not in str(check)
                    assert check["deliveries"] == state["deliveries"]
                    bound = check["members"][0]
                    assert bound["native"]["turn_mode"] == "direct"
                    assert (
                        post(
                            "set_turn_mode",
                            line_id=check["line"]["id"],
                            mode="queue",
                            expected_mode="direct",
                            **{k: bound[k] for k in ("agent_id", "generation", "binding_id", "epoch")},
                        )["turn_mode"]
                        == "queue"
                    )
                    post("unbind", agent_id="codex")
                    print("Verified packaged Codex metadata check without dispatch")
                assert post("stop", service_id=state["service_id"])["stopping"]
            assert server.wait(timeout=15) == 0
        finally:
            if server.poll() is None:
                server.terminate()
                server.wait(timeout=15)
    print("Verified packaged service, MCP open_monitor, rule versions, export and clean stops")


if __name__ == "__main__":
    if (
        sys.platform != "win32"
        or Path(sys.prefix).name.lower() != "quantum"
        or Path(os.environ.get("CONDA_PREFIX", "")) != Path(sys.prefix)
    ):
        raise RuntimeError("请先激活 Windows Conda Quantum")
    artifacts = ROOT / "artifacts"
    artifacts.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="便携 smoke ", dir=artifacts) as tmp:
        check(ROOT / "dist" / (NAME + "-portable-win-x64.zip"), Path(tmp))
