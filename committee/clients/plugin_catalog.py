"""Use the local Codex plugin manager. Never edit the application's own files."""

import json
import os
import subprocess
from pathlib import Path

from committee.clients import desktop
from committee.errors import Rejected, require

NAME = "committee-local"
PLUGIN = "agent-committee@" + NAME
# A service-only patch must not invalidate the user's installed desktop plugin.
PLUGIN_VERSION = "0.6.0"


class Catalog:
    def __init__(self, root):
        self.root = (root / "plugins").resolve()
        self.program = desktop.codex_program()
        require(self.program, "client", "请打开 Codex 桌面端后重试，未找到对应的官方插件管理器。")

    def run(self, *args, read=False):
        try:
            proc = subprocess.run(
                [self.program, "plugin", *args, *(["--json"] if read else [])],
                cwd=self.root,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                check=True,
            )
            if read:
                return json.loads(proc.stdout)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise Rejected("plugin", "Codex 插件管理器未完成操作，请检查应用版本和插件状态。") from exc

    def exists(self):
        catalogs = self.run("marketplace", "list", read=True)["marketplaces"]
        matching = [c for c in catalogs if c.get("name") == NAME]
        require(
            not matching or len(matching) == 1 and Path(matching[0]["root"]).resolve() == self.root,
            "catalog",
            "同名插件目录已指向其他来源，未覆盖。",
        )
        return bool(matching)

    def installed(self):
        items = self.run("list", "-m", NAME, read=True)["installed"]
        if not items:
            return None
        require(
            len(items) == 1
            and items[0]["pluginId"] == PLUGIN
            and Path(items[0]["source"]["path"]).resolve() == self.root / "codex"
            and items[0]["version"]
            in {
                "0.2.0",
                "0.3.0",
                "0.3.1",
                "0.4.0",
                "0.5.0",
                "0.5.1",
                "0.5.2",
                "0.5.3",
                "0.5.4",
                PLUGIN_VERSION,
            },
            "catalog",
            "已登记的插件版本或来源有变化，请先核对。",
        )
        return items[0]

    def check_free(self):
        require(not self.exists(), "catalog", "已有同名插件目录，未覆盖。请核实是否已单独安装。")

    def add(self):
        self.check_free()
        self.run("marketplace", "add", str(self.root))
        require(self.exists() and not self.installed(), "catalog", "安装前已有同名插件。")
        self._enable()

    def upgrade(self):
        require(self.exists(), "catalog", "请先登记本地 Codex 插件。")
        current = self.installed()
        require(current and current["enabled"], "plugin", "仅支持更新已启用的同一来源插件。")
        # Local catalogs can expose the new version before a rebuild of the
        # same version has reached the cache. Official add also refreshes it.
        self._enable()

    def _enable(self):
        added = self.run("add", PLUGIN, read=True)
        current = self.installed()
        require(
            added["pluginId"] == PLUGIN
            and current
            and current["enabled"]
            and current["version"] == PLUGIN_VERSION,
            "plugin",
            "Codex 未能启用新版插件，请核对本地目录和版本。",
        )
        require(
            self.verified_cache(), "plugin", "无法确认 Codex 已加载本地插件的最新文件，请在应用中核对。"
        )

    def verified_cache(self):
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        cache = home / "plugins/cache" / NAME / "agent-committee" / PLUGIN_VERSION
        try:
            return (
                not (cache / "hooks/hooks.json").exists()
                and (cache / "assets/logo.svg").read_bytes()
                == (self.root / "codex/assets/logo.svg").read_bytes()
                and all(
                    json.loads((cache / name).read_bytes())
                    == json.loads((self.root / "codex" / name).read_bytes())
                    for name in (".mcp.json", ".codex-plugin/plugin.json")
                )
                and all(
                    (cache / name).read_text("utf8") == (self.root / "codex" / name).read_text("utf8")
                    for name in ("skills/committee/SKILL.md", "skills/committee-open/SKILL.md")
                )
            )
        except (OSError, ValueError):
            return False

    def remove(self):
        if not self.exists():
            return
        if self.installed():
            self.run("remove", PLUGIN)
        if self.exists() and not self.installed():
            self.run("marketplace", "remove", NAME)
        require(not self.exists(), "catalog", "Codex 未能移除此本地插件目录。")
