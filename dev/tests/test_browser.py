"""Headless checks against fresh team databases. No vendor GUI or persistent browser profile."""

import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from committee import wake
from dev.exercises.demo import build
from dev.exercises.simulation import lead, request
from dev.tests.support import Mock, serve

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        binary = next(
            (
                file
                for file in (
                    Path(os.environ.get("COMMITTEE_BROWSER", "")),
                    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
                    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
                    Path(pw.chromium.executable_path),
                )
                if file.is_file()
            ),
            None,
        )
        if not binary:
            pytest.skip("Install Chrome or Edge, or set COMMITTEE_BROWSER")
        browser = pw.chromium.launch(executable_path=str(binary), headless=True, chromium_sandbox=True)
        browser.start_profile = lambda folder: pw.chromium.launch_persistent_context(
            str(folder), executable_path=str(binary), headless=True, chromium_sandbox=True
        )
        yield browser
        browser.close()


def login(browser, team, leader):
    errors = []
    page = browser.new_page(viewport={"width": 1440, "height": 900}, locale="zh-CN")
    page.set_default_timeout(5500)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    page.goto(team.settings.origin)
    page.locator("#key").fill(leader.headers["Authorization"].split()[1])
    page.locator("#login button").click()
    page.locator("#workspace").wait_for()
    assert page.locator("#key").input_value() == ""
    return page, errors


def test_login_art_tracks_theme_before_authentication(browser, tmp_path):
    with serve(tmp_path / "login-theme.db") as (team, _):
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        try:
            page.goto(team.settings.origin)
            art = page.locator("#gate .loginArt")
            art.wait_for(timeout=5500)
            assert page.locator("#gate .brand img").get_attribute("src") == "/assets/mark.svg"
            for name in ("eclipse", "relay"):
                path = f"/assets/{name}-art.svg"
                assert path in art.evaluate("el => getComputedStyle(el).backgroundImage")
                assert page.request.get(team.settings.origin + path).ok
                page.locator("#gate .themeSwitch").click()
            page.set_viewport_size({"width": 360, "height": 740})
            assert page.locator("#gate").evaluate("el => el.scrollWidth <= el.clientWidth")
            page.set_viewport_size({"width": 640, "height": 360})
            assert page.locator("#login").evaluate("el => el.getBoundingClientRect().top >= 0")
            submit = page.locator("#login button")
            submit.scroll_into_view_if_needed()
            assert submit.evaluate("el => el.getBoundingClientRect().bottom <= innerHeight")
        finally:
            page.close()


def test_theme_switch_is_local_and_keeps_draft(browser, tmp_path):
    with serve(tmp_path / "theme.db") as (team, client):
        lead(team, "send", to="all", body="讨论")
        page, errors = login(browser, team, client)
        try:
            theme = "getComputedStyle(document.documentElement).colorScheme"
            art = "el => getComputedStyle(el, '::after').backgroundImage"
            mark = page.locator("#bar .brand img")
            assert page.evaluate(theme) == "dark"
            assert "/assets/eclipse-art.svg" in page.locator("#left").evaluate(art)
            assert mark.get_attribute("src") == "/assets/mark.svg"
            page.fill("#body", "仅本地草稿")
            page.get_by_role("button", name="切换到浅色").click()
            assert page.evaluate(theme) == "light"
            assert "/assets/relay-art.svg" in page.locator("#left").evaluate(art)
            assert mark.get_attribute("src") == "/assets/mark.svg"
            assert page.input_value("#body") == "仅本地草稿"
            page.reload()
            page.locator("#workspace").wait_for()
            assert page.evaluate(theme) == "light"
            page.set_viewport_size({"width": 360, "height": 740})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.get_by_role("button", name="切换到深色").click()
            assert page.evaluate(theme) == "dark"
            assert not errors
        finally:
            page.close()


def test_managed_approval_counter_refreshes_without_reload(browser, tmp_path):
    from dev.tests.test_lines import endpoint

    driver = SimpleNamespace(channels=lambda: {}, tick=lambda: None, close=lambda: None)
    with serve(tmp_path / "counter.db", managed=True, driver=driver) as (team, client):
        a, b = endpoint("codex"), endpoint("antigravity")
        client.post(
            "/api/create_line",
            json=request(
                team,
                name="自动更新",
                endpoints={"codex": a.target, "antigravity": b.target},
                auto=False,
            ),
        ).raise_for_status()
        page, errors = login(browser, team, client)
        try:
            page.select_option("#approvalMode", "manual")
            page.locator("#approvalMode.moderated").wait_for()
            channel = driver.teams()[0]
            channel.call("get_rules", request(team), identity=a)
            channel.call("send_message", request(team, to="antigravity", body="等待审批"), identity=a)
            page.locator("#approvalCount").get_by_text("1", exact=True).wait_for()
            page.click("#approvalTab")
            assert "等待审批" in page.inner_text("#feed")
            assert not errors
        finally:
            page.close()


def test_codex_binding_and_live_reachability_are_separate(browser, tmp_path):
    from dev.tests.test_native import link

    routes = {}
    driver = SimpleNamespace(
        channels=lambda: {"codex": True, "routes": dict(routes)},
        tick=lambda: None,
        close=lambda: None,
    )
    with serve(tmp_path / "offline.db", driver=driver) as (team, leader):
        identity = link(team, "codex")
        member = team.state()["members"][0]
        binding = member["binding_id"]
        check = dict(epoch=member["epoch"], linked_at=member["native"]["linked_at"])
        mid = lead(team, "send", to="codex", body="isolated example")["message_id"]
        page, errors = login(browser, team, leader)
        page.locator("#members").get_by_text("已绑定 · 检查中").wait_for()
        routes[binding] = dict(check, status="not_local")
        page.locator("#members").get_by_text("本机队列找不到", exact=False).wait_for()
        page.locator("#manual [data-act=prompt][data-id=codex]").wait_for()
        page.get_by_role("button", name="连接诊断").click()
        dialog = page.locator("#dialog")
        assert "本机找不到目标聊天" in dialog.inner_text()
        assert "空闲唤醒 已启用" not in dialog.inner_text()
        page.evaluate(
            "Object.defineProperty(navigator,'clipboard',{value:{writeText:t=>window.tmp=t}})"
        )
        dialog.get_by_role("button", name="复制 Codex 唤醒检查指令").click()
        dialog.wait_for(state="hidden")
        assert "check_wake" in page.evaluate("window.tmp")
        assert identity.target not in page.content()
        # Recreate an earlier attempt from the version without preflight.
        wake.finish(team, wake.reserve(team, "codex"), False)
        page.locator("#members").get_by_text("已绑定 · 投递待核实").wait_for()
        assert not page.locator("#manual").is_visible()
        page.locator("#toolbar [data-act=issues]").click()
        dialog.locator("[data-act=receipt]").click()
        assert "当时记录 · 通知结果未知" in dialog.inner_text()
        assert "当前检查 · Codex 本机队列找不到" in dialog.inner_text()
        page.keyboard.press("Escape")
        page.locator("#feed [data-act=delivery]").click()
        assert "待核实" in dialog.inner_text() and "通知结果未知" in dialog.inner_text()
        page.keyboard.press("Escape")
        routes[binding] = dict(check, status="local")
        page.locator("#members").get_by_text("本机队列找不到", exact=False).wait_for(state="hidden")
        page.locator("#feed [data-act=delivery]").click()
        dialog.locator("[data-act=receipt]").click()
        assert "当前检查" not in dialog.inner_text()
        assert "当时记录 · 通知结果未知" in dialog.inner_text()
        item = team.state()["deliveries"][0]
        assert item["message_id"] == mid and item["state"] == "uncertain"
        assert not errors
        page.close()


