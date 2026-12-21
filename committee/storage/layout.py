"""The installed client's stable command path is independent of the team's data layout."""

import ctypes
import json
import os
import re
import secrets
import stat
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from ..errors import Rejected, require

GUARD = b"Agent Committee: managed account, use version 0.8 or later.\n"
LINE = re.compile(r"L-[0-9a-f]{24}")
RULES = "委员会议事准则.md"


def checked(base, path):
    """Do not follow a link, mount point or Windows junction inside managed data."""
    base, path = Path(base).absolute(), Path(path).absolute()
    require(path.is_relative_to(base) and ".." not in path.parts, "path", "目录超出本机项目范围。")
    node = base
    for part in ("", *path.relative_to(base).parts):
        node = node / part
        try:
            info = node.lstat()
        except FileNotFoundError:
            continue
        require(
            not stat.S_ISLNK(info.st_mode)
            and not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            and (not stat.S_ISREG(info.st_mode) or info.st_nlink == 1),
            "path",
            "数据目录中存在文件链接或重定向，请检查目录。",
        )
    return path


def atomic(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name("." + path.name + "." + secrets.token_hex(12) + ".tmp")
    try:
        with temp.open("xb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def protect(raw):
    import win32crypt

    return win32crypt.CryptProtectData(raw, "Agent Committee", None, None, None, 1)


def reveal(raw):
    import pywintypes
    import win32crypt

    try:
        return win32crypt.CryptUnprotectData(raw, None, None, None, 1)[1]
    except pywintypes.error as exc:
        raise Rejected("credential", "无法用当前 Windows 账户解锁，请保留备份并用原账户恢复。") from exc


def new_key():
    return "acl_" + secrets.token_urlsafe(32)


@dataclass(frozen=True)
class Layout:
    legacy: Path

    def __post_init__(self):
        require(
            bool(re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", self.legacy.name)), "path", "项目目录标识无效。"
        )

    @property
    def root(self):
        return self.legacy.parent

    def area(self, category):
        return checked(self.root, self.root / category / self.legacy.name)

    @property
    def project(self):
        return self.area("projects")

    @property
    def config(self):
        return self.area("config")

    @property
    def credentials(self):
        return self.area("credentials")

    @property
    def backup(self):
        return self.area("backups")

    @property
    def index(self):
        return checked(self.project, self.project / "index.sqlite3")

    @property
    def active(self):
        return self.index.is_file() and checked(self.project, self.project / "ready.json").is_file()

    def line_dir(self, line):
        require(isinstance(line, str) and LINE.fullmatch(line), "line", "连线编号无效。")
        return checked(self.project, self.project / "lines" / line)

    def key(self, purpose):
        file = checked(self.credentials, self.credentials / (purpose + ".dpapi"))
        value = reveal(file.read_bytes()).decode("ascii")
        require(re.fullmatch("acl_[a-zA-Z0-9_-]{43}", value), "credential", "本机凭证无效。")
        return value

    def write_key(self, purpose, value):
        file = checked(self.credentials, self.credentials / (purpose + ".dpapi"))
        raw = protect(value.encode("ascii"))
        require(reveal(raw) == value.encode("ascii"), "credential", "凭证恢复检查失败。")
        atomic(file, raw)

    def log(self, event, **counts):
        # Fixed field names and integers only. Never store paths, addresses or content.
        require(
            re.fullmatch("[a-z_]+", event) and all(type(v) is int for v in counts.values()),
            "log",
            "无效运行记录。",
        )
        file = checked(self.root, self.root / "logs" / (self.legacy.name + ".jsonl"))
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("a", encoding="utf8") as writer:
            writer.write(json.dumps(dict(at=int(time.time()), event=event, **counts)) + "\n")

    def reset(self):
        """The caller holds the exclusive service lock. The binding key stays untouched."""
        import sqlite3
        from contextlib import closing

        require(self.active, "layout", "请先使用新版启动器完成升级。")
        self.key("storage")
        previous = self.key("leader")
        self.write_key("leader", new_key())
        try:
            with closing(sqlite3.connect(self.index)) as db, db:
                db.execute("DELETE FROM browser_keys")
        except BaseException:
            self.write_key("leader", previous)
            raise
        self.log("login_reset")


def managed(data):
    if data.parent.name == "AgentCommittee" and re.fullmatch("[a-z][a-z0-9_-]{0,39}", data.name):
        layout = Layout(data)
        if layout.active:
            return layout
    return None


def config_file(data, name):
    layout = managed(data)
    if not layout:
        return data / name
    folder = layout.credentials if name.endswith(".dpapi") else layout.config
    return checked(folder, folder / name)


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
