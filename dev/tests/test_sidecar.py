"""An isolated official-interface substitute only; never invoke the user's app."""

import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from committee.clients import sidecar
from committee.config import Settings
from committee.core import Team
from committee.errors import Rejected
from committee.notification import claim_permit
from dev.exercises.simulation import lead
from dev.tests.support import Mock, serve


def make(team):
    letter = lead(team, "send", to="antigravity", body="this must stay in the inbox")
    return sidecar.prepare(
        team.state(), "antigravity", str(uuid4()), letter["message_id"], team._secret
    )


def test_handoff_contains_only_the_number_and_needs_ack(tmp_path, monkeypatch):
    with serve(tmp_path / "wake.db") as (team, client):
        peer = Mock(team, "antigravity")
        packet = make(team)
        number = packet["permit"]["message_id"]
        sent = []

        def fake(args, **options):
            assert not options["shell"] and options["stdout"] == subprocess.DEVNULL
            sent.append(args)
            return SimpleNamespace(returncode=0)

        monkeypatch.setattr(sidecar.subprocess, "run", fake)
        with httpx.Client(base_url=team.settings.origin, trust_env=False) as notify:
            authorization = {"Authorization": "Bearer " + packet["proof"], "X-Committee": "1"}
            assert notify.get("/api/state", headers=authorization).status_code == 401
            assert client.post("/sidecar/claim", json=packet["permit"]).status_code == 403
            altered = {**packet["permit"], "position": 100}
            response = notify.post("/sidecar/claim", headers=authorization, json=altered)
            assert response.status_code == 403 and "acw_" not in response.text
            with pytest.raises(Rejected, match="目标"):
                sidecar.deliver(notify, {**packet, "conversation": str(uuid4())}, "test")
            sidecar.deliver(notify, packet, "test")
            with pytest.raises(httpx.HTTPStatusError):
                sidecar.deliver(notify, packet, "test")
        assert sent == [["test", "send-message", packet["conversation"], number]]
        row = team.state()["deliveries"][0]
        assert row["state"] == "delivering" and not row["acked_at"]
        assert [m["id"] for m in peer.collect()] == [number]
        assert team.state()["deliveries"][0]["state"] == "acked"
        with pytest.raises(Rejected, match="凭证"):
            peer("send_message", to="leader", body=packet["proof"])
        raw = team.store.path.read_bytes()
        assert all(
            x.encode() not in raw and x not in str(team.state())
            for x in (packet["conversation"], packet["proof"])
        )
        assert packet["permit"]["target_digest"].encode() in raw


@pytest.mark.parametrize(
    "condition",
    ["held", "rebound", "busy", "active", "paused", "renewed", "restarted", "expired", "codex"],
)
def test_invalidated_wake_never_claims_a_message(group, condition):
    team, a, b = group
    packet = make(team)
    if condition == "held":
        lead(team, "hold", agent_id="antigravity", epoch=0)
    elif condition == "rebound":
        b.pair()
    elif condition == "busy":
        b("set_busy", busy=True)
    elif condition == "active":
        team.clock = lambda: packet["permit"]["last_seen"] + 1
        b("sync")
    elif condition == "paused":
        lead(team, "pause", paused=True)
    elif condition == "renewed":
        lead(
            team,
            "issue_entry",
            **{k: packet["permit"][k] for k in ("agent_id", "binding_id", "generation", "epoch")},
        )
    elif condition == "restarted":
        team.service_id = "different"
    elif condition == "expired":
        team.clock = lambda: packet["permit"]["expires"] + 10
    else:
        item = lead(team, "send", to="codex", body="Codex")
        with pytest.raises(Rejected):
            sidecar.prepare(team.state(), "codex", str(uuid4()), item["message_id"], team._secret)
        return
    with pytest.raises(Rejected):
        claim_permit(team, packet["permit"], packet["proof"])
    assert team.state()["deliveries"][0]["state"] == "queued"


def test_agentapi_failure_cannot_be_automatically_retried(tmp_path, monkeypatch):
    clock = [1000.0]
    with serve(tmp_path / "uncertain.db", clock=lambda: clock[0]) as (team, client):
        Mock(team, "antigravity")
        packet = make(team)
        calls = []

        def missing(args, **kwargs):
            calls.append(args)
            return SimpleNamespace(returncode=1)

        monkeypatch.setattr(sidecar.subprocess, "run", missing)
        with pytest.raises(Rejected, match="未知"):
            sidecar.deliver(client, packet, "test")
        assert team.state()["deliveries"][0]["state"] == "delivering"
        lead(team, "hold", agent_id="antigravity", epoch=0)
        assert team.state()["deliveries"][0]["state"] == "uncertain"
        lead(
            team,
            "resolve_delivery",
            agent_id="antigravity",
            message_id=packet["permit"]["message_id"],
            choice="requeue",
        )
        lead(team, "resume", agent_id="antigravity", epoch=1, choice="continue")
        with pytest.raises(httpx.HTTPStatusError):
            sidecar.deliver(client, packet, "test")
        assert len(calls) == 1


