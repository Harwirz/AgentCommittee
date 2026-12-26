"""The member and leader surfaces share data types, never authority."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints, ValidationError

from .config import Label, Name, Strict
from .errors import Rejected, require

Key = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,80}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
Number = Annotated[int, Field(ge=1, le=2_147_483_647)]
Secret = Annotated[str, StringConstraints(min_length=16, max_length=96)]


class Command(Strict):
    project_id: Name
    request_id: Key


class StopService(Command):
    service_id: Key


class Pair(Command):
    """仅由委员长选定的窗口使用一次性配对码。不要复述码或将其写入文件。"""

    code: Secret


class MemberCall(Command):
    """查询团队成员。已连线的原聊天不填 ticket。被接管成员仅显示暂不接收新任务。"""

    ticket: Secret | None = None
    expected_origin: Key | None = Field(
        default=None, description="可填最近一次 sync 或 list_members 的 origin，防止切线后沿用旧操作。"
    )


class AgentCommand(Command):
    agent_id: Name


class Connect(Command):
    """用 line_name 申请接线。新增委员加 add=true。指定席位可用 member_id。由委员长核对并批准。"""

    add: bool = Field(default=False, description="以独立委员身份加入本组，保留所有现有对话。")
    member_id: Name | None = Field(default=None, description="指定要恢复或接替的实际席位 ID。")

    replace: bool = Field(
        default=False, description="仅在用户要求接替现有委员时为 true。多委员时须指定 member_id。"
    )
    line_name: Label | None = Field(
        default=None, description="用户指明的现有连线名称，按原文精确匹配。仅申请当前聊天的席位。"
    )
    peer_conversation_id: str | None = Field(default=None, min_length=1, max_length=256)
    peer_agent: Name | None = None


class Disconnect(Command):
    """仅停止当前原聊天的连线和自动唤醒。保留团队历史及委员长的接管锁。"""

    expected_origin: Key | None = None


class DecideLink(Command):
    proposal: Key
    approve: bool
    auto: bool = True


class Addressed(Command):
    expected_seats: dict[Name, int] | None = None
    expected_heads: dict[Name, int] | None = None
    expected_links: dict[Name, int] | None = None


class Post(Addressed):
    to: Name
    to_type: Literal["member"] | None = Field(
        default=None, description="点名时填 member，to 使用 list_members 返回的 agent_id。"
    )
    body: Text
    kind: Literal["message", "finding", "disagreement"] = "message"
    task_id: Key | None = None
    version: Number | None = None
    expires_in: int | None = Field(default=None, ge=1, le=604800)


class Send(MemberCall, Post):
    """给委员长用 leader，组长用 codex_head 或 antigravity_head。多人时禁止 all，仅两位组长可跨组。"""


class ReplyBody(Addressed):
    reply_to: Key
    body: Text
    version: Number | None = None


class Reply(MemberCall, ReplyBody):
    """在原范围内回复已领取的消息。pending_approval 表示尚未投递，勿重发。"""


class Read(MemberCall):
    """按通知编号 only 查收，控制代次改变时先 sync。仅对领到的消息逐条 ack_message。主动收件用上次游标 after，wait_seconds 最长 20 秒。"""

    after: int = Field(default=0, ge=0, le=2**63 - 1)
    limit: int = Field(default=10, ge=1, le=25)
    wait_seconds: int = Field(default=0, ge=0, le=20)
    only: Key | None = Field(default=None, description="收到编号通知时填原消息号，只领取这一条")


class Ack(MemberCall):
    """仅确认自己已领取的消息。确认不代表已完成工作。"""

    message_id: Key


class Sync(MemberCall):
    """恢复后核对任务与积压。若有 handoff，先阅读再用新的请求号和 accept_handoff=交接 id 确认。"""

    accept_handoff: Key | None = None
    include_handoff: bool = Field(default=False, description="仅回看本任获准的交接摘要与引用。")


class GetRules(MemberCall):
    """原聊天核对本线常驻议事准则。初次参与或不记得全文时省略 known_revision。已持有全文时传上次的 revision，只在更新时返回全文。"""

    known_revision: Key | None = None


class SelfHold(MemberCall):
    """暂停自己的团队收发。仅在返回已接管后向用户确认，不传递私聊内容。"""


class RequestResume(MemberCall):
    """向委员长申请恢复。此操作不会解除接管。"""


class Presence(MemberCall):
    """报告忙闲状态，与消息领取和控制状态独立。"""

    busy: bool


class Hold(AgentCommand):
    epoch: int = Field(ge=0, le=2**31 - 1)


class LinkTarget(Hold):
    binding_id: Key | None
    generation: int = Field(ge=0, le=2**31 - 1)


class LinkNative(LinkTarget):
    conversation_id: str = Field(min_length=1, max_length=256)
    auto: bool = True


class WakeSetting(LinkTarget):
    auto: bool


TurnMode = Literal["queue", "direct"]


class TurnSetting(LinkTarget):
    expected_mode: TurnMode
    mode: TurnMode


class Entry(Hold):
    binding_id: Key
    generation: Number
    only: Key | None = None


class Resume(Hold):
    choice: Literal["continue", "reassign", "terminate"]
    to: Name | None = None
    expected_revision: int | None = Field(default=None, ge=0, le=2**63 - 1)


class Pause(Command):
    paused: bool


class SetApprovalMode(Command):
    mode: Literal["auto", "manual"]
    expected_revision: int = Field(ge=0, le=2**63 - 1)


class DecideMessage(Command):
    message_id: Key
    approve: bool


class ResolveDelivery(AgentCommand):
    message_id: Key
    choice: Literal["discard", "requeue"]


class RenameMember(AgentCommand):
    alias: str = Field(max_length=64)
    expected_revision: int = Field(ge=0)


class AppointHead(LinkTarget):
    expected_revision: int = Field(ge=0)


class LinkPause(LinkTarget):
    expected_revision: int = Field(ge=0)
    paused: bool


class Publish(Post):
    kind: Literal["decision"] = "decision"


TOOLS = {
    "pair": Pair,
    "list_members": MemberCall,
    "send_message": Send,
    "reply": Reply,
    "read_inbox": Read,
    "ack_message": Ack,
    "hold_self": SelfHold,
    "request_resume": RequestResume,
    "set_busy": Presence,
    "sync": Sync,
    "get_rules": GetRules,
}
ADMIN = {
    "decide_link": DecideLink,
    "link_native": LinkNative,
    "unlink_native": LinkTarget,
    "set_wake": WakeSetting,
    "set_turn_mode": TurnSetting,
    "issue_pair": AgentCommand,
    "issue_entry": Entry,
    "probe": AgentCommand,
    "unbind": AgentCommand,
    "send": Post,
    "reply": ReplyBody,
    "rename_member": RenameMember,
    "appoint_head": AppointHead,
    "set_link_paused": LinkPause,
    "hold": Hold,
    "resume": Resume,
    "pause": Pause,
    "set_approval_mode": SetApprovalMode,
    "decide_message": DecideMessage,
    "resolve_delivery": ResolveDelivery,
    "publish": Publish,
}


def parse(registry, action, params):
    require(action in registry, "unknown_action", "没有该操作", 404)
    try:
        obj = registry[action].model_validate(params)
    except ValidationError as exc:
        # Do not echo a rejected credential, message body or extra fields.
        raise Rejected("invalid", "参数不符合工具契约，请核对字段和项目", 422) from exc
    return obj.model_dump()
