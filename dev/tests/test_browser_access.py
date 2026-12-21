import json
import secrets
from concurrent.futures import ThreadPoolExecutor

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils

from committee.config import Settings
from committee.console.browser import REMEMBER, SESSION, BrowserAccess
from committee.core import Team
from committee.errors import Rejected
from dev.tests.support import serve


def pair():
    private = ec.generate_private_key(ec.SECP256R1())
    public = private.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return private, public.hex()


def sign(key, challenge):
    der = key.sign(challenge.encode(), ec.ECDSA(hashes.SHA256()))
    return "".join(i.to_bytes(32, "big").hex() for i in utils.decode_dss_signature(der))


def test_browser_nonces_are_single_use_origin_scoped_and_revocable(tmp_path):
    now = [1000]
    team = Team(tmp_path / "browser.db", Settings(), clock=lambda: now[0])
    admin = secrets.token_hex(20)
    access = BrowserAccess(team, admin)
    private, public = pair()
    login = access.enroll(public)
    key = login["device"]
    assert login["access"].encode() not in team.store.path.read_bytes()
    assert login["remember_until"] == now[0] + REMEMBER
    renewal = BrowserAccess(team, admin)
    assert not renewal.authorized(login["access"])
    with pytest.raises(Rejected):
        BrowserAccess(team, "rotated").challenge(key)
    team.settings.port += 1
    with pytest.raises(Rejected):
        BrowserAccess(team, admin).challenge(key)
    team.settings.port -= 1
    challenge = renewal.challenge(key)["challenge"]
    with pytest.raises(Rejected):
        renewal.prove(challenge, sign(pair()[0], challenge))
    with pytest.raises(Rejected):
        renewal.prove(challenge, sign(private, challenge))
    challenge = renewal.challenge(key)["challenge"]
    now[0] += 61
    with pytest.raises(Rejected):
        renewal.prove(challenge, sign(private, challenge))
    challenge = renewal.challenge(key)["challenge"]
    signature = sign(private, challenge)

    def submit(_):
        try:
            return renewal.prove(challenge, signature)["access"]
        except Rejected:
            return None

    with ThreadPoolExecutor(5) as pool:
        tokens = [t for t in pool.map(submit, range(10)) if t]
    assert len(tokens) == 1 and renewal.authorized(tokens[0])
    now[0] += SESSION + 1
    assert not renewal.authorized(tokens[0])
    now[0] += REMEMBER
    with pytest.raises(Rejected):
        renewal.challenge(key)


def test_browser_routes_cannot_enroll_another_browser(tmp_path):
    with serve(tmp_path / "auth.db") as (team, c):
        private, public = pair()
        assert c.post("/browser/enroll", json={"public_key": "0" * 130}).status_code == 422
        first = c.post("/browser/enroll", json={"public_key": public}).raise_for_status().json()
        device = first["device"]
        headers = {"Authorization": "Bearer " + first["access"]}
        assert c.get("/api/state", headers=headers).is_success
        assert (
            c.post("/browser/enroll", headers=headers, json={"public_key": public}).status_code == 401
        )
        assert c.post("/api/forget_all", headers=headers, json={}).status_code == 401
        assert c.post("/api/stop", headers=headers, json={}).status_code == 401
        assert (
            c.post(
                "/browser/challenge",
                headers={"origin": "http://127.0.0.1:9999"},
                json={"device": device},
            ).status_code
            == 403
        )
        assert (
            c.post(
                "/browser/challenge", headers={"X-Committee": ""}, json={"device": device}
            ).status_code
            == 403
        )
        challenge = c.post("/browser/challenge", json={"device": device}).json()["challenge"]
        payload = {"challenge": challenge, "signature": sign(private, challenge)}
        second = c.post("/browser/prove", json=payload, headers={"Authorization": ""}).json()
        assert c.post("/browser/prove", json=payload).status_code == 401
        assert "acb_" not in json.dumps(team.state())
        assert c.post("/api/forget", headers=headers, json={}).is_success
        assert c.get("/api/state", headers=headers).status_code == 401
        assert (
            c.get("/api/state", headers={"Authorization": "Bearer " + second["access"]}).status_code
            == 401
        )
        assert c.post("/browser/challenge", json={"device": device}).status_code == 401
        assert c.post("/api/forget_all", json={}).is_success
