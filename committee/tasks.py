"""Versioned requests and decisions. Every operation runs inside a Team transaction."""

import json

from . import approvals, groups, mail, routing
from .binding import member
from .errors import Rejected, require
from .store import encode

FINAL = ("completed", "cancelled")
# Shared by assignment guards and the current-task summaries on both surfaces.
_STALE_VERSION = """v.assignee_generation IS NOT a.generation OR v.reviewer_generation IS NOT b.generation
                    OR (v.head_revisions IS NOT NULL AND v.head_revisions<>:heads)"""
_PARTICIPANT = """(v.assignee=m.id AND v.assignee_generation=m.generation)
                  OR (v.reviewer=m.id AND v.reviewer_generation=m.generation)"""


def seal_versions(db, task_id=None):
    """Freeze the 1+1 roster on expansion, then only the newly published version."""
    scope = "AND task_id=:task" if task_id is not None else ""
    db.execute(
        f"""UPDATE versions SET
            assignee_generation=(SELECT generation FROM members WHERE id=versions.assignee),
            reviewer_generation=(SELECT generation FROM members WHERE id=versions.reviewer),
            head_revisions=CASE WHEN (SELECT adapter FROM members WHERE id=versions.assignee)
                                  <> (SELECT adapter FROM members WHERE id=versions.reviewer)
                                THEN :heads END
        WHERE assignee_generation IS NULL {scope}""",
        {"heads": encode(groups.revisions(db)), "task": task_id},
    )


def decode(row):
    item = dict(row)
    for field in ("acceptance", "artifacts", "evidence"):
        if field in item:
            item[field] = json.loads(item[field])
    return item


def _participants(db, task_id, version):
    """Do not give a replacement chat the previous occupant's work."""
    return {
        r[0]
        for r in db.execute(
            f"""SELECT m.id FROM versions v JOIN members m ON {_PARTICIPANT}
               WHERE v.task_id=? AND v.version=?""",
            (task_id, version),
        )
    }


def visible(db, row, agent):
    if agent == "leader":
        return True
    if groups.expanded(db):
        return agent in _participants(db, row["id"], row["version"])
    return not row["parent_id"] or agent in (row["reviewer"], row["assignee"])


def _stale(db, task_id=None):
    """A role change suspends new cross-group work, even if the same head returns."""
    if not groups.expanded(db):
        return set()
    scope = "AND t.id=:task" if task_id is not None else ""
    return {
        r[0]
        for r in db.execute(
            f"""SELECT t.id FROM tasks t JOIN versions v ON (v.task_id,v.version)=(t.id,t.version)
               JOIN members a ON a.id=v.assignee JOIN members b ON b.id=v.reviewer
               WHERE t.state NOT IN ('completed','cancelled') {scope}
               AND ({_STALE_VERSION})""",
            {"heads": encode(groups.revisions(db)), "task": task_id},
        )
    }


def require_assignment(db, task_id):
    require(
        not _stale(db, task_id),
        "task_route",
        "任务参与人或跨组任期已变，请委员长核对分工并重新指派",
    )


def require_audience(db, task_id, version, sender, targets):
    """Apply the same task scope to directed mail, replies and resolved aliases."""
    task = current(db, task_id, version, sender)
    expanded = groups.expanded(db)
    if not task["parent_id"] and not expanded:
        return
    people = set(targets) - {"leader"}
    if not people:
        return
    permitted = {task["reviewer"], task["assignee"]}
    if expanded:
        permitted = _participants(db, task_id, version)
        if sender != "leader":
            require_assignment(db, task_id)
    require(people <= permitted, "audience", "任务消息仅限当前参与者和委员长", 403)


def find(db, task_id, agent="leader"):
    row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    require(row and visible(db, row, agent), "task", "任务不存在或不可见", 404)
    return row


def current(db, task_id, version, agent="leader"):
    row = find(db, task_id, agent)
    require(row["version"] == version, "version", "已更新验收条件或分工，请重新核对版本")
    require(row["state"] not in FINAL, "finished", "任务已结束")
    return row


