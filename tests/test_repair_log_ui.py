import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from playwright.async_api import async_playwright

import config
from llm_app.adapters.assistant_store import DesktopStore
from llm_app.desktop_controller import Controller
from llm_app.presentation.desktop_host import html_page

EDGE = (
    Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
    / "Microsoft/Edge/Application/msedge.exe"
)


@unittest.skipUnless(EDGE.is_file(), "需要本机 Edge")
class RepairLogsUI(unittest.IsolatedAsyncioTestCase):
    async def test_settings_log_link_opens_incident_folder_and_returns_focus(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = SimpleNamespace(**{k: v for k, v in vars(config).items() if k.isupper()})
            cfg.PROJECT_DIR, cfg.MODELS_DIR, cfg.SNOWLUMA_DIR = root, root / "models", root / "snow"
            cfg.MODEL_FILE, cfg.NUM_CTX, cfg.NUM_PREDICT = "示例模型-Q4_K_M.gguf", 32768, 4096
            cfg.MODELS_DIR.mkdir()
            (cfg.MODELS_DIR / cfg.MODEL_FILE).write_bytes(b"GGUF\x03\x00\x00\x00")
            app = Controller(cfg, no_qq=True, store=DesktopStore(root / "state"))
            case = app.faults.history.create({"fingerprint": "ui-example"})
            case.event(
                "installed", "已通过原输入和回归检查，等待下次启动核验。", file="llm_app/sample_stats.py"
            )
            app.maintenance.record("后台修复", "空采样导致除零，修复后的统计函数已通过验证。")
            app.log("采样统计服务已启动")
            output = Path(os.environ.get("CGENT_LOG_UI_QA", tmp))
            output.mkdir(parents=True, exist_ok=True)
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(executable_path=str(EDGE), headless=True)
                try:
                    for width, height in ((1110, 760), (430, 700)):
                        page = await browser.new_page(
                            viewport={"width": width, "height": height}, locale="zh-CN"
                        )
                        errors = []
                        page.on("pageerror", lambda e: errors.append(str(e)))
                        page.on("console", lambda e: errors.append(e.text) if e.type == "error" else None)

                        async def bridge(token, name, data):
                            self.assertEqual(token, "log-qa")
                            return {
                                "ok": True,
                                "value": app.snapshot()
                                if name == "start"
                                else await app.execute(name, data),
                            }

                        await page.expose_function("qaBridge", bridge)
                        await page.add_init_script(
                            "window.pywebview={api:{call:(...args)=>window.qaBridge(...args)}}"
                        )
                        await page.route(
                            "http://cgent.test/",
                            lambda r: r.fulfill(
                                content_type="text/html; charset=utf-8", body=html_page("log-qa")
                            ),
                        )
                        await page.goto("http://cgent.test/")
                        if width < 700:
                            await page.locator("#menu").click()
                        await page.locator("button.navbtn[data-page=settings]").click()
                        self.assertEqual(await page.get_by_text("Windows 用户设置", exact=True).count(), 0)
                        self.assertEqual(
                            await page.locator(
                                "#refreshSettings,#settingKey,#settingValue,#setWin"
                            ).count(),
                            0,
                        )
                        self.assertEqual(await page.locator("#modelFields .param-help").count(), 11)
                        descriptions = await page.locator(
                            "#modelFields select, #modelFields input, #providerCtxChoices, #providerLimitChoices"
                        ).evaluate_all(
                            "(els)=>els.map(el=>document.getElementById(el.getAttribute('aria-describedby'))?.textContent)"
                        )
                        self.assertTrue(all(descriptions))
                        choose = page.locator("#prefNUM_CTXChoices")
                        await choose.select_option("16384")
                        self.assertEqual(await page.locator("#prefNUM_CTX").input_value(), "16384")
                        await choose.select_option("custom")
                        await page.locator("#prefNUM_CTX").fill("24576")
                        self.assertTrue(await page.locator("#prefNUM_CTXHelp").is_visible())
                        await choose.select_option("16384")
                        await choose.select_option("32768")
                        await page.locator("#modelFields").scroll_into_view_if_needed()
                        if width == 1110:
                            await page.screenshot(
                                path=str(output / "模型参数说明.png"), animations="disabled"
                            )
                        link = page.get_by_role("button", name="查看日志", exact=True)
                        await link.scroll_into_view_if_needed()
                        self.assertFalse(await page.locator("#logDialog").is_visible())
                        if width == 1110:
                            await page.screenshot(
                                path=str(output / "设置中的日志入口.png"), animations="disabled"
                            )
                        await link.click()
                        dialog = page.get_by_role("dialog", name="日志", exact=True)
                        await dialog.wait_for()
                        self.assertTrue(
                            await dialog.get_by_text(
                                "等待重启核验 · llm_app/sample_stats.py", exact=True
                            ).is_visible()
                        )
                        self.assertIn("采样统计服务已启动", await dialog.locator("#logs").inner_text())
                        opened = asyncio.Event()
                        with patch(
                            "llm_app.desktop_controller.os.startfile",
                            create=True,
                            side_effect=lambda _: opened.set(),
                        ) as explorer:
                            await dialog.get_by_role(
                                "button", name="打开修复档案 " + case.folder.name
                            ).click()
                            await asyncio.wait_for(opened.wait(), 3)
                            explorer.assert_called_once_with(str(case.folder))
                        box = await dialog.bounding_box()
                        self.assertGreaterEqual(box["x"], 0)
                        self.assertLessEqual(box["x"] + box["width"], width + 1)
                        await page.screenshot(
                            path=str(output / ("修复日志.png" if width == 1110 else "修复日志-窄窗.png")),
                            animations="disabled",
                        )
                        await page.keyboard.press("Escape")
                        self.assertFalse(await dialog.is_visible())
                        self.assertTrue(await link.evaluate("(el)=>document.activeElement===el"))
                        self.assertEqual(errors, [])
                        await page.close()
                finally:
                    await browser.close()
