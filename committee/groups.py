"""The roster belongs to one line. Names and offices never authenticate a caller."""

import re
import unicodedata

from .errors import require

LABELS = {"codex": "Codex", "antigravity": "Antigravity"}
CHAIR = "leader"
OFFICES = {f"{g}_head": g for g in LABELS}
MANAGEMENT = {"rename_member", "appoint_head", "set_link_paused"}


def expanded(db):
    # An unused static slot is not a person. Once a second person has joined the
    # same adapter, a release must not silently restore the original broadcast policy.
    return bool(
        db.execute(
            """SELECT 1 FROM members WHERE dynamic=1 UNION ALL
               SELECT 1 FROM members m JOIN member_terms h ON m.id=h.member
               GROUP BY m.adapter HAVING count(DISTINCT m.id)>1 LIMIT 1"""
        ).fetchone()
    )


def offices(db):
    return {r["group_id"]: dict(r) for r in db.execute("SELECT * FROM committee_groups")}


def revisions(db):
    return {g: o["head_revision"] for g, o in offices(db).items()}


def _number(db, group):
    return db.execute(
        "UPDATE committee_groups SET next_no=next_no+1 WHERE group_id=? RETURNING next_no-1",
        (group,),
    ).fetchone()[0]


def label(group, number=None, alias=""):
    return (
        LABELS.get(group, group)
        + (f" 委员{number}" if number else "")
        + (f" · {alias}" if alias else "")
    )


def _entry(db, name):
    row = db.execute(
        """SELECT m.*,g.head_id,g.head_revision,s.status AS term_status,
            n.binding_id IS NOT NULL AS linked
           FROM members m LEFT JOIN committee_groups g ON g.group_id=m.adapter
           LEFT JOIN seat_terms s ON s.member=m.id
           LEFT JOIN native_links n ON n.agent_id=m.id AND n.binding_id=m.binding_id
           WHERE m.id=?""",
        (name,),
    ).fetchone()
    require(row, "recipient", "请核对当前可联系的委员", 422)
    return row


def available(row):
    return bool(
        row["binding_id"]
        and not row["link_paused"]
        and row["control"] == "team"
        and row["term_status"] in (None, "active")
        and (not row["target_hash"] or row["linked"])
    )


def profile(row, heads):
    group = row["adapter"]
    return {
        "group_id": group,
        "member_no": row["member_no"],
        "alias": row["alias"],
        "is_head": heads.get(group, {}).get("head_id") == row["id"],
        "profile_revision": row["profile_revision"],
    }


def _record(db, name):
    db.execute(
        """INSERT INTO member_terms(member,generation,member_no,alias)
           SELECT id,generation,member_no,alias FROM members
           WHERE id=? AND binding_id IS NOT NULL AND member_no IS NOT NULL
           ON CONFLICT(member,generation) DO UPDATE SET alias=excluded.alias""",
        (name,),
    )


def initialize(db):
    """Allocate once, including the order v1.4 actually displayed, never generation as number."""
    db.executemany("INSERT OR IGNORE INTO committee_groups(group_id) VALUES(?)", [(g,) for g in LABELS])
    rows = db.execute(
        """SELECT * FROM members WHERE adapter IN ('codex','antigravity')
           AND member_no IS NULL ORDER BY rowid"""
    ).fetchall()
    for row in rows:
        group, name = row["adapter"], row["id"]
        evidence = db.execute(
            """SELECT previous_generation,generation FROM seat_events
               WHERE member=? AND action IN ('connect','reconnect','disconnect','join','release','replace','end')""",
            (name,),
        )
        generations = {v for pair in evidence for v in pair if v is not None}
        if row["binding_id"]:
            generations.add(row["generation"])
        number = None
        for gen in sorted(generations):
            number = _number(db, group)
            db.execute(
                "INSERT INTO member_terms(member,generation,member_no,alias) VALUES(?,?,?,?)",
                (name, gen, number, ""),
            )
        db.execute("UPDATE members SET member_no=? WHERE id=?", (number or _number(db, group), name))
        if row["binding_id"]:
            db.execute(
                """UPDATE committee_groups SET head_id=?,head_revision=head_revision+1
                   WHERE group_id=? AND head_id IS NULL""",
                (name, group),
            )


