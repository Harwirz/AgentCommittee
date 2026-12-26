"""Hand out a message number once. No client opens or conversation writes here."""

import hmac
from dataclasses import dataclass

from pydantic import Field

from . import binding
from .adapters import ADAPTERS, timing
from .contracts import Command, Key, Name, Number, parse
from .errors import require
from .store import digest, encode


@dataclass(frozen=True)
class Route:
    project_id: str
    agent_id: str
    binding_id: str
    generation: int
    epoch: int


class Permit(Command):
    """One approved, queued delivery; contains no conversation ID or message body."""

    agent_id: Name
    service_id: Key
    binding_id: Key
    generation: Number
    epoch: int = Field(ge=0)
    last_seen: float
    message_id: str = Field(pattern=r"^M-[0-9a-f]{12}$")
    position: int = Field(ge=1, le=2**63 - 1)
    target_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    expires: int


def sign(secret, payload):
    material = ("wake/v1/" + encode(payload)).encode()
    return "acw_" + hmac.digest(secret, material, "sha256").hex()


def claim_permit(team, params, proof):
    payload = parse({"wake": Permit}, "wake", params)
    require(
        hmac.compare_digest(sign(team._secret, payload).encode(), proof.encode()),
        "permit",
        "通知授权无效",
        403,
    )
    require(payload["service_id"] == team.service_id, "instance", "服务已重启")
    route = Route(
        **{k: payload[k] for k in ("project_id", "agent_id", "binding_id", "generation", "epoch")}
    )
    return _take_number(team, route, payload["message_id"], permit=payload)


def take_number(team, route: Route, message_id: str, *, simulate=False):
    return _take_number(team, route, message_id, simulate=simulate)


def _take_number(team, route: Route, message_id: str, *, simulate=False, permit=None):
    """Allow an adapter to take only the message ID once. A wake is never an acknowledgement.

    Native clients default to manual collection. The optional Sidecar can request
    just one approved message number after the leader has confirmed the idle target.
    """
    require(route.project_id == team.settings.project_id, "project", "项目不匹配", 403)
    with team.store.transaction() as db:
        now = team.clock()
        team._expire(db, now)
        member = binding.member(db, route.agent_id)
        require(
            route.binding_id
            and route.binding_id == member["binding_id"]
            and route.generation == member["generation"]
            and route.epoch == member["epoch"],
            "binding",
            "绑定或控制代次已变",
            403,
        )
        channel = ADAPTERS[member["adapter"]]
        paused = db.execute("SELECT paused FROM project").fetchone()[0]
        when = timing(member, now, paused)
        simulated = simulate and channel.simulation and when == "manual"
        if permit:
            require(0 < permit["expires"] - now <= 120, "expired", "授权已过期")
            require(
                channel.number_wake
                and when == "manual"
                and not member["busy"]
                and not member["ticket_scope"]
                and member["last_seen"] == permit["last_seen"]
                and member["ticket_epoch"] == member["epoch"],
                "unavailable",
                "目标已经活动、状态有变或入口不支持编号唤起",
            )
            outstanding = db.execute(
                "SELECT 1 FROM delivery WHERE recipient=? AND state IN ('delivering','claimed','uncertain')",
                (route.agent_id,),
            ).fetchone()
            require(not outstanding, "receipt", "请先核实在途投递或缺失回执")
        elif not simulated and (not channel.verified_receipt or when not in ("wake", "steer")):
            return None
        accepted = db.execute(
            """UPDATE delivery SET state='delivering',notified_at=?,generation=?,epoch=?
            WHERE recipient=? AND message_id=? AND state='queued'
            AND EXISTS (SELECT 1 FROM ready_delivery r WHERE r.message_id=delivery.message_id
                        AND r.recipient=delivery.recipient)
            AND (? IS NULL OR position=?)
            AND EXISTS (SELECT 1 FROM messages m LEFT JOIN tasks t ON m.task_id=t.id
               WHERE m.id=delivery.message_id AND (m.expires IS NULL OR m.expires>?)
               AND (m.task_id IS NULL OR t.version=m.version))""",
            (
                now,
                route.generation,
                route.epoch,
                route.agent_id,
                message_id,
                permit["position"] if permit else None,
                permit["position"] if permit else None,
                now,
            ),
        ).rowcount
        if not accepted:
            return None
        if permit:
            # Bind the receipt to the verified target digest. No conversation
            # identifier, message body or permission is stored here.
            db.execute(
                "INSERT INTO requests VALUES(?,?,?,?)",
                (
                    "notice/" + route.binding_id,
                    permit["request_id"],
                    digest(encode(permit)),
                    encode(
                        {
                            "message_id": message_id,
                            "agent_id": route.agent_id,
                            "generation": route.generation,
                            "target_digest": permit["target_digest"],
                        }
                    ),
                ),
            )
        team.store.changed(db)
        return message_id
