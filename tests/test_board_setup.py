"""Only a synthetic Codex home. No changes to real settings, permissions or trust."""

import json

import pytest

from committee.clients import board_setup as setup
from committee.errors import Rejected
from committee.launcher import key


@pytest.fixture
def profile(tmp_path, monkeypatch):
    home = tmp_path / "settings"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    first, second = tmp_path / "第一个", tmp_path / "second"
    (first / ".codex").mkdir(parents=True)
    second.mkdir()
    return tmp_path / "data", home / "config.toml", first, second


def test_enable_two_projects_then_restore_last_address(profile):
    data, user, first, second = profile
    original = b"# global\r\n[features]\r\nagent_message_board_mcp=false\r\n"
    user.write_bytes(original)
    project = first / ".codex/config.toml"
    text = b'[features] # project\r\nshell_tool=true\r\n[other]\r\nvalue="preserve"\r\n'
    project.write_bytes(text)
    setup.configure(data, first, True)
    token = setup.stream_token(key(data))
    saved = user.read_bytes()
    assert saved.startswith(original) and saved.count(token.encode()) == 1
    assert key(data).encode() not in saved
    assert setup._flags(saved) == {
        "agent_message_board_mcp": False,
        "multi_agent_v2": {
            "message_board_remote": {"url": "http://127.0.0.1:8765/codex", "bearer_token": token}
        },
    }
    configured = project.read_bytes()
    assert setup._flags(configured) == {
        "shell_tool": True,
        "agent_message_board": True,
        "multi_agent_v2": {"enabled": True},
    }
    assert token.encode() not in configured and b"trust" not in saved + configured
    setup.configure(data, first, True)
    assert user.read_bytes() == saved and project.read_bytes() == configured
    setup.configure(data, second, True)
    journal = data / setup.STATE
    assert (
        token.encode() not in journal.read_bytes()
        and len(json.loads(journal.read_bytes())["projects"]) == 2
    )
    note = b"\n# separate user edit\n"
    user.write_bytes(saved + note)
    project.write_bytes(configured + note)
    setup.configure(data, first, False)
    assert project.read_bytes() == text + note and token.encode() in user.read_bytes()
    setup.configure(data, second, False)
    assert user.read_bytes() == original + note and not (second / ".codex/config.toml").exists()
    assert not journal.exists()


def test_restore_after_line_endings_or_unrelated_edits(profile):
    data, user, first, _ = profile
    setup.configure(data, first, True)
    workspace = first / ".codex/config.toml"
    workspace.write_bytes(workspace.read_bytes().replace(b"\n", b"\r\n"))
    user.write_bytes(user.read_bytes().replace(b"\n", b"\r\n"))
    setup.configure(data, first, False)
    assert not workspace.exists() and not user.exists()
    assert (data / "leader.key").is_file()


@pytest.mark.parametrize(
    "config",
    [
        b"[features]\nagent_message_board = true\n",
        b"[features]\nagent_message_board_mcp = true\n",
        b"[features]\nmulti_agent_v2 = false\n",
        b"[features.multi_agent_v2.message_board_remote]\nurl = 'http://example.invalid'\n",
        b"[invalid",
    ],
)
def test_no_overwrite_of_conflicting_user_or_project(profile, config):
    data, user, first, _ = profile
    project = first / ".codex/config.toml"
    for path in (user, project):
        path.write_bytes(config)
        with pytest.raises(Rejected):
            setup.configure(data, first, True)
        assert path.read_bytes() == config
        assert not (data / setup.STATE).exists()
        path.unlink()


def test_changed_block_and_invalid_path_cannot_be_overwritten(profile):
    data, user, first, _ = profile
    with pytest.raises(Rejected):
        setup.configure(data, user.parent, True)
    setup.configure(data, first, True)
    project = first / ".codex/config.toml"
    original = project.read_bytes()
    edited = user.read_bytes().replace(b"8765", b"8766")
    user.write_bytes(edited)
    for enabled in (True, False):
        with pytest.raises(Rejected):
            setup.configure(data, first, enabled)
    assert project.read_bytes() == original and user.read_bytes() == edited


def test_preserve_other_tables_inserted_by_codex_before_end_comment(profile):
    data, user, first, _ = profile
    base = b"[features]\nagent_message_board_mcp=false\n"
    user.write_bytes(base)
    setup.configure(data, first, True)
    extra = b'\n[marketplaces.local]\nname="Local"\n\n[plugins."example@local"]\nenabled=true\n'
    user.write_bytes(user.read_bytes().replace(setup.END, extra + setup.END))
    setup.configure(data, first, False)
    assert user.read_bytes() == base + extra


def test_refuse_extra_keys_in_our_table(profile):
    data, user, first, _ = profile
    setup.configure(data, first, True)
    edited = user.read_bytes().replace(setup.END, b"other = true\n" + setup.END)
    user.write_bytes(edited)
    with pytest.raises(Rejected):
        setup.configure(data, first, False)
    assert user.read_bytes() == edited


def test_failure_rolls_back_without_claiming_setup(profile, monkeypatch):
    data, user, first, _ = profile
    project = first / ".codex/config.toml"
    user.write_bytes(b"# unchanged")
    write = setup._write

    def fail(path, raw):
        if path == project:
            raise OSError("synthetic")
        write(path, raw)

    monkeypatch.setattr(setup, "_write", fail)
    with pytest.raises(OSError):
        setup.configure(data, first, True)
    assert user.read_bytes() == b"# unchanged"
    assert not project.exists() and not (data / setup.STATE).exists()
