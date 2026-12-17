"""Client declarations. Only tested capabilities may enable active delivery."""

from collections.abc import Callable
from dataclasses import dataclass, fields
from uuid import UUID

from .errors import Rejected, require


def uuid_address(value):
    try:
        uid = UUID(value)
        if uid.int and str(uid) == value.lower():
            return str(uid)
    except (AttributeError, ValueError, TypeError):
        pass
    raise Rejected("conversation", "需要原生应用提供的完整会话 ID", 422)


@dataclass(frozen=True)
class Adapter:
    label: str
    simulation: bool = False
    verified_receipt: bool = False
    idle_wake: bool = False
    steer: bool = False
    number_wake: bool = False
    intervention: bool = False
    live_view: bool = False
    normalize: Callable[[str], str] | None = None
    native_wake: bool = False

    def capabilities(self):
        data = {f.name: getattr(self, f.name) for f in fields(self) if f.name != "normalize"}
        return dict(data, native_link=self.normalize is not None)


ADAPTERS = {
    "codex": Adapter("Codex 桌面端", normalize=uuid_address, native_wake=True),
    "antigravity": Adapter(
        "Antigravity App", number_wake=True, normalize=uuid_address, native_wake=True
    ),
    "mock": Adapter("模拟成员", simulation=True, verified_receipt=True),
}


def address(adapter, value):
    profile = ADAPTERS.get(adapter)
    require(profile and profile.normalize, "adapter", "此入口不支持原生连线")
    return profile.normalize(value)


def timing(row, now, paused, link=None):
    """Explain the actual dispatch decision without inferring that a chat is idle."""
    adapter = ADAPTERS[row["adapter"]]
    if row["control"] != "team":
        return "held"
    if paused:
        return "paused"
    if not row["binding_id"]:
        return "unbound"
    if link:
        if row["busy"]:
            return "next_turn"
        return "wake" if link["auto"] else "manual"
    if not row["ticket_until"] or row["ticket_until"] <= now:
        return "expired"
    if row["busy"]:
        return "steer" if adapter.steer else "next_turn"
    return "wake" if adapter.idle_wake else "manual"
