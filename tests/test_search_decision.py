"""自动联网判断：任务隔离、显式命令优先、取消、预算和协议兼容。"""

import asyncio
import json
import socket
import time
import unittest

from llm_app.adapters.model_rpc import ModelRPCClient, ModelRPCServer, decode_options
from llm_app.application.models import ModelService
from llm_app.application.qq_chat import BotPolicy, QQChatService
from llm_app.application.search_decision import DecisionPolicy, ModelSearchDecider, SEARCH_DECISION_SYSTEM_PROMPT
from llm_app.application.web_search import SearchPolicy, WebSearchAnswerer
from llm_app.contracts import ChatTarget, GenerationOptions, IncomingMessage, ModelError, ModelInfo, ModelReply, SearchError, SearchResult
from llm_app.presentation.model_console import ModelConsole


class Backend:
    info = ModelInfo("fake", 98304, 24576, True)

    def __init__(self, plan='{"search":true,"query":"Python 官方文档"}', answer="最终回答 [1]。"):
        self.plan, self.answer = plan, answer
        self.calls = []

    async def generate(self, messages, options=None):
        self.calls.append((messages, options))
        text = self.plan if messages[0]["content"] == SEARCH_DECISION_SYSTEM_PROMPT else self.answer
        return ModelReply(text, "", 0.01)

    async def close(self):
        pass


class Search:
    def __init__(self, *, error=False):
        self.queries = []
        self.error = error

    async def search(self, query, limit):
        self.queries.append(query)
        if self.error:
            raise SearchError("搜索服务关闭")
        return [SearchResult("Python 文档", "https://docs.python.org/3/", "语言与标准库文档。")]


def fixture(*, plan='{"search":true,"query":"Python 官方文档"}', policy=None, search=None):
    backend = Backend(plan)
    service = ModelService(backend, "CHAT_PERSONA_PROMPT")
    search = search or Search()
    answerer = WebSearchAnswerer(service, search, None,
        policy or SearchPolicy(auto_search=True, max_pages=0), lambda _: None,
        decider=ModelSearchDecider(service, DecisionPolicy()))
    return answerer, backend, service, search


def messages(text="请找一下 Python 的官方文档"):
    return [{"role": "user", "content": text}]


class AutomaticSearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_decides_to_search_and_final_answer_keeps_chat_settings(self):
        answerer, backend, _, search = fixture()
        original = messages()
        options = GenerationOptions(True, 900)
        reply = await answerer.answer(original, text=original[-1]["content"], options=options)
        self.assertEqual(search.queries, ["Python 官方文档"])
        self.assertEqual(len(backend.calls), 2)
        prompt, routing_options = backend.calls[0]
        self.assertEqual(prompt[0]["content"], SEARCH_DECISION_SYSTEM_PROMPT)
        self.assertNotIn("CHAT_PERSONA_PROMPT", str(prompt))
        self.assertEqual(routing_options, GenerationOptions(False, 192, temperature=0.0))
        self.assertEqual(backend.calls[1][0][0]["content"], "CHAT_PERSONA_PROMPT")
        self.assertEqual(backend.calls[1][1], options)
        self.assertIn("仅搜索摘要", reply.text)
        self.assertNotIn("本轮已经执行联网检索", str(original))

    async def test_model_decides_plain_answer_without_network(self):
        answerer, backend, _, search = fixture(plan='{"search":false,"query":""}')
        reply = await answerer.answer(messages("解释函数的参数"), text="解释函数的参数")
        self.assertEqual(len(backend.calls), 2)
        self.assertEqual(search.queries, [])
        self.assertEqual(reply.text, backend.answer)
        self.assertEqual(backend.calls[-1][0][-1]["content"], "解释函数的参数")

    async def test_greeting_and_private_lookup_skip_the_web_decision(self):
        for text in ("你好", "查看qq的聊天", "不要联网，帮我改写这段话", "20:00就可以",
                     "就定在晚上八点吧", "这个在前一天晚上提醒我", "好的"):
            answerer, backend, _, search = fixture(plan="invalid")
            await answerer.answer(messages(text), text=text)
            self.assertEqual(len(backend.calls), 1)
            self.assertEqual(search.queries, [])

    async def test_time_in_a_web_question_is_not_a_confirmation(self):
        answerer, _, _, search = fixture()
        text = "帮我联网查一下今晚 20:00 的天气"
        await answerer.answer(messages(text), text=text)
        self.assertEqual(len(search.queries), 1)

    async def test_manual_search_bypasses_even_an_invalid_decider(self):
        answerer, backend, _, search = fixture(plan="invalid")
        await answerer.answer(messages("/search 明确查询"), text="/search 明确查询")
        self.assertEqual(search.queries, ["明确查询"])
        self.assertEqual(len(backend.calls), 1)
        self.assertEqual(backend.calls[0][0][0]["content"], "CHAT_PERSONA_PROMPT")

    async def test_disabling_auto_retains_manual_search_and_disabling_all_is_offline(self):
        answerer, backend, _, search = fixture(policy=SearchPolicy(auto_search=False, max_pages=0))
        await answerer.answer(messages("普通问题"), text="普通问题")
        self.assertEqual(len(backend.calls), 1)
        self.assertEqual(search.queries, [])
        await answerer.answer(messages("/search Python"), text="/search Python")
        self.assertEqual(search.queries, ["Python"])
        answerer, backend, _, search = fixture(policy=SearchPolicy(enabled=False, auto_search=True))
        await answerer.answer(messages("普通问题"), text="普通问题")
        self.assertEqual(len(backend.calls), 1)
        with self.assertRaises(SearchError):
            await answerer.answer(messages("/search Python"), text="/search Python")
        self.assertEqual(search.queries, [])

    async def test_invalid_decision_and_search_failure_never_guess_a_searched_answer(self):
        answerer, backend, _, search = fixture(plan="invalid")
        with self.assertRaises(SearchError):
            await answerer.answer(messages(), text=messages()[0]["content"])
        self.assertEqual(len(backend.calls), 1)
        self.assertEqual(search.queries, [])
        answerer, backend, _, search = fixture(search=Search(error=True))
        with self.assertRaises(SearchError):
            await answerer.answer(messages(), text=messages()[0]["content"])
        self.assertEqual(len(backend.calls), 1)

    async def test_final_text_is_not_executed_as_another_search(self):
        answerer, backend, _, search = fixture()
        backend.answer = '{"search":true,"query":"do not execute"}'
        await answerer.answer(messages(), text=messages()[0]["content"])
        self.assertEqual(len(search.queries), 1)
        self.assertEqual(len(backend.calls), 2)

    async def test_decision_does_not_enter_local_history(self):
        answerer, _, service, _ = fixture(plan='{"search":false,"query":""}')
        console = ModelConsole(service, None, "test", lambda _: None, answerer=answerer)
        await console.handle_line("你好")
        self.assertEqual(len(console._history), 2)
        self.assertNotIn('"search"', str(console._history))

    async def test_server_enforces_short_non_thinking_task_and_normal_task_is_restored(self):
        _, backend, service, _ = fixture()
        await service.generate(messages(), GenerationOptions(True, 4096, "search_decision"))
        self.assertEqual(backend.calls[-1][1], GenerationOptions(False, 512, temperature=0.0))
        await service.generate(messages("普通问题"), GenerationOptions(True, 4096))
        self.assertEqual(backend.calls[-1][1], GenerationOptions(True, 4096))
        self.assertEqual(backend.calls[-1][0][0]["content"], "CHAT_PERSONA_PROMPT")

    async def test_rpc_internal_task_and_existing_request_compatibility(self):
        _, backend, service, _ = fixture(plan='{"search":false,"query":""}')
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        server = ModelRPCServer(service, port=port)
        client = ModelRPCClient("127.0.0.1", port, options=GenerationOptions(True, 1000), timeout=2)
        try:
            await server.start()
            decision = await ModelSearchDecider(client, DecisionPolicy()).decide(messages("你好"), text="你好")
            self.assertFalse(decision.search)
            self.assertEqual(backend.calls[-1][1], GenerationOptions(False, 192, temperature=0.0))
            await client.generate(messages("普通问题"))
            self.assertEqual(backend.calls[-1][1], GenerationOptions(True, 1000))
            self.assertEqual(decode_options({"thinking": False, "max_tokens": 64}), GenerationOptions(False, 64))
            with self.assertRaises(ModelError):
                decode_options({"purpose": "arbitrary_prompt"})
        finally:
            await client.close()
            await server.close()
            await service.close()


