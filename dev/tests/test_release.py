"""Distribution boundaries and rollback, always on fresh synthetic trees."""

import io
import zipfile
from pathlib import Path

import pytest

from committee import __version__
from dev.tools import archive_index, package, portable, prepare_lab, release
from dev.tools.paths import ROOT, local

REVISION = "1234567" * 5 + "12345"
PROJECT_LICENSE = (ROOT / "LICENSE").read_bytes()


def test_normalize_sources_but_preserve_original_evidence():
    assert release.canonical("committee/mail.py", b"a\r\nb\n") == b"a\nb\n"
    assert release.canonical("dev/Test.cmd", b"a\r\nb\n") == b"a\r\nb\r\n"
    assert release.canonical("dev/lab/Check.ps1", b"a\n") == b"a\r\n"
    assert release.canonical("dev/records/evidence/codex-writes/checks.py", b"a\r\n") == b"a\r\n"
    assert release.canonical("source.bin", b"\x00\r\n") == b"\x00\r\n"


def test_archive_counts_only_top_level_downloads(tmp_path):
    (tmp_path / "inventory.csv").write_text("File,Archive,Bytes,Modified,SHA256\n", encoding="utf8")
    folder = tmp_path / "releases/2026-12-21/v1.1.0"
    nested = folder / portable.NAME / "runtime/_internal"
    nested.mkdir(parents=True)
    (nested / "base_library.zip").touch()
    (folder / "AgentCommittee-1.1.0-windows-x64.zip").touch()
    (folder / "SHA256SUMS.txt").touch()
    archive_index.refresh(tmp_path)
    assert "1 ZIP · 0 wheel · 1 份校验" in (tmp_path / "README.md").read_text(encoding="utf8")


def test_verification_pins_tag_and_hash_as_development_moves_on(tmp_path, monkeypatch):
    product = tmp_path / portable.ZIP
    product.write_bytes(b"approved")
    replies = {
        "tag": "v" + __version__,
        "for-each-ref": "Windows x64 SHA-256 " + release.digest(product),
        "rev-list": REVISION,
    }
    monkeypatch.setattr(release, "git", lambda command, *args: replies[command])
    assert release.published_revision(product) == REVISION
    product.write_bytes(b"edited")
    with pytest.raises(RuntimeError, match="SHA-256"):
        release.published_revision(product)


def test_compare_source_bytes_and_names_with_frozen_revision():
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as archive:
        archive.writestr("folder/", b"")
        archive.writestr("folder/item", b"example\n")
    release.compare_tree({"folder/item": b"example\n"}, raw.getvalue())
    with pytest.raises(RuntimeError, match="内容"):
        release.compare_tree({"folder/item": b"example\r\n"}, raw.getvalue())
    with pytest.raises(RuntimeError, match="清单"):
        release.compare_tree({}, raw.getvalue())


@pytest.mark.parametrize(
    "name",
    [
        "Access.cmd",
        "dev/tests/run.py",
        "plugins/codex/extra.cmd",
        "runtime/_internal/test/fixture.json",
        "runtime/_internal/cache/user.db",
        "runtime/_internal/credentials/saved.json",
        "runtime/_internal/demo/marker.txt",
        "runtime/_internal/leader.dpapi",
        "runtime/_internal/other.pem",
        "runtime/_internal/.env",
        "runtime/_internal/extra.ps1",
    ],
)
def test_excludes_developer_and_personal_files(name):
    with pytest.raises(ValueError):
        portable.validate(name, b"dummy")


def test_plugin_allowlist_and_source_snapshot():
    files = release.inputs()
    release.check_documentation(files)
    assert release.history()[1]
    assert b"LicenseRef-MITNC-1.0" in files["LICENSE"]
    portable.validate("LICENSE", files["LICENSE"])
    for name in files:
        assert not name.startswith(("lab/", "dev/work/", "dev/archive/", "release/"))
    assert b"agent_message_board" not in files["dev/lab/.codex/config.toml"]
    assert b"EXERCISE.md" not in files["committee/ui/forms.js"]
    assert b"EXERCISE.md" in files["dev/exercises/controls.js"]
    shipped = release.inputs(release.PLUGINS)
    mark = files["committee/ui/mark.svg"]
    assert shipped["plugins/antigravity/assets/logo.svg"] == mark
    # Codex needs explicit dimensions in addition to the shared scalable viewBox.
    assert shipped["plugins/codex/assets/logo.svg"] == mark.replace(
        b"viewBox=", b'width="80" height="80" viewBox=', 1
    )
    assert {name for name in shipped if name.endswith(".cmd")} == {
        "plugins/antigravity/scripts/notify.cmd"
    }
    for name, content in shipped.items():
        portable.validate(name, content)
    for value in (b"acl_" + b"a" * 32, b"SQLite format 3\0", b"-----BEGIN " + b"PRIVATE KEY-----"):
        with pytest.raises(ValueError):
            portable.validate("README.txt", value)
    with pytest.raises(ValueError):
        release.check_documentation({"README.md": b"[missing](dev/archive/hidden.md)"})


