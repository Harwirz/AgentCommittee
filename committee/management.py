"""Explicitly confirmed local administration. None of these actions is a member tool."""

import asyncio
import ctypes
import json
import secrets
import stat
import subprocess
import sys
import time
from pathlib import Path

import anyio
import httpx
from fastapi import Request
from fastapi.responses import JSONResponse

from . import __version__, board_setup, launcher, setup_windows
from .config import Settings
from .errors import Rejected, require
from .panel import origin
from .plugin_catalog import PLUGIN_VERSION, Catalog

PROMPTS = {
    "install": "登记 Codex 本地插件和 Antigravity 插件，在 Antigravity 启用本机通知组件。两端可能需要重新载入插件。",
    "upgrade": "通过官方管理器更新 Codex，并替换本应用登记的 Antigravity 插件文件。保留第三方设置、连线和历史。",
    "remove": "撤销本安装器的插件和通知登记。已有连线与历史保留。项目直达设置独立管理。",
    "enable": "在 Codex 个人配置登记本机地址，只在所选项目打开实验消息板和多智能体功能。不会授予项目信任或重启应用。",
    "disable": "撤销此项目的直达配置。最后一个项目撤销时同时清除本机地址。原聊天保留绑定，已打开的聊天可能仍沿用旧配置。",
    "revoke": "使所有浏览器授权失效。包括本页在内，下次打开都需重新用组长密钥登录。",
    "stop": "停止本机服务。未完成的收发将暂停，原生聊天保持可用。再次运行 Agent Committee 即可启动。",
}


def local_folder(name):
    require(
        type(name) is str
        and 0 < len(name) <= 2048
        and not name.startswith(("\\", "//"))
        and not any(c in name for c in "\0\r\n"),
        "project",
        "请选择本机的项目文件夹。",
    )
    folder = Path(name)
    if sys.platform == "win32":
        require(
            folder.is_absolute()
            and len(folder.drive) == 2
            and ":" not in name[2:]
            and ctypes.windll.kernel32.GetDriveTypeW(folder.anchor) == 3,
            "project",
            "仅支持本机固定磁盘上的绝对路径。",
        )
    require(
        folder.is_absolute() and ".." not in folder.parts and folder.parent != folder,
        "project",
        "请选择本地项目子目录。",
    )
    for path in [*reversed(folder.parents), folder, folder / ".codex", folder / ".codex/config.toml"]:
        if path.exists() or path.is_symlink():
            info = path.lstat()
            require(
                not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
                and not path.is_symlink(),
                "path",
                "请选择实际的本地目录，不能使用链接或重定向目录。",
            )
    require(folder.is_dir() and folder != Path.home(), "project", "找不到本地项目文件夹。")
    return folder.resolve(strict=True)


def choose():
    child = launcher.spawn("choose", capture=True)
    try:
        out, _ = child.communicate(timeout=120)
    except subprocess.TimeoutExpired:
        child.terminate()
        child.communicate(timeout=5)
        raise Rejected("timeout", "选择超时，请重新选择项目。") from None
    require(child.returncode == 0, "project", "无法打开本地选择器，请直接粘贴项目文件夹路径。")
    return {"project": str(local_folder(out.decode("utf-8"))) if out else ""}


def plugin_status(root, config, data):
    result = {
        "registered": (data / setup_windows.STATE).is_file(),
        "codex": None,
        "antigravity": None,
        "available": PLUGIN_VERSION,
        "note": "",
    }
    path = config / "plugins/committee/plugin.json"
    try:
        if path.is_file():
            result["antigravity"] = json.loads(setup_windows._snapshot(path))["version"]
        catalog = Catalog(root)
        current = catalog.installed() if catalog.exists() else None
        if current:
            result["codex"] = current["version"] + ("" if current["enabled"] else "（已停用）")
    except Rejected as exc:
        result["note"] = str(exc)
    except (KeyError, TypeError, OSError, ValueError):
        result["note"] = "无法读取本机插件版本，请在应用中核对。"
    return result


