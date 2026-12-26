"""Loopback-only ASGI services. Management and MCP use distinct credentials."""

import hmac
import re
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import anyio
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from mcp.server.transport_security import RequestBodyLimitMiddleware
from starlette.datastructures import Headers
from starlette.routing import Route

from committee.clients import codex_board
from committee.console.browser import BrowserAccess
from committee.console.panel import origin as local_origin

from .authority import OWNER
from .config import EXERCISES
from .contracts import StopService, parse
from .core import Team
from .errors import Rejected, require
from .lines import Lines
from .mcp import transport

ASSETS = Path(__file__).with_name("ui")


class LocalOnly:
    def __init__(self, app, origin, admin, access, panel=None):
        self.app = app
        self.origin = origin
        self.admin = ("Bearer " + admin).encode()
        self.access = access
        self.panel = panel

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        client = scope.get("client")
        if not client or client[0] != "127.0.0.1":
            return await JSONResponse({"error": "loopback"}, 403)(scope, receive, send)
        path = scope["path"]
        port = scope["server"][1]
        expected = self.origin
        redirect = None
        if self.panel:
            expected = local_origin(port)
            base = port == self.panel.base
            ui = port == self.panel.port
            if path == "/instance" and port in {self.panel.base, self.panel.port, self.panel.candidate}:
                pass
            elif not ui and path == "/" and base:
                redirect = local_origin(self.panel.port) + "/"
            elif path.startswith(("/mcp", "/bridge/", "/sidecar/", "/codex/")):
                if not base:
                    return await JSONResponse({}, 404)(scope, receive, send)
            elif not ui and not (
                base
                and path.startswith("/api/")
                and "origin" not in headers
                and hmac.compare_digest(headers.get("authorization", "").encode(), self.admin)
            ):
                return await JSONResponse({}, 404)(scope, receive, send)
        if headers.getlist("host") != [expected.removeprefix("http://")]:
            return await JSONResponse({"error": "host"}, 421)(scope, receive, send)
        # The plugin may launch the empty shell in a top-level browser tab.
        # No cross-site reads, subframes, scripts, or management calls.
        launch = (
            scope["method"] == "GET"
            and scope["path"] == "/"
            and headers.get("sec-fetch-mode") == "navigate"
            and headers.get("sec-fetch-dest") == "document"
            and headers.get("sec-fetch-user") == "?1"
        )
        if headers.getlist("origin") not in ([], [expected]) or (
            headers.get("sec-fetch-site") == "cross-site" and not launch
        ):
            return await JSONResponse({"error": "origin"}, 403)(scope, receive, send)
        if redirect:
            return await RedirectResponse(redirect, headers={"cache-control": "no-store"})(
                scope, receive, send
            )
        control = path.startswith("/api/")
        if control or path.startswith("/browser/") or path in ("/sidecar/claim", "/bridge/next"):
            raw = headers.get("authorization", "")
            master = hmac.compare_digest(raw.encode(), self.admin)
            token = raw[7:] if raw.startswith("Bearer ") else ""
            master_only = path in {"/browser/enroll", "/api/forget_all", "/api/stop"}
            if not master and (master_only or (control and not self.access.authorized(token))):
                return await JSONResponse({"error": "unauthorized"}, 401)(scope, receive, send)
            scope["committee.browser"] = token if control and not master else None
            if control:
                scope["committee.operator"] = OWNER
            if headers.get("x-committee") != "1" or (
                scope["method"] == "POST"
                and headers.get("content-type", "").split(";")[0] != "application/json"
            ):
                return await JSONResponse({"error": "csrf"}, 403)(scope, receive, send)

        async def respond(event):
            if event["type"] == "http.response.start":
                event.setdefault("headers", []).extend(
                    [
                        (b"cache-control", b"no-store"),
                        (b"x-content-type-options", b"nosniff"),
                        (b"referrer-policy", b"no-referrer"),
                        (b"cross-origin-opener-policy", b"same-origin"),
                        (
                            b"content-security-policy",
                            b"default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'none'",
                        ),
                    ]
                )
            await send(event)

        await self.app(scope, receive, respond)


