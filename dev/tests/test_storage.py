"""Exercise generation-bound addresses and reused legacy slots without a real profile."""

import json
import sys
from uuid import uuid4

import pytest

from committee import launcher
from committee.clients import board_setup
from committee.config import Settings
from committee.core import Team
from committee.errors import Rejected
from committee.lines import Lines
from committee.storage.layout import GUARD, RULES, Layout, checked
from committee.storage.upgrade import Upgrade, verify_backup
from dev.tests.test_lines import act, call, edit, endpoint, invite, pair

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows credential protection")


def account(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    home = tmp_path / "codex"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    settings = Settings()
    directory = launcher.data_dir(settings)
    original = launcher.key(directory, create=True)
    team = Team(directory / "team.sqlite3", settings, secret=original.encode())
    return Upgrade(Layout(directory), settings), Lines(team)


def old_data(tmp_path, monkeypatch):
    up, old = account(tmp_path, monkeypatch)
    past, left, right = pair(old, "同名")
    call(old, left, "send_message", to="antigravity", body="private-archive-example-93ka")
    edit(old, "end_line", past)
    edit(old, "archive_line", past, archived=True)
    x, a, b = pair(old, "同名", auto=True)
    y, c, d = pair(old, "同名", auto=True)
    mid = call(old, b, "send_message", to="codex", body="first")["message_id"]
    call(old, a, "read_inbox", only=mid)
    call(old, a, "ack_message", message_id=mid)
    act(old, "set_approval_mode", y, mode="manual", expected_revision=0)
    call(old, d, "send_message", to="codex", body="second")
    act(old, "hold", x, agent_id="codex", epoch=0)
    act(
        old,
        "create_task",
        y,
        title="task",
        instruction="real",
        acceptance=["proof"],
        to="antigravity",
        reviewer="codex",
    )
    return up, old, (x, y, past), (a, b, c, d)


@pytest.mark.parametrize("crash", ["backup", "line", "checked", "prepared", "switched", None])
def test_copy_resume_stable_identity_and_no_double_import(tmp_path, monkeypatch, crash):
    up, old, ids, peers = old_data(tmp_path, monkeypatch)
    x, y, past = ids
    a, b, c, d = peers
    proposal = invite(old, endpoint("codex"))
    expected = {i: old.export(i) for i in ids}
    layout = up.layout

    def fail(where):
        if where == crash:
            raise RuntimeError("interrupted")

    if crash:
        with pytest.raises(RuntimeError, match="interrupted"):
            up.install(fail)
    lines = Lines(up.open())
    assert len(lines.teams) == 2
    assert len(lines.state()["lines"]) == 3
    assert lines.state()["link_requests"][0]["id"] == proposal
    for lid in ids:
        path = layout.line_dir(lid)
        assert (path / "records.sqlite3").is_file() and (path / "artifacts").is_dir()
        actual = lines.export(lid)
        actual.pop("exported")
        expected[lid].pop("exported")
        if lid != past:
            [base] = actual["rules_history"]
            assert base["version"] == 1 and base["after_seq"] == max(
                (m["seq"] for m in actual["messages"]), default=0
            )
            assert all(m["rules_version"] is None for m in actual["messages"])
            assert not expected[lid]["rules_history"]
            actual["rules_history"] = []
        assert actual == expected[lid]
        assert lid in json.dumps(actual)
    assert lines.state(x)["members"][0]["control"] == "held"
    assert lines.state(y)["line"]["pending_approvals"] == 1
    assert lines.state(past)["line"]["archived"]
    assert call(lines, c, "connect")["status"] == "linked"
    assert call(lines, b, "connect")["status"] == "linked"
    assert call(lines, d, "connect")["status"] == "linked"
    assert (layout.legacy / "leader.key").read_bytes() == GUARD
    assert len(Lines(up.open()).state()["lines"]) == 3
    assert all(peer.target not in (layout.root / "logs/main.jsonl").read_text() for peer in peers)
    assert b"private-archive-example-93ka" not in (layout.line_dir(x) / "records.sqlite3").read_bytes()


def test_main_folder_retains_original_project_and_binding(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    root = tmp_path / "AgentCommittee"
    settings = Settings()
    assert launcher.data_dir(settings) == root / "main"
    legacy = root / "demo"
    legacy.mkdir(parents=True)
    assert launcher.data_dir(settings) == legacy
    up = Upgrade(Layout(legacy), settings)
    lines = Lines(up.open())
    line, sender, other = pair(lines, "跨目录")
    call(lines, sender, "get_rules")
    mid = call(lines, sender, "send_message", to="antigravity", body="keep")["message_id"]
    key = launcher.key(legacy)
    for parent in (root, root / "projects", root / "credentials", root / "backups"):
        (parent / "demo").rename(parent / "main")
    data = launcher.data_dir(settings)
    assert data == root / "main" and launcher.key(data) == key
    restored = Lines(Upgrade(Layout(data), settings).open())
    assert call(restored, other, "connect")["status"] == "linked"
    assert restored.state(line)["messages"][0]["id"] == mid
    assert not legacy.exists()


def test_durable_live_history_edits_and_confirmed_deletion(tmp_path, monkeypatch):
    up, _ = account(tmp_path, monkeypatch)
    lines = Lines(up.open())
    x, a, b = pair(lines, "甲", auto=True)
    folder = up.layout.line_dir(x)
    extra = folder / "artifacts" / "user.txt"
    extra.write_text("mine")
    external = tmp_path / "export.json"
    external.write_text(json.dumps(lines.export(x)))
    call(lines, b, "get_rules")
    call(lines, b, "send_message", to="codex", body="before")
    edit(lines, "rename_line", x, name="乙")
    assert up.layout.line_dir(x) == folder and lines.state(x)["line"]["name"] == "乙"
    edit(lines, "end_line", x)
    assert not lines.state(x)["members"][0].get("binding_id")
    edit(lines, "archive_line", x, archived=True)
    y, _, _ = pair(lines, "乙")
    lines = Lines(up.open())
    assert x != y and not lines.state(y)["messages"]
    assert lines.state(x)["messages"][0]["body"] == "before"
    with pytest.raises(Rejected):
        edit(lines, "delete_line", x, confirm=y)
    edit(lines, "delete_line", x)
    assert extra.read_text() == "mine" and external.exists()
    assert not (folder / "records.sqlite3").exists()
    assert [i["id"] for i in Lines(up.open()).state()["lines"]] == [y]


def test_refuse_redirect_before_removing_history(tmp_path, monkeypatch):
    up, _ = account(tmp_path, monkeypatch)
    lines = Lines(up.open())
    lid, _, _ = pair(lines, "保留的连线")
    edit(lines, "end_line", lid)
    folder = up.layout.line_dir(lid)
    original = folder / RULES
    outside = tmp_path / "user.md"
    outside.write_text("mine")
    original.unlink()
    original.hardlink_to(outside)
    with pytest.raises(Rejected, match="文件链接"):
        edit(lines, "delete_line", lid)
    assert Lines(up.open()).state(lid)["line"]["ended"]
    assert (folder / "records.sqlite3").exists()
    assert outside.read_text() == "mine"
    original.unlink()
    edit(lines, "delete_line", lid)
    assert not folder.exists() and outside.read_text() == "mine"


def test_first_message_via_legacy_entry_is_versioned(tmp_path, monkeypatch):
    up, _ = account(tmp_path, monkeypatch)
    lines = Lines(up.open())
    act(lines, "send", to="all", body="旧入口发起的讨论")
    state = lines.state()
    assert state["messages"][0]["rules_version"] == state["rules"]["version"] == 1
    assert lines.document(state["line"]["id"])["current"]["after_seq"] == 0


def test_reset_reuses_project_and_preserves_secret(tmp_path, monkeypatch):
    up, old = account(tmp_path, monkeypatch)
    directory = up.layout.legacy
    project = tmp_path / "workspace"
    project.mkdir()
    board_setup.configure(directory, project, True)
    user = tmp_path / "codex/config.toml"
    before = user.read_bytes()
    x, a, _ = pair(old, "A")
    initial = launcher.key(directory)
    lines = Lines(up.open())
    assert board_setup.ready(directory, str(project))
    edit(lines, "set_workspace", x, workspace=str(project))
    y = act(lines, "create_line", name="A", workspace=str(project), prefer_direct=False)["line_id"]
    assert lines.library.dependencies(str(project)) == ["A", "A"]
    other = endpoint("codex")
    act(lines, "decide_link", y, proposal=invite(lines, other), approve=True, auto=True)
    assert lines.state(y)["members"][0]["native"]["turn_mode"] == "queue"
    with pytest.raises(Rejected):
        act(
            lines,
            "create_line",
            name="conflict",
            endpoints={"codex": a.target, "antigravity": str(uuid4())},
        )
    up.layout.reset()
    assert launcher.key(directory) != initial and launcher.storage_key(directory) == initial
    assert board_setup.ready(directory, str(project))
    board_setup.configure(directory, project, True)
    assert user.read_bytes() == before
    lines = Lines(up.open())
    assert call(lines, other, "connect")["status"] == "linked"
    assert call(lines, a, "connect")["status"] == "linked"
    edit(lines, "end_line", x)
    edit(lines, "delete_line", x)
    assert board_setup.ready(directory, str(project)) and lines.library.dependencies(str(project)) == [
        "A"
    ]
    board_setup.configure(directory, project, False)
    assert not user.exists()
    assert call(lines, other, "connect")["status"] == "linked"


def test_rollback_rejects_modified_data(tmp_path, monkeypatch):
    up, old = account(tmp_path, monkeypatch)
    x, a, _ = pair(old, "rollback")
    initial = launcher.key(up.layout.legacy)
    up.install()
    ready = json.loads((up.layout.project / "ready.json").read_bytes())
    backup = up.layout.backup / ready["batch"] / "previous"
    verify_backup(backup)
    up.rollback()
    assert not up.layout.active and launcher.key(up.layout.legacy) == initial
    assert call(old, a, "connect")["status"] == "linked"
    lines = Lines(up.open())
    call(lines, a, "get_rules")
    call(lines, a, "send_message", to="antigravity", body="after")
    with pytest.raises(Rejected, match="变更"):
        up.rollback()
    assert Lines(up.open()).state(x)["messages"][0]["body"] == "after"


def test_files_outside_scope(tmp_path):
    with pytest.raises(Rejected):
        checked(tmp_path, tmp_path / ".." / "sibling")
    with pytest.raises(Rejected):
        Layout(tmp_path / "demo").line_dir("..")
    inside = tmp_path / "hard"
    outside = tmp_path / "user"
    outside.write_text("keep")
    inside.hardlink_to(outside)
    with pytest.raises(Rejected):
        checked(tmp_path, inside)


def test_no_replay_after_interrupted_claim_and_no_approval_leak(tmp_path, monkeypatch):
    from committee import wake

    up, old = account(tmp_path, monkeypatch)
    line, a, b = pair(old, "in-flight", auto=True)
    mid = call(old, b, "send_message", to="codex", body="never-replay")["message_id"]
    call(old, a, "read_inbox", only=mid)
    assert old.state(line)["deliveries"][0]["state"] == "claimed"
    lines = Lines(up.open())
    assert lines.state(line)["deliveries"][0]["state"] == "uncertain"
    assert not wake.reserve(lines.teams[0], "codex")
    assert not call(lines, a, "read_inbox", only=mid)["messages"]


def test_project_revoke_lists_live_lines_and_folder_is_scoped(tmp_path, monkeypatch):
    import os

    from committee.console.management import Administration

    up, _ = account(tmp_path, monkeypatch)
    project = tmp_path / "work"
    project.mkdir()
    lines = Lines(up.open())
    service = Administration(None, up.layout.legacy, lines, lambda: {}, None)
    board_setup.configure(up.layout.legacy, project, True)
    a = act(lines, "create_line", name="alpha", workspace=str(project))["line_id"]
    b = act(lines, "create_line", name="beta", workspace=str(project))["line_id"]
    note = service.preview(dict(operation="disable", project=str(project)))
    assert "alpha" in note and "beta" in note
    edit(lines, "end_line", a)
    assert "alpha" not in service.preview(dict(operation="disable", project=str(project)))
    opened = []
    monkeypatch.setattr(os, "startfile", opened.append)
    service.open_line(dict(line_id=b, request_id="folder"))
    with pytest.raises(Rejected):
        service.open_line(dict(line_id="../beta", request_id="folder"))
    assert opened == [up.layout.line_dir(b)]
    assert "workspace" not in lines.export(b)["line"]
