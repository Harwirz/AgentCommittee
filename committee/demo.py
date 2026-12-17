"""Run the two orientations of the mean exercise. No LLMs, API keys or command from a message."""

import json
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

from .config import Settings
from .core import Team
from .errors import Rejected
from .launcher import data_dir
from .simulation import SimulatedMember, lead

ORIGINAL = """def mean(values):
    return sum(values) / len(values)
"""
FIXED = """def mean(values):
    if not values:
        raise ValueError("mean requires at least one value")
    return sum(values) / len(values)
"""
CHECK_BODY = """checks = []
for values, expected in [([1, 2], 1.5), ([7], 7), ([-3, 1], -1), ([0, 0], 0)]:
    actual = mean(values)
    checks.append({"values": values, "expected": expected, "actual": actual, "ok": actual == expected})
try:
    mean([])
except Exception as exc:
    empty = type(exc).__name__
else:
    empty = "no exception"
checks.append({"values": [], "expected": "ValueError", "actual": empty, "ok": empty == "ValueError"})
print(json.dumps({"count": len(checks), "passed": sum(case["ok"] for case in checks), "checks": checks}))
raise SystemExit(0 if all(case["ok"] for case in checks) else 1)
"""
CASES = (
    """import json
import runpy
from pathlib import Path

mean = runpy.run_path(str(Path(__file__).with_name("mean.py")))["mean"]
"""
    + CHECK_BODY
)


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def bundled_check():
    """A frozen child can only execute the two built-in fixtures, never a supplied script."""
    implementation = Path("mean.py").read_text(encoding="utf-8")
    check(Path("checks.py").read_text(encoding="utf-8") == CASES, "模拟测试文件已变更")
    check(implementation in (ORIGINAL, FIXED), "模拟用例已变更")
    fixture = FIXED if implementation == FIXED else ORIGINAL
    exec(fixture + CHECK_BODY, {"json": json})