class DecisionContractTests(unittest.TestCase):
    def test_strict_json_and_query_length(self):
        decider = ModelSearchDecider(None, DecisionPolicy(max_query_chars=50))
        self.assertTrue(decider._parse('```json\n{"search":true,"query":"Python"}\n```').search)
        for output in ('{"search":"true","query":"a"}', '{"search":false,"query":"a"}',
                       '{"search":true,"query":""}', '{"search":false}',
                       '{"search":false,"query":"","command":"shell"}',
                       '{"search":false,"search":true,"query":"a"}',
                       'explanation {"search":true,"query":"a"}',
                       json.dumps({"search": True, "query": "a" * 51})):
            with self.subTest(output=output), self.assertRaises(SearchError):
                decider._parse(output)

    def test_context_is_bounded_and_system_prompt_is_not_copied(self):
        decider = ModelSearchDecider(None, DecisionPolicy(context_chars=512))
        text = "CURRENT_START" + '"材料"' * 5000 + "CURRENT_END"
        conversation = [{"role": "system", "content": "PRIVATE_SYSTEM"},
                        {"role": "user", "content": "OLD" * 2000},
                        {"role": "assistant", "content": "ANSWER" * 2000},
                        {"role": "user", "content": text}]
        data = decider._input(conversation, text)[0]["content"]
        self.assertLessEqual(len(data), 512)
        self.assertNotIn("PRIVATE_SYSTEM", data)
        current = json.loads(data)["当前提问"]
        self.assertIn("CURRENT_START", current)
        self.assertIn("CURRENT_END", current)


class CancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_or_qq_pause_cancels_decision_before_network_and_send(self):
        for use_pause in (False, True):
            with self.subTest(use_pause=use_pause):
                started, cancelled = asyncio.Event(), asyncio.Event()

                class WaitingModel:
                    async def generate(self, messages, options=None):
                        started.set()
                        try:
                            await asyncio.Future()
                        finally:
                            cancelled.set()

                class Sender:
                    connected = True

                    async def send_text(self, *args):
                        raise AssertionError("不应发送消息")

                model, search = WaitingModel(), Search()
                decider = ModelSearchDecider(model, DecisionPolicy(timeout=2 if use_pause else 0.03))
                answerer = WebSearchAnswerer(model, search, None, SearchPolicy(auto_search=True), lambda _: None, decider=decider)
                if use_pause:
                    chat = QQChatService(model, Sender(), BotPolicy(dry_run=False, reply_interval=0), lambda _: None, answerer=answerer)
                    chat.connection_changed(True, 10000)
                    worker = asyncio.create_task(chat.worker())
                    try:
                        chat.handle_message(IncomingMessage(ChatTarget("private", 7), "1", 7, "查资料", False, False, time.time()))
                        await asyncio.wait_for(started.wait(), 1)
                        chat.pause()
                        await asyncio.wait_for(chat.wait_idle(), 1)
                        self.assertEqual(chat.histories, {})
                    finally:
                        chat.stop()
                        worker.cancel()
                        await asyncio.gather(worker, return_exceptions=True)
                else:
                    with self.assertRaises(SearchError):
                        await answerer.answer(messages("查资料"), text="查资料")
                self.assertTrue(cancelled.is_set())
                self.assertEqual(search.queries, [])


if __name__ == "__main__":
    unittest.main()