def overview(team, channels, line_id=None, *, waiting=None):
    """Join a transient capability check to the current link, never to a previous one."""
    state = team.state(line_id, waiting=waiting) if isinstance(team, Lines) else team.state()
    state["lab_available"] = EXERCISES is not None
    checks = channels.get("routes", {})
    for member in state["members"]:
        link = member.get("native")
        if link and member.get("link_paused"):
            link["route"] = "paused"
            continue
        if not link or not link["auto"]:
            continue
        adapter = member["adapter"]
        if link.get("awaiting_handoff"):
            route = "handoff"
        elif adapter == "codex" and link.get("turn_active"):
            route = "ready"
        elif not channels.get(adapter):
            route = "offline"
        elif adapter == "codex":
            check = checks.get(member["binding_id"])
            route = "checking"
            if check and check["linked_at"] == link["linked_at"] and check["epoch"] == member["epoch"]:
                route = check["status"]
        else:
            route = "ready"
        link["route"] = route
        if member["timing"] == "wake" and (
            route not in ("local", "ready") or member["counts"].get("uncertain")
        ):
            member["timing"] = "manual"
    public = {k: v for k, v in channels.items() if k != "routes"}
    # Older consoles use this flag alone. Do not advertise a working channel
    # merely because the executable exists.
    if "codex" in public:
        public["codex"] = any(
            m["adapter"] == "codex" and (m.get("native") or {}).get("route") in {"local", "ready"}
            for m in state["members"]
        )
    return {**state, "wake_channels": public}


