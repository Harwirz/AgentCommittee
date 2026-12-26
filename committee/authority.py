"""The authenticated operator is distinct from the logical team role."""

from dataclasses import dataclass
from typing import Literal

from .errors import require


@dataclass(frozen=True)
class Principal:
    kind: Literal["human", "member"]
    name: str


OWNER = Principal("human", "owner")


def require_chair(operator: Principal, *, project: str, action: str, task: str | None, now: float):
    """Single policy point, checked even for retries. No grants exist in this version.

    A future scoped grant would also need the exact project, operation, task,
    expiry and revocation state. Never accept these credentials from a message.
    """
    require(operator == OWNER, "authority", "只有本机人类委员长可以执行此操作", 403)
    return "leader"
