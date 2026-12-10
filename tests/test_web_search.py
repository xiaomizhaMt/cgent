"""联网用例与对话集成回归：假模型、假消息连接，不发送真实 QQ 消息。"""

import asyncio
import copy
import socket
import time
import unittest
from dataclasses import replace

from llm_app.application.qq_chat import BotPolicy, QQChatService
from llm_app.application.models import ModelService
from llm_app.adapters.model_rpc import ModelRPCClient, ModelRPCServer
from llm_app.application.web_search import SearchPolicy, WebSearchAnswerer
from llm_app.contracts import ChatTarget, GenerationOptions, IncomingMessage, ModelInfo, ModelReply, SearchError, SearchResult, WebPage
from llm_app.presentation.model_console import ModelConsole


HITS = [SearchResult("Python 官方", "https://www.python.org/", "编程语言的官方资料。"),
        SearchResult("Python 文档", "https://docs.python.org/3/", "标准库和语言文档。")]


class FakeModel:
    def __init__(self, text="根据资料回答 [1]。"):
        self.calls = []
        self.text = text

    async def generate(self, messages, options=None):
        self.calls.append((copy.deepcopy(messages), options))
        return ModelReply(self.text, "测试思考", 0.1)


class FakeSearch:
    def __init__(self, hits=None, error=None):
        self.hits = HITS if hits is None else hits
        self.error = error
        self.queries = []

    async def search(self, query, limit):
        self.queries.append(query)
        if self.error:
            raise self.error
        return self.hits[:limit]


class FakeReader:
    async def read(self, url):
        if "docs." in url:
            raise SearchError("读取失败")
        return WebPage(url, "这是读取的网页正文。" * 500)


class WaitingSearch:
    def __init__(self):
        self.started = asyncio.Event()
        self.cancelled = False

    async def search(self, query, limit):
        self.started.set()
        try:
            await asyncio.Future()
        finally:
            self.cancelled = True


def make_answerer(model=None, search=None, **kwargs):
    return WebSearchAnswerer(model or FakeModel(), search or FakeSearch(), FakeReader(),
                             kwargs.pop("policy", SearchPolicy()), lambda _: None, **kwargs)


class SearchUseCaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_plain_chat_does_not_search_even_with_old_search_history(self):
        model, search = FakeModel(), FakeSearch()
        answerer = make_answerer(model, search)
        messages = [{"role": "user", "content": "/search 旧问题"},
                    {"role": "assistant", "content": "旧回答"},
                    {"role": "user", "content": "继续解释"}]
        reply = await answerer.answer(messages, text="继续解释")
        self.assertEqual(search.queries, [])
        self.assertEqual(model.calls[0][0], messages)
        self.assertNotIn("参考来源", reply.text)

    async def test_query_only_current_text_and_original_messages_unchanged(self):
        model, search = FakeModel(), FakeSearch()
        answerer = make_answerer(model, search)
        messages = [{"role": "user", "content": "PRIVATE_HISTORY"},
                    {"role": "assistant", "content": "旧回答"},
                    {"role": "user", "content": "群成员 QQ 123：/search Python"}]
        original = copy.deepcopy(messages)
        options = GenerationOptions(True, 256)
        reply = await answerer.answer(messages, text="/search Python", options=options)
        self.assertEqual(search.queries, ["Python"])
        self.assertEqual(messages, original)
        enriched = model.calls[0][0][-1]["content"]
        self.assertIn("网页正文节选", enriched)
        self.assertIn("搜索摘要", enriched)
        self.assertIn("群成员 QQ 123", enriched)
        self.assertIs(model.calls[0][1], options)
        self.assertTrue(reply.text.endswith(HITS[1].url))
        self.assertEqual(reply.thinking, "测试思考")

    async def test_budgets_trim_old_history_and_preserve_complete_source_links(self):
        model = FakeModel("很长的回答" * 2000)
        policy = replace(SearchPolicy(), max_context_chars=1000, max_prompt_chars=4000)
        answerer = make_answerer(model, policy=policy, reply_char_limit=450)
        messages = []
        for _ in range(20):
            messages.extend([{"role": "user", "content": "旧" * 500},
                             {"role": "assistant", "content": "答" * 500}])
        messages.append({"role": "user", "content": "/search Python"})
        original = copy.deepcopy(messages)
        reply = await answerer.answer(messages, text="/search Python")
        sent = model.calls[0][0]
        self.assertLessEqual(sum(len(x["content"]) for x in sent), 4000)
        self.assertEqual([x["role"] for x in sent[:-1]], ["user", "assistant"] * (len(sent) // 2))
        self.assertLessEqual(len(reply.text), 450)
        self.assertIn(HITS[0].url, reply.text)
        self.assertIn(HITS[1].url, reply.text)
        self.assertEqual(messages, original)

    async def test_invalid_disabled_or_empty_search_never_calls_model(self):
        cases = [(SearchPolicy(), "/search", FakeSearch()),
                 (replace(SearchPolicy(), enabled=False), "/search Python", FakeSearch()),
                 (SearchPolicy(), "/search " + "字" * 501, FakeSearch()),
                 (SearchPolicy(), "/search Python", FakeSearch(hits=[])),
                 (SearchPolicy(), "/search Python", FakeSearch(error=SearchError("offline")))]
        for policy, text, search in cases:
            with self.subTest(text=text[:30], enabled=policy.enabled):
                model = FakeModel()
                with self.assertRaises(SearchError):
                    await make_answerer(model, search, policy=policy).answer(
                        [{"role": "user", "content": text}], text=text)
                self.assertEqual(model.calls, [])

    async def test_timeout_and_cancel_do_not_fall_back_to_model(self):
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                model, search = FakeModel(), WaitingSearch()
                answerer = make_answerer(model, search, policy=replace(SearchPolicy(), retrieval_timeout=0.03))
                task = asyncio.create_task(answerer.answer(
                    [{"role": "user", "content": "/search Python"}], text="/search Python"))
                await search.started.wait()
                if cancel:
                    task.cancel()
                with self.assertRaises(asyncio.CancelledError if cancel else SearchError):
                    await task
                self.assertTrue(search.cancelled)
                self.assertEqual(model.calls, [])

    def test_command_boundary_and_invalid_policy(self):
        answerer = make_answerer()
        for text in ("/search", "/search Python", " /search\tPython "):
            self.assertTrue(answerer.is_command(text))
        for text in ("/searching", "请 /search Python", "你好"):
            self.assertFalse(answerer.is_command(text))
        for changes in ({"command_prefix": "/pause"}, {"max_pages": 6},
                        {"max_prompt_chars": 1000}, {"retrieval_timeout": float("nan")}):
            with self.assertRaises(ValueError):
                replace(SearchPolicy(), **changes)

    async def test_disabled_search_does_not_require_network_settings_or_large_budget(self):
        model = FakeModel()
        answerer = WebSearchAnswerer(model, None, None,
            replace(SearchPolicy(), enabled=False, max_prompt_chars=-1), lambda _: None, reply_char_limit=40)
        reply = await answerer.answer([{"role": "user", "content": "你好"}], text="你好")
        self.assertEqual(reply.text, model.text)


class FakeSender:
    connected = True

    def __init__(self):
        self.sent = []

    async def send_text(self, target, text):
        self.sent.append((target, text))
        return str(len(self.sent))


def incoming(kind="group", number=9, *, mention=False, identity="1", text="/search Python"):
    return IncomingMessage(ChatTarget(kind, number), identity, 7, text, mention, False, time.time())


class ConversationIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def chat(self, search=None):
        model, sender = FakeModel("回答" * 2000), FakeSender()
        search = search or FakeSearch()
        policy = BotPolicy(private_ids=frozenset({7}), group_ids=frozenset({9}), dry_run=False,
                           reply_interval=0, max_reply_chars=600)
        answerer = make_answerer(model, search, reply_char_limit=600 - len(policy.reply_prefix))
        chat = QQChatService(model, sender, policy, lambda _: None, answerer=answerer)
        chat.connection_changed(True, 10000)
        return chat, sender, model, search

    async def test_group_trigger_allowlist_history_and_source_footer(self):
        chat, sender, model, search = self.chat()
        worker = asyncio.create_task(chat.worker())
        try:
            chat.handle_message(incoming(number=99, mention=True, identity="excluded"))
            chat.handle_message(incoming(mention=False, identity="not-mentioned"))
            message = incoming(mention=True)
            chat.handle_message(message)
            chat.handle_message(message)
            await asyncio.wait_for(chat.wait_idle(), 2)
            self.assertEqual(search.queries, ["Python"])
            self.assertEqual(sender.sent[0][0], ChatTarget("group", 9))
            self.assertLessEqual(len(sender.sent[0][1]), 600)
            self.assertIn(HITS[1].url, sender.sent[0][1])
            history = chat.histories[ChatTarget("group", 9)]
            self.assertEqual(history[0]["content"], "群成员 QQ 7：/search Python")
            self.assertNotIn("网页正文节选", str(history))
            self.assertIn("网页正文节选", model.calls[0][0][-1]["content"])
        finally:
            chat.stop()
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    async def test_pause_cancels_search_before_generation_and_sending(self):
        waiting = WaitingSearch()
        chat, sender, model, _ = self.chat(waiting)
        worker = asyncio.create_task(chat.worker())
        try:
            chat.handle_message(incoming("private", 7))
            await asyncio.wait_for(waiting.started.wait(), 2)
            chat.pause()
            await asyncio.wait_for(chat.wait_idle(), 2)
            self.assertTrue(waiting.cancelled)
            self.assertEqual(model.calls, [])
            self.assertEqual(sender.sent, [])
            self.assertEqual(chat.histories, {})
        finally:
            chat.stop()
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    async def test_local_console_keeps_original_question_and_normal_chat(self):
        model, search = FakeModel(), FakeSearch()
        console = ModelConsole(model, None, "test", lambda _: None, answerer=make_answerer(model, search))
        await console.handle_line("/search Python")
        self.assertEqual(console._history[0]["content"], "/search Python")
        self.assertNotIn("网页正文节选", str(console._history))
        await console.handle_line("继续解释")
        self.assertEqual(search.queries, ["Python"])
        self.assertEqual(len(model.calls), 2)

    async def test_search_through_real_model_rpc_preserves_options_and_system_prompt(self):
        class Backend(FakeModel):
            info = ModelInfo("fake-model", 98304, 24576, False)

            async def close(self):
                pass

        backend = Backend()
        service = ModelService(backend, "AUTHORITATIVE_SYSTEM_PROMPT")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        server = ModelRPCServer(service, port=port)
        client = ModelRPCClient("127.0.0.1", port, options=GenerationOptions(True, 256), timeout=2)
        try:
            await server.start()
            answerer = make_answerer(client)
            reply = await answerer.answer([
                {"role": "system", "content": "CLIENT_SYSTEM"},
                {"role": "user", "content": "/search Python"},
            ], text="/search Python")
            messages, options = backend.calls[0]
            self.assertEqual(messages[0]["content"], "AUTHORITATIVE_SYSTEM_PROMPT")
            self.assertNotIn("CLIENT_SYSTEM", str(messages))
            self.assertIn("网页正文节选", messages[-1]["content"])
            self.assertEqual(options, GenerationOptions(True, 256))
            self.assertIn("参考来源", reply.text)
        finally:
            await client.close()
            await server.close()
            await service.close()


class ConsoleRecoveryTests(unittest.TestCase):
    def test_search_error_keeps_console_and_plain_chat_usable(self):
        class Service(FakeModel):
            async def close(self):
                pass

        class Listener:
            async def start(self):
                pass

            async def close(self):
                pass

        model, logs = Service(), []
        commands = iter(["/search Python", "你好", "/exit"])
        answerer = make_answerer(model, FakeSearch(error=SearchError("搜索服务未启动")))
        console = ModelConsole(model, Listener(), "test", logs.append, answerer=answerer)
        console.start_console(read_line=lambda _: next(commands))
        self.assertTrue(any("本轮未完成" in line for line in logs))
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(model.calls[0][0][-1]["content"], "你好")


if __name__ == "__main__":
    unittest.main()
