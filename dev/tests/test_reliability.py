import sqlite3
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from committee import launcher
from committee.config import Settings
from committee.core import Team
from committee.errors import Rejected
from committee.store import digest, encode
from dev.exercises.simulation import SimulatedMember, lead
from dev.tests.support import new_id


def test_rebind_cannot_replay_a_write(group):
    team, a, _ = group
    rid = new_id()
    original = a("send_message", to="antigravity", body="一次操作", request_id=rid)
    assert original == a("send_message", to="antigravity", body="一次操作", request_id=rid)
    a.pair()
    with pytest.raises(Rejected):
        a("send_message", to="antigravity", body="一次操作", request_id=rid)
    assert len(team.state()["messages"]) == 1


def test_old_hold_receipt_cannot_report_a_new_lock_or_skip_sync(group):
    team, a, _ = group
    rid = new_id()
    original = a("hold_self", request_id=rid)
    assert a("hold_self", request_id=rid) == original
    lead(team, "resume", agent_id="codex", epoch=1, choice="continue")
    with pytest.raises(Rejected, match="回执已经失效"):
        a("hold_self", request_id=rid)
    with pytest.raises(Rejected, match="sync"):
        a("read_inbox")
    a("sync")
    assert team.state()["members"][0]["control"] == "team"


def test_original_probe_request_ids_remain_idempotent(group):
    team, a, _ = group
    rid = new_id()
    expected = a("send_message", to="antigravity", body="首次探测", request_id=rid)
    old = dict(
        to="antigravity", body="首次探测", kind="message", task_id=None, version=None, expires_in=None
    )
    binding = team.state()["members"][0]["binding_id"]
    with team.store.transaction() as db:
        db.execute(
            "UPDATE requests SET principal=?,digest=? WHERE request_id=?",
            (binding, digest(encode(["send_message", old])), rid),
        )
    a.team = Team(team.store.path, team.settings)
    assert a("send_message", to="antigravity", body="首次探测", request_id=rid) == expected
    a.pair()
    with pytest.raises(Rejected):
        a("send_message", to="antigravity", body="首次探测", request_id=rid)
    assert len(a.team.state()["messages"]) == 1


def test_concurrent_leader_writes_one_task(group):
    team, _, _ = group
    payload = dict(
        request_id=new_id(),
        to="codex",
        reviewer="antigravity",
        title="工作",
        instruction="检查输入",
        acceptance=["给出实际结果"],
    )

    def publish(_):
        return lead(team, "create_task", **payload)

    with ThreadPoolExecutor(max_workers=8) as pool:
        receipts = list(pool.map(publish, range(24)))
    assert len({r["task_id"] for r in receipts}) == 1
    assert len(team.state()["tasks"]) == 1
    assert Counter(d["recipient"] for d in team.state()["deliveries"]) == {"codex": 1, "antigravity": 1}


def test_upgrade_initial_probe_without_losing_delivery(tmp_path):
    database = tmp_path / "upgrade.sqlite"
    sql = (Path(__file__).parents[2] / "committee" / "schema" / "001.sql").read_text(encoding="utf-8")
    db = sqlite3.connect(database)
    db.executescript(sql)
    db.execute("PRAGMA user_version=1")
    db.execute("INSERT INTO project(id) VALUES('demo')")
    db.execute("INSERT INTO members(id,adapter) VALUES('codex','codex')")
    db.execute("""INSERT INTO messages(id,sent_at,sender,audience,kind,body)
               VALUES('M-old',100,'leader','codex','message','探针遗留消息')""")
    db.execute("INSERT INTO delivery(message_id,recipient) VALUES('M-old','codex')")
    db.commit()
    db.close()
    team = Team(database, Settings())
    a = SimulatedMember(team, "codex")
    lead(team, "send", to="codex", body="升级后")
    messages = a.collect()
    assert [m["body"] for m in messages] == ["探针遗留消息", "升级后"]
    assert [m["position"] for m in messages] == [1, 2]
    with team.store.transaction() as tx:
        assert tx.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not tx.execute("PRAGMA foreign_key_check").fetchall()
        tx.execute("PRAGMA user_version=1000")
    with pytest.raises(Rejected, match="数据库版本较新"):
        Team(database, Settings())


def test_failed_transaction_does_not_mutate_state(group):
    team, _, _ = group
    before = team.state()
    with pytest.raises(ValueError, match="模拟"), team.store.transaction() as db:
        db.execute("UPDATE members SET control='held'")
        db.execute("UPDATE project SET paused=1")
        raise ValueError("模拟异常")
    after = team.state()
    assert before["revision"] == after["revision"]
    assert before["members"] == after["members"] and not after["paused"]


def test_clipboard_protocol_does_not_log_or_use_real_clipboard(monkeypatch, capsys):
    import win32clipboard

    actions = []
    monkeypatch.setattr(win32clipboard, "RegisterClipboardFormat", lambda n: actions.append(n) or 123)
    monkeypatch.setattr(win32clipboard, "OpenClipboard", lambda: actions.append("open"))
    monkeypatch.setattr(win32clipboard, "EmptyClipboard", lambda: actions.append("empty"))
    monkeypatch.setattr(
        win32clipboard, "SetClipboardData", lambda fmt, value: actions.append((fmt, value))
    )
    monkeypatch.setattr(win32clipboard, "SetClipboardText", lambda txt, fmt: actions.append((txt, fmt)))
    monkeypatch.setattr(win32clipboard, "CloseClipboard", lambda: actions.append("close"))
    token = "测试" + new_id()
    launcher.copy(token)
    assert actions == [
        "ExcludeClipboardContentFromMonitorProcessing",
        "open",
        "empty",
        (123, b"\x01"),
        (token, win32clipboard.CF_UNICODETEXT),
        "close",
    ]
    assert token not in str(capsys.readouterr())