def test_safe_local_lab_template(tmp_path):
    prepare_lab.prepare(tmp_path)
    config = tmp_path / "lab/.codex/config.toml"
    assert config.read_bytes() == (ROOT / "dev/lab/.codex/config.toml").read_bytes()
    config.write_bytes(b"keep private configuration")
    with pytest.raises(FileExistsError):
        prepare_lab.prepare(tmp_path)
    assert config.read_bytes() == b"keep private configuration"


def test_archive_is_repeatable_and_stays_inside_root(tmp_path):
    a = release.archive({"note": b"ok"}, tmp_path / "a.zip", "folder")
    b = release.archive({"note": b"ok"}, tmp_path / "b.zip", "folder")
    assert a.read_bytes() == b.read_bytes()
    with pytest.raises(ValueError):
        release.archive({"../outside": b"no"}, tmp_path / "c.zip", "folder")
    with pytest.raises(ValueError):
        local(tmp_path / "inside/../outside", tmp_path / "inside")


def candidate(folder, version=__version__, *, project_license=PROJECT_LICENSE):
    folder.mkdir(parents=True)
    files = dict.fromkeys(release.PLUGINS, b"plugin")
    if version == __version__ and project_license is not None:
        files["LICENSE"] = project_license
    files.update(
        {
            "AgentCommittee.exe": b"synthetic entry",
            "runtime/AgentCommittee.exe": b"synthetic runtime",
            "runtime/licenses/Python.txt": b"test notice",
            "README.txt": REVISION.encode(),
        }
    )
    for name, content in files.items():
        path = folder / portable.NAME / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    archive = release.archive(
        files, folder / f"AgentCommittee-{version}-windows-x64.zip", portable.NAME
    )
    checksum = release.digest(archive)
    (folder / "SHA256SUMS.txt").write_text(f"{checksum}  {archive.name}", encoding="ascii")
    (folder / "README.md").write_text(f"v{version}\n{checksum}\n{REVISION}", encoding="ascii")
    return folder


@pytest.mark.parametrize("content", [None, b"incorrect license"])
def test_reject_missing_or_replaced_project_license(tmp_path, content):
    stage = candidate(tmp_path / "dev/work/candidate-invalid", project_license=content)
    with pytest.raises(ValueError, match="目录结构|项目许可证"):
        package.promote(stage, REVISION, root=tmp_path)
    assert not (tmp_path / "release").exists()


def test_first_publication_then_refuse_same_version(tmp_path):
    first = candidate(tmp_path / "dev/work/candidate-first")
    target = package.promote(first, REVISION, root=tmp_path)
    assert package.verify(target, revision=REVISION) == __version__
    duplicate = candidate(tmp_path / "dev/work/candidate-same")
    with pytest.raises(ValueError, match="版本"):
        package.promote(duplicate, REVISION, root=tmp_path)
    assert duplicate.is_dir() and package.verify(target) == __version__


@pytest.mark.parametrize("change", ["extra", "file", "zip", "sha", "directory"])
def test_protect_existing_release(tmp_path, change):
    old = candidate(tmp_path / "release", "0.0.1")
    stage = candidate(tmp_path / "dev/work/candidate-safe")
    item = {
        "extra": old / "notes.txt",
        "file": old / portable.NAME / "README.txt",
        "zip": next(old.glob("*.zip")),
        "sha": old / "SHA256SUMS.txt",
        "directory": old / portable.NAME / "runtime/empty",
    }[change]
    if change == "directory":
        item.mkdir()
    else:
        item.write_bytes(b"retain")
    with pytest.raises(ValueError):
        package.promote(stage, REVISION, root=tmp_path)
    assert old.is_dir() and stage.is_dir()
    assert item.is_dir() if change == "directory" else item.read_bytes() == b"retain"
    assert not (tmp_path / "dev/archive").exists()


def test_preserve_previous_version_by_actual_date(tmp_path):
    old = candidate(tmp_path / "release", "1.2.1")
    stage = candidate(tmp_path / "dev/work/candidate-next")
    original = release.digest(next(old.glob("*.zip")))
    target = package.promote(stage, REVISION, root=tmp_path)
    assert package.verify(target) == __version__
    [previous] = (tmp_path / "dev/archive/releases").glob("????-??-??/v1.2.1")
    assert release.digest(next(previous.glob("*.zip"))) == original
    assert package.verify(previous) == "1.2.1"


def test_restore_previous_on_interrupted_directory_switch(tmp_path, monkeypatch):
    old = candidate(tmp_path / "release", "0.0.1")
    stage = candidate(tmp_path / "dev/work/candidate-locked")
    rename = Path.rename

    def locked(self, target):
        if self == stage:
            raise PermissionError("busy")
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", locked)
    with pytest.raises(PermissionError):
        package.promote(stage, REVISION, root=tmp_path)
    assert package.verify(old) == "0.0.1"
    assert package.verify(stage) == __version__
