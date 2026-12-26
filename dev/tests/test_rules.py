"""Native-only rule retrieval, file conflicts, retirement and host-independent behavior."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from committee import rules
from committee.authority import Principal
from committee.errors import Rejected
from committee.lines import Lines
from committee.protocol import COMMANDS
from committee.storage.layout import RULES
from dev.exercises import demo
from dev.exercises.simulation import SimulatedMember
from dev.tests.support import fields, serve
from dev.tests.test_lines import act, call, edit, endpoint, pair
from dev.tests.test_storage import account

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows layout")


def revision(lines, lid):
    document = lines.document(lid)
    return dict(
        version=lines.state(lid)["line"]["version"],
        base_version=document["current"]["version"],
        draft_hash=document["draft_hash"],
    )


def publish(lines, lid, text):
    return act(lines, "publish_rules", lid, **revision(lines, lid), markdown=text)


@pytest.fixture
def group(tmp_path, monkeypatch):
    upgrade, _ = account(tmp_path, monkeypatch)
    lines = Lines(upgrade.open())
    lid, a, b = pair(lines, "红线", auto=True)
    return upgrade, lines, lid, a, b


def test_first_use_context_loss_and_two_real_work_results(group):
    up, lines, x, a, b = group
    y, c, d = pair(lines, "蓝线")
    files = [up.layout.line_dir(i) / RULES for i in (x, y)]
    assert all(p.is_file() and p.read_text("utf8") == rules.DEFAULT for p in files)
    with pytest.raises(Rejected, match="get_rules"):
        call(lines, b, "send_message", to="codex", body="premature")
    assert not lines.state(x)["messages"]
    for index, (lid, leader, peer, tone) in enumerate([(x, a, b, "朱红"), (y, d, c, "靛蓝")]):
        content = f"# 本线准则\n\n公开回复以 **{tone}** 开头。"
        assert publish(lines, lid, content)["published"] == 2
        assert files[index].read_text("utf8") == content
        initial = call(lines, leader, "get_rules")["rules"]
        assert initial["markdown"] == content
        brief = call(lines, leader, "get_rules", known_revision=initial["revision"])["rules"]
        assert "markdown" not in brief and brief["version"] == 2
        # Same revision number on another line is not proof of knowing its text.
        assert (
            call(lines, leader, "get_rules", known_revision=(y if lid == x else x) + ".v2")["rules"]
            == initial
        )
        mid = call(lines, leader, "send_message", to=peer.source, body="请按本线约定回复 3+4。")[
            "message_id"
        ]
        inbox = call(lines, peer, "read_inbox", only=mid)
        assert inbox["rules"]["markdown"] == content and len(inbox["messages"]) == 1
        call(lines, peer, "ack_message", message_id=mid)
        prefix = inbox["rules"]["markdown"].split("**")[1]
        call(lines, peer, "reply", reply_to=mid, body=prefix + " " + str(3 + 4))
        assert lines.state(lid)["messages"][-1]["body"] == tone + " 7"
        assert all(m["rules_version"] == 2 for m in lines.state(lid)["messages"])
        assert set(lines.state(lid)["rules"]["received"]) == {"antigravity", "codex"}
        assert "markdown" not in call(lines, leader, "sync")["rules"]
        assert call(lines, leader, "get_rules")["rules"]["markdown"] == content
    lines = Lines(up.open())
    assert "靛蓝" not in str(lines.export(x)) and "朱红" not in str(lines.export(y))
    assert call(lines, b, "get_rules")["rules"]["markdown"] == files[0].read_text("utf8")


class OriginalChat(SimulatedMember):
    """Reuse just the deterministic collection loop, with authenticated test identities."""

    def __init__(self, lines, lid, actor):
        self.lines, self.lid, self.actor = lines, lid, actor
        self.name, self.private = actor.source, []

    def __call__(self, action, **params):
        result = call(self.lines, self.actor, action, **params)
        if "rules" in result:
            assert result["rules"]["revision"] == self.lid + ".v2"
        assert "next_ticket" not in result
        return result


def test_concurrent_managed_exercises_swap_roles_and_reopen(group):
    up, lines, x, a, b = group
    y, c, d = pair(lines, "蓝线")

    def exercise(args):
        lid, left, right = args
        publish(lines, lid, f"# 本线约定 {lid}")
        peers = [OriginalChat(lines, lid, actor) for actor in (left, right)]
        folder = up.layout.line_dir(lid)
        team = next(t for t in lines.teams if t.store.path.parent == folder)
        result = demo.exercise(team, folder / "artifacts", *peers)
        assert "4/5" in result["before"] and "5/5" in result["review"]
        assert result["version"] == 2
        return [m for peer in peers for m in peer.private]

    with ThreadPoolExecutor(max_workers=2) as pool:
        personal = list(pool.map(exercise, [(x, a, b), (y, d, c)]))
    restored = Lines(up.open())
    for lid, other, writer in [(x, y, a), (y, x, d)]:
        state = restored.state(lid)
        assert len(state["tasks"]) == 3
        assert all(t["state"] == "completed" for t in state["tasks"])
        assert all(d["state"] == "acked" for d in state["deliveries"])
        assert all(m["rules_version"] == 2 for m in state["messages"])
        assert set(state["rules"]["received"]) == {"codex", "antigravity"}
        assert (
            up.layout.line_dir(lid) / "artifacts" / (writer.source + "-writes") / "review.json"
        ).is_file()
        saved = json.dumps(restored.export(lid))
        assert other not in saved and lid in saved
        assert all(marker not in saved for pair_markers in personal for marker in pair_markers)
        assert lid in call(restored, writer, "get_rules")["rules"]["markdown"]


def test_gate_on_change_idempotent_retry_and_hold(group):
    _, lines, lid, a, b = group
    assert call(lines, a, "sync")["rules"]["version"] == 1
    msg = fields(to="antigravity", body="allowed")
    result = lines.call("send_message", msg, identity=a)
    publish(lines, lid, "# 第二版\n正文")
    assert lines.call("send_message", msg, identity=a) == result
    for op, args in [
        ("send_message", dict(to="all", body="unsafe")),
        ("reply", dict(reply_to=result["message_id"], body="unsafe")),
    ]:
        with pytest.raises(Rejected, match="get_rules"):
            call(lines, a, op, **args)
    act(lines, "hold", lid, agent_id="codex", epoch=0)
    assert "rules" not in call(lines, a, "list_members")
    with pytest.raises(Rejected, match="接管"):
        call(lines, a, "get_rules")
    act(lines, "resume", lid, agent_id="codex", epoch=1, choice="continue")
    with pytest.raises(Rejected, match="sync"):
        call(lines, a, "get_rules")
    assert "第二版" in call(lines, a, "sync")["rules"]["markdown"]
    assert "markdown" not in call(lines, a, "list_members")["rules"]
    data = call(lines, b, "read_inbox")
    assert data["messages"][0]["rules_version"] == 1 and data["rules"]["version"] == 2
    publish(lines, lid, "# 第三版")
    call(lines, b, "ack_message", message_id=result["message_id"])
    assert lines.state(lid)["rules"]["received"]["antigravity"]["version"] == 2
    assert "第三版" in call(lines, b, "read_inbox")["rules"]["markdown"]


def test_private_draft_conflicts_revert_export_and_reconnect(group):
    up, lines, lid, a, b = group
    prev = revision(lines, lid)
    doc = up.layout.line_dir(lid) / RULES
    doc.write_text("external", encoding="utf8")
    with pytest.raises(Rejected, match="别处"):
        act(lines, "save_rules", lid, **prev, markdown="overwrite")
    assert lines.document(lid)["draft"] == "external"
    assert "external" not in str(call(lines, a, "get_rules"))
    assert "external" not in str(lines.export(lid))
    act(lines, "save_rules", lid, **revision(lines, lid), markdown="private draft")
    assert "private draft" not in str(call(lines, b, "get_rules"))
    assert "private draft" not in str(lines.state(lid))
    args = fields(line_id=lid, **revision(lines, lid), markdown="published")
    assert lines.admin("publish_rules", args) == lines.admin("publish_rules", args)
    assert act(lines, "restore_rules", lid, restore_version=1, **revision(lines, lid))["published"] == 3
    assert doc.read_text("utf8") == rules.DEFAULT
    assert lines.document(lid, 2)["selected"]["markdown"] == "published"
    assert lines.document(lid)["current"]["restored_from"] == 1
    edit(lines, "end_line", lid)
    assert lines.document(lid)["read_only"] and "draft" not in lines.document(lid)
    assert "private draft" not in str(lines.export(lid))
    assert [r["version"] for r in lines.export(lid)["rules_history"]] == [1, 2, 3]
    with pytest.raises(Rejected):
        call(lines, a, "get_rules")
    new = act(
        lines, "create_line", name="复用原聊天", endpoints={"codex": a.target, "antigravity": b.target}
    )["line_id"]
    assert new != lid and lines.state(new)["rules"]["received"] == {}
    assert call(lines, a, "get_rules")["rules"]["markdown"] == rules.DEFAULT
    assert "published" not in call(lines, b, "get_rules")["rules"]["markdown"]
    edit(lines, "archive_line", lid, archived=True)
    assert Lines(up.open()).document(lid)["selected"]["version"] == 3
    edit(lines, "delete_line", lid)
    assert not doc.exists() and (up.layout.line_dir(new) / RULES).exists()


def test_race_restricted_files_and_no_privilege_escalation(group):
    up, lines, lid, _, _ = group
    assert not set(rules.ACTIONS) & COMMANDS.keys()
    assert "get_rules" in COMMANDS
    with pytest.raises(Rejected):
        call(lines, endpoint("codex"), "get_rules")
    for text in ["acl_" + "x" * 43, "a" * 12001, "  "]:
        with pytest.raises(Rejected):
            publish(lines, lid, text)
    prev = revision(lines, lid)
    with pytest.raises(Rejected, match="委员长"):
        lines.admin(
            "publish_rules",
            fields(line_id=lid, **prev, markdown="not allowed"),
            operator=Principal("member", "codex"),
        )

    def save(text):
        try:
            return act(lines, "publish_rules", lid, **prev, markdown=text)["published"]
        except Rejected:
            return None

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(save, ["one", "two"])).count(2) == 1
    file = up.layout.line_dir(lid) / RULES
    now = lines.document(lid)["current"]
    file.write_bytes(b"\xff\x00")
    bad = lines.document(lid)
    assert bad["read_only"] and bad["current"] == now and bad["file_error"]


def test_http_document_is_owner_only_and_mcp_never_accepts_target(tmp_path, monkeypatch):
    from committee.clients import desktop

    with serve(tmp_path / "workspace", managed=True) as (team, client):
        a, b = endpoint("codex"), endpoint("antigravity")
        lid = (
            client.post(
                "/api/create_line",
                json=fields(name="记录", endpoints={"codex": a.target, "antigravity": b.target}),
            )
            .raise_for_status()
            .json()["line_id"]
        )
        path = "/api/lines/" + lid + "/rules"
        assert client.get(path, headers={"Authorization": ""}).status_code == 401
        doc = client.get(path).raise_for_status().json()
        assert doc["draft"] == doc["current"]["markdown"]
        monkeypatch.setattr(desktop, "client_type", lambda *_: "codex")

        def mcp(name, **kwargs):
            req = dict(
                jsonrpc="2.0",
                id=1,
                method="tools/call",
                params=dict(name=name, arguments=fields(**kwargs), _meta={"threadId": a.target}),
            )
            return (
                client.post(
                    "/mcp",
                    headers={"Authorization": "", "Accept": "application/json, text/event-stream"},
                    json=req,
                )
                .raise_for_status()
                .json()["result"]
            )

        assert mcp("get_rules", line_id=lid)["isError"]
        assert mcp("publish_rules", markdown="unauthorized")["isError"]
        reply = mcp("get_rules")
        assert reply["structuredContent"]["rules"]["markdown"] == doc["current"]["markdown"]
        assert not any(p in json.dumps(reply) for p in (a.target, b.target, "draft_hash"))
