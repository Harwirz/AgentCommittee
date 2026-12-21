"""Explicit, bounded native lab handoff. No access to vendor apps or chat history."""

import re
import secrets

from committee.errors import require

TITLE = "检查一个均值函数的边界条件"
CRITERIA = ["普通输入计算算术平均数", "给出空数组的实际异常类型和测试证据"]
FINAL = "空数组应抛出 ValueError"
MEMBERS = ("codex", "antigravity")
SWAP_TITLE = "均值练习 · 交换分工"
INSTRUCTIONS = "按 lab/EXERCISE.md 对新根任务独立操作，先验证原行为，等组长发布新条件再修改。"


def check_round(state, root=None):
    require(state["id"] == "demo" and not state["paused"], "project", "仅支持未暂停的 demo 项目")
    members = {m["agent_id"]: m for m in state["members"]}
    require(
        set(members) == set(MEMBERS)
        and members["codex"]["adapter"] == "codex"
        and members["antigravity"]["adapter"] == "antigravity",
        "members",
        "请先核对两位原生测试成员",
    )
    work = [
        t for t in state["tasks"] if not t["parent_id"] and t["state"] not in ("completed", "cancelled")
    ]
    require(len(work) == 1, "scope", "请保留一项未结束的均值练习，其他工作请用普通收件")
    t = work[0]
    require(
        (not root or root == t["id"])
        and re.fullmatch(r"T-[a-f0-9]{12}", t["id"])
        and t["creator"] == "leader"
        and t["title"] in (TITLE, SWAP_TITLE)
        and "EXERCISE.md" in t["instruction"]
        and {t["assignee"], t["reviewer"]} == set(MEMBERS)
        and t["state"] in ("pending", "running", "review")
        and (t["version"], t["acceptance"]) in [(1, CRITERIA), (2, [*CRITERIA, FINAL])],
        "scope",
        "本轮标题、角色、状态或验收版本与标准演练不一致，请用普通收件",
    )
    require(
        not any(j["state"] in ("running", "unknown") for j in state["jobs"]),
        "job",
        "存在活动或待核实的作业，先由组长核实",
    )
    return t, members


def handoff(client, snapshot, name, *, include_swap):
    first, original = check_round(snapshot)
    latest = client.get("/api/state").raise_for_status().json()
    t, members = check_round(latest, first["id"])
    require(
        latest["service_id"] == snapshot["service_id"]
        and (first["assignee"], first["version"]) == (t["assignee"], t["version"])
        and name in MEMBERS,
        "preview",
        "已换版、改派或重启，请重新核对",
    )
    for key in MEMBERS:
        peer = members[key]
        require(
            peer["binding_id"]
            and all(peer[k] == original[key][k] for k in ("generation", "binding_id", "epoch")),
            "binding",
            "绑定或控制代次发生变化，请停止验收并核实原聊天",
        )
        require(
            peer["control"] == "team" and not peer["counts"].get("uncertain"),
            "control",
            "存在接管或待核实的回执，请先核实",
        )
    m = members[name]
    require(
        not m["counts"].get("claimed") and not m["counts"].get("delivering") and not m["busy"],
        "busy",
        "成员有未确认的收件或正在忙碌，先核对原窗口",
    )
    require(not m.get("entry_pending"), "pending", "上一条指令尚未同步，请先核实或等待它过期")
    args = {k: m[k] for k in ("agent_id", "generation", "binding_id", "epoch")}
    args.update(project_id="demo", request_id=secrets.token_hex(12))
    issued = client.post("/api/issue_entry", json=args).raise_for_status().json()
    second = (
        "第一项关闭后另授权一次紧接的换角练习，只能是组长新建的“均值练习 · 交换分工”，"
        "要求两人分工恰好相反，新目录用新根任务号。"
        if include_swap
        else "只做这一项练习，关闭时停止。"
    )
    return issued["prompt"] + (
        f"本轮授权限时验收。仅对 lab 中的 {t['id']} v{t['version']} 和其下级委派生效。"
        f"{second}我授权阅读 lab 根目录的 README.md、EXERCISE.md、mean.py、Check.ps1 "
        "和本次练习的任务目录。必须先读最新 EXERCISE.md 中的“可选的单轮限时验收”。"
        "只写分工给你的文件。先检查脚本和本轮文件，再在 lab 中通过 PowerShell 7 的 "
        "Check.ps1 激活 Quantum 做实测。不要读取其他项目、私聊或任何凭据，保留审批。"
        "确认每条积压消息，取消通知只确认不执行。已完成的旧子任务不重做。"
        "任务尚未结束且需要同伴时，本轮按限时验收约定用 read_inbox(wait_seconds=20) 等待，"
        "无需让组长反复发送收件指令。每次用新的请求号和最新票据。"
        "连续 6 次空收件或累计 20 次等待就停止。不要启动后台进程。"
        "本次练习的执行者在 v1 复核最小输入通过后获准 hold_self 并请求恢复，"
        "仅组长能发布新版本和恢复。处于 v2 时直接按最新公开条件推进。"
        "只向团队提交必要结果和证据。阻塞时仅报告可公开的原因。"
    )


