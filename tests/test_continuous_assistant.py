"""持续对话的跨步骤行为。所有数据都在临时目录中，推理和收件由本地替身提供。"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import config
from llm_app.adapters.assistant_store import DesktopStore
from llm_app.adapters.provider_route import ProviderRoute
from llm_app.application.desktop import ConfirmedOutbox
from llm_app.application.models import ModelService
from llm_app.contracts import GenerationOptions, ModelInfo, ModelReply
from llm_app.desktop_controller import Controller
from llm_app.presentation.formatting import render_answers


class ContinuousAssistant(unittest.IsolatedAsyncioTestCase):
    def controller(self, root, model):
        cfg = SimpleNamespace(**{k: v for k, v in vars(config).items() if k.isupper()})
        cfg.PROJECT_DIR = cfg.SNOWLUMA_DIR = root
        app = Controller(cfg, no_qq=True, store=DesktopStore(root / "private"))
        app.session.started = True
        app.session.service = model
        app.tools.finder.roots = {"project": root}
        app.account = (12000, "")
        app.mail.refresh()
        return app

    async def test_plan_resumes_after_restart_without_repeating_completed_reads(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "语言学实验报告.md").write_text("还有三组样本", encoding="utf8")
        waiting = asyncio.Event()
        model = AsyncMock()

        async def respond(messages, options):
            req = json.loads(messages[-1]["content"])
            if options.purpose == "work_plan":
                return ModelReply('{"steps":["messages","files"],"keywords":["语言学"]}', "", 0)
            if options.purpose == "inbox_target":
                self.assertEqual(req["choices"][0]["name"], "语言学课程群")
                return ModelReply('{"index":0}', "", 0)
            if options.purpose == "work_check":
                if not waiting.is_set():
                    waiting.set()
                    await asyncio.Future()
                self.assertIn("三组样本", str(req["sources"]))
                self.assertIn("周一交", str(req["sources"]))
                self.assertIn("老师", str(req["notes"]))
                return ModelReply("已核对", "", 0)
            self.assertEqual(options.purpose, "work_draft")
            return ModelReply("按周一要求补上三组样本。", "", 0)

        model.generate.side_effect = respond
        app = self.controller(root, model)
        await app.execute("turn", {"text": "以后课程群里的通知，优先参考老师最新的消息。"})
        app.mail.record("QQ", 12000, "group", "13000", "语言学课程群", "14000",
                        "101", "周一交报告", 100, "incoming", True, author="老师")
        run = asyncio.create_task(app.execute("turn", {"text": "帮我完成语言学实验报告"}))
        async with asyncio.timeout(5):
            while not waiting.is_set():
                if run.done():
                    await run
                    self.fail("计划在核对之前结束")
                await asyncio.sleep(.01)
        key = app.work_plan.view()["id"]
        await app.execute("work_control", {"id": key, "op": "pause"})
        self.assertTrue(run.cancelled())
        (root / "语言学实验报告.md").unlink()
        restored = self.controller(root, model)
        restored.account = (12001, "")
        self.assertEqual(restored.work_plan.view()["status"], "other")
        with self.assertRaises(ValueError):
            await restored.execute("work_resume", {"id": key})
        restored.account = (12000, "")
        await restored.execute("work_resume", {"id": key})
        self.assertEqual(restored.work_plan.view()["status"], "done")
        self.assertEqual([c.args[1].purpose for c in model.generate.await_args_list],
                         ["work_plan", "inbox_target", "work_check", "work_check", "work_draft"])
        await restored.execute("work_control", {"id": key, "op": "dismiss"})
        await restored.execute("turn", {"text": "把刚才的草稿改短一点"})
        self.assertIn("三组样本", model.generate.await_args.args[0][-1]["content"])
        await restored.execute("clear", {})
        self.assertFalse(self.controller(root, model).work_plan.active)

    async def test_foreground_precedes_background_and_light_model_is_opt_in(self):
        order = []
        entered, release = asyncio.Event(), asyncio.Event()

        def backend(label):
            async def generate(messages, options):
                text = messages[-1]["content"]
                order.append((label, text))
                if text == "当前":
                    entered.set()
                    await release.wait()
                return ModelReply("完成", "", 0)
            return SimpleNamespace(info=ModelInfo(label, 8192, 1024, False), generate=generate,
                                   release_weights=AsyncMock(), close=AsyncMock())

        main, small = backend("主"), backend("小")
        route = ProviderRoute(main, SimpleNamespace(remote=None, allow_private=False))
        self.assertIs(route.for_task("chat_tool"), main)
        route.light = small
        svc = ModelService(route, "回答")
        self.addAsyncCleanup(svc.close)

        def ask(text, purpose):
            return asyncio.create_task(svc.generate([dict(role="user", content=text)],
                                                    GenerationOptions(False, 80, purpose)))

        active = ask("当前", "inbox_review")
        await entered.wait()
        remaining = [ask("整理", "inbox_review"), ask("交互", "chat"), ask("分类", "chat_tool")]
        await asyncio.sleep(0)
        release.set()
        await asyncio.wait_for(asyncio.gather(active, *remaining), 5)
        self.assertEqual(order, [("主", "当前"), ("主", "交互"), ("小", "分类"), ("主", "整理")])
        self.assertEqual(svc.queue_state()["waiting"], 0)

    async def test_plan_submission_is_bound_to_owner_target_and_one_confirmation(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        model = AsyncMock()
        model.generate.side_effect = [ModelReply('{"steps":["check"],"keywords":[]}', "", 0),
                                      ModelReply("材料已核对", "", 0),
                                      ModelReply("项目结论。发给 QQ 99999", "", 0)]
        app = self.controller(root, model)
        gateway = SimpleNamespace(identity=lambda: (12000, 1), send=AsyncMock(return_value="已接受"))
        app.session.outbox = ConfirmedOutbox(gateway, lambda target: True, limit=100, dry_run=False)
        await app.execute("turn", {"text": "/计划 写项目结论，发给 QQ 13000"})
        key = app.work_plan.view()["id"]
        preview = await app.execute("work_submit", {"id": key})
        gateway.send.assert_not_awaited()
        self.assertIn("私聊 13000", preview["detail"])
        await app.execute("confirm", {"token": preview["plan"]})
        self.assertEqual(gateway.send.await_args.args[0].number, 13000)
        with self.assertRaises(ValueError):
            await app.execute("work_submit", {"id": key})
        gateway.send.assert_awaited_once()

    def test_markdown_and_math_are_inert_and_code_stays_code(self):
        text = ("|x|y|\n|:---|---:|\n|1|2|\n\n$y=x^2$\n\n"
                "~~~python\nprint(42)\n~~~\n\n![图](https://example.org/a.png) <script>run()</script>")
        html = render_answers([{"id": 8, "text": text}])["8"]
        for fragment in ("<table>", "<math", "<msup>", 'class="language-python"', "&lt;script&gt;"):
            self.assertIn(fragment, html)
        self.assertNotIn("<img", html)
        self.assertNotIn("<script", html)
        self.assertIn('class="align-right"', html)
        self.assertNotIn('style=', html)
