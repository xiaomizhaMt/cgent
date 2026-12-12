import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from playwright.async_api import async_playwright

import config
from llm_app.activity import emit
from llm_app.adapters.assistant_store import DesktopStore
from llm_app.application.turn_guidance import generate_final
from llm_app.contracts import ModelReply
from llm_app.desktop_controller import Controller
from llm_app.presentation.desktop_host import html_page

EDGE = (
    Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
    / "Microsoft/Edge/Application/msedge.exe"
)


@unittest.skipUnless(EDGE.is_file(), "需要本机 Edge")
class ComposerQueueUI(unittest.IsolatedAsyncioTestCase):
    async def test_busy_settings_queue_pause_memory_and_two_daily_times(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = Path(os.environ.get("CGENT_COMPOSER_QA", tmp))
            out.mkdir(parents=True, exist_ok=True)
            cfg = SimpleNamespace(**{k: v for k, v in vars(config).items() if k.isupper()})
            cfg.PROJECT_DIR, cfg.MODELS_DIR, cfg.SNOWLUMA_DIR = root, root / "models", root / "empty"
            cfg.MODEL_FILE, cfg.NUM_CTX, cfg.NUM_PREDICT = "示例模型.gguf", 262144, 777
            cfg.MODELS_DIR.mkdir()
            (cfg.MODELS_DIR / cfg.MODEL_FILE).write_bytes(b"GGUF\x03\0\0\0")
            c = Controller(cfg, no_qq=True, store=DesktopStore(root / "state"))
            c.start = AsyncMock()
            c.session.started = True
            c.session.model_label = "本次启动 示例模型.gguf"
            c.memory_enabled = False
            c.note_change("save", "回答习惯", "优先给出简体中文结论")
            entered = asyncio.Event()
            calls = []

            async def generate(messages, options):
                text = messages[-1]["content"]
                calls.append(text)
                if text in {"第一条", "待引导的回答"}:
                    emit("model", name="测试模型")
                    if text == "待引导的回答":
                        emit("text", delta="**计划**\n\n| 项目 | 内容 |\n|---|---|\n| 时间 | **周三下午** |")
                    emit("count", tokens=1)
                    await asyncio.sleep(0.14)
                    emit("count", tokens=4)
                    entered.set()
                    await asyncio.Future()
                return ModelReply("已处理" + text, "", 0)

            async def answer(messages, *, text, memory):
                return await generate_final(SimpleNamespace(generate=generate), messages)

            c.session.answerer = SimpleNamespace(answer=answer)
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(executable_path=str(EDGE), headless=True)
                try:
                    page = await browser.new_page(viewport={"width": 1110, "height": 760}, locale="zh-CN")
                    errors = []
                    page.on("pageerror", lambda e: errors.append(str(e)))

                    async def bridge(token, name, data):
                        try:
                            assert token == "turn-qa"
                            return {"ok": True, "value": await c.execute(name, data)}
                        except Exception as exc:
                            return {"ok": False, "error": str(exc)}

                    await page.expose_function("qaBridge", bridge)
                    await page.add_init_script(
                        "window.pywebview={api:{call:(...args)=>window.qaBridge(...args)}}"
                    )
                    await page.route(
                        "http://cgent.test/",
                        lambda r: r.fulfill(
                            content_type="text/html; charset=utf-8", body=html_page("turn-qa")
                        ),
                    )
                    await page.goto("http://cgent.test/")
                    await page.locator("#statePill.local-ready").wait_for()
                    self.assertEqual(
                        await page.locator("#statePill").evaluate("e=>getComputedStyle(e).color"),
                        "rgb(53, 98, 71)",
                    )
                    self.assertEqual(await page.locator("#actionState,#cancelBtn").count(), 0)
                    prompt = page.get_by_label("对话输入", exact=True)
                    primary = page.locator("#sendBtn")

                    async def submit(text):
                        await prompt.fill(text)
                        await primary.click()
                        await page.wait_for_function("() => !document.getElementById('prompt').value")

                    await submit("第一条")
                    await asyncio.wait_for(entered.wait(), 3)
                    await page.locator("#liveTurn").get_by_text("tok/s", exact=False).wait_for()
                    self.assertEqual(await primary.get_attribute("aria-label"), "暂停本轮和队列")
                    await page.locator('[data-page="settings"]').click()
                    await page.wait_for_function(
                        "()=>document.getElementById('modelsSelect').value==='示例模型.gguf'"
                    )
                    self.assertEqual(await page.locator("#prefNUM_CTXChoices").input_value(), "262144")
                    self.assertTrue(await page.locator("#prefNUM_CTX").is_hidden())
                    self.assertEqual(await page.locator("#prefNUM_PREDICTChoices").input_value(), "custom")
                    self.assertEqual(await page.locator("#prefNUM_PREDICT").input_value(), "777")
                    self.assertEqual(await page.locator("#sendMode").input_value(), "queue")
                    self.assertNotIn("词元", await page.locator("#modelFields").inner_text())
                    await page.get_by_role("button", name="查看记忆", exact=True).click()
                    await (
                        page.locator("#longNotes")
                        .get_by_text("优先给出简体中文结论", exact=False)
                        .wait_for()
                    )
                    self.assertTrue(await page.locator("#memoryNotes").is_visible())
                    await page.screenshot(path=str(out / "查看记忆.png"), animations="disabled")
                    await page.keyboard.press("Escape")
                    await page.locator('[data-page="chat"]').click()
                    await submit("第二条")
                    await submit("第三条")
                    await submit("待删除")
                    row = page.locator(".queued-turn").filter(has_text="第二条")
                    await row.get_by_role("button", name="更多操作").click()
                    await page.locator("#queueEdit").click()
                    await page.locator("#queueEditText").fill("改后的第二条")
                    await page.locator("#queueEditSave").click()
                    await (
                        page.locator(".queued-turn")
                        .filter(has_text="待删除")
                        .get_by_role("button", name="移除排队消息")
                        .click()
                    )
                    await page.screenshot(path=str(out / "生成与排队.png"), animations="disabled")
                    await primary.click()
                    await page.get_by_text("队列已暂停 · 2", exact=True).wait_for()
                    await page.wait_for_function("()=>!document.getElementById('liveTurn')")
                    self.assertEqual(calls, ["第一条"])
                    await page.locator("#resumeQueue").click()
                    await page.locator("#timeline").get_by_text("已处理第三条", exact=True).wait_for()
                    self.assertEqual(calls, ["第一条", "改后的第二条", "第三条"])
                    await submit("待引导的回答")
                    await page.locator("#liveTurn").get_by_text("tok/s", exact=False).wait_for()
                    table = page.locator("#liveTurn .table-scroll td strong")
                    await table.wait_for()
                    await prompt.fill("改成一句话")
                    box = await table.bounding_box()
                    await page.mouse.move(box["x"], box["y"] + box["height"] / 2)
                    await page.mouse.down()
                    await page.mouse.move(box["x"] + box["width"], box["y"] + box["height"] / 2, steps=4)
                    await page.mouse.up()
                    await page.get_by_role("button", name="添加到对话").click()
                    self.assertEqual(await prompt.input_value(), "改成一句话")
                    self.assertEqual(await page.locator("#contextRow .quote-chip").inner_text(), "周三下午")
                    await primary.click()
                    await (
                        page.locator(".queued-turn")
                        .filter(has_text="改成一句话")
                        .get_by_role("button", name="插入")
                        .click()
                    )
                    await page.locator("#timeline .turn.answer").filter(has_text="用户补充要求").wait_for()
                    self.assertIn("待引导的回答", calls[-1])
                    self.assertIn("改成一句话", calls[-1])
                    self.assertIn("周三下午", calls[-1])
                    self.assertEqual(await page.locator(".turn-quote").inner_text(), "周三下午")
                    await submit("每天早上10点与晚上10点帮我查看qq与微信有没有待办事项")
                    await page.locator('[data-page="schedules"]').click()
                    await (
                        page.locator("#scheduleJobs")
                        .get_by_text("每天 10:00、22:00", exact=False)
                        .wait_for()
                    )
                    self.assertEqual(await page.locator("#scheduleCreate").inner_text(), "让模型安排")
                    await page.screenshot(path=str(out / "早晚待办.png"), animations="disabled")
                    self.assertEqual(errors, [])
                finally:
                    await c.stop()
                    await browser.close()
