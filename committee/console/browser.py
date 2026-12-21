"""Remember a browser by a public key. No cookies shared with other localhost ports."""

import hmac
import re
import secrets
from threading import RLock

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, utils

from committee.errors import Rejected, require
from committee.store import digest

REMEMBER = 30 * 24 * 3600
SESSION = 30 * 60
EXPIRED = "此浏览器的授权已过期或被撤销，请重新验证"


class BrowserAccess:
    def __init__(self, team, admin):
        self.store = team.store
        self.clock = team.clock
        self.project = team.settings.project_id
        self.secret = admin.encode()
        self.lock = RLock()
        self.challenges = {}
        self.sessions = {}
        self.switch(team.settings.origin)

    def switch(self, origin):
        with self.lock:
            self.scope = "committee/browser/v1/" + origin + "/" + self.project + "/"
            self.sessions.clear()
            self.challenges.clear()

    def device(self, public):
        return hmac.digest(self.secret, self.scope.encode() + public, "sha256").hex()

    def _session(self, device, deadline):
        token = "acb_" + secrets.token_urlsafe(32)
        now = self.clock()
        until = min(deadline, now + SESSION)
        self.sessions = {k: v for k, v in self.sessions.items() if v[1] > now}
        if len(self.sessions) >= 128:
            self.sessions.pop(next(iter(self.sessions)))
        self.sessions[digest(token)] = (device, until)
        return {
            "access": token,
            "valid_for": until - now,
            "remember_until": deadline if device else None,
        }

    def authorized(self, token):
        if not token.startswith("acb_"):
            return False
        with self.lock:
            return self.sessions.get(digest(token), (None, 0))[1] > self.clock()

    def enroll(self, public_hex):
        now = self.clock()
        with self.lock:
            if public_hex is None:
                return self._session(None, now + SESSION)
            require(
                isinstance(public_hex, str) and re.fullmatch("04[0-9a-f]{128}", public_hex),
                "browser_key",
                "浏览器公钥无效",
                422,
            )
            public = bytes.fromhex(public_hex)
            try:
                ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), public)
            except ValueError as exc:
                raise Rejected("browser_key", "浏览器公钥无效", 422) from exc
            device = self.device(public)
            deadline = now + REMEMBER
            with self.store.transaction() as db:
                db.execute("DELETE FROM browser_keys WHERE expires<=?", (now,))
                db.execute(
                    "INSERT OR REPLACE INTO browser_keys VALUES(?,?,?,?)",
                    (device, public, now, deadline),
                )
            return {"device": device, **self._session(device, deadline)}

    def _find(self, device):
        require(
            isinstance(device, str) and re.fullmatch("[a-f0-9]{64}", device), "device", EXPIRED, 401
        )
        with self.store.transaction(write=False) as db:
            row = db.execute(
                "SELECT * FROM browser_keys WHERE id=? AND expires>?", (device, self.clock())
            ).fetchone()
        require(
            row and hmac.compare_digest(device, self.device(row["public_key"])), "device", EXPIRED, 401
        )
        return row

    def challenge(self, device):
        with self.lock:
            self._find(device)
            now = self.clock()
            self.challenges = {k: v for k, v in self.challenges.items() if v[1] > now}
            if len(self.challenges) >= 256:
                self.challenges.pop(next(iter(self.challenges)))
            challenge = self.scope + device + "/" + secrets.token_hex(32)
            self.challenges[challenge] = (device, now + 60)
            return {"challenge": challenge}

    def prove(self, challenge, signature):
        require(isinstance(challenge, str) and len(challenge) < 512, "proof", EXPIRED, 401)
        with self.lock:
            device, until = self.challenges.pop(challenge, (None, 0))
            require(device and until > self.clock(), "proof", EXPIRED, 401)
            row = self._find(device)
            require(
                isinstance(signature, str) and re.fullmatch("[0-9a-f]{128}", signature),
                "proof",
                EXPIRED,
                401,
            )
            try:
                public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), row["public_key"])
                sig = utils.encode_dss_signature(int(signature[:64], 16), int(signature[64:], 16))
                public.verify(sig, challenge.encode(), ec.ECDSA(hashes.SHA256()))
            except (InvalidSignature, ValueError) as exc:
                raise Rejected("proof", EXPIRED, 401) from exc
            return self._session(device, row["expires"])

    def forget(self, token):
        with self.lock:
            device, _ = self.sessions.pop(digest(token), (None, 0))
            if device:
                with self.store.transaction() as db:
                    db.execute("DELETE FROM browser_keys WHERE id=?", (device,))
                self.sessions = {k: v for k, v in self.sessions.items() if v[0] != device}
                self.challenges = {k: v for k, v in self.challenges.items() if v[0] != device}
        return {"forgotten": True}

    def forget_all(self):
        with self.lock, self.store.transaction() as db:
            db.execute("DELETE FROM browser_keys")
            self.sessions.clear()
            self.challenges.clear()
        return {"forgotten": True}
