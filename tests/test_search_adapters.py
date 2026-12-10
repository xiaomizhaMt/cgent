"""HTTP 适配器回归：本机假搜索端点和受控网络替身，不依赖公网结果。"""

import asyncio
import socket
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web

from llm_app.adapters.searxng import SearXNGClient
from llm_app.adapters.web_http import PublicResolver, normalise_web_url, read_limited
from llm_app.adapters.web_pages import PublicWebReader
from llm_app.adapters.web_text import clean_text
from llm_app.contracts import SearchError


class SearXNGTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.queries = []
        self.mode = "ok"

        async def handle(request):
            self.queries.append(dict(request.query))
            if self.mode == "403":
                return web.Response(status=403, text="PRIVATE_ERROR_BODY")
            if self.mode == "invalid":
                return web.Response(text="PRIVATE_ERROR_BODY")
            if self.mode == "large":
                return web.json_response({"results": [], "padding": "a" * 20000})
            if self.mode == "slow":
                await asyncio.sleep(0.2)
            if self.mode == "empty":
                return web.json_response({"results": [], "unresponsive_engines": []})
            if self.mode == "upstream_empty":
                return web.json_response({"results": [], "unresponsive_engines": [
                    ["brave", "Too many requests"], ["google", "timeout"],
                    ["duckduckgo", "CAPTCHA"], ["custom", "PRIVATE_ERROR_BODY"],
                ]})
            if self.mode == "filtered":
                return web.json_response({"results": [
                    {"url": "http://127.0.0.1/", "title": "internal"},
                    {"url": "file:///PRIVATE_FILE", "title": "file"},
                ], "unresponsive_engines": [["google", "timeout"]]})
            if self.mode == "null_snippet":
                return web.json_response({"results": [
                    {"url": "https://example.org/", "title": "标题", "content": None},
                ]})
            return web.json_response({"results": [
                {"url": "file:///secret", "title": "bad"},
                {"url": "http://127.0.0.1/config", "title": "bad"},
                {"url": "https://example.com/a#one", "title": "<b>正确标题</b>", "content": "摘要 &amp; 内容"},
                {"url": "https://example.com/a#two", "title": "重复"},
                {"url": "https://example.org/", "title": "第二条", "content": "更多资料"},
                {"url": "https://example.net/", "title": 123},
            ], "unresponsive_engines": [["some-engine", "timeout"]]})

        app = web.Application()
        app.router.add_get("/search", handle)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"

    async def asyncTearDown(self):
        await self.runner.cleanup()

    async def test_query_encoding_result_normalisation_and_partial_engine_failure(self):
        logs = []
        hits = await SearXNGClient(self.url, log=logs.append).search("中文 & C++", 5)
        self.assertEqual(self.queries[0]["q"], "中文 & C++")
        self.assertEqual(self.queries[0]["format"], "json")
        self.assertEqual(len(hits), 2)
        self.assertEqual(hits[0].url, "https://example.com/a")
        self.assertEqual(hits[0].title, "正确标题")
        self.assertEqual(hits[0].snippet, "摘要 & 内容")
        self.assertTrue(any("some-engine（超时）" in line for line in logs))
        self.assertTrue(any("原始结果 6 条，采用 2 条" in line for line in logs))
        self.assertTrue(any("网址不可用 2" in line for line in logs))

    async def test_errors_are_bounded_and_do_not_expose_server_body(self):
        for mode in ("403", "invalid", "large", "slow"):
            self.mode = mode
            with self.subTest(mode=mode), self.assertRaises(SearchError) as raised:
                await SearXNGClient(self.url, timeout=0.05, max_bytes=1024, log=lambda _: None).search("Python", 2)
            self.assertNotIn("PRIVATE_ERROR_BODY", str(raised.exception))

    async def test_empty_upstream_failure_is_not_reported_as_bad_keywords(self):
        self.mode = "upstream_empty"
        logs = []
        with self.assertRaises(SearchError) as raised:
            await SearXNGClient(self.url, log=logs.append).search("macbook neo", 5)
        error = str(raised.exception)
        self.assertIn("brave（限流）", error)
        self.assertIn("google（超时）", error)
        self.assertIn("duckduckgo（验证码）", error)
        self.assertNotIn("换个关键词", error)
        self.assertNotIn("PRIVATE_ERROR_BODY", error + str(logs))
        self.assertTrue(any("原始结果 0 条，采用 0 条" in line for line in logs))
        self.assertFalse(any("继续使用已返回的结果" in line for line in logs))

    async def test_actual_empty_results_remain_distinct_from_upstream_failures(self):
        self.mode = "empty"
        hits = await SearXNGClient(self.url, log=lambda _: None).search("no match", 5)
        self.assertEqual(hits, [])

    async def test_all_filtered_results_report_filtering_even_with_an_upstream_error(self):
        self.mode = "filtered"
        with self.assertRaises(SearchError) as raised:
            await SearXNGClient(self.url, log=lambda _: None).search("query", 5)
        error = str(raised.exception)
        self.assertIn("返回 2 条", error)
        self.assertIn("均因网址或格式被过滤", error)
        self.assertNotIn("PRIVATE_FILE", error)

    async def test_missing_optional_snippet_does_not_drop_valid_result(self):
        self.mode = "null_snippet"
        hits = await SearXNGClient(self.url, log=lambda _: None).search("query", 5)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].snippet, "")


