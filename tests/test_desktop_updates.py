import asyncio
import json
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web
import config
from llm_app.activity import RunActivity, observer, emit
from llm_app.adapters.assistant_store import DesktopStore
from llm_app.adapters.compatible_api import CompatibleAPI
from llm_app.adapters.model_rpc import ModelRPCClient, ModelRPCServer
from llm_app.adapters.output_stream import OutputParts
from llm_app.application.inbox_query import inbox_query
from llm_app.application.models import ModelService
from llm_app.application.schedules import advance, validate_plan, schedule_request
from llm_app.contracts import ModelReply, GenerationOptions, ModelInfo
from llm_app.desktop_controller import Controller
from llm_app.desktop_reset import reset_saved_data


class Changes(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.path = Path(td.name)
        self.cfg = SimpleNamespace(**{k: v for k, v in vars(config).items() if k.isupper()})
        self.cfg.PROJECT_DIR = self.path
        self.cfg.SYSTEM_PROMPT = "普通测试人设"
        self.store = DesktopStore(self.path / "runtime")
        self.c = self.controller()
        self.addAsyncCleanup(self.c.stop)

    def controller(self):
        with patch("llm_app.desktop_controller.account_choices", return_value=[]):
            c = Controller(self.cfg, store=self.store, no_qq=True)
        c.account = (23000, "ws://127.0.0.1:2")
        c.session.started = True
        c.session.answerer = AsyncMock()
        return c

    def message(self, title, stamp, channel="QQ", acct="23000", direction="incoming", processed=True):
        db = self.c.mail.db
        key = db.append(
            channel, acct, "private", "12345", "演示会话", "12345", title, title, stamp, direction, True
        )
        if processed:
            db.commit(
                [db.source([(channel, acct)], key)],
                [dict(source=key, title=title, quote=title, due="", ownership="mine")],
            )
        return key

    async def test_reset_removes_all_profiles_and_history_but_keeps_daily_job_and_settings(self):
        c = self.c
        c.settings(auto_reply=True, message_reply_preset="回复简洁")
        stamp = time.time()
        self.message("待办原文", stamp-120)
        self.message("其他账号原文", stamp-100, acct="99999")
        self.message("微信原文", stamp-80, channel="微信", acct="本机微信")
        rid = c.add("user", "过时信息")
        c.record_run(rid, {"quotes": ["旧引用"]})
        c.note_change("save", "旧记忆", "过时信息")
        folder = self.store.root / "backups"
        folder.mkdir()
        backup = folder / "messages-before-task-reset-20261210-080000-123456.sqlite3"
        backup.write_bytes(b"old")
        other = folder / "my.sqlite3"
        other.write_bytes(b"other")
        job = await c.schedules.create("每天早上10点帮我查看QQ待办")
        job["last"] = "先前的检查"
        c.schedules.data["events"] = [{"result":"旧摘要"}]
        c.schedules.save()
        self.assertEqual(reset_saved_data(self.store, c.mail.scopes(), since=stamp), 1)
        self.assertFalse(backup.exists())
        self.assertEqual(other.read_bytes(), b"other")
        again = self.controller()
        self.addAsyncCleanup(again.stop)
        self.assertEqual(again.history, [])
        self.assertEqual(again.saved_notes, [])
        self.assertEqual(again.journal.search("过时")["items"], [])
        if again.journal.fts:
            with again.journal._db() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM recall_index_idx").fetchone()[0], 0)
        self.assertEqual(again.schedules.data, {"jobs": [{**job, "last": ""}], "events": []})
        self.assertTrue(again.auto_reply)
        self.assertEqual(again.store.reply_persona(), "回复简洁")
        db = again.mail.db
        with db.db() as conn:
            for table in ("mail", "todos", "task_events", "sync_state", "task_candidates"):
                self.assertEqual(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        self.assertEqual(db.review_floor("QQ", "23000"), stamp)
        self.assertIsNone(db.append("QQ", "23000", "private", "12345", "", "", "old", "重放",
                                    stamp-1, "incoming", True, live_event=True))
        self.assertIsNone(db.append("微信", "本机微信", "current", "测试", "", "", "wx", "无日期记录",
                                    stamp+1, "incoming", False, origin="history", reviewable=False))
        self.assertTrue(db.append("QQ", "23000", "private", "12345", "", "", "new", "新消息",
                                  stamp+1, "incoming", True))
        self.assertEqual(db.unprocessed_count(again.mail.scopes()), 1)

    async def test_software_reset_requires_fresh_confirmation_and_stops_inflight_work(self):
        c = self.c
        ready = asyncio.Event()

        async def answering(*args, **kwargs):
            ready.set()
            await asyncio.Future()

        async def reset(op, token=None):
            return await c.execute("reset_software", {"op": op, "token": token})

        c.session.answerer.answer.side_effect = answering
        await c.execute("queue_submit", {"id":"a", "text":"进行中"})
        running = asyncio.create_task(c.execute("turn", {"queued":"a"}))
        await asyncio.wait_for(ready.wait(), 3)
        await c.execute("queue_submit", {"id":"b", "text":"未发送的内容"})
        ticket = await reset("prepare")
        await reset("cancel", ticket)
        with self.assertRaises(ValueError):
            await reset("confirm", ticket)
        self.assertFalse(running.done())
        ticket = await reset("prepare")
        with patch.object(c, "start", AsyncMock()) as restart:
            await asyncio.wait_for(reset("confirm", ticket), 5)
            restart.assert_awaited_once()
        self.assertTrue((await running)["cancelled"])
        self.assertFalse(c.chat_queue.items)
        self.assertFalse(c.history)
        self.assertFalse(c.journal.latest())
        self.assertIsNone(c.live_run)
        with self.assertRaises(ValueError):
            await reset("confirm", ticket)

    async def test_question_reads_today_account_and_incoming_only(self):
        now = datetime.now()
        stamp = datetime.combine(now.date(), datetime.min.time()).timestamp()
        for title, ts, opts in [
            ("今天来信", stamp, {}),
            ("昨天来信", stamp - 1, {}),
            ("另一个账号", stamp, {"acct": "45001"}),
            ("微信示例", stamp, {"channel": "微信", "acct": "本机微信"}),
            ("我发出的", stamp, {"direction": "outgoing"}),
            ("未整理的消息", stamp, {"processed": False}),
        ]:
            self.message(title, ts, **opts)
        result = await self.c.execute("turn", {"text": "查看我的qq今天有没有人发来我要做的事"})
        msg = result["message"]
        for s in ("今天来信", "2 条来信", "1 条尚未整理", "查看事项 #", "尚未连接"):
            self.assertIn(s, msg)
        for s in ("昨天来信", "另一个账号", "微信示例", "我发出的"):
            self.assertNotIn(s, msg)
        self.c.session.answerer.answer.assert_not_called()
        self.assertEqual(self.c.history[-1]["run"]["steps"][0]["status"], "done")

    async def test_history_and_empty_coverage_are_not_a_model_answer(self):
        empty = await self.c.turn("查看我的qq今天有没有人发来我要做的事")
        self.assertIn("不能确认", empty["message"])
        t = time.time()
        self.message("早期原话", t - 86400)
        key = self.message("本日原话", t)
        msg = (await self.c.turn("看看我今天的 QQ 历史消息"))["message"]
        self.assertIn(f"查看消息 #{key} 原文", msg)
        self.assertNotIn("早期原话", msg)
        for s in ("如何查看QQ历史消息", "不要查看我的QQ历史消息", "/search 查询QQ消息格式", "你好"):
            self.assertIsNone(inbox_query(s))
        self.assertIsNotNone(inbox_query("QQ聊天记录"))
        self.assertEqual(self.c.api_history, [])

    async def test_prompt_updates_model_and_survives_without_overwriting_private_cfg(self):
        path = self.path / "config.local.json"
        path.write_text(json.dumps({"untouched": "fixture"}), encoding="utf8")
        b = SimpleNamespace(
            info=ModelInfo("fixture", 32000, 450, False), generate=AsyncMock(), close=AsyncMock()
        )
        b.generate.return_value = ModelReply("正文", "", 0)
        svc = ModelService(b, "旧提示", reply_persona=self.store.reply_persona)
        self.c.session.service = svc
        await self.c.execute("system_preset", {"text": "新的普通人设"})
        await self.c.execute("message_preset", {"text": "联系人专用人设"})
        for purpose, expected in [
            (None, "新的普通人设"),
            ("message_reply", "联系人专用人设"),
            ("schedule_plan", "定时任务"),
        ]:
            await svc.generate([{"role": "user", "content": "样例"}], GenerationOptions(purpose=purpose))
            self.assertIn(expected, b.generate.await_args.args[0][0]["content"])
        self.assertEqual(json.loads(path.read_text(encoding="utf8"))["untouched"], "fixture")
        self.assertEqual(json.loads(path.read_text(encoding="utf8"))["SYSTEM_PROMPT"], "新的普通人设")
        self.assertEqual(self.c.snapshot()["systemPrompt"], "新的普通人设")
        with self.assertRaises(ValueError):
            await self.c.execute("system_preset", {"text": " "})

    async def test_markers_split_across_reads_and_only_metrics_are_persistent(self):
        class Fake:
            async def answer(self, *args, **kwargs):
                parser = OutputParts()
                for x in ["<thi", "nk>临时思", "考</thi", "nk>答", "案<|im_", "end|>"]:
                    parser.feed(x)
                parser.feed("", True)
                emit("count", tokens=8)
                emit("rate", value=12.5)
                return ModelReply("答案", "临时思考", 1)

        self.c.session.answerer = Fake()
        await self.c.execute("turn", {"text": "你好"})
        run = self.c.history[-1]["run"]
        self.assertEqual((run["thought"], run["rate"], run["tokens"]), ("临时思考", 12.5, 8))
        self.assertEqual(self.c.journal.latest()[-1]["run"]["rate"], 12.5)
        self.assertNotIn("临时思考", str(self.c.journal.latest()))
        cap = RunActivity("查看")
        token = observer.set(cap.event)
        try:
            parser = OutputParts()
            for s in ("<thi", "nk>甲</t", "hink>乙"):
                parser.feed(s)
            parser.feed("", True)
        finally:
            observer.reset(token)
        self.assertEqual((cap.text, cap.thought), ("乙", "甲"))

    async def test_stream_rpc_is_optional_and_internal_decisions_are_hidden(self):
        class Backend:
            info = ModelInfo("fixture", 8192, 400, False)

            async def generate(self, *_):
                emit("text", delta="片段")
                emit("count", tokens=3)
                return ModelReply("结果", "", 0.1)

            async def close(self):
                pass

        svc = ModelService(Backend(), "提示")
        server = ModelRPCServer(svc, port=12345)
        server.server = await asyncio.start_server(server._handle, "127.0.0.1", 0)
        client = ModelRPCClient("127.0.0.1", server.server.sockets[0].getsockname()[1])
        self.addAsyncCleanup(server.close)
        q = [{"role": "user", "content": "测试"}]
        self.assertEqual((await client.generate(q)).text, "结果")
        cap = RunActivity("RPC")
        token = observer.set(cap.event)
        try:
            await client.generate(q)
            await client.generate(q, GenerationOptions(purpose="search_decision"))
        finally:
            observer.reset(token)
        self.assertEqual((cap.text, cap.tokens, cap.model), ("片段", 6, "fixture"))

    async def test_stream_api_uses_reported_tokens_not_chunk_counts(self):
        seen = []

        async def reply(r):
            seen.append(await r.json())
            packets = [
                {"choices": [{"delta": {"reasoning_content": "公开说明"}}]},
                {"choices": [{"delta": {"content": "这是一段长回答"}}]},
                {"choices": [], "usage": {"completion_tokens": 19}},
            ]
            raw = "".join("data: " + json.dumps(v) + "\n\n" for v in packets) + "data: [DONE]\n\n"
            return web.Response(body=raw.encode(), content_type="text/event-stream")

        a = web.Application()
        a.router.add_post("/v1/chat/completions", reply)
        runner = web.AppRunner(a)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        api = CompatibleAPI(
            f"http://127.0.0.1:{runner.addresses[0][1]}/v1", "demo", "", context=8192, limit=200
        )
        cap = RunActivity("API")
        token = observer.set(cap.event)
        try:
            ans = await api.generate([{"role": "user", "content": "test"}])
        finally:
            observer.reset(token)
        self.assertEqual((cap.text, cap.thought, cap.tokens), (ans.text, ans.thinking, 19))
        self.assertTrue(seen[0]["stream"])

    async def test_schedule_planned_persisted_and_overdue_runs_only_once(self):
        now = datetime.now()
        plan = dict(
            title="课程提醒",
            kind="reminder",
            instruction="检查课程安排",
            channel="全部",
            first=(now + timedelta(days=1)).strftime("%Y-%m-%dT09:00"),
            repeat="daily",
            minutes=0,
        )
        engine = AsyncMock()
        engine.generate.return_value = ModelReply(json.dumps(plan, ensure_ascii=False), "", 0.1)
        self.c.session.service = engine
        msg = await self.c.execute("turn", {"text": "每天上午 9 点提醒我检查课程安排"})
        self.assertIn("已安排", msg["message"])
        self.assertEqual(engine.generate.await_args.args[1].purpose, "schedule_plan")
        j = self.c.schedules.data["jobs"][0]
        j["first"] -= 86400 * 8
        j["next"] = j["first"]
        self.c.schedules.save()
        other = self.controller()
        try:
            other.schedules.start()
            for _ in range(50):
                if other.schedules.data["events"]:
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(len(other.schedules.data["events"]), 1)
            self.assertGreater(other.schedules.data["jobs"][0]["next"], time.time())
            await other.schedules.action(j["id"], "pause")
            self.assertEqual(other.schedules.data["jobs"][0]["status"], "paused")
            await other.schedules.action(j["id"], "delete")
            self.assertFalse(other.schedules.data["jobs"])
        finally:
            await other.stop()

    async def test_schedule_account_boundary_and_rules(self):
        now = datetime(2026, 12, 11, 17)  # Friday
        p = dict(
            kind="inbox",
            title="收件",
            instruction="待办",
            channel="QQ",
            first="2026-12-11T09:00",
            repeat="weekdays",
            minutes=0,
        )
        j = validate_plan(json.dumps(p), now)
        self.assertEqual(datetime.fromtimestamp(j["next"]), datetime(2026, 12, 14, 9))
        j.update(id="fixture", status="active", scopes={"QQ": "different"}, last="")
        self.c.schedules.data["jobs"].append(j)
        with patch.object(self.c.mail, "lookup", new_callable=AsyncMock) as lookup:
            await self.c.schedules.run_job(j)
            lookup.assert_not_called()
        self.assertEqual(self.c.schedules.data["events"][0]["state"], "failed")
        self.assertFalse(schedule_request("如何设置定时任务"))
        self.assertIsNone(advance({"first": 0, "repeat": "once"}, 1))

    async def test_scheduled_search_local_report_change_only_and_no_activity_after_stop(self):
        j = dict(
            id="web",
            title="公开动态",
            instruction="公开项目公告",
            kind="search",
            channel="全部",
            first=0,
            status="active",
            scopes={},
            last="",
            minutes=10,
            repeat="interval",
            next=0,
        )
        self.c.schedules.data["jobs"].append(j)
        self.c.session.answerer.answer.return_value = ModelReply("测试公告，不含私聊正文。", "", 0.2)
        for _ in range(2):
            await self.c.schedules.run_job(j)
        self.assertEqual([e["state"] for e in self.c.schedules.data["events"]], ["unchanged", "done"])
        self.assertEqual(
            self.c.session.answerer.answer.await_args.kwargs["options"].purpose, "schedule_report"
        )
        self.assertEqual(len([r for r in self.c.history if "定时任务 ·" in r["text"]]), 1)
        self.assertTrue(schedule_request("帮我跟踪公开项目动态，有变化时告诉我"))
        j["next"] = 0
        block = asyncio.Event()

        async def waiting(*a, **kw):
            block.set()
            await asyncio.Future()

        self.c.session.answerer.answer.side_effect = waiting
        self.c.schedules.start()
        await asyncio.wait_for(block.wait(), 2)
        await self.c.schedules.stop()
        self.assertEqual(len(self.c.schedules.data["events"]), 2)
        self.assertEqual(j["next"], 0)

    async def test_cancel_stream_keeps_status_and_does_not_persist_partial_reasoning(self):
        started = asyncio.Event()

        async def wait(*a, **kw):
            with __import__("llm_app.activity", fromlist=["step"]).step("本地推理"):
                emit("thought", delta="临时不可归档")
                started.set()
                await asyncio.Future()

        self.c.session.answerer.answer.side_effect = wait
        task = asyncio.create_task(self.c.execute("turn", {"text": "说一句话"}))
        await asyncio.wait_for(started.wait(), 2)
        await self.c.execute("cancel_job", {})
        with self.assertRaises(asyncio.CancelledError):
            await task
        saved = self.c.journal.latest()
        self.assertEqual(saved[-1]["run"]["status"], "cancelled")
        self.assertEqual(saved[-1]["run"]["steps"][0]["status"], "cancelled")
        self.assertNotIn("临时不可归档", str(saved))

    def test_nonstream_api_tagged_reasoning_stays_out_of_the_reply(self):
        reply = CompatibleAPI._reply("<think>思考</think>给联系人的正文", None, time.monotonic())
        self.assertEqual(reply.text, "给联系人的正文")
        self.assertEqual(reply.thinking, "思考")