def test_codex_direct_and_live_receipt(browser, tmp_path, monkeypatch):
    from committee.clients import desktop
    from dev.tests.test_codex_board import subscribe
    from dev.tests.test_native import call, link

    monkeypatch.setattr(desktop, "client_type", lambda *_: "codex")
    with serve(tmp_path / "turn.db") as (team, leader):
        who, peer = link(team, "codex"), link(team, "antigravity")
        page, errors = login(browser, team, leader)
        select = page.locator("#members [data-act=turnMode]")
        assert select.count() == 1 and select.get_attribute("data-id") == "codex"
        assert "当前走队列" in select.inner_text()
        dialog = page.locator("#dialog")

        def choose(mode):
            select.click()
            assert "来信可唤醒原生休眠" in dialog.inner_text()
            dialog.locator("[name=mode]").select_option(mode)
            dialog.get_by_role("button", name="保存方式").click()
            dialog.wait_for(state="hidden")

        choose("queue")
        select.filter(has_text="仅排队").wait_for()
        with subscribe(leader, who) as (events, _):
            mid = call(team, peer, "send_message", to="codex", body="isolated")["message_id"]
            choose("direct")
            select.filter(has_text="本轮已接入").wait_for()
            assert next(events) == "event: notification" and mid in next(events)
            assert not page.locator("#manual").is_visible()
            page.locator("#feed").get_by_text("已推送当前轮").wait_for()
            page.locator("#feed [data-act=delivery]").click()
            assert "领取和确认以后续回执为准" in dialog.inner_text()
            call(team, who, "read_inbox", only=mid)
            call(team, who, "ack_message", message_id=mid)
            dialog.get_by_text("已确认", exact=False).first.wait_for()
            assert "领取和确认以后续回执为准" not in dialog.inner_text()
            page.keyboard.press("Escape")
        select.filter(has_text="当前走队列").wait_for()
        assert who.target not in page.content() and not errors
        page.close()


def screenshot(page, name):
    if os.environ.get("COMMITTEE_SCREENSHOTS") == "1":
        root = Path(__file__).resolve().parents[1] / "work/screenshots"
        root.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=root / (name + ".png"))


def test_console_workflow_and_privacy(browser, tmp_path):
    with serve(tmp_path / "browser.db") as (team, leader):
        page, errors = login(browser, team, leader)
        screenshot(page, "empty")

        def ac(name):
            return page.locator(f'[data-act="{name}"]').first

        confirm = page.locator('#editor [type="submit"]')
        ac("sample").click()
        confirm.click()
        page.locator("#right .taskHeading").wait_for()
        assert len(team.state()["tasks"]) == 1
        a, b = Mock(team, "codex"), Mock(team, "antigravity")
        a.private.append("CODEX-PRIVATE-NOT-PUBLISHED")
        b.private.append("ANTIGRAVITY-PRIVATE-NOT-PUBLISHED")
        a.collect()
        b.collect()
        page.locator("#recipient").select_option("codex")
        page.locator("#body").fill("仅组长和 Codex 可见")
        page.locator("#compose button.primary").click()
        page.get_by_text("仅组长和 Codex 可见", exact=True).wait_for()
        assert b.collect() == []
        direct = a.collect()[0]
        a("reply", reply_to=direct["id"], version=1, body="确认收到 <b>文本</b>")
        page.get_by_text("确认收到 <b>文本</b>", exact=True).wait_for()
        assert not page.locator(".message p b").count()
        page.locator(".message").last.locator('[data-act="reply"]').click()
        page.locator("#body").fill("请开始复测")
        page.locator("#body").press("Control+Enter")
        page.get_by_text("请开始复测", exact=True).wait_for()
        assert team.state()["messages"][-1]["audience"] == "codex"
        page.locator('#members [data-act="hold"][data-id="codex"]').click()
        confirm.click()
        page.locator('#members [data-act="resume"][data-id="codex"]').wait_for()
        ac("revise").click()
        page.locator('[name="acceptance"]').fill("普通输入返回均值\n空数组应抛出 ValueError")
        confirm.click()
        page.locator("#right").get_by_text("空数组应抛出 ValueError").wait_for()
        assert team.state()["tasks"][0]["version"] == 2
        ac("publish").click()
        page.locator('#editor [name="body"]').fill("只公开本条验收摘要")
        confirm.click()
        page.get_by_text("只公开本条验收摘要", exact=True).wait_for()
        screenshot(page, "held")
        ac("resume").click()
        assert "v2" in page.locator("#editor").inner_text()
        confirm.click()
        page.locator('#members [data-act="hold"][data-id="codex"]').wait_for()
        ac("pause").click()
        page.get_by_text("恢复派发", exact=True).wait_for()
        ac("pause").click()
        page.get_by_text("暂停派发", exact=True).wait_for()
        ac("diagnose").click()
        assert "未验证" in page.locator("#editor").inner_text()
        ac("dismiss").click()
        ac("export").click()
        with page.expect_download() as export:
            confirm.click()
        data = export.value.path().read_text(encoding="utf-8")
        assert "只公开本条验收摘要" in data
        assert all(
            text not in data
            for text in (a.ticket, b.ticket, *a.private, *b.private, "acl_", "act_", "acp_")
        )
        assert len(json.loads(data)["versions"]) == 2
        assert not errors
        page.close()
        a("sync")
        assert len(a.collect()) == 2
        assert b("get_task", task_id=team.state()["tasks"][0]["id"])["version"] == 2


def test_responsive_demo(browser, tmp_path):
    instance, _ = build(tmp_path)
    with serve(instance.store.path, instance.settings) as (team, leader):
        page, errors = login(browser, team, leader)
        assert page.locator("#feed .message").count() == len(team.state()["messages"])
        page.locator("#tasks .taskItem").first.click()
        page.locator("#right .proof").first.wait_for()
        assert "ValueError" in page.locator("#right").inner_text()
        for width, height in ((1440, 900), (1280, 720), (1024, 768), (390, 844)):
            page.set_viewport_size({"width": width, "height": height})
            if width < 980:
                for panel in ("left", "right", "center"):
                    page.locator(f'#mobile [data-panel="{panel}"]').click()
                    assert page.locator("#" + panel).is_visible()
            screenshot(page, f"demo-{width}")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert page.evaluate("""[...document.querySelectorAll('#feed,#left,#right,#bar,#center')]
                .every(el=>el.scrollWidth<=el.clientWidth+1)""")
        page.close()
        assert not errors


def test_sse_disconnect_and_resume(browser, tmp_path):
    path = tmp_path / "reconnect.db"
    with serve(path) as (team, leader):
        port = team.settings.port
        page, errors = login(browser, team, leader)
        token = leader.headers["Authorization"].split()[1]
        page.locator("#left #findLine").wait_for()
        lead(team, "send", to="all", body="第一次连接")
        page.get_by_text("第一次连接", exact=True).wait_for()
        assert not errors
    page.locator("#connection").wait_for()
    assert page.locator('#compose [type="submit"]').is_disabled()
    with serve(path, port=port, admin_token=token) as (team, leader):
        page.locator("#connection").wait_for(state="hidden", timeout=12000)
        page.get_by_text("第一次连接", exact=True).wait_for()
        lead(team, "send", to="all", body="服务重启后仍可用")
        page.get_by_text("服务重启后仍可用", exact=True).wait_for()
        page.close()
        assert not [error for error in errors if "ERR_CONNECTION_REFUSED" not in error]


