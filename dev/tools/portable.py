"""Assemble only the installed application. No lab, source tree or operator profile."""

import re
import sys
from importlib import metadata
from pathlib import Path

from committee import __version__
from dev.tools.paths import FREEZE, ROOT, local
from dev.tools.release import PLUGINS, archive, canonical, check_content, digest, history, inputs

NAME = "AgentCommittee"
ZIP = f"{NAME}-{__version__}-windows-x64.zip"
BUNDLE = FREEZE / "bundle" / NAME
TOP = {"AgentCommittee.exe", "LICENSE", "README.txt", "plugins", "runtime"}
OMIT_RUNTIME = re.compile(r"(^|/)(?:benchmarks|samples|examples|tests?)/|/tcltest-[^/]+\.tm$", re.I)


def notices():
    result = {"runtime/licenses/Python.txt": (Path(sys.prefix) / "LICENSE_PYTHON.txt").read_bytes()}
    pkgs = [
        line.split("==", 1)[0]
        for line in (ROOT / "dev/dependencies/requirements.lock")
        .read_text(encoding="utf8")
        .splitlines()
        if "==" in line
    ]
    pkgs += ["pyinstaller", "tzdata", "packaging", "colorama"]
    for name in pkgs:
        package = metadata.distribution(name)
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
        if not notices:
            raise ValueError(f"Missing license for {name}")
        title = f"{name} {package.version}\n"
        result[f"runtime/licenses/{name}.txt"] = (title + "\n\n".join(notices)).encode()
    return result


def validate(name, content):
    check_content(name, content)
    if name in ("AgentCommittee.exe", "runtime/AgentCommittee.exe", "LICENSE", "README.txt", *PLUGINS):
        return
    if re.fullmatch(r"runtime/licenses/[\w.+-]+\.txt", name):
        return
    if (
        not name.startswith("runtime/_internal/")
        or OMIT_RUNTIME.search(name)
        or Path(name).suffix.lower()
        in {".cmd", ".bat", ".ps1", ".psm1", ".py", ".pyc", ".pyw", ".vbs", ".exe", ".toml", ".sh"}
        or "/__pycache__/" in name.lower()
        or re.search(r"(?i)/(?:dev|lab|demo|output|artifacts|\.git|\.codex|credentials|backups)/", name)
        or (name.lower().endswith(".pem") and name != "runtime/_internal/certifi/cacert.pem")
    ):
        raise ValueError("Unexpected distribution file " + name)


def assembled(revision):
    selected = inputs((*PLUGINS, "LICENSE"))
    selected.update(notices())
    selected["AgentCommittee.exe"] = local(FREEZE / "AgentCommittee.exe").read_bytes()
    readme = (ROOT / "dev/windows/README.txt").read_text(encoding="utf8")
    selected["README.txt"] = (
        readme.format(version=__version__, revision=revision).replace("\n", "\r\n").encode("utf-8-sig")
    )
    assets = inputs(
        (
            "committee/schema/*.sql",
            "committee/ui/*.js",
            "committee/ui/*.css",
            "committee/ui/*.svg",
            "committee/ui/*.html",
        )
    )
    for path in local(BUNDLE).rglob("*"):
        if local(path, BUNDLE).is_dir():
            continue
        rel = path.relative_to(BUNDLE).as_posix()
        if OMIT_RUNTIME.search(rel):
            continue
        data = path.read_bytes()
        if rel.startswith("_internal/committee/") and canonical(rel, data) != assets.pop(
            rel[len("_internal/") :], None
        ):
            raise ValueError("Outdated runtime asset " + rel)
        selected["runtime/" + rel] = data
    if assets or "runtime/AgentCommittee.exe" not in selected:
        raise ValueError("Incomplete runtime. Rebuild the application.")
    for name, content in selected.items():
        validate(name, content)
    return selected


def build(stage, revision, passed):
    files = assembled(revision)
    folder = stage / NAME
    folder.mkdir()
    for name, content in files.items():
        file = folder / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)
    package = archive(files, stage / ZIP, NAME)
    sha = digest(package)
    (stage / "SHA256SUMS.txt").write_text(f"{sha}  {ZIP}\n", encoding="ascii", newline="\n")
    day, changes = history()
    (stage / "README.md").write_text(
        f"""# Agent Committee v{__version__}

Windows x64 · {day} · 本地构建 · 未签名

**在这台电脑上使用**　打开 [AgentCommittee](AgentCommittee/) 文件夹，双击 [AgentCommittee.exe](AgentCommittee/AgentCommittee.exe)。已有服务在运行时会复用它。切换版本前，在原控制台「设置」中停止旧服务。

**分发与核验**　仅取 [Windows 压缩包]({ZIP}) 和 [SHA256SUMS.txt](SHA256SUMS.txt)。下载后在 PowerShell 中运行 `Get-FileHash .\\{ZIP}`，与校验文件首列比对，再完整解压。

## 本版变化

{changes}

## 构建记录

- 自动测试通过 {passed} 项，无跳过。另在隔离环境验证解压、双端插件登记与撤销、重启和导出。
- 源码提交 `{revision}`
- 压缩包大小 {package.stat().st_size:,} 字节
- SHA-256 `{sha}`
- [使用说明](AgentCommittee/README.txt) · [项目许可](AgentCommittee/LICENSE) · [第三方许可](AgentCommittee/runtime/licenses/)

个人数据保留在原 Windows 账户下，不随压缩包分发。校验值用于检查文件完整性，未包含发布者签名。
""",
        encoding="utf8",
        newline="\n",
    )
    return package
