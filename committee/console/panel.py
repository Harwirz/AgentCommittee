"""One service. Optional separate loopback port for the chair's browser."""

import asyncio
import hmac
import json
import secrets
import socket
import sys
from contextlib import contextmanager

import httpx

from committee import __version__
from committee.clients.bridge import _write
from committee.errors import Rejected, require

HOST = "127.0.0.1"


def origin(port):
    return f"http://{HOST}:{port}"


def valid(port):
    # Chromium blocks these otherwise valid local ports. 8766 is the offline demo.
    return (
        type(port) is int
        and 1024 <= port <= 65535
        and port
        not in {
            1719,
            1720,
            1723,
            2049,
            3659,
            4045,
            5060,
            5061,
            6000,
            6566,
            6665,
            6666,
            6667,
            6668,
            6669,
            6697,
            8766,
            10080,
        }
    )


def proof(secret, challenge, instance, port, version):
    msg = f"committee/instance/v1/{challenge}/{instance}/{port}/{version}"
    return hmac.digest(secret.encode(), msg.encode(), "sha256").hex()


def identify(client, secret):
    """An occupied port must prove it knows our key before opening the browser."""
    challenge = secrets.token_hex(24)
    reply = client.get("/instance", params={"challenge": challenge}).raise_for_status().json()
    require(
        isinstance(reply, dict)
        and valid(reply.get("port"))
        and all(type(reply.get(k)) is str for k in ("instance", "version", "proof"))
        and hmac.compare_digest(
            reply["proof"].encode(),
            proof(secret, challenge, reply["instance"], reply["port"], reply["version"]).encode(),
        ),
        "instance",
        "端口正在使用，但未通过本机实例验证。",
    )
    return reply


@contextmanager
def bound(port):
    with socket.socket() as sock:
        if sys.platform == "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind((HOST, port))
        except OSError as exc:
            raise Rejected("port", f"本机端口 {port} 已占用或不可用。") from exc
        yield sock


class Panel:
    """Attach an extra HTTP listener to the same Uvicorn event loop and ASGI app."""

    def __init__(self, directory, base):
        self.file = directory / "console.json"
        self.base = self.port = base
        self.listener = None
        self.server = None
        self.warning = ""
        self.candidate = None
        self.lock = asyncio.Lock()

    def read(self):
        if not self.file.exists():
            return self.base
        doc = json.loads(self.file.read_bytes())
        if not isinstance(doc, dict) or not valid(doc.get("port")):
            raise ValueError
        return doc["port"]

    def store(self, port):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        _write(self.file, json.dumps({"port": port, "previous": self.port}).encode())

    def answer(self, admin, challenge, instance):
        return dict(
            port=self.port,
            version=__version__,
            instance=instance,
            proof=proof(admin, challenge, instance, self.port, __version__),
        )

    async def _listen(self, port):
        if port == self.base:
            return None
        # Use the pinned Uvicorn protocol factory, including its connection tracking
        # and shared lifespan. Never start a second dispatcher or an HTTP proxy.
        srv = self.server

        def protocol():
            return srv.config.http_protocol_class(
                config=srv.config, server_state=srv.server_state, app_state=srv.lifespan.state
            )

        with bound(port) as sock:
            loop = asyncio.get_running_loop()
            # create_server takes ownership of its socket.
            owned = sock.dup()
            try:
                return await loop.create_server(protocol, sock=owned)
            except BaseException:
                owned.close()
                raise

    async def start(self):
        try:
            wanted = self.read()
            self.listener = await self._listen(wanted)
            self.port = wanted
        except (Rejected, OSError, ValueError):
            self.warning = f"保存的网页端口不可用，本次已回到 {self.base}。请重新设置。"

    def close(self):
        if self.listener:
            self.listener.close()

    def preview(self, port):
        require(valid(port), "port", "请指定可供浏览器访问的 1024 至 65535 端口，8766 留给演示。")
        if port not in (self.port, self.base):
            with bound(port):
                pass
        return f"网页移至 {origin(port)}，新地址可能要重新登录。两端 MCP、通知和直达订阅继续使用 {self.base}。"

    async def _probe(self, port, admin, instance):
        async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
            for endpoint in dict.fromkeys([self.base, port]):
                nonce = secrets.token_hex(24)
                result = await client.get(origin(endpoint) + "/instance", params={"challenge": nonce})
                require(
                    result.raise_for_status().json() == self.answer(admin, nonce, instance),
                    "instance",
                    "服务检查失败，已保留旧端口。",
                )
            # Both native plugins use this single route. A GET never opens a session.
            require(
                (await client.get(origin(self.base) + "/mcp")).status_code == 405,
                "port",
                "插件通道检查失败，已保留旧端口。",
            )

    async def change(self, port, admin, instance, access):
        async with self.lock:
            self.preview(port)
            if port == self.port:
                self.store(port)
                self.warning = ""
                return
            extra = await self._listen(port)
            self.candidate = port
            try:
                await self._probe(port, admin, instance)
                self.store(port)
            except BaseException:
                if extra:
                    extra.close()
                raise
            finally:
                self.candidate = None
            self.close()
            self.listener = extra
            self.port = port
            self.warning = ""
            access.switch(origin(port))
