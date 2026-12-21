import sys
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .adapters import ADAPTERS

# Optional examples are available only in the source checkout.
_examples = Path(__file__).resolve().parents[1] / "dev/exercises"
EXERCISES = (
    _examples if not getattr(sys, "frozen", False) and (_examples / "commands.py").is_file() else None
)

Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,39}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Member(Strict):
    agent_id: Name
    adapter: Name
    target_model: Label | None = None
    effort: Label = "默认"
    role: Label = "协作成员"


class Settings(Strict):
    project_id: Name = "demo"
    title: Label = "边界条件检查"
    port: int = Field(default=8765, ge=1024, le=65535)
    members: list[Member] = Field(
        default_factory=lambda: [
            Member(agent_id="codex", adapter="codex"),
            Member(agent_id="antigravity", adapter="antigravity"),
        ],
        min_length=2,
        max_length=16,
    )
    pair_seconds: int = Field(default=300, ge=30, le=900)
    ticket_seconds: int = Field(default=1800, ge=30, le=3600)
    receipt_seconds: int = Field(default=300, ge=10, le=3600)
    wake_limit: int = Field(default=12, ge=1, le=100)
    wake_gap: int = Field(default=6, ge=1, le=120)
    max_rework: int = Field(default=2, ge=0, le=10)
    max_depth: int = Field(default=4, ge=1, le=12)
    timeout_minutes: int = Field(default=120, ge=1, le=10080)

    @model_validator(mode="after")
    def check_members(self):
        names = {m.agent_id for m in self.members}
        if len(names) != len(self.members) or names & {"all", "leader"}:
            raise ValueError("成员别名重复或保留")
        if any(m.adapter not in ADAPTERS for m in self.members):
            raise ValueError("未知客户端适配器")
        return self

    @property
    def origin(self):
        return f"http://127.0.0.1:{self.port}"

    @classmethod
    def load(cls, path: Path | None):
        return cls.model_validate_json(path.read_bytes()) if path else cls()
