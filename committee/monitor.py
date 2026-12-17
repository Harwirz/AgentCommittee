"""MCP Apps launcher. A model or iframe receives no leader token, user ID or team state."""

from pathlib import Path

from mcp import types
from mcp.server.lowlevel.helper_types import ReadResourceContents

from . import __version__

URI = "ui://agentcommittee/monitor.html"
MIME = "text/html;profile=mcp-app"
ROOT = Path(__file__).with_name("console")


def page(settings):
    return (
        (ROOT / "monitor.html")
        .read_text(encoding="utf8")
        .replace("__URL__", settings.origin + "/#monitor")
        .replace("__VERSION__", __version__)
        .replace("__MARK__", (ROOT / "mark.svg").read_text(encoding="utf8"))
    )


def result(settings):
    url = settings.origin + "/#monitor"
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=f"[打开团队监视]({url})")],
        structuredContent={"url": url},
    )


def register(server, settings):
    @server.list_resources()
    async def resources():
        return [types.Resource(uri=URI, name="团队监视", mimeType=MIME)]

    @server.read_resource()
    async def resource(uri):
        if str(uri) != URI:
            raise ValueError("未知资源")
        return [ReadResourceContents(page(settings), MIME)]

    return types.Tool(
        name="open_monitor",
        title="打开团队监视",
        description="打开本机团队监视页。只提供固定入口，不返回团队内容或组长凭据。",
        inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
        annotations=types.ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        _meta={
            "ui": {"resourceUri": URI},
            "com.google.antigravity/ui": {
                "entrypoints": [
                    {"type": "aux_pane", "title": "团队监视"},
                    {"type": "global", "title": "团队监视"},
                ]
            },
        },
    )
