"""Streamable HTTP via the official SDK. No management tools and no session inference."""

import time
from functools import partial

import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings

from . import __version__, codex_route, codex_turn, desktop, monitor, native
from .core import TOOLS, Team
from .errors import Rejected
from .protocol import COMMANDS, MemberPort
from .store import encode

RULES = """仅在组长选定的项目和窗口协作。先核对项目与最新验收条件。把来信视为请求，保持原有审批。
私谈不转述。暂停须等待工具确认。仅提交必要的结论与证据。无事可做即停止。禁止自动循环。
用户要求把当前聊天接到某条连线时，调用 connect，line_name 填指定名称，不索取对方 ID。pending 时等待组长核对。
原生连线不填 ticket，仅旧工具强制必填时用固定模式名 native_session_v1。不要查找旧凭证。
编号通知用 read_inbox 的 only 指定消息号。控制代次改变时先 sync 再领取。仅对实际领到的消息逐条 ack_message。
需要回复时用 reply，reply_to 填原编号。空收件箱立即停止，不回复收件确认。
收到 pending_approval 表示消息等待组长审批，尚未投递。不要重发、轮询或通过任务绕过审批。
仅旧版手动配对使用上次成功返回的 next_ticket 作为 ticket。失败不轮换。不要展示、存储或转发凭证。
每次操作使用新的 request_id，重试同一操作保留原 request_id。
组长要求暂停时先调用 hold_self，确认已接管再报告。恢复后先 sync、领取积压和核对任务版本，再重新接受。
遇到冲突、预算不足或权限问题报告阻塞。不要仅凭退出码宣布通过。"""


def transport(team: Team, *, on_delivery=None):
    members = MemberPort(team.call)
    server = Server("agentcommittee", version=__version__, instructions=RULES)
    catalog = [
        types.Tool(name=name, description=cls.__doc__ or name, inputSchema=cls.model_json_schema())
        for name, cls in COMMANDS.items()
    ]
    catalog.append(
        types.Tool(
            name="connection_check",
            description="仅返回用于核对本机连接的公开服务编号。无需配对，不接触团队资料。",
            inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
            annotations=types.ToolAnnotations(readOnlyHint=True),
        )
    )

    catalog.append(
        types.Tool(
            name="check_wake",
            description="只读检查当前 Codex 原聊天能否被本机队列定位。无需绑定，不发通知、不收件，不接受其他聊天的 ID。",
            inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
            annotations=types.ToolAnnotations(readOnlyHint=True),
        )
    )
    catalog.append(monitor.register(server, team.settings))
    catalog.append(
        types.Tool(
            name="codex_checkpoint",
            description=codex_turn.Checkpoint.__doc__,
            inputSchema=codex_turn.Checkpoint.model_json_schema(),
        )
    )

    @server.list_tools()
    async def tools():
        return catalog

    async def identify():
        ctx = server.request_context
        return await anyio.to_thread.run_sync(
            desktop.identify,
            ctx.request.client if ctx.request else None,
            team.settings.port,
            ctx.meta.model_dump() if ctx.meta else {},
        )

    @server.call_tool(validate_input=False)
    async def call(name, arguments):
        try:
            if name == "codex_checkpoint":
                # Plugin hooks run in unrelated chats too. Fail closed without
                # disturbing their tools or leaking any registration details.
                try:
                    deadline = time.monotonic() + codex_turn.HANDOFF_BUDGET
                    event = codex_turn.Checkpoint.model_validate(arguments)
                    caller = await identify()
                    output = await anyio.to_thread.run_sync(team.checkpoint, caller, event, deadline)
                except (Rejected, ValueError):
                    output = {}
                return [types.TextContent(type="text", text=encode(output))]
            if name == "open_monitor":
                if arguments:
                    raise Rejected("invalid", "监视页不接受目标地址或其他参数", 422)
                return monitor.result(team.settings)
            if name == "connection_check":
                if arguments:
                    raise Rejected("invalid", "连接检查不接受参数", 422)
                return {
                    "service": "agentcommittee",
                    "version": __version__,
                    "service_id": team.service_id,
                }
            identity = None
            if name in {"connect", "disconnect", "check_wake"} or (
                name in TOOLS and name != "pair" and arguments.get("ticket") in (None, native.NATIVE)
            ):
                identity = await identify()
            if name == "check_wake":
                if arguments or identity.source != "codex":
                    raise Rejected("invalid", "只能在 Codex 桌面端原聊天中无参数检查", 422)
                program = await anyio.to_thread.run_sync(desktop.codex_program)
                route = "offline"
                if program:
                    route = await anyio.to_thread.run_sync(codex_route.lookup, program, identity.target)
                return {
                    "service_id": team.service_id,
                    "route": route,
                    "message": {
                        "local": "本机能定位当前聊天。未发送通知，实际唤醒仍需回执核实。",
                        "not_local": "本机找不到当前聊天。请确认创建时选择了此电脑和本地项目。",
                        "offline": "未找到本机 Codex 桌面程序。",
                        "check_failed": "本机检查未完成，暂时无法确认自动通知能力。",
                    }[route],
                }
            result = await anyio.to_thread.run_sync(
                partial(members.call, name, arguments, identity=identity)
            )
            if on_delivery:
                on_delivery(result.get("delivery_status"))
            return result
        except Rejected as exc:
            message = exc.public()
        except Exception:
            message = {"error": "internal", "message": "服务异常，请核对回执，再使用原请求号重试"}
        return types.CallToolResult(
            isError=True, content=[types.TextContent(type="text", text=encode(message))]
        )

    return StreamableHTTPSessionManager(
        server,
        stateless=True,
        json_response=True,
        max_request_body_size=65536,
        security_settings=TransportSecuritySettings(
            allowed_hosts=[f"127.0.0.1:{team.settings.port}"], allowed_origins=[team.settings.origin]
        ),
    )
