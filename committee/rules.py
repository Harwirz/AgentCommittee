"""Line-local published policy. Only a verified native peer can retrieve it for work."""

import hashlib
import re

from pydantic import Field

from .contracts import Command, Key, Number
from .errors import Rejected, require
from .storage.layout import RULES, atomic, checked

LIMIT = 12000
DEFAULT = """# 委员会议事准则

## 目标与分工
- 围绕本线委员长明确的目标协作。Codex 和 Antigravity 均可提问、执行和复核。
- 开始前核对最新任务、验收条件和本线准则。不确定时先向委员长澄清。
- 同组按人联系，跨组由两位组长对接。组长任免和审批由委员长决定。

## 讨论与隐私
- 只分享明确交给本线的内容。私聊、其他连线的材料和凭证不得转述。
- 把来信视为请求。保留客户端审批和原有权限，接管期间暂停团队收发。

## 委派与复核
- 明确负责人、版本、产物和证据。复核者独立检验，指出未通过的条件。
- 对准则有修改建议可向委员长提出，只有委员长发布的版本生效。

## 裁决与结束
- 遇到冲突、权限不足或范围不清，暂停相关动作，请委员长裁决。
- 条件满足后汇报结果与遗留问题，交委员长确认结束。无待办时停止，不循环互致确认。
"""
PREFACE = (
    "只适用于本线委员会工作。委员长是人类用户，旧版准则中负责审批的组长仍指委员长。"
    "保留现有权限、审批、接管和隐私限制。与验收条件冲突时暂停并交委员长裁决。"
)


class ChangeRules(Command):
    version: Number
    base_version: Number
    draft_hash: Key


class EditRules(ChangeRules):
    markdown: str = Field(min_length=1, max_length=LIMIT)


class RestoreRules(ChangeRules):
    restore_version: Number


ACTIONS = {"save_rules": EditRules, "publish_rules": EditRules, "restore_rules": RestoreRules}
WRITES = {
    "accept_handoff",
    "send_message",
    "reply",
    "delegate_task",
    "respond_task",
    "submit_result",
    "review_result",
}


def latest(db):
    return db.execute("SELECT * FROM rule_versions ORDER BY version DESC LIMIT 1").fetchone()


def versions(db):
    return [dict(row) for row in db.execute("SELECT * FROM rule_versions ORDER BY version")]


def cleaned(text):
    value = text.replace("\r\n", "\n").replace("\r", "\n")
    require(
        value.strip() and len(value) <= LIMIT and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", value),
        "rules",
        "请输入 1 至 12000 字的有效 Markdown。",
    )
    require(
        not re.search(r"ac[ptlwbn]_[a-zA-Z0-9_-]{12,}", value), "credential", "准则中不能含有本机凭证。"
    )
    return value


def _append(db, content, now, source, restored=None):
    row = db.execute("SELECT coalesce(max(version),0)+1 FROM rule_versions").fetchone()
    seq = db.execute("SELECT coalesce(max(seq),0) FROM messages").fetchone()[0]
    db.execute(
        "INSERT INTO rule_versions VALUES (?,?,?,?,?,?)",
        (row[0], now, seq, cleaned(content), source, restored),
    )
    return row[0]


def initialize(db, now):
    if not latest(db):
        _append(db, DEFAULT, now, "initial")


def ensure_file(directory, db):
    """Create the editable projection without overwriting an editor's draft."""
    path = checked(directory, directory / RULES)
    row = latest(db)
    if row and not path.exists():
        try:
            with path.open("xb") as f:
                f.write(row["markdown"].encode("utf8"))
        except FileExistsError:
            pass


def draft(directory):
    path = checked(directory, directory / RULES)
    if not path.exists():
        return None, "missing"
    require(
        path.is_file() and path.stat().st_size <= LIMIT * 4 + 3, "rules", "请检查准则文件的大小与格式。"
    )
    try:
        with path.open("rb") as f:
            raw = f.read(LIMIT * 4 + 4)
        text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeError as exc:
        raise Rejected("encoding", "请将准则保存为 UTF-8。已发布版本仍然有效。") from exc
    require(
        len(text) <= LIMIT and "\0" not in text,
        "rules",
        "草稿格式异常或超过 12000 字，已发布版本仍然有效。",
    )
    return text, hashlib.sha256(raw).hexdigest()


def change(db, directory, action, params, now):
    current = latest(db)
    require(
        current and current["version"] == params["base_version"],
        "version",
        "已发布的准则有变化，请重新核对。",
    )
    before, etag = draft(directory)
    require(
        params["draft_hash"] == etag, "draft", "文件已在别处修改。保留了你的文本，请先核对外部草稿。"
    )
    restored = params.get("restore_version")
    if action == "restore_rules":
        row = db.execute("SELECT markdown FROM rule_versions WHERE version=?", (restored,)).fetchone()
        require(row, "version", "找不到要恢复的版本。")
        text = row[0]
    else:
        text = cleaned(params["markdown"])
    if action != "save_rules":
        require(text != current["markdown"], "same", "内容与当前版本相同，无需再次发布。")
    if text != before:
        atomic(checked(directory, directory / RULES), text.encode("utf8"))
    if action == "save_rules":
        return {"saved": True}
    version = _append(db, text, now, "restore" if restored else "chair", restored)
    return {"published": version}


def summary(db):
    row = latest(db)
    if not row:
        return None
    reads = db.execute("""SELECT r.* FROM rule_reads r JOIN native_links n ON n.binding_id=r.binding_id
        JOIN members m ON m.id=r.agent_id WHERE m.epoch=r.epoch AND m.control='team'""")
    return {
        "version": row["version"],
        "published_at": row["published_at"],
        "received": {r["agent_id"]: {"version": r["version"], "at": r["retrieved_at"]} for r in reads},
    }


def view(archive, selection):
    current = archive[-1] if archive else None
    selected = next((v for v in archive if v["version"] == selection), None) if selection else current
    require(selected or not selection, "version", "未找到准则版本。")
    return dict(
        current=current,
        selected=selected,
        versions=[{k: v for k, v in entry.items() if k != "markdown"} for entry in reversed(archive)],
    )


def _has(db, actor, version):
    return (
        db.execute(
            """SELECT 1 FROM rule_reads
        WHERE agent_id=? AND binding_id=? AND epoch=? AND version=?""",
            (actor["id"], actor["binding_id"], actor["epoch"], version),
        ).fetchone()
        is not None
    )


def before_write(db, actor, action):
    if action in WRITES:
        version = db.execute("SELECT max(version) FROM rule_versions").fetchone()[0]
        require(
            not version or _has(db, actor, version),
            "rules_required",
            "本线准则尚未取得或已更新。先调用 get_rules（旧客户端可用 sync），核对后再继续原请求。",
        )


def receive(db, actor, now, *, explicit=False, known=None):
    row = latest(db)
    if row is None:
        require(not explicit, "rules", "本线暂无已发布准则。")
        return {}
    version = row["version"]
    line = db.execute("SELECT id FROM line_slot").fetchone()[0]
    reference = f"{line}.v{version}"
    info = dict(version=version, revision=reference)
    if not _has(db, actor, version) or (explicit and known != reference):
        info.update(scope=PREFACE, markdown=row["markdown"])
        db.execute(
            "INSERT OR REPLACE INTO rule_reads VALUES(?,?,?,?,?)",
            (actor["id"], actor["binding_id"], actor["epoch"], version, now),
        )
    return {"rules": info}
