"""以项目自带页面和真实 Controller 验证界面，不连接 QQ、微信或第三方模型。"""

from datetime import datetime
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
from playwright.async_api import async_playwright
import config
from llm_app.adapters.assistant_store import DesktopStore
from llm_app.desktop_controller import Controller
from llm_app.presentation.desktop_host import html_page

EDGE = (
    Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
    / "Microsoft/Edge/Application/msedge.exe"
)


@unittest.skipUnless(EDGE.is_file(), "需要 Windows Edge")
class MessageWorkbenchUI(unittest.IsolatedAsyncioTestCase):
    async def test_open_original_followup_calendar_and_history_in_rendered_app(self):
        with TemporaryDirectory() as temp:
            cfg = SimpleNamespace(**{k: v for k, v in vars(config).items() if k.isupper()})
            cfg.DRY_RUN = True
            c = Controller(cfg, store=DesktopStore(Path(temp) / "private"), no_qq=True)
            c.account = (12000, "ws://localhost:3/")
            c.choices = [c.account]
            c.session.started = True
            c.start = AsyncMock()
            db = c.mail.db
            sc = c.mail.scopes()
            ts = datetime(2026, 12, 7, 8).timestamp()
            for key, channel, acct, title in [
                (1, "QQ", "12000", "实验例会"),
                (2, "微信", "本机微信", "项目会议"),
            ]:
                text = "请参加 " + title + "，2026-12-10 15:00；请带上材料。"
                mid = db.append(
                    channel,
                    acct,
                    "private",
                    "42000",
                    "测试联系人",
                    "42000",
                    str(key),
                    text,
                    ts + key,
                    "incoming",
                    True,
                    origin="history",
                )
                db.commit(
                    [db.source(sc, mid)],
                    [
                        dict(
                            source=mid,
                            title=title,
                            quote=title + "，2026-12-10 15:00",
                            due="2026-12-10 15:00",
                            ownership="mine",
                        )
                    ],
                )
            c.mail.refresh()
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(executable_path=str(EDGE), headless=True)
                try:
                    page = await browser.new_page(viewport={"width": 1120, "height": 760}, locale="zh-CN")
                    errors = []
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

                    async def invoke(token, name, data):
                        if token != "test-session":
                            return {"ok": False}
                        try:
                            return {"ok": True, "value": await c.execute(name, data)}
                        except Exception as exc:
                            return {"ok": False, "error": str(exc)}

                    await page.expose_function("testBridge", invoke)
                    await page.add_init_script(
                        "window.pywebview={api:{call:(...args)=>window.testBridge(...args)}}"
                    )
                    await page.route(
                        "http://cgent.test/",
                        lambda route: route.fulfill(
                            content_type="text/html; charset=utf-8", body=html_page("test-session")
                        ),
                    )
                    await page.goto("http://cgent.test/")
                    self.assertEqual(await page.title(), "桌面助手")
                    await page.locator('[data-page="messages"]').click()
                    await page.locator("#agendaAlerts").get_by_text("日程冲突").wait_for()
                    await page.get_by_label("消息回复预设提示词", exact=True).fill("简洁的测试助理")
                    await page.get_by_role("button", name="保存提示词", exact=True).click()
                    await page.locator("#replyPresetState").get_by_text("已保存", exact=False).wait_for()
                    await (
                        page.locator("#inboxTodos .mail-task", has_text="实验例会")
                        .get_by_text("查看原文与资料")
                        .click()
                    )
                    await page.locator("#taskDialog mark").get_by_text("实验例会", exact=False).wait_for()
                    self.assertIn("请带上材料。", await page.locator("#taskContent pre").inner_text())
                    await page.locator("#taskContent select").select_option("待我回复")
                    await page.get_by_role("button", name="保存跟进与时间", exact=True).click()
                    await page.locator("#toast").get_by_text("已保存", exact=True).wait_for()
                    report = Path(os.environ.get("CGENT_QA_OUTPUT", temp))
                    report.mkdir(parents=True, exist_ok=True)
                    await page.screenshot(path=str(report / "事项原文.png"))
                    await page.locator("#closeTask").click()
                    await page.locator("#taskFilter").select_option(label="待我回复")
                    self.assertEqual(await page.locator("#inboxTodos .mail-task").count(), 1)
                    await page.locator("#mailArchive summary").click()
                    await page.locator("#mailQuery").fill("请带上材料")
                    await page.locator("#searchMail").click()
                    await page.locator("#mailMatches button").first.click()
                    await page.locator("#taskContent mark").get_by_text("请带上材料").wait_for()
                    await page.locator("#closeTask").click()
                    await page.set_viewport_size({"width": 488, "height": 640})
                    self.assertLessEqual(await page.evaluate("document.documentElement.scrollWidth"), 489)
                    await page.screenshot(path=str(report / "小窗消息.png"))
                    self.assertFalse(errors, errors)
                finally:
                    await browser.close()
                    await c.stop()
