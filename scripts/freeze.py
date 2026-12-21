"""Produce an offline Windows runtime using the current Quantum interpreter."""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXCLUDE = (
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


def freeze():
    if (
        sys.platform != "win32"
        or Path(sys.prefix).name.lower() != "quantum"
        or (Path(os.environ.get("CONDA_PREFIX", "")) != Path(sys.prefix))
    ):
        raise RuntimeError("请先激活 Windows 版 Conda Quantum")
    work = ROOT / "build" / "freeze"
    if work.resolve() != work or (
        work.exists() and any(p.resolve() != p or p.is_symlink() for p in work.rglob("*"))
    ):
        raise RuntimeError("构建目录存在链接，请先核对。")
    work.mkdir(parents=True, exist_ok=True)
    os.environ["PYINSTALLER_CONFIG_DIR"] = str(work / "cache")
    args = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--onedir",
        "--noupx",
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
    subprocess.run([*args, str(ROOT / "scripts" / "windows_app.py")], cwd=ROOT, check=True)
    target = work / "bundle" / "AgentCommittee" / "AgentCommittee.exe"
    subprocess.run([target, "--help"], cwd=target.parent, check=True, stdout=subprocess.DEVNULL)
    print("Build ready", target)


if __name__ == "__main__":
    freeze()