def test_scoped_drafts_and_stale_resume(browser, tmp_path):
    with serve(tmp_path / "drafts.db") as (team, leader):
        page, errors = login(browser, team, leader)
        confirm = page.locator('#editor [type="submit"]')
        page.locator("[data-act=sample]").click()
        confirm.click()
        page.locator("#right .taskHeading").wait_for()
        page.locator("#recipient").select_option("antigravity")
        body = page.locator("#body")
        body.fill("仅供 Antigravity 的草稿")
        page.locator("#tasks .allItem").click()
        assert body.input_value() == ""
        page.locator("#tasks .taskItem").first.click()
        assert page.locator("#recipient").input_value() == "antigravity"
        assert body.input_value() == "仅供 Antigravity 的草稿"
        page.locator("#feed [data-act=reply]").first.click()
        assert body.input_value() == ""
        body.fill("公开回复草稿")
        page.locator("[data-act=unreply]").click()
        assert body.input_value() == "仅供 Antigravity 的草稿"
        page.locator("#members [data-act=hold]").first.click()
        confirm.click()
        page.locator("#members [data-act=resume]").first.click()
        page.locator("[name=choice]").select_option("terminate")
        lead(team, "send", to="codex", body="待核对的新消息")
        with page.expect_response("**/api/resume") as conflict:
            confirm.click()
        assert conflict.value.status == 409 and conflict.value.json()["error"] == "preview"
        page.get_by_text("请重新打开恢复面板", exact=False).wait_for()
        assert team.state()["members"][0]["control"] == "held"
        assert "草稿" not in json.dumps(team.state(), ensure_ascii=False)
        page.close()
        assert len(errors) <= 1 and all("409 (Conflict)" in error for error in errors)


def test_entry_clipboard_reaches_only_one_window(browser, tmp_path):
    with serve(tmp_path / "entry.db") as (team, leader):
        Mock(team, "codex")
        lead(team, "send", to="codex", body="单次收件")
        page, errors = login(browser, team, leader)
        # Replace the clipboard only inside this test page. Never touch OS clipboard history.
        page.evaluate("""Object.defineProperty(navigator,'clipboard',{value:{
          writeText: async text=>{window.testCopied=text;}
        }})""")
        page.get_by_text("等待原会话领取", exact=True).wait_for()
        page.get_by_text("已入队 · 原聊天不会自动开始", exact=True).wait_for()
        assert page.locator("#manual [data-id=antigravity]").count() == 0
        page.locator("#manual [data-act=entry][data-id=codex]").click()
        page.locator('#editor [type="submit"]').click()
        page.locator("#dialog").wait_for(state="hidden")
        prompt = page.evaluate("window.testCopied")
        page.get_by_text("已生成指令，原聊天尚未同步", exact=False).wait_for()
        secret = re.search("act_[0-9a-f]{40}", prompt)[0]
        assert "codex" in prompt and secret not in page.content()
        assert "EXERCISE.md" not in prompt
        assert secret not in page.url and secret not in str(team.state())
        renewed = team.call("sync", request(team, ticket=secret))
        assert renewed["queued"] == 1 and renewed["agent_id"] == "codex"
        page.get_by_text("已生成指令，原聊天尚未同步", exact=False).wait_for(state="hidden")
        page.locator("#tasks [data-act=sample]").click()
        page.locator('#editor [type="submit"]').click()
        page.locator("#right .taskHeading").wait_for()
        page.locator("#members [data-act=entry][data-id=codex]").click()
        assert not page.locator("#editor [name=lab]").is_checked()
        page.locator("#editor [name=lab]").check()
        page.locator('#editor [type="submit"]').click()
        page.locator("#dialog").wait_for(state="hidden")
        exercise = page.evaluate("window.testCopied")
        assert "EXERCISE.md" in exercise and secret not in exercise
        root_id = team.state()["tasks"][0]["id"]
        assert rf".\Check.ps1 -TaskId {root_id}" in exercise
        assert f"{root_id} v1" in exercise
        assert "EXERCISE.md" not in str(team.state()["messages"])
        page.evaluate("()=>{navigator.clipboard.writeText=async()=>{throw Error('blocked')}}")
        page.locator("#members [data-act=entry][data-id=codex]").click()
        page.locator('#editor [type="submit"]').click()
        page.get_by_text("复制失败", exact=False).wait_for()
        assert not re.search("ac[plt]_[A-Za-z0-9_-]{12,}", page.content())
        page.close()
        assert not errors


def test_reviewer_can_finish_without_reopening_general_inbox(browser, tmp_path):
    with serve(tmp_path / "review-recovery.db") as (team, leader):
        a, b = Mock(team, "codex"), Mock(team, "antigravity")
        root = lead(
            team,
            "create_task",
            to="antigravity",
            reviewer="codex",
            title="验证独立复核",
            instruction="NEVER COPY THE TASK",
            acceptance=["实测"],
        )["task_id"]
        b.collect()
        b("respond_task", task_id=root, version=1, decision="accept")
        result = b(
            "submit_result",
            task_id=root,
            version=1,
            summary="NEVER COPY THE RESULT",
            artifacts=["mean.py"],
            evidence=["NEVER COPY THE EVIDENCE"],
        )
        page, errors = login(browser, team, leader)
        page.locator("#tasks .taskItem").first.click()
        button = page.locator("#right [data-act=reviewEntry]")
        assert button.count() == 0
        page.evaluate("""Object.defineProperty(navigator,'clipboard',{value:{
          writeText: async text=>{window.testCopied=text;}
        }})""")
        a.collect()
        button.click()
        confirm = page.locator('#editor [type="submit"]')
        assert "只发给第 1 代原聊天" in page.locator("#editor").inner_text()
        confirm.click()
        page.locator("#dialog").wait_for(state="hidden")
        page.get_by_text("已生成复核指令", exact=False).wait_for()
        prompt = page.evaluate("window.testCopied")
        assert "NEVER COPY" not in prompt and "review_result" in prompt
        assert root in prompt and result["result_id"] in prompt and "codex" in prompt
        secret = re.search("act_[a-f0-9]{40}", prompt)[0]
        assert secret not in page.content() and button.count() == 0
        answer = team.call(
            "review_result",
            request(
                team,
                ticket=secret,
                task_id=root,
                version=1,
                result_id=result["result_id"],
                verdict="pass",
                comment="独立实测通过",
            ),
        )
        assert answer["complete"] and "next_ticket" not in answer
        page.locator("#right [data-act=close]").click()
        confirm.click()
        page.locator("#right .taskHeading .completed").wait_for()
        assert page.locator("#manual").is_hidden()
        assert any(d["state"] == "queued" for d in team.state()["deliveries"])
        page.close()
        assert not errors


