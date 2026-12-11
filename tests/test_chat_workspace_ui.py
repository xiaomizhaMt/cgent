"""在真实 Edge 中运行项目页面，使用临时文件与测试窗口，不接触本人聊天、预设或工作文档。"""

from io import BytesIO
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from aiohttp import web
from playwright.async_api import async_playwright
from PIL import Image
import config
from llm_app.adapters.assistant_store import DesktopStore
from llm_app.adapters.file_finder import FileFinder
from llm_app.adapters.windows_desktop import Window, Control
from llm_app.contracts import ModelReply
from llm_app.desktop_controller import Controller
from llm_app.presentation.desktop_host import html_page

EDGE = (
    Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
    / "Microsoft/Edge/Application/msedge.exe"
)


@unittest.skipUnless(EDGE.exists(), "需要 Edge")
class ChatWorkspaceUI(unittest.IsolatedAsyncioTestCase):
    async def test_task_first_navigation_files_windows_and_preferences(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            output = Path(os.environ.get("CGENT_WORKSPACE_QA", td))
            output.mkdir(parents=True, exist_ok=True)
            src = root / "课程"
            src.mkdir()
            (src / "旧稿").mkdir()
            file = src / "课程提纲.md"
            file.write_text("原始课程提纲", encoding="utf8")
            for p in (src, src / "旧稿"):
                (p / "实验说明.txt").write_text("这里只是演示文档", encoding="utf8")
            cfg = SimpleNamespace(**{k: v for k, v in vars(config).items() if k.isupper()})
            cfg.PROJECT_DIR = root
            cfg.SYSTEM_PROMPT = "请用简体中文回答，输出清晰简洁。"
            with patch("llm_app.desktop_controller.account_choices", return_value=[]):
                c = Controller(cfg, demo=True, no_qq=True, store=DesktopStore(root / "runtime"))
            c.start = AsyncMock()
            c.session.started = True
            c.session.model_label = "本次启动 Qwen4-35B-A3B"
            c.session.answerer = SimpleNamespace(answer=AsyncMock(return_value=ModelReply("好的。", "", 0)))
            c.session.editor = AsyncMock()
            c.session.editor.compose.return_value = "页面讲解了如何制定每周学习计划。"
            c.tools.finder = FileFinder({"desktop": src, "project": src})
            a, b, n = (
                Window(1, 2, "课程资料 · 进度安排", "chrome.exe"),
                Window(3, 4, "学习计划 · 每周安排", "chrome.exe"),
                Window(5, 6, "我的草稿", "notepad.exe"),
            )
            d = AsyncMock()
            d.windows.return_value = [a, b, n]
            d.page.return_value = (b.title, "每周学习安排", False)
            d.controls.return_value = [Control(n, (1,), "保存", "button")]
            c.tools.desktop = d
            clicks = []

            async def local(request):
                return web.Response(
                    text="<title>示例页面</title><body>公开测试资料<input aria-label='姓名'><button onclick=\"document.querySelector('output').textContent=document.querySelector('input').value\">检查输入</button><output></output></body>",
                    content_type="text/html",
                )

            service = web.Application()
            service.router.add_get("/", local)
            server = web.AppRunner(service, access_log=None)
            await server.setup()
            await web.TCPSite(server, "127.0.0.1", 0).start()
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(executable_path=str(EDGE), headless=True)
                try:
                    pg = await browser.new_page(viewport={"width": 1100, "height": 760}, locale="zh-CN")
                    errors = []
                    pg.on("pageerror", lambda e: errors.append(str(e)))
                    pg.on(
                        "console", lambda m: errors.append(m.text) if m.type in ("error", "warning") else None
                    )
                    pg.on("dialog", lambda dlg: dlg.accept())

                    async def invoke(t, name, data):
                        if t != "fixture":
                            return {"ok": False}
                        clicks.append(name)
                        try:
                            return {"ok": True, "value": await c.execute(name, data)}
                        except Exception as e:
                            return {"ok": False, "error": str(e)}

                    await pg.expose_function("qaBridge", invoke)
                    await pg.add_init_script("window.pywebview={api:{call:(...a)=>window.qaBridge(...a)}}")
                    await pg.route(
                        "http://cgent.test/",
                        lambda route: route.fulfill(
                            content_type="text/html; charset=utf-8", body=html_page("fixture")
                        ),
                    )
                    await pg.goto("http://cgent.test/")
                    await pg.locator("#localState").get_by_text("本机在线").wait_for()
                    self.assertEqual(await pg.title(), "桌面助手")
                    self.assertEqual(
                        await pg.locator("#nav button").all_text_contents(),
                        ["对话", "消息", "定时任务", "设置"],
                    )
                    self.assertEqual(await pg.locator("#files,#desktop,#folderBtn,#winSelect").count(), 0)
                    self.assertTrue(await pg.locator("#workTray").is_hidden())
                    geometries = await pg.evaluate("""()=>({rail:getComputedStyle(rail).borderRightWidth,
                      head:getComputedStyle(document.querySelector('#main>header')).borderBottomWidth,
                      slot:document.getElementById('menu').parentElement.id})""")
                    self.assertEqual(geometries, {"rail": "0px", "head": "0px", "slot": "railToggleSlot"})
                    await pg.screenshot(path=str(output / "对话工作区.png"), animations="disabled")
                    await pg.locator("#menu").focus()
                    await pg.locator("#menu").press("Enter")
                    await pg.wait_for_function(
                        "document.querySelector('#headerToggleSlot #menu')?.getAttribute('aria-expanded')==='false'"
                    )
                    await pg.locator("#rail").wait_for(state="hidden")
                    self.assertTrue(await pg.locator("#rail").is_hidden())
                    await pg.locator("#menu").press("Enter")
                    await pg.wait_for_function(
                        "document.querySelector('#railToggleSlot #menu')?.getAttribute('aria-expanded')==='true'"
                    )
                    self.assertEqual(await pg.evaluate("document.activeElement.id"), "menu")
                    if os.environ.get("CGENT_WORKSPACE_QA"):
                        # 逐帧采样页面本身的动画，不用截图缩放或插值伪造过渡。
                        frames = []
                        delays = []
                        clip = {"x": 0, "y": 0, "width": 460, "height": 164}

                        async def frame(delay):
                            frames.append(Image.open(BytesIO(await pg.screenshot(clip=clip))).convert("RGB"))
                            delays.append(delay)

                        await pg.mouse.move(800, 240)
                        await pg.evaluate(
                            "async()=>{document.activeElement?.blur();await Promise.allSettled(document.getAnimations().map(a=>a.finished));}"
                        )
                        await frame(660)
                        for duration in (155, 180):
                            params = await pg.evaluate("""()=>{document.querySelector('#menu').click();
                                window.qaMotion=document.getAnimations().filter(a=>a.effect&&[document.querySelector('#rail'),
                                document.querySelector('#titleGroup'),document.querySelector('#menu')].includes(a.effect.target));
                                for(const a of qaMotion){a.pause();a.currentTime=0;}
                                return qaMotion.flatMap(a=>a.effect.getKeyframes().flatMap(f=>Object.keys(f)));}""")
                            self.assertIn("transform", params)
                            self.assertIn("opacity", params)
                            self.assertFalse(set(params) & {"width", "height", "left", "padding", "margin"})
                            for ms in range(0, duration, 23):
                                await pg.evaluate("ms=>qaMotion.forEach(a=>a.currentTime=ms)", ms)
                                self.assertTrue(
                                    await pg.evaluate("""()=>document.querySelector('#titleGroup').getBoundingClientRect().left
                                    >= document.querySelector('#rail .brand-text').getBoundingClientRect().right-1""")
                                )
                                await frame(24)
                            await pg.evaluate(
                                "()=>{qaMotion.forEach(a=>a.finish());return new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));}"
                            )
                            await frame(600)
                        frames[0].save(
                            output / "侧栏与标题过渡.gif",
                            save_all=True,
                            append_images=frames[1:],
                            duration=delays,
                            loop=0,
                            disposal=2,
                        )
                    prompt = pg.get_by_label("对话输入")

                    async def say(text):
                        await prompt.fill(text)
                        await prompt.press("Enter")

                    await say("帮我找桌面上的课程提纲.md")
                    await (
                        pg.locator("#timeline .file-actions")
                        .get_by_role("button", name="带入对话")
                        .wait_for()
                    )
                    self.assertTrue(await pg.locator("#workTray").is_hidden())
                    self.assertIsNone(c.tools.opened)
                    await say("读取桌面上的课程提纲.md")
                    await pg.locator("#contextRow").get_by_role("button", name="编辑正文").wait_for()
                    self.assertTrue(await pg.locator("#workTray").is_hidden())
                    self.assertEqual(await pg.locator("#timeline .file-actions").count(), 0)
                    await pg.locator("#contextRow").get_by_role("button", name="编辑正文", exact=True).click()
                    editor = pg.get_by_label("文件正文")
                    self.assertEqual(await editor.input_value(), "原始课程提纲")
                    await editor.fill("修改后的课程提纲")
                    await pg.get_by_role("button", name="预览并保存").click()
                    self.assertEqual(file.read_text(encoding="utf8"), "原始课程提纲")
                    await pg.locator("#approve").click()
                    await pg.locator("#toast").get_by_text("已保存", exact=False).wait_for()
                    self.assertEqual(file.read_text(encoding="utf8"), "修改后的课程提纲")
                    await pg.get_by_role("button", name="回到对话").click()
                    await say("编辑桌面上的实验说明.txt")
                    await pg.locator("#workBody .work-choice").nth(1).wait_for()
                    self.assertEqual(await pg.locator("#workBody .work-choice").count(), 2)
                    await pg.screenshot(path=str(output / "同名文件.png"), animations="disabled")
                    await pg.locator("#workBody .work-choice").nth(1).click()
                    self.assertEqual(await editor.input_value(), "这里只是演示文档")
                    await pg.locator("#closeWork").click()
                    await say("帮我总结 Chrome 当前页面")
                    await pg.locator("#workBody .work-choice").nth(1).wait_for()
                    self.assertFalse(d.page.called)
                    await pg.screenshot(path=str(output / "选择浏览器窗口.png"), animations="disabled")
                    await pg.get_by_role("button", name="学习计划 · 每周安排 chrome.exe").click()
                    await (
                        pg.locator(".turn.answer .utterance")
                        .get_by_text("如何制定每周学习计划", exact=False)
                        .wait_for()
                    )
                    d.page.assert_awaited_once_with(b)
                    self.assertTrue(await pg.locator("#workTray").is_hidden())
                    await say("操作记事本窗口")
                    await pg.get_by_role("button", name="保存 按钮").click()
                    self.assertFalse(d.act.called)
                    await pg.locator("#dismiss").click()
                    self.assertFalse(d.act.called)
                    await pg.locator("#closeWork").click()
                    url = f"http://127.0.0.1:{server.addresses[0][1]}/"
                    await say("打开网页 " + url)
                    await pg.locator("#contextRow").get_by_text("示例页面", exact=False).wait_for()
                    await pg.locator("#workMenu").click()
                    await pg.get_by_role("button", name="查看助手浏览器 示例页面").click()
                    await pg.get_by_role("button", name="查找页面控件").click()
                    await pg.get_by_role("button", name="姓名 输入框").click()
                    await pg.get_by_label("网页填写内容").fill("已检查")
                    await pg.get_by_role("button", name="预览填写").click()
                    await pg.locator("#approve").click()
                    await c.tools.browser.page.wait_for_function(
                        "document.querySelector('input').value==='已检查'"
                    )
                    self.assertEqual(await c.tools.browser.page.get_by_label("姓名").input_value(), "已检查")
                    self.assertNotIn("pick_root", clicks)
                    self.assertNotIn("pick_file", clicks)
                    await pg.locator('[data-page="settings"]').click()
                    await pg.locator(".prompt-library summary").click()
                    await pg.locator("#systemPrompt").fill("用三点回答。")
                    await pg.locator("#presetName").fill("我的写作偏好")
                    await pg.locator("#storePreset").click()
                    try:
                        await pg.wait_for_function(
                            "document.getElementById('presetNote').textContent.includes('已保存预设')",
                            timeout=4500,
                        )
                    except Exception as e:
                        raise AssertionError(
                            (
                                await pg.locator("#toast").text_content(),
                                await pg.locator("#presetNote").text_content(),
                                errors,
                                clicks[-15:],
                                list(c.preset_catalog()),
                            )
                        ) from e
                    await pg.locator("#usePreset").click()
                    try:
                        await pg.wait_for_function(
                            "document.getElementById('presetNote').textContent.includes('正在使用')",
                            timeout=4500,
                        )
                    except Exception as e:
                        raise AssertionError(
                            (
                                await pg.locator("#toast").text_content(),
                                await pg.locator("#presetNote").text_content(),
                                clicks[-12:],
                            )
                        ) from e
                    self.assertEqual(c.cfg.SYSTEM_PROMPT, "用三点回答。")
                    await pg.locator("#systemPrompt").focus()
                    self.assertEqual(
                        await pg.locator("#systemPrompt").evaluate("e=>getComputedStyle(e).outlineStyle"),
                        "solid",
                    )
                    await pg.locator("#systemPrompt").evaluate("e=>e.blur()")
                    await pg.locator("#settings").evaluate("e=>e.scrollTop=0")
                    await pg.screenshot(path=str(output / "设置与预设.png"), animations="disabled")
                    await pg.get_by_role("button", name="查看记忆", exact=True).click()
                    c.session.service = AsyncMock()
                    c.session.service.generate.return_value = ModelReply(
                        '{"changes":[{"op":"add","title":"语言","body":"简体中文"}]}', "", 0
                    )
                    await pg.locator("#memoryInstruction").fill("记住我希望使用简体中文")
                    await pg.locator("#adjustMemory").click()
                    await pg.locator("#approve").click()
                    await pg.locator("#longNotes").get_by_text("简体中文", exact=False).wait_for()
                    await pg.locator("#longNotes").get_by_role("button", name="忘记").click()
                    await pg.locator("#longNotes").get_by_text("还没有长期记忆。").wait_for()
                    await pg.locator("#closeMemory").click()
                    await pg.locator('[data-page="消息"],[data-page="messages"]').click()
                    await pg.locator("#qqChoices summary").click()
                    self.assertEqual(await pg.locator("#qqAccount").input_value(), "auto")
                    self.assertFalse(await pg.locator("#qqReply").is_checked())
                    await pg.locator('[data-page="chat"]').click()
                    await pg.set_viewport_size({"width": 488, "height": 640})
                    await say("帮我读取 Chrome 当前页面")
                    await pg.locator("#workBody .work-choice").nth(1).wait_for()
                    self.assertLessEqual(await pg.evaluate("document.documentElement.scrollWidth"), 489)
                    self.assertTrue(await prompt.is_visible())
                    await pg.screenshot(path=str(output / "小窗工具.png"), animations="disabled")
                    await pg.emulate_media(reduced_motion="reduce")
                    await pg.locator("#menu").click()
                    self.assertTrue(await pg.locator("#railToggleSlot #menu").is_visible())
                    self.assertEqual(
                        await pg.locator("#nav").evaluate("e=>getComputedStyle(e).animationName"), "none"
                    )
                    await pg.keyboard.press("Escape")
                    self.assertTrue(await pg.locator("#headerToggleSlot #menu").is_visible())
                    self.assertFalse(errors, errors)
                finally:
                    await browser.close()
                    await c.stop()
                    await server.cleanup()
