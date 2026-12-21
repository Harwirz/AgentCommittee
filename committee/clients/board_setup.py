"""Explicit, reversible opt-in for the native Codex board in a selected project."""

import json
import os
import re
import sys
from pathlib import Path

from committee.clients.bridge import _write
from committee.clients.codex_board import PREFIX, stream_token
from committee.clients.setup_windows import _snapshot
from committee.config import Settings
from committee.errors import Rejected, require
from committee.launcher import storage_key
from committee.storage.layout import config_file

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

STATE = "codex-direct.json"
START = b"\n# BEGIN AgentCommittee direct notifications\n"
END = b"# END AgentCommittee direct notifications\n"
PROJECT = (
    START + b"[features]\nagent_message_board = true\n[features.multi_agent_v2]\nenabled = true\n" + END
)
IN_FEATURES = START + b"agent_message_board = true\nmulti_agent_v2.enabled = true\n" + END


def _parse(raw):
    try:
        return tomllib.loads((raw or b"").decode("utf-8-sig"))
    except (ValueError, UnicodeError):
        raise Rejected("config", "Codex 已有相冲突的配置，未覆盖。请检查 features 设置。") from None


def _flags(raw):
    flags = _parse(raw).get("features", {})
    require(isinstance(flags, dict), "config", "无法识别已有的 Codex 功能设置。")
    return flags


def _user_block(data, *, create):
    # Project config cannot select a remote board URL. Store only the scoped
    # connection settings in user config. Leave its feature flags untouched.
    token = stream_token(storage_key(data, create=create))
    return (
        START
        + (
            "[features.multi_agent_v2.message_board_remote]\n"
            f'url = "{Settings().origin}{PREFIX}"\n'
            f'bearer_token = "{token}"\n'
        ).encode()
        + END
    )


def _remove(raw, *blocks):
    current = raw or b""
    starts, ends = current.count(START.strip()), current.count(END.strip())
    if not starts and not ends:
        return current
    # Preserve unrelated TOML byte-for-byte, even after an editor converts EOLs.
    if starts == ends == 1:
        for block in blocks:
            for newline in (b"\n", b"\r\n"):
                body = block.removesuffix(END).replace(b"\n", newline)
                head, match, rest = current.partition(body)
                inserted, closing, tail = rest.partition(END.replace(b"\n", newline))
                if not match or not closing:
                    continue
                if not inserted:
                    return head + tail
                # Codex may append new tables immediately BEFORE the trailing
                # end comment. Keep every intervening byte and verify that
                # restoring our exact table would reproduce the original TOML.
                if inserted.lstrip().startswith(b"["):
                    kept = head + inserted + tail
                    if _parse(kept + block) == _parse(current):
                        return kept
    raise Rejected("changed", "本项目的配置块已发生变化，未覆盖。")


def _project(raw, enabled):
    current = _remove(raw, PROJECT, IN_FEATURES)
    doc = _parse(current)
    if not enabled:
        return current
    flags = doc.setdefault("features", {})
    require(
        isinstance(flags, dict)
        and not flags.get("agent_message_board_mcp")
        and "agent_message_board" not in flags
        and "multi_agent_v2" not in flags,
        "config",
        "项目已有消息板或 multi_agent_v2 设置，未覆盖。",
    )
    section = re.search(rb"(?m)^[ \t]*\[features\][ \t]*(?:#[^\r\n]*)?\r?\n", current)
    if section:
        edited = current[: section.end()] + IN_FEATURES + current[section.end() :]
    else:
        edited = current + PROJECT
    # Validate actual semantics, including ambiguous headers inside TOML strings.
    flags.update(agent_message_board=True, multi_agent_v2={"enabled": True})
    require(_parse(edited) == doc, "config", "无法安全更新该项目的功能设置。")
    return edited


def _apply(plan):
    written = []
    try:
        for path, old, new in plan:
            require(_snapshot(path) == old, "changed", "配置在更新时有变化，请重新核对。")
            if old == new:
                continue
            if new is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                _write(path, new)
            written.append((path, old, new))
    except BaseException:
        for path, old, new in reversed(written):
            if _snapshot(path) == new:
                if old is None:
                    path.unlink()
                else:
                    _write(path, old)
        raise


def projects(data):
    saved = _snapshot(config_file(data, STATE))
    if not saved:
        return []
    names = json.loads(saved)["projects"]
    require(isinstance(names, dict), "config", "直达登记记录异常。")
    return sorted(names, key=str.casefold)


def ready(data, project):
    """Check the actual two TOML blocks, independently of the live subscription."""
    if project not in projects(data):
        return False
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    user = _snapshot(home / "config.toml")
    workspace = _snapshot(Path(project) / ".codex" / "config.toml")
    expected = _flags(_user_block(data, create=False))["multi_agent_v2"]
    flags = _flags(user)
    local = _flags(workspace)
    multi = flags.get("multi_agent_v2")
    enabled = local.get("multi_agent_v2")
    return bool(
        isinstance(multi, dict)
        and isinstance(enabled, dict)
        and multi.get("message_board_remote") == expected["message_board_remote"]
        and local.get("agent_message_board") is True
        and enabled.get("enabled") is True
    )


def configure(data, project, enabled, *, preview=False):
    """The caller explicitly selects the project. Never auto-trust a workspace."""
    project = Path(project).resolve(strict=True)
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve(strict=True)
    directory = project / ".codex"
    require(
        project.is_dir() and directory.resolve() == directory and directory != home and project != home,
        "path",
        "请选择项目文件夹，不要选择个人配置目录或重定向目录。",
    )
    user = home / "config.toml"
    workspace = directory / "config.toml"
    journal = config_file(data, STATE)
    saved = _snapshot(journal)
    before = _snapshot(user)
    old = _snapshot(workspace)
    state = (
        json.loads(saved) if saved else {"home": str(home), "created": before is None, "projects": {}}
    )
    require(state["home"] == str(home), "path", "请使用原 Codex 配置目录。")
    projects = state["projects"]
    name = str(project)
    if enabled:
        flags = _flags(before)
        require(
            not flags.get("agent_message_board") and not flags.get("agent_message_board_mcp"),
            "config",
            "当前账户已全局启用其他消息板，未覆盖。",
        )
        projects.setdefault(name, old is None)
        changed = _project(old, True)
    else:
        require(name in projects, "project", "这台电脑未为该项目登记直达。")
        changed = _project(old, False)
        if (projects.pop(name) or old is None) and not changed:
            changed = None
    block = _user_block(data, create=not preview and enabled and saved is None)
    original = _remove(before, block)
    updated = original + block if projects else original
    if projects:
        doc = _parse(original)
        current = doc.setdefault("features", {}).setdefault("multi_agent_v2", {})
        require(
            isinstance(current, dict) and "message_board_remote" not in current,
            "config",
            "已有其他消息板地址，未覆盖。",
        )
        current.update(_flags(block)["multi_agent_v2"])
        require(_parse(updated) == doc, "config", "无法安全登记原生来信地址。")
    else:
        _parse(updated)
        if not updated and (state["created"] or before is None):
            updated = None
    changes = [(user, before, updated), (workspace, old, changed)]
    if not enabled:
        changes.reverse()
    record = json.dumps(state, ensure_ascii=False, indent=2).encode() if projects else None
    if not preview:
        _apply([*changes, (journal, saved, record)])
