"""Build a source snapshot and shared archive primitives without including local user state."""

import hashlib
import io
import json
import posixpath
import re
import subprocess
import tempfile
import zipfile
from datetime import date
from pathlib import Path, PurePosixPath

from committee import __version__
from dev.tools.paths import ROOT, WORK, local, quantum

PLUGINS = (
    "plugins/.agents/plugins/marketplace.json",
    "plugins/codex/.codex-plugin/plugin.json",
    "plugins/codex/.mcp.json",
    "plugins/codex/assets/logo.svg",
    "plugins/codex/skills/committee/SKILL.md",
    "plugins/codex/skills/committee/agents/openai.yaml",
    "plugins/codex/skills/committee-open/SKILL.md",
    "plugins/codex/skills/committee-open/agents/openai.yaml",
    "plugins/antigravity/plugin.json",
    "plugins/antigravity/mcp_config.json",
    "plugins/antigravity/hooks.json",
    "plugins/antigravity/assets/logo.svg",
    "plugins/antigravity/scripts/notify.cmd",
    "plugins/antigravity/sidecars/notify/sidecar.json",
    "plugins/antigravity/skills/committee/SKILL.md",
    "plugins/antigravity/skills/committee-open/SKILL.md",
)
FILES = (
    ".gitattributes",
    ".gitignore",
    ".github/ISSUE_TEMPLATE/*.md",
    ".github/PULL_REQUEST_TEMPLATE.md",
    "LICENSE",
    "README.md",
    "CONTRIBUTING.md",
    "CHANGELOG.md",
    "SECURITY.md",
    "pyproject.toml",
    "AgentCommittee.cmd",
    "scripts/*.cmd",
    "committee/*.py",
    "committee/storage/*.py",
    "committee/console/*.py",
    "committee/clients/*.py",
    "committee/schema/*.sql",
    "committee/ui/*.html",
    "committee/ui/*.css",
    "committee/ui/*.js",
    "committee/ui/*.svg",
    *PLUGINS,
    "docs/*.md",
    "docs/design/*.md",
    "dev/README.md",
    "dev/__init__.py",
    "dev/*.cmd",
    "dev/tests/*.py",
    "dev/tools/*.py",
    "dev/windows/launcher.c",
    "dev/windows/launcher.rc",
    "dev/windows/README.txt",
    "dev/commands/*.cmd",
    "dev/exercises/*.py",
    "dev/exercises/controls.js",
    "dev/dependencies/*.lock",
    "dev/lab/.agents/mcp_config.json",
    "dev/lab/.codex/config.toml",
    "dev/lab/mean.py",
    "dev/lab/Check.ps1",
    "dev/lab/README.md",
    "dev/lab/EXERCISE.md",
    "dev/examples/settings.json",
    "dev/examples/antigravity/sidecar.json.example",
    "dev/records/*.md",
    "dev/records/evidence/report.json",
    "dev/records/evidence/native.json",
    "dev/records/evidence/relay.json",
    "dev/records/evidence/console.png",
    "dev/records/evidence/monitor.png",
    "dev/records/evidence/message-approval.png",
    "dev/records/evidence/message-approval-mobile.png",
    "dev/records/evidence/rules.png",
    *(
        f"dev/records/evidence/{member}-writes/{artifact}"
        for member in ("codex", "antigravity")
        for artifact in ("mean.py", "checks.py", "before.json", "after.json", "review.json")
    ),
)
PRIVATE = re.compile(
    rb"(?<![A-Za-z0-9])ac[pltwbn]_[A-Za-z0-9_-]{16,}|ac[pltwbn]_[A-Za-z0-9_-]{32,64}(?![A-Za-z0-9_-])"
)


