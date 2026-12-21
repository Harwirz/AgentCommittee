"""The index holds chair state, invitations and line metadata, never discussion content."""

import hmac
import json
import re
import secrets
from dataclasses import dataclass

from .. import history, rules
from ..core import Team
from ..errors import Rejected, require
from ..store import Store, encode
from .layout import RULES, checked


@dataclass(frozen=True)
class Archived:
    """A history handle cannot authenticate, receive, maintain or dispatch."""

    store: Store


def derive(master, seed):
    # Old slot filenames were part of the key derivation. The seed is private
    # index metadata, never a path or a user-supplied filename.
    require(seed == "primary" or re.fullmatch("[0-9a-f]{24}", seed), "storage", "连线来源标识无效。")
    return master if seed == "primary" else hmac.digest(master, ("slot/" + seed).encode(), "sha256")


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS line_index (
        id TEXT PRIMARY KEY, seed TEXT NOT NULL, name TEXT, ended REAL,
        archived INTEGER NOT NULL DEFAULT 0, snapshot TEXT, workspace TEXT)""")
    db.execute("CREATE TABLE IF NOT EXISTS removed_lines(id TEXT PRIMARY KEY)")
    db.execute("CREATE TABLE IF NOT EXISTS layout_info(key TEXT PRIMARY KEY,value TEXT NOT NULL)")


def insert(db, line, seed, workspace=None):
    closed = line.get("ended") is not None
    db.execute(
        """INSERT INTO line_index (id,seed,name,ended,archived,snapshot,workspace)
                  VALUES (?,?,?,?,?,?,?)""",
        (
            line["id"],
            seed,
            line.get("name"),
            line.get("ended"),
            int(line.get("archived", False)),
            encode(line) if closed else None,
            workspace,
        ),
    )


class Library:
    def __init__(self, layout, primary):
        self.layout = layout
        self.primary = primary
        primary.library = self
        self.retired = {}
        with primary.store.transaction() as db:
            initialize(db)
        self.clean()

    def prepare(self, line):
        folder = self.layout.line_dir(line)
        checked(folder, folder / "artifacts").mkdir(parents=True, exist_ok=True)
        return checked(folder, folder / "records.sqlite3")

    def _team(self, file, seed):
        team = Team(
            file,
            self.primary.settings,
            secret=derive(self.primary._secret, seed),
            clock=self.primary.clock,
        )
        team.service_id = self.primary.service_id
        return team

    def load(self):
        from ..lines import current

        with self.primary.store.transaction(write=False) as db:
            items = db.execute("SELECT * FROM line_index ORDER BY rowid").fetchall()
        result = []
        for row in items:
            lid = row["id"]
            path = self.prepare(lid)
            require(path.is_file(), "storage", "缺少连线数据库，已停止打开。请检查备份。")
            if row["ended"] is not None:
                self._archived(path, row)
                continue
            team = self._team(path, row["seed"])
            with team.store.transaction() as db:
                slot = db.execute("SELECT * FROM line_slot").fetchone()
                require(
                    slot["id"] == lid and not db.execute("SELECT 1 FROM line_history").fetchone(),
                    "storage",
                    "连线文件与索引不一致，已停止打开。",
                )
                if not current(db)["empty"]:
                    rules.initialize(db, team.clock())
                    rules.ensure_file(path.parent, db)
            result.append(team)
        return tuple(result) or (self.create(),)

    def provision(self, team, lid):
        with team.store.transaction() as db:
            rules.initialize(db, team.clock())
            rules.ensure_file(self.layout.line_dir(lid), db)

    def _archived(self, path, row):
        item = Archived(Store(path, self.primary.settings, self.primary.clock, existing=True))
        line = json.loads(row["snapshot"])
        with item.store.transaction(write=False) as db:
            summary = db.execute("SELECT " + history.SUMMARY + " FROM line_history").fetchall()
            require(
                len(summary) == 1
                and all(line[k] == v for k, v in dict(summary[0]).items())
                and row["id"] == line["id"],
                "storage",
                "历史记录与索引不一致。",
            )
        self.retired[row["id"]] = (item, line)

    def create(self):
        lid = "L-" + secrets.token_hex(12)
        seed = secrets.token_hex(12)
        path = self.prepare(lid)
        path.touch(exist_ok=False)
        team = self._team(path, seed)
        with team.store.transaction() as db:
            db.execute("ATTACH DATABASE ? AS directory", (str(self.primary.store.path),))
            db.execute("UPDATE line_slot SET id=?", (lid,))
            db.execute("INSERT INTO directory.line_index(id,seed) VALUES (?,?)", (lid, seed))
        return team

    def attach(self, db):
        db.execute("ATTACH DATABASE ? AS directory", (str(self.primary.store.path),))

    def update(self, db, action, lid):
        """One SQLite transaction covers the record, chair receipt and index."""
        if action == "delete_line":
            # Reject a redirected path before the archive and index disappear.
            self._cleanup_paths(lid)
            db.execute("DELETE FROM directory.line_index WHERE id=?", (lid,))
            db.execute("INSERT INTO directory.removed_lines VALUES(?)", (lid,))
        elif action in {"end_line", "archive_line", "rename_line"} and (
            row := db.execute(
                "SELECT " + history.SUMMARY + " FROM line_history WHERE id=?", (lid,)
            ).fetchone()
        ):
            line = {
                **dict(row),
                "archived": bool(row["archived"]),
                "last": row["ended"],
                "bound": [],
                "linked": [],
                "empty": False,
            }
            db.execute(
                """UPDATE directory.line_index SET name=?,ended=?,archived=?,snapshot=?,workspace=NULL
                          WHERE id=?""",
                (line["name"], line["ended"], line["archived"], encode(line), lid),
            )
        else:
            db.execute(
                """UPDATE directory.line_index SET name=(SELECT name FROM main.line_slot),
                          workspace=(SELECT workspace FROM main.line_slot) WHERE id=?""",
                (lid,),
            )
        db.execute("UPDATE directory.project SET revision=revision+1")

    def committed(self, lines, team, action, lid):
        if action == "delete_line":
            self.retired.pop(lid, None)
            self.clean()
        elif action in {"end_line", "archive_line", "rename_line"}:
            with self.primary.store.transaction(write=False) as db:
                row = db.execute("SELECT * FROM line_index WHERE id=?", (lid,)).fetchone()
            if row["ended"] is not None:
                self._archived(team.store.path, row)
                lines.teams = tuple(t for t in lines.teams if t is not team) or (self.create(),)

    def _cleanup_paths(self, lid):
        directory = self.layout.line_dir(lid)
        files = [
            checked(directory, directory / name)
            for name in (
                "records.sqlite3",
                "records.sqlite3-journal",
                "records.sqlite3-shm",
                "records.sqlite3-wal",
                RULES,
            )
        ]
        require(all(not p.exists() or p.is_file() for p in files), "path", "连线文件类型异常。")
        assets = checked(directory, directory / "artifacts")
        return files, (assets, directory)

    def clean(self):
        # Leave independently added files and external artifacts alone. A locked
        # file (e.g. open in an editor) is retried at the next launch.
        with self.primary.store.transaction() as db:
            for row in db.execute("SELECT id FROM removed_lines").fetchall():
                lid = row["id"]
                require(
                    not db.execute("SELECT 1 FROM line_index WHERE id=?", (lid,)).fetchone(),
                    "storage",
                    "待清理的连线仍在使用。",
                )
                try:
                    files, folders = self._cleanup_paths(lid)
                    for path in files:
                        path.unlink(missing_ok=True)
                    for folder in folders:
                        if folder.is_dir() and not any(folder.iterdir()):
                            folder.rmdir()
                except (OSError, Rejected):
                    continue
                db.execute("DELETE FROM removed_lines WHERE id=?", (lid,))

    def dependencies(self, workspace):
        with self.primary.store.transaction(write=False) as db:
            return [
                row["name"]
                for row in db.execute(
                    "SELECT name FROM line_index WHERE ended IS NULL AND workspace=? AND name IS NOT NULL",
                    (workspace,),
                )
            ]
