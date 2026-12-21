"""Produce an offline Windows runtime using the current Quantum interpreter."""

import os
import subprocess
import sys

from dev.tools import windows
from dev.tools.paths import FREEZE, ROOT, local, quantum

EXCLUDE = (
    "dev",
    "_pytest",
    "pygments",
    "wheel",
    "setuptools",
    "importlib_resources",
    "requests",
    "urllib3",
    "charset_normalizer",
    "websockets",
    "yaml",
    "matplotlib",
    "scipy",
    "numpy",
    "IPython",
    "notebook",
    "pandas",
    "pytest",
    "torch",
    "tensorflow",
    "cv2",
    "playwright",
    "django",
    "psycopg",
    "PIL",
    "PyQt5",
    "PyQt6",
    "PySide2",
    "PySide6",
    "boto3",
    "transformers",
    "sklearn",
    "grpc",
    "jupyter",
    "fsspec",
    "sphinx",
    "socksio",
    "trio",
    "uvloop",
    "jupyter_client",
)


def verify_modules(target):
    """Inspect the compiled archive as well as the visible runtime files."""
    from PyInstaller.archive.readers import CArchiveReader

    reader = CArchiveReader(str(target))
    modules = reader.open_embedded_archive("PYZ.pyz").toc
    excluded = {"pytest", "_pytest", "dev", "tests", "playwright", "pip", "ruff"}
    unexpected = [name for name in modules if name.split(".")[0] in excluded]
    if unexpected or "committee.__main__" not in modules:
        raise ValueError(f"Unexpected runtime module list {unexpected}")
    print("Checked", len(modules), "embedded Python modules")


def freeze():
    quantum()
    work = local(FREEZE)
    if work.resolve() != work or (
        work.exists() and any(p.resolve() != p or p.is_symlink() for p in work.rglob("*"))
    ):
        raise RuntimeError("构建目录存在链接，请先核对。")
    work.mkdir(parents=True, exist_ok=True)
    windows.build(work)
    os.environ["PYINSTALLER_CONFIG_DIR"] = str(work / "cache")
    args = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--onedir",
        "--noupx",
        "--icon",
        str(work / "committee.ico"),
        "--version-file",
        str(work / "version.txt"),
        "--name",
        "AgentCommittee",
        "--distpath",
        str(work / "bundle"),
        "--workpath",
        str(work / "work"),
        "--specpath",
        str(work),
        "--paths",
        str(ROOT),
        "--log-level",
        "WARN",
        "--hidden-import",
        "uvicorn.loops.asyncio",
        "--hidden-import",
        "uvicorn.protocols.http.h11_impl",
        "--hidden-import",
        "uvicorn.lifespan.on",
        "--hidden-import",
        "win32crypt",
        "--hidden-import",
        "anyio._backends._asyncio",
        "--hidden-import",
        "pywintypes",
        "--copy-metadata",
        "mcp",
        "--copy-metadata",
        "anyio",
    ]
    for name in ("schema", "ui"):
        args.extend(["--add-data", f"{ROOT / 'committee' / name};committee/{name}"])
    for module in EXCLUDE:
        args.extend(["--exclude-module", module])
    subprocess.run([*args, str(ROOT / "dev/tools/windows_app.py")], cwd=ROOT, check=True)
    target = work / "bundle" / "AgentCommittee" / "AgentCommittee.exe"
    verify_modules(target)
    subprocess.run([target, "--help"], cwd=target.parent, check=True, stdout=subprocess.DEVNULL)
    print("Build ready", target)


if __name__ == "__main__":
    freeze()
