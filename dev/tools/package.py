"""Run the Windows release checks, stage a clean product and preserve the previous release."""

import argparse
import re
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

from committee import __version__
from dev.tools import freeze, portable, release, smoke
from dev.tools.paths import RELEASE, ROOT, WORK, local, quantum


def verify(folder: Path, *, revision=None):
    """Check the archive, digest, release notes and every file in the unpacked product."""
    folder = local(folder, folder)
    candidates = list(folder.glob("AgentCommittee-*-windows-x64.zip"))
    if len(candidates) != 1:
        raise ValueError("发行区应只有一个 Windows 压缩包。")
    package = local(candidates[0], folder)
    match = re.fullmatch(r"AgentCommittee-(\d+\.\d+\.\d+)-windows-x64\.zip", package.name)
    if not match:
        raise ValueError("未知的发行包名称。")
    version = match[1]
    root = folder / portable.NAME
    expected = {root.name, package.name, "README.md", "SHA256SUMS.txt"}
    if {p.name for p in folder.iterdir()} != expected:
        raise ValueError("发行区中出现未登记内容，已保留原文件。")
    sha = release.digest(package)
    digest = local(folder / "SHA256SUMS.txt", folder).read_text(encoding="ascii")
    notes = local(folder / "README.md", folder).read_text(encoding="utf8")
    if digest.strip() != f"{sha}  {package.name}" or sha not in notes or f"v{version}" not in notes:
        raise ValueError("发行说明、压缩包和校验文件不一致。")
    if revision and (version != __version__ or revision not in notes):
        raise ValueError("发行区和待发布提交不一致。")
    expected_top = portable.TOP
    # Historical releases predate the project license and must be archived byte-for-byte.
    if tuple(map(int, version.split("."))) < (1, 2, 2):
        expected_top = expected_top - {"LICENSE"}
    if {p.name for p in local(root, folder).iterdir()} != expected_top:
        raise ValueError("程序目录结构异常。")
    files = {}
    for path in root.rglob("*"):
        if local(path, root).is_file():
            files[path.relative_to(folder).as_posix()] = path
        elif not any(path.iterdir()):
            raise ValueError(f"发行区多出空目录 {path.name}")
    included = {p.relative_to(root).as_posix() for p in files.values()}
    if (
        not {
            "AgentCommittee.exe",
            "README.txt",
            "runtime/AgentCommittee.exe",
            "runtime/licenses/Python.txt",
        }
        <= included
    ):
        raise ValueError("程序或运行许可不完整。")
    with zipfile.ZipFile(package) as z:
        names = z.namelist()
        if len(set(x.casefold() for x in names)) != len(names) or set(names) != set(files):
            raise ValueError("压缩包和解压目录文件清单不一致。")
        for name in names:
            parts = PurePosixPath(name).parts
            data = z.read(name)
            portable.validate("/".join(parts[1:]), data)
            if files[name].read_bytes() != data:
                raise ValueError(f"解压目录中的文件已被修改 {name}")
    if revision:
        if not set(release.PLUGINS) <= included:
            raise ValueError("插件不完整。")
        if (root / "LICENSE").read_bytes() != release.inputs(("LICENSE",))["LICENSE"]:
            raise ValueError("便携包的项目许可证与源码不一致。")
        if revision not in (root / "README.txt").read_text(encoding="utf-8-sig"):
            raise ValueError("安装包与发行说明记录的源码提交不同。")
    print("Verified distribution", version, len(files), "files", sha, flush=True)
    return version


def promote(stage, revision, *, root=ROOT):
    """Move only validated trees below this workspace. Never merge two versions in place."""
    stage = local(stage, root / "dev/work")
    if stage.parent != root / "dev/work" or not stage.name.startswith("candidate-"):
        raise ValueError("请使用独立候选目录。")
    target = local(root / "release", root)
    new = verify(stage, revision=revision)
    saved = None
    if target.exists():
        previous = verify(target)
        if tuple(map(int, previous.split("."))) >= tuple(map(int, new.split("."))):
            raise ValueError("当前版本已发布或高于候选版本，请先核对版本号。")
        stamp = datetime.fromtimestamp((target / "README.md").stat().st_mtime)
        saved = local(root / "dev/archive/releases" / stamp.date().isoformat() / ("v" + previous), root)
        if saved.exists():
            raise FileExistsError("已有同版本历史目录，已保留原发行区。")
        saved.parent.mkdir(parents=True, exist_ok=True)
        target.rename(saved)
    try:
        stage.rename(target)
    except OSError:
        if saved is not None and not target.exists():
            saved.rename(target)
        raise
    if saved is not None:
        print("Previous version archived", saved)
    return target


def checks():
    """Do not advance to the release folder after a partial or skipped test run."""
    from xml.etree import ElementTree

    report = local(WORK / "logs/release-tests.xml")
    report.parent.mkdir(parents=True, exist_ok=True)
    scope = ["committee", "dev/tests", "dev/tools", "dev/exercises"]
    for command in (
        ["dev.tools.lock", "--check"],
        ["ruff", "check", *scope],
        ["ruff", "format", "--check", *scope],
        ["pytest", "-q", "--tb=short", "--junitxml", str(report)],
    ):
        subprocess.run([sys.executable, "-m", *command], cwd=ROOT, check=True)
    suites = ElementTree.parse(report).getroot()
    cases = suites.findall(".//testcase")
    if not cases or suites.findall(".//skipped"):
        raise RuntimeError("有未执行的测试，请先核对发布环境。")
    return len(cases)


def build():
    files = release.inputs()
    release.check_documentation(files)
    revision = release.snapshot(files)
    if RELEASE.exists() and verify(RELEASE) == __version__:
        verify(RELEASE, revision=revision)
        print("This build already exists. Use --verify to repeat the extraction test.")
        return
    passed = checks()
    release.source(files)
    freeze.freeze()
    with tempfile.TemporaryDirectory(dir=local(WORK), prefix="candidate-") as tmp:
        stage = Path(tmp)
        package = portable.build(stage, revision, passed)
        smoke.verify(package)
        if release.inputs() != files or release.snapshot(files) != revision:
            raise RuntimeError("验证期间源码发生改变，保留原发行区。")
        promote(stage, revision)
    verify(RELEASE, revision=revision)
    print("Ready", RELEASE / portable.ZIP)


def main():
    quantum()
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--verify", action="store_true", help="Verify the current product without replacing it"
    )
    args = parser.parse_args()
    if args.verify:
        verify(RELEASE, revision=release.published_revision(RELEASE / portable.ZIP))
        smoke.verify(RELEASE / portable.ZIP)
    else:
        build()


if __name__ == "__main__":
    main()
