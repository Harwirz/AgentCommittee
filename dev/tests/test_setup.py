import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest

from committee.clients import setup_windows as setup
from committee.errors import Rejected
from committee.store import digest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="uses Windows DPAPI")


@pytest.fixture
def registration(tmp_path):
    root = tmp_path / "中文 test"
    (root / "scripts").mkdir(parents=True)
    for name in ("client.cmd", "quantum.cmd"):
        shutil.copyfile(ROOT / "scripts" / name, root / "scripts" / name)
    shutil.copytree(ROOT / "plugins", root / "plugins")
    data = tmp_path / "local data" / "AgentCommittee" / "demo"
    config = tmp_path / "ag"
    config.mkdir()
    paths = setup._scope(root, data, config)
    paths["tools"].parent.mkdir(parents=True)
    shutil.copyfile(ROOT / "dev/lab" / ".agents" / "mcp_config.json", paths["tools"])
    paths["settings"].write_bytes(b'{"other":   "keep","sidecars": {"mine":{"enabled":false}}}\r\n')
    return root, data, config


def test_install_undo_preserves_concurrent_edits(registration):
    root, data, config = registration
    paths = setup._scope(*registration)
    initial = {key: setup._snapshot(path) for key, path in paths.items()}
    setup.install(root, data, config, lab=True, portable=False)
    assert all(path.is_file() for path in paths.values())
    assert b"keep" not in (data / setup.STATE).read_bytes()
    assert json.loads(paths["settings"].read_bytes())["sidecars"][setup.SIDECAR]["enabled"]
    with pytest.raises(Rejected):
        setup.install(root, data, config, lab=True, portable=False)
    state = json.loads(paths["settings"].read_bytes())
    state["sidecars"][setup.SIDECAR].update(projectId="", schemaVersion="1")
    paths["settings"].write_text(json.dumps(state), encoding="utf8")
    setup.restore(*registration)
    assert initial == {key: setup._snapshot(path) for key, path in paths.items()}
    setup.install(root, data, config, lab=True, portable=False)
    state["new_setting"] = True
    paths["settings"].write_text(json.dumps(state), encoding="utf8")
    setup.restore(*registration)
    assert json.loads(paths["settings"].read_bytes()) == {
        **json.loads(initial["settings"]),
        "new_setting": True,
    }


def test_setup_rejects_conflicts_before_touching_any_config(registration):
    root, data, config = registration
    paths = setup._scope(*registration)
    paths["hook"].write_bytes(b'{"user":{}}')
    original = {key: setup._snapshot(path) for key, path in paths.items()}
    with pytest.raises(Rejected):
        setup.install(*registration, lab=True, portable=False)
    assert original == {key: setup._snapshot(path) for key, path in paths.items()}
    setup.install(*registration, lab=False, portable=False)
    paths["client"].write_bytes(b"changed")
    with pytest.raises(Rejected):
        setup.restore(*registration)
    assert paths["client"].read_bytes() == b"changed"
    assert paths["settings"].read_bytes() == original["settings"]


@pytest.mark.parametrize("account", ["demo", "main"])
def test_plugin_hook_invocation_in_chinese_directory(registration, account):
    root, old, config = registration
    data = old.with_name(account)
    setup.install(root, data, config, lab=False, portable=False)
    event_id = str(uuid4())
    event = {
        "conversationId": event_id,
        "rootConversationId": event_id,
        "invocationNum": 0,
        "hookEventName": "PreInvocation",
        "lastUserInput": "PRIVATE-TEXT",
    }
    marker = data / ("hint-" + digest(event_id) + ".json")
    marker.write_text(json.dumps({"expires": time.time() + 100, "id": "M-abcdefabcdef"}))
    result = subprocess.run(
        ["cmd.exe", "/d", "/c", "scripts\\notify.cmd", "hint"],
        env=dict(os.environ, LOCALAPPDATA=str(data.parents[1]), PYTHONPATH=str(ROOT)),
        cwd=root / "plugins" / "antigravity",
        capture_output=True,
        input=json.dumps(event).encode(),
        timeout=20,
    )
    assert result.returncode == 0
    assert b"PRIVATE-TEXT" not in result.stdout + result.stderr
    assert b"M-abcdefabcdef" in result.stdout
    assert json.loads(result.stdout)["injectSteps"]
    assert not marker.exists()
    setup.restore(root, data, config)


