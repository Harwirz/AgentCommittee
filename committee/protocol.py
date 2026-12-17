"""Member-only boundary shared by wire protocols. No leader operations are exposed."""

from collections.abc import Callable
from dataclasses import dataclass

from .contracts import TOOLS as COMMON_TOOLS
from .contracts import Connect, Disconnect
from .errors import require
from .task_types import TASK_TOOLS

COMMANDS = COMMON_TOOLS | TASK_TOOLS | {"connect": Connect, "disconnect": Disconnect}


@dataclass(frozen=True)
class Identity:
    """Created by a trusted transport from a verified peer, never from message fields."""

    source: str
    target: str


@dataclass(frozen=True)
class MemberPort:
    """Transports receive this narrow callable instead of access to the server or its DB."""

    invoke: Callable

    def call(self, action: str, params: dict, *, identity: Identity | None = None):
        require(action in COMMANDS, "unknown_action", "没有此成员操作", 404)
        return self.invoke(action, params, identity=identity)
