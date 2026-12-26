"""User-invoked Windows setup. Normal startup never edits client settings."""

import base64
import json
import os
import sys
from pathlib import Path

from committee.clients.bridge import _protect, _write
from committee.clients.plugin_catalog import Catalog
from committee.errors import require
from committee.storage.layout import config_file
from committee.store import digest, encode

SIDECAR = "agentcommittee-local"
STATE = "client-setup.dpapi"
BUNDLED_SIDECAR = "committee/notify"
AG_FILES = (
    "plugin.json",
    "hooks.json",
    "mcp_config.json",
    "assets/logo.svg",
    "scripts/notify.cmd",
    "sidecars/notify/sidecar.json",
    "skills/committee/SKILL.md",
    "skills/committee-open/SKILL.md",
)


def _plugin_files(config):
    parent = config / "plugins" / "committee"
    return {"plugin/" + name: parent / name for name in AG_FILES}


def _snapshot(path):
    require(
        not path.is_symlink()
        and (not path.exists() or (path.is_file() and path.stat().st_size < 2**20)),
        "path",
        "文件不适合自动配置",
    )
    return path.read_bytes() if path.exists() else None


def _json(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def _registration(root, portable):
    # ASCII indirection through a project-owned config; avoid cmd code-page
    # conversions in paths by generating a UTF-8 program with a separate first line.
    require(not any(ch in str(root) for ch in '%!\r\n"'), "path", "目录名中请勿使用 % 或 !")
    app = root / ("runtime/AgentCommittee.exe" if portable else "scripts/client.cmd")
    require(app.is_file(), "runtime", "未找到项目运行程序")
    return (
        "@echo off\r\n@chcp 65001 >nul\r\nsetlocal DisableDelayedExpansion\r\n"
        'if /I "%~1"=="hint" goto hint\r\nif /I "%~1"=="listen" goto listen\r\nexit /b 1\r\n'
        f':hint\r\n"{app}" hint\r\nexit /b %ERRORLEVEL%\r\n:listen\r\n"{app}" listen\r\n'
        "exit /b %ERRORLEVEL%\r\n"
    ).encode()


def _scope(root, data, config):
    lab = root / "lab" / ".agents"
    return {
        "client": data / "client.cmd",
        "open_skill": lab / "skills" / "committee-open" / "SKILL.md",
        "tools": lab / "mcp_config.json",
        "hook": lab / "hooks.json",
        "skill": lab / "skills" / "committee" / "SKILL.md",
        "worker": config / "sidecars" / SIDECAR / "sidecar.json",
        "settings": config / "config.json",
    }


def _sidecar_config(raw, worker=SIDECAR):
    doc = json.loads(raw or b"{}")
    require(
        isinstance(doc, dict) and isinstance(doc.get("sidecars", {}), dict),
        "config",
        "通知配置不符合预期",
    )
    group = doc.setdefault("sidecars", {})
    require(worker not in group, "collision", "已有同名通知配置，请先核对")
    group[worker] = {"enabled": True}
    return _json(doc)


def install(root, data, config, *, lab, portable, plugins=False):
    files = _scope(root, data, config)
    journal = config_file(data, STATE)
    require(not journal.exists(), "installed", "已登记过客户端。如需切换安装目录或模式，请先选择撤销。")
    plan = {"client": _registration(root, portable)}
    require(not (lab and plugins), "mode", "请选择一种安装模式")
    base = root / "plugins" / "antigravity"
    worker = BUNDLED_SIDECAR if plugins else SIDECAR
    if plugins:
        catalog = Catalog(root)
        catalog.check_free()
        files.update(_plugin_files(config))
        parent = config / "plugins" / "committee"
        require(
            not parent.exists() and not parent.is_symlink(),
            "existing",
            "已有同名 Antigravity 插件，未覆盖。",
        )
        for name in AG_FILES:
            plan["plugin/" + name] = (base / name).read_bytes()
        plan["settings"] = _sidecar_config(_snapshot(files["settings"]), worker)
    if lab:
        entry = json.loads((base / "mcp_config.json").read_bytes())
        original = json.loads(files["tools"].read_bytes())
        require(
            original == {"mcpServers": {"agentcommittee": {"serverUrl": "http://127.0.0.1:8765/mcp"}}},
            "existing",
            "lab 中已有其他工具设置，不覆盖。可使用独立插件模式。",
        )
        require(not files["worker"].parent.exists(), "existing", "同名通知目录已存在")
        client = str(files["client"])
        require(not any(ch in client for ch in '%!\r\n"'), "path", "客户端目录不适合自动设置")
        plan.update(
            {
                "tools": _json(entry),
                "open_skill": (base / "skills/committee-open/SKILL.md").read_bytes(),
                "hook": _json(
                    {
                        "committee-number": {
                            "PreInvocation": [
                                {"type": "command", "command": f'"{client}" hint', "timeout": 12}
                            ]
                        }
                    }
                ),
                "skill": (root / "plugins" / "codex" / "skills" / "committee" / "SKILL.md")
                .read_text(encoding="utf8")
                .split("\n当前入口是 Codex")[0]
                .rstrip()
                .encode()
                + b"\n",
                "worker": _json(
                    {
                        "command": str(Path(os.environ["SYSTEMROOT"]) / "System32" / "cmd.exe"),
                        "args": ["/d", "/c", client, "listen"],
                        "restart_policy": "on-failure",
                    }
                ),
                "settings": _sidecar_config(_snapshot(files["settings"])),
            }
        )
    old = {k: _snapshot(files[k]) for k in plan}
    if lab or plugins:
        require(
            (not lab or json.loads(old["tools"]) == original)
            and _sidecar_config(old["settings"], worker) == plan["settings"],
            "changed",
            "配置已变，请重试",
        )
    require(
        all(k in ("settings", "tools") or v is None for k, v in old.items()),
        "existing",
        "已有同名文件，不覆盖。可使用独立插件模式。",
    )
    saved = {
        "plugins": plugins,
        "config": str(config.resolve()),
        "root": str(root),
        "old": {k: None if v is None else base64.b64encode(v).decode() for k, v in old.items()},
        "expected": {k: digest(v.decode()) for k, v in plan.items()},
    }
    data.mkdir(parents=True, exist_ok=True)
    with journal.open("xb") as f:
        f.write(_protect(encode(saved).encode()))
    try:
        for k, v in plan.items():
            path = files[k]
            path.parent.mkdir(parents=True, exist_ok=True)
            require(_snapshot(path) == old[k], "changed", "配置已变，请重新核对")
            _write(path, v)
        if plugins:
            catalog.add()
    except Exception:
        restore(root, data, config)
        raise


def _without_worker(current, old, worker=SIDECAR):
    if current == old:
        return old
    doc = json.loads(current or b"{}")
    group = doc.get("sidecars", {})
    if worker not in group:
        return current
    require(
        isinstance(group[worker], dict)
        and set(group[worker]) <= {"schemaVersion", "projectId", "enabled"},
        "modified",
        "通知项目已由其他人编辑，请手动核对。",
    )
    group.pop(worker)
    previous = json.loads(old or b"{}")
    if not group and "sidecars" not in previous:
        doc.pop("sidecars")
    return old if doc == previous else _json(doc)


def _record(root, data, config):
    import win32crypt

    journal = config_file(data, STATE)
    require(journal.is_file() and not journal.is_symlink(), "setup", "本机没有此次登记记录")
    record = json.loads(win32crypt.CryptUnprotectData(journal.read_bytes(), None, None, None, 1)[1])
    require(str(root) == record["root"], "root", "请在当初登记的位置执行撤销")
    files = _scope(root, data, config)
    require(
        record.get("config", str(config.resolve())) == str(config.resolve()),
        "path",
        "客户端目录已变。请在登记时的账户撤销。",
    )
    return record, files


def upgrade(root, data, config, portable):
    """Upgrade owned files only. Keep the original pre-install undo record."""
    from committee.clients.board_setup import _apply

    record, files = _record(root, data, config)
    require(record.get("plugins"), "setup", "请先登记两端插件。")
    files.update(_plugin_files(config))
    journal = config_file(data, STATE)
    original = _snapshot(journal)
    replacements = {"client": _registration(root, portable)}
    replacements.update(
        {"plugin/" + name: (root / "plugins" / "antigravity" / name).read_bytes() for name in AG_FILES}
    )
    plan = []
    for name, value in replacements.items():
        old = _snapshot(files[name])
        require(
            old and digest(old.decode()) == record["expected"].get(name),
            "changed",
            "已有插件文件发生修改，请核对后再升级。",
        )
        plan.append((files[name], old, value))
        record["expected"][name] = digest(value.decode())
    Catalog(root).upgrade()
    _apply([*plan, (journal, original, _protect(encode(record).encode()))])


def restore(root, data, config):
    journal = config_file(data, STATE)
    record, files = _record(root, data, config)
    plugins = record.get("plugins", False)
    if plugins:
        files.update(_plugin_files(config))
    changes = []
    for k, raw in record["old"].items():
        path = files[k]
        current = _snapshot(path)
        old = None if raw is None else base64.b64decode(raw)
        if current == old:
            continue
        if k == "settings":
            old = _without_worker(current, old, BUNDLED_SIDECAR if plugins else SIDECAR)
        else:
            require(
                current is not None and digest(current.decode()) == record["expected"][k],
                "changed",
                "安装后的项目文件有改动，已保留，请核实后重试",
            )
        if current != old:
            changes.append((path, current, old))
    if plugins:
        Catalog(root).remove()
    for path, current, old in sorted(changes, key=lambda item: item[0] != files["settings"]):
        require(_snapshot(path) == current, "changed", "撤销期间配置发生变化，请重试")
        if old is None:
            path.unlink()
        else:
            _write(path, old)
    if "worker" in record["old"]:
        folder = files["worker"].parent
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    if plugins:
        base = config / "plugins" / "committee"
        # Only remove known, empty plugin directories. Leave user additions in place.
        dirs = {
            p
            for path in _plugin_files(config).values()
            for p in path.parents
            if p == base or base in p.parents
        }
        for folder in sorted(dirs, key=lambda p: len(p.parts), reverse=True):
            if folder.is_dir() and not folder.is_symlink() and not any(folder.iterdir()):
                folder.rmdir()
    journal.unlink()


def run(data):
    from committee.clients import board_setup

    require(sys.platform == "win32", "system", "客户端安装器仅用于 Windows")
    portable = bool(getattr(sys, "frozen", False))
    root = (
        Path(sys.executable).resolve().parents[1] if portable else Path(__file__).resolve().parents[2]
    )
    config = Path.home() / ".gemini" / "config"
    print("1. 登记 Codex 和 Antigravity 本地插件（推荐）")
    lab_enabled = not portable and (root / "lab/.agents/mcp_config.json").is_file()
    if lab_enabled:
        print("2. 仅配置 lab 项目进行验证")
    print("3. 撤销上次登记，保留团队数据")
    print("4. 只登记通知程序，插件由你自行安装")
    print("5. 只升级已安装的 Codex 本地插件，保留连线")
    print("6. 在指定本地项目开启 Codex 原生来信唤醒（实验功能）")
    print("7. 撤销指定项目的原生来信唤醒，保留插件和连线")
    if config_file(data, board_setup.STATE).exists():
        print("原生来信单独登记。要完全卸载，请先用 7 撤销已选项目，再用 3。")
    option = input("选择 1 至 7，其他输入不修改 > ").strip()
    if option == "2" and not lab_enabled:
        return
    if option not in {"1", "2", "3", "4", "5", "6", "7"}:
        return
    if option in {"6", "7"}:
        default = "直接回车选择 lab" if lab_enabled else "直接回车取消"
        folder = input(f"本地项目目录（{default}） > ").strip().strip('"')
        if not folder and not lab_enabled:
            return
        project = Path(folder) if folder else root / "lab"
        require(project.is_dir(), "path", "找不到项目目录。")
        print("项目", project.resolve())
        if option == "6":
            print("在 Codex 用户配置登记本机地址，只在选定项目启用实验消息板和 multi_agent_v2。")
            print("项目内的 Codex 聊天可建立订阅，仅已授权的原聊天能收到编号。")
        else:
            print("移除该项目的功能开关。撤销最后一个项目时一并移除本机地址。")
        if input("确认执行请输 Y > ").strip().lower() == "y":
            board_setup.configure(data, project, option == "6")
            print(
                "已更新。新聊天会读取配置。已打开的聊天若仍未接入，可在工作结束后完全退出并重开 Codex，回到原聊天，无需重新配对。"
            )
        return
    if option == "5":
        print("通过 Codex 官方管理器原地更新 Agent Committee。不改 Antigravity 或审批设置。")
        if input("确认执行请输 Y > ").strip().lower() == "y":
            Catalog(root).upgrade()
            print("Codex 插件已更新。重新载入插件后在原聊天核对工具。")
        return
    if option == "3":
        restore(root, data, config)
        print("已撤销本安装器的登记。独立安装的插件请在客户端卸载。")
        return
    print("将登记本机运行路径。不会选择会话、发消息或改变应用审批。")
    if option == "1":
        print("通过 Codex 官方插件管理器登记本地目录 committee-local 和插件 agent-committee。")
        print("将 committee 放入 Antigravity 的本地插件目录，并在全局设置启用 committee/notify。")
    elif option == "2":
        print("仅为 lab 配置项目工具与收件提示，并在 Antigravity 全局设置启用 agentcommittee-local。")
    print("通知组件随 Antigravity 启动时可启动本机团队服务。可在控制台设置中停止服务。")
    if input("确认执行请输 Y > ").strip().lower() != "y":
        return
    install(root, data, config, lab=option == "2", portable=portable, plugins=option == "1")
    if option == "4":
        print("运行路径已登记。请使用 plugins 下的本地插件，并启用 Antigravity 通知组件。")
    else:
        print("已登记。请在两端重新加载插件或重新打开应用，再用 committee 发起连线。")
        print("首次在委员长控制台确认原聊天后，后续收发无需手工传递凭证。")
    print("请保持此目录位置不变。可在控制台的「设置 → 插件」撤销登记。")