def test_resume_acked_work_without_copying_private_text(browser, tmp_path):
    with serve(tmp_path / "resume-entry.db") as (team, leader):
        a, b = Mock(team, "codex"), Mock(team, "antigravity")
        roots = [
            lead(
                team,
                "create_task",
                to="antigravity",
                reviewer="codex",
                title="测试",
                instruction="按 EXERCISE.md 完成练习",
                acceptance=["确认输出"],
            )["task_id"]
            for _ in range(2)
        ]
        children = [
            b(
                "delegate_task",
                parent_task_id=tid,
                parent_version=1,
                to="codex",
                title="DO-NOT-COPY-TITLE",
                instruction="DO-NOT-COPY-CONTENT",
                acceptance=["DO-NOT-COPY-CHECKS"],
            )["task_id"]
            for tid in roots
        ]
        a.collect()
        b.collect()
        page, errors = login(browser, team, leader)
        page.evaluate("""Object.defineProperty(navigator,'clipboard',{value:{
          writeText: async text=>{window.testCopied=text;}
        }})""")
        assert not page.locator("#manual").is_visible()
        pending = page.locator("#members .member").filter(has_text="Codex").locator(".workPending")
        assert "2 项待办" in pending.inner_text()
        pending.click()
        assert page.locator("#room").inner_text() == "DO-NOT-COPY-TITLE"
        page.locator("#members [data-act=entry][data-id=codex]").click()
        # The source-only exercise controls load on the first request.
        page.locator("#editor [name=root]").wait_for(state="visible")
        assert "没有新消息" in page.locator("#editor").inner_text()
        page.locator("#editor [name=root]").select_option(roots[1])
        page.locator("#editor [name=lab]").check()
        page.locator('#editor [type="submit"]').click()
        page.locator("#dialog").wait_for(state="hidden")
        prompt = page.evaluate("window.testCopied")
        assert children[1] + " v1" in prompt and roots[1] in prompt
        assert roots[0] not in prompt and children[0] not in prompt
        assert "DO-NOT-COPY" not in prompt
        assert rf".\Check.ps1 -TaskId {roots[1]}" in prompt
        a.ticket = re.search("act_[0-9a-f]{40}", prompt)[0]
        assert a("sync")["queued"] == 0
        assert not a.collect()
        a("respond_task", task_id=children[1], version=1, decision="accept")
        page.get_by_text("1 项待办 · 待接受", exact=True).wait_for()
        page.close()
        assert not errors


def test_root_panel_tracks_requests_in_grandchildren(browser, tmp_path):
    with serve(tmp_path / "three-level.db") as (team, leader):
        a, b = Mock(team, "codex"), Mock(team, "antigravity")
        root = lead(
            team,
            "create_task",
            title="主任务",
            instruction="检查",
            to="codex",
            reviewer="antigravity",
            acceptance=["记录"],
        )
        a.collect()
        b.collect()
        child = a(
            "delegate_task",
            parent_task_id=root["task_id"],
            parent_version=1,
            to="antigravity",
            title="第一层",
            instruction="复查",
            acceptance=["结果"],
        )
        b.collect()
        page, errors = login(browser, team, leader)
        page.locator("#tasks .taskItem").first.click()
        assert not page.locator("#manual").is_visible()
        b(
            "delegate_task",
            parent_task_id=child["task_id"],
            parent_version=1,
            to="codex",
            title="第二层",
            instruction="运行",
            acceptance=["结论"],
        )
        page.locator("#manual [data-id=codex]").wait_for()
        assert "含下级委派" in page.locator("#manual").inner_text()
        assert page.locator("#room").inner_text() == "主任务"
        assert page.locator("#manual [data-id=antigravity]").count() == 0
        a.collect()
        page.locator("#manual").wait_for(state="hidden")
        page.close()
        assert not errors


def test_login_after_restart_prioritizes_changed_work_over_cancelled_test(browser, tmp_path):
    path = tmp_path / "restart-preview.db"
    with serve(path) as (team, leader):
        a, b = Mock(team, "codex"), Mock(team, "antigravity")
        args = dict(
            instruction="按 EXERCISE.md 执行", acceptance=["实测"], to="codex", reviewer="antigravity"
        )
        root = lead(team, "create_task", title="继续这项工作", **args)["task_id"]
        a.collect()
        b.collect()
        a("hold_self")
        b("send_message", to="codex", body="请复测")
        lead(team, "revise", task_id=root, version=1, acceptance=["实测", "空数组抛出 ValueError"])
        extra = lead(team, "create_task", title="仅取消的测试", **args)["task_id"]
        lead(team, "cancel", task_id=extra, version=1)
    with serve(path) as (team, leader):
        page, errors = login(browser, team, leader)
        assert page.locator("#room").inner_text() == page.locator("#lines b").first.inner_text()
        page.locator("#tasks .taskItem").filter(has_text="继续这项工作").click()
        assert page.locator("#room").inner_text() == "继续这项工作"
        page.locator("#members [data-act=resume][data-id=codex]").click()
        text = page.locator("#editor").inner_text()
        assert "当前任务 · 1" in text and "v2" in text and "ValueError" in text
        assert "待收消息 · 3" in text and "请复测" in text and "请勿继续执行" in text
        assert "仅取消的测试" not in text
        page.locator('#editor [type="submit"]').click()
        page.locator("#members [data-act=hold][data-id=codex]").wait_for()
        assert team.state()["members"][0]["epoch"] == 2
        page.close()
        assert not errors


def test_remember_browser_after_exit_and_service_restart(browser, tmp_path):
    data = tmp_path / "profile.db"
    profile = tmp_path / "test-profile"
    with serve(data) as (team, leader):
        port = team.settings.port
        token = leader.headers["Authorization"].split()[1]
        context = browser.start_profile(profile)
        try:
            page = context.pages[0]
            page.goto(team.settings.origin)
            page.fill("#key", token)
            assert page.locator("#remember").is_checked()
            page.click("#login button")
            page.wait_for_selector("#workspace", timeout=6500)
            page.reload()
            page.wait_for_selector("#workspace", timeout=6500)
            assert not context.cookies()
            assert page.evaluate("localStorage.length+sessionStorage.length") == 0
            assert page.evaluate("""async () => new Promise((ok,no)=>{
                const r=indexedDB.open('agent-committee-keys');
                r.onsuccess=()=>{
                    let g=r.result.transaction('keys').objectStore('keys').get('leader');
                    g.onsuccess=()=>ok(g.result.key.type==='private' && !g.result.key.extractable);
                    g.onerror=no;
                };
            })""")
        finally:
            context.close()
    with serve(data, port=port, admin_token=token) as (team, leader):
        context = browser.start_profile(profile)
        try:
            page = context.pages[0]
            page.goto(team.settings.origin)
            page.wait_for_selector("#workspace", timeout=6500)
            tab = context.new_page()
            tab.goto(team.settings.origin)
            tab.wait_for_selector("#workspace", timeout=6500)
            page.click("[data-act=logout]")
            page.wait_for_selector("#gate", timeout=6500)
            tab.wait_for_selector("#gate", timeout=6500)
            page.reload()
            page.wait_for_selector("#gate", timeout=6500)
            with team.store.transaction(write=False) as db:
                assert db.execute("select count(*) from browser_keys").fetchone()[0] == 0
            page.fill("#key", token)
            page.uncheck("#remember")
            page.click("#login button")
            page.wait_for_selector("#workspace", timeout=6500)
            page.reload()
            page.wait_for_selector("#gate", timeout=6500)
        finally:
            context.close()


