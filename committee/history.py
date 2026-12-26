"""One immutable, exportable record per ended conversation. No runtime authority."""

import secrets
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime

from . import binding, groups, native, rules, seats
from .errors import require
from .store import encode

COLLECTIONS = (
    "messages",
    "deliveries",
    "tasks",
    "versions",
    "results",
    "reviews",
    "jobs",
    "controls",
    "timeline",
    "native_wakes",
    "probes",
)
SUMMARY = "id,name,created,ended,archived,version,message_count,task_count,source"


def stamp(at):
    return datetime.fromtimestamp(at).strftime("%m/%d %H:%M")


def capture(team, db):
    view = team.snapshot(db)
    for table in ("native_wakes", "probes"):
        view[table] = [dict(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
    # Never persist browser grants, proposals, addresses, tickets or live routing state.
    return {
        "members": [
            {
                k: m[k]
                for k in ("agent_id", "adapter", "role", "group_id", "member_no", "alias", "is_head")
            }
            for m in view["members"]
        ],
        "groups": view["groups"],
        "expanded": view["expanded"],
        "member_terms": view["member_terms"],
        **{k: view[k] for k in COLLECTIONS},
        "rules_history": rules.versions(db),
        **{k: view[k] for k in ("seat_events", "seat_terms", "seat_mail")},
    }


def split_legacy(record):
    """Reconstruct cohorts only for *closed* pre-line data.

    Only senders attest their generation. An old delivery can be collected by a
    later generation. Keep replies, task trees, reviews and associated receipts
    together. Inconclusive components go into a separate historical record.
    """
    parents = {}

    def root(key):
        while key != parents.setdefault(key, key):
            parents[key] = parents[parents[key]]
            key = parents[key]
        return key

    def attach(key, parent):
        if parent:
            parents[root(key)] = root(parent)

    for item in record["tasks"]:
        attach(item["id"], item["parent_id"])
    for item in record["messages"]:
        attach(item["id"], item["reply_to"])
        attach(item["id"], item["task_id"])
    for key in ("results", "jobs", "reviews"):
        for item in record[key]:
            attach(item["id"], item.get("task_id") or item.get("result_id"))

    evidence = defaultdict(set)
    anchors = []
    for item in record["messages"]:
        if item["sender_generation"] is not None:
            evidence[root(item["id"])].add(item["sender_generation"])
            anchors.append((item["sent_at"], item["sender_generation"]))
    anchors.sort()
    times = [at for at, _ in anchors]

    def bracket(at):
        pos = bisect_right(times, at)
        if 0 < pos < len(anchors) and anchors[pos - 1][1] == anchors[pos][1]:
            return anchors[pos][1]
        return None

    nearby = defaultdict(set)
    for item in record["messages"]:
        nearby[root(item["id"])].add(bracket(item["sent_at"]))

    def cohort(ref):
        values = evidence[root(ref)] or nearby[root(ref)]
        return next(iter(values)) if len(values) == 1 else None

    partitions = {}
    for key in COLLECTIONS:
        for row in record[key]:
            if key == "controls":
                group = bracket(row["changed_at"])
            elif key == "timeline":
                group = cohort(row["ref"]) if row["ref"] else bracket(row["at"])
            else:
                group = cohort(row.get("id") or row.get("message_id") or row["task_id"])
            if group not in partitions:
                partitions[group] = {"members": record["members"], **{k: [] for k in COLLECTIONS}}
            partitions[group][key].append(row)
    return partitions


def save(db, record, line_id, name, created, ended, version, source="line"):
    db.execute(
        """INSERT INTO line_history
        (id,name,created,ended,version,message_count,task_count,source,record)
        VALUES (?,?,?,?,?,?,?,?,?)""",
        (
            line_id,
            name,
            created,
            ended,
            version,
            len(record["messages"]),
            len(record["tasks"]),
            source,
            encode(record),
        ),
    )


def _reset(db, now):
    # Only after saving the record in this same transaction. Rotate the line
    # even when the physical database is reused. Keep browser grants and counters.
    db.execute("PRAGMA defer_foreign_keys=ON")
    db.execute("""UPDATE project SET paused=0,queue_head=0,revision=revision+1,
                  approval_mode='auto',approval_revision=0""")
    for table in (
        "seat_mail",
        "seat_terms",
        "seat_events",
        "member_terms",
        "committee_groups",
        "rule_reads",
        "rule_versions",
        "native_wakes",
        "probes",
        "delivery",
        "messages",
        "jobs",
        "reviews",
        "results",
        "versions",
        "tasks",
        "controls",
        "timeline",
        "requests",
    ):
        db.execute(f"DELETE FROM {table}")
    db.execute("DELETE FROM members WHERE dynamic=1")
    db.execute(
        """UPDATE members SET member_no=NULL,alias='',alias_key=NULL,profile_revision=1,
           prefer_direct=NULL,wake_enabled=NULL,link_paused=0,link_revision=0"""
    )
    groups.initialize(db)
    db.execute(
        """UPDATE line_slot SET id='L-'||lower(hex(randomblob(12))),name=NULL,
        created=?,version=1,legacy=0,detached=0,workspace=NULL,prefer_direct=1""",
        (now,),
    )
    require(not db.execute("PRAGMA foreign_key_check").fetchone(), "schema", "历史记录完整性检查失败")


def finish(team, db, slot, now):
    # Specific confirmation by the leader ends both sides together. No
    # unsent messages, old credentials or in-flight receipts can transfer.
    require(
        not db.execute("SELECT 1 FROM members WHERE control<>'team' OR busy").fetchone(),
        "control",
        "请先结束接管或正在进行的工作",
    )
    require(
        not db.execute("SELECT 1 FROM jobs WHERE state<>'ended'").fetchone(),
        "job",
        "请先核对未结束的作业",
    )
    require(
        not db.execute("SELECT 1 FROM tasks WHERE state NOT IN ('completed','cancelled')").fetchone(),
        "task",
        "请先完成或取消这条连线里的任务",
    )
    for row in db.execute("SELECT * FROM members").fetchall():
        if row["binding_id"]:
            tail = native.tail(team, db, row)
            seats.log(db, now, row["id"], "end", old=row["generation"], before=tail)
        binding.revoke(db, row["id"])
    db.execute("""UPDATE delivery SET state='invalid',note='连线已结束，未再派发'
                  WHERE state='queued'""")
    save(
        db,
        capture(team, db),
        slot["id"],
        slot["name"] or "连线 · " + stamp(slot["created"]),
        slot["created"],
        now,
        slot["version"] + 1,
    )
    _reset(db, now)


def migrate(team):
    """Do not split a live team or infer authority from any historical event."""
    with team.store.transaction() as db:
        slot = db.execute("SELECT * FROM line_slot").fetchone()
        if not slot["legacy"]:
            return
        busy = db.execute("""SELECT 1 FROM members WHERE binding_id IS NOT NULL OR
            code_hash IS NOT NULL OR busy OR control<>'team'
            UNION ALL SELECT 1 FROM tasks WHERE state NOT IN ('completed','cancelled')
            UNION ALL SELECT 1 FROM jobs WHERE state<>'ended'
            UNION ALL SELECT 1 FROM link_requests""").fetchone()
        if busy:
            db.execute("UPDATE line_slot SET legacy=0,name='升级前的连线'")
            return
        record = capture(team, db)
        groups = split_legacy(record)
        for group, part in groups.items():
            at = [m["sent_at"] for m in part["messages"]] or [e["at"] for e in part["timeline"]]
            start, end = (min(at), max(at)) if at else (slot["created"], slot["created"])
            name = "历史连线 · " + stamp(start) if group is not None else "未能归属的历史"
            save(
                db,
                part,
                "L-" + secrets.token_hex(12),
                name,
                start,
                end,
                1,
                "legacy" if group is not None else "unassigned",
            )
        require(
            all(sum(len(p[k]) for p in groups.values()) == len(record[k]) for k in COLLECTIONS),
            "schema",
            "历史数量不匹配，已停止升级",
        )
        _reset(db, team.clock())
