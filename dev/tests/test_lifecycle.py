"""Run only locally created disposable services. Never use the user's project or keys."""

import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager

import pytest

from committee import launcher
from committee.config import Settings
from committee.core import TOOLS
from dev.tests.support import fields


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def running(settings, folder):
    config = folder / "local.json"
    config.write_text(settings.model_dump_json(), encoding="utf-8")
    process = subprocess.Popen(
        [sys.executable, "-m", "committee", "serve", "--config", str(config)],
        env={**os.environ, "PYTHONUTF8": "1"},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        for _ in range(200):
            if process.poll() is not None:
                raise RuntimeError("test service did not start")
            try:
                with socket.create_connection(("127.0.0.1", settings.port), timeout=0.1):
                    break
            except OSError:
                pass
            time.sleep(0.05)
        else:
            raise TimeoutError("test service did not become ready")
        with launcher.admin_client(settings) as client:
            yield client
        assert process.wait(timeout=10) == 0
    finally:
        if process.poll() is None:
            process.terminate()
        process.communicate(timeout=10)


def test_lifecycle_is_leader_only_and_bound_to_instance(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    settings = Settings(port=free_port())
    assert "stop" not in TOOLS
    with running(settings, tmp_path) as client:
        sid = client.get("/api/state").json()["service_id"]
        payload = fields(service_id=sid)
        assert client.post("/api/stop", headers={"Authorization": ""}, json=payload).status_code == 401
        assert client.post("/api/stop", json=dict(payload, project_id="other")).status_code == 403
        assert client.post("/api/stop", json=dict(payload, extra=True)).status_code == 422
        assert client.post("/api/hold", json=fields(agent_id="codex", epoch=0)).is_success
        assert client.post("/api/send", json=fields(to="codex", body="重启后保留")).is_success
        # Even with another port, a second process must never run recovery on a live DB.
        with (
            pytest.raises(RuntimeError, match="独占"),
            launcher.instance_lock(launcher.data_dir(settings)),
        ):
            pytest.fail("lock was not exclusive")
        monkeypatch.setattr("builtins.input", lambda _: "n")
        launcher.stop_service(settings)
        assert client.get("/api/state").json()["service_id"] == sid
        monkeypatch.setattr("builtins.input", lambda _: "Y")
        launcher.stop_service(settings)
    with running(settings, tmp_path) as client:
        assert client.post("/api/stop", json=payload).status_code == 409
        restored = client.get("/api/state").json()
        assert restored["service_id"] != sid
        assert restored["members"][0]["control"] == "held"
        assert restored["members"][0]["counts"]["queued"] == 1
        assert restored["messages"][0]["body"] == "重启后保留"
        launcher.stop_service(settings)
    output = capsys.readouterr().out
    assert "已取消" in output and output.count("正在停止") == 2
    assert "acl_" not in output and "重启后保留" not in output
