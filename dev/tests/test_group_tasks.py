"""Grouped task scopes, using isolated databases and synthetic native chat identities."""

from itertools import permutations

import pytest

from committee.errors import Rejected
from dev.tests.test_lines import act, call, directory, endpoint, pair
from dev.tests.test_seats import seat, takeover

SPEC = {"title": "窗口对照", "instruction": "只核对所给样本", "acceptance": ["报告差值"]}


def add(lines, lid, adapter):
    chat = endpoint(adapter)
    request = call(lines, chat, "connect", line_name="Task groups", add=True)
    act(lines, "decide_link", lid, proposal=request["proposal"], approve=True, auto=False)
    return call(lines, chat, "sync")["agent_id"], chat


def appoint(lines, lid, name):
    state = lines.state(lid)
    member = next(m for m in state["members"] if m["agent_id"] == name)
    group = next(g for g in state["groups"] if g["group_id"] == member["adapter"])
    return act(
        lines,
        "appoint_head",
        lid,
        agent_id=name,
        expected_revision=group["head_revision"],
        **{k: member[k] for k in ("epoch", "binding_id", "generation")},
    )


def create(lines, lid, assignee, reviewer, **options):
    out = act(lines, "create_task", lid, to=assignee, reviewer=reviewer, **SPEC, **options)
    return {"task_id": out["task_id"], "version": out["version"]}


def delegate(lines, actor, parent, recipient):
    out = call(
        lines,
        actor,
        "delegate_task",
        to=recipient,
        parent_task_id=parent["task_id"],
        parent_version=parent["version"],
        **SPEC,
    )
    return {"task_id": out["task_id"], "version": out["version"]}


def details(lines, actor, ref):
    return call(lines, actor, "get_task", task_id=ref["task_id"])


def submit(lines, actor, ref):
    return call(
        lines,
        actor,
        "submit_result",
        **ref,
        summary="仅限本版的成果",
        artifacts=["internal/run-1"],
        evidence=["完成两次基线验证"],
    )


@pytest.fixture
def expanded(tmp_path):
    lines = directory(tmp_path)
    lid, c, a = pair(lines, "Task groups")
    c2, second = add(lines, lid, "codex")
    a2, other = add(lines, lid, "antigravity")
    return lines, lid, c, a, c2, second, a2, other


def test_task_matrix_only_assignee_and_reviewer_receive_events(expanded):
    lines, lid, _, _, c2, _, a2, _ = expanded
    c3, _ = add(lines, lid, "codex")
    a3, _ = add(lines, lid, "antigravity")
    codex, gravity = {"codex", c2, c3}, {"antigravity", a2, a3}
    expected = {}
    for assignee, reviewer in permutations(sorted(codex | gravity), 2):
        peers = {assignee, reviewer}
        if peers <= codex or peers <= gravity or peers == {"codex", "antigravity"}:
            ref = create(lines, lid, assignee, reviewer)
            expected[ref["task_id"]] = peers
        else:
            with pytest.raises(Rejected, match="跨组"):
                create(lines, lid, assignee, reviewer)
    state = lines.state(lid)
    assert len(state["tasks"]) == len(state["versions"]) == len(expected) == 14
    by_message = {m["id"]: m["task_id"] for m in state["messages"]}
    assert len(state["deliveries"]) == 28
    assert not any(m["audience"] == "all" for m in state["messages"])
    for item in state["deliveries"]:
        expected[by_message[item["message_id"]]].remove(item["recipient"])
    assert all(not people for people in expected.values())


def test_delegation_does_not_disclose_parent_or_siblings(expanded):
    lines, lid, c, a, c2, second, a2, other = expanded
    root = create(lines, lid, "codex", "antigravity")
    child = delegate(lines, c, root, c2)
    sibling = delegate(lines, a, root, a2)
    for person, hidden in ((second, root), (second, sibling), (other, child), (a, child)):
        with pytest.raises(Rejected, match="不可见"):
            details(lines, person, hidden)
    private = details(lines, second, child)
    assert private["parent_id"] is private["parent_version"] is private["depth"] is None
    assert details(lines, c, child)["parent_id"] == root["task_id"]
    assert [t["id"] for t in call(lines, second, "sync")["current_tasks"]] == [child["task_id"]]
    with pytest.raises(Rejected):
        delegate(lines, second, child, "antigravity")
    with pytest.raises(Rejected):
        delegate(lines, c, root, a2)
    with pytest.raises(Rejected):
        delegate(lines, second, root, "codex")
    assert len(lines.state(lid)["tasks"]) == 3
    call(lines, second, "respond_task", **child, decision="accept")
    result = submit(lines, second, child)
    with pytest.raises(Rejected):
        call(
            lines,
            a,
            "review_result",
            **child,
            result_id=result["result_id"],
            verdict="pass",
            comment="!",
        )
    assert details(lines, c, child)["results"][0]["id"] == result["result_id"]
    assert all(m["task_id"] == sibling["task_id"] for m in call(lines, other, "read_inbox")["messages"])


