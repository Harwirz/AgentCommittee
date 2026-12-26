"""Exercise the desktop committee controls using synthetic local conversations."""

from types import SimpleNamespace

import pytest

from committee import mail
from committee.clients import desktop
from dev.tests import test_browser
from dev.tests.support import fields, serve
from dev.tests.test_lines import call, endpoint

pytestmark = pytest.mark.browser
browser = test_browser.browser


@pytest.fixture()
def committee(tmp_path, browser, monkeypatch):
    driver = SimpleNamespace(channels=lambda: {}, tick=lambda: None, close=lambda: None)
    with serve(tmp_path / "groups.db", managed=True, driver=driver) as (owner, client):
        c1, a1 = endpoint("codex"), endpoint("antigravity")
        request = fields(
            name="研究", endpoints={c1.source: c1.target, a1.source: a1.target}, auto=False
        )
        line = client.post("/api/create_line", json=request).raise_for_status().json()["line_id"]
        [team] = driver.teams()
        for actor in (c1, a1):
            call(team, actor, "get_rules")
        page, errors = test_browser.login(browser, owner, client)
        page.set_default_timeout(9000)
        page.evaluate(
            "Object.defineProperty(navigator,'clipboard',{value:{writeText:t=>window.copied=t}})"
        )

        def join(who):
            monkeypatch.setattr(desktop, "identify", lambda *_: who)
            response = client.post(
                "/mcp",
                headers={"Authorization": "", "Accept": "application/json, text/event-stream"},
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "connect", "arguments": fields(line_name="研究", add=True)},
                },
            ).raise_for_status()
            assert response.json()["result"]["structuredContent"]["status"] == "pending"
            card = page.locator("#proposals article").filter(has_text=who.target[-8:])
            card.get_by_role("button", name="确认入组").click()
            card.wait_for(state="detached")
            assert who.target not in page.content()
            call(team, who, "get_rules")
            info = call(team, who, "sync")
            return info["agent_id"]

        try:
            yield page, team, c1, a1, join, client, line
            assert not errors
        finally:
            page.close()


def action(page, name, key):
    return page.locator(f'#members [data-act="{name}"][data-id="{key}"]')


def confirm(page):
    page.locator("#editor button[type=submit]").click()
    page.locator("#dialog").wait_for(state="hidden")


def rename(page, key, text):
    action(page, "member", key).click()
    page.locator("#editor [data-act=renameMember]").click()
    page.locator("#editor [name=alias]").fill(text)
    confirm(page)


def appoint(page, key):
    action(page, "member", key).click()
    page.locator("#editor [data-act=appointHead]").click()
    confirm(page)


def test_monitor_scope_and_private_drafts(committee):
    page, team, c1, a1, join, *_ = committee
    action(page, "addMember", "codex").click()
    confirm(page)
    assert "add=true" in page.evaluate("window.copied") and "研究" in page.evaluate("window.copied")
    c2, a2 = endpoint("codex"), endpoint("antigravity")
    c, a = join(c2), join(a2)
    assert c != c1.source and a != a1.source
    assert page.locator("#roomState").inner_text() == "已连接"
    rename(page, c, "实验")
    rename(page, a, "实验")
    for who, to, text in [(c1, c, "组内甲"), (a1, a, "组内乙"), (c1, a1.source, "跨组甲乙")]:
        call(team, who, "send_message", to=to, to_type="member", body=text)
    page.locator("#feed").get_by_text("跨组甲乙", exact=True).wait_for()
    page.select_option("#recipient", c)
    page.fill("#body", "仅给 C2")
    height = page.locator("#feed").bounding_box()["height"]
    for scope, text in (("codex", "组内甲"), ("antigravity", "组内乙"), ("cross", "跨组甲乙")):
        page.select_option("#discussionFilter", scope)
        assert page.locator("#feed .message p").all_text_contents() == [text]
        assert page.input_value("#recipient") == c
        assert page.input_value("#body") == "仅给 C2"
        assert page.locator("#feed").bounding_box()["height"] == height
    page.select_option("#recipient", "heads")
    assert page.input_value("#body") == ""
    page.fill("#body", "给两位组长")
    action(page, "direct", c).click()
    assert page.input_value("#body") == "仅给 C2"
    assert not page.locator("#feed .message").count()
    page.click("#compose [type=submit]")
    page.locator("#feed").get_by_text("仅给 C2", exact=True).wait_for()
    assert team.state()["messages"][-1]["audience"] == c
    action(page, "direct", a).click()
    assert "仅给 C2" not in page.inner_text("#feed")
    assert page.input_value("#body") == ""
    page.fill("#body", "仅给 A2")
    page.click("#backToLine")
    assert page.input_value("#body") == "给两位组长"
    assert page.input_value("#discussionFilter") == "cross"
    assert page.input_value("#recipient") == "heads"
    action(page, "direct", a).click()
    assert page.input_value("#body") == "仅给 A2"
    page.click("#backToLine")
    page.click("#rulesTab")
    page.locator(".rulePaper").wait_for()
    assert not page.locator("#feed").is_visible()
    assert "Codex" in page.inner_text("#currentRecipients")
    page.click("[data-filter=all]")
    assert page.input_value("#body") == "给两位组长"
    assert not page.locator("#feed script").count()


