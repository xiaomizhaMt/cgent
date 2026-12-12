"""以项目自带页面和真实 Controller 验证界面，不连接 QQ、微信或第三方模型。"""

from datetime import datetime
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from playwright.async_api import async_playwright
import config
from llm_app.adapters.assistant_store import DesktopStore
from llm_app.desktop_controller import Controller
from llm_app.contracts import ModelReply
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
            cfg.PROJECT_DIR, cfg.SNOWLUMA_DIR = Path(temp), Path(temp) / "unused"
            cfg.ALLOWED_PRIVATE_IDS = (42000,)
            c = Controller(cfg, store=DesktopStore(Path(temp) / "private"), no_qq=True)
            c.account = (12000, "ws://localhost:3/")
            c.choices = [c.account]
            c.session.started = True
            c.session.model_label = "本次启动 示例模型.gguf"
            c.header_resources["enabled"] = False
            c.start = AsyncMock()
            c.add("answer", "演示回答", contextual=False)
            db = c.mail.db
            sc = c.mail.scopes()
            ts = datetime.now().timestamp() - 3600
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
            db.progress("QQ", "12000", "private", "42000", "测试联系人", ts, "1", "已核对测试记录")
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
                    self.assertEqual(await page.get_by_role("button", name="拟为消息", exact=True).count(), 0)
                    await page.locator('[data-page="messages"]').click()
                    coverage = page.locator("#syncCoverage")
                    self.assertEqual(await coverage.inner_text(), "")
                    await page.locator("#syncInfo > summary").click()
                    await coverage.get_by_text("已核对测试记录", exact=False).wait_for()
                    await page.locator("#syncInfo > summary").click()
                    self.assertEqual(await page.locator("#outgoing,#channel,#target,#draftIncoming,#previewSend,#deliveryBox").count(), 0)
                    self.assertEqual(await page.get_by_role("heading", name="拟写消息", exact=True).count(), 0)
                    await page.locator("#inbox button").first.click()
                    await page.locator("#readSelectedMail").click()
                    await page.locator("#taskContent").get_by_text("请带上材料。", exact=False).first.wait_for()
                    await page.locator("#closeTask").click()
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
                    with patch("llm_app.adapters.qq_navigation.open_conversation", return_value="已转交测试会话") as launch:
                        await page.locator("#taskContent .qq-original").first.click()
                        await page.get_by_text("已转交测试会话", exact=True).wait_for()
                        self.assertEqual(launch.call_args.args[0]["target"], "42000")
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
                    await page.set_viewport_size({"width": 1120, "height": 760})
                    await page.locator("#clearMail").scroll_into_view_if_needed()
                    await page.screenshot(path=str(report / "消息页-最近消息.png"), animations="disabled")
                    await page.locator('[data-page="chat"]').click()
                    files = []
                    for name in ("报告初稿.txt", "报告终稿.txt"):
                        path = Path(temp) / name
                        path.write_text("附件测试", encoding="utf8")
                        files.append({"path": str(path)})
                    c.tools.find = AsyncMock(return_value={"items": files, "partial": False, "unreadable": 0})
                    await page.locator("#prompt").fill("把报告发给 QQ 42000")
                    await page.locator("#sendBtn").click()
                    await page.get_by_role("heading", name="核对附件").wait_for()
                    self.assertTrue(await page.locator("#chat").is_visible())
                    preview = page.get_by_role("button", name="查看发送预览")
                    self.assertFalse(await preview.is_enabled())
                    await page.get_by_label("附件路径与版本").select_option("1")
                    await preview.click()
                    await page.locator("#detail").get_by_text("报告终稿.txt", exact=False).wait_for()
                    await page.locator("#dismiss").click()
                    self.assertTrue(await page.locator("#workTray").is_hidden())
                    self.assertFalse(c.tools.plans)
                    c.tools.find.return_value = {"items": files[:1], "partial": False, "unreadable": 0}
                    await page.locator("#prompt").fill("把报告初稿发给 QQ 42000")
                    await page.locator("#sendBtn").click()
                    await page.locator("#detail").get_by_text("报告初稿.txt", exact=False).wait_for()
                    self.assertTrue(await page.locator("#workTray").is_hidden())
                    await page.locator("#approve").click()
                    await page.locator("#toast").get_by_text("仅预览，未发送附件。", exact=True).wait_for()
                    body = "请在下周五前交讲稿，参考附件。[file 讲稿模板.docx]"
                    mid = db.append("QQ", "12000", "private", "42000", "测试联系人", "42000", "new",
                                    body, ts + 3, "incoming", True)
                    c.session.service = SimpleNamespace(generate=AsyncMock(), close=AsyncMock(), status=lambda: {})
                    action = dict(source=mid, state="mine", title="提交讲稿", quote="下周五前交讲稿",
                                  deadline="2026-12-18", basis="原文要求下周五前提交", files=[f"{mid}:0"])
                    def decide(messages, options):
                        if options.purpose == "inbox_group":
                            payload=json.loads(messages[-1]["content"])
                            obj={"assignments":{str(t["id"]):None for t in payload}}
                        else:
                            obj={"seen":[mid],"actions":[action]}
                        return ModelReply(json.dumps(obj,ensure_ascii=False),"",0)
                    c.session.service.generate.side_effect = decide
                    c.mail.refresh()
                    await page.locator('[data-page="messages"]').click()
                    await page.locator("#triageNow").click()
                    await page.locator("#triageState").get_by_text("本轮已整理 1 条", exact=False).wait_for()
                    await page.locator("#reviewDetails > summary").click()
                    await page.locator("#reviewBatches summary").first.click()
                    self.assertIn("讲稿模板.docx",await page.locator("#reviewBatches .execution-output").inner_text())
                    await page.locator('[data-page="chat"]').click()
                    step = page.locator("details.run-steps").filter(has=page.locator(":scope > summary", has_text="已整理收件"))
                    self.assertFalse(await step.evaluate("d => d.open"))
                    await step.locator(":scope > summary").click()
                    batch = step.locator(".execution-record")
                    self.assertFalse(await batch.evaluate("d => d.open"))
                    await batch.locator("summary").click()
                    self.assertIn("截止待确认 · 2026-12-18", await batch.locator("pre").inner_text())
                    await batch.locator(".execution-output").scroll_into_view_if_needed()
                    await page.screenshot(path=str(report / "收件整理-执行记录.png"), animations="disabled")
                    await batch.get_by_role("button", name=f"原文 #{mid}",exact=True).click()
                    self.assertIn("讲稿模板.docx",await page.locator("#taskContent pre").inner_text())
                    await page.locator("#closeTask").click()
                    await page.locator('[data-page="messages"]').click()
                    await page.locator("#taskFilter").select_option(label="全部未完成")
                    await page.locator("#inboxTodos .mail-task",has_text="提交讲稿").get_by_text("查看原文与资料").click()
                    await page.get_by_text("截止时间待确认", exact=True).wait_for()
                    await page.locator(".linked-file").get_by_text("讲稿模板.docx", exact=True).wait_for()
                    await page.screenshot(path=str(report / "待办-核对截止时间.png"))
                    await page.get_by_label("建议截止").fill("2026-12-19")
                    await page.get_by_role("button", name="确认截止时间").click()
                    await page.get_by_text("已确认截止 · 2026-12-19").wait_for()
                    await page.locator(".resource-manual summary").click()
                    for width in (1110,430):
                        await page.set_viewport_size({"width":width,"height":760})
                        row = page.locator(".resource-input-row").last
                        await row.locator("input").focus()
                        field = await row.locator("input").bounding_box()
                        button = await row.locator("button").bounding_box()
                        self.assertTrue(field["x"]+field["width"]+4 <= button["x"]
                                        or field["y"]+field["height"]+4 <= button["y"])
                        self.assertTrue(await page.locator("#taskContent").evaluate("e=>e.scrollWidth<=e.clientWidth+1"))
                        await page.screenshot(path=str(report / f"关联资料-{width}.png"))
                    await page.locator("#closeTask").click()
                    await page.set_viewport_size({"width":1110,"height":760})
                    notices=["周五上午交流课程设计","改到2026-12-14上午九点交流"]
                    source_ids=[];task_ids=[]
                    for n, notice in enumerate(notices):
                        rid=db.append("QQ","12000","group","49000","课程设计测试群","44000",str(90+n),notice,ts+9+n,
                                      "incoming",False,author="测试发布人")
                        db.commit([db.source(sc,rid)],[dict(source=rid,title=notice,quote=notice,due="",ownership="uncertain")])
                        source_ids.append(rid);task_ids.append(db.tasks(sc)[0]["id"])
                    def amendments(messages,opts):
                        a,b=map(str,task_ids)
                        if opts.purpose=="inbox_group":
                            data=json.loads(messages[-1]["content"])
                            d={str(t["id"]):("reschedule" if str(t["id"])==b else None) for t in data}
                        else:
                            t=json.loads(messages[-1]["content"])
                            oldkey=next(k for k,v in t["prior"].items() if v["source"]==source_ids[0])
                            d=dict(kind="活动改期",prior_key=oldkey,current_key="N1",from_key="",title="交流课程设计",when="",keep=[])
                            return ModelReply(json.dumps({"decision":d},ensure_ascii=False),"",0)
                        return ModelReply(json.dumps(dict(assignments=d),ensure_ascii=False),"",0)
                    c.session.service.generate.side_effect=amendments
                    c.mail.refresh()
                    await page.locator("#triageNow").click()
                    card=page.locator("#inboxTodos .mail-task",has_text="课程设计测试群")
                    await card.get_by_text("安排 2026-12-14 09:00",exact=False).wait_for()
                    self.assertEqual(await card.count(),1)
                    await card.get_by_text("查看原文与资料").click()
                    await page.locator("#taskContent").get_by_text("通知安排 · 2026-12-14 09:00").wait_for()
                    self.assertEqual(await page.locator("#taskContent .source-event").count(),2)
                    await page.screenshot(path=str(report/"待办改期与两条原文.png"),animations="disabled")
                    await page.locator("#closeTask").click()
                    await page.locator("#reviewDetails > summary").click()
                    await page.set_viewport_size({"width":365,"height":720})
                    self.assertTrue(await card.evaluate("el => el.scrollWidth <= el.clientWidth + 1"))
                    await page.set_viewport_size({"width":1110,"height":760})
                    await card.scroll_into_view_if_needed()
                    await page.screenshot(path=str(report / "待办操作.png"), animations="disabled")
                    async with c.gate:
                        await card.get_by_role("button", name="标记取消").click()
                        await card.wait_for(state="detached")
                    done = page.locator("#inboxTodos .mail-task", has_text="提交讲稿")
                    await done.get_by_role("button", name="标记完成").click()
                    await done.wait_for(state="detached")
                    await page.locator("#taskFilter").select_option(label="已完成／已取消")
                    await card.get_by_text("已取消", exact=False).wait_for()
                    await done.get_by_text("已完成", exact=False).wait_for()
                    self.assertEqual(await card.get_by_role("button").count(), 1)
                    await card.get_by_text("查看原文与资料").click()
                    await page.locator("#taskContent .source-event").first.wait_for()
                    self.assertEqual(await page.locator("#taskContent .source-event").count(), 2)
                    await page.locator("#closeTask").click()

                    await page.locator('[data-page="settings"]').click()
                    await page.locator("#resetSoftware").click()
                    await page.locator("#resetNext").click()
                    await page.locator("#resetConfirm").wait_for()
                    await page.keyboard.press("Escape")
                    self.assertTrue(c.history)
                    self.assertTrue(c.mail.todos)
                    await page.locator("#resetSoftware").click()
                    await page.screenshot(path=str(report / "重置范围.png"), animations="disabled")
                    await page.locator("#resetNext").click()
                    await page.locator("#resetConfirm").wait_for()
                    await page.screenshot(path=str(report / "重置确认.png"), animations="disabled")
                    await page.locator("#resetConfirm").click()
                    await page.locator("#timeline .empty").wait_for()
                    self.assertEqual(c.history, [])
                    self.assertEqual(c.mail.todos, [])
                    self.assertEqual(c.store.reply_persona(), "简洁的测试助理")
                    await page.locator('[data-page="messages"]').click()
                    await page.locator("#taskFilter").select_option(label="已完成／已取消")
                    self.assertEqual(await page.locator("#inboxTodos .mail-task").count(), 0)
                    self.assertFalse(errors, errors)
                finally:
                    await browser.close()
                    await c.stop()
