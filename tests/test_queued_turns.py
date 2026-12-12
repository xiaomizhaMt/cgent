import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import config
from llm_app.activity import RunActivity, emit, observer
from llm_app.adapters.assistant_store import DesktopStore
from llm_app.adapters.provider_route import ProviderRoute
from llm_app.application.desktop import Source
from llm_app.application.models import ModelService
from llm_app.application.schedules import advance, explicit_inbox_plan, validate_plan
from llm_app.application.turn_guidance import generate_final
from llm_app.contracts import GenerationOptions, ModelInfo, ModelReply
from llm_app.desktop_controller import Controller

REQUEST = "每天早上10点与晚上10点帮我查看qq与微信有没有待办事项"


class QueuedTurns(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cfg = SimpleNamespace(**{k: v for k, v in vars(config).items() if k.isupper()})
        cfg.PROJECT_DIR, cfg.SNOWLUMA_DIR, cfg.MODELS_DIR = root, root / "unused", root / "models"
        cfg.MODEL_FILE = "sample.gguf"
        cfg.MODELS_DIR.mkdir()
        (cfg.MODELS_DIR / cfg.MODEL_FILE).write_bytes(b"GGUF\x03\0\0\0")
        self.c = Controller(cfg, no_qq=True, store=DesktopStore(root / "state"))
        self.c.session.started = True
        self.c.memory_enabled = False
        self.addAsyncCleanup(self.c.stop)

    async def submit(self, key, text):
        return await self.c.execute("queue_submit", {"id": key, "text": text})

    async def action(self, op, **kwargs):
        return await self.c.execute("queue_action", {"op": op, **kwargs})

    async def test_fifo_pause_resume_edit_cancel_and_settings_read_during_model(self):
        c = self.c
        entered = asyncio.Event()
        processed = []

        async def answer(messages, *, text, memory):
            processed.append(text)
            if text == "第一条":
                entered.set()
                await asyncio.Future()
            return ModelReply("好", "", 0)

        c.session.answerer = SimpleNamespace(answer=answer)
        self.assertEqual(c.snapshot()["chatQueue"]["mode"], "queue")
        await self.submit("a", "第一条")
        first = asyncio.create_task(c.execute("turn", {"queued": "a"}))
        await asyncio.wait_for(entered.wait(), 3)
        view = await asyncio.wait_for(c.execute("model_view", {}), 2)
        self.assertEqual(view["saved"]["NUM_CTX"], c.cfg.NUM_CTX)
        self.assertIn(c.cfg.MODEL_FILE, view["models"])
        self.assertEqual(c.active_action, "turn")
        await self.submit("b", "第二条")
        await self.submit("b", "第二条")
        await self.submit("c", "第三条")
        await self.submit("d", "待移除")
        await self.action("pause")
        self.assertTrue((await first)["cancelled"])
        self.assertTrue((await c.execute("turn", {"queued": "b"}))["queueWaiting"])
        await self.action("edit", id="b", text="改后的第二条")
        await self.action("remove", id="d")
        await self.action("resume")
        for key in ["b", "c", "c"]:
            await c.execute("turn", {"queued": key})
        self.assertEqual(processed, ["第一条", "改后的第二条", "第三条"])
        self.assertFalse(c.chat_queue.items)

    async def test_poll_does_not_resend_unchanged_quotes_and_coverage_is_lazy(self):
        c = self.c
        c.account = (12000, "")
        await c.execute("queue_submit", {"id":"a","text":"解释这段","quotes":["引用内容"*150]})
        c.mail.db.progress(*c.mail.scopes()[0], "group", "42000", "测试群", 10, "2", "完成")
        c.mail.refresh(tasks=False)
        req = dict(since=-1, coverage=False)
        with patch.object(c.mail.db, "coverage", wraps=c.mail.db.coverage) as read:
            first = await c.execute("state", req)
            self.assertTrue(first["changes"]["chatQueue"]["items"][0]["quotes"])
            self.assertEqual(first["changes"]["coverage"], [])
            req.update(instance=first["instance"], since=first["cursor"])
            c.log("进度变化")
            changed = await c.execute("state", req)
            self.assertNotIn("chatQueue", changed["changes"])
            read.assert_not_called()
            req.update(since=changed["cursor"], coverage=True)
            panel = await c.execute("state", req)
            self.assertEqual(panel["changes"]["coverage"][0]["name"], "测试群")
            req.update(since=panel["cursor"])
            await self.action("edit", id="a", text="简要说明")
            updated = await c.execute("state", req)
            self.assertEqual(updated["changes"]["chatQueue"]["items"][0]["text"], "简要说明")
            read.assert_called_once()

    async def test_bound_images_and_source_do_not_follow_the_next_draft(self):
        c = self.c
        image = SimpleNamespace(name="first.png", preview="x")
        c.tools.images.append(image)
        c.tools.vision.describe = AsyncMock(return_value="第一张图")
        await self.submit("a", "看图")
        c.tools.source = Source("第二份文档", "测试材料")
        await self.submit("b", "总结一下")
        c.tools.source = None
        c.tools.images.append(SimpleNamespace(name="next.png", preview="y"))
        c.session.editor = SimpleNamespace(compose=AsyncMock(return_value="已总结"))
        await c.execute("turn", {"queued": "a"})
        await c.execute("turn", {"queued": "b"})
        self.assertEqual(c.tools.vision.describe.await_args.args[0], [image])
        self.assertEqual(c.session.editor.compose.await_args.args[1].title, "第二份文档")
        self.assertEqual([v.name for v in c.tools.images], ["next.png"])
        await self.action("mode", mode="interrupt")
        self.assertEqual(c.store.load("preferences", {})["send_mode"], "interrupt")

    async def test_guide_inserts_in_same_answer_without_replaying_prior_tools(self):
        c = self.c
        entered = asyncio.Event()
        prompts, lookups = [], []

        async def generate(messages, options):
            prompts.append(messages[-1]["content"])
            if len(prompts) == 1:
                emit("text", delta="过时的草稿")
                entered.set()
                await asyncio.Future()
            return ModelReply("按补充要求完成", "", 0)

        engine = SimpleNamespace(generate=generate)

        async def answer(messages, *, text, memory):
            lookups.append(text)
            return await generate_final(engine, messages)

        c.session.answerer = SimpleNamespace(answer=answer)
        await self.submit("one", "总结课程计划")
        first = asyncio.create_task(c.execute("turn", {"queued": "one"}))
        await asyncio.wait_for(entered.wait(), 2)
        await self.submit("two", "留下的下一条")
        state = await self.submit("three", "只保留三点")
        self.assertTrue(state["items"][-1]["canGuide"])
        with self.assertRaises(ValueError):
            await self.action("guide", id="three", active="stale")
        await self.action("guide", id="three", active="one")
        self.assertEqual((await first)["message"], "按补充要求完成")
        self.assertEqual(lookups, ["总结课程计划"])
        self.assertIn("总结课程计划", prompts[-1])
        self.assertIn("只保留三点", prompts[-1])
        self.assertEqual([i.id for i in c.chat_queue.items], ["two"])
        self.assertEqual(
            [r["text"] for r in c.history if r["kind"] == "user"], ["总结课程计划", "只保留三点"]
        )
        self.assertTrue(any(s["label"] == "插入本轮引导" for s in c.history[-1]["run"]["steps"]))
        await self.submit("four", "优先处理")
        await self.action("first", id="four")
        self.assertEqual([i.id for i in c.chat_queue.items], ["four", "two"])
        await self.action("mode", mode="steer")
        self.assertEqual(c.chat_queue.view()["mode"], "steer")

    async def test_insert_while_tool_busy_keeps_order_and_does_not_replay_tool(self):
        c = self.c
        entered, release = asyncio.Event(), asyncio.Event()
        engine = AsyncMock()
        engine.generate.return_value = ModelReply("完成", "", 0)

        async def answer(messages, **kwargs):
            entered.set()
            await release.wait()
            return await generate_final(engine, messages)

        c.session.answerer = SimpleNamespace(answer=AsyncMock(side_effect=answer))
        await self.submit("a", "整理要点")
        first = asyncio.create_task(c.execute("turn", {"queued": "a"}))
        await asyncio.wait_for(entered.wait(), 3)
        await self.submit("b", "下一轮")
        for key, text in (("c", "简短一点"), ("d", "附上摘要")):
            state = await self.submit(key, text)
            await self.action("insert", id=key, target=state["target"])
        release.set()
        await asyncio.wait_for(first, 3)
        c.session.answerer.answer.assert_awaited_once()
        engine.generate.assert_awaited_once()
        self.assertEqual(engine.generate.await_args.args[0][-1]["content"],
                         "整理要点\n\n用户补充要求\n简短一点\n\n用户补充要求\n附上摘要")
        self.assertEqual([i.id for i in c.chat_queue.items], ["b"])

    async def test_twice_daily_inbox_is_one_job_and_survives_reopen(self):
        c = self.c
        with patch.object(c.mail, "model", side_effect=AssertionError("不需要规划推理")):
            result = await c.execute("turn", {"text": REQUEST})
        self.assertIn("10:00、22:00", result["message"])
        again = Controller(c.cfg, no_qq=True, store=c.store)
        self.assertEqual(len(again.schedules.view()["jobs"]), 1)
        job = again.schedules.data["jobs"][0]
        again.mail.lookup = AsyncMock(return_value="未完成事项 2 项")
        await again.schedules.run_job(job)
        query = again.mail.lookup.await_args.args[0]
        self.assertIsNone(query.channel)
        self.assertEqual(query.period, "")
        self.assertEqual(len(again.schedules.data["events"]), 1)
        self.assertEqual((job["kind"], job["channel"], job["times"]), ("inbox", "全部", ["10:00", "22:00"]))

    async def test_insert_during_inbox_resumes_only_uncommitted_mail_and_settings_stay_available(self):
        c = self.c
        c.account = (12000, "")
        c.mail.auto_tasks = False
        c.mail.refresh()
        db, scopes = c.mail.db, c.mail.scopes()
        stamp = datetime.now().timestamp()
        ids = [db.append("QQ", "12000", "private", str(n), "资料", "", str(n), "整理材料",
                         stamp + n - 42000, "incoming", True) for n in range(42000, 42003)]
        db.commit([db.source(scopes, ids[0])], [dict(source=ids[0], title="整理材料", quote="整理材料",
                                                      due="", ownership="mine")])
        c.mail.refresh()
        tid = c.mail.todos[0]["id"]
        entered, processed = asyncio.Event(), []
        c.session.answerer = SimpleNamespace(answer=AsyncMock(return_value=ModelReply("先回答", "", 0)))

        async def review(model, group, context, **kw):
            processed.append(group[0]["id"])
            if len(processed) == 2:
                entered.set()
                await asyncio.Future()
            return []

        with patch.object(c.recovery, "catch_up", AsyncMock()) as catch_up, patch.object(c.mail, "model"), \
                patch("llm_app.desktop_mail.review_batch", side_effect=review):
            job = asyncio.create_task(c.execute("review_tasks", {}))
            await asyncio.wait_for(entered.wait(), 3)
            await c.execute("complete_task", {"id": tid})
            await c.execute("message_preset", {"text": " 简短回答 "})
            self.assertEqual(c.store.reply_persona(), "简短回答")
            self.assertEqual(c.mail.todos, [])
            self.assertIs(c.active, job)
            view = await self.submit("b", "插入的问题")
            with self.assertRaises(ValueError):
                await self.action("insert", id="b", target="stale")
            await self.action("insert", id="b", target=view["target"])
            self.assertTrue((await asyncio.wait_for(job, 3))["deferred"])
            self.assertEqual(c.history[-1]["run"]["steps"][-1]["status"], "paused")
            self.assertEqual((await c.execute("turn", {"queued": "b"}))["message"], "先回答")
            continuation, = c.chat_queue.view()["items"]
            self.assertTrue(continuation["resumeReview"])
            await c.execute("turn", {"queued": continuation["id"]})
            self.assertEqual(processed, [ids[1], ids[2], ids[2]])
            self.assertEqual(c.mail.remaining, 0)
            self.assertFalse(c.chat_queue.items)
            self.assertFalse(db.tasks(scopes))
            catch_up.assert_awaited_once()

    async def test_quoted_reminder_needs_owner_time_and_live_task(self):
        c = self.c
        now = datetime.now()
        day = now.date() + timedelta(days=3)
        c.mail.todos = [dict(id=5, title="交实验报告", scheduled_for=f"{day}T09:00")]
        c.session.answerer = SimpleNamespace(answer=AsyncMock(side_effect=AssertionError("无需普通模型判断")))
        await c.execute("queue_submit", {"id":"a", "quotes":["交实验报告"], "text":"这个在前一天晚上提醒我"})
        result = await c.execute("turn", {"queued":"a"})
        self.assertIn("几点提醒", result["message"])
        self.assertEqual(c.schedules.view()["jobs"], [])
        await c.execute("turn", {"text":"20:00就可以"})
        job, = c.store.load("schedules", {})["jobs"]
        self.assertEqual((job["kind"], job["repeat"]), ("reminder", "once"))
        self.assertEqual(datetime.fromtimestamp(job["next"]), datetime.fromisoformat(f"{day-timedelta(days=1)}T20:00"))
        await c.execute("turn", {"text":"交实验报告这个在前一天晚上提醒我"})
        c.mail.todos = []
        self.assertIn("未创建", (await c.execute("turn", {"text":"晚上八点"}))["message"])
        self.assertEqual(len(c.schedules.view()["jobs"]), 1)
        for hour, wanted in [(8, "11 10:00"), (10, "11 22:00"), (17, "11 22:00"), (22, "12 10:00")]:
            local = datetime(2026, 12, 11, hour)
            j = explicit_inbox_plan(REQUEST, local)
            self.assertEqual(datetime.fromtimestamp(j["next"]).strftime("%d %H:%M"), wanted)
        saturday = datetime(2026, 12, 12, 8)
        weekdays = explicit_inbox_plan("每个工作日上午十点和晚上十点查看微信待办", saturday)
        self.assertEqual(datetime.fromtimestamp(weekdays["next"]), datetime(2026, 12, 14, 10))
        self.assertEqual(
            datetime.fromtimestamp(advance(weekdays, weekdays["next"])), datetime(2026, 12, 14, 22)
        )
        old = {"first": datetime(2026, 12, 11, 9).timestamp(), "repeat": "daily"}
        self.assertEqual(datetime.fromtimestamp(advance(old, old["first"])), datetime(2026, 12, 12, 9))
        data = {
            "title": "提醒",
            "kind": "reminder",
            "instruction": "休息",
            "channel": "全部",
            "repeat": "daily",
            "first": "2026-12-11T10:00",
            "minutes": 0,
            "times": ["22:00", "10:00", "10:00"],
        }
        self.assertEqual(validate_plan(json.dumps(data), saturday)["times"], ["10:00", "22:00"])
        self.assertIsNone(explicit_inbox_plan("每天10点发QQ消息给小王", saturday))

    async def test_send_modes_distinguish_guiding_from_interrupting(self):
        c = self.c
        began = asyncio.Event()
        prompts = []

        async def generate(messages, options):
            text = messages[-1]["content"]
            prompts.append(text)
            if text in {"原问题", "另一次生成"}:
                began.set()
                await asyncio.Future()
            return ModelReply("已应答", "", 0)

        async def answer(messages, **kwargs):
            return await generate_final(SimpleNamespace(generate=generate), messages)

        c.session.answerer = SimpleNamespace(answer=answer)
        await self.action("mode", mode="steer")
        await self.submit("a", "原问题")
        a = asyncio.create_task(c.execute("turn", {"queued": "a"}))
        await asyncio.wait_for(began.wait(), 2)
        await self.submit("b", "补充一个例子")
        self.assertEqual((await a)["message"], "已应答")
        self.assertEqual(prompts, ["原问题", "原问题\n\n用户补充要求\n补充一个例子"])
        await self.action("mode", mode="queue")
        began.clear()
        await self.submit("c", "另一次生成")
        running = asyncio.create_task(c.execute("turn", {"queued": "c"}))
        await asyncio.wait_for(began.wait(), 2)
        await self.submit("d", "原队首")
        await self.action("mode", mode="interrupt")
        await self.submit("e", "独立的新消息")
        self.assertTrue((await running)["cancelled"])
        self.assertEqual([i.id for i in c.chat_queue.items], ["e", "d"])
        await c.execute("turn", {"queued": "e"})
        self.assertEqual(prompts[-1], "独立的新消息")

    async def test_internal_speed_is_live_and_payload_stays_private(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def generate(messages, options):
            emit("thought", delta="内部内容")
            emit("text", delta="内部JSON")
            emit("count", tokens=1)
            await asyncio.sleep(0.12)
            emit("count", tokens=7)
            started.set()
            await release.wait()
            emit("rate", value=31.5)
            return ModelReply("{}", "", 0.2)

        local = SimpleNamespace(generate=generate, info=ModelInfo("local", 8192, 512, False))
        service = ModelService(local, "测试")
        capture = RunActivity("定时规划")
        token = observer.set(capture.event)
        try:
            job = asyncio.create_task(
                service.generate(
                    [{"role": "user", "content": "安排"}], GenerationOptions(purpose="schedule_plan")
                )
            )
            await asyncio.wait_for(started.wait(), 3)
            view = capture.view(live=True)
            self.assertEqual(
                (view["model"], view["tokens"], view["text"], view["thought"]), ("local", 7, "", "")
            )
            self.assertGreater(view["rate"], 0)
            release.set()
            await job
            self.assertEqual(capture.rate, 31.5)
        finally:
            release.set()
            observer.reset(token)

    async def test_memory_edit_local_preview_atomicity_and_summary(self):
        c = self.c
        c.note_change("save", "称呼", "同学")
        key = c.journal.notes()[0]["id"]
        before = c.journal.checkpoint()
        local, remote = AsyncMock(), AsyncMock()
        local.info = ModelInfo("local", 8192, 2048, False)
        local.generate.return_value = ModelReply(
            json.dumps(
                {
                    "changes": [{"op": "update", "id": key, "title": "称呼", "body": "小林"}],
                    "summary": "已约定称呼小林。",
                },
                ensure_ascii=False,
            ),
            "",
            0,
        )
        c.session.service = ModelService(
            ProviderRoute(local, SimpleNamespace(remote=remote, allow_private=True)), "测试"
        )
        result = await c.execute("memory_adjust", {"text": f"把 #{key} 改为小林，并把摘要同步更正"})
        remote.generate.assert_not_awaited()
        self.assertEqual(c.journal.notes()[0]["body"], "同学")
        c.note_change("update", "称呼", "后来改动")
        with self.assertRaisesRegex(ValueError, "变化"):
            await c.execute("confirm", {"token": result["plan"]})
        self.assertEqual(c.journal.checkpoint(), before)
        result = await c.execute("memory_adjust", {"text": f"更正 #{key} 和摘要"})
        await c.execute("confirm", {"token": result["plan"]})
        self.assertEqual(c.journal.notes()[0]["body"], "小林")
        self.assertEqual(c.journal.checkpoint().notes, "已约定称呼小林。")