def _alias(db, group, name, value):
    raw = value.strip()
    require(
        len(raw) <= 16 and all(not unicodedata.category(c).startswith("C") for c in raw),
        "alias",
        "别名最多 16 个字，不能含控制字符",
        422,
    )
    alias = " ".join(raw.split())
    if not alias:
        return "", None
    key = unicodedata.normalize("NFKC", alias).casefold()
    compact = "".join(key.split())
    reserved = {
        "组长",
        "委员",
        "委员长",
        "chair",
        "leader",
        "all",
        "heads",
        "head",
        "codex",
        "antigravity",
        "codex组长",
        "antigravity组长",
        "codex委员组",
        "antigravity委员组",
        *OFFICES,
    }
    require(
        compact not in reserved
        and not compact.startswith("@")
        and not re.fullmatch(r"(?:[ca]|(?:codex|antigravity)?委员|(?:codex|antigravity)_)\d+", compact)
        and not db.execute("SELECT 1 FROM members WHERE id=?", (compact,)).fetchone(),
        "alias",
        "请避开组名、职务和委员编号",
        422,
    )
    require(
        not db.execute(
            "SELECT 1 FROM members WHERE adapter=? AND alias_key=? AND id<>?", (group, key, name)
        ).fetchone(),
        "alias",
        "本组已有这个别名，请换一个",
    )
    return alias, key


def _log(db, now, name, action, note):
    from . import seats

    m = _entry(db, name)
    seats.log(db, now, name, action, new=m["generation"] if m["binding_id"] else None, reason=note)


def add(db, now, adapter, alias=""):
    """Called only inside the transaction approving an authenticated native applicant."""
    from . import routing, tasks

    require(adapter in LABELS, "adapter", "请选择委员组", 422)
    first = not expanded(db)
    unused = db.execute(
        """SELECT id,member_no FROM members WHERE adapter=? AND binding_id IS NULL
           AND target_hash IS NULL AND code_hash IS NULL AND control='team' AND busy=0
           AND NOT EXISTS(SELECT 1 FROM seat_terms WHERE member=members.id)
           AND NOT EXISTS(SELECT 1 FROM member_terms WHERE member=members.id)
           AND NOT EXISTS(SELECT 1 FROM delivery WHERE recipient=members.id)
           AND NOT EXISTS(SELECT 1 FROM message_routes WHERE recipient=members.id)
           AND NOT EXISTS(SELECT 1 FROM tasks WHERE assignee=members.id OR reviewer=members.id)
           ORDER BY member_no LIMIT 1""",
        (adapter,),
    ).fetchone()
    if unused:
        name, number = unused
    else:
        number = _number(db, adapter)
        name = f"{adapter}_{number}"
        while db.execute("SELECT 1 FROM members WHERE id=?", (name,)).fetchone():
            name += "_"
        db.execute(
            "INSERT INTO members(id,adapter,dynamic,member_no) VALUES(?,?,1,?)", (name, adapter, number)
        )
    if alias:
        value, key = _alias(db, adapter, name, alias)
        db.execute("UPDATE members SET alias=?,alias_key=? WHERE id=?", (value, key, name))
    if first and expanded(db):
        routing.seal(db)
        tasks.seal_versions(db)
    db.execute("UPDATE line_slot SET version=version+1")
    _log(db, now, name, "add_member", label(adapter, number, alias))
    return name


def connected(db, now, name):
    from . import routing, tasks

    row = _entry(db, name)
    group = row["adapter"]
    if group not in LABELS:
        return
    already_expanded = expanded(db)
    last = db.execute("SELECT max(generation) FROM member_terms WHERE member=?", (name,)).fetchone()[0]
    if last is not None and last != row["generation"]:
        db.execute(
            """UPDATE members SET member_no=?,alias='',alias_key=NULL,
               profile_revision=profile_revision+1 WHERE id=?""",
            (_number(db, group), name),
        )
    _record(db, name)
    if row["head_id"] is None and (not already_expanded or row["head_revision"] == 0):
        db.execute(
            """UPDATE committee_groups SET head_id=?,head_revision=head_revision+1
               WHERE group_id=?""",
            (name, group),
        )
    if not already_expanded and expanded(db):
        routing.seal(db)
        tasks.seal_versions(db)
    if last is None and not row["dynamic"] and expanded(db):
        routing.isolate_new_slot(db, name, now)


def disconnected(db, now, name):
    from . import routing

    if expanded(db):
        routing.freeze(db, now, "委员接线已暂停", endpoint=name)


def releasing(db, now, name):
    """A replacement is a new person. A pause retains the same identity and office."""
    from . import routing

    row = _entry(db, name)
    if row["head_id"] == name:
        others = db.execute("SELECT id FROM members WHERE adapter=? AND id<>?", (row["adapter"], name))
        require(
            not any(available(_entry(db, other[0])) for other in others),
            "head",
            "请先在本组委任另一位组长，再解绑或更换当前组长",
        )
        db.execute(
            "UPDATE committee_groups SET head_id=NULL,head_revision=head_revision+1 WHERE head_id=?",
            (name,),
        )
    _record(db, name)
    db.execute(
        "UPDATE members SET alias='',alias_key=NULL,profile_revision=profile_revision+1 WHERE id=?",
        (name,),
    )
    routing.freeze(db, now, "原委员已解绑", endpoint=name, revoked=True)