class FakeContent:
    def __init__(self, chunks):
        self.chunks = chunks

    async def iter_chunked(self, size):
        for chunk in self.chunks:
            yield chunk


class FakeResponse:
    def __init__(self, *, status=200, headers=None, chunks=None, mime="text/html"):
        self.status = status
        self.headers = headers or {}
        self.content = FakeContent(chunks or [])
        self.content_length = None
        self.content_type = mime
        self.charset = "utf-8"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def get(self, url, **kwargs):
        self.calls.append(url)
        return self.responses.pop(0)


class WebReaderTests(unittest.IsolatedAsyncioTestCase):
    def test_url_boundary(self):
        for url in ("file:///x", "http://localhost/", "http://127.0.0.1/", "http://10.0.0.1/",
                    "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://169.254.169.254/",
                    "http://example.com:8766/", "https://user:password@example.com/",
                    "https://example.com\\@127.0.0.1/", "http://[64:ff9b::7f00:1]/"):
            with self.subTest(url=url), self.assertRaises(SearchError):
                normalise_web_url(url)
        self.assertEqual(normalise_web_url("https://example.com/page#section"), "https://example.com/page")

    async def test_dns_private_mixed_and_numeric_hosts_are_blocked(self):
        loop = asyncio.get_running_loop()
        for host, addresses in (("public.example", ["93.184.215.14", "127.0.0.1"]),
                                ("127.1", ["127.0.0.1"]), ("2130706433", ["127.0.0.1"])):
            with self.subTest(host=host), patch.object(loop, "getaddrinfo", AsyncMock(return_value=[
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 80)) for ip in addresses
            ])):
                with self.assertRaises(SearchError):
                    await PublicResolver().resolve(host, 80)

    async def test_dns_address_is_pinned_for_one_read(self):
        loop = asyncio.get_running_loop()
        with patch.object(loop, "getaddrinfo", AsyncMock(return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", 443))
        ])) as lookup:
            resolver = PublicResolver()
            first = await resolver.resolve("example.com", 443)
            second = await resolver.resolve("example.com", 443)
            self.assertEqual(first, second)
            self.assertEqual(lookup.await_count, 1)

    async def test_response_limit_counts_streamed_bytes(self):
        with self.assertRaises(SearchError):
            await read_limited(FakeResponse(chunks=[b"a" * 800, b"b" * 800]), 1024)
        with self.assertRaises(SearchError):
            await read_limited(FakeResponse(headers={"Content-Encoding": "gzip"}), 1024)

    async def test_redirect_revalidates_target_and_never_requests_localhost(self):
        session = FakeSession([FakeResponse(status=302, headers={"Location": "http://127.0.0.1:5099/"})])
        with patch("llm_app.adapters.web_pages.aiohttp.ClientSession", return_value=session), \
                patch("llm_app.adapters.web_pages.aiohttp.TCPConnector"), \
                patch.object(PublicResolver, "resolve", AsyncMock(return_value=[])):
            with self.assertRaises(SearchError):
                await PublicWebReader().read("https://example.com/")
        self.assertEqual(session.calls, ["https://example.com/"])

    async def test_html_body_and_content_type(self):
        html = b'<html><script>secret()</script><nav>navigation</nav><p>Main article &amp; text</p></html>'
        session = FakeSession([FakeResponse(chunks=[html])])
        with patch("llm_app.adapters.web_pages.aiohttp.ClientSession", return_value=session), \
                patch("llm_app.adapters.web_pages.aiohttp.TCPConnector"), \
                patch.object(PublicResolver, "resolve", AsyncMock(return_value=[])):
            page = await PublicWebReader().read("https://example.com/")
        self.assertEqual(page.text, "Main article & text")
        self.assertEqual(clean_text("<style>a{}</style><p>中文</p>", 20, html=True), "中文")


if __name__ == "__main__":
    unittest.main()
