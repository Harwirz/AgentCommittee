"""Strict schemas shared by task handlers and the generated tool catalogue."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints, field_validator

from .config import Name
from .contracts import Addressed, Command, Key, MemberCall, Number, Text

Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Criteria = Annotated[list[Short], Field(min_length=1, max_length=16)]


class TaskSpec(Addressed):
    to: Name
    title: Short
    instruction: Text
    acceptance: Criteria


class Create(TaskSpec):
    reviewer: Name
    max_rework: int | None = Field(default=None, ge=0, le=10)


class Delegate(TaskSpec, MemberCall):
    """向可联系的委员委派子任务，to 填 list_members 返回的 agent_id。跨组仅双方组长可直接委派。"""

    parent_task_id: Key
    parent_version: Number


class Current(Command):
    task_id: Key
    version: Number


class GetTask(MemberCall):
    """查询本人参与的任务、验收条件、产物与复核决定。needs_reassignment 为真时须请委员长重新指派。"""

    task_id: Key


class Respond(Current, MemberCall):
    """接受、拒绝、追问、报告阻塞或等待另一任务。除接受外均须提供 reason。"""

    decision: Literal["accept", "reject", "clarify", "block", "wait"]
    reason: Short | None = None
    wait_for: Key | None = None


class Submit(Current, MemberCall):
    """提交成果。artifacts 只允许项目内相对路径，evidence 只传必要测试摘要。"""

    summary: Text
    artifacts: list[Short] = Field(default_factory=list, max_length=12)
    evidence: list[Text] = Field(default_factory=list, max_length=8)

    @field_validator("artifacts")
    @classmethod
    def local_references(cls, values):
        for value in values:
            if (
                any(x in value for x in (":", "\\", "?", "*", "\x00", "#", "%"))
                or any(part in ("", ".", "..") for part in value.split("/"))
                or any(ord(ch) < 32 for ch in value)
            ):
                raise ValueError("只接受项目相对路径")
        return values


class Review(Current, MemberCall):
    """给出独立复核结论。通过需有证据。退回占用返工次数。分歧交给委员长。"""

    result_id: Key
    verdict: Literal["pass", "return", "dispute"]
    comment: Text


class Revise(Current):
    acceptance: Criteria
    title: Short | None = None
    instruction: Text | None = None
    max_rework: int | None = Field(default=None, ge=0, le=10)


class Reassign(Current, Addressed):
    to: Name
    reviewer: Name


class Return(Current):
    comment: Short


class Job(Current, MemberCall):
    """只登记可核实的外部作业，不启动程序。回执丢失请标记 unknown，禁止重跑。"""

    job_id: Key
    ref: Short
    state: Literal["new", "running", "ended", "unknown"]


class ResolveJob(Command):
    job_id: Key
    ref: Short
    state: Literal["running", "ended", "unknown"]


TASK_TOOLS = {
    "get_task": GetTask,
    "delegate_task": Delegate,
    "respond_task": Respond,
    "submit_result": Submit,
    "review_result": Review,
    "record_job": Job,
}

TASK_ADMIN = {
    "create_task": Create,
    "revise": Revise,
    "reassign": Reassign,
    "cancel": Current,
    "close": Current,
    "return_task": Return,
    "resolve_job": ResolveJob,
}
