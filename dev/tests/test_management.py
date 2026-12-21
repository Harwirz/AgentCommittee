"""Launcher and browser controls in disposable accounts and local ports only."""

import socket
import sys
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from committee import launcher
from committee.clients import board_setup
from committee.config import Settings
from committee.console import management, panel, welcome
from committee.errors import Rejected
from dev.tests.test_lifecycle import free_port, running


def post(client, op, **values):
    preview = client.post("/api/settings/preview", json=dict(operation=op, **values))
    assert preview.status_code == 200, preview.text
    return {"request_id": preview.json()["request_id"]}


def test_port_swap_and_recovery(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    settings = Settings(port=free_port())
    with running(settings, tmp_path) as client:
        info = welcome.launch(settings, start=lambda *a: pytest.fail("duplicate service"))
        assert info["port"] == settings.port
        assert client.get("/api/settings", headers={"Authorization": ""}).status_code == 401
        assert client.get("/api/settings").json()["base"] == settings.port
        assert client.post("/api/settings/apply", json={}).status_code == 422
        assert (
            client.post("/api/settings/preview", json={"operation": "port", "port": 8766}).status_code
            == 409
        )
        assert client.post("/api/settings/preview", json={"operation": "install"}).status_code == 409
        assert (
            client.post("/api/settings/preview", json={"operation": "stop", "command": "x"}).status_code
            == 422
        )
        with socket.socket() as occupied:
            port = free_port()
            action = post(client, "port", port=port)
            occupied.bind(("127.0.0.1", port))
            assert client.post("/api/settings/apply", json=action).status_code == 409
            assert welcome.locate(settings)["port"] == settings.port
        enrolled = client.post("/browser/enroll", json={}).json()["access"]
        action = post(client, "port", port=port)
        new = client.post("/api/settings/apply", json=action)
        assert new.status_code == 200, new.text
        assert new.json()["url"] == panel.origin(port) + "/"
        assert client.post("/api/settings/apply", json=action).status_code == 409
        assert welcome.locate(settings)["port"] == port
        assert client.get("/").headers["location"] == panel.origin(port) + "/"
        assert client.get("/mcp").status_code == 405
        with httpx.Client(
            base_url=panel.origin(port), headers=client.headers, trust_env=False
        ) as other:
            other.headers.pop("host", None)
            assert other.get("/").is_success
            assert other.get("/mcp").status_code == 404
            assert (
                other.get("/api/state", headers={"Authorization": "Bearer " + enrolled}).status_code
                == 401
            )
            assert other.get("/api/settings", headers={"Origin": settings.origin}).status_code == 403
            assert other.get("/api/settings").json()["port"] == port
            assert other.post("/api/settings/apply", json=post(other, "stop")).is_success
    with running(settings, tmp_path) as client:
        assert welcome.locate(settings)["port"] == port
        assert client.post("/api/settings/apply", json=post(client, "stop")).is_success
    with panel.bound(port), running(settings, tmp_path) as client:
        info = client.get("/api/settings").json()
        assert info["warning"] and info["port"] == settings.port
        assert client.post(
            "/api/settings/apply", json=post(client, "port", port=settings.port)
        ).is_success
        assert client.post("/api/settings/apply", json=post(client, "stop")).is_success


def test_wrong_server_never_gets_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    settings = Settings(port=free_port())
    secret = launcher.key(launcher.data_dir(settings), create=True)

    def fake(req):
        assert "authorization" not in req.headers and secret not in str(req.url)
        return httpx.Response(
            200, json={"port": settings.port, "proof": "bad", "version": "1", "instance": "fake"}
        )

    with (
        httpx.Client(base_url=settings.origin, transport=httpx.MockTransport(fake)) as c,
        pytest.raises(Rejected),
    ):
        panel.identify(c, secret)
    with panel.bound(settings.port), pytest.raises(Rejected):
        welcome.launch(settings, start=lambda *a: pytest.fail())
    intercepted = httpx.Client(base_url=settings.origin, transport=httpx.MockTransport(fake))
    monkeypatch.setattr(launcher, "managed", lambda _: SimpleNamespace(key=lambda _: secret))
    monkeypatch.setattr(httpx, "Client", lambda **_: intercepted)
    with pytest.raises(Rejected), launcher.admin_client(settings):
        pytest.fail("unexpected server accepted")
    assert intercepted.is_closed


@pytest.mark.skipif(sys.platform != "win32", reason="local Windows folders")
def test_managed_project_preview_and_revoke(tmp_path, monkeypatch):
    data, home, work = [tmp_path / v for v in ["data", "home", "合成 项目"]]
    for directory in (data, home, work):
        directory.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    admin = launcher.key(data, create=True)
    lines = SimpleNamespace(settings=Settings())
    service = management.Administration(None, data, lines, lambda: {}, None)
    for path in [str(home), str(tmp_path / ".."), "relative", r"\\share\somewhere", "C:\\"]:
        with pytest.raises(Rejected):
            service.preview(dict(operation="enable", project=path))
    args = dict(operation="enable", project=str(work))
    assert admin not in service.preview(args)
    assert not list(home.iterdir()) and not list(work.iterdir())
    service.apply_local(args, None)
    assert service.projects() == [dict(project=str(work), ready=True)]
    files = [data / board_setup.STATE, work / ".codex/config.toml", home / "config.toml"]
    before = [file.stat().st_mtime_ns for file in files]
    service.apply_local(args, None)
    assert [file.stat().st_mtime_ns for file in files] == before
    service.apply_local(dict(args, operation="disable"), None)
    assert not any(file.exists() for file in files)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shortcut")
def test_launcher_tk_and_shortcut(tmp_path, monkeypatch):
    import tkinter as tk

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    ready, started = threading.Event(), threading.Event()
    calls = []

    def slow_launch(_):
        calls.append(threading.get_ident())
        started.set()
        assert ready.wait(4)
        return dict(port=9831, version="synthetic", instance="test")

    monkeypatch.setattr(welcome, "launch", slow_launch)
    root = tk.Tk()
    root.withdraw()
    opened = []
    try:
        launch = welcome.window(root, Settings(), opener=opened.append)
        primary = next(
            widget
            for section in root.winfo_children()[0].winfo_children()
            for widget in section.winfo_children()
            if widget.cget("text") == "打开控制台"
        )
        launch()
        assert started.wait(1)
        assert calls[0] != threading.get_ident()
        launch()
        root.after(1, ready.set)
        until = time.monotonic() + 3
        while primary.instate(["disabled"]) and time.monotonic() < until:
            root.update()
            time.sleep(0.01)
        assert len(calls) == 1 and opened == []
        assert primary.cget("text") == "打开控制台"
        primary.invoke()
        until = time.monotonic() + 3
        while not opened and time.monotonic() < until:
            root.update()
            time.sleep(0.01)
        assert len(calls) == 2
        assert opened == ["http://127.0.0.1:9831/"]
    finally:
        ready.set()
        root.destroy()
    assert welcome.shortcut(tmp_path).is_file()
    with pytest.raises(Rejected):
        welcome.shortcut(tmp_path)


def test_concurrent_cold_start(tmp_path, monkeypatch):
    import subprocess
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    settings = Settings(port=free_port())
    config = tmp_path / "settings.json"
    config.write_text(settings.model_dump_json(), encoding="utf8")
    children = []

    def start(command):
        child = subprocess.Popen(
            [sys.executable, "-m", "committee", command, "--config", str(config)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        children.append(child)
        return child

    try:
        with ThreadPoolExecutor(3) as pool:
            opened = list(pool.map(lambda _: welcome.launch(settings, start), range(3)))
        assert len(children) == 1 and len({r["instance"] for r in opened}) == 1
        with launcher.admin_client(settings) as client:
            client.post("/api/settings/apply", json=post(client, "stop")).raise_for_status()
        assert children[0].wait(timeout=12) == 0
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=10)


def test_unverified_candidate_does_not_switch(tmp_path, monkeypatch):
    import asyncio
    from unittest.mock import Mock

    base = free_port()
    control = panel.Panel(tmp_path, base)
    new = free_port()
    listener = Mock()

    async def fake(port):
        return listener

    async def fail(*_):
        raise Rejected("instance", "不匹配")

    monkeypatch.setattr(control, "_listen", fake)
    monkeypatch.setattr(control, "_probe", fail)
    with pytest.raises(Rejected):
        asyncio.run(control.change(new, "synthetic", "sample", None))
    listener.close.assert_called_once_with()
    assert control.port == base and control.candidate is None and not control.file.exists()