@pytest.mark.parametrize("previous", ["0.3.1", "0.5.2", "0.5.3", "0.5.4"])
def test_real_plugin_manager_in_isolated_profile(registration, tmp_path, monkeypatch, previous):
    from committee.clients import board_setup, desktop
    from committee.clients.plugin_catalog import PLUGIN, PLUGIN_VERSION, Catalog
    from committee.console.management import plugin_status

    root, data, config = registration
    cli = desktop.codex_program()
    if not cli:
        pytest.skip("no Windows Store Codex desktop CLI")
    home = tmp_path / "isolated"
    home.mkdir()
    monkeypatch.setattr(desktop, "codex_program", lambda: cli)
    for key in ("CODEX_HOME", "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA"):
        monkeypatch.setenv(key, str(home))
    for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "CHATGPT_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    assert (
        Path.home().resolve() == home.resolve()
        and Path(os.environ["CODEX_HOME"]).resolve() == home.resolve()
    )
    settings = config / "config.json"
    before = settings.read_bytes()
    catalog = Catalog(root)
    assert not catalog.exists()
    # The real plugin manager may insert new TOML tables above an end comment.
    lab = tmp_path / "isolated-project"
    lab.mkdir()
    global_config = home / "config.toml"
    global_config.write_bytes(b"[features]\nagent_message_board_mcp=false\n")
    board_setup.configure(data, lab, True)
    # Reproduce a previous installation entirely inside this temporary CODEX_HOME.
    manifest = root / "plugins/codex/.codex-plugin/plugin.json"
    hooks = root / "plugins/codex/hooks/hooks.json"
    current = manifest.read_bytes()
    assert not hooks.exists()
    manifest.write_text(json.dumps({**json.loads(current), "version": previous}), encoding="utf8")
    if previous == "0.3.1":
        hooks.parent.mkdir(exist_ok=True)
        hooks.write_text('{"hooks": {}}', encoding="utf8")
    catalog.run("marketplace", "add", str(catalog.root))
    catalog.run("add", PLUGIN, read=True)
    assert catalog.installed()["version"] == previous
    manifest.write_bytes(current)
    hooks.unlink(missing_ok=True)
    catalog.upgrade()
    assert catalog.installed()["version"] == PLUGIN_VERSION
    cache = home / "plugins/cache/committee-local/agent-committee" / PLUGIN_VERSION
    assert not (cache / "hooks/hooks.json").exists()
    assert settings.read_bytes() == before
    board_setup.configure(data, lab, False)
    assert b"acb_" not in global_config.read_bytes() and catalog.installed()["enabled"]
    catalog.remove()
    assert not catalog.exists()
    setup.install(*registration, lab=False, portable=False, plugins=True)
    try:
        assert catalog.exists() and catalog.installed()["enabled"]
        assert json.loads(settings.read_bytes())["sidecars"]["committee/notify"]["enabled"]
        for name in setup.AG_FILES:
            assert (config / "plugins/committee" / name).read_bytes() == (
                root / "plugins/antigravity" / name
            ).read_bytes()
        assert (data / "client.cmd").exists()
        assert plugin_status(root, config, data)["verified"]
        new = root / "plugins/antigravity/skills/committee/SKILL.md"
        new.write_bytes(new.read_bytes() + b"\nUpgrade test\n")
        assert not plugin_status(root, config, data)["verified"]
        setup.upgrade(*registration, portable=False)
        assert plugin_status(root, config, data)["verified"]
        assert (config / "plugins/committee/skills/committee/SKILL.md").read_bytes() == new.read_bytes()
    finally:
        setup.restore(*registration)
    assert not catalog.exists()
    assert not (config / "plugins/committee").exists()
    assert not (data / "client.cmd").exists() and settings.read_bytes() == before


def test_plugin_setup_rollback_after_failure(registration, monkeypatch):
    root, data, config = registration
    before = (config / "config.json").read_bytes()

    class SimulatedFailure:
        def __init__(self, *args):
            pass

        def check_free(self):
            pass

        def add(self):
            raise RuntimeError("failure")

        def remove(self):
            pass

    monkeypatch.setattr(setup, "Catalog", SimulatedFailure)
    with pytest.raises(RuntimeError):
        setup.install(*registration, lab=False, portable=False, plugins=True)
    assert not (config / "plugins/committee").exists() and not (data / setup.STATE).exists()
    assert (config / "config.json").read_bytes() == before
    assert not (data / "client.cmd").exists()


def test_start_only_for_registered_default_without_running_service(tmp_path, monkeypatch):
    from committee import launcher
    from committee.config import Settings

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    settings = Settings()
    directory = launcher.data_dir(settings)
    directory.mkdir(parents=True)

    class Port:
        taken = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def bind(self, addr):
            if self.taken:
                raise OSError()
            assert addr == ("127.0.0.1", 8765)

    monkeypatch.setattr(launcher.socket, "socket", Port)
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda args, **kwargs: args)
    assert launcher.start_if_registered(settings, directory) is None
    (directory / setup.STATE).touch()
    assert launcher.start_if_registered(settings, directory) == [
        sys.executable,
        "-m",
        "committee",
        "serve",
    ]
    assert launcher.start_if_registered(Settings(port=8767), directory) is None
    Port.taken = True
    assert launcher.start_if_registered(settings, directory) is None


def test_upgrade_retains_legacy_hook_and_reinstall(registration):
    from committee import launcher
    from committee.config import Settings
    from committee.storage.layout import Layout, config_file
    from committee.storage.upgrade import Upgrade

    root, data, config = registration
    setup.install(*registration, lab=True, portable=False)
    entry = (data / "client.cmd").read_bytes()
    original = launcher.key(data, create=True)
    upgrade = Upgrade(Layout(data), Settings())
    upgrade.open()
    assert launcher.key(data) == original and (data / "client.cmd").read_bytes() == entry
    assert config_file(data, setup.STATE).parent == upgrade.layout.credentials
    setup.restore(root, data, config)
    assert not config_file(data, setup.STATE).exists()
    setup.install(*registration, lab=True, portable=False)
    assert config_file(data, setup.STATE).exists() and (data / "client.cmd").read_bytes() == entry
    setup.restore(*registration)
    assert upgrade.layout.index.is_file()
