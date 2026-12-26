"""Windows local entry points. Never put the leader secret on a command line or URL."""

import os
import secrets
import socket
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager
from pathlib import Path

import httpx

from .storage.layout import Layout, config_file, managed


def data_dir(settings):
    base = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share"))
    root = base / "AgentCommittee"
    # The protocol ID is part of existing bindings. Only the folder name changes.
    if settings.project_id == "demo":
        main = root / "main"
        if (root / "projects/main/ready.json").is_file():
            return main
        # Never silently start an empty account on a machine still using the old layout.
        if (root / "demo").exists() or (root / "projects/demo").exists():
            return root / "demo"
        return main
    if settings.project_id == "simulation" and all(m.adapter == "mock" for m in settings.members):
        from .config import EXERCISES

        if EXERCISES:
            return EXERCISES.parent / "work/exercises/simulation"
    return root / settings.project_id


def start_if_registered(settings, directory):
    """Once per opted-in Sidecar launch. Never restart a service the user just stopped."""
    from committee.clients.setup_windows import STATE

    from .config import Settings

    if (
        settings != Settings()
        or directory != data_dir(settings)
        or not config_file(directory, STATE).is_file()
    ):
        return None
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", settings.port))
        except OSError:
            return None
    return spawn("serve")


def spawn(command, *, capture=False):
    frozen = bool(getattr(sys, "frozen", False))
    root = Path(sys.executable).resolve().parent if frozen else Path(__file__).resolve().parents[1]
    python = Path(sys.executable)
    if not frozen and python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    args = [sys.executable, command] if frozen else [str(python), "-m", "committee", command]
    return subprocess.Popen(
        args,
        cwd=root,
        env={
            k: v
            for k, v in os.environ.items()
            if not k.upper().startswith(("ANTIGRAVITY_", "AGENTAPI_"))
        },
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def key(directory: Path, *, create=False):
    layout = managed(directory)
    if layout:
        return layout.key("leader")
    path = directory / "leader.key"
    if create and not path.exists():
        directory.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="ascii") as f:
            f.write("acl_" + secrets.token_urlsafe(32))
        path.chmod(0o600)
    secret = path.read_text(encoding="ascii").strip()
    if not secret.startswith("acl_") or len(secret) != 47:
        raise ValueError("无效的委员长凭据文件")
    return secret


def storage_key(directory, *, create=False):
    layout = managed(directory)
    return layout.key("storage") if layout else key(directory, create=create)


@contextmanager
def instance_lock(directory):
    """Also exclude another launcher using a different port for the same data."""
    directory.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(directory / "service.lock", timeout=0)) as guard:
        try:
            guard.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            raise RuntimeError("项目目录无法独占，请检查是否已有服务在运行或目录不可写。") from exc
        yield


def serve(settings, team=None):
    import uvicorn

    from committee.console.panel import Panel

    from .core import Team
    from .web import make_app

    # Claim both resources before recovery can alter live deliveries.
    directory = data_dir(settings)
    with socket.socket() as sock, instance_lock(directory):
        if sys.platform == "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind(("127.0.0.1", settings.port))
        driver = None
        panel = None
        if team is None:
            if sys.platform == "win32":
                from .storage.upgrade import Upgrade

                layout = Layout(directory)
                team = Upgrade(layout, settings).open()
                panel = Panel(layout.config, settings.port)
            else:
                panel = Panel(directory, settings.port)
                team = Team(
                    directory / "team.sqlite3", settings, secret=key(directory, create=True).encode()
                )
            if sys.platform == "win32":
                from committee.clients.bridge import Driver

                driver = Driver(team, directory)
        admin = key(directory, create=True)
        print(
            f"Agent Committee · {settings.project_id} · {settings.origin} · {team.service_id} · Ctrl+C 停止",
            flush=True,
        )

        def stop():
            server.should_exit = True

        server = uvicorn.Server(
            uvicorn.Config(
                make_app(
                    team,
                    admin,
                    stopping=lambda: server.should_exit,
                    request_stop=stop,
                    driver=driver,
                    panel=panel,
                    directory=directory,
                ),
                host="127.0.0.1",
                port=settings.port,
                access_log=False,
                log_level="warning",
                proxy_headers=False,
                ws="none",
                timeout_graceful_shutdown=25,
            )
        )
        if panel:
            panel.server = server
        server.run(sockets=[sock])