def test_historical_aliases_and_reconfirm_head_drafts(committee):
    page, team, c1, a1, join, *_ = committee
    c2 = endpoint("codex")
    c = join(c2)
    rename(page, c, "独立复核")
    call(team, c2, "send_message", to=c1.source, to_type="member", body="保留当时署名")
    old = page.locator("#feed .message").filter(has_text="保留当时署名")
    old.wait_for()
    rename(page, c, "<b>新别名</b>")
    assert "独立复核" in old.inner_text() and "新别名" not in old.inner_text()
    assert not page.locator("#members b b").count()
    assert page.input_value("#recipient") == "heads"
    page.fill("#body", "请核实收件人")
    appoint(page, c)
    send = page.locator("#compose [type=submit]")
    send.click()
    page.locator("#modalTitle").filter(has_text="收件对话已变化").wait_for()
    assert "委员2" in page.inner_text("#dialog")
    assert not page.locator("#dialog b b").count()
    page.keyboard.press("Escape")
    assert page.input_value("#body") == "请核实收件人"
    appoint(page, c1.source)
    send.click()
    page.locator("#modalTitle").filter(has_text="收件对话已变化").wait_for()
    confirm(page)
    page.locator("#feed").get_by_text("请核实收件人", exact=True).wait_for()
    result = team.state()["messages"][-1]
    assert result["audience"] == "heads"
    assert set(result["recipient_labels"]) == {c1.source, a1.source}
    page.select_option("#recipient", c)
    page.fill("#body", "只发给本人")
    appoint(page, c)
    send.click()
    page.locator("#feed").get_by_text("只发给本人", exact=True).wait_for()
    assert team.state()["messages"][-1]["audience"] == c
    page.click("#lineInfo [data-act=lineMenu]")
    page.click("#editor [data-act=seatLog]")
    assert all(word in page.inner_text("#dialog") for word in ("委任组长", "修改别名", "接入委员"))
    assert "<b>新别名</b>" in page.inner_text("#dialog")
    assert not any(w.target in page.content() for w in (c1, c2, a1))


def test_pause_keeps_address_and_requires_rechecking_the_draft(committee):
    page, team, c1, _a1, join, *_ = committee
    who = endpoint("codex")
    c = join(who)
    draft = "仍是同一个人，也要核对恢复后的接线"
    send = page.locator("#compose [type=submit]")
    page.select_option("#recipient", c)
    page.fill("#body", draft)
    before = next(m for m in team.state()["members"] if m["agent_id"] == c)
    action(page, "member", c).click()
    page.locator("#editor [data-act=pauseLink]").click()
    confirm(page)
    page.locator("#members").get_by_text("接线已暂停").wait_for()
    assert send.is_disabled() and page.input_value("#body") == draft
    action(page, "member", c).click()
    assert not page.locator("#editor [data-act=appointHead]").count()
    page.locator("#editor").get_by_role("button", name="恢复接线").click()
    confirm(page)
    after = next(m for m in team.state()["members"] if m["agent_id"] == c)
    assert before["binding_id"] == after["binding_id"] and before["member_no"] == after["member_no"]
    assert before["native"]["turn_mode"] == after["native"]["turn_mode"]
    assert after["link_revision"] == before["link_revision"] + 2
    send.click()
    page.locator("#modalTitle").filter(has_text="收件对话已变化").wait_for()
    with page.expect_request("**/api/send") as sent:
        confirm(page)
    assert sent.value.post_data_json["expected_links"] == {c: after["link_revision"]}
    assert call(team, who, "read_inbox")["messages"][0]["body"] == draft
    assert not call(team, c1, "read_inbox")["messages"]
    page.select_option("#recipient", "heads")
    action(page, "member", c1.source).click()
    page.locator("#editor [data-act=pauseLink]").click()
    assert "组长暂停" in page.inner_text("#editor")
    confirm(page)
    assert send.is_disabled()
    page.click("#lineInfo [data-act=lineMenu]")
    page.click("#editor [data-act=seatLog]")
    assert all(word in page.inner_text("#editor") for word in ("暂停接线", "恢复接线"))


