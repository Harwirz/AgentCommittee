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
    """仅由组长选定的窗口使用一次性配对码。不要复述码或将其写入文件。"""

    code: Secret


class MemberCall(Command):
    """查询团队成员。已连线的原聊天不填 ticket。被接管成员仅显示暂不接收新任务。"""

    ticket: Secret | None = None


class AgentCommand(Command):
    agent_id: Name


class Connect(Command):
    """把当前聊天接到指定连线时只填 line_name，无需会话 ID。组长核对尾号并确认后生效。"""

    replace: bool = Field(
        default=False, description="仅在用户要求接替指定连线的现有席位时为 true，须组长确认。"
    )
    line_name: Label | None = Field(
        default=None, description="用户指明的现有连线名称，按原文精确匹配。仅申请当前聊天的席位。"
    )
    peer_conversation_id: str | None = Field(default=None, min_length=1, max_length=256)
    peer_agent: Name | None = None


class Disconnect(Command):
    """仅停止当前原聊天的连线和自动唤醒。保留团队历史及组长的接管锁。"""


class DecideLink(Command):
    proposal: Key
    approve: bool
    auto: bool = True


class Post(Command):
    to: Name
    body: Text
    kind: Literal["message", "finding", "disagreement"] = "message"
    task_id: Key | None = None
    version: Number | None = None
    expires_in: int | None = Field(default=None, ge=1, le=604800)


class Send(MemberCall, Post):
    """发送明确公开的内容。to 为 all、leader 或成员别名。pending_approval 表示等组长审批，尚未投递，勿重发。"""


class ReplyBody(Command):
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
    """向组长申请恢复。此操作不会解除接管。"""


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


class ChairPost(Post):
    expected_seats: dict[Name, int] | None = None


class ChairReply(ReplyBody):
    expected_seats: dict[Name, int] | None = None


class Publish(ChairPost):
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
    "send": ChairPost,
    "reply": ChairReply,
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
