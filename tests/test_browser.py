"""Headless checks against fresh team databases. No vendor GUI or persistent browser profile."""

import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from committee import wake
from committee.demo import build
from committee.simulation import lead, request
from tests.support import Mock, serve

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


def test_codex_binding_and_live_reachability_are_separate(browser, tmp_path):
    from tests.test_native import link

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
        page.locator("[data-act=monitor]").click()
        detail = page.locator("#historyDetail")
        detail.get_by_text("当前检查", exact=False).wait_for()
        assert "Codex · 待核实" in detail.inner_text()
        routes[binding] = dict(check, status="local")
        detail.get_by_text("当前检查", exact=False).wait_for(state="hidden")
        assert "当时记录 · 通知结果未知" in detail.inner_text()
        item = team.state()["deliveries"][0]
        assert item["message_id"] == mid and item["state"] == "uncertain"
        assert not errors
        page.close()


def screenshot(page, name):
    if os.environ.get("COMMITTEE_SCREENSHOTS") == "1":
        root = Path("artifacts")
        root.mkdir(exist_ok=True)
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
        page.locator("#right .proof").wait_for()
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
        page.locator("#teamCount").wait_for()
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


def test_approve_link_enable_stop_and_manual_address(browser, tmp_path):
    from uuid import uuid4

    from committee.desktop import Identity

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
        submit.click()
        toggle.wait_for()
        assert team.state()["members"][0]["native"]["auto"]
        assert not errors
        page.close()


def test_monitor_sequence_live_and_historical(browser, tmp_path):
    instance, _ = build(tmp_path)
    with serve(instance.store.path, instance.settings) as (team, leader):
        page, errors = login(browser, team, leader)
        page.locator("[data-act=monitor]").click()
        page.locator("#historyDetail h2").wait_for()
        assert page.url.endswith("/#monitor")
        assert page.locator("#lanes div").all_inner_texts() == [
            "时间 ↓",
            "组长",
            "Codex",
            "Antigravity",
        ]
        assert page.locator("#overviewTrack svg").count() == 1
        assert page.locator("#steps .eventRow[aria-current=true]").is_visible()
        assert page.locator("#sequence").evaluate("e=>e.scrollHeight-e.scrollTop-e.clientHeight<3")
        assert page.locator("#follow").get_attribute("aria-pressed") == "true"
        both = team.state()
        selected = next(m for m in both["messages"] if m["kind"] == "task" and m["sender"] == "codex")
        entry = next(
            e for e in both["timeline"] if e["ref"] == selected["id"] and e["category"] == "message"
        )
        page.locator("[data-step=first]").click()
        assert "核查空数组当前行为" in page.locator("#historyDetail").inner_text()
        assert "ValueError" not in page.locator("#historyDetail").inner_text()
        assert page.locator("#steps .eventRow").first.locator("svg use").count() == 2
        row = page.locator(f'[data-n="{entry["n"]}"]')
        assert (
            row.get_attribute("data-from") == "codex" and row.get_attribute("data-to") == "antigravity"
        )
        assert row.locator("svg use").get_attribute("href") == "#towardRight"
        row.click()
        assert "独立设计边界测试" in page.locator("#historyDetail").inner_text()
        assert "已确认" not in page.locator(".eventDelivery").inner_text()
        assert (
            page.locator("#steps [data-from=antigravity][data-to=codex] svg use").first.get_attribute(
                "href"
            )
            == "#towardLeft"
        )
        screenshot(page, "monitor")
        page.locator("#historyDetail").get_by_text("下一次收件变化", exact=False).click()
        assert "已领取" in page.locator("#historyDetail").inner_text()
        page.locator("[data-step=reset]").click()
        page.locator("#historyKind").select_option("message")
        assert page.locator("#historyPosition").inner_text().endswith("/ " + str(len(both["messages"])))
        page.locator("#historyFrom").select_option("codex")
        page.locator("#historyTo").select_option("antigravity")
        page.locator("#historySearch").fill("请附异常类型")
        page.locator("#historyDetail").get_by_text("跳到被回复的消息").click()
        assert "需记录实际异常类型吗" in page.locator(".originalText").inner_text()
        page.locator("[data-step=reset]").click()
        page.locator("#overviewTrack").press("Home")
        pinned = page.locator("#historyDetail").inner_text()
        lead(team, "send", to="all", body="新消息 <img src=x onerror=alert(1)>")
        page.get_by_text("新增 1 · 回到最新").wait_for()
        assert page.locator("#historyDetail").inner_text() == pinned
        page.locator("#follow").click()
        assert "新消息 <img" in page.locator(".originalText").inner_text()
        assert not page.locator("#monitor img").count()
        lead(team, "send", to="codex", body="实时推送")
        page.locator(".originalText").get_by_text("实时推送").wait_for()
        page.reload()
        page.locator("#historyDetail .originalText").wait_for()
        assert "实时推送" in page.locator(".originalText").inner_text()
        for w, h in [(1280, 720), (1000, 730), (760, 900), (641, 750), (390, 844), (320, 660)]:
            page.set_viewport_size({"width": w, "height": h})
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            assert page.evaluate("""[...document.querySelectorAll('#bar,#monitor,#historyFilters,#historyDetail')]
                      .every(el=>el.scrollWidth<=el.clientWidth+1)"""), w
            if w == 390:
                screenshot(page, "monitor-mobile")
        page.locator("[data-act=workgroup]").click()
        page.locator("#feed").wait_for()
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
        assert popup.locator("#monitor").count() == 1, trace
        popup.locator("#monitor").wait_for(timeout=5000)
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


