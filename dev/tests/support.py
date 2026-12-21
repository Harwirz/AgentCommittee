import secrets
import socket
import threading
import time
from contextlib import contextmanager

import httpx
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from committee.config import Settings
from committee.core import Team
from committee.web import make_app
from dev.exercises.simulation import SimulatedMember as Mock

__all__ = ["Mock", "Wire", "fields", "new_id", "serve"]


def new_id():
    return secrets.token_hex(10)


def fields(**data):
    return {"project_id": "demo", "request_id": new_id(), **data}


@contextmanager
def serve(
    path,
    settings=None,
    *,
    port=0,
    clock=time.time,
    admin_token=None,
    driver=None,
    management=False,
    managed=False,
):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))
        options = (settings or Settings()).model_copy(update={"port": sock.getsockname()[1]})
        directory = path.parent
        if managed:
            from committee.storage.layout import Layout
            from committee.storage.upgrade import Upgrade

            directory = path.parent / "AgentCommittee" / options.project_id
            layout = Layout(directory)
            team = Upgrade(layout, options).open()
            token = layout.key("leader")
            management = True
        else:
            team = Team(path, options, clock=clock)
            token = admin_token or "acl_" + secrets.token_urlsafe(32)
        from committee.console.panel import Panel

        panel = Panel(path.parent, options.port) if management else None
        app = make_app(
            team,
            token,
            stopping=lambda: server.should_exit,
            driver=driver,
            panel=panel,
            directory=directory,
        )
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                log_level="error",
                access_log=False,
                proxy_headers=False,
                ws="none",
                timeout_graceful_shutdown=3,
            )
        )
        if panel:
            panel.server = server
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            for _ in range(300):
                if server.started:
                    break
                if not worker.is_alive():
                    raise RuntimeError("server exited")
                time.sleep(0.02)
            assert server.started
            with httpx.Client(
                base_url=options.origin,
                trust_env=False,
                headers={"Authorization": "Bearer " + token, "X-Committee": "1"},
            ) as leader:
                yield team, leader
        finally:
            server.should_exit = True
            worker.join(8)
            assert not worker.is_alive()


class Wire:
    def __init__(self, url):
        self.url = url
        self.ticket = None

    async def start(self, stack):
        client = await stack.enter_async_context(httpx.AsyncClient(trust_env=False, timeout=30))
        read, write, _ = await stack.enter_async_context(
            streamable_http_client(self.url + "/mcp", http_client=client)
        )
        self.session = await stack.enter_async_context(ClientSession(read, write))
        await self.session.initialize()
        return self

    async def call(self, action, **data):
        if action != "pair" and self.ticket:
            data.setdefault("ticket", self.ticket)
        response = await self.session.call_tool(action, fields(**data))
        if response.isError:
            raise ValueError(response.content[0].text)
        result = response.structuredContent.copy()
        self.ticket = result.pop("next_ticket")
        result.pop("valid_until")
        return result
