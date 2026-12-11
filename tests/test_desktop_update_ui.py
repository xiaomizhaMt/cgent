"""真实 Edge 页面 + 临时资料；不连接联系人、第三方模型或真实账号。"""

import asyncio
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from playwright.async_api import async_playwright

import config
from llm_app.activity import emit, step
from llm_app.adapters.assistant_store import DesktopStore
from llm_app.application.models import ModelService
from llm_app.application.schedules import PLAN_PROMPT
from llm_app.bootstrap import build_answerer
from llm_app.contracts import ModelInfo, ModelReply
from llm_app.desktop_controller import Controller
from llm_app.presentation.desktop_host import html_page

EDGE = (
    Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
    / "Microsoft/Edge/Application/msedge.exe"
)


@unittest.skipUnless(EDGE.exists(), "需要本机 Edge")
class UpdatedDesktopUI(unittest.IsolatedAsyncioTestCase):
    async def test_chat_settings_and_schedules(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = Path(os.environ.get("CGENT_NEW_UI_QA", tmp))
            output.mkdir(parents=True, exist_ok=True)
            cfg = SimpleNamespace(**{k: v for k, v in vars(config).items() if k.isupper()})
            cfg.PROJECT_DIR = root
            cfg.LLAMA_PRESETS_DIR = root / "presets"
            cfg.SYNC_LLAMA_UI = False
            cfg.SYSTEM_PROMPT = "用简体中文回答，数字和时间以原文为准。"
            cfg.WEB_SEARCH_AUTO_ENABLED = False
            with patch("llm_app.desktop_controller.account_choices", return_value=[]):
                c = Controller(cfg, store=DesktopStore(root / "test-data"), no_qq=True)
            c.start = AsyncMock()
            c.session.started = True
            c.account = (23000, "ws://localhost:2")
            c.choices = [c.account]
            release = asyncio.Event()
            start_answer = asyncio.Event()

            class Engine:
                info = ModelInfo("界面演示模型", 8192, 512, True)

                async def close(self):
                    pass

                async def generate(self, messages, options=None):
                    if messages[0]["content"] == PLAN_PROMPT:
                        p = dict(
                            title="课程安排",
                            kind="reminder",
                            instruction="核对今天的课程安排。",
                            channel="全部",
                            first=(datetime.now() + timedelta(days=1)).strftime("%Y-%m-%dT09:00"),
                            repeat="daily",
                            minutes=0,
                        )
                        return ModelReply(json.dumps(p, ensure_ascii=False), "", 0)
                    with step("运行本地模型", "llama completion · 界面测试"):
                        emit("thought", delta="这是一段用于验证折叠区的模型示例输出。")
                        emit("count", tokens=22)
                        emit("rate", value=17.5)
                        await start_answer.wait()
                        emit("thought_end")
                        emit("text", delta="我可以帮你查看已经收录的消息。")
                        await release.wait()
                        return ModelReply("我可以帮你查看已经收录的消息。", "", 1)

            c.session.service = ModelService(Engine(), cfg.SYSTEM_PROMPT)
            c.session.answerer = build_answerer(cfg, c.session.service)
            c.session.model_label = "本次启动 界面演示模型"
            db = c.mail.db
            mid = db.append(
                "QQ",
                "23000",
                "private",
                "45678",
                "课程小组",
                "45678",
                "sample",
                "请把周五的演示提纲整理好。",
                datetime.now().timestamp(),
                "incoming",
                True,
            )
            db.commit(
                [db.source(c.mail.scopes(), mid)],
                [dict(source=mid, title="整理演示提纲", quote="演示提纲", due="", ownership="mine")],
            )
            c.mail.refresh()
            errors = []
            slow_catalog = False
            scan_started, finish_scan = asyncio.Event(), asyncio.Event()
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(executable_path=str(EDGE), headless=True)
                try:
                    page = await browser.new_page(viewport={"width": 1100, "height": 760}, locale="zh-CN")

                    async def invoke(token, name, data):
                        if token != "qa":
                            return {"ok": False}
                        try:
                            if name == "model_view" and slow_catalog:
                                scan_started.set()
                                await finish_scan.wait()
                            return {"ok": True, "value": await c.execute(name, data)}
                        except Exception as exc:
                            return {"ok": False, "error": str(exc)}

                    await page.expose_function("qaBridge", invoke)
                    await page.add_init_script("window.pywebview={api:{call:(...a)=>window.qaBridge(...a)}}")
                    await page.route(
                        "http://cgent.test/",
                        lambda route: route.fulfill(
                            content_type="text/html; charset=utf-8", body=html_page("qa")
                        ),
                    )
                    page.on("pageerror", lambda err: errors.append(str(err)))
                    page.on(
                        "console", lambda m: errors.append(m.text) if m.type in ("error", "warning") else None
                    )
                    await page.goto("http://cgent.test/")
                    await page.locator("#localState").get_by_text("本机在线").wait_for()
                    self.assertEqual(await page.title(), "桌面助手")
                    self.assertEqual(page.url, "http://cgent.test/")
                    self.assertEqual(await page.locator("vite-error-overlay,nextjs-portal").count(), 0)
                    prompt = page.get_by_label("对话输入")
                    self.assertTrue(await prompt.evaluate("e=>e.matches(':placeholder-shown')"))
                    await prompt.fill("你好")
                    self.assertFalse(await prompt.evaluate("e=>e.matches(':placeholder-shown')"))
                    await prompt.press("Shift+Enter")
                    self.assertIn("\n", await prompt.input_value())
                    await prompt.press("Enter")
                    await page.locator("#liveTurn").get_by_text("17.5 tok/s", exact=False).wait_for()
                    await page.locator("#liveTurn .run-thought pre").wait_for()
                    self.assertFalse(await page.locator("#liveTurn .run-steps").evaluate("d=>d.open"))
                    await page.locator("#liveTurn .run-steps summary").click()
                    await page.locator("#liveTurn .run-step code").wait_for()
                    await page.locator("#liveTurn .run-steps summary").click()
                    self.assertEqual(await page.locator("#timeline .empty").count(), 0)
                    start_answer.set()
                    await page.wait_for_function(
                        "document.querySelector('#liveTurn .run-thought')?.open === false"
                    )
                    await page.locator("#liveTurn .run-thought summary").click()
                    await page.locator("#liveTurn .run-thought pre").wait_for()
                    await page.locator("#liveTurn .run-thought summary").click()
                    await page.screenshot(path=str(output / "对话生成.png"))
                    release.set()
                    await page.locator("#liveTurn").wait_for(state="detached")
                    await page.locator(".turn.answer .run-meta").get_by_text("用时", exact=False).wait_for()
                    self.assertFalse(await page.locator(".turn.answer .run-steps").evaluate("d=>d.open"))
                    prior_answer = await page.locator(".turn.answer").first.element_handle()
                    await prompt.fill("查看我的qq今天有没有人发来我要做的事")
                    await prompt.press("Enter")
                    await (
                        page.locator(".turn.tool .utterance")
                        .get_by_text("整理演示提纲", exact=False)
                        .wait_for()
                    )
                    await page.get_by_role("button", name="查看事项 #1 原文").click()
                    await page.locator("#taskContent pre").get_by_text("周五", exact=False).wait_for()
                    await page.locator("#closeTask").click()
                    self.assertTrue(await prior_answer.evaluate("el => el.isConnected"))
                    await page.locator('[data-page="settings"]').click()
                    await page.get_by_label("普通对话预设提示词").fill("用简短中文回答。")
                    await page.locator("#saveSystemPrompt").click()
                    await page.locator("#systemPromptState").get_by_text("已保存", exact=False).wait_for()
                    await page.locator("#goReplyPreset").click()
                    self.assertTrue(
                        await page.locator("#messageReplyPreset").evaluate("e=>document.activeElement===e")
                    )
                    await page.locator('[data-page="schedules"]').click()
                    await page.locator("#scheduleText").fill("每天上午九点提醒我检查课程安排")
                    await page.locator("#scheduleCreate").click()
                    card = page.locator("#scheduleJobs .mail-task").first
                    await card.get_by_text("课程安排", exact=True).wait_for()
                    await card.get_by_role("button", name="暂停").click()
                    await card.get_by_text("已暂停", exact=False).wait_for()
                    await card.get_by_role("button", name="立即检查").click()
                    c.schedules.start()
                    await page.locator("#scheduleEvents summary").first.click()
                    await page.locator("#scheduleEvents pre").get_by_text("课程安排", exact=False).wait_for()
                    await page.screenshot(path=str(output / "定时任务.png"))
                    slow_catalog = True
                    await page.locator('[data-page="settings"]').click()
                    await asyncio.wait_for(scan_started.wait(), 3)
                    await page.locator("#prefNUM_CTXChoices").select_option("16384")
                    await page.locator("#prefNUM_PREDICTChoices").select_option("custom")
                    await page.locator("#prefNUM_PREDICT").fill("678")
                    await page.locator("#applyModel").click()
                    finish_scan.set()
                    await page.wait_for_function(
                        "document.querySelector('#modelApplied').textContent.includes('678')"
                    )
                    saved = json.loads((root / "config.local.json").read_text(encoding="utf8"))
                    self.assertEqual(saved["model_profile"]["NUM_CTX"], 16384)
                    self.assertEqual(saved["model_profile"]["NUM_PREDICT"], 678)
                    self.assertEqual(saved["SYSTEM_PROMPT"], "用简短中文回答。")
                    await page.screenshot(path=str(output / "模型设置.png"))
                    await page.locator("#toast").wait_for(state="hidden", timeout=10000)
                    await page.locator("#settings").evaluate("e=>e.scrollTop=0")
                    await page.locator("#systemPrompt").scroll_into_view_if_needed()
                    await page.screenshot(path=str(output / "提示词入口.png"))
                    # 使用这次真实渲染的三个页面作为输入，检查缩略图来自本轮附件。
                    c.tools.vision.describe = AsyncMock(
                        return_value="这三张截图分别是对话、定时任务和模型设置。"
                    )
                    await page.locator('[data-page="chat"]').click()
                    await page.locator("#imageFile").set_input_files(
                        [str(output / n) for n in ("对话生成.png", "定时任务.png", "提示词入口.png")]
                    )
                    await page.wait_for_function(
                        "document.querySelectorAll('#contextRow .chip img').length===3"
                    )
                    await prompt.fill("查看这三张界面截图。")
                    await prompt.press("Enter")
                    gallery = (
                        page.locator(".turn.answer details")
                        .filter(has=page.get_by_text("已查看 3 张图像", exact=True))
                        .last
                    )
                    await gallery.locator("summary").wait_for()
                    self.assertFalse(await gallery.evaluate("e=>e.open"))
                    self.assertEqual(await page.locator("#timeline .speaker").count(), 0)
                    await gallery.locator("summary").focus()
                    await page.keyboard.press("Enter")
                    await gallery.locator(".fold-gallery img").nth(2).wait_for()
                    self.assertTrue(
                        await gallery.locator("img").evaluate_all(
                            "imgs=>imgs.every(i=>i.complete&&i.naturalWidth>0)"
                        )
                    )
                    self.assertNotIn("data:image", json.dumps(c.journal.latest()))
                    await gallery.locator("summary").evaluate("e=>e.blur()")
                    await page.mouse.move(1, 1)
                    await page.screenshot(path=str(output / "活动记录.png"))
                    box = await gallery.bounding_box()
                    await page.screenshot(
                        path=str(output / "折叠行展开.png"),
                        animations="disabled",
                        clip={
                            "x": box["x"] - 7,
                            "y": box["y"] - 4,
                            "width": min(450, box["width"]),
                            "height": box["height"] + 8,
                        },
                    )
                    await gallery.locator("summary").click()
                    self.assertFalse(await gallery.evaluate("e=>e.open"))
                    await gallery.locator("summary").evaluate("e=>e.blur()")
                    await page.mouse.move(1, 1)
                    box = await gallery.bounding_box()
                    await page.screenshot(
                        path=str(output / "折叠行收起.png"),
                        animations="disabled",
                        clip={
                            "x": box["x"] - 7,
                            "y": box["y"] - 4,
                            "width": min(450, box["width"]),
                            "height": box["height"] + 8,
                        },
                    )
                    self.assertEqual(
                        await page.locator(".toolpane details > summary:not(.fold-toggle)").count(), 0
                    )
                    await page.set_viewport_size({"width": 488, "height": 640})
                    self.assertLessEqual(await page.evaluate("document.documentElement.scrollWidth"), 489)
                    await page.screenshot(path=str(output / "小窗对话.png"))
                    self.assertFalse(errors, errors)
                finally:
                    finish_scan.set()
                    start_answer.set()
                    release.set()
                    await browser.close()
                    await c.stop()
