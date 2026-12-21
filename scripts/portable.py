"""Assemble and verify the Windows runtime, offline client entries, docs and notices."""

import os
import re
import sys
from importlib import metadata
from pathlib import Path

from committee import __version__
from scripts.release import PRIVATE, ROOT, archive, inputs

COMMANDS = {
    "Start": "serve",
    "Access": "access",
    "Connect": "setup",
    "Stop": "stop",
    "Demo": "demo --serve",
    "Review": "lab-review",
}
BUNDLE = ROOT / "build/freeze/bundle/AgentCommittee"


def entry(command):
    if command == "open":
        return (
            '@echo off\r\ncd /d "%~dp0"\r\nstart "" /min "%~dp0runtime\\AgentCommittee.exe" open\r\n'
        ).encode("ascii")
    return (
        "@echo off\r\nsetlocal DisableDelayedExpansion\r\nchcp 65001 >nul\r\n"
        'cd /d "%~dp0.."\r\n'
        f'"%~dp0..\\runtime\\AgentCommittee.exe" {command}\r\n'
        'set "_EXIT=%ERRORLEVEL%"\r\n'
        "if not defined COMMITTEE_NONINTERACTIVE pause\r\n"
        "exit /b %_EXIT%\r\n"
    ).encode("ascii")


def notices(source):
    result = {"licenses/Python.txt": (Path(sys.prefix) / "LICENSE_PYTHON.txt").read_bytes()}
    pkgs = [
        line.split("==", 1)[0]
        for line in source["requirements.lock"].decode().splitlines()
        if "==" in line
    ]
    pkgs += ["pyinstaller", "tzdata", "pyyaml", "websockets", "setuptools", "packaging", "colorama"]
    for name in pkgs:
        try:
            package = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            if name in ("colorama", "tzdata", "pyyaml", "websockets"):
                continue
            raise
        notices = []
        for path in package.files or []:
            if ".." in path.parts or not re.match(
                r"^(?:licen[cs]e|copying|notice)(?:$|[-.])", path.name, re.I
            ):
                continue
            if name != "pywin32" and not path.parts[0].endswith(".dist-info"):
                continue
            file = Path(package.locate_file(path))
            if file.is_file() and not file.is_symlink() and file.suffix not in (".py", ".pyc"):
                notices.append(file.read_text(encoding="utf-8", errors="replace"))
        title = f"{name} {package.version}\n"
        result[f"licenses/{name}.txt"] = (title + "\n\n".join(notices)).encode()
    return result


def bundle():
    if (
        sys.platform != "win32"
        or Path(sys.prefix).name.lower() != "quantum"
        or Path(os.environ.get("CONDA_PREFIX", "")) != Path(sys.prefix)
    ):
        raise RuntimeError("请先激活 Windows Conda Quantum")
    if not (BUNDLE / "AgentCommittee.exe").is_file():
        raise RuntimeError("请先执行 python -m scripts.freeze")
    source = inputs()
    selected = {
        k: v
        for k, v in source.items()
        if k.startswith(("plugins/", "docs/", "lab/", "examples/"))
        or k in ("README.md", "AGENT_TEAM_SPEC.md", "requirements.lock")
    }
    selected.update({"tools/" + k + ".cmd": entry(v) for k, v in COMMANDS.items()})
    selected["AgentCommittee.cmd"] = entry("open")
    selected.update(notices(source))
    for path in BUNDLE.rglob("*"):
        if path.resolve() != path or path.is_symlink():
            raise ValueError("Unexpected link in runtime")
        if path.is_dir():
            continue
        rel = path.relative_to(BUNDLE).as_posix()
        content = path.read_bytes()
        if (
            path.suffix.lower() in {".db", ".sqlite", ".sqlite3", ".log", ".key", ".dpapi", ".bak"}
            or not (rel.startswith("_internal/") or rel == "AgentCommittee.exe")
            or PRIVATE.search(content)
            or content.startswith(b"SQLite format 3")
        ):
            raise ValueError("Unexpected runtime data in " + rel)
        if rel.startswith("_internal/committee/") and content != source[rel[len("_internal/") :]]:
            raise ValueError("Outdated runtime asset " + rel)
        selected["runtime/" + rel] = content
    print("Bundled", __version__, len(selected), "files")
    return archive(selected, suffix="portable-win-x64")


if __name__ == "__main__":
    bundle()
