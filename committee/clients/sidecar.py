"""Opt-in single-number delivery using Antigravity's official agentapi.

Only arm() runs with the local leader's credentials. The Sidecar receives
a single-use authorization bound to one delivery position, never the key.
"""

import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from getpass import getpass
from pathlib import Path
from uuid import UUID

import httpx

from committee.errors import require
from committee.launcher import admin_client, data_dir, storage_key
from committee.notification import Permit, sign
from committee.store import digest, encode


def prepare(state, agent, conversation, message_id, secret):
    """The user has verified the target window and authorizes a single idle wake."""
    target = str(UUID(conversation))
    member = next((m for m in state["members"] if m["agent_id"] == agent), None)
    require(
        member
        and member["adapter"] == "antigravity"
        and member["binding_id"]
        and member["control"] == "team"
        and member["timing"] == "manual"
        and not member["busy"]
        and member["last_seen"]
        and not member.get("entry_pending")
        and not state["paused"],
        "idle",
        "不可唤起，请核对绑定、活动和本轮收件状态",
    )
    require(
        not any(member["counts"].get(s) for s in ("claimed", "delivering", "uncertain")),
        "receipt",
        "先核实在途投递",
    )
    entry = next(
        (
            d
            for d in state["deliveries"]
            if d["message_id"] == message_id and d["recipient"] == agent and d["state"] == "queued"
        ),
        None,
    )
    require(entry, "queued", "没有匹配该成员的排队消息")
    data = Permit(
        request_id=secrets.token_hex(16),
        project_id=state["id"],
        service_id=state["service_id"],
        agent_id=agent,
        binding_id=member["binding_id"],
        generation=member["generation"],
        epoch=member["epoch"],
        last_seen=member["last_seen"],
        message_id=message_id,
        position=entry["position"],
        target_digest=digest(target),
        expires=int(min(state["now"] + 120, member["ticket_until"])),
    ).model_dump()
    return {"permit": data, "proof": sign(secret, data), "conversation": target}


def deliver(client, packet, program):
    data = Permit.model_validate(packet["permit"]).model_dump()
    target = str(UUID(packet["conversation"]))
    require(digest(target) == data["target_digest"], "target", "通知目标发生改变")
    response = client.post(
        "/sidecar/claim",
        json=data,
        headers={
            "Authorization": "Bearer " + packet["proof"],
            "X-Committee": "1",
        },
    ).raise_for_status()
    require(response.json() == {"message_id": data["message_id"]}, "message", "消息编号不匹配")
    # No chat text or user-provided shell source is ever an argument. A failed
    # or lost handoff remains in flight for the leader to reconcile, never retry.
    result = subprocess.run(
        [program, "send-message", target, data["message_id"]],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=15,
        shell=False,
    )
    require(result.returncode == 0, "unconfirmed", "通知状态未知，先核对回执，不要自动重投")


def slot(settings):
    return data_dir(settings) / "number.once"


def arm(settings, agent):
    if sys.platform != "win32":
        raise RuntimeError("临时通知仅支持 Windows")
    import win32crypt

    with admin_client(settings) as client:
        state = client.get("/api/state").raise_for_status().json()
    require(state["id"] == settings.project_id, "project", "项目不匹配")
    ids = [
        d["message_id"]
        for d in state["deliveries"]
        if d["recipient"] == agent and d["state"] == "queued"
    ]
    require(ids, "queue", "当前没有可通知的消息")
    print("只用于委员长已实际核对的空闲 Antigravity 原聊天，不可根据最近项目或名称猜测。")
    print(agent, "待收消息编号", ", ".join(ids))
    mid = ids[0] if len(ids) == 1 else input("输入要通知的一个完整消息编号 > ").strip()
    target = getpass("粘贴已验证的原窗口会话 UUID（输入隐藏）> ").strip()
    from contextlib import closing

    from committee.storage.layout import managed
    from committee.storage.library import derive
    from committee.storage.upgrade import readonly

    directory = data_dir(settings)
    master = storage_key(directory).encode()
    if layout := managed(directory):
        with closing(readonly(layout.index)) as db:
            row = db.execute(
                "SELECT seed FROM line_index WHERE id=? AND ended IS NULL", (state["line"]["id"],)
            ).fetchone()
            require(row, "line", "连线已变，请重新核对。")
            master = derive(master, row[0])
    packet = prepare(state, agent, target, mid, master)
    if (
        input(f"确认第 {packet['permit']['generation']} 代原聊天空闲，只通知 {mid}？输入 Y > ")
        .strip()
        .lower()
        != "y"
    ):
        return
    raw = win32crypt.CryptProtectData(encode(packet).encode(), "single number", None, None, None, 1)
    path = slot(settings)
    tmp = path.with_suffix("." + secrets.token_hex(8) + ".tmp")
    with tmp.open("xb") as f:
        f.write(raw)
    try:
        # On Windows rename atomically fails if an earlier authorization is pending.
        tmp.rename(path)
    except FileExistsError as exc:
        raise RuntimeError("此前已有一次授权待核对，请勿覆盖。先查看回执并撤销旧授权。") from exc
    finally:
        tmp.unlink(missing_ok=True)
    print("一次性授权已准备，最多 120 秒。须在官方 Sidecar 中执行一次。请到控制台核对回执。")


def consume(settings):
    """Entry point of an explicitly configured one-shot Sidecar. No global edits."""
    if sys.platform != "win32" or not os.environ.get("ANTIGRAVITY_EXECUTABLE_DATA_DIR"):
        raise RuntimeError("请在官方 Sidecar 上下文中执行")
    import pywintypes
    import win32crypt

    tool = shutil.which("agentapi")
    require(
        tool and Path(tool).is_absolute() and Path(tool).resolve().parent != Path.cwd(),
        "missing",
        "官方 Sidecar 中没有找到 agentapi",
    )
    path = slot(settings)
    for _ in range(120):
        if path.is_file():
            break
        time.sleep(1)
    else:
        print("等待授权超时，未发送")
        return
    require(not path.is_symlink() and path.stat().st_size < 8192, "file", "通知文件异常")
    raw = path.read_bytes()
    path.unlink()
    try:
        packet = json.loads(win32crypt.CryptUnprotectData(raw, None, None, None, 1)[1])
    except pywintypes.error as exc:
        raise RuntimeError("当前 Windows 用户无法解密一次性通知，请在委员长控制台核实回执。") from exc
    require(packet["permit"]["project_id"] == settings.project_id, "project", "授权项目不匹配")
    with httpx.Client(
        base_url=settings.origin, trust_env=False, timeout=5, follow_redirects=False
    ) as client:
        deliver(client, packet, tool)
    print("已向官方接口提交一个消息编号，等待原窗口确认。")


def run(settings, action, agent="antigravity"):
    try:
        if action == "arm":
            arm(settings, agent)
        elif action == "disarm":
            path = slot(settings)
            require(not path.is_symlink(), "file", "通知文件异常")
            path.unlink(missing_ok=True)
            print("已清除尚未取走的授权。已投递的通知不可撤回，请核实回执。")
        elif action == "sidecar":
            consume(settings)
    except (KeyError, ValueError, OSError, subprocess.SubprocessError, httpx.HTTPError) as exc:
        raise RuntimeError("未能确认本次通知，请先核对控制台回执。") from exc
