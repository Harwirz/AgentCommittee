"""The optional Antigravity Sidecar can ask for numbers, never for mail or team permissions."""

import base64
import contextlib
import json
import os
import secrets
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from committee import wake
from committee.clients import codex_route, desktop
from committee.errors import Rejected, require
from committee.store import digest, encode

# A busy top-level chat can start its next invocation after the default five-minute
# receipt deadline. This local hint only explains a number. The server separately
# verifies the live seat, delivery position and eligibility on every actual read.
HINT_SECONDS = 600


def _write(path, data):
    tmp = path.with_suffix("." + secrets.token_hex(8) + ".tmp")
    try:
        with tmp.open("xb") as f:
            f.write(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _protect(raw):
    import win32crypt

    return win32crypt.CryptProtectData(raw, "Committee native notifications", None, None, None, 1)


def _key(path):
    import pywintypes
    import win32crypt

    try:
        require(not path.is_symlink() and path.stat().st_size < 4096, "bridge", "通知通道文件异常")
        return win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 1)[1]
    except pywintypes.error as exc:
        raise Rejected("bridge", "无法使用此 Windows 账户的通知通道") from exc


def encrypt(key, context, payload):
    nonce = secrets.token_bytes(12)
    sealed = AESGCM(key).encrypt(nonce, encode(payload).encode(), context.encode())
    return base64.b64encode(nonce + sealed).decode()


def decrypt(key, context, packet):
    try:
        if not isinstance(packet, str) or len(packet) > 4096:
            raise ValueError
        raw = base64.b64decode(packet, validate=True)
        data = json.loads(AESGCM(key).decrypt(raw[:12], raw[12:], context.encode()))
        if not isinstance(data, dict):
            raise ValueError
        return data
    except (ValueError, InvalidTag) as exc:
        raise Rejected("bridge", "通知通道过期或不匹配", 403) from exc


def context(settings):
    return f"committee/notice/v1/{settings.project_id}/{settings.port}"


class Driver:
    """Owned by a real server instance. Never run for simulation or library callers."""

    def __init__(self, team, directory):
        self.team = team
        self.teams = lambda: (team,)
        self.turn = 0
        self.path = directory / "notify.dpapi"
        self.ctx = context(team.settings)
        self.program = desktop.codex_program()
        self.checks = {}
        self.next_lookup = time.monotonic() + 15
        self.secret = None
        self.recent = {}
        self.pending = {}
        self.lock = threading.Lock()
        self.heartbeat = None

    def tick(self):
        if time.monotonic() >= self.next_lookup:
            self.next_lookup = time.monotonic() + 15
            program = desktop.codex_program()
            if self.program != program:
                self.checks = {}
            self.program = program
        enabled = set()
        codex = []
        for team in self.teams():
            with team.store.transaction(write=False) as db:
                routes = {
                    row[0]
                    for row in db.execute("""SELECT adapter FROM members m JOIN native_links n
                      ON m.id=n.agent_id WHERE n.auto=1""")
                }
            enabled.update(routes)
            if "codex" in routes:
                codex.append(team)
        if "antigravity" in enabled and sys.platform == "win32":
            if not self.secret:
                secret = secrets.token_bytes(32)
                _write(self.path, _protect(secret))
                self.secret = secret
        elif self.secret:
            self.close()
        if not self.program or not codex:
            self.checks = {}
        elif len(codex) == 1:
            self.checks = self._notify_codex(codex[0])
        else:
            # Independent lookups and notifications must not serialize slow clients.
            with ThreadPoolExecutor(max_workers=min(4, len(codex))) as pool:
                self.checks = {
                    k: v for group in pool.map(self._notify_codex, codex) for k, v in group.items()
                }

    def _notify_codex(self, team):
        checks = codex_route.refresh(team, self.program, self.checks)
        wake.queue_codex(team, self.program, checks)
        return checks

    def channels(self):
        return {
            "codex": bool(self.program),
            "routes": {key: check.public() for key, check in self.checks.items()},
            "antigravity": bool(self.heartbeat and self.team.clock() - self.heartbeat < 15),
        }

    def poll(self, packet):
        with self.lock:
            key = self.secret
            require(key, "bridge", "通知通道尚未启用", 403)
            req = decrypt(key, self.ctx, packet)
            now = self.team.clock()
            nonce = req.get("nonce")
            self.recent = {k: t for k, t in self.recent.items() if now - t < 60}
            self.pending = {k: v for k, v in self.pending.items() if k in self.recent}
            require(
                isinstance(nonce, str)
                and len(nonce) == 32
                and nonce not in self.recent
                and type(req.get("time")) is int
                and abs(now - req["time"]) <= 15,
                "expired",
                "通知请求已失效",
                403,
            )
            self.recent[nonce] = now
            self.heartbeat = now
            report = req.get("report")
            if isinstance(report, dict) and isinstance(report.get("id"), str):
                prev = self.pending.pop(report["id"], None)
                if prev:
                    wake.finish(*prev, report.get("ok") is True)
            teams = self.teams()
            reply = {"time": int(now)}
            for offset in range(len(teams)):
                index = (self.turn + offset) % len(teams)
                team = teams[index]
                notice = wake.reserve(team, "antigravity")
                if notice:
                    self.pending[nonce] = (team, notice)
                    self.turn = (index + 1) % len(teams)
                    reply.update(target=notice.target, number=notice.message_id)
                    break
            return {"packet": encrypt(key, self.ctx + "/" + nonce, reply)}

    def close(self):
        with self.lock:
            if self.secret:
                self.path.unlink(missing_ok=True)
            self.secret = None
            self.heartbeat = None
            self.recent.clear()
            self.pending.clear()


