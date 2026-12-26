"""Check the selected UUID against the same local Codex installation as queue.

This is metadata lookup only. Never start, resume, list or steer conversations.
"""

import json
import subprocess
import threading
from dataclasses import dataclass

from committee import __version__, native
from committee.adapters import uuid_address
from committee.errors import Rejected


def _exchange(process, target):
    def send(method, params, number=None):
        record = {"method": method, "params": params}
        if number is not None:
            record["id"] = number
        process.stdin.write(json.dumps(record).encode() + b"\n")
        process.stdin.flush()

    def response(number):
        for _ in range(32):
            line = process.stdout.readline(262145)
            if not line.endswith(b"\n") or len(line) > 262144:
                break
            result = json.loads(line)
            if isinstance(result, dict) and result.get("id") == number and "method" not in result:
                return result
        raise ValueError("Missing Codex response")

    send("initialize", {"clientInfo": {"name": "agent_committee", "version": __version__}}, 1)
    if not isinstance(response(1).get("result"), dict):
        return "check_failed"
    send("initialized", {})
    send("thread/read", {"threadId": target, "includeTurns": False}, 2)
    reply = response(2)
    error = reply.get("error")
    if isinstance(error, dict):
        text = str(error.get("message", "")).lower()
        if any(s in text for s in ("thread not loaded", "no rollout found", "thread not found")):
            return "not_local"
        return "check_failed"
    result = reply.get("result")
    thread = result.get("thread") if isinstance(result, dict) else None
    if not isinstance(thread, dict) or thread.get("id") != target:
        return "check_failed"
    return "not_local" if thread.get("ephemeral") else "local"


def lookup(program, target, *, timeout=5):
    """Output is a closed set of statuses. Never log a summary, address or raw error."""
    target = uuid_address(target)
    try:
        with subprocess.Popen(
            [program, "app-server", "--stdio"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as process:
            timer = threading.Timer(timeout, process.kill)
            timer.start()
            try:
                return _exchange(process, target)
            finally:
                # Closing stdin ends this short-lived metadata probe. Do not leave
                # the process running if a broken server ignores EOF.
                try:
                    process.stdin.close()
                    process.wait(timeout=1)
                finally:
                    timer.cancel()
                    if process.poll() is None:
                        process.kill()
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError):
        return "check_failed"


@dataclass(frozen=True, repr=False)
class Check:
    binding_id: str
    linked_at: float
    epoch: int
    target_hash: str
    position: int
    status: str
    retry_at: float = 0
    retries: int = 0

    def matches(self, row):
        return (
            self.binding_id == row["binding_id"]
            and self.linked_at == row["linked_at"]
            and self.epoch == row["epoch"]
            and self.target_hash == row["target_hash"]
            and self.position >= row["position"]
        )

    def public(self):
        return {"linked_at": self.linked_at, "epoch": self.epoch, "status": self.status}


def refresh(team, program, previous):
    """Look up once per link and on new incoming mail, outside the store lock."""
    with team.store.transaction(write=False) as db:
        rows = db.execute("""SELECT n.*, m.epoch, COALESCE(
              (SELECT max(d.position) FROM ready_delivery d WHERE d.recipient=n.agent_id
               AND d.position>n.after_position AND d.state='queued'), n.after_position) AS position
            FROM native_links n JOIN members m ON m.id=n.agent_id AND m.binding_id=n.binding_id
              AND m.generation=n.generation
            WHERE n.auto=1 AND m.adapter='codex' AND m.control='team' AND m.link_paused=0
              AND NOT EXISTS (SELECT 1 FROM seat_terms h WHERE h.member=m.id AND h.status!='active' AND h.reminder IS NULL)
              AND (SELECT paused FROM project)=0""").fetchall()
    checks = {}
    for row in rows:
        binding = row["binding_id"]
        prior = previous.get(binding)
        if native.turn_active(team, row):
            # An active native receiver owns this turn.
            # A new queued position is probed if still pending after release.
            if prior:
                checks[binding] = prior
            continue
        same = prior and prior.matches(row)
        pending = row["position"] > row["after_position"]
        retry = same and pending and prior.status == "check_failed" and team.clock() >= prior.retry_at
        if same and not retry:
            checks[binding] = prior
            continue
        try:
            status = lookup(program, native.open_target(team, row, "codex"))
        except Rejected:
            status = "address"
        # Only retry a failed *lookup*. A notification that may already have
        # reached a client is never submitted twice.
        retries = min(5, prior.retries + 1) if retry else 0
        checks[binding] = Check(
            binding,
            row["linked_at"],
            row["epoch"],
            row["target_hash"],
            row["position"],
            status,
            team.clock() + min(60, 3 * 2**retries),
            retries,
        )
    return checks
