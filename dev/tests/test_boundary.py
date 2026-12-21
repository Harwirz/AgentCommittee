"""Defensive checks for the local interfaces on an isolated server and fake inputs."""

import json
import secrets

from dev.tests.support import fields, serve


def test_management_auth_and_body_limits(tmp_path):
    with serve(tmp_path / "web.db") as (team, client):
        assert client.get("/api/state", headers={"sec-fetch-site": "cross-site"}).status_code == 403
        assert (
            client.post("/api/send", content="{}", headers={"Content-Type": "text/plain"}).status_code
            == 403
        )
        assert client.get("/api/events", headers={"Authorization": ""}).status_code == 401
        request = fields(to="all", body="x" * 66000)
        assert client.post("/api/send", json=request).status_code == 413
        assert (
            client.post(
                "/api/send", content="[[", headers={"Content-Type": "application/json"}
            ).status_code
            == 400
        )
        response = client.get("/assets/app.js")
        assert response.headers["cache-control"] == "no-store"
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        assert client.get("/assets/config.py").status_code == 404
        assert client.get("/openapi.json").status_code == 404
        assert team.state()["messages"] == []


def test_rejected_credentials_do_not_appear_in_logs_or_errors(tmp_path, caplog, capsys):
    marker = secrets.token_hex(16)
    secret = "act_" + marker
    with serve(tmp_path / "secret.db") as (team, client):
        code = client.post("/api/issue_pair", json=fields(agent_id="codex")).json()["code"]
        headers = {
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25",
        }
        args = fields(ticket=secret)
        for i, (tool, data) in enumerate(
            [
                ("read_inbox", args),
                ("send_message", dict(args, body=code, to="all")),
                ("list_members", dict(args, extra=code)),
                ("missing", args),
            ]
        ):
            response = client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": i,
                    "method": "tools/call",
                    "params": {"name": tool, "arguments": data},
                },
            )
            assert response.status_code == 200
            assert response.json()["result"]["isError"]
            for text in (secret, code):
                assert text not in response.text
        report = client.get("/api/state").json()
        assert report["messages"] == []
    captured = capsys.readouterr()
    for text in (secret, code, client.headers["Authorization"].split()[1]):
        assert text not in caplog.text and text not in str(captured)
        assert text not in json.dumps(report)
        assert text.encode() not in team.store.path.read_bytes()