def run_checks(directory, label, expected):
    # Execute only our fixed exercise in a new directory. Native messages never reach argv or code.
    args = ["--demo-check"] if getattr(sys, "frozen", False) else ["-I", "checks.py"]
    process = subprocess.run(
        [sys.executable, *args],
        cwd=directory,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    result = json.loads(process.stdout)
    outcome = result["checks"][-1]["actual"]
    passed = 5 if expected == "ValueError" else 4
    check(
        result["count"] == len(result["checks"]) == 5
        and result["passed"] == passed
        and all(c["ok"] for c in result["checks"][:4])
        and outcome == expected
        and process.returncode == int(passed != 5),
        "均值测试与预期不符",
    )
    (directory / f"{label}.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return f"{label} · {passed}/5 · mean([]) → {outcome}"


def ref(item):
    return {"task_id": item["task_id"], "version": item["version"]}


def assign(parent, source, peer, title, instruction):
    task = source(
        "delegate_task",
        to=peer.name,
        parent_task_id=parent["task_id"],
        parent_version=parent["version"],
        title=title,
        instruction=instruction,
        acceptance=["指出最小输入", "附实际异常或测试结果"],
    )
    check(any(m["task_id"] == task["task_id"] for m in peer.collect()), "委派未送达")
    return ref(task)


def review(peer, task, result, verdict, comment):
    peer.collect()
    return peer(
        "review_result", **task, result_id=result["result_id"], verdict=verdict, comment=comment
    )


def exercise(team, base, worker, tester):
    name = f"{worker.name}-writes"
    directory = base / name
    directory.mkdir()
    main = ref(
        lead(
            team,
            "create_task",
            to=worker.name,
            reviewer=tester.name,
            title="检查一个均值函数的边界条件",
            instruction="执行者实现 mean，复核者独立设计测试。",
            acceptance=["普通输入计算算术平均数", "核查空数组当前行为"],
        )
    )
    for peer in (worker, tester):
        peer.private.append(secrets.token_urlsafe(24))
        check(any(m["task_id"] == main["task_id"] for m in peer.collect()), "成员未收到任务号")
        check(peer("get_task", task_id=main["task_id"])["version"] == 1, "初始任务版本错误")
    worker("respond_task", **main, decision="accept")
    (directory / "mean.py").write_text(ORIGINAL, encoding="utf-8")
    audit = assign(main, worker, tester, "请找出最小失败输入", "独立设计边界测试")
    query = tester("respond_task", **audit, decision="clarify", reason="需记录实际异常类型吗？")
    worker.collect()
    worker("reply", reply_to=query["message_id"], body="请附异常类型，先描述现状。", version=1)
    tester.collect()
    tester("respond_task", **audit, decision="accept")
    (directory / "checks.py").write_text(CASES, encoding="utf-8")
    sample = assign(audit, tester, worker, "请运行空数组用例", "返回实际异常类型")
    worker("respond_task", **sample, decision="accept")
    before = run_checks(directory, "before", "ZeroDivisionError")
    no_proof = worker("submit_result", **sample, summary="最小输入为 []")
    returned = review(tester, sample, no_proof, "return", "请补充实测异常和文件引用")
    sample = ref(returned)
    worker.collect()
    worker("respond_task", **sample, decision="accept")
    proof = worker(
        "submit_result",
        **sample,
        summary="空数组触发 ZeroDivisionError",
        artifacts=[f"{name}/before.json"],
        evidence=[before],
    )
    review(tester, sample, proof, "pass", "已核对空数组实际异常")
    result = tester(
        "submit_result",
        **audit,
        summary="最小失败输入 []，其他四项均通过",
        artifacts=[f"{name}/checks.py"],
        evidence=[before],
    )
    review(worker, audit, result, "pass", "边界用例可复现")
    worker.collect()
    epoch = worker("hold_self")["epoch"]
    backlog = tester("send_message", to=worker.name, body="恢复后请复测全部五项")
    try:
        worker("read_inbox")
    except Rejected as exc:
        check(exc.code == "held", "接管返回意外状态")
    else:
        raise RuntimeError("接管期间发生投递")
    # Private guidance stays at the simulated clients. The leader transcribes only the agreed criterion.
    (directory / "mean.py").write_text(FIXED, encoding="utf-8")
    updated = lead(
        team, "revise", **main, acceptance=["普通输入计算算术平均数", "空数组应抛出 ValueError"]
    )
    worker("request_resume")
    lead(team, "resume", agent_id=worker.name, epoch=epoch, choice="continue")
    sync = worker("sync")
    check(
        any(t["id"] == main["task_id"] and t["version"] == 2 for t in sync["current_tasks"]), "缺少更新"
    )
    incoming = worker.collect()
    check({backlog["message_id"], updated["message_id"]} <= {m["id"] for m in incoming}, "积压丢失")
    main = ref(updated)
    worker("respond_task", **main, decision="accept")
    after = run_checks(directory, "after", "ValueError")
    result = worker(
        "submit_result",
        **main,
        summary="空数组改为抛出 ValueError，其余输入保持原行为。",
        artifacts=[f"{name}/mean.py", f"{name}/after.json"],
        evidence=[before, after],
    )
    independent = run_checks(directory, "review", "ValueError")
    verdict = review(tester, main, result, "pass", independent)
    check(any(m["id"] == verdict["message_id"] for m in worker.collect()), "执行者未收到复核意见")
    lead(team, "close", **main)
    for peer in (worker, tester):
        peer.collect()
    state = team.state()
    check(
        all(
            mark not in json.dumps(state) and mark.encode() not in team.store.path.read_bytes()
            for peer in (worker, tester)
            for mark in peer.private
        ),
        "私聊泄漏",
    )
    return {
        "assignee": worker.name,
        "reviewer": tester.name,
        **main,
        "before": before,
        "after": after,
        "review": independent,
        "state": "completed",
    }


def demo_settings():
    settings = Settings(project_id="simulation", title="均值函数 · 模拟演示", port=8766)
    for m in settings.members:
        m.adapter = "mock"
    return settings


def build(base: Path):
    team = Team(base / "team.sqlite3", demo_settings())
    a, b = (SimulatedMember(team, name) for name in ("codex", "antigravity"))
    report = [exercise(team, base, a, b), exercise(team, base, b, a)]
    check(all(t["state"] == "completed" for t in team.state()["tasks"]), "有未结束的演示任务")
    (base / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return team, report


def run():
    root = data_dir(demo_settings())
    root.mkdir(exist_ok=True, parents=True)
    directory = Path(tempfile.mkdtemp(prefix="run-", dir=root))
    team, report = build(directory)
    for item in report:
        print(
            f"{item['task_id']} · {item['assignee']} 执行 · {item['reviewer']} 复核 · "
            f"{item['before']} → {item['after']}"
        )
    print(f"模拟演示（无模型调用） · {len(team.state()['tasks'])} 项已完成 · {directory}")
    return team
