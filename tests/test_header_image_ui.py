"""在真实 WebView 页面中验证硬件开关和本轮原图预览，服务与来信均使用隔离数据。"""

import asyncio
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from PIL import Image, ImageDraw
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
class HeaderAndImageUI(unittest.IsolatedAsyncioTestCase):
    async def test_settings_sampling_and_full_resolution_during_and_after_turn(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            cfg = SimpleNamespace(**{k: v for k, v in vars(config).items() if k.isupper()})
            cfg.PROJECT_DIR, cfg.SNOWLUMA_DIR = root, root / "bridge"
            c = Controller(cfg, no_qq=True, store=DesktopStore(root / "private"))
            c.session.started = True
            c.session.model_label = "本次启动 界面测试"
            c.start = AsyncMock()
            release = asyncio.Event()

            async def describe(*args, **kwargs):
                await release.wait()
                return "已查看这张测试图片。"

            c.tools.vision.describe = describe
            screenshot_dir = Path(os.environ.get("CGENT_QA_OUTPUT", temp))
            screenshot_dir.mkdir(parents=True, exist_ok=True)
            sample = root / "预览测试.png"
            picture = Image.new("RGB", (2400, 1200), "#f1efe9")
            draw = ImageDraw.Draw(picture)
            for i, color in enumerate(("#a55035", "#ebe1d4", "#68836b", "#d1d9c8")):
                draw.rectangle((120 + i * 560, 210, 390 + i * 560, 990), fill=color)
            picture.save(sample)
            errors = []
            reads = []
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(executable_path=str(EDGE), headless=True)
                try:
                    page = await browser.new_page(
                        viewport={"width": 1110, "height": 760}, locale="zh-CN", reduced_motion="reduce"
                    )
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

                    async def bridge(token, name, data):
                        try:
                            self.assertEqual(token, "test-session")
                            if name == "hardware_sample":
                                reads.append(1)
                            return {"ok": True, "value": await c.execute(name, data)}
                        except Exception as exc:
                            return {"ok": False, "error": str(exc)}

                    await page.expose_function("testBridge", bridge)
                    await page.add_init_script(
                        "window.pywebview={api:{call:(...args)=>window.testBridge(...args)}}"
                    )
                    await page.route(
                        "http://cgent.test/",
                        lambda r: r.fulfill(
                            content_type="text/html; charset=utf-8", body=html_page("test-session")
                        ),
                    )
                    await page.goto("http://cgent.test/")
                    self.assertEqual(await page.title(), "桌面助手")
                    await page.wait_for_function(
                        "document.querySelector('#headerResources').textContent.includes('GiB')",
                        timeout=25000,
                    )
                    self.assertEqual(await page.locator("#headerResources .hardware-item:visible").count(), 4)
                    await page.locator('[data-page="settings"]').click()
                    await page.get_by_label("CPU", exact=True).uncheck()
                    await page.wait_for_function(
                        "document.querySelectorAll('#headerResources .hardware-item:not([hidden])').length===3"
                    )
                    await page.get_by_label("显示硬件占用").uncheck()
                    await page.locator("#headerResources").wait_for(state="hidden")
                    n = len(reads)
                    await page.wait_for_timeout(2600)
                    self.assertEqual(len(reads), n)
                    await page.reload()
                    await page.locator('[data-page="settings"]').click()
                    self.assertFalse(await page.get_by_label("显示硬件占用").is_checked())
                    await page.get_by_label("显示硬件占用").check()
                    self.assertFalse(await page.get_by_label("CPU", exact=True).is_checked())
                    await page.get_by_label("CPU", exact=True).check()
                    await page.wait_for_function(
                        "document.querySelector('#headerResources .hardware-item:last-child b').textContent.includes('%')",
                        timeout=25000,
                    )
                    await page.screenshot(
                        path=str(screenshot_dir / "标题栏与设置.png"), animations="disabled"
                    )
                    for width in (760, 710, 460, 365):
                        await page.set_viewport_size({"width": width, "height": 565})
                        boxes = await page.locator("#headerResources .hardware-item:visible").evaluate_all(
                            "es=>es.map(e=>[e.getBoundingClientRect().left,e.getBoundingClientRect().right])"
                        )
                        self.assertTrue(all(0 <= l < r <= width for l, r in boxes))
                        self.assertTrue(all(a[1] <= b[0] + 1 for a, b in zip(boxes, boxes[1:])))
                        close = await page.locator("#closeBtn").bounding_box()
                        self.assertLessEqual(close["x"] + close["width"], width + 1)
                    await page.set_viewport_size({"width": 1110, "height": 760})
                    await page.locator('[data-page="chat"]').click()
                    await page.locator("#contextGauge").click()
                    await page.locator("#contextUsage").wait_for(state="visible")
                    await page.wait_for_function("document.querySelector('#contextLeft').textContent.includes('token')")
                    before_draft = await page.locator("#contextLeft").inner_text()
                    await page.keyboard.press("Escape")
                    await page.locator("#prompt").fill("请继续查同一个课程群，区分周五的通知和后来改到周一的安排，并列出对应原文。")
                    await page.locator("#contextGauge").click()
                    self.assertNotEqual(before_draft,await page.locator("#contextLeft").inner_text())
                    self.assertIn("预留输出",await page.locator("#contextReserve").inner_text())
                    await page.screenshot(path=str(screenshot_dir / "上下文窗口.png"),animations="disabled")
                    await page.set_viewport_size({"width":365,"height":565})
                    box=await page.locator("#contextUsage").bounding_box()
                    self.assertTrue(0<=box["x"] and box["x"]+box["width"]<=366)
                    await page.keyboard.press("Escape")
                    await page.locator("#contextUsage").wait_for(state="hidden")
                    await page.set_viewport_size({"width":1110,"height":760})
                    await page.locator("#imageFile").set_input_files(str(sample))
                    await page.locator("#contextGauge").hover()
                    await page.wait_for_function("document.querySelector('#contextMethod').textContent.includes('图像 token')")
                    self.assertIn("8,192",await page.locator("#contextUsed").inner_text())
                    await page.keyboard.press("Escape")
                    await page.get_by_role("button", name="放大查看 预览测试.png").click()
                    await page.wait_for_function("document.querySelector('#largeImage').naturalWidth===2400")
                    await page.keyboard.press("Escape")
                    await page.locator("#prompt").fill("看这张图")
                    await page.locator("#sendBtn").click()
                    gallery = page.locator("#liveTurn details").filter(has_text="正在查看 1 张图像").first
                    await gallery.locator("summary").first.click()
                    await gallery.locator(".image-thumb").click()
                    await page.get_by_role("button", name="实际大小").click()
                    self.assertEqual(
                        await page.locator("#largeImage").evaluate("e=>e.getBoundingClientRect().width"), 2400
                    )
                    await page.get_by_role("button", name="适应窗口").click()
                    self.assertLessEqual((await page.locator("#largeImage").bounding_box())["width"], 1110)
                    await page.screenshot(
                        path=str(screenshot_dir / "对话大图预览.png"), animations="disabled"
                    )
                    await page.get_by_role("button", name="关闭图片预览").click()
                    release.set()
                    await page.locator("#liveTurn").wait_for(state="detached")
                    finished = page.locator(".turn.answer details").filter(has_text="已查看 1 张图像").last
                    await finished.locator("summary").first.click()
                    await finished.locator(".image-thumb").click()
                    await page.wait_for_function("document.querySelector('#largeImage').naturalWidth===2400")
                    self.assertFalse(errors, errors)
                finally:
                    release.set()
                    await browser.close()
                    await c.stop()