def test_browser_release_sends_one_number_and_shows_the_original_chat_receipt(
    browser, tmp_path, monkeypatch
):
    from committee.clients import bridge, codex_route, desktop
    from committee.config import Settings
    from dev.tests.test_native import call, link

    commands = []
    monkeypatch.setattr(desktop, "codex_program", lambda: "test-only")
    monkeypatch.setattr(codex_route, "lookup", lambda *_: "local")
    monkeypatch.setattr(wake, "_dispatch", lambda _, args, **kw: commands.append(args) or "sent")
    # make_app supplies the live test team's line registry. Neither external
    # executable nor a real chat is involved.
    driver = bridge.Driver(SimpleNamespace(settings=Settings()), tmp_path)
    with serve(tmp_path / "approval-wake.db", driver=driver) as (team, leader):
        recipient = link(team, "codex")
        peer = link(team, "antigravity", auto=False)
        page, errors = login(browser, team, leader)
        page.select_option("#approvalMode", "manual")
        page.locator("#approvalTab").wait_for()
        first, second = [
            call(team, peer, "send_message", to="codex", body=body)["message_id"]
            for body in ("正文只在收件时读取", "驳回的消息")
        ]
        page.locator("#approvalCount").get_by_text("2", exact=True).wait_for()
        assert not commands and not team.state()["deliveries"]
        page.locator(f'[data-message="{second}"] [data-act=rejectMessage]').click()
        page.locator(f'[data-message="{second}"]').get_by_text("已驳回", exact=False).wait_for()
        assert not commands
        item = page.locator(f'[data-message="{first}"]')
        item.locator("[data-act=approveMessage]").click()
        item.get_by_text("已进入 Codex 提示队列", exact=False).wait_for()
        page.locator("#members").get_by_text("通常无需点「引导」", exact=False).wait_for()
        assert commands == [
            ["queue", "--thread", recipient.target, "--message", wake.reminder("demo", first)]
        ]
        item.locator("[data-act=delivery]").click()
        dialog = page.locator("#dialog")
        assert "已进入 Codex 提示队列" in dialog.inner_text()
        assert "等待工具许可" in dialog.inner_text()
        received = call(team, recipient, "read_inbox", only=first)
        assert [m["id"] for m in received["messages"]] == [first]
        item.get_by_text("已领取", exact=False).wait_for()
        dialog.get_by_text("已领取", exact=False).wait_for()
        call(team, recipient, "ack_message", message_id=first)
        item.get_by_text("已确认", exact=False).wait_for()
        dialog.get_by_text("放行至确认", exact=False).wait_for()
        assert "已确认" in dialog.inner_text() and "等待工具许可" not in dialog.inner_text()
        page.keyboard.press("Escape")
        assert not errors and len(commands) == 1
        page.close()


def test_message_approval_queue_and_history(browser, tmp_path):
    from dev.tests.test_lines import endpoint

    with serve(tmp_path / "approval.db") as (team, client):
        a, b = endpoint("codex"), endpoint("antigravity")

        def post(action, **data):
            return client.post("/api/" + action, json=request(team, **data)).raise_for_status().json()

        def member(who, action, **data):
            return team.call(action, request(team, **data), identity=who)

        line = post(
            "create_line",
            name="自然语言处理",
            auto=False,
            endpoints={"codex": a.target, "antigravity": b.target},
        )["line_id"]
        page, errors = login(browser, team, client)
        mode, queue = page.locator("#approvalMode"), page.locator("#approvalTab")
        assert mode.input_value() == "auto" and not queue.is_visible()
        mode.select_option("manual")
        queue.wait_for()
        assert team.state()["approval_mode"] == "manual"
        first = member(
            a, "send_message", to="antigravity", body="请独立检查这组分词结果，尤其注意多义词。"
        )
        second = member(b, "send_message", to="all", body="我整理了两组容易混淆的例子，准备发给大家。")
        page.locator("#approvalCount").get_by_text("2", exact=True).wait_for()
        assert "待审 2" in page.locator("#lines").inner_text()
        assert page.locator("#toolbar [data-act=issues] .num").inner_text() == "2"
        assert not member(b, "read_inbox")["messages"] and not member(a, "read_inbox")["messages"]
        page.fill("#body", "保留草稿")
        page.locator("#toolbar [data-act=issues]").click()
        page.locator("#dialog [data-act=showApprovals]").click()
        assert not page.locator("#composerArea").is_visible()
        assert page.locator(".awaitingApproval").count() == 2
        assert not page.locator("#feed [data-act=reply]").count()
        if os.environ.get("COMMITTEE_SCREENSHOTS") == "1":
            page.locator("#toast").wait_for(state="hidden", timeout=6500)
        screenshot(page, "message-approval")
        page.set_viewport_size({"width": 375, "height": 800})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        screenshot(page, "message-approval-mobile")
        first_id = first["message_id"]
        second_id = second["message_id"]
        page.locator(f'[data-message="{first_id}"] [data-act=approveMessage]').click()
        page.locator(f'[data-message="{first_id}"]').wait_for(state="detached")
        assert [m["id"] for m in member(b, "read_inbox")["messages"]] == [first_id]
        member(b, "ack_message", message_id=first_id)
        reply = member(b, "reply", reply_to=first_id, body="我会优先复查短句中的多义词。")
        page.locator("#approvalCount").get_by_text("2", exact=True).wait_for()
        mode.select_option("auto")
        page.locator(".approvalGuide").get_by_text("新消息自动放行", exact=False).wait_for()
        assert not member(a, "read_inbox")["messages"]
        page.locator(f'[data-message="{second_id}"] [data-act=rejectMessage]').click()
        page.locator(f'[data-message="{second_id}"]').wait_for(state="detached")
        page.locator("#feed [data-act=approveMessage]").click()
        page.locator("#feed").get_by_text("没有待审批的消息").wait_for()
        assert [m["id"] for m in member(a, "read_inbox")["messages"]] == [reply["message_id"]]
        member(a, "ack_message", message_id=reply["message_id"])
        page.locator("[data-filter=all]").click()
        assert page.locator("#body").input_value() == "保留草稿"
        rejected = page.locator(f'[data-message="{second_id}"]')
        assert "已驳回" in rejected.inner_text() and not rejected.locator("button").count()
        page.locator(f'[data-message="{first_id}"] [data-act=delivery]').click()
        assert "委员长通过" in page.locator("#dialog").inner_text()
        page.locator("#dialog [data-act=dismiss]").last.click()
        post("end_line", line_id=line, confirm=line, version=1)
        page.locator("#readOnly").wait_for()
        assert not mode.is_visible() and not queue.is_visible()
        assert "已驳回" in rejected.inner_text()
        assert not errors
        page.close()


def test_new_chats_choose_line_by_name_without_exchanging_ids(browser, tmp_path, monkeypatch):
    from uuid import uuid4

    from committee.clients import desktop

    with serve(tmp_path / "named.db") as (team, client):
        page, errors = login(browser, team, client)

        def create(name):
            page.locator("#left [data-act=newLine]").click()
            page.fill("#editor [name=name]", name)
            page.click("#editor [type=submit]")
            page.locator("#dialog").wait_for(state="hidden")
            return page.locator("#lines [aria-current=page]").get_attribute("data-id")

        def propose(app, name):
            target = str(uuid4())
            monkeypatch.setattr(desktop, "client_type", lambda *_: app)
            meta = (
                {"threadId": target}
                if app == "codex"
                else {
                    "antigravity.google/conversation_id": target,
                    "antigravity.google/root_conversation_id": target,
                }
            )
            result = (
                client.post(
                    "/mcp",
                    headers={"Authorization": "", "Accept": "application/json, text/event-stream"},
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "connect",
                            "_meta": meta,
                            "arguments": request(team, line_name=name),
                        },
                    },
                )
                .raise_for_status()
                .json()["result"]["structuredContent"]
            )
            assert result["status"] == "pending" and "candidates" not in result
            card = page.locator("#proposals article").filter(has_text=target[-8:])
            card.wait_for()
            assert target not in page.content()
            return card

        target = create("自然语言处理")
        other = create("当前打开的另一条")
        a = propose("codex", "自然语言处理")
        b = propose("antigravity", "自然语言处理")
        assert "自然语言处理" in a.inner_text()
        assert page.locator("#room").inner_text() == "当前打开的另一条"
        for card in (b, a):
            card.get_by_role("button", name="确认连线").click()
            card.wait_for(state="detached")
        assert page.locator("#lines [aria-current=page]").get_attribute("data-id") == target
        assert page.locator("#roomState").inner_text() == "已连接"
        assert not client.get("/api/state", params={"line_id": other}).json()["line"]["bound"]
        one = create("同名")
        two = create("同名")
        duplicate = propose("codex", "同名")
        duplicate.get_by_role("button", name="选择连线").click()
        choices = page.locator("#editor [name=target]")
        assert choices.input_value() == "" and choices.locator("option").count() == 3
        for line_id in (one, two):
            row = page.locator(f'#lines [data-act=line][data-id="{line_id}"]')
            assert line_id[-6:] in row.inner_text()
            assert line_id[-6:] in choices.locator(f'option[value="{line_id}"]').inner_text()
        choices.select_option(one)
        page.click("#editor [type=submit]")
        duplicate.wait_for(state="detached")
        assert page.locator("#lines [aria-current=page]").get_attribute("data-id") == one
        unknown = propose("antigravity", "并不存在 <b>1</b>")
        assert not unknown.locator("[data-act=approveLink],b").count()
        assert "没有可用" in unknown.inner_text()
        assert not errors
        page.close()