def evidence():
    from dev.exercises.demo import build

    # Only export the explicitly named non-sensitive outputs from a fresh simulation.
    out = local(WORK / "simulation")
    with tempfile.TemporaryDirectory(prefix="committee-evidence-") as temporary:
        directory = Path(temporary)
        team, report = build(directory)
        state = team.state()
        out.mkdir(parents=True, exist_ok=True)
        summary = {
            "mode": "simulation",
            "version": __version__,
            "roles": report,
            "completed": sum(t["state"] == "completed" for t in state["tasks"]),
            "results": len(state["results"]),
            "reviews": [r["verdict"] for r in state["reviews"]],
            "confirmed": sum(d["state"] == "acked" for d in state["deliveries"]),
        }
        (out / "report.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        for peer in ("codex-writes", "antigravity-writes"):
            (out / peer).mkdir(exist_ok=True)
            for name in ("mean.py", "checks.py", "before.json", "after.json", "review.json"):
                (out / peer / name).write_bytes((directory / peer / name).read_bytes())
        print("Simulation evidence", summary["completed"], summary["results"], summary["confirmed"])


def canonical(name, data):
    """Match .gitattributes even in checkouts created before the current EOL rules."""
    if (
        name.startswith("dev/records/evidence/")
        or name.endswith((".png", ".ico"))
        or b"\0" in data[:8192]
    ):
        return data
    text = data.replace(b"\r\n", b"\n")
    return text.replace(b"\n", b"\r\n") if name.endswith((".cmd", ".ps1")) else text


def inputs(patterns=FILES):
    files = {}
    for pattern in patterns:
        candidates = list(ROOT.glob(pattern))
        if not candidates:
            raise FileNotFoundError(pattern)
        for source in candidates:
            name = source.relative_to(ROOT).as_posix()
            if not local(source).is_file():
                raise ValueError("Unexpected item " + name)
            data = source.read_bytes()
            check_content(name, data)
            if name == "dev/lab/.codex/config.toml":
                from committee.clients.board_setup import _parse

                if set(_parse(data)) != {"mcp_servers"}:
                    raise ValueError("Unexpected local lab settings")
            files[name] = canonical(name, data)
    return files


def check_content(name, data):
    if (
        PRIVATE.search(data)
        or data.startswith(b"SQLite format 3")
        or re.search(rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----", data)
        or re.search(
            r"(?i)(?:^|/)\.env(?:\.|$)|\.(?:sqlite\d*|db|key|dpapi|log|once|bak|pfx|lnk)$", name
        )
    ):
        raise ValueError("Potentially private file " + name)


def check_documentation(files):
    for path, raw in files.items():
        if not path.endswith(".md"):
            continue
        for url in re.findall(r"\]\(([^)]+)\)", raw.decode("utf8")):
            relative = url.split("#")[0]
            if not relative or relative.startswith(("https://", "http://", "mailto:")):
                continue
            name = posixpath.normpath(posixpath.join(posixpath.dirname(path), relative))
            if name not in files and not any(p.startswith(name + "/") for p in files):
                raise ValueError(f"Missing local documentation link in {path}: {name}")


def history():
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf8")
    section = text.split("\n## ")[1]
    header, body = section.split("\n", 1)
    version, day = header.split(" · ")
    if version != "v" + __version__:
        raise ValueError("更新记录的首个版本与程序不一致。")
    return date.fromisoformat(day), body.strip()


def compare_tree(files, tree):
    """The source ZIP must have exactly the bytes and paths exported by Git."""
    with zipfile.ZipFile(io.BytesIO(tree)) as archive:
        entries = {item.filename for item in archive.infolist() if not item.is_dir()}
        if entries != set(files):
            raise RuntimeError("Git 导出和源码包的文件清单不一致。")
        for name, data in files.items():
            if archive.read(name) != data:
                raise RuntimeError(f"源码包与提交内容不一致 {name}")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT).decode("utf8").strip()


def published_revision(package):
    """After publication, verify against the version tag even as development continues."""
    tag = "v" + __version__
    if not git("tag", "--list", tag):
        return snapshot(inputs())
    notes = git("for-each-ref", "--format=%(contents)", "refs/tags/" + tag)
    recorded = re.search(r"^Windows x64 SHA-256 (\w+)$", notes, re.MULTILINE)
    if recorded and recorded[1].lower() != digest(package):
        raise RuntimeError("压缩包与版本标签中的 SHA-256 不一致。")
    return git("rev-list", "-n", "1", tag)


def snapshot(files):
    """Check what a source release of this commit would actually expose."""
    tracked = set(git("ls-files", "-z").rstrip("\0").split("\0"))
    if tracked != set(files):
        raise RuntimeError("请核对 Git 与源码清单的差异 " + ", ".join(sorted(tracked ^ set(files))))
    if git("status", "--porcelain=v1", "--untracked-files=all"):
        raise RuntimeError("请先核对并提交工作区改动，再构建正式版本。")
    revision = git("rev-parse", "HEAD")
    compare_tree(files, subprocess.check_output(["git", "archive", "--format=zip", revision], cwd=ROOT))
    tag = "v" + __version__
    if git("tag", "--list", tag) and git("rev-list", "-n", "1", tag) != revision:
        raise RuntimeError("该版本已经指向其他提交。请先更新版本号。")
    return revision


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def archive(files, path, folder):
    """ZIP timestamp follows the release note, independent of personal file timestamps."""
    day = history()[0]
    timestamp = (day.year, day.month, day.day, 0, 0, 0)
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        for name, content in sorted(files.items()):
            rel = PurePosixPath(name)
            if not rel.parts or rel.is_absolute() or ".." in rel.parts or "\\" in name or ":" in name:
                raise ValueError("Unsafe archive path " + name)
            info = zipfile.ZipInfo(folder + "/" + name, timestamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            z.writestr(info, content)
    with zipfile.ZipFile(path) as z:
        if len(z.namelist()) != len(files) or any(
            z.read(folder + "/" + name) != contents for name, contents in files.items()
        ):
            raise RuntimeError("Archive verification failed")
    print("Verified files", len(files), path.name, digest(path))
    return path


def source(files):
    check_documentation(files)
    name = "AgentCommittee-" + __version__
    path = local(WORK / "packages" / (name + "-source.zip"))
    archive(files, path, name)
    local(path.with_suffix(".zip.sha256")).write_text(
        digest(path) + "  " + path.name + "\n", encoding="ascii"
    )
    return path


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", action="store_true", help="Export a fresh local simulation")
    args = parser.parse_args()
    quantum()
    if args.evidence:
        evidence()
    else:
        source(inputs())