def copy(text):
    if sys.platform != "win32":
        raise RuntimeError("此剪贴板入口仅支持 Windows")
    import win32clipboard as clipboard

    # Signal the Windows clipboard history/sync service before publishing Unicode text.
    try:
        private = clipboard.RegisterClipboardFormat("ExcludeClipboardContentFromMonitorProcessing")
        clipboard.OpenClipboard()
        try:
            clipboard.EmptyClipboard()
            clipboard.SetClipboardData(private, b"\x01")
            clipboard.SetClipboardText(text, clipboard.CF_UNICODETEXT)
        finally:
            clipboard.CloseClipboard()
    except clipboard.error as exc:
        raise RuntimeError("剪贴板正忙，请重试") from exc


@contextmanager
def admin_client(settings):
    from .console.panel import identify

    directory = data_dir(settings)
    secret = key(directory)
    with httpx.Client(base_url=settings.origin, trust_env=False, timeout=5) as client:
        if managed(directory):
            identify(client, secret)
        client.headers.update({"Authorization": "Bearer " + secret, "X-Committee": "1"})
        yield client


def stop_service(settings):
    with admin_client(settings) as client:
        state = client.get("/api/state").raise_for_status().json()
        if state["id"] != settings.project_id:
            raise RuntimeError("项目不匹配，停止操作已取消。")
        service = state["service_id"]
        print(f"{settings.project_id} · {settings.origin} · {service}")
        inflight = sum(d["state"] in ("claimed", "delivering") for d in state["deliveries"])
        if managed(data_dir(settings)):
            info = client.get("/api/settings?compact=true").raise_for_status().json()
            inflight = info["inflight"]
        if inflight:
            print(f"在途或已领取未确认 {inflight} 条，重启后需要核实。")
        print("仅停止本机调度服务。保留绑定、队列与接管，不中止原生聊天和外部作业。")
        if input("确认停止上述服务？输入 Y 回车，其他输入取消 > ").strip().lower() != "y":
            print("已取消。")
            return
        payload = {
            "project_id": settings.project_id,
            "service_id": service,
            "request_id": secrets.token_hex(12),
        }
        answer = client.post("/api/stop", json=payload).raise_for_status().json()
        if not answer.get("stopping") or answer.get("service_id") != service:
            raise RuntimeError("没有收到匹配的停止回执，请核实服务状态。")
        print(f"服务 {service} 正在停止，等待当前请求结束后再启动。")


def probe(settings, name):
    payload = {"project_id": settings.project_id, "request_id": secrets.token_hex(12), "agent_id": name}
    with admin_client(settings) as client:
        sample = client.post("/api/probe", json=payload).raise_for_status().json()
        copy(sample["prompt"])
    print(f"{name} 配对指令已复制，有效期 {settings.pair_seconds} 秒。只在目标窗口粘贴一次。")
    print(f"核对发信 M0-TX-{sample['tx']} 和收件 M0-ACK-{sample['rx']}。请勿转发指令或展示凭证。")