def test_task_chats_are_scoped_and_still_require_approval(expanded):
    lines, lid, c, a, c2, second, _, _ = expanded
    act(lines, "set_approval_mode", lid, mode="manual", expected_revision=0)
    ref = create(lines, lid, c2, "codex")
    call(lines, second, "respond_task", **ref, decision="accept")
    allowed = call(lines, second, "send_message", to="codex", to_type="member", body="内部问题", **ref)
    assert allowed["delivery_status"] == "pending_approval"
    for actor, name in ((c, "antigravity"), (a, "codex"), (second, "all")):
        with pytest.raises(Rejected):
            call(lines, actor, "send_message", to=name, body="范围外正文", **ref)
    with pytest.raises(Rejected):
        act(lines, "send", lid, to="antigravity", body="范围外正文", **ref)
    assert "范围外正文" not in str(lines.state(lid))
    assert not call(lines, a, "read_inbox")["messages"]
    messages = call(lines, c, "read_inbox")["messages"]
    assert {m["kind"] for m in messages} == {"task", "response"}
    act(lines, "decide_message", lid, message_id=allowed["message_id"], approve=True)
    [chat] = call(lines, c, "read_inbox")["messages"]
    assert chat["body"] == "内部问题"
    reply = call(lines, c, "reply", reply_to=chat["id"], version=1, body="内部回复")
    assert reply["delivery_status"] == "pending_approval"


def test_result_job_and_dependency_are_private_per_version(expanded, tmp_path):
    lines, lid, c, a, c2, second, _, _ = expanded
    old = create(lines, lid, "codex", "antigravity")
    call(lines, c, "respond_task", **old, decision="accept")
    call(lines, c, "record_job", **old, state="ended", job_id="proof", ref="内部证据")
    posted = submit(lines, c, old)
    call(
        lines,
        a,
        "review_result",
        **old,
        result_id=posted["result_id"],
        verdict="dispute",
        comment="旧结论",
    )
    act(lines, "reassign", lid, **old, to="codex", reviewer=c2)
    lines = directory(tmp_path)
    current = details(lines, second, old)
    assert current["version"] == 2 and not current["results"] and not current["jobs"]
    assert details(lines, c, old)["results"][0]["comment"] == "旧结论"
    assert details(lines, c, old)["jobs"][0]["ref"] == "内部证据"
    with pytest.raises(Rejected):
        details(lines, a, old)
    dependency = create(lines, lid, "codex", "antigravity")
    revised = {**old, "version": 2}
    call(lines, c, "respond_task", **revised, decision="accept")
    call(
        lines,
        c,
        "respond_task",
        **revised,
        decision="wait",
        reason="等待",
        wait_for=dependency["task_id"],
    )
    assert details(lines, c, old)["wait_for"] == dependency["task_id"]
    assert details(lines, second, old)["wait_for"] is None


def test_cross_group_task_requires_reappointment_after_aba_but_local_work_does_not(expanded):
    lines, lid, c, a, c2, second, _, _ = expanded
    old = create(lines, lid, "codex", "antigravity")
    local = create(lines, lid, "codex", c2)
    call(lines, c, "respond_task", **old, decision="accept")
    expected = {g["group_id"]: g["head_revision"] for g in lines.state(lid)["groups"]}
    appoint(lines, lid, c2)
    assert details(lines, c, old)["needs_reassignment"]
    with pytest.raises(Rejected):
        details(lines, second, old)
    with pytest.raises(Rejected):
        submit(lines, c, old)
    call(lines, c, "respond_task", **local, decision="accept")
    submit(lines, c, local)
    appoint(lines, lid, "codex")
    assert details(lines, a, old)["needs_reassignment"]
    with pytest.raises(Rejected):
        submit(lines, c, old)
    with pytest.raises(Rejected):
        call(lines, c, "record_job", **old, state="running", job_id="stale", ref="无权启动")
    with pytest.raises(Rejected):
        create(lines, lid, "codex", "antigravity", expected_heads=expected)
    assert len(lines.state(lid)["tasks"]) == 2
    act(lines, "reassign", lid, **old, to="codex", reviewer="antigravity")
    assert not details(lines, c, old).get("needs_reassignment")
    call(lines, c, "respond_task", task_id=old["task_id"], version=2, decision="accept")


