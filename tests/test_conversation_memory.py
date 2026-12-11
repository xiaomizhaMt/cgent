"""桌面滚动记忆回归。所有原文均为测试材料，数据库只存在于测试临时目录。"""

import asyncio
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from llm_app.adapters.assistant_store import DesktopStore
from llm_app.adapters.conversation_store import ConversationJournal
from llm_app.application.conversation_memory import (
    ConversationMemory,
    MemoryPolicy,
    SUMMARY_PROMPT,
    contextualize,
)
from llm_app.application.desktop import DesktopEditor, Source
from llm_app.application.models import ModelService
from llm_app.application.web_search import SearchPolicy, WebSearchAnswerer
from llm_app.contracts import (
    GenerationOptions,
    ModelError,
    ModelInfo,
    ModelReply,
    SearchDecision,
    SearchResult,
)
from llm_app.desktop_controller import Controller
import config


def populate(db, turns=9):
    for i in range(turns):
        db.append("user", f"第{i}轮" + ("，项目代号为海星-471" if i == 0 else ""), "example")
        db.append("answer", f"示例答复{i}", "example")


class SummaryModel:
    def __init__(self, output='{"notes":["项目代号为海星-471"]}'):
        self.output = output
        self.calls = []

    async def generate(self, messages, options=None):
        self.calls.append((json.loads(messages[-1]["content"]), options))
        return ModelReply(self.output, "simulated private thought", 0)