def test_group_disclosure_and_task_picker(committee):
    page, team, c1, a1, join, *_ = committee
    c = join(endpoint("codex"))
    a = join(endpoint("antigravity"))
    extra = join(endpoint("codex"))
    join(endpoint("antigravity"))
    assert page.locator("#members .member").count() == 6
    toggle = action(page, "toggleGroup", c1.source)
    toggle.click()
    assert not action(page, "member", c).is_visible()
    assert action(page, "member", a).is_visible()
    page.reload()
    page.locator("#workspace").wait_for()
    assert not action(page, "member", c).is_visible()
    assert action(page, "member", a).is_visible()
    page.click("#newTask")
    page.fill("#editor [name=title]", "检查时间窗口")
    page.fill("#editor [name=instruction]", "读取原报告")
    page.fill("#editor [name=acceptance]", "列出证据")
    page.select_option("#editor [name=to]", c)
    reviewer = page.locator("#editor [name=reviewer]")
    assert set(reviewer.locator("option").evaluate_all("rows=>rows.map(r=>r.value)")) == {
        c1.source,
        extra,
    }
    page.select_option("#editor [name=to]", c1.source)
    reviewer.select_option(a1.source)
    with page.expect_request("**/api/create_task") as request:
        confirm(page)
    payload = request.value.post_data_json
    assert set(payload["expected_heads"]) == {a1.source, c1.source}
    assert set(payload["expected_seats"]) == {a1.source, c1.source}
    assert set(payload["expected_links"]) == {a1.source, c1.source}
    assert team.state()["tasks"][0]["title"] == "检查时间窗口"
    options = page.locator("#recipient option")
    assert set(options.evaluate_all("rows=>rows.map(r=>r.value)")) == {c1.source, a1.source}
    for width in (1440, 1280, 1024):
        page.set_viewport_size({"width": width, "height": 780})
        assert page.evaluate("""[...document.querySelectorAll('#right,#center,#bar,#feed,#members,#discuss')]
            .every(el=>el.scrollWidth<=el.clientWidth+1)""")


def test_long_line_keeps_navigation_and_old_audience_separate(committee):
    page, team, c1, _a1, join, *_ = committee
    page.fill("#body", "原来的全组草稿")
    c2 = join(endpoint("codex"))
    assert page.input_value("#recipient") == "heads"
    assert page.input_value("#body") == "原来的全组草稿"
    page.click("#compose [type=submit]")
    page.locator("#modalTitle").filter(has_text="收件对话已变化").wait_for()
    page.keyboard.press("Escape")
    assert not team.state()["messages"]
    # These represent preexisting, settled records on the isolated test line.
    # Neither reading nor filtering them may create new native notifications.
    with team.store.transaction() as db:
        now = team.clock()
        for i in range(510):
            mail.enqueue(db, now, c1.source, c2, f"组内试验 {i:03}", to_type="member")
        prior = mail.enqueue(db, now, "leader", c2, "无法确认收件人的旧记录", to_type="member")
        db.execute(
            """UPDATE message_routes SET recipient_label=NULL,recipient_no=NULL
               WHERE message_id=?""",
            (prior["message_id"],),
        )
        mail.enqueue(db, now, "leader", c2, "只给本人查看", to_type="member")
        db.execute(
            """UPDATE delivery SET state='acked',acked_at=?,claimed_at=?,
               generation=(SELECT generation FROM members WHERE id=recipient),
               epoch=(SELECT epoch FROM members WHERE id=recipient)""",
            (now, now),
        )
        team.store.changed(db)

    page.locator("#feed").get_by_text("只给本人查看", exact=True).wait_for()
    assert page.locator("#feed .message").count() == 80
    page.click("#discuss [data-act=find]")
    page.fill("#findMessage", "无法确认收件人")
    assert page.locator("#feed .message").count() == 1
    page.fill("#findMessage", "")
    page.select_option("#discussionFilter", c1.source)
    page.click("#feed [data-act=more]")
    assert page.locator("#feed .message").count() == 160
    page.eval_on_selector("#feed", "el=>el.scrollTop=100")
    page.select_option("#discussionFilter", "cross")
    assert not page.locator("#feed .message").count()
    page.select_option("#discussionFilter", c1.source)
    assert page.locator("#feed .message").count() == 160
    assert page.eval_on_selector("#feed", "el=>el.scrollTop") == 100
    action(page, "direct", c2).click()
    assert page.locator("#feed .message p").all_text_contents() == ["只给本人查看"]
    assert page.input_value("#body") == ""
    page.click("#backToLine")
    assert page.locator("#feed .message").count() == 160
    assert page.eval_on_selector("#feed", "el=>el.scrollTop") == 100
    assert page.input_value("#body") == "原来的全组草稿"
    assert page.input_value("#discussionFilter") == c1.source
    assert page.locator("#findMessage").is_visible()
    rename(page, c2, "完整复核")
    assert page.locator("#feed .message").count() == 160
    with team.store.transaction(write=False) as db:
        assert not db.execute("SELECT count(*) FROM native_wakes").fetchone()[0]
