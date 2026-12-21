"""The checkout, disposable build area and live distribution have distinct roles."""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / "dev/work"
RELEASE = ROOT / "release"
ARCHIVE = ROOT / "dev/archive"
FREEZE = WORK / "build/freeze"


def local(path: Path, under: Path = ROOT) -> Path:
    """Refuse links and path traversal even when a target does not exist yet."""
    if not path.is_absolute() or ".." in path.parts or not path.is_relative_to(under):
        raise ValueError(f"目录不在预期位置 {path}")
    if path.resolve() != path or any(
        parent.is_symlink() for parent in (path, *path.parents) if parent.is_relative_to(under)
    ):
        raise ValueError(f"请核对目录链接 {path}")
    return path


def quantum():
    if (
        sys.platform != "win32"
        or Path(sys.prefix).name.lower() != "quantum"
        or Path(os.environ.get("CONDA_PREFIX", "")) != Path(sys.prefix)
    ):
        raise RuntimeError("请先激活 Windows 版 Conda Quantum")
    if not __debug__:
        raise RuntimeError("请取消 Python 优化选项，保留验收断言。")
