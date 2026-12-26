"""Chair workflow in an isolated browser, with synthetic native chats and no desktop driver."""

from types import SimpleNamespace

import pytest

from committee.clients import desktop
from committee.errors import Rejected
from dev.tests import test_browser
from dev.tests.support import fields, serve
from dev.tests.test_lines import call, endpoint
from dev.tests.test_native import member_info
from dev.tests.test_seats import receive, takeover

pytestmark = pytest.mark.browser
browser = test_browser.browser


@pytest.fixture
def console(browser, tmp_path, monkeypatch):
    driver = SimpleNamespace(channels=lambda: {}, tick=lambda: None, close=lambda: None)
    with serve(tmp_path / "seats.db", managed=True, driver=driver) as (team, leader):
        a, b = endpoint("codex"), endpoint("antigravity")
        request = fields(
            name="Research", endpoints={a.source: a.target, b.source: b.target}, auto=False
        )
        lid = leader.post("/api/create_line", json=request).raise_for_status().json()["line_id"]
        [channel] = driver.teams()
        for actor in (a, b):
            call(channel, actor, "get_rules")
        page, errors = test_browser.login(browser, team, leader)

        def propose(who, *, replace):
            monkeypatch.setattr(desktop, "identify", lambda *_: who)
            params = {"name": "connect", "arguments": fields(line_name="Research", replace=replace)}
            response = leader.post(
                "/mcp",
                headers={"Authorization": "", "Accept": "application/json, text/event-stream"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params},
            ).raise_for_status()
            proposal = response.json()["result"]["structuredContent"]
            assert proposal["status"] == "pending" and "candidates" not in proposal
            card = page.locator("#proposals article").filter(has_text=who.target[-8:])
            card.wait_for()
            assert who.target not in page.content()
            card.locator("[data-act=approveLink]").click()
            page.locator("#dialog[open]").wait_for()
            return card

        try:
            yield page, channel, lid, a, b, propose
            assert not errors
        finally:
            page.close()


def test_chair_confirms_successor_and_reviews_late_answer(console):
    page, channel, lid, a, b, propose = console
    c = endpoint("codex")
    before = call(channel, a, "send_message", to=b.source, body="复核第 4 版")["message_id"]
    receive(channel, b, before)
    extra = call(channel, b, "send_message", to=a.source, body="未选中的其他已阅记录")["message_id"]
    receive(channel, a, extra)
    page.locator("#feed").get_by_text("复核第 4 版", exact=True).wait_for()
    page.click("#members [data-act=member][data-id=codex]")
    dialog = page.locator("#dialog")
    assert not dialog.locator("[data-act=endLine]").count()
    dialog.locator("[data-act=replaceSeat]").click()
    assert "Research" in dialog.inner_text() and "接替" in dialog.inner_text()
    page.keyboard.press("Escape")
    card = propose(c, replace=True)
    for actor in (a, c):
        assert actor.target[-8:] in dialog.inner_text()
        assert actor.target not in page.content()
    assert call(channel, a, "sync")
    with pytest.raises(Rejected):
        call(channel, c, "sync")
    reason = "进入新阶段 <em>独立复核</em>"
    summary = "只读核对原稿，等待对方的评审意见。"
    dialog.locator("details.seatPicker > summary").click()
    dialog.locator("input[name=reason]").fill(reason)
    dialog.locator("textarea[name=summary]").fill(summary)
    assert dialog.locator("#seatRefs input:checked").count() == 0
    dialog.locator("#seatFind").fill("复核第 4 版")
    dialog.locator("#seatRefs input").click()
    assert dialog.locator("#seatRefs input:checked").input_value() == before
    assert not dialog.locator("input[name=confirm]").count()
    dialog.locator("#editor [type=submit]").click()
    card.wait_for(state="detached")
    dialog.wait_for(state="hidden")
    assert page.locator("#lines [aria-current=page]").get_attribute("data-id") == lid
    with pytest.raises(Rejected):
        call(channel, a, "sync")
    handoff = call(channel, c, "sync")["handoff"]
    assert handoff["summary"] == summary
    assert [r["id"] for r in handoff["references"]] == [before]
    assert reason not in str(handoff)
    takeover(channel, c)
    answer = call(channel, b, "reply", reply_to=before, body="原稿核对完成")["message_id"]
    assert not call(channel, c, "read_inbox", only=answer)["messages"]
    late = page.locator(f'#feed [data-message="{answer}"]')
    late.get_by_text("待交接", exact=True).wait_for()
    assert not page.locator("#manual").is_visible()
    late.locator("[data-act=delivery]").click()
    assert "待交接" in dialog.inner_text()
    page.keyboard.press("Escape")
    page.click("[data-act=seatInbox][data-id=codex]")
    assert "原稿核对完成" in dialog.inner_text()
    dialog.locator("[data-act=forwardSeatMail]").click()
    dialog.locator("#editor [type=submit]").click()
    dialog.wait_for(state="hidden")
    assert receive(channel, c, answer)["reply_to"] == before
    assert not page.locator("#lineInfo [data-act=seatLog], #lineInfo [data-act=endLine]").count()
    page.click("#lineInfo [data-act=lineMenu]")
    assert dialog.get_by_role("button", name="解绑整条连线").count() == 1
    dialog.get_by_role("button", name="成员变更日志").click()
    assert "委员2" in dialog.inner_text()
    assert "交给接任者" in dialog.inner_text()
    assert reason in dialog.inner_text()
    assert not dialog.locator("em").filter(has_text="独立复核").count()
    for actor in (a, c):
        assert actor.target[-8:] in dialog.inner_text()
        assert actor.target not in page.content()
    page.keyboard.press("Escape")
    new = call(channel, c, "send_message", to=b.source, body="第 5 版只读复核")["message_id"]
    page.locator(f'#feed [data-message="{new}"]').wait_for()
    assert "委员1" in page.locator(f'[data-message="{before}"] .msgHead').inner_text()
    assert "委员2" in page.locator(f'[data-message="{new}"] .msgHead').inner_text()
    assert "Codex 委员2" in page.locator("#members").inner_text()
    assert page.locator("#feed .seatNotice").filter(has_text="已更换对话").is_visible()