def finish_review(client, copy):
    """Recover only a missing verdict, never issue a generic ticket or choose the verdict."""
    state = client.get("/api/state").raise_for_status().json()
    task, members = check_round(state)
    reviewer = members[task["reviewer"]]
    require(
        task["version"] == 2
        and task["state"] == "review"
        and reviewer["binding_id"]
        and reviewer["control"] == "team",
        "review",
        "仅用于已完成收件、仍缺最终复核的 v2 均值练习",
    )
    reviewed = {v["result_id"] for v in state["reviews"]}
    pending = [
        r["id"]
        for r in state["results"]
        if r["task_id"] == task["id"] and r["version"] == task["version"] and r["id"] not in reviewed
    ]
    require(len(pending) == 1, "review", "没有需要补交复核的成果，请查看组长页")
    target = {k: reviewer[k] for k in ("agent_id", "binding_id", "generation", "epoch")}
    target.update(project_id=state["id"], only=pending[0], request_id=secrets.token_hex(12))
    response = client.post("/api/issue_entry", json=target)
    require(response.is_success, "review", "无法补交，请检查是否有未用指令、未确认收件或新的积压")
    issued = response.json()
    require(
        issued.get("task_id") == task["id"]
        and issued["only"] == pending[0]
        and issued["version"] == task["version"],
        "review",
        "复核目标已变，未复制",
    )
    copy(
        issued["prompt"]
        + (
            "若刚才已在本窗口实测本版本，直接使用自己的结果。否则在 lab 内检查本轮文件，"
            f"用 PowerShell 7 通过 .\\Check.ps1 -TaskId {task['id']} 激活 Quantum 复跑后再判断。"
            "仅限本轮，保留原有审批，不改文件。提交后停止。"
        )
    )
    print(f"已复制，仅发到 {task['reviewer']} 原聊天。{task['id']} v2，补交一次复核，不用补字。")


def start(client, copy):
    snapshot = client.get("/api/state").raise_for_status().json()
    t, members = check_round(snapshot)
    extra = t["title"] == TITLE
    print(f"当前均值练习 {t['id']} v{t['version']} · {t['assignee']} 执行 · {t['reviewer']} 复核")
    print("只在两个已配对原聊天使用。确认它们已停止后再生成。每端最多等待 20 次，每次 20 秒。")
    if t["title"] == SWAP_TITLE and t["version"] == 2 and t["state"] == "review":
        # A submitted role reversal only needs its reviewer. Preserve the working
        # member's credential, including when it is already waiting for a verdict.
        reviewer = t["reviewer"]
        require(
            not t["reason"] or t["reason"] == "缺少产物或验证证据",
            "review",
            "已经复核，请回组长页核对结论",
        )
        print(f"只续接换角复核者 {reviewer}，将替换该成员旧票，不触碰另一位成员。")
        if input("确认原复核窗口已停止后按回车，其他输入取消 > ").strip():
            return
        prompt = handoff(client, snapshot, reviewer, include_swap=False)
        copy(
            prompt + "本次只做最后的独立复核。核对并确认积压后不得重做 v1 委派。"
            "用最新公开条件更新自己负责的 checks.py，准确断言异常类型，检查非整数均值。"
            "用根任务号运行 Check.ps1，核实后 review_result。提交复核后即可停止，不必等关闭。"
        )
        print(f"已复制，只粘贴到 {reviewer} 的原聊天，不需要补写文字。")
        return
    if extra:
        extra = (
            input("是否一并允许接下来一次由组长发布的换角均值练习？Y 确认，其余仅做当前任务 > ")
            .strip()
            .lower()
            == "y"
        )
    for name in (t["assignee"], t["reviewer"]):
        m = members[name]
        print(f"{name} · {m['capabilities']['label']} · 第 {m['generation']} 代")
        if input("按回车生成该成员的指令，输入其他文字退出 > ").strip():
            return
        copy(handoff(client, snapshot, name, include_swap=extra))
        print(f"只粘贴到 {name} 的原聊天并发送，不要转发。")
    print("本次只生成两份指令，组长继续控制任务发布、接管、恢复和关闭。")
