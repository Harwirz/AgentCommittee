"""Build a self-contained source archive from project code, never from user runtime data."""

import hashlib
import json
import posixpath
import re
import tempfile
import zipfile
from pathlib import Path

from committee import __version__
from committee.clients import board_setup
from committee.demo import build

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs" / "evidence"
FILES = (
    ".gitattributes",
    ".gitignore",
    "README.md",
    "AGENT_TEAM_SPEC.md",
    "pyproject.toml",
    "requirements.lock",
    "requirements-dev.lock",
    "AgentCommittee.cmd",
    "Access.cmd",
    "Connect.cmd",
    "Review.cmd",
    "Demo.cmd",
    "Install.cmd",
    "Start.cmd",
    "Stop.cmd",
    "Sidecar.cmd",
    "Test.cmd",
    "committee/*.py",
    "committee/storage/*.py",
    "committee/console/*.py",
    "committee/clients/*.py",
    "committee/schema/*.sql",
    "committee/ui/*.html",
    "committee/ui/*.css",
    "committee/ui/*.js",
    "committee/ui/*.svg",
    "scripts/quantum.cmd",
    "scripts/client.cmd",
    "scripts/freeze.py",
    "scripts/windows_app.py",
    "scripts/portable.py",
    "scripts/smoke.py",
    "plugins/.agents/plugins/marketplace.json",
    "plugins/codex/.codex-plugin/plugin.json",
    "plugins/codex/.mcp.json",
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
    "scripts/lock.py",
    "scripts/recheck.py",
    "scripts/rehearse.py",
    "scripts/release.py",
    "tests/*.py",
    "lab/.agents/mcp_config.json",
    "lab/.codex/config.toml",
    "lab/mean.py",
    "lab/Check.ps1",
    "lab/README.md",
    "lab/EXERCISE.md",
    "examples/settings.json",
    "examples/antigravity/sidecar.json.example",
    "docs/compatibility.md",
    "docs/roadmap.md",
    "docs/storage.md",
    "docs/rules.md",
    "docs/native.md",
    "docs/operations.md",
    "docs/test-report.md",
    "docs/evidence/report.json",
    "docs/evidence/native.json",
    "docs/evidence/relay.json",
    "docs/evidence/console.png",
    "docs/evidence/monitor.png",
    "docs/evidence/message-approval.png",
    "docs/evidence/message-approval-mobile.png",
    "docs/evidence/rules.png",
    *(
        f"docs/evidence/{member}-writes/{artifact}"
        for member in ("codex", "antigravity")
        for artifact in ("mean.py", "checks.py", "before.json", "after.json", "review.json")
    ),
)
PRIVATE = re.compile(
    rb"(?<![A-Za-z0-9])ac[pltwbn]_[A-Za-z0-9_-]{16,}|ac[pltwbn]_[A-Za-z0-9_-]{32,64}(?![A-Za-z0-9_-])"
)


def evidence():
    # Only export the explicitly named non-sensitive outputs from a fresh simulation.
    with tempfile.TemporaryDirectory(prefix="committee-evidence-") as temporary:
        directory = Path(temporary)
        team, report = build(directory)
        state = team.state()
        DOCS.mkdir(parents=True, exist_ok=True)
        summary = {
            "mode": "simulation",
            "version": __version__,
            "roles": report,
            "completed": sum(t["state"] == "completed" for t in state["tasks"]),
            "results": len(state["results"]),
            "reviews": [r["verdict"] for r in state["reviews"]],
            "confirmed": sum(d["state"] == "acked" for d in state["deliveries"]),
        }
        (DOCS / "report.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        for peer in ("codex-writes", "antigravity-writes"):
            (DOCS / peer).mkdir(exist_ok=True)
            for name in ("mean.py", "checks.py", "before.json", "after.json", "review.json"):
                (DOCS / peer / name).write_bytes((directory / peer / name).read_bytes())
        print("Simulation evidence", summary["completed"], summary["results"], summary["confirmed"])


def inputs():
    files = {}
    for pattern in FILES:
        candidates = list(ROOT.glob(pattern))
        if not candidates:
            raise FileNotFoundError(pattern)
        for source in candidates:
            if source.resolve() != source or not source.is_file():
                raise ValueError("Refusing link or non-file")
            path = source.relative_to(ROOT).as_posix()
            data = source.read_bytes()
            if PRIVATE.search(data) or b"SQLite format 3" in data[:20]:
                raise ValueError("Possible credential or database in " + path)
            if path == "lab/.codex/config.toml":
                # Local opt-in never travels in redistributable packages.
                data = board_setup._project(data, False)
                if set(board_setup._parse(data)) != {"mcp_servers"}:
                    raise ValueError("Unexpected local lab settings")
            if path.endswith(".cmd"):
                data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            files[path] = data
    return files


def check_documentation(files):
    """Make every bundled guide usable without the checkout next to it."""
    for path, raw in files.items():
        if not (path == "README.md" or path.startswith("docs/") and path.endswith(".md")):
            continue
        for url in re.findall(r"\]\(([^)]+)\)", raw.decode("utf8")):
            relative = url.split("#")[0]
            if not relative or ":" in relative:
                continue
            name = posixpath.normpath(posixpath.join(posixpath.dirname(path), relative))
            if name not in files and not any(p.startswith(name + "/") for p in files):
                raise ValueError(f"Missing local documentation link in {path}: {name}")


def archive(files=None, *, suffix="windows"):
    if files is None:
        files = inputs()
    check_documentation(files)
    root = "AgentCommittee-" + __version__
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    archive = dist / (root + "-" + suffix + ".zip")
    with zipfile.ZipFile(archive, "w") as z:
        for name, content in sorted(files.items()):
            info = zipfile.ZipInfo(root + "/" + name, (2026, 12, 17, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            z.writestr(info, content)
    with zipfile.ZipFile(archive) as z:
        if (
            z.testzip()
            or len(z.namelist()) != len(files)
            or any(z.read(root + "/" + name) != contents for name, contents in files.items())
        ):
            raise RuntimeError("Archive verification failed")
    checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_suffix(".zip.sha256").write_text(
        checksum + "  " + archive.name + "\n", encoding="ascii"
    )
    print("Verified files", len(files), archive.name, checksum)
    return archive


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--evidence", action="store_true", help="Export a new credential-free simulation"
    )
    args = parser.parse_args()
    if args.evidence:
        evidence()
    else:
        archive()