def test_line_menu_views_only_the_requested_history_without_switching(console):
    page, _, lid, a, b, _ = console
    page.click("#left [data-act=newLine]")
    dialog = page.locator("#dialog")
    dialog.locator("[name=name]").fill("New line")
    dialog.locator("#editor [type=submit]").click()
    dialog.wait_for(state="hidden")
    page.locator("#lineInfo .lineTitle").filter(has_text="New line").wait_for()
    page.click("[data-filter=all]")
    page.fill("#body", "当前线草稿")
    page.locator(f'#lines [data-act=lineMenu][data-id="{lid}"]').click()
    dialog.locator("[data-act=seatLog]").click()
    dialog.locator(".seatHistory").wait_for()
    assert "Research" in dialog.inner_text()
    for actor in (a, b):
        assert actor.target[-8:] in dialog.inner_text()
    page.keyboard.press("Escape")
    assert "New line" in page.locator("#lineInfo .lineTitle").inner_text()
    assert page.input_value("#body") == "当前线草稿"
    page.click("#lineInfo [data-act=lineMenu]")
    dialog.locator("[data-act=seatLog]").click()
    assert "暂无成员变更记录" in dialog.inner_text()
    assert a.target[-8:] not in dialog.inner_text()


def test_mobile_releases_one_seat_and_reuses_original_line(console):
    page, channel, lid, a, b, propose = console
    page.set_viewport_size({"width": 390, "height": 844})
    page.click("#mobile [data-panel=right]")
    page.click("#members [data-act=member][data-id=antigravity]")
    dialog = page.locator("#dialog")
    dialog.locator("[data-act=releaseSeat]").click()
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    dialog.locator("details.seatPicker > summary").click()
    dialog.locator("input[name=reason]").fill("轮换复核人员")
    dialog.locator("textarea[name=summary]").fill("只核对第 4 版")
    dialog.locator("input[name=confirm]").check()
    dialog.locator("#editor [type=submit]").click()
    dialog.wait_for(state="hidden")
    with pytest.raises(Rejected):
        call(channel, b, "sync")
    pending = call(channel, a, "send_message", to=b.source, body="空席期间的文件")["message_id"]
    page.click("#mobile [data-panel=center]")
    page.locator(f'#feed [data-message="{pending}"]').get_by_text("待交接", exact=True).wait_for()
    assert not page.locator("#manual").is_visible()
    page.click("#mobile [data-panel=left]")
    c = endpoint("antigravity")
    card = propose(c, replace=False)
    dialog.locator(".seatPrompt").filter(has_text="只核对第 4 版").wait_for()
    dialog.locator("#editor [type=submit]").click()
    card.wait_for(state="detached")
    assert page.locator("#lines [aria-current=page]").get_attribute("data-id") == lid
    assert call(channel, c, "sync")["handoff"]["summary"] == "只核对第 4 版"
    takeover(channel, c)
    assert not call(channel, c, "read_inbox", only=pending)["messages"]
    page.click("#mobile [data-panel=right]")
    page.click("[data-act=seatInbox][data-id=antigravity]")
    dialog.locator("[data-act=discardSeatMail]").click()
    assert "空席期间的文件" in dialog.inner_text()
    dialog.locator("#editor [type=submit]").click()
    dialog.wait_for(state="hidden")
    assert not channel.state()["seat_mail"]
    assert not call(channel, c, "read_inbox", only=pending)["messages"]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_inflight_seat_cannot_be_released_from_console(console):
    page, channel, _, a, b, _propose = console
    mid = call(channel, b, "send_message", to=a.source, body="执行结果待核实")["message_id"]
    call(channel, a, "read_inbox", only=mid)
    page.locator(f'#feed [data-message="{mid}"]').get_by_text("已领取", exact=True).wait_for()
    page.click("#members [data-act=member][data-id=codex]")
    dialog = page.locator("#dialog")
    dialog.locator("[data-act=releaseSeat]").click()
    dialog.get_by_text("在途投递", exact=False).wait_for()
    assert not dialog.locator("[type=submit]").count()
    page.keyboard.press("Escape")
    assert call(channel, a, "ack_message", message_id=mid)["delivery_status"] == "acked"
    assert not channel.state()["seat_terms"]