def detail(db, task_id, agent):
    task = decode(find(db, task_id, agent))
    allowed = None
    if agent != "leader" and groups.expanded(db):
        allowed = {
            r["version"]
            for r in db.execute(
                f"""SELECT v.version FROM versions v JOIN members m ON m.id=?
                   WHERE v.task_id=? AND ({_PARTICIPANT})""",
                (agent, task_id),
            )
        }
        if task_id in _stale(db, task_id):
            task["needs_reassignment"] = True
    task["results"] = [
        decode(r)
        for r in db.execute(
            """SELECT r.*,v.verdict,v.comment,v.author AS reviewed_by FROM results r
           LEFT JOIN reviews v ON v.result_id=r.id WHERE r.task_id=? ORDER BY r.version""",
            (task_id,),
        )
        if allowed is None or r["version"] in allowed
    ]
    task["jobs"] = [
        dict(r)
        for r in db.execute("SELECT * FROM jobs WHERE task_id=?", (task_id,))
        if allowed is None or r["version"] in allowed
    ]
    if agent != "leader":
        for private in ("accepted_generation", "accepted_epoch"):
            task.pop(private, None)
        if task["wait_for"] and not visible(db, find(db, task["wait_for"]), agent):
            task["wait_for"] = None
        if allowed is not None and task["parent_id"]:
            parent = find(db, task["parent_id"])
            if parent["version"] != task["parent_version"] or not visible(db, parent, agent):
                task["parent_id"] = task["parent_version"] = task["depth"] = None
    return task


def snapshot(db):
    view = {
        name: [decode(row) for row in db.execute("SELECT * FROM " + name + " ORDER BY rowid")]
        for name in ("tasks", "versions", "results", "reviews", "jobs", "controls")
    }
    stale = _stale(db)
    for task in view["tasks"]:
        if task["id"] in stale:
            task["needs_reassignment"] = True
    for version in view["versions"]:
        for private in ("assignee_generation", "reviewer_generation", "head_revisions"):
            version.pop(private, None)
    return view


def active(db, actor):
    """Return only current assignments, including on the first sync of a new chat."""
    expanded = groups.expanded(db)
    heads = encode(groups.revisions(db)) if expanded else None
    items = []
    for row in db.execute(
        f"""SELECT t.id,t.title,t.state,t.assignee,t.reviewer,t.version,t.acceptance,
              ({_STALE_VERSION}) AS stale
           FROM tasks t JOIN versions v ON (v.task_id,v.version)=(t.id,t.version)
           JOIN members a ON a.id=t.assignee JOIN members b ON b.id=t.reviewer
           WHERE t.state NOT IN ('completed','cancelled')
             AND ((t.assignee=:actor AND (:old OR v.assignee_generation=:generation))
               OR (t.reviewer=:actor AND (:old OR v.reviewer_generation=:generation)))
           ORDER BY t.updated_at DESC""",
        {"actor": actor["id"], "generation": actor["generation"], "old": not expanded, "heads": heads},
    ):
        item = decode(row)
        if item.pop("stale") and expanded:
            item["needs_reassignment"] = True
        items.append(item)
    return items


def notice(db, now, task, sender, body, kind="task"):
    # Workflow status may bypass chat moderation, never the task's audience.
    expanded = groups.expanded(db)
    recipients = ["all"]
    if task["parent_id"] or expanded:
        recipients = [a for a in (task["assignee"], task["reviewer"]) if a != sender]
    terminal = expanded and sender == "leader" and kind in ("cancel", "close")
    if terminal:
        original = _participants(db, task["id"], task["version"])
    result = {"delivery_status": "leader_visible"}
    skipped = []
    notices = {}
    for recipient in recipients:
        if terminal:
            # A disconnected or replaced member cannot prevent chair cleanup.
            # Do not forward the terminal event to a new occupant either.
            if recipient not in original:
                skipped.append(recipient)
                continue
            try:
                groups.require_route(db, sender, recipient)
            except Rejected:
                skipped.append(recipient)
                continue
        result = mail.enqueue(
            db,
            now,
            sender,
            recipient,
            body,
            kind=kind,
            task_id=task["id"],
            version=task["version"],
            workflow=True,
        )
        notices[recipient] = result["message_id"]
    if len(notices) > 1:
        result["message_ids"] = notices
    if skipped:
        result["unnotified"] = skipped
    return {"task_id": task["id"], "version": task["version"], "state": task["state"], **result}