def test_approve_link_enable_stop_and_manual_address(browser, tmp_path):
    from uuid import uuid4

    from committee.clients.desktop import Identity

    with serve(tmp_path / "direct.db") as (team, leader):
        page, errors = login(browser, team, leader)
        a = Identity("codex", str(uuid4()))
        b = str(uuid4())
        team.call("connect", request(team, peer_conversation_id=b), identity=a)
        page.locator("#proposals").wait_for()
        assert b[-8:] in page.locator("#proposals").inner_text()
        assert b not in page.content()
        page.locator("[data-act=approveLink]").click()
        toggle = page.locator("[data-act=toggleWake][data-id=codex]")
        toggle.wait_for()
        assert all(m["native"]["auto"] for m in team.state()["members"])
        assert not page.locator("#members [data-act=entry]").count()
        toggle.click()
        submit = page.locator("#editor [type=submit]")
        submit.click()
        toggle.filter(has_text="开启唤醒").wait_for()
        assert not team.state()["members"][0]["native"]["auto"]
        page.locator("#members [data-act=member][data-id=codex]").click()
        page.locator("[data-act=unlinkNative]").click()
        submit.click()
        page.locator("#members [data-act=linkNative][data-id=codex]").click()
        page.fill("[name=conversation_id]", a.target)
        notification = page.locator("#editor [name=auto]")
        assert not notification.is_checked() and notification.is_disabled()
        assert "重新接入后可单独开启" in page.inner_text("#editor")
        submit.click()
        toggle.filter(has_text="开启唤醒").wait_for()
        assert not team.state()["members"][0]["native"]["auto"]
        toggle.click()
        submit.click()
        toggle.filter(has_text="暂停唤醒").wait_for()
        assert team.state()["members"][0]["native"]["auto"]
        assert not errors
        page.close()


def test_plugin_monitor_open_button(browser, tmp_path):
    from committee.monitor import page as resource

    with serve(tmp_path / "plugin.db") as (team, leader):
        page, errors = login(browser, team, leader)
        shell = page
        shell.goto("about:blank")
        shell.set_default_timeout(5000)
        html = resource(team.settings)
        shell.set_content(html)
        trace = []
        shell.context.on("response", lambda res: trace.append((res.status, res.request.resource_type)))
        with shell.context.expect_page() as new:
            shell.locator("#open").click()
        popup = new.value
        popup.wait_for_load_state("domcontentloaded")
        assert popup.locator("#monitor,#sequence").count() == 0, trace
        popup.locator("#feed").wait_for(timeout=5000)
        assert popup.url == team.settings.origin + "/#monitor"
        assert popup.locator("#key").input_value() == ""
        popup.close()
        shell.set_content("""<script>
          window.seen=[];
          addEventListener('message',e=>{
            seen.push(e.data);
            if(e.data.method==='ui/initialize'){
                e.source.postMessage({jsonrpc:'2.0',id:1,result:{protocolVersion:e.data.params.protocolVersion}},'*');
            }
          });
        </script><iframe title="launch"></iframe>""")
        shell.locator("iframe").evaluate("(el,src)=>el.srcdoc=src", html)
        shell.wait_for_function("()=>seen.some(m=>m.method==='ui/notifications/initialized')")
        shell.frame_locator("iframe").locator("#open").click()
        shell.wait_for_function("()=>seen.some(m=>m.method==='ui/open-link')")
        events = shell.evaluate("seen")
        assert events[-1]["params"] == {"url": team.settings.origin + "/#monitor"}
        assert leader.headers["Authorization"].split()[1] not in str(events)
        assert not errors
        page.close()


def test_line_sidebar_history_and_confirmation(browser, tmp_path):
    # Two simultaneously usable lines. Confirm browser drafts, export, archive
    # and deletion never affect the other pair. All names and messages are synthetic.
    with serve(tmp_path / "history.db") as (team, client):
        page, errors = login(browser, team, client)
        form = page.locator("#editor")
        submit = form.locator("[type=submit]")

        def create(name):
            page.locator("#left [data-act=newLine]").click()
            form.locator("[name=name]").fill(name)
            submit.click()
            page.locator("#dialog").wait_for(state="hidden")
            page.locator("#room").get_by_text(name, exact=True).wait_for()
            return page.locator("#lines [aria-current=page]").get_attribute("data-id")

        def choose(line):
            page.locator(f'#lines [data-act=line][data-id="{line}"]').click()
            page.locator(f'#lines [data-id="{line}"][aria-current=page]').wait_for()

        def post(text):
            page.locator("#body").fill(text)
            page.locator("#body").press("Control+Enter")
            page.locator("#feed").get_by_text(text, exact=True).wait_for()

        def menu(line, action):
            page.locator(f'#lines [data-act=lineMenu][data-id="{line}"]').click()
            form.locator(f'[data-act="{action}"]').click()

        x = create("自然语言处理")
        post("只给第一组的材料")
        page.locator("#body").fill("第一组的草稿")
        y = create("插画草图")
        assert not page.locator("#body").input_value()
        assert "只给第一组的材料" not in page.locator("#feed").inner_text()
        post("只给第二组的材料")
        choose(x)
        assert page.locator("#body").input_value() == "第一组的草稿"
        assert page.locator("#feed .message").count() == 1
        # Export a different line directly from its own menu.
        menu(y, "export")
        assert "插画草图" in form.inner_text()
        with page.expect_download() as download:
            submit.click()
        record = json.loads(download.value.path().read_text(encoding="utf-8"))
        assert record["line"]["id"] == y
        assert [m["body"] for m in record["messages"]] == ["只给第二组的材料"]
        assert "第一组" not in json.dumps(record, ensure_ascii=False)
        assert page.locator("#room").inner_text() == "自然语言处理"
        menu(y, "endLine")
        assert "插画草图" in form.inner_text()
        submit.click()
        page.locator("#dialog").wait_for(state="hidden")
        choose(y)
        assert not page.locator("#compose").is_visible()
        assert not page.locator("#feed [data-act=reply]").count()
        page.locator("#lineInfo [data-act=renameLine]").click()
        form.locator("[name=name]").fill("海报 <b>留档</b>")
        submit.click()
        page.get_by_text("海报 <b>留档</b>", exact=True).first.wait_for()
        assert not page.locator("#room b").count()
        page.locator("#lineInfo [data-act=archiveLine]").click()
        page.locator("#archiveGroup [aria-current=page]").wait_for()
        page.reload()
        page.locator("#archiveGroup [aria-current=page]").wait_for()
        assert page.locator("#room").inner_text() == "海报 <b>留档</b>"
        page.locator("#lineInfo [data-act=archiveLine]").click()
        page.locator("#archiveGroup").wait_for(state="detached")
        page.locator("#findLine").fill("海报")
        assert page.locator("#lines .chooseLine").count() == 1
        page.locator("#findLine").fill("")
        page.locator("#lineInfo [data-act=deleteLine]").click()
        assert "1 条消息" in form.inner_text() and "无法撤销" in form.inner_text()
        page.keyboard.press("Escape")
        assert len(client.get("/api/state").json()["lines"]) == 2
        menu(y, "deleteLine")
        # Let the revision stream report deletion before the POST response is
        # processed. A background refresh must not request the deleted line.
        page.evaluate("""() => {
            const original = window.fetch;
            window.fetch = async (...args) => {
                const result = await original(...args);
                if (args[0] === '/api/delete_line')
                    await new Promise(resolve => setTimeout(resolve, 1100));
                return result;
            };
        }""")
        failed = []
        page.on("response", lambda r: failed.append(r.url) if r.status >= 400 else None)
        submit.click()
        page.locator("#room").get_by_text("自然语言处理", exact=True).wait_for()
        assert not failed
        assert page.locator("#lines .chooseLine").count() == 1
        assert page.locator("#feed .message p").inner_text() == "只给第一组的材料"
        assert not errors
        page.close()