class Administration:
    def __init__(self, panel, directory, lines, channels, access):
        self.panel, self.data, self.lines = panel, directory, lines
        self.channels, self.access = channels, access
        self.portable = bool(getattr(sys, "frozen", False))
        self.root = (
            Path(sys.executable).resolve().parents[1]
            if self.portable
            else Path(__file__).resolve().parents[1]
        )
        self.config = Path.home() / ".gemini/config"
        self.personal = lines.settings == Settings() and sys.platform == "win32"
        self.pending = {}
        self.lock = asyncio.Lock()

    def projects(self):
        items = []
        for name in board_setup.projects(self.data):
            try:
                ok = board_setup.ready(self.data, str(local_folder(name)))
            except (Rejected, OSError, ValueError):
                ok = False
            items.append(dict(project=name, ready=ok))
        return items

    def inflight(self):
        count = 0
        with self.lines.lock:
            for team in self.lines.teams:
                with team.store.transaction(write=False) as db:
                    count += db.execute(
                        "SELECT COUNT(*) FROM delivery WHERE state IN ('delivering','claimed')"
                    ).fetchone()[0]
        return count

    def info(self, detail=True):
        channels = self.channels()
        result = dict(
            version=__version__,
            port=self.panel.port,
            base=self.panel.base,
            warning=self.panel.warning,
            personal=self.personal,
            inflight=self.inflight(),
            projects=self.projects(),
            codex=bool(channels.get("codex")),
            antigravity=bool(channels.get("antigravity")),
        )
        if self.personal and detail:
            result["plugins"] = plugin_status(self.root, self.config, self.data)
        return result

    def preview(self, params):
        operation = params.get("operation")
        require(
            type(operation) is str and operation in {*PROMPTS, "port"}, "operation", "未知设置。", 422
        )
        more = {"port": "port", "enable": "project", "disable": "project"}.get(operation)
        require(
            set(params) == ({"operation", more} if more else {"operation"}),
            "settings",
            "请核对要修改的设置。",
            422,
        )
        note = self.panel.preview(params["port"]) if operation == "port" else PROMPTS[operation]
        if operation in {"enable", "disable", "install", "upgrade", "remove"}:
            require(self.personal, "project", "只有默认本机服务可管理客户端。")
        if operation in {"enable", "disable"}:
            folder = local_folder(params["project"])
            params["project"] = str(folder)
            board_setup.configure(self.data, folder, operation == "enable", preview=True)
            note = str(folder) + "\n" + note
        if operation in {"remove", "stop", "upgrade", "port"}:
            count = self.inflight()
            if count:
                note += f"\n当前有 {count} 条在途或已领取未确认消息，建议等处理完毕。"
        return note

    def apply_local(self, params, token):
        op = params["operation"]
        if op in {"enable", "disable"}:
            folder = local_folder(params["project"])
            board_setup.configure(self.data, folder, op == "enable")
            require(
                board_setup.ready(self.data, str(folder)) == (op == "enable"),
                "project",
                "设置尚未核实，请刷新检查。",
            )
        elif op == "install":
            setup_windows.install(
                self.root, self.data, self.config, lab=False, portable=self.portable, plugins=True
            )
        elif op == "upgrade":
            setup_windows.upgrade(self.root, self.data, self.config, self.portable)
        elif op == "remove":
            setup_windows.restore(self.root, self.data, self.config)
        elif op == "revoke":
            self.access.forget_all()
        else:
            raise Rejected("operation", "无效操作。")

    async def handle(self, action, params, token, admin, stop):
        require(isinstance(params, dict), "invalid", "需要设置参数。", 422)
        async with self.lock:
            require(not token or self.access.authorized(token), "unauthorized", "请重新登录。", 401)
            if action == "choose":
                require(self.personal and not params, "project", "无法选择本机项目。")
                return await anyio.to_thread.run_sync(choose)
            now = time.monotonic()
            self.pending = {k: v for k, v in self.pending.items() if v[0] > now}
            if action == "preview":
                note = await anyio.to_thread.run_sync(self.preview, params)
                rid = secrets.token_hex(16)
                if len(self.pending) >= 32:
                    self.pending.pop(next(iter(self.pending)))
                self.pending[rid] = (now + 180, token, params, note)
                return {"request_id": rid, "summary": note}
            require(
                action == "apply"
                and set(params) == {"request_id"}
                and type(params["request_id"]) is str,
                "settings",
                "请先预览要修改的设置。",
                422,
            )
            saved = self.pending.pop(params["request_id"], None)
            require(saved and saved[1] == token, "expired", "确认已过期，请重新预览。")
            _, _, values, note = saved
            require(
                await anyio.to_thread.run_sync(self.preview, values) == note,
                "changed",
                "在途工作或设置已变化，请重新核对。",
            )
            op = values["operation"]
            if op == "port":
                await self.panel.change(values["port"], admin, self.lines.service_id, self.access)
                return {"url": origin(self.panel.port) + "/"}
            if op == "stop":
                require(stop is not None, "service", "此服务不能通过网页停止。")
                stop()
            else:
                await anyio.to_thread.run_sync(self.apply_local, values, token)
            return {"done": op}

    def routes(self, api, admin, stop):
        @api.get("/api/settings")
        def settings(compact: bool = False):
            try:
                return self.info(not compact)
            except (Rejected, OSError, ValueError, KeyError, TypeError):
                return JSONResponse({"message": "读取本机设置失败，请核实登记文件。"}, 409)

        @api.post("/api/settings/{action}")
        async def update_settings(action: str, request: Request):
            try:
                return await self.handle(
                    action, await request.json(), request.scope.get("committee.browser"), admin, stop
                )
            except Rejected as exc:
                return JSONResponse(exc.public(), exc.status)
            except (
                ValueError,
                OSError,
                KeyError,
                TypeError,
                RuntimeError,
                httpx.HTTPError,
                subprocess.SubprocessError,
            ):
                return JSONResponse({"message": "操作未完成，请核对项目路径、端口和客户端配置。"}, 409)