def send_number(api, directory, address, number):
    # Only the number crosses agentapi. A short-lived local hint gives the
    # official hook an instruction format without reading the user's message.
    marker = directory / ("hint-" + digest(address) + ".json")
    _write(marker, encode({"id": number, "expires": int(time.time()) + HINT_SECONDS}).encode())
    result = wake.transmit(api, ["send-message", address, number])
    if not result:
        marker.unlink(missing_ok=True)
    return result


def hint(settings, directory, event):
    if event.get("hookEventName") != "PreInvocation" or event.get("invocationNum") != 0:
        return {}
    target = desktop.conversation(event.get("conversationId"))
    if event.get("rootConversationId") != target:
        return {}
    marker = directory / ("hint-" + digest(target) + ".json")
    if not marker.is_file() or marker.is_symlink() or marker.stat().st_size > 512:
        return {}
    packet = json.loads(marker.read_bytes())
    marker.unlink()
    if not 0 <= packet["expires"] - time.time() <= HINT_SECONDS:
        return {}
    text = wake.reminder(settings.project_id, packet["id"])
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": "仅在本轮为以下编号的 Sidecar 通知时使用此规则，其他输入忽略。"
                    "没有对应消息就停止。若为交接提醒，先确认收件，再用 sync 阅读并核对交接，勿自动执行旧任务。"
                    + text
                }
            }
        ]
    }


def hook(settings, directory):
    output = {}
    with contextlib.suppress(Exception):
        # Select only routing fields. No input, transcript, model or path is forwarded.
        if next(directory.glob("hint-*.json"), None):
            output = hint(settings, directory, json.loads(sys.stdin.buffer.read(524289)))
    print(json.dumps(output))


def exchange(client, settings, key, report):
    ctx = context(settings)
    nonce = secrets.token_hex(16)
    payload = {"nonce": nonce, "time": int(time.time()), "report": report}
    result = client.post(
        "/bridge/next", json={"packet": encrypt(key, ctx, payload)}, headers={"X-Committee": "1"}
    ).raise_for_status()
    reply = decrypt(key, ctx + "/" + nonce, result.json()["packet"])
    require(abs(time.time() - reply["time"]) <= 15, "expired", "通知已过期")
    if "number" in reply:
        target = desktop.conversation(reply["target"])
        number = reply["number"]
        wake.reminder(settings.project_id, number)
        return nonce, target, number
    return None


def run(settings, directory, *, stop=lambda: False, delivery=send_number):
    api = shutil.which("agentapi")
    require(
        sys.platform == "win32"
        and os.environ.get("ANTIGRAVITY_EXECUTABLE_DATA_DIR")
        and api
        and Path(api).is_absolute()
        and Path(api).resolve().parent != Path.cwd(),
        "sidecar",
        "只在官方 Antigravity Sidecar 内使用",
    )
    from committee.clients.setup_windows import STATE
    from committee.launcher import start_if_registered
    from committee.storage.layout import config_file

    registration = config_file(directory, STATE)
    managed = registration.is_file()
    if managed:
        start_if_registered(settings, directory)
    path = directory / "notify.dpapi"
    report = None
    with httpx.Client(
        base_url=settings.origin, timeout=4, trust_env=False, follow_redirects=False
    ) as client:
        while not stop() and (not managed or registration.is_file()):
            if path.is_file():
                try:
                    instruction = exchange(client, settings, _key(path), report)
                    report = None
                    if instruction:
                        nonce, address, number = instruction
                        report = {"id": nonce, "ok": delivery(api, directory, address, number)}
                        continue
                except (Rejected, OSError, httpx.HTTPError, KeyError, ValueError, TypeError):
                    # Never retry an uncertain external call. Only poll for a new position.
                    pass
            time.sleep(1)