def test_replacement_does_not_inherit_the_previous_members_work(expanded):
    lines, lid, c, _, c2, second, _, _ = expanded
    ref = create(lines, lid, c2, "codex")
    cancel = create(lines, lid, c2, "codex")
    call(lines, second, "respond_task", **ref, decision="accept")
    submit(lines, second, ref)
    target = seat(lines, lid, c2)
    new = endpoint("codex")
    join = call(lines, new, "connect", replace=True, member_id=c2, line_name="Task groups")
    act(lines, "replace_seat", lid, **target, proposal=join["proposal"])
    assert not takeover(lines, new)["current_tasks"]
    with pytest.raises(Rejected):
        details(lines, new, ref)
    with pytest.raises(Rejected):
        act(lines, "revise", lid, **ref, acceptance=["沿用旧分工"])
    with pytest.raises(Rejected):
        create(lines, lid, c2, "codex", expected_seats={c2: target["generation"]})
    assert details(lines, c, ref)["needs_reassignment"]
    assert act(lines, "cancel", lid, **cancel)["unnotified"] == [c2]
    assert not call(lines, new, "read_inbox")["messages"]
    act(lines, "reassign", lid, **ref, to=c2, reviewer="codex")
    fresh = details(lines, new, ref)
    assert fresh["version"] == 2 and not fresh["results"]
    assert len(details(lines, c, ref)["results"]) == 1


def test_expand_freezes_existing_people_and_allows_chair_cleanup(tmp_path):
    lines = directory(tmp_path)
    lid, c, a = pair(lines, "Task groups")
    ref = create(lines, lid, "codex", "antigravity")
    call(lines, c, "respond_task", **ref, decision="accept")
    c2, second = add(lines, lid, "codex")
    assert not call(lines, second, "sync")["current_tasks"]
    with pytest.raises(Rejected):
        details(lines, second, ref)
    assert details(lines, a, ref)["state"] == "running"
    appoint(lines, lid, c2)
    with pytest.raises(Rejected):
        submit(lines, c, ref)
    call(lines, c, "hold_self")
    done = act(lines, "cancel", lid, **ref)
    assert done["unnotified"] == ["codex"] and done["state"] == "cancelled"
    assert not call(lines, second, "read_inbox")["messages"]


def test_cross_group_replay_cannot_route_queued_or_unapproved_work_through_a_new_term(expanded):
    lines, lid, c, a, c2, _, _, _ = expanded
    act(lines, "set_approval_mode", lid, mode="manual", expected_revision=0)
    ref = create(lines, lid, "codex", "antigravity")
    consent = {**ref, "decision": "accept", "request_id": "same-acceptance"}
    receipt = call(lines, c, "respond_task", **consent)
    draft = call(lines, c, "send_message", **ref, to="antigravity", to_type="member", body="核实")
    appoint(lines, lid, c2)
    appoint(lines, lid, "codex")
    before = lines.state(lid)
    assert call(lines, c, "respond_task", **consent) == receipt
    assert not call(lines, a, "read_inbox", only=receipt["message_id"])["messages"]
    with pytest.raises(Rejected):
        act(lines, "decide_message", lid, message_id=draft["message_id"], approve=True)
    repair = {"agent_id": "antigravity", "message_id": receipt["message_id"]}
    with pytest.raises(Rejected, match="权限"):
        act(lines, "resolve_delivery", lid, choice="requeue", **repair)
    after = lines.state(lid)
    assert after["messages"] == before["messages"] and after["deliveries"] == before["deliveries"]
    assert (
        act(lines, "resolve_delivery", lid, choice="discard", **repair)["delivery_status"] == "invalid"
    )


def test_reassignment_during_resume_is_atomic_and_checks_new_reviewer(expanded):
    lines, lid, _, _, c2, member, a2, _ = expanded
    task = create(lines, lid, c2, "codex")
    held = call(lines, member, "hold_self")
    options = {
        "agent_id": c2,
        "epoch": held["epoch"],
        "choice": "reassign",
        "expected_revision": lines.state(lid)["revision"],
    }
    with pytest.raises(Rejected, match="跨组"):
        act(lines, "resume", lid, **options, to=a2)
    with pytest.raises(Rejected, match="接管"):
        details(lines, member, task)
    assert lines.state(lid)["tasks"][0]["version"] == 1
    act(lines, "resume", lid, **options, to="codex")
    current = call(lines, member, "sync")["current_tasks"]
    assert [(m["assignee"], m["reviewer"], m["version"]) for m in current] == [("codex", c2, 2)]