def test_monitor_long_history_positions_and_approval(browser, tmp_path):
    from uuid import uuid4

    from committee import mail
    from committee.protocol import Identity

    with serve(tmp_path / "long.db") as (team, leader):
        with team.store.transaction() as db:
            for i in range(1000):
                mail.enqueue(db, team.clock(), "leader", "codex", f"历史消息 {i + 1:04d}")
            team.store.changed(db)
        page, errors = login(browser, team, leader)
        page.locator("[data-act=monitor]").click()
        page.locator("#historyDetail .originalText").wait_for()
        timeline = page.locator("#sequence")
        thumbnail = page.locator("#overviewTrack")
        count = page.locator("#historyPosition")
        assert count.inner_text() == "1000 / 1000"
        assert page.locator("#steps .eventRow").count() < 75
        assert page.locator("#historyDetail .originalText").inner_text() == "历史消息 1000"
        thumb = thumbnail.bounding_box()
        thumbnail.click(position={"x": 20, "y": thumb["height"] * 0.25})
        chosen = int(count.inner_text().split("/")[0])
        assert 246 <= chosen <= 254
        assert page.locator("#historyDetail .originalText").inner_text() == f"历史消息 {chosen:04d}"
        assert page.locator("#steps .eventRow[aria-current=true]").is_visible()
        top = timeline.evaluate("e=>e.scrollTop")
        lead(team, "send", to="codex", body="最后一条")
        page.get_by_text("新增 1 · 回到最新").wait_for()
        assert timeline.evaluate("e=>e.scrollTop") == top
        page.locator("#follow").click()
        assert page.locator("#historyDetail .originalText").inner_text() == "最后一条"
        page.locator("#historySearch").fill("历史消息 0583")
        assert count.inner_text() == "1 / 1"
        assert page.locator("#steps .eventRow").count() == 1
        page.locator("#historySearch").fill("absent")
        assert page.locator("#noHistory").is_visible()
        assert not page.locator("#steps .eventRow").count()
        page.locator("[data-step=reset]").click()
        identity = Identity("codex", str(uuid4()))
        team.call("connect", request(team), identity=identity)
        page.locator("#waitingLinks").click()
        page.locator("#proposals").wait_for()
        assert identity.target[-8:] in page.locator("#proposals").inner_text()
        assert identity.target not in page.content()
        page.locator("[data-act=declineLink]").click()
        page.locator("#proposals").wait_for(state="hidden")
        assert not errors
        page.close()


def test_monitor_no_future_result_on_prior_disagreement_and_follow_replies(browser, tmp_path):
    # Equal timestamps are intentional. Version alone does not associate a result
    # with an ordinary earlier message or make a claim a completed review.
    with serve(tmp_path / "pre.db", clock=lambda: 1800000000) as (team, leader):
        left, right = Mock(team, "codex"), Mock(team, "antigravity")
        task = lead(
            team,
            "create_task",
            to="codex",
            reviewer="antigravity",
            title="先后顺序",
            instruction="核对一个问题",
            acceptance=["交回测试结果"],
        )
        refs = {"task_id": task["task_id"], "version": 1}
        left.collect()
        right.collect()
        left("respond_task", **refs, decision="accept")
        question = right("send_message", **refs, to="codex", kind="disagreement", body="有一点疑问")
        left.collect()
        left("reply", reply_to=question["message_id"], version=1, body="正在查证")
        result = left(
            "submit_result", **refs, summary="后来的成果", evidence=["证据通过"], artifacts=["work/ok"]
        )
        right.collect()
        right("review_result", **refs, result_id=result["result_id"], verdict="pass", comment="已核对")
        page, errors = login(browser, team, leader)
        page.locator("[data-act=monitor]").click()
        page.locator(".eventRow").filter(has_text="有一点疑问").click()
        detail = page.locator("#historyDetail")
        assert "后来的成果" not in detail.inner_text()
        assert "已核对" not in detail.inner_text()
        detail.get_by_text("查看 Codex 的回复", exact=False).click()
        assert "正在查证" in detail.inner_text()
        detail.get_by_text("跳到被回复的消息").click()
        assert "有一点疑问" in detail.inner_text()
        page.locator("#follow").click()
        assert "后来的成果" in detail.inner_text()
        assert "已核对" in detail.inner_text()
        assert not errors
        page.close()