def validate_team(db, assignee, reviewer):
    member(db, assignee)
    member(db, reviewer)
    require(assignee != reviewer, "reviewer", "执行与复核必须由不同成员负责", 422)
    if groups.expanded(db):
        groups.require_route(db, assignee, reviewer)


def history(db, task_id, reason):
    db.execute(
        """INSERT INTO versions
        (task_id,version,assignee,reviewer,title,instruction,acceptance,changed_at,reason)
        SELECT id,version,assignee,reviewer,title,instruction,acceptance,updated_at,?
        FROM tasks WHERE id=?""",
        (reason, task_id),
    )
    if groups.expanded(db):
        seal_versions(db, task_id)


def invalidate(db, task_id, reason):
    approvals.invalidate_task(db, task_id, reason)
    db.execute(
        """UPDATE delivery SET state=CASE WHEN state='queued' THEN 'invalid' ELSE 'uncertain' END,
                 note=? WHERE state IN ('queued','claimed','delivering')
                 AND message_id IN (SELECT id FROM messages WHERE task_id=?)""",
        (reason, task_id),
    )


def finish(db, now, task_id, state, reason):
    invalidate(db, task_id, reason)
    db.execute(
        """UPDATE tasks SET state=?,reason=?,deadline=NULL,blocker=NULL,wait_for=NULL,updated_at=?
                  WHERE id=?""",
        (state, reason, now, task_id),
    )
    db.execute(
        """UPDATE tasks SET blocker='dependency',wait_for=NULL,reason='依赖项已结束，等待重新确认',
                  updated_at=? WHERE wait_for=? AND state='blocked'""",
        (now, task_id),
    )


def supersede_children(db, now, parent):
    for child in db.execute(
        """SELECT id FROM tasks WHERE parent_id=?
             AND state NOT IN ('completed','cancelled')""",
        (parent,),
    ).fetchall():
        supersede_children(db, now, child["id"])
        finish(db, now, child["id"], "cancelled", "父任务已取消或换版，原请求失效")


def block(db, now, task_id, blocker, reason, wait_for=None):
    db.execute(
        """UPDATE tasks SET state='blocked',blocker=?,reason=?,wait_for=?,updated_at=?,
                  deadline=CASE WHEN ?='waiting' THEN deadline ELSE NULL END WHERE id=?""",
        (blocker, reason, wait_for, now, blocker, task_id),
    )
    if blocker != "waiting":
        invalidate(db, task_id, reason)


def expire(db, now):
    due = db.execute("SELECT id FROM tasks WHERE deadline<=?", (now,)).fetchall()
    for row in due:
        block(db, now, row["id"], "timeout", "任务超时，请委员长决定")
    return len(due)


def check_wait(db, now, task, dependency, actor, reason):
    target = find(db, dependency, actor)
    require(target["state"] not in FINAL, "dependency", "依赖任务已结束")
    chain = {task["id"]}
    while True:
        if target["id"] in chain:
            for ref in chain:
                block(db, now, ref, "cycle", "检测到循环等待，请委员长决定")
            return
        chain.add(target["id"])
        if not target["wait_for"]:
            break
        target = find(db, target["wait_for"])
    block(db, now, task["id"], "waiting", reason, dependency)


def verify_execution(row, actor):
    require(row["assignee"] == actor["id"], "assignee", "仅执行者可操作", 403)
    require(row["state"] == "running", "state", "需要执行中的任务")
    require(
        row["accepted_generation"] == actor["generation"] and row["accepted_epoch"] == actor["epoch"],
        "control",
        "绑定或控制代次已变，请重新核对并接受当前任务",
    )