def manage(db, now, action, data):
    from . import routing

    name = data["agent_id"]
    m = _entry(db, name)
    group = m["adapter"]
    require(group in LABELS and m["binding_id"], "member", "请先接入该委员")
    if action == "set_link_paused":
        require(
            m["link_revision"] == data["expected_revision"]
            and all(m[k] == data[k] for k in ("binding_id", "generation", "epoch")),
            "stale",
            "接线状态已变化，请重新核对",
        )
        require(expanded(db) and m["linked"], "link", "请在已接通的委员组中操作")
        require(m["control"] == "team", "held", "请先结束该委员的人工接管")
        require(m["term_status"] in (None, "active"), "handoff", "请先完成交接")
        paused = data["paused"]
        if bool(m["link_paused"]) != paused:
            db.execute(
                "UPDATE members SET link_paused=?,link_revision=link_revision+1 WHERE id=?",
                (paused, name),
            )
            if paused:
                disconnected(db, now, name)
                db.execute(
                    """UPDATE delivery SET state='uncertain',note='暂停前已发出，请核实回执'
                       WHERE recipient=? AND state='delivering'""",
                    (name,),
                )
            _log(
                db,
                now,
                name,
                "pause_link" if paused else "resume_link",
                label(group, m["member_no"], m["alias"]),
            )
        return {
            "agent_id": name,
            "link_paused": paused,
            "link_revision": _entry(db, name)["link_revision"],
        }
    if action == "rename_member":
        require(m["profile_revision"] == data["expected_revision"], "stale", "委员资料已变，请核对")
        value, key = _alias(db, group, name, data["alias"])
        if m["alias"] != value:
            db.execute(
                """UPDATE members SET alias=?,alias_key=?,profile_revision=profile_revision+1
                   WHERE id=?""",
                (value, key, name),
            )
            _record(db, name)
            before = label(group, m["member_no"], m["alias"])
            _log(db, now, name, action, f"{before} → {value or '默认称呼'}")
        return {
            "agent_id": name,
            "alias": value,
            "profile_revision": _entry(db, name)["profile_revision"],
        }
    require(
        m["head_revision"] == data["expected_revision"]
        and all(m[k] == data[k] for k in ("binding_id", "generation", "epoch")),
        "stale",
        "组长或接线已变，请重新确认",
    )
    require(m["head_id"] != name, "head", "该委员已是组长")
    require(available(m), "head", "请先接通该委员并完成交接、结束接管")
    previous = _entry(db, m["head_id"]) if m["head_id"] else None
    old = label(group, previous["member_no"], previous["alias"]) if previous else "空缺"
    db.execute(
        "UPDATE committee_groups SET head_id=?,head_revision=head_revision+1 WHERE group_id=?",
        (name, group),
    )
    db.execute("UPDATE line_slot SET version=version+1")
    routing.freeze(db, now, "组长已变更", group=group)
    _log(db, now, name, action, f"{old} → {label(group, m['member_no'], m['alias'])}")
    return {"group_id": group, "head_id": name, "head_revision": m["head_revision"] + 1}


def require_route(db, sender, recipient):
    require(sender != recipient, "recipient", "请选择其他委员", 422)
    if not expanded(db):
        return
    if recipient == CHAIR:
        return
    dest = _entry(db, recipient)
    if sender != CHAIR:
        source = _entry(db, sender)
        require(
            source["adapter"] == dest["adapter"]
            or (source["head_id"] == sender and dest["head_id"] == recipient),
            "audience",
            "跨组联系须经两位组长，请先联系本组组长",
            403,
        )
        require(available(source), "unavailable", "请先接通原对话并完成交接")
    require(available(dest), "unavailable", "目标委员暂未接通、接管中或待交接，请核对接线")


def require_retry(db, mid, name):
    row = db.execute(
        "SELECT stale FROM message_routes WHERE message_id=? AND recipient=?", (mid, name)
    ).fetchone()
    require(not row or not row["stale"], "stale", "原收件权限已变化，请核对后重新发起")


def directory(db, actor):
    heads = offices(db)
    own = actor["adapter"]
    is_head = heads.get(own, {}).get("head_id") == actor["id"]
    visible = []
    for r in db.execute("SELECT id FROM members ORDER BY adapter,member_no,id"):
        m = _entry(db, r["id"])
        if m["adapter"] == own or (is_head and m["head_id"] == m["id"]):
            visible.append(
                {
                    "agent_id": m["id"],
                    "available": available(m),
                    "generation": m["generation"],
                    "link_revision": m["link_revision"],
                    **profile(m, heads),
                }
            )
    return {"members": visible, "member_id": actor["id"], "head_revisions": revisions(db)}