def test_old_number_grant_does_not_survive_a_manual_requeue(tmp_path):
    now = 1000.0
    team = Team(tmp_path / "requeue.db", Settings(receipt_seconds=10), clock=lambda: now)
    Mock(team, "antigravity")
    packet = make(team)
    permit, proof = packet["permit"], packet["proof"]
    number = permit["message_id"]
    assert claim_permit(team, permit, proof) == number
    now += 11
    team.maintain()
    assert team.state()["deliveries"][0]["state"] == "uncertain"
    lead(team, "resolve_delivery", agent_id="antigravity", message_id=number, choice="requeue")
    item = team.state()["deliveries"][0]
    assert item["position"] > permit["position"] and permit["expires"] > now
    assert claim_permit(team, permit, proof) is None
    assert team.state()["deliveries"][0]["state"] == "queued"
    fresh = sidecar.prepare(team.state(), "antigravity", packet["conversation"], number, team._secret)
    assert claim_permit(team, fresh["permit"], fresh["proof"]) == number


def test_concurrent_sidecar_claims_authorize_only_one_send(group):
    team, _, _ = group
    packet = make(team)
    number = packet["permit"]["message_id"]

    def claim(_):
        try:
            return claim_permit(team, packet["permit"], packet["proof"])
        except Rejected as error:
            assert error.code == "receipt"
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(claim, range(12)))
    assert results.count(number) == 1 and results.count(None) == 11
    assert team.state()["deliveries"][0]["state"] == "delivering"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows account protection")
def test_encrypted_windows_handoff_uses_no_admin_token_in_sidecar(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("ANTIGRAVITY_EXECUTABLE_DATA_DIR", str(tmp_path))
    with serve(tmp_path / "arm.db") as (team, leader):
        Mock(team, "antigravity")
        team._secret = leader.headers["Authorization"].split()[1].encode()
        letter = lead(team, "send", to="antigravity", body="private fixture")
        config = team.settings
        sidecar.data_dir(config).mkdir(parents=True)
        (sidecar.data_dir(config) / "leader.key").write_bytes(team._secret)
        target = str(uuid4())
        monkeypatch.setattr(sidecar, "getpass", lambda _: target)
        monkeypatch.setattr("builtins.input", lambda _: "Y")
        sidecar.arm(config, "antigravity")
        path = sidecar.slot(config)
        assert path.is_file()
        assert all(
            x not in path.read_bytes()
            for x in [team._secret, b"acw_", target.encode(), letter["message_id"].encode()]
        )
        with pytest.raises(RuntimeError, match="覆盖"):
            sidecar.arm(config, "antigravity")
        monkeypatch.setattr(
            "committee.launcher.key", lambda *_: pytest.fail("sidecar must not load admin key")
        )
        monkeypatch.setattr(
            sidecar, "storage_key", lambda *_: pytest.fail("sidecar must not load the binding key")
        )
        monkeypatch.setattr(
            sidecar.shutil, "which", lambda _: os.path.join(str(tmp_path), "fixture.exe")
        )
        calls = []

        def fake(args, **options):
            calls.append(args)
            return SimpleNamespace(returncode=0)

        monkeypatch.setattr(sidecar.subprocess, "run", fake)
        sidecar.consume(config)
        assert calls[0][1:] == ["send-message", target, letter["message_id"]] and not path.exists()
        path.write_bytes(b"not a DPAPI message")
        with pytest.raises(RuntimeError, match="无法解密"):
            sidecar.consume(config)
        assert not path.exists() and len(calls) == 1


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI and command bridge")
def test_sidecar_child_process_needs_no_leader_key(tmp_path, monkeypatch):
    """No vendor program, production data, desktop settings or user clipboard."""
    isolated = tmp_path / "独立 通知"
    isolated.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(isolated))
    with serve(isolated / "team.db") as (team, leader):
        peer = Mock(team, "antigravity")
        team._secret = leader.headers["Authorization"].split()[1].encode()
        config = team.settings
        assert config.port not in (8765, 8766)
        project = isolated / "settings.json"
        project.write_text(config.model_dump_json(), encoding="utf-8")
        folder = sidecar.data_dir(config)
        folder.mkdir(parents=True)
        marker = folder / "leader.key"
        marker.write_bytes(team._secret)
        number = lead(team, "send", to="antigravity", body="fixture only")["message_id"]
        target = str(uuid4())
        monkeypatch.setattr(sidecar, "getpass", lambda _: target)
        monkeypatch.setattr("builtins.input", lambda _: "Y")
        sidecar.arm(config, "antigravity")
        marker.unlink()
        # Use only our synthetic command. Never inherit a vendor directory.
        stub = isolated / "test-bin"
        stub.mkdir()
        driver = stub / "agentapi.cmd"
        driver.write_text(
            '@echo off\n> "%~dp0seen.txt" echo %~1 %~2 %~3\nif not "%~4"=="" exit /b 2\nexit /b 0\n',
            encoding="ascii",
        )
        monkeypatch.setenv("ANTIGRAVITY_EXECUTABLE_DATA_DIR", str(isolated))
        monkeypatch.setenv("PATHEXT", ".CMD")
        monkeypatch.setenv(
            "PATH", os.pathsep.join([str(stub), os.path.join(os.environ["SYSTEMROOT"], "System32")])
        )
        assert Path(shutil.which("agentapi")).resolve() == driver.resolve()
        child = subprocess.run(
            [sys.executable, "-B", "-m", "committee", "sidecar", "--config", str(project)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=45,
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        assert child.returncode == 0 and b"acw_" not in child.stdout + child.stderr
        assert (stub / "seen.txt").read_text(encoding="ascii").split() == [
            "send-message",
            target,
            number,
        ]
        assert not sidecar.slot(config).exists()
        assert team.state()["deliveries"][0]["state"] == "delivering"
        assert [m["id"] for m in peer.collect()] == [number]
        assert team.state()["deliveries"][0]["state"] == "acked"