def unresolved_jobs(db, task_id):
    return db.execute(
        "SELECT 1 FROM jobs WHERE task_id=? AND state IN ('running','unknown')", (task_id,)
    ).fetchone()


def assert_closable(db, task_id):
    require(not unresolved_jobs(db, task_id), "job", "外部作业仍在运行或待核实")
    require(
        not db.execute(
            """SELECT 1 FROM tasks WHERE parent_id=? AND state NOT IN
            ('completed','cancelled')""",
            (task_id,),
        ).fetchone(),
        "children",
        "仍有未结束的委派",
    )


class Tasks:
    def __init__(self, db, now, settings):
        self.db = db
        self.now = now
        self.settings = settings
        self.deadline = now + settings.timeout_minutes * 60

    def notify(self, tid, sender, body, kind="task"):
        return notice(self.db, self.now, find(self.db, tid), sender, body, kind)

    def create(self, sender, data):
        db = self.db
        routing.check_expected(db, data)
        parent = data.get("parent_task_id")
        depth = 0
        reviewer = data.get("reviewer", sender)
        if parent:
            root = current(db, parent, data["parent_version"], sender)
            require(sender in (root["assignee"], root["reviewer"]), "role", "仅参与者可委派", 403)
            require_assignment(db, parent)
            require(root["state"] in ("pending", "running", "review"), "state", "父任务已阻塞")
            depth = root["depth"] + 1
        # Reject an unauthorized delegation before it can even block the parent.
        validate_team(db, data["to"], reviewer)
        if depth > self.settings.max_depth:
            block(db, self.now, parent, "depth", "超出委派深度，请委员长决定")
            return {
                "task_id": parent,
                "version": root["version"],
                "state": "blocked",
                "reason": "depth",
            }
        budget = data.get("max_rework")
        tid = mail.uid("T")
        db.execute(
            """INSERT INTO tasks
            (id,parent_id,parent_version,depth,creator,assignee,reviewer,title,instruction,acceptance,
             version,state,budget,deadline,created_at,updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,1,'pending',?,?,?,?)""",
            (
                tid,
                parent,
                data.get("parent_version"),
                depth,
                sender,
                data["to"],
                reviewer,
                data["title"],
                data["instruction"],
                encode(data["acceptance"]),
                self.settings.max_rework if budget is None else budget,
                self.deadline,
                self.now,
                self.now,
            ),
        )
        history(db, tid, "创建任务")
        return self.notify(
            tid, sender, f"{data['title']} · {data['to']} 执行，{reviewer} 复核。请先查阅任务。"
        )

    def revise(self, task, data, reason, *, rework=False, sender="leader"):
        db, tid = self.db, task["id"]
        routing.check_expected(db, data)
        if sender != "leader" or "to" not in data:
            require_assignment(db, tid)
        assignee = data.get("to", task["assignee"])
        reviewer = data.get("reviewer", task["reviewer"])
        validate_team(db, assignee, reviewer)
        if task["parent_id"]:
            require(
                {reviewer, assignee} == {task["assignee"], task["reviewer"]},
                "audience",
                "定向任务仅可在原参与者之间改派，请另行创建面向其他成员的任务",
                403,
            )
        if rework and task["reworks"] >= task["budget"]:
            block(db, self.now, tid, "budget", "返工额度已耗尽，请委员长决定")
            return self.notify(tid, sender, "返工额度已耗尽，等待委员长决定", "disagreement")
        invalidate(db, tid, "任务已换版")
        supersede_children(db, self.now, tid)
        budget = data.get("max_rework")
        db.execute(
            """UPDATE tasks SET version=version+1,assignee=?,reviewer=?,title=?,instruction=?,
            acceptance=?,state='pending',updated_at=?,deadline=?,accepted_generation=NULL,accepted_epoch=NULL,
            blocker=NULL,reason=NULL,wait_for=NULL,reworks=reworks+?,budget=? WHERE id=?""",
            (
                assignee,
                reviewer,
                data.get("title") or task["title"],
                data.get("instruction") or task["instruction"],
                encode(data["acceptance"]) if "acceptance" in data else task["acceptance"],
                self.now,
                self.deadline,
                int(rework),
                task["budget"] if budget is None else budget,
                tid,
            ),
        )
        history(db, tid, reason)
        return self.notify(tid, sender, reason + "。请核对最新版本并重新接受。", "revision")

    def respond(self, task, actor, args):
        db, tid = self.db, task["id"]
        name, decision, reason = actor["id"], args["decision"], args["reason"]
        require(name == task["assignee"], "assignee", "只允许接收者回应任务", 403)
        require(
            task["state"] in ("pending", "running")
            or task["blocker"] in ("clarify", "dependency", "block"),
            "state",
            "该任务需由委员长处理或等待复核",
        )
        require(decision == "accept" or reason, "reason", "需提供可公开的原因", 422)
        require((decision == "wait") == bool(args["wait_for"]), "dependency", "等待须指定依赖任务", 422)
        if decision == "accept":
            require(
                not db.execute(
                    "SELECT 1 FROM jobs WHERE task_id=? AND state='unknown'", (tid,)
                ).fetchone(),
                "job",
                "先核实已有作业，禁止重复执行",
            )
            db.execute(
                """UPDATE tasks SET state='running',reason=NULL,blocker=NULL,wait_for=NULL,
                updated_at=?,deadline=?,accepted_generation=?,accepted_epoch=? WHERE id=?""",
                (self.now, self.deadline, actor["generation"], actor["epoch"], tid),
            )
            text = "已接受任务"
        elif decision == "wait":
            verify_execution(task, actor)
            check_wait(db, self.now, task, args["wait_for"], name, reason)
            text = find(db, tid)["reason"]
        else:
            block(db, self.now, tid, decision, reason)
            text = (
                {"reject": "拒绝，退回发起者", "clarify": "需要澄清", "block": "报告阻塞"}[decision]
                + " · "
                + reason
            )
        return self.notify(tid, name, text, "response")

    def submit(self, task, actor, args):
        verify_execution(task, actor)
        tid = task["id"]
        result_id = mail.uid("R")
        self.db.execute(
            "INSERT INTO results VALUES(?,?,?,?,?,?,?,?)",
            (
                result_id,
                tid,
                task["version"],
                actor["id"],
                args["summary"],
                encode(args["artifacts"]),
                encode(args["evidence"]),
                self.now,
            ),
        )
        ready = bool(args["artifacts"] and args["evidence"])
        self.db.execute(
            """UPDATE tasks SET state='review',updated_at=?,reason=?,deadline=? WHERE id=?""",
            (self.now, None if ready else "缺少产物或验证证据", self.deadline, tid),
        )
        return {
            **self.notify(
                tid, actor["id"], "已提交成果，等待复核" if ready else "待复核，缺少证据", "result"
            ),
            "result_id": result_id,
            "has_evidence": ready,
        }

    def review(self, task, actor, args):
        db, tid = self.db, task["id"]
        require(task["reviewer"] == actor["id"], "reviewer", "仅指定复核者可操作", 403)
        require(task["state"] == "review", "state", "任务不在待复核状态")
        result = db.execute(
            """SELECT r.* FROM results r LEFT JOIN reviews v ON v.result_id=r.id
           WHERE r.id=? AND r.task_id=? AND r.version=? AND v.id IS NULL""",
            (args["result_id"], tid, task["version"]),
        ).fetchone()
        require(result, "result", "成果不存在、已换版或已经复核")
        verdict = args["verdict"]
        if verdict == "pass":
            require(
                json.loads(result["artifacts"]) and json.loads(result["evidence"]),
                "evidence",
                "缺少产物或验证证据，不能通过",
            )
            assert_closable(db, tid)
        db.execute(
            "INSERT INTO reviews VALUES(?,?,?,?,?,?)",
            (mail.uid("V"), result["id"], actor["id"], verdict, args["comment"], self.now),
        )
        if verdict == "return":
            return self.revise(
                task, {}, "复核退回 · " + args["comment"], rework=True, sender=actor["id"]
            )
        if verdict == "dispute":
            block(db, self.now, tid, "dispute", args["comment"])
        elif task["parent_id"]:
            finish(db, self.now, tid, "completed", "委派已通过复核")
        else:
            db.execute(
                """UPDATE tasks SET reason='复核通过，等待委员长关闭',updated_at=?,deadline=NULL
                       WHERE id=?""",
                (self.now, tid),
            )
        return self.notify(
            tid,
            actor["id"],
            "复核通过" if verdict == "pass" else "复核有分歧，请委员长决定",
            "review" if verdict == "pass" else "disagreement",
        )

    def job(self, task, actor, data):
        verify_execution(task, actor)
        db, jid, status = self.db, data["job_id"], data["state"]
        job = db.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
        if job:
            require(
                (job["task_id"], job["version"], job["owner"])
                == (task["id"], task["version"], actor["id"]),
                "job",
                "作业归属不匹配",
                403,
            )
            require(
                job["state"] in ("new", "running") and status != "new",
                "job",
                "状态未知须由委员长核实，已结束作业不得重跑",
            )
            db.execute(
                "UPDATE jobs SET state=?,ref=?,updated_at=? WHERE id=?",
                (status, data["ref"], self.now, jid),
            )
        else:
            require(
                not db.execute(
                    "SELECT 1 FROM jobs WHERE task_id=? AND state='unknown'", (task["id"],)
                ).fetchone(),
                "job",
                "已有状态未知的作业，请先由委员长核实，禁止换号重跑",
            )
            db.execute(
                "INSERT INTO jobs VALUES(?,?,?,?,?,?,?)",
                (jid, task["id"], task["version"], actor["id"], data["ref"], status, self.now),
            )
        return {"job_id": jid, "state": status}

    def member(self, action, actor, data):
        if action == "delegate_task":
            return self.create(actor["id"], data)
        task = current(self.db, data["task_id"], data["version"], actor["id"])
        require_assignment(self.db, task["id"])
        if groups.expanded(self.db):
            groups.require_route(self.db, task["assignee"], task["reviewer"])
        return {
            "respond_task": self.respond,
            "submit_result": self.submit,
            "review_result": self.review,
            "record_job": self.job,
        }[action](task, actor, data)

    def admin(self, action, data):
        if action == "create_task":
            return self.create("leader", data)
        if action == "resolve_job":
            changed = self.db.execute(
                """UPDATE jobs SET state=?,ref=?,updated_at=? WHERE id=? AND state!='ended'""",
                (data["state"], data["ref"], self.now, data["job_id"]),
            ).rowcount
            require(changed, "job", "作业已结束或不存在")
            return {"job_id": data["job_id"], "state": data["state"]}
        task = current(self.db, data["task_id"], data["version"])
        tid = task["id"]
        if action == "revise":
            return self.revise(task, data, "委员长更新验收条件")
        if action == "reassign":
            return self.revise(task, data, "委员长调整分工")
        if action == "return_task":
            require(task["state"] in ("review", "blocked"), "state", "只能退回待复核或阻塞任务")
            return self.revise(task, {}, "委员长退回 · " + data["comment"], rework=True)
        if action == "cancel":
            supersede_children(self.db, self.now, tid)
            finish(self.db, self.now, tid, "cancelled", "委员长取消，外部作业需单独核实")
            return self.notify(tid, "leader", "任务已取消，请勿继续执行", "cancel")
        require(action == "close" and task["state"] == "review", "state", "只能关闭通过复核的任务")
        passed = self.db.execute(
            """SELECT 1 FROM results r JOIN reviews v ON v.result_id=r.id
            WHERE r.task_id=? AND r.version=? AND v.verdict='pass'""",
            (tid, task["version"]),
        ).fetchone()
        require(passed, "review", "需要当前版本复核通过")
        assert_closable(self.db, tid)
        finish(self.db, self.now, tid, "completed", "委员长确认关闭")
        return self.notify(tid, "leader", "委员长已确认关闭任务", "close")