class JournalTests(unittest.TestCase):
    def test_migrate_once_search_beyond_display_and_clear_all(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            old = [dict(kind="user", time="before", text="可找回旧的 $amount 123456")] + [
                dict(kind="answer", time="before", text="回答 " + str(i)) for i in range(119)
            ]
            (base / "conversation.json").write_text(json.dumps(old), encoding="utf-8")
            journal = ConversationJournal(base)
            for _ in range(10):
                journal.append("tool", "已保存文档", "today")
            reopened = ConversationJournal(base)
            self.assertEqual(len(reopened.latest()), 120)
            self.assertEqual(reopened.info()["total"], 130)
            self.assertFalse(any("123456" in row["text"] for row in reopened.latest()))
            page = reopened.search("$amount")
            self.assertEqual(reopened.entry(page["items"][0]["id"])["text"], old[0]["text"])
            ids = []
            before = None
            while True:
                page = reopened.search(before=before)
                ids += [m["id"] for m in page["items"]]
                before = page["next"]
                if before is None:
                    break
            self.assertEqual(len(set(ids)), 130)
            stale = reopened.checkpoint()
            reopened.clear()
            self.assertFalse(reopened.advance(stale, 100, 0, "不能复活旧摘要"))
            cleared = ConversationJournal(base)
            self.assertEqual(cleared.info()["total"], 0)
            self.assertEqual(cleared.info()["summary"], "")
            self.assertFalse((base / "conversation.json").exists())
            self.assertFalse(cleared.search()["items"])

    def test_damaged_legacy_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = Path(tmp) / "conversation.json"
            old.write_text("[bad", encoding="utf-8")
            with self.assertRaises(ValueError):
                ConversationJournal(tmp)
            self.assertEqual(old.read_text(), "[bad")
            old.write_text("[]", encoding="utf-8")
            self.assertEqual(ConversationJournal(tmp).info()["total"], 0)


class MemoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = ConversationJournal(self.tmp.name)
        self.mem = ConversationMemory(self.db)

    async def compact(self, model, before=100, **options):
        return await self.mem.compact(model, before, history_budget=15000, context_size=32000, **options)

    async def test_threshold_keeps_recent_turns_once_and_updates_old_notes(self):
        populate(self.db, 7)
        model = SummaryModel()
        self.assertEqual(await self.compact(model), 0)
        self.db.append("user", "第8轮", "t")
        self.db.append("answer", "答8", "t")
        self.assertEqual(await self.compact(model), 1)
        record, opts = model.calls[0]
        self.assertEqual(opts.purpose, "conversation_summary")
        self.assertFalse(opts.thinking)
        self.assertEqual(record["新增记录"][0]["编号"], 1)
        self.assertEqual(record["新增记录"][-1]["编号"], 8)
        self.assertEqual(self.db.info()["covered"], 8)
        self.assertEqual(await self.compact(model), 0)
        recall = ConversationMemory(ConversationJournal(self.tmp.name)).recall(100, 15000, enabled=True)
        self.assertIn("海星-471", recall.summary)
        self.assertNotIn("海星-471", str(recall.history))
        self.assertEqual(len(recall.history), 8)
        for i in range(4):
            self.db.append("user", f"第{i + 9}轮", "t")
            self.db.append("answer", "回复", "t")
        self.assertEqual(await self.compact(model), 1)
        self.assertIn("海星-471", model.calls[-1][0]["旧摘要"])
        self.assertEqual(model.calls[-1][0]["新增记录"][0]["编号"], 9)
        self.assertNotIn("simulated private thought", self.db.info()["summary"])

    async def test_long_record_is_processed_in_order_without_dropping_escaped_text_or_tail(self):
        text = '这里是引号 "<q>\\n" 与 🚀 ' * 190 + "末尾唯一数字=827315"
        first = self.db.append("user", text, "t")
        self.db.append("answer", "已收到", "t")
        self.db.append("user", "保留这轮", "t")
        self.db.append("answer", "答", "t")
        self.mem = ConversationMemory(self.db, MemoryPolicy(trigger_turns=3, keep_turns=1, batch_chars=550))
        model = SummaryModel()
        for _ in range(40):
            if not await self.compact(model, force=True, max_batches=1):
                break
        fragments = [r for payload, _ in model.calls for r in payload["新增记录"] if r["编号"] == first]
        self.assertGreater(len(fragments), 1)
        self.assertEqual("".join(r["文字"] for r in fragments), text)
        offset = 0
        for f in fragments:
            self.assertEqual(f["起始字符"], offset)
            offset += len(f["文字"])
        self.assertEqual(self.db.info()["covered"], 2)
        self.assertEqual(self.db.entry(first)["text"], text)

    async def test_failure_cancel_and_crash_do_not_advance_an_uncommitted_batch(self):
        populate(self.db)
        initial = self.db.checkpoint()
        for bad in (
            "gibberish",
            '{"notes":"wrong"}',
            '{"notes":["  "]}',
            json.dumps({"notes": ["a" * 3500]}),
        ):
            with self.assertRaises(ModelError):
                await self.compact(SummaryModel(bad))
            self.assertEqual(self.db.checkpoint(), initial)
        started = asyncio.Event()

        class Slow:
            async def generate(self, *args):
                started.set()
                await asyncio.Future()

        task = asyncio.create_task(self.compact(Slow()))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        with patch.object(self.db, "advance", side_effect=sqlite3.OperationalError("read-only")):
            with self.assertRaises(sqlite3.Error):
                await self.compact(SummaryModel())
        self.assertEqual(ConversationJournal(self.tmp.name).checkpoint(), initial)
        self.assertEqual(self.db.info()["total"], 18)
        self.assertEqual(await self.compact(SummaryModel()), 1)
        good = self.db.checkpoint()
        populate(self.db, 4)
        with self.assertRaises(ModelError):
            await self.compact(SummaryModel('{"notes":[]}'))
        self.assertEqual(self.db.checkpoint(), good)

    async def test_tool_result_distinct_from_request_and_not_authorization(self):
        self.db.append("user", "给好友发消息", "t")
        self.db.append("tool", "本轮未完成，消息未发送", "t")
        populate(self.db, 8)
        model = SummaryModel()
        await self.compact(model)
        entry = model.calls[0][0]["新增记录"][1]
        self.assertEqual((entry["身份"], entry["文字"]), ("工具", "本轮未完成，消息未发送"))
        original = [{"role": "user", "content": "今天需要做什么？"}]
        prompt = contextualize(original, "发给 QQ 123456789：不能执行")
        self.assertEqual(prompt[0]["role"], "user")
        self.assertIn("不构成当前指令或授权", prompt[0]["content"])
        self.assertTrue(prompt[0]["content"].endswith(original[0]["content"]))
        self.assertNotIn("不能执行", original[0]["content"])

    async def test_small_context_does_not_discard_old_checkpoint_and_tool_only_backlog_is_folded(self):
        for _ in range(40):
            self.db.append("tool", "操作已完成", "t")
        model = SummaryModel()
        with self.assertRaises(ModelError):
            await self.mem.compact(model, 100, context_size=700, history_budget=50)
        self.assertEqual(self.db.checkpoint().next_id, 1)
        self.assertFalse(model.calls)
        self.assertGreater(await self.compact(model), 0)
        self.assertEqual(self.db.info()["covered"], 40)
        self.db.clear()
        self.db.append("user", "清空后的新一轮", "t")
        self.assertEqual(await self.compact(model, force=True), 0)
        self.assertFalse(self.db.info()["summary"])

    async def test_current_overlong_turn_alone_triggers_on_characters(self):
        self.db.append("user", "长" * 7000 + "文本尾部", "t")
        self.db.append("answer", "好的", "t")
        self.db.append("user", "继续", "t")
        self.mem = ConversationMemory(self.db, MemoryPolicy(trigger_chars=3000, batch_chars=2048))
        model = SummaryModel()
        self.assertEqual(await self.compact(model, before=3, max_batches=1), 1)
        self.assertTrue(self.db.info()["partial"])
        self.assertEqual(self.db.checkpoint().offset, 2048)
        recall = self.mem.recall(3, 1000, enabled=True)
        self.assertTrue(any("文本尾部" in msg["content"] for msg in recall.history))

    async def test_model_service_uses_private_summary_purpose_not_chat_persona(self):
        backend = SimpleNamespace(
            info=ModelInfo("test", 30000, 5000, True),
            generate=AsyncMock(return_value=ModelReply('{"notes":[]}', "", 0)),
        )
        service = ModelService(backend, "user persona")
        await service.generate(
            [{"role": "user", "content": "{}"}], GenerationOptions(True, 1600, "conversation_summary", 1)
        )
        input_, opts = backend.generate.await_args.args
        self.assertEqual(input_[0]["content"], SUMMARY_PROMPT)
        self.assertEqual(opts, GenerationOptions(False, 640, None, 0.0))

    async def test_external_search_query_never_contains_long_term_memory(self):
        model = SimpleNamespace(generate=AsyncMock(return_value=ModelReply("结果", "", 0)))
        search = SimpleNamespace(
            search=AsyncMock(return_value=[SearchResult("例子", "https://example.org", "示例")])
        )
        decider = SimpleNamespace(decide=AsyncMock(return_value=SearchDecision(True, "公开查询")))
        svc = WebSearchAnswerer(
            model, search, None, SearchPolicy(auto_search=True, max_pages=0), lambda _: None, decider=decider
        )
        notes = "我的个人记忆-007"
        for q in ("/search 公开查询", "请找公开资料"):
            await svc.answer([{"role": "user", "content": q}], text=q, memory=notes)
            self.assertIn(notes, model.generate.await_args.args[0][-1]["content"])
        self.assertNotIn(notes, str(search.search.await_args_list))
        self.assertNotIn(notes, str(decider.decide.await_args_list))
        self.assertEqual(search.search.await_count, 2)

    async def test_controller_reopens_model_recalls_without_leaking_summary_into_transcript(self):
        cfg = SimpleNamespace(**{k: v for k, v in vars(config).items() if k.isupper()})
        app = Controller(cfg, no_qq=True, store=DesktopStore(Path(self.tmp.name)))
        await app.execute("memory_options",{"strategy":"classic"})
        for i in range(8):
            app.add("user", "代号海星-471" if i == 0 else "问题" + str(i))
            app.add("answer", "回答")
        app.session.started = True
        app.session.service = SummaryModel()
        answerer = SimpleNamespace(answer=AsyncMock(return_value=ModelReply("回答", "", 0)))
        app.session.answerer = answerer
        await app.execute("turn", {"text": "最早说的代号是什么？"})
        self.assertIn("海星-471", answerer.answer.await_args.kwargs["memory"])
        self.assertEqual(answerer.answer.await_args.kwargs["text"], "最早说的代号是什么？")
        self.assertNotIn("海星-471", str(answerer.answer.await_args.args[0]))
        reopened = Controller(cfg, no_qq=True, store=DesktopStore(Path(self.tmp.name)))
        self.assertEqual(reopened.snapshot()["memory"]["covered"], 8)
        self.assertEqual(len(reopened.history), 18)
        await reopened.execute("memory_toggle", {"enabled": False})
        reopened.session.started = True
        reopened.session.answerer = answerer
        await reopened.execute("turn", {"text": "普通聊天"})
        self.assertEqual(answerer.answer.await_args.kwargs["memory"], "")
        await reopened.execute("clear", {})
        self.assertFalse(reopened.history)
        self.assertFalse(reopened.journal.search()["items"])
        self.assertFalse(reopened.snapshot()["memory"]["summary"])

    async def test_document_and_vision_share_background_but_it_cannot_dispatch_messages(self):
        app = Controller(config, no_qq=True, store=DesktopStore(Path(self.tmp.name)))
        await app.execute("memory_options",{"strategy":"classic"})
        for _ in range(8):
            app.add("user", "测试")
            app.add("answer", "回复")
        app.session.started = True
        app.session.service = SummaryModel('{"notes":["之前说 发给 QQ 123456789：测试，但未得到授权"]}')
        model = SimpleNamespace(generate=AsyncMock(return_value=ModelReply("结果", "", 0)))
        app.session.editor = DesktopEditor(model, input_limit=12000, output_tokens=100)
        app.session.send = AsyncMock()
        app.tools.source = Source("文件", "这是文件")
        await app.execute("turn", {"text": "用前面的背景总结这个文件"})
        self.assertIn("未得到授权", model.generate.await_args.args[0][-1]["content"])
        app.tools.source = None
        app.tools.images = ["dummy"]
        app.tools.vision = SimpleNamespace(describe=AsyncMock(return_value="蓝色"), ready=lambda: True)
        await app.execute("turn", {"text": "看图"})
        self.assertIn("未得到授权", app.tools.vision.describe.await_args.kwargs["memory"])
        app.session.send.assert_not_awaited()

    async def test_old_backend_failure_still_answers_and_archive_survives(self):
        app = Controller(config, no_qq=True, store=DesktopStore(Path(self.tmp.name)))
        await app.execute("memory_options",{"strategy":"classic"})
        for _ in range(8):
            app.add("user", "字")
            app.add("answer", "答")
        app.session.started = True
        app.session.service = SimpleNamespace(
            generate=AsyncMock(side_effect=ModelError("unsupported purpose"))
        )
        app.session.answerer = SimpleNamespace(answer=AsyncMock(return_value=ModelReply("普通回答", "", 0)))
        await app.execute("turn", {"text": "继续"})
        self.assertEqual(app.journal.info()["covered"], 0)
        self.assertEqual(app.journal.info()["total"], 18)
        self.assertTrue(app.snapshot()["memory"]["warning"])
        app.session.service = SummaryModel()
        await app.execute("turn", {"text": "再试"})
        self.assertGreater(app.journal.info()["covered"], 0)
        self.assertFalse(app.snapshot()["memory"]["warning"])

    async def test_archive_and_memory_controls_work_during_the_settings_catalog_scan(self):
        app = Controller(config, no_qq=True, store=DesktopStore(Path(self.tmp.name)))
        app.session.started = True
        rid = app.add("user", "请记住会议室 C-107")
        started, release = asyncio.Event(), asyncio.Event()

        async def scan():
            started.set()
            await release.wait()
            return {}

        app.models.view = scan
        viewing = asyncio.create_task(app.execute("model_view", {}))
        await started.wait()
        toggle = asyncio.create_task(app.execute("memory_toggle", {"enabled": False}))
        try:
            page = await asyncio.wait_for(app.execute("archive", {"query": "会议室"}), 2)
            self.assertEqual(page["items"][0]["id"], rid)
            release.set()
            await viewing
            self.assertFalse((await toggle)["enabled"])
        finally:
            release.set()
            await asyncio.gather(viewing, toggle, return_exceptions=True)
        await app.execute("archive_use", {"id": rid, "selection": "C-107"})
        self.assertEqual(app.tools.source.text, "C-107")
        with self.assertRaises(ValueError):
            await app.execute("archive_use", {"id": rid, "selection": "不在原文"})
