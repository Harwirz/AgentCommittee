"""Copy, split and verify before any switch. Caller owns the legacy instance lock."""

import hashlib
import json
import re
import secrets
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass

from .. import history, native, rules
from ..core import Team
from ..errors import require
from ..store import encode
from .layout import GUARD, Layout, atomic, checked, new_key, protect, reveal
from .library import Library, derive, initialize, insert

FILES = ("codex-direct.json", "client-setup.dpapi", "console.json", "client.cmd")
SHARED = {"seat_applications", "browser_keys", "link_requests", "line_receipts", "line_history"}
ACCOUNT = "leader.key"


def readonly(file):
    return sqlite3.connect(file.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)


def copy_database(source, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    require(not dest.exists(), "backup", "目标库已存在，拒绝覆盖。")
    with closing(readonly(source)) as src, closing(sqlite3.connect(dest)) as dst:
        src.backup(dst)
        verify(dst)


def verify(db):
    require(
        db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        and not db.execute("PRAGMA foreign_key_check").fetchone(),
        "integrity",
        "数据或关联引用检查失败。",
    )


def tables(db, exclude=()):
    # Include values as well as counts. Never log or serialize the rows in a report.
    result = {}
    for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
        if name in exclude:
            continue
        require(re.fullmatch("[a-zA-Z_0-9]+", name), "schema", "遇到不支持的表名。")
        digest = hashlib.sha256()
        count = 0
        for row in db.execute('SELECT * FROM "' + name + '" ORDER BY rowid'):
            digest.update(repr(tuple(row)).encode("utf8"))
            count += 1
        result[name] = (count, digest.hexdigest())
    return result


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inventory(source):
    main = checked(source, source / "team.sqlite3")
    if main.is_file():
        yield "primary", main
    folder = checked(source, source / "team.sqlite3.lines")
    if folder.is_dir():
        for file in sorted(folder.iterdir()):
            if re.fullmatch(r"[a-f0-9]{24}\.sqlite3", file.name):
                require(main.is_file(), "layout", "附加连线缺少旧主库。")
                yield file.stem, checked(source, file)


def snapshot(source, destination):
    """Online SQLite backup for the rehearsal. No application callbacks or external requests."""
    require(not destination.exists(), "backup", "备份批次已存在。")
    destination.mkdir(parents=True)
    for _seed, path in inventory(source):
        target = destination / path.relative_to(source)
        copy_database(path, target)
        with closing(readonly(path)) as db, closing(readonly(target)) as other:
            require(tables(db) == tables(other), "changed", "备份期间数据已变化，请在停止服务后重试。")
    for name in FILES:
        file = checked(source, source / name)
        if file.is_file():
            atomic(destination / name, file.read_bytes())
    keyfile = checked(source, source / ACCOUNT)
    if keyfile.is_file():
        key = keyfile.read_bytes()
        require(
            re.fullmatch(rb"acl_[a-zA-Z0-9_-]{43}", key.strip()), "credential", "旧委员长密钥文件异常。"
        )
        atomic(destination / "original.dpapi", protect(key))
        require(
            reveal((destination / "original.dpapi").read_bytes()) == key,
            "credential",
            "旧凭证未能还原。",
        )
    else:
        require(
            not (destination / "team.sqlite3").is_file(), "credential", "缺少旧委员长凭证，已保留原库。"
        )
    checksums = {
        str(p.relative_to(destination)): checksum(p) for p in destination.rglob("*") if p.is_file()
    }
    atomic(destination / "manifest.json", encode(checksums).encode())
    verify_backup(destination)


def verify_backup(folder):
    hashes = json.loads(checked(folder, folder / "manifest.json").read_bytes())
    for name, expected in hashes.items():
        require(
            checksum(checked(folder, folder / name)) == expected, "backup", "备份校验不一致，请勿继续。"
        )
    return hashes


def _copy_rows(db, index, table):
    columns = (
        "at,line_id,proposal,member,suffix,replacing,action" if table == "seat_applications" else "*"
    )
    rows = db.execute(f"SELECT {columns} FROM {table} ORDER BY rowid").fetchall()
    if rows:
        fields = ",".join("?" for _ in rows[0])
        names = ",".join(rows[0].keys())
        index.executemany(f"INSERT INTO {table} ({names}) VALUES ({fields})", rows)
        for row in rows:
            require(
                index.execute(
                    f"SELECT 1 FROM {table} WHERE ({','.join(row.keys())}) IS ({fields})", tuple(row)
                ).fetchone(),
                "index",
                "共享状态核对失败。",
            )
    db.execute(f"DELETE FROM {table}")


def _history(folder, item, settings, master, index):
    from ..lines import histories

    line = item["id"]
    file = folder.line_dir(line) / "records.sqlite3"
    require(not file.exists(), "duplicate", "多个旧库使用同一个连线编号。")
    archive = Team(file, settings, secret=master, recover=False)
    with archive.store.transaction() as db:
        fields = ",".join(item.keys())
        values = ",".join("?" for _ in item)
        db.execute(f"INSERT INTO line_history({fields}) VALUES({values})", tuple(item))
        row = db.execute("SELECT * FROM line_history").fetchone()
        require(dict(row) == dict(item), "history", "历史记录校验失败。")
        record = json.loads(row["record"])
        require(
            len(record["messages"]) == row["message_count"]
            and len(record["tasks"]) == row["task_count"],
            "history",
            "历史记录数量不一致。",
        )
        insert(index, next(histories(db)), "primary")
        verify(db)
    (file.parent / "artifacts").mkdir()


def _split(layout, backup, settings, master, checkpoint):
    from ..lines import current

    directory = Team(layout.index, settings, secret=master, recover=False)
    counts = dict(active=0, history=0, bindings=0, messages=0, deliveries=0, tasks=0, approvals=0)
    with directory.store.transaction() as index:
        initialize(index)
        for seed, file in inventory(backup):
            staging = layout.project / ("import-" + seed + ".sqlite3")
            copy_database(file, staging)
            secret = derive(master, seed)
            team = Team(staging, settings, secret=secret, recover=False)
            history.migrate(team)
            with team.store.transaction() as db:
                original = tables(db, SHARED)
                for table in ("browser_keys", "seat_applications", "link_requests", "line_receipts"):
                    _copy_rows(db, index, table)
                for item in db.execute("SELECT * FROM line_history").fetchall():
                    _history(layout, item, settings, master, index)
                    counts["history"] += 1
                db.execute("DELETE FROM line_history")
                for row in db.execute(
                    "SELECT n.*,m.adapter FROM native_links n JOIN members m ON n.agent_id=m.id"
                ):
                    native.open_target(team, row, row["adapter"])
                    counts["bindings"] += 1
                line = current(db)
                folder = layout.line_dir(line["id"])
                require(not folder.exists(), "duplicate", "新旧连线编号冲突。")
                (folder / "artifacts").mkdir(parents=True)
                insert(index, line, seed, workspace=line.get("workspace"))
                counts["active"] += int(not line["empty"])
                counts["messages"] += original["messages"][0]
                counts["deliveries"] += original["delivery"][0]
                counts["tasks"] += original["tasks"][0]
                counts["approvals"] += original["message_approvals"][0]
            with closing(sqlite3.connect(staging)) as db:
                # Remove deleted histories from unused pages as well.
                db.execute("VACUUM")
                verify(db)
                require(tables(db, SHARED) == original, "verify", "拆分活动连线后逐表核对失败。")
            staging.rename(folder / "records.sqlite3")
            if not line["empty"]:
                team.store.path = folder / "records.sqlite3"
                with team.store.transaction() as db:
                    rules.initialize(db, team.clock())
                    rules.ensure_file(folder, db)
            checkpoint("line")
        verify(index)
    return counts


def fingerprint(layout):
    # A rollback is allowed only before new work. Include external files and settings.
    results = {}
    for base in (layout.project, layout.config, layout.credentials):
        for path in sorted(base.rglob("*")):
            checked(base, path)
            if not path.is_file() or path in (
                layout.project / "ready.json",
                layout.project / "migration.logged",
            ):
                continue
            name = str(path.relative_to(layout.root))
            if path.suffix == ".sqlite3":
                with closing(readonly(path)) as db:
                    results[name] = tables(db)
            else:
                results[name] = checksum(path)
    return hashlib.sha256(encode(results).encode()).hexdigest()


@dataclass
class Upgrade:
    layout: Layout
    settings: object

    def install(self, checkpoint=lambda _: None, *, rehearsal_source=None):
        layout = self.layout
        if rehearsal_source:
            require(
                not layout.legacy.exists() and layout.root != rehearsal_source.parent,
                "rehearsal",
                "请仅在新的临时目录进行演练。",
            )
        require(not layout.project.exists(), "layout", "发现未完成的项目目录，请保留后核实。")
        batch = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(5)
        folder = checked(layout.backup, layout.backup / batch)
        previous = folder / "previous"
        snapshot(rehearsal_source or layout.legacy, previous)
        checkpoint("backup")
        # A failed import never becomes the active root. Retries start from a
        # newly verified snapshot, leaving the previous batch available.
        staged = Layout(folder / "staging" / layout.legacy.name)
        old = previous / "original.dpapi"
        admin = reveal(old.read_bytes()).decode("ascii").strip() if old.is_file() else new_key()
        storage = admin if old.is_file() else new_key()
        staged.write_key("leader", admin)
        staged.write_key("storage", storage)
        for name in ("codex-direct.json", "console.json", "client-setup.dpapi"):
            if (previous / name).is_file():
                area = staged.credentials if name.endswith("dpapi") else staged.config
                atomic(area / name, (previous / name).read_bytes())
        counts = _split(staged, previous, self.settings, storage.encode(), checkpoint)
        self.validate(staged, counts)
        checkpoint("checked")
        ready = dict(batch=batch, layout=1, summary=counts, initial=fingerprint(staged))
        atomic(staged.project / "ready.json", encode(ready).encode())
        verify_backup(previous)
        # The project directory is the single commit point. All moves remain on
        # the same disk, inside this project's verified, private data root.
        for old_dir, new_dir in (
            (staged.credentials, layout.credentials),
            (staged.config, layout.config),
        ):
            if old_dir.exists():
                new_dir.mkdir(parents=True, exist_ok=True)
                for part in old_dir.iterdir():
                    atomic(checked(new_dir, new_dir / part.name), part.read_bytes())
        checkpoint("prepared")
        layout.project.parent.mkdir(parents=True, exist_ok=True)
        staged.project.rename(layout.project)
        checkpoint("switched")
        self.seal()
        return counts

    def validate(self, layout, counts):
        # Open every binding without triggering recovery, timers or notifications.
        master = layout.key("storage").encode()
        targets = set()
        with closing(readonly(layout.index)) as db:
            db.row_factory = sqlite3.Row
            verify(db)
            for row in db.execute("SELECT * FROM line_index"):
                path = layout.line_dir(row["id"]) / "records.sqlite3"
                require(path.is_file(), "line", "记录缺失。")
                team = Team(path, self.settings, secret=derive(master, row["seed"]), recover=False)
                with team.store.transaction(write=False) as record:
                    verify(record)
                    if row["ended"] is not None:
                        require(
                            record.execute("SELECT id FROM line_history").fetchone()[0] == row["id"],
                            "history",
                            "历史编号核对失败。",
                        )
                        continue
                    require(
                        record.execute("SELECT id FROM line_slot").fetchone()[0] == row["id"],
                        "line",
                        "活动编号核对失败。",
                    )
                    for link in record.execute(
                        "SELECT n.*,m.adapter FROM native_links n JOIN members m ON n.agent_id=m.id"
                    ):
                        target = native.open_target(team, link, link["adapter"])
                        require(target not in targets, "duplicate", "存在原聊天重复绑定。")
                        targets.add(target)
        require(len(targets) == counts["bindings"], "migration", "原聊天绑定未全部验证。")

    def seal(self):
        layout = self.layout
        file = checked(layout.legacy, layout.legacy / ACCOUNT)
        if not file.is_file() or file.read_bytes() != GUARD:
            if file.is_file():
                require(
                    file.read_bytes().strip() == layout.key("leader").encode(),
                    "changed",
                    "切换时旧凭证已更改，请核实备份。",
                )
            atomic(file, GUARD)
        # Idempotent recovery also covers an interruption just after the commit.
        receipt = checked(layout.project, layout.project / "migration.logged")
        if not receipt.is_file():
            counts = json.loads((layout.project / "ready.json").read_bytes())["summary"]
            layout.log("migrated", **counts)
            atomic(receipt, b"ok\n")

    def open(self):
        if not self.layout.active:
            self.install()
        self.seal()
        primary = Team(self.layout.index, self.settings, secret=self.layout.key("storage").encode())
        Library(self.layout, primary)
        return primary

    def rollback(self):
        """Offline only. Refuse to discard even one new message or external edit."""
        layout = self.layout
        require(layout.active, "layout", "项目尚未升级。")
        record = json.loads((layout.project / "ready.json").read_bytes())
        require(
            re.fullmatch("[0-9]{8}-[0-9]{6}-[a-f0-9]{10}", record["batch"]), "layout", "备份编号异常。"
        )
        folder = checked(layout.backup, layout.backup / record["batch"])
        backup = folder / "previous"
        verify_backup(backup)
        require((backup / "team.sqlite3").is_file(), "backup", "此项目为全新安装，没有旧版数据库。")
        require(
            fingerprint(layout) == record["initial"],
            "changed",
            "升级后已有变更，已保留当前数据。请先导出并核对，不能覆盖。",
        )
        for _seed, path in inventory(backup):
            other = checked(layout.legacy, layout.legacy / path.relative_to(backup))
            with closing(readonly(other)) as db, closing(readonly(path)) as before:
                require(tables(db) == tables(before), "changed", "旧库已变，取消回退。")
        secret = reveal((backup / "original.dpapi").read_bytes())
        target = checked(folder, folder / "saved-project")
        require(not target.exists(), "rollback", "该备份已使用。")
        layout.project.rename(target)
        try:
            atomic(checked(layout.legacy, layout.legacy / ACCOUNT), secret)
        except BaseException:
            target.rename(layout.project)
            raise
        layout.log("rolled_back")