def test_direct_draft_needs_confirmation_after_seat_change(console):
    page, channel, _, a, _b, propose = console
    c = endpoint(a.source)
    draft = "原本只准备发给前任的草稿"
    page.select_option("#recipient", a.source)
    page.fill("#body", draft)
    card = propose(c, replace=True)
    dialog = page.locator("#dialog")
    assert not dialog.locator("input[name=confirm]").count()
    dialog.locator("#editor [type=submit]").click()
    card.wait_for(state="detached")
    dialog.wait_for(state="hidden")
    takeover(channel, c)
    page.locator("#members [data-act=acceptInfo]").wait_for(state="hidden")
    assert page.input_value("#body") == draft
    assert page.input_value("#recipient") == a.source
    send = page.locator("#compose [type=submit]")
    send.click()
    dialog.wait_for()
    assert not channel.state()["messages"]
    page.keyboard.press("Escape")
    assert page.input_value("#body") == draft
    send.click()
    dialog.locator("#editor [type=submit]").click()
    dialog.wait_for(state="hidden")
    page.locator("#feed").get_by_text(draft, exact=True).wait_for()
    [posted] = channel.state()["messages"]
    assert posted["audience"] == c.source
    assert receive(channel, c, posted["id"])["body"] == draft


def test_simple_switch_shows_queue_and_sends_one_reminder(console):
    page, channel, _, a, b, propose = console
    new = endpoint(a.source)
    channel.admin("set_wake", fields(**member_info(channel, a.source), auto=True))
    page.locator("#members [data-act=replaceSeat][data-id=codex]").click()
    dialog = page.locator("#dialog")
    assert "接替" in dialog.inner_text() and "replace=true" not in dialog.inner_text()
    page.keyboard.press("Escape")
    propose(new, replace=True)
    assert "队列" in dialog.inner_text() and "保持连接" in dialog.inner_text()
    assert not dialog.locator("#seatFind").is_visible()
    assert not dialog.locator("input[name=confirm]").count()
    dialog.get_by_role("button", name="确认更换并提醒").click()
    dialog.wait_for(state="hidden")
    [notice] = channel.state()["messages"]
    assert notice["kind"] == "handoff" and notice["audience"] == "codex"
    assert call(channel, b, "sync")
    receive(channel, new, notice["id"])
    takeover(channel, new)
    page.locator("#members [data-act=acceptInfo]").wait_for(state="hidden")
    assert not page.locator("#manual").is_visible()