def entry(settings, name):
    from .trial import latest

    with admin_client(settings) as client:
        state = client.get("/api/state").raise_for_status().json()
        member = next((m for m in state["members"] if m["agent_id"] == name), None)
        if not member or not member["binding_id"]:
            raise RuntimeError("没有原绑定，请先配对")
        sample = latest(state, member)
        if sample and sample["result"] is None:
            if sample["expired"]:
                raise RuntimeError(
                    "原测试题已过期。选 6 重新出题，或从网页选择「本轮收件」做其他工作。"
                )
            if sample["state"] in ("uncertain", "invalid"):
                raise RuntimeError("测试题的投递需要核实，请先查看控制台未决事项。")
        pending = (
            sample and sample["result"] is None and sample["state"] in {"queued", "claimed", "acked"}
        )
        only = sample["id"] if pending else None
        payload = {
            "project_id": state["id"],
            "request_id": secrets.token_hex(12),
            "only": only,
            **{k: member[k] for k in ("agent_id", "generation", "binding_id", "epoch")},
        }
        res = client.post("/api/issue_entry", json=payload).raise_for_status().json()
        copy(res["prompt"])
    print(f"已复制 {name} 第 {member['generation']} 代本轮收件指令。旧票失效，仅粘贴到原窗口。")
    if only:
        if sample["state"] == "acked":
            print("已确认收件。这次只需补回复，不再重复收件。")
        else:
            print("本次只能处理原测试题。")
        print("粘贴后在末尾加上自己选的 2 至 9 的数字，再发送。")
    else:
        if sample and sample["result"] is not None:
            print(f"干预测试已收到结果 {sample['result']}。仅做测试时不必再发。")
        print("本次允许原窗口使用成员工具。可在末尾追加你的工作要求。")


def check(settings):
    from .trial import latest

    with admin_client(settings) as client:
        state = client.get("/api/state").raise_for_status().json()
    print("公开服务编号", state.get("service_id", "请重启服务"))
    for m in state["members"]:
        test = m.get("probe")
        status = "本代没有探测记录"
        if test:
            status = " · ".join(
                label + ("通过" if test[field] else "未确认")
                for field, label in (("sent", "发信"), ("acked", "回执"), ("replied", "编号匹配"))
            )
        bound = "已绑定" if m["binding_id"] else "未绑定"
        control = "团队协作" if m["control"] == "team" else "已接管"
        print(
            f"{m['agent_id']} · {bound} · 代次 {m['generation']} · {control} · 待收 {m['counts'].get('queued', 0)} · {status}"
        )
        if m.get("entry_pending") and m.get("review_entry"):
            print("  已生成单次复核指令，等待原聊天提交结论。请勿重复发放。")
        elif m.get("entry_pending"):
            print("  已生成本轮指令，原聊天尚未同步。若正在处理，请勿重复生成。")
        change = latest(state, m)
        if change:
            phase = {
                "queued": "等待原窗口领取",
                "claimed": "已领取，等待确认",
                "acked": "已确认，等待回复",
                "uncertain": "待核实",
                "invalid": "已失效",
            }.get(change["state"], "投递中")
            if change["result"] is not None:
                phase = "已收到结果，无需重复收件"
            elif change["expired"]:
                phase = "测试题已过期，请选 6"
            elif change["state"] == "acked":
                phase += (
                    "（原窗口停下后可选 " + ("7" if m["agent_id"] == "codex" else "8") + " 补回复）"
                )
            result = change["result"] if change["result"] is not None else "等待匹配回复"
            print(
                f"  干预测试 {change['number']} · {phase} · 输入 {change['input']} · 默认 {change['input'] + 1} · 实际 {result}"
            )
    stages = {
        "pending": "待接受",
        "running": "执行中",
        "blocked": "阻塞",
        "review": "待复核",
        "completed": "已完成",
        "cancelled": "已取消",
    }
    for task in state["tasks"][-10:]:
        msg = "  " * task["depth"]
        msg += f"{task['id']} v{task['version']} · {task['assignee']} 执行 / {task['reviewer']} 复核"
        print(msg + " · " + stages.get(task["state"], "待核实"))
    if state["tasks"]:
        print(
            f"任务 {len(state['tasks'])} · 已提交 {len(state['results'])} · 已复核 {len(state['reviews'])}"
        )
