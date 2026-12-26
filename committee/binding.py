"""One-time, user-carried proofs. Never infer a chat from an MCP connection."""

import hmac
import secrets

from .errors import require
from .store import digest


def member(db, name):
    row = db.execute("SELECT * FROM members WHERE id=?", (name,)).fetchone()
    require(row, "unknown_member", "成员不存在", 404)
    return row


def revoke(db, name):
    member(db, name)
    db.execute("DELETE FROM native_links WHERE agent_id=?", (name,))
    db.execute(
        """UPDATE members SET generation=generation+1, binding_id=NULL, code_hash=NULL,
        code_until=NULL, ticket_hash=NULL, ticket_until=NULL, ticket_epoch=NULL,
        last_seen=NULL,busy=0,ticket_scope=NULL,target_hash=NULL WHERE id=?""",
        (name,),
    )
    db.execute(
        """UPDATE delivery SET state='uncertain',note='旧绑定已失效，原窗口可能已收到'
        WHERE recipient=? AND state IN ('claimed','delivering')""",
        (name,),
    )
    db.execute(
        """UPDATE delivery SET state='invalid',note='配对联调已换代'
        WHERE recipient=? AND state='queued'
        AND message_id IN (SELECT id FROM messages WHERE kind='probe')""",
        (name,),
    )
    return {"agent_id": name, "generation": member(db, name)["generation"]}


def pairing_code(secret, project_id, request_id):
    return "acp_" + hmac.digest(secret, f"pair:{project_id}:{request_id}".encode(), "sha256").hex()[:32]


def issue(db, name, code, until):
    result = revoke(db, name)
    db.execute("UPDATE members SET code_hash=?,code_until=? WHERE id=?", (digest(code), until, name))
    return {**result, "expires_at": until}


def redeem(db, code, now):
    from . import groups

    row = db.execute(
        "SELECT * FROM members WHERE code_hash=? AND code_until>?", (digest(code), now)
    ).fetchone()
    require(row and code.startswith("acp_"), "invalid_code", "配对码无效、已使用或已过期", 401)
    binding_id = "B-" + secrets.token_hex(12)
    db.execute(
        "UPDATE members SET code_hash=NULL,code_until=NULL,binding_id=? WHERE id=?",
        (binding_id, row["id"]),
    )
    groups.connected(db, now, row["id"])
    return member(db, row["id"])


def authenticate(db, ticket, now):
    row = db.execute(
        "SELECT * FROM members WHERE ticket_hash=? AND ticket_until>? AND binding_id IS NOT NULL",
        (digest(ticket), now),
    ).fetchone()
    require(
        row and ticket.startswith("act_"),
        "invalid_ticket",
        "单次凭证无效。请在目标窗口使用最新凭证，或由委员长重新配对",
        401,
    )
    return row


def expire(db, now):
    codes = db.execute(
        """UPDATE members SET code_hash=NULL,code_until=NULL
                        WHERE code_hash IS NOT NULL AND code_until<=?""",
        (now,),
    ).rowcount
    tickets = db.execute(
        """UPDATE members SET ticket_hash=NULL,ticket_scope=NULL
                          WHERE ticket_hash IS NOT NULL AND ticket_until<=?""",
        (now,),
    ).rowcount
    return codes + tickets


def rotate(db, name, now, seconds, sync):
    ticket = "act_" + secrets.token_urlsafe(24)
    db.execute(
        """UPDATE members SET ticket_hash=?,ticket_until=?,
        ticket_epoch=CASE WHEN ? THEN epoch ELSE ticket_epoch END,last_seen=?
        WHERE id=?""",
        (digest(ticket), now + seconds, sync, now, name),
    )
    return {"next_ticket": ticket, "valid_until": now + seconds}
