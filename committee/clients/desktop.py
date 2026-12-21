"""Windows peer checks. Only the process owning this loopback connection is consulted."""

import os
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from committee.adapters import uuid_address as conversation
from committee.errors import Rejected, require
from committee.protocol import Identity as Identity


def is_codex(path: Path):
    # A PATH entry named codex.exe is insufficient. Require the Store desktop package.
    apps = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "WindowsApps"
    return (
        path.parent.parent.parent.parent == apps
        and path.parent.parent.parent.match("OpenAI.Codex_*__2p2nqsd0c76g0")
        and path.parts[-3:] == ("app", "resources", "codex.exe")
    )


def codex_program():
    path = shutil.which("codex.exe") if sys.platform == "win32" else None
    if path and is_codex(Path(path)):
        return path
    # Prefer the single running desktop executable if the app is not on PATH.
    if sys.platform == "win32":
        import psutil

        paths = set()
        for process in psutil.process_iter(["name"]):
            if str(process.info["name"]).lower() == "codex.exe":
                try:
                    image = Path(process.exe())
                    if is_codex(image):
                        paths.add(str(image))
                except (psutil.Error, OSError):
                    continue
        if len(paths) == 1:
            return paths.pop()
    return None


def client_type(address, port):
    if sys.platform != "win32" or not address or address[0] != "127.0.0.1":
        return None
    import psutil

    try:
        local = ("127.0.0.1", port)
        owners = {
            c.pid
            for c in psutil.net_connections(kind="tcp4")
            if c.laddr == tuple(address) and c.raddr == local and c.status == psutil.CONN_ESTABLISHED
        }
        if len(owners) != 1 or None in owners:
            return None
        path = Path(psutil.Process(owners.pop()).exe())
        matches = [name for name, profile in CLIENTS.items() if profile.matches(path)]
        if len(matches) == 1:
            return matches[0]
    except (KeyError, psutil.Error, OSError, ValueError):
        pass
    return None


def codex_thread(meta):
    # Only the client-supplied transport field is usable. Ordinary tool arguments
    # never select the sender. Session and window fields vary across app versions.
    require(meta and isinstance(meta.get("threadId"), str), "identity", "缺少原生聊天标识", 403)
    return conversation(meta["threadId"])


def is_antigravity(path):
    for base in (Path(os.environ["LOCALAPPDATA"]) / "Programs", Path(os.environ["PROGRAMFILES"])):
        root = base / "Antigravity"
        if path in (root / "Antigravity.exe", root / "resources" / "bin" / "language_server.exe"):
            return True
    return False


def antigravity_thread(meta):
    key = "antigravity.google/"
    target = conversation(meta.get(key + "conversation_id"))
    require(meta.get(key + "root_conversation_id") == target, "identity", "只接受原生顶层聊天", 403)
    return target


@dataclass(frozen=True)
class DesktopClient:
    matches: Callable[[Path], bool]
    thread: Callable[[dict], str]


CLIENTS = {
    "codex": DesktopClient(is_codex, codex_thread),
    "antigravity": DesktopClient(is_antigravity, antigravity_thread),
}


def identify(address, port, meta):
    """Bind the app owning this exact socket to its per-call native metadata."""
    app = client_type(address, port)
    if app in CLIENTS:
        return Identity(app, CLIENTS[app].thread(meta))
    raise Rejected("desktop", "未确认调用方为受支持的桌面应用，请使用手动收件", 403)