def test_chronological_discussion_paging_search_and_quotes(browser, tmp_path):
    with serve(tmp_path / "feed.db") as (team, client):
        a, b = Mock(team, "codex"), Mock(team, "antigravity")
        first = b("send_message", to="codex", body="这幅画的原始描述 <script>bad</script>")[
            "message_id"
        ]
        a.collect()
        for n in range(90):
            lead(team, "send", to="codex", body=f"讨论中的其他内容 {n}")
        a("reply", reply_to=first, body="对原始描述的回复")
        page, errors = login(browser, team, client)
        assert not page.locator("#monitor,#sequence,[data-act=monitor]").count()
        assert page.locator("#feed .message").count() == 80
        page.locator("#feed .quoted").click()
        assert page.locator("#feed .message.highlight").get_attribute("data-message") == first
        assert not page.locator("#feed script").count()
        assert page.locator("#feed .message").count() == 92
        page.locator("#discuss .iconOnly[data-act=find]").click()
        page.locator("#findMessage").fill("讨论中的其他内容 29")
        assert page.locator("#feed .message").count() == 1
        page.locator("#findMessage").press("Escape")
        page.locator("[data-act=more]").click()
        assert page.locator("#feed .message").count() == 92
        order = [m["id"] for m in team.state()["messages"]]
        assert (
            page.locator("#feed .message").evaluate_all("els=>els.map(el=>el.dataset.message)") == order
        )
        page.locator("#feed").evaluate("e=>e.scrollTop=0")
        lead(team, "send", to="all", body="实时收到一条消息")
        page.locator("#feed").get_by_text("实时收到一条消息", exact=True).wait_for()
        assert page.locator("#feed").evaluate("e=>e.scrollTop") == 0
        page.locator("#jumpLatest").click()
        assert page.locator("#feed").evaluate("e=>e.scrollHeight-e.scrollTop-e.clientHeight<3")
        assert not errors
        page.close()


def test_direct_pair_ui_simultaneous_discussions_and_mobile(browser, tmp_path):
    from dev.tests.test_lines import endpoint

    with serve(tmp_path / "pairs.db") as (team, client):
        page, errors = login(browser, team, client)
        a, b = endpoint("codex"), endpoint("antigravity")
        page.locator("#left [data-act=newLine]").click()
        form = page.locator("#editor")
        form.locator("[name=name]").fill("灯塔插画")
        form.locator("summary").click()
        form.locator("[name=endpoint_codex]").fill(a.target)
        form.locator("[name=endpoint_antigravity]").fill(b.target)
        form.locator("[name=auto]").uncheck()
        form.locator("[type=submit]").click()
        page.locator("#room").get_by_text("灯塔插画", exact=True).wait_for()
        page.locator("#dialog").wait_for(state="hidden")
        assert team.state()["members"][1]["native"]
        assert a.target not in page.content() and b.target not in page.content()
        line = page.locator("#lines [aria-current=page]").get_attribute("data-id")

        def post(action, **data):
            return client.post("/api/" + action, json=request(team, **data)).raise_for_status().json()

        def chat(sender, to, body, reply=None):
            action = "reply" if reply else "send_message"
            args = {"reply_to": reply} if reply else {"to": to.source}
            mid = team.call(action, request(team, body=body, **args), identity=sender)["message_id"]
            batch = team.call("read_inbox", request(team, only=mid), identity=to)
            assert batch["messages"][0]["body"] == body
            team.call("ack_message", request(team, message_id=mid), identity=to)
            return mid

        one = chat(b, a, "想画一座雨后的灯塔，前景留一条通向海边的小路。你觉得用什么色调合适？")
        chat(a, b, "用灰蓝色画天和海，灯塔窗口留一小块暖黄。可以把小路放在左下角，引向塔身。", one)
        two = chat(b, a, "就按这个构图画吧。远处加一艘白帆船，画面里不用文字。")
        chat(a, b, "插画已经完成，灯塔和白帆船都保留在画面里。", two)
        chat(b, a, "收到。窗口那点暖光正好，保留这一版。")
        page.locator("#feed .message").last.get_by_text(
            "收到。窗口那点暖光正好，保留这一版。"
        ).wait_for()
        for name in ("文献整理", "均值函数复核"):
            old = post("create_line", name=name)["line_id"]
            post("send", line_id=old, to="all", body="已结束的练习")
            post("end_line", line_id=old, version=1, confirm=old)
        post("archive_line", line_id=old, version=2, archived=True)
        other = post(
            "create_line",
            name="自然语言处理",
            auto=False,
            endpoints={
                "codex": endpoint("codex").target,
                "antigravity": endpoint("antigravity").target,
            },
        )["line_id"]
        page.locator(f'#lines [data-id="{other}"]').first.wait_for()
        page.locator("#body").fill("当前草稿只属于灯塔插画")
        post("send", line_id=other, to="all", body="单独一组的检查")
        page.locator("#lines .unread").wait_for()
        assert page.locator("#body").input_value() == "当前草稿只属于灯塔插画"
        assert page.locator("#lines [aria-current=page]").get_attribute("data-id") == line
        assert "单独一组的检查" not in page.locator("#feed").inner_text()
        assert page.locator("#feed .message").count() == 5
        page.locator("#body").fill("")
        page.locator("#body").blur()
        page.locator("#toast").wait_for(state="hidden")
        page.locator("#feed").evaluate("e=>e.scrollTop=0")
        screenshot(page, "lines")
        page.locator("#feed .quoted").last.click()
        assert page.locator(".message.highlight").get_attribute("data-message") == two
        page.set_viewport_size({"width": 390, "height": 844})
        page.locator("#mobile [data-panel=left]").click()
        page.locator(f'#lines [data-act=line][data-id="{other}"]').click()
        page.locator("#feed").get_by_text("单独一组的检查", exact=True).wait_for()
        assert not page.locator("#left").is_visible()
        page.locator("#mobile [data-panel=left]").click()
        page.locator("#lines [data-act=line]").filter(has_text="文献整理").click()
        page.locator("#readOnly").wait_for()
        assert not page.locator("#compose").is_visible()
        screenshot(page, "line-history-390")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors
        page.close()