def make_app(
    team: Team,
    admin: str,
    *,
    stopping=lambda: False,
    request_stop=None,
    driver=None,
    panel=None,
    directory=None,
):
    lines = Lines(team)
    if driver:
        driver.teams = lambda: lines.teams
    access = BrowserAccess(team, admin)
    dispatch = anyio.Event()
    board = codex_board.Board(lines, team._secret.decode("ascii") if lines.library else admin, stopping)

    def on_delivery(status):
        board.notify()
        if driver and status in ("queued", "acked"):
            dispatch.set()

    manager = transport(lines, on_delivery=on_delivery)

    async def deliver():
        nonlocal dispatch
        while not stopping():
            dispatch = anyio.Event()
            # Missing components must not take the independent console offline.
            with suppress(OSError, Rejected):
                await anyio.to_thread.run_sync(driver.tick)
            # Coalesce releases while a check is running. Only this single worker
            # may dispatch. The periodic sweep also covers recovery and cooldowns.
            with anyio.move_on_after(1):
                await dispatch.wait()

    async def sweep():
        while not stopping():
            await anyio.to_thread.run_sync(lines.maintain)
            await anyio.sleep(1)
        board.notify()

    @asynccontextmanager
    async def lifespan(_app):
        if panel:
            await panel.start()
            access.switch(local_origin(panel.port))
        async with manager.run(), anyio.create_task_group() as group:
            group.start_soon(sweep)
            if driver:
                group.start_soon(deliver)
            yield
            if panel:
                panel.close()
            group.cancel_scope.cancel()
        if driver:
            driver.close()

    api = FastAPI(lifespan=lifespan, docs_url=None, openapi_url=None, redoc_url=None)
    api.add_middleware(RequestBodyLimitMiddleware, max_body_size=65536)
    api.add_middleware(LocalOnly, origin=team.settings.origin, admin=admin, access=access, panel=panel)
    # Stateless JSON MCP has no server events. Return 405 for a standalone
    # GET instead of leaving a redundant SSE request open during shutdown.
    api.router.routes.append(Route("/mcp", endpoint=manager.asgi_app, methods=["POST"]))
    board_root = codex_board.PREFIX + "/v1/boards/{board_id}"
    api.post(board_root + "/notifications")(board.subscribe)

    @api.post(board_root + "/call")
    async def board_disabled():
        # Do not consume the body, even for a correctly authenticated sender.
        return JSONResponse(
            {"code": "unsupported", "message": "此通道仅推送编号。团队收发请使用 agentcommittee。"}, 403
        )

    @api.get("/")
    async def index():
        return FileResponse(ASSETS / "index.html")

    @api.get("/assets/{file}")
    async def asset(file: str):
        if EXERCISES and file == "exercises.js":
            return FileResponse(EXERCISES / "controls.js")
        if file not in {
            "app.js",
            "groups.js",
            "access.js",
            "app.css",
            "themes.css",
            "eclipse-art.svg",
            "relay-art.svg",
            "theme.js",
            "lines.js",
            "settings.js",
            "rules.js",
            "seats.js",
            "onboarding.js",
            "forms.js",
            "views.js",
            "icons.svg",
            "mark.svg",
        }:
            return JSONResponse({}, 404)
        return FileResponse(ASSETS / file)

    @api.post("/browser/{action}")
    async def browser(action: str, request: Request):
        try:
            data = await request.json()
            require(isinstance(data, dict), "invalid", "浏览器验证参数错误", 422)
            if action == "enroll":
                return await anyio.to_thread.run_sync(access.enroll, data.get("public_key"))
            if action == "challenge":
                return await anyio.to_thread.run_sync(access.challenge, data.get("device"))
            if action == "prove":
                return await anyio.to_thread.run_sync(
                    access.prove, data.get("challenge"), data.get("signature")
                )
            return JSONResponse({}, 404)
        except (ValueError, UnicodeError):
            return JSONResponse({"error": "json"}, 400)
        except Rejected as exc:
            return JSONResponse(exc.public(), exc.status)

    @api.post("/api/forget")
    def forget(request: Request):
        return access.forget(request.scope.get("committee.browser") or "")

    @api.post("/api/forget_all")
    def forget_all():
        return access.forget_all()

    def channels():
        return driver.channels() if driver else {}

    @api.get("/api/state")
    def state(line_id: str | None = None):
        try:
            return {
                **overview(lines, channels(), line_id, waiting=board.waiting),
                "management": panel is not None,
                "library": bool(lines.library),
            }
        except Rejected as exc:
            return JSONResponse(exc.public(), exc.status)

    @api.get("/api/lines/{line_id}/rules")
    def document(line_id: str, version: int | None = None):
        try:
            return lines.document(line_id, version)
        except Rejected as exc:
            return JSONResponse(exc.public(), exc.status)

    @api.get("/api/lines/{line_id}/export")
    def export(line_id: str):
        try:
            return JSONResponse(
                lines.export(line_id),
                headers={"Content-Disposition": f'attachment; filename="committee-{line_id}.json"'},
            )
        except Rejected as exc:
            return JSONResponse(exc.public(), exc.status)

    @api.post("/bridge/next")
    async def bridge_poll(request: Request):
        try:
            require(driver is not None and not stopping(), "bridge", "通知通道未运行", 403)
            data = await request.json()
            require(isinstance(data, dict), "invalid", "无效通知请求", 400)
            return await anyio.to_thread.run_sync(driver.poll, data.get("packet"))
        except (ValueError, UnicodeError):
            return JSONResponse({"error": "json"}, 400)
        except Rejected as exc:
            return JSONResponse(exc.public(), exc.status)

    @api.post("/sidecar/claim")
    async def take_wake(request: Request):
        # A one-time notification capability grants no access to the leader's API.
        try:
            token = request.headers.get("authorization", "").removeprefix("Bearer ")
            require(token.startswith("acw_"), "permit", "缺少通知授权", 403)
            data = await request.json()
            number = await anyio.to_thread.run_sync(lines.claim, data, token)
            require(number, "stale", "消息已领取、失效或投递位置有变")
            return {"message_id": number}
        except (ValueError, UnicodeError):
            return JSONResponse({"error": "json"}, 400)
        except Rejected as exc:
            return JSONResponse(exc.public(), exc.status)

    @api.get("/api/events")
    async def events(request: Request):
        token = request.scope.get("committee.browser")

        async def stream():
            last, ticks, prior = -1, 0, None
            while not stopping() and not await request.is_disconnected():
                if token and not access.authorized(token):
                    break
                revision = await anyio.to_thread.run_sync(lines.revision)
                current = channels()
                if revision != last or current != prior:
                    changed = "event: channels\n" if current != prior and prior else ""
                    yield f"{changed}id: {revision}\ndata: {revision}\n\n"
                    last, ticks, prior = revision, 0, current
                elif ticks >= 30:
                    yield ": keepalive\n\n"
                    ticks = 0
                await anyio.sleep(0.5)
                ticks += 1

        return StreamingResponse(stream(), media_type="text/event-stream")

    if panel:
        from committee.console.management import Administration

        @api.get("/instance")
        def instance(challenge: str = ""):
            if not re.fullmatch("[a-f0-9]{48}", challenge):
                return JSONResponse({}, 400)
            return panel.answer(admin, challenge, team.service_id)

        Administration(panel, directory, lines, channels, access).routes(api, admin, request_stop)

    @api.post("/api/{action}")
    async def execute(action: str, request: Request):
        try:
            params = await request.json()
        except (ValueError, UnicodeError):
            return JSONResponse({"error": "json"}, 400)
        try:
            # Process lifecycle is local to this launcher. It is never a member tool
            # or a durable request that could accidentally stop a later instance.
            if action == "stop" and request_stop is not None:
                data = parse({"stop": StopService}, action, params)
                require(data["project_id"] == team.settings.project_id, "project", "项目不匹配", 403)
                require(data["service_id"] == team.service_id, "instance", "服务已变化，请重新核对")
                request_stop()
                board.notify()
                return {"service_id": team.service_id, "stopping": True}
            operator = request.scope["committee.operator"]
            result = await anyio.to_thread.run_sync(board.admin, action, params, operator)
            on_delivery(result.get("delivery_status"))
            return result
        except Rejected as exc:
            return JSONResponse(exc.public(), exc.status)

    return api
