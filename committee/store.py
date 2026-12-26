"""Migrations, atomic state changes and idempotent domain responses."""

import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from . import groups
from .config import Settings
from .errors import require


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def scoped_write(binding_id, action, fields):
    return [binding_id, digest(encode([action, fields]))]


def _upgrade_default_names(db, existing, configured):
    """Rename the original two default routes only when both new routes are requested."""
    aliases = {"astra": "codex", "carbon": "antigravity"}
    if existing != aliases or configured != {name: name for name in aliases.values()}:
        return existing
    # Foreign keys stay enabled. Either every identifier moves together or none do.
    db.execute("PRAGMA defer_foreign_keys=ON")
    identities = {
        "members": ("id", "holder"),
        "messages": ("sender", "audience"),
        "delivery": ("recipient",),
        "tasks": ("creator", "assignee", "reviewer"),
        "versions": ("assignee", "reviewer"),
        "results": ("author",),
        "reviews": ("author",),
        "jobs": ("owner",),
        "controls": ("agent_id", "actor"),
        "timeline": ("member",),
        "probes": ("agent_id",),
        "message_routes": ("recipient",),
        "seat_events": ("member", "actor"),
    }
    for old, new in aliases.items():
        for table, fields in identities.items():
            for field in fields:
                db.execute(f"UPDATE {table} SET {field}=? WHERE {field}=?", (new, old))
        db.execute(
            "UPDATE requests SET principal=? WHERE principal=?", ("agent/" + new, "agent/" + old)
        )
    # Do not rewrite historical content, request fingerprints, evidence or timestamps.
    for row in db.execute("SELECT rowid,result FROM requests").fetchall():
        result = json.loads(row["result"])
        if isinstance(result, dict) and result.get("agent_id") in aliases:
            result["agent_id"] = aliases[result["agent_id"]]
            db.execute("UPDATE requests SET result=? WHERE rowid=?", (encode(result), row["rowid"]))
    require(not db.execute("PRAGMA foreign_key_check").fetchone(), "schema", "别名迁移校验失败")
    db.execute("UPDATE project SET revision=revision+1")
    return {r["id"]: r["adapter"] for r in db.execute("SELECT id,adapter FROM members")}


def remember(db, principal, request_id, payload, operation):
    fingerprint = digest(encode(payload))
    row = db.execute(
        "SELECT * FROM requests WHERE principal=? AND request_id=?", (principal, request_id)
    ).fetchone()
    if row:
        require(fingerprint == row["digest"], "request_conflict", "相同请求号的内容不同")
        return json.loads(row["result"])
    result = operation()
    if result is None:
        return None
    db.execute(
        "INSERT INTO requests VALUES(?,?,?,?)", (principal, request_id, fingerprint, encode(result))
    )
    return result


class Store:
    def __init__(self, path: Path, settings: Settings, clock=time.time, *, existing=False):
        self.path = path
        self.clock = clock
        if existing:
            require(path.is_file(), "storage", "找不到连线记录。")
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        migrations = sorted(Path(__file__).with_name("schema").glob("*.sql"))
        with self.transaction() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            require(version <= len(migrations), "schema", "数据库版本较新，请使用相应程序")
            for number, migration in enumerate(migrations[version:], start=version + 1):
                # Avoid executescript's implicit pre-commit. A failed upgrade must roll back.
                statement = ""
                for line in migration.read_text(encoding="utf-8").splitlines(keepends=True):
                    statement += line
                    if sqlite3.complete_statement(statement):
                        db.execute(statement)
                        statement = ""
                if statement.strip():
                    raise ValueError("incomplete SQL migration")
                db.execute(f"PRAGMA user_version={number}")
            project = db.execute("SELECT id FROM project").fetchone()
            if project is None:
                db.execute("INSERT INTO project(id) VALUES(?)", (settings.project_id,))
            else:
                require(project["id"] == settings.project_id, "project", "请为新项目选择独立数据库")
            existing = {
                r["id"]: r["adapter"]
                for r in db.execute("SELECT id,adapter FROM members WHERE dynamic=0")
            }
            configured = {m.agent_id: m.adapter for m in settings.members}
            existing = _upgrade_default_names(db, existing, configured)
            require(existing.items() <= configured.items(), "adapter", "已建成员不可静默替换入口或移除")
            for name, adapter in configured.items():
                require(
                    not db.execute(
                        "SELECT 1 FROM members WHERE dynamic=1 AND id=?", (name,)
                    ).fetchone(),
                    "adapter",
                    "配置名称与连线内委员标识冲突",
                )
                db.execute("INSERT OR IGNORE INTO members(id,adapter) VALUES(?,?)", (name, adapter))
            groups.initialize(db)
            if version < 16:
                from . import routing

                routing.backfill(db)
            if version < 17 and groups.expanded(db):
                from . import tasks

                tasks.seal_versions(db)
            # The first M0 probe used the binding ID as its receipt owner. Preserve its
            # active receipts without recording any additional request bodies.
            legacy = db.execute("""SELECT q.principal,q.request_id,q.digest,m.id FROM requests q
                JOIN members m ON q.principal=m.binding_id""").fetchall()
            for row in legacy:
                db.execute(
                    """UPDATE requests SET principal=?,digest=?
                        WHERE principal=? AND request_id=?""",
                    (
                        "agent/" + row["id"],
                        digest(encode([row["principal"], row["digest"]])),
                        row["principal"],
                        row["request_id"],
                    ),
                )

    @contextmanager
    def transaction(self, *, write=True, directory: Path | None = None):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.create_function("committee_now", 0, self.clock)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            if directory is not None:
                # BEGIN IMMEDIATE reserves only the databases already attached.
                # A later ATTACH lets maintenance take the directory write lock
                # between reading a proposal and recording the chair's decision.
                require(directory.is_file(), "storage", "找不到连线索引。")
                db.execute("ATTACH DATABASE ? AS directory", (str(directory),))
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def changed(db):
        db.execute("UPDATE project SET revision=revision+1")

    def revision(self):
        with self.transaction(write=False) as db:
            return db.execute("SELECT revision FROM project").fetchone()[0]