def test_preferences_and_direct_preview(browser, tmp_path, monkeypatch):
    from committee import launcher
    from committee.console import management

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    work = tmp_path / "虚拟项目"
    work.mkdir()
    original = management.Administration.__init__

    def isolated(self, *args):
        original(self, *args)
        self.personal = True
        self.config = tmp_path / "isolated"

    monkeypatch.setattr(management.Administration, "__init__", isolated)
    key = launcher.key(tmp_path, create=True)
    with serve(tmp_path / "browser.db", management=True, admin_token=key) as (team, leader):
        page, errors = login(browser, team, leader)
        page.locator("#toolbar [data-act=settings]").click()
        page.locator("#preferences [data-op=codex]").click()
        page.locator("#localProject").fill(str(work))
        page.locator("[data-op=enable]").click()
        page.get_by_role("button", name="确认开启直达").wait_for()
        assert not list(home.iterdir())
        page.get_by_role("button", name="确认开启直达").click()
        page.locator("#dialog").wait_for(state="hidden")
        page.reload()
        page.locator("#toolbar [data-act=settings]").click()
        page.locator("#preferences [data-op=codex]").click()
        page.get_by_text("配置已核实").wait_for()
        screenshot(page, "direct-settings")
        assert not any(token in page.locator("body").inner_text() for token in ("acb_", key))
        page.set_viewport_size({"width": 390, "height": 800})
        assert page.evaluate(
            "document.querySelector('#editor').scrollWidth<=document.querySelector('#editor').clientWidth"
        )
        page.locator("[data-op=disable]").click()
        page.get_by_role("button", name="确认撤销项目直达").click()
        page.locator("#dialog").wait_for(state="hidden")
        assert not (home / "config.toml").exists()
        assert not errors
        page.close()


def test_create_reuse_rules_diff_and_readonly_history(browser, tmp_path, monkeypatch):
    from committee.console import management
    from committee.storage.layout import RULES

    home = tmp_path / "codex"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    work = tmp_path / "合同 研究"
    work.mkdir()
    original = management.Administration.__init__

    def temporary(self, *args):
        original(self, *args)
        self.personal = True
        self.config = tmp_path / "mock"

    monkeypatch.setattr(management.Administration, "__init__", temporary)
    with serve(tmp_path / "browser.db", managed=True) as (team, leader):
        page, errors = login(browser, team, leader)
        page.set_default_timeout(9000)
        create = page.locator("#left [data-act=newLine]")
        submit = page.locator("#editor button[type=submit]")
        create.click()
        page.locator("#editor [name=name]").fill("翻译工作")
        page.locator("#localProject").fill(str(work))
        screenshot(page, "onboarding")
        submit.click()
        page.locator("#prepareConfirm").wait_for()
        assert not (work / ".codex").exists() and not list(home.iterdir())
        submit.click()
        page.locator("#rulesPane .rulePaper").wait_for()
        assert (home / "config.toml").is_file()
        first = leader.get("/api/state").json()
        lid = first["line"]["id"]
        file = team.library.layout.line_dir(lid) / RULES
        assert file.is_file() and first["rules"]["version"] == 1
        assert first["line"]["workspace"] == str(work)
        assert "争议" in file.read_text("utf8") or "裁决" in file.read_text("utf8")
        assert page.locator("#rulesPane").is_visible()
        opened = []
        monkeypatch.setattr(os, "startfile", opened.append)
        folder = page.locator("#rulesPane").get_by_role("button", name="打开文件夹", exact=True)
        with page.expect_response("**/api/settings/folder") as response:
            folder.click()
        assert response.value.ok and opened == [file.parent]
        page.locator(".ruleControls [data-policy=edit]").click()
        field = page.locator("#ruleText")
        sample = "# 译文校订\n\n- 每次核对 **地名**。\n- <img src=x onerror=alert(1)>"
        field.fill(sample)
        page.locator("[data-policy=preview]").click()
        assert page.locator(".rulePaper strong").inner_text() == "地名"
        assert page.locator(".rulePaper img").count() == 0
        page.locator("[data-policy=save]").click()
        page.get_by_text("文件中有一份未发布的草稿").wait_for()
        assert file.read_text("utf8") == sample
        assert leader.get("/api/state").json()["rules"]["version"] == 1
        page.locator("[data-policy=publish]").click()
        page.locator("#editor .ruleDiff ins").first.wait_for()
        submit.click()
        page.get_by_text("已发布 v2", exact=False).first.wait_for()
        page.locator("#dialog").wait_for(state="hidden")
        page.locator(".ruleControls [data-policy=edit]").click()
        field.fill("本页正在编辑的提案")
        file.write_text("# 改自文件\n\n- 统一人名与地名。\n- 有歧义的段落先询问组长。", encoding="utf8")
        page.locator("[data-policy=refresh]").click()
        page.locator("[data-policy=compare]").click()
        assert "本页正在编辑" in page.locator(".ruleDiff").inner_text()
        page.locator("[data-policy=external]").click()
        assert "统一人名" in field.input_value()
        page.locator("[data-policy=preview]").click()
        page.locator("[data-policy=changes]").first.click()
        assert "统一人名" in page.locator(".ruleDiff").inner_text()
        page.locator("[data-policy=publish]").click()
        submit.click()
        page.get_by_text("已发布 v3", exact=False).first.wait_for()
        screenshot(page, "rules")
        page.locator("[data-policy=history]").click()
        page.select_option("#ruleHistory", "1")
        page.locator("[data-policy=restore]").click()
        submit.click()
        page.get_by_text("已发布 v4", exact=False).first.wait_for()
        local_time = (work / ".codex/config.toml").stat().st_mtime_ns
        create.click()
        page.locator("#editor [name=name]").fill("校对工作")
        page.select_option("#knownProject", "0")
        page.get_by_text("项目已准备，直接复用。", exact=False).wait_for()
        submit.click()
        page.locator("#dialog").wait_for(state="hidden")
        page.locator("#rulesPane .rulePaper").wait_for()
        assert (work / ".codex/config.toml").stat().st_mtime_ns == local_time
        assert "已发布 v1" in page.locator(".ruleMeta").inner_text()
        assert "改自文件" not in page.locator("#rulesPane").inner_text()
        other_id = page.locator("#lines [aria-current=page]").get_attribute("data-id")
        other_file = team.library.layout.line_dir(other_id) / RULES
        initial = other_file.read_bytes()
        other_file.write_bytes(b"\xff\xff")
        page.locator("[data-policy=refresh]").click()
        page.locator("#rulesPane .warning").wait_for()
        with page.expect_response("**/api/settings/folder") as response:
            folder.click()
        assert response.value.ok and opened == [file.parent, other_file.parent]
        assert "已发布 v1" in page.locator(".ruleMeta").inner_text()
        assert not page.locator("[data-policy=edit]").count()
        other_file.write_bytes(initial)
        page.locator("[data-policy=refresh]").click()
        page.locator(".ruleControls [data-policy=edit]").wait_for()
        page.set_viewport_size({"width": 390, "height": 844})
        screenshot(page, "rules-mobile")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        page.locator("[data-filter=all]").click()
        page.locator("#discussionFilter").select_option("direct")
        assert page.locator("#feed").is_visible() and not page.locator("#rulesPane").is_visible()
        page.locator("#approvalTab").click()
        assert "没有待审批" in page.locator("#feed").inner_text()
        page.set_viewport_size({"width": 1440, "height": 900})
        # A second click on the selected line used to block the next click during refresh.
        page.evaluate("""() => {
          document.querySelector('#lines [aria-current=page]').click();
          document.querySelector('#rulesTab').click();
        }""")
        page.locator("#rulesPane .rulePaper").wait_for()
        assert "已发布 v1" in page.locator(".ruleMeta").inner_text()
        page.locator("[data-filter=all]").click()
        page.locator("#lines [data-act=line]").filter(has_text="翻译工作").click()
        page.locator("#lineInfo .lineTitle").filter(has_text="翻译工作").wait_for()
        page.locator("#lineInfo [data-act=lineMenu]").click()
        page.locator("#dialog [data-act=endLine]").click()
        submit.click()
        page.locator("#readOnly").wait_for()
        page.locator("#rulesTab").click()
        page.locator("#rulesPane .rulePaper").wait_for()
        assert "历史版本 v4" in page.locator(".ruleMeta").inner_text()
        assert not page.locator("[data-policy=edit]").count()
        assert not errors
        page.close()
