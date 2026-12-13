"""验证增量同步、模型复用和收件快速路径的边界，使用临时数据与本机回环服务。"""

import asyncio
import json
import os
import struct
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web

from llm_app.activity import RunActivity, observer
from llm_app.adapters.gguf import list_models, read_chat_template
from llm_app.adapters.llama_cpp import LlamaCppBackend, LlamaSettings
from llm_app.adapters.llama_process import LlamaProcess
from llm_app.adapters.llama_server import (
    LocalLlamaServer,
    ServerUnsupported,
    server_command,
)
from llm_app.adapters.mail_store import MailStore
from llm_app.contracts import ModelError
from llm_app.desktop_updates import DesktopUpdates


class StateUpdates(unittest.TestCase):
    def test_idle_history_append_trim_clear_and_lagging_clients(self):
        updates = DesktopUpdates()
        rows = [{"id": i, "text": "记录" * 100} for i in range(120)]
        state = {"history": rows, "rev": 1, "status": "在线"}
        first = updates.poll(state, None, {"since": -1})
        self.assertTrue(first["full"])
        self.assertEqual(first["changes"], state)
        req = {"instance": first["instance"], "since": first["cursor"]}
        self.assertIsNone(updates.poll(state, None, req))
        # 即使总 revision 相同，也能发现异步连接、忙闲标志等变化。
        state = {**state, "status": "重连"}
        changed = updates.poll(state, None, req)
        self.assertEqual(changed["changes"], {"status": "重连"})
        new = {"id": 120, "text": "新消息"}
        state = {**state, "history": rows[1:] + [new], "rev": 2}
        addition = updates.poll(state, None, {**req, "since": changed["cursor"]})
        self.assertEqual(addition["historyDelta"]["rows"], [new])
        self.assertEqual(addition["historyDelta"]["ids"], list(range(1, 121)))
        finalized = {**new, "run": {"tokens": 3}}
        state = {**state, "history": [*state["history"][:-1], finalized]}
        later = updates.poll(state, None, req)
        self.assertEqual(later["changes"]["history"], state["history"])
        updated = updates.poll(state, None, {**req, "since": addition["cursor"]})
        self.assertEqual(updated["historyDelta"]["rows"], [finalized])
        empty = updates.poll({**state, "history": []}, None, {**req, "since": updated["cursor"]})
        self.assertEqual(empty["historyDelta"], {"ids": [], "rows": []})
        self.assertTrue(updates.poll(state, None, {**req, "instance": "different"})["full"])

    def test_stream_suffix_reset_and_completion(self):
        updates = DesktopUpdates()
        state = {"rev": 1, "history": []}
        run = RunActivity("对话")
        run.event("text", {"delta": "一🙂"})
        first = updates.poll(state, run, {"since": -1})
        req = {
            "since": first["cursor"],
            "instance": first["instance"],
            "runId": run.key,
            "runVersion": run.version,
            "runSecond": 0,
        }
        run.event("text", {"delta": "二"})
        run.event("count", {"tokens": 3})
        second = updates.poll(state, run, req)
        self.assertEqual(second["liveDelta"]["textAppend"], "二")
        self.assertNotIn("text", second["liveDelta"])
        self.assertNotIn("changes", second)
        req["runVersion"] = run.version
        run.text = ""
        run.event("model", {"name": "原模型"})
        reset = updates.poll(state, run, req)
        self.assertEqual(reset["liveDelta"]["text"], "")
        req["runVersion"] = -1
        recovered = updates.poll(state, run, req)["liveRun"]
        self.assertEqual(
            (recovered["id"], recovered["version"], recovered["text"]), (run.key, run.version, "")
        )
        self.assertIsNone(updates.poll(state, None, req)["liveRun"])


class StoreQueries(unittest.TestCase):
    def test_offline_lookup_matches_only_pending_or_new_backfill_in_selected_accounts(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = MailStore(tmp)
            scopes = [("QQ","12"), ("微信","me")]

            def message(name, stamp, channel="QQ", account="12", **kw):
                return store.append(channel, account, "private", "20", "", "", name, name, stamp,
                                    "incoming", True, **kw)

            def create_task(mid):
                row = store.source(scopes, mid)
                store.commit([row], [dict(source=mid, title=row["text"], quote=row["text"], due="", ownership="mine")])
                return store.tasks(scopes)[0]["id"]

            create_task(message("已处理", 80))
            backlog = message("上次未整理", 91)
            store.defer(backlog)
            window = store.review_window(scopes, 100, retry=True)
            self.assertEqual([r["id"] for r in store.pending(scopes)], [backlog])
            old = create_task(backlog)
            new = create_task(message("补收", 96, origin="history"))
            message("微信补收", 110, "微信", "me", sent_stamp=98, origin="history")
            message("时间未知", 111, "微信", "me", origin="history", reviewable=False)
            message("另一个账号", 99, account="other")
            create_task(message("启动后新消息", 108))
            opts = dict(incoming=True, mine=False, follow="", window=window)
            total, pending, rows = store.inbox_lookup(scopes, None, tasks=False, **opts)
            self.assertEqual((total, pending), (4, 1))
            self.assertEqual([r["preview"] for r in rows], ["时间未知", "微信补收", "补收", "上次未整理"])
            _, _, tasks = store.inbox_lookup(scopes, (90, 100), tasks=True, **opts)
            self.assertEqual([t["id"] for t in tasks], [new, old])
            store.complete(scopes, old)
            closed = store.tasks(scopes, active=False, ids={old})
            self.assertEqual([(t["id"], t["status"]) for t in closed], [(old, "done")])
            self.assertEqual(store.tasks([("QQ","other")], active=False, ids={old}), [])

    def test_template_reads_across_blocks_and_invalidates_after_replacement(self):
        def string(data):
            return struct.pack("<Q", len(data)) + data

        def model(template):
            return (
                b"GGUF"
                + struct.pack("<IQQ", 3, 0, 2)
                + string(b"tokenizer.ggml.tokens")
                + struct.pack("<IIQ", 9, 8, 9000)
                + string(b"ab") * 9000
                + string(b"tokenizer.chat_template")
                + struct.pack("<I", 8)
                + string(template)
            )

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "main.gguf"
            path.write_bytes(model(b"first"))
            self.assertEqual(read_chat_template(path), "first")
            self.assertEqual(read_chat_template(path), "first")
            other = path.with_suffix(".new")
            other.write_bytes(model(b"other"))
            os.utime(other, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns))
            os.replace(other, path)
            self.assertEqual(read_chat_template(path), "other")
            path.write_bytes(model(b"other")[:-2])
            with self.assertRaises(ValueError):
                read_chat_template(path)

    def test_recent_is_globally_limited_scoped_and_stable_on_ties(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = MailStore(tmp)
            expected = []
            with store.db() as conn:
                for i in range(321):
                    channel, account = [("QQ", "10"), ("微信", "me"), ("QQ", "other")][i % 3]
                    stamp = i % 7
                    rid = store.append(
                        channel,
                        account,
                        "private",
                        "20",
                        "",
                        "",
                        str(i),
                        "内容",
                        stamp,
                        "incoming",
                        True,
                        connection=conn,
                    )
                    if account != "other":
                        expected.append((stamp, rid))
            scopes = [("QQ", 10), ("微信", "me"), ("QQ", "10"), ("QQ", "")]
            self.assertEqual([(r["stamp"], r["id"]) for r in store.recent(scopes)], sorted(expected)[-80:])
            self.assertFalse(store.recent([("QQ", None)]))
            with self.assertRaises(RuntimeError), store.db() as conn:
                store.append(
                    "QQ",
                    10,
                    "private",
                    "20",
                    "",
                    "",
                    "rollback",
                    "回退",
                    99,
                    "incoming",
                    True,
                    connection=conn,
                )
                raise RuntimeError()
            self.assertEqual(store.recent(scopes)[-1]["id"], max(expected)[1])

    def test_catalog_prunes_mtp_and_preserves_extensionless_models_and_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "models"
            (folder / "MTP" / "skip").mkdir(parents=True)
            for file in (
                folder / "model",
                folder / "a.gguf",
                folder / "MTP/skip/unused.gguf",
                folder / "model-00002-of-00002.gguf",
                root / "default.gguf",
            ):
                file.write_bytes(b"GGUF\x03\x00\x00\x00")
            self.assertEqual(
                list_models(folder, root / "default.gguf"),
                [p.resolve() for p in (folder / "a.gguf", folder / "model", root / "default.gguf")],
            )


class ResidentModel(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.settings = LlamaSettings(self.root / "fixture.gguf", self.root, keep_alive_seconds=60)
        self.settings.model_path.touch()
        self.requests = []
        self.key = self.mode = ""
        app = web.Application()
        app.router.add_post("/completion", self.respond)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = self.runner.addresses[0][1]
        self.addAsyncCleanup(self.runner.cleanup)
        self.server = LocalLlamaServer(["local-fixture"], self.settings)
        self.reader = asyncio.StreamReader()

        async def start(args, _cwd, *, merged):
            self.assertTrue(merged)
            self.assertEqual(args[args.index("--host") + 1], "127.0.0.1")
            self.assertEqual(args[args.index("--port") + 1], "0")
            keyfile = Path(args[args.index("--api-key-file") + 1])
            self.key = keyfile.read_text().strip()
            self.assertNotIn(self.key, args)
            self.reader.feed_data(f"server is listening on http://127.0.0.1:{self.port}\n".encode())
            self.server.process.child = SimpleNamespace(stdout=self.reader, returncode=None)
            return self.server.process.child

        async def close():
            if self.server.process.child:
                self.reader.feed_eof()
                self.server.process.child = None

        self.server.process.start = AsyncMock(side_effect=start)
        self.server.process.close = AsyncMock(side_effect=close)
        self.addAsyncCleanup(self.server.close)

    async def respond(self, request):
        if request.headers.get("Authorization") != "Bearer " + self.key or not self.key:
            return web.Response(status=401)
        payload = await request.json()
        self.requests.append(payload)
        if self.mode == "failure":
            return web.Response(status=500, text="PRIVATE_DIAGNOSTIC")
        if not payload["stream"]:
            return web.json_response({"content": "一次性结果", "stop": True})
        packets = [
            {"content": "公开", "stop": False, "tokens_predicted": 1},
            {"content": "正文", "stop": False, "timings": {"predicted_n": 2, "predicted_per_second": 18.5}},
        ]
        if self.mode != "partial":
            packets.append({"content": "", "stop": True, "tokens_evaluated": 85, "tokens_predicted": 2})
        body = "".join("data: " + json.dumps(p) + "\n\n" for p in packets)
        return web.Response(text=body, content_type="text/event-stream")

    async def test_server_reuse_raw_prompt_sampling_metrics_and_no_replay(self):
        record = RunActivity("test")
        token = observer.set(record.event)
        try:
            self.assertEqual(await self.server.complete("模板\n\n", self.settings), "公开正文")
            self.assertEqual((record.text, record.tokens, record.rate), ("公开正文", 2, 18.5))
            self.assertEqual(record.view()["contextUsage"],dict(window=self.settings.context_size,input=85,output=2))
            self.mode = "partial"
            with self.assertRaisesRegex(ModelError, "中断"):
                await self.server.complete("第二次", self.settings)
        finally:
            observer.reset(token)
        self.mode = ""
        self.assertEqual(
            await self.server.complete("第三次", replace(self.settings, max_tokens=17)), "一次性结果"
        )
        self.mode = "failure"
        with self.assertRaises(ModelError) as failure:
            await self.server.complete("第四次", self.settings)
        self.assertNotIn("PRIVATE_DIAGNOSTIC", str(failure.exception))
        self.server.process.start.assert_awaited_once()
        self.assertEqual([p["prompt"] for p in self.requests], ["模板\n", "第二次", "第三次", "第四次"])
        self.assertEqual(self.requests[2]["n_predict"], 17)
        self.assertFalse(self.requests[2]["stream"])

    async def test_incompatible_server_falls_back_before_sending_only(self):
        self.assertIsNone(server_command(sys.executable))
        with patch(
            "llm_app.adapters.llama_cpp.read_chat_template", return_value="{{ messages[0].content }}"
        ):
            backend = LlamaCppBackend(replace(self.settings, executable=sys.executable))
        self.addAsyncCleanup(backend.close)
        backend.server = AsyncMock()
        backend.server.complete.side_effect = ModelError("推理中断")
        backend.cli.start = AsyncMock()
        with self.assertRaisesRegex(ModelError, "推理中断"):
            await backend.generate([{"role": "user", "content": "测试"}])
        backend.cli.start.assert_not_awaited()
        backend.server.complete.side_effect = ServerUnsupported()
        backend.cli.start.return_value = SimpleNamespace(
            returncode=0, communicate=AsyncMock(return_value=(b"ok", b""))
        )
        for _ in range(2):
            self.assertEqual((await backend.generate([{"role": "user", "content": "测试"}])).text, "ok")
        self.assertIsNone(backend.server)
        self.assertEqual(backend.cli.start.await_count, 2)

    async def test_cancel_start_or_close_active_load_reclaims_process(self):
        loading = asyncio.Event()

        async def load(*_args, **_kwargs):
            self.server.process.child = SimpleNamespace(stdout=self.reader, returncode=None)
            loading.set()
            return self.server.process.child

        self.server.process.start.side_effect = load
        with patch(
            "llm_app.adapters.llama_cpp.read_chat_template", return_value="{{ messages[0].content }}"
        ):
            backend = LlamaCppBackend(replace(self.settings, executable=sys.executable))
        backend.server = self.server
        generation = asyncio.create_task(backend.generate([{"role": "user", "content": "测试"}]))
        await asyncio.wait_for(loading.wait(), 2)
        await asyncio.wait_for(backend.close(), 2)
        self.assertTrue(generation.cancelled())
        self.assertIsNone(self.server.process.child)
        self.assertFalse(self.requests)

    async def test_unsupported_server_argument_is_detected_from_owned_process(self):
        async def unsupported(*args, **kwargs):
            self.reader.feed_data(b"error: invalid argument: --sleep-idle-seconds\n")
            self.reader.feed_eof()
            self.server.process.child = SimpleNamespace(stdout=self.reader, returncode=1)
            return self.server.process.child

        self.server.process.start.side_effect = unsupported
        with self.assertRaises(ServerUnsupported):
            await self.server.complete("不应提交", self.settings)
        self.assertEqual(self.requests, [])
        self.assertIsNone(self.server.process.child)

    async def test_cancel_during_spawn_also_closes_late_child(self):
        owner = LlamaProcess()
        began, release = asyncio.Event(), asyncio.Event()
        child = SimpleNamespace(returncode=None, communicate=AsyncMock())
        child.terminate = lambda: setattr(child, "returncode", 1)

        async def slow_spawn(*args, **kwargs):
            began.set()
            await release.wait()
            return child

        with patch("llm_app.adapters.llama_process.asyncio.create_subprocess_exec", slow_spawn):
            job = asyncio.create_task(owner.start(["fixture"], self.root))
            await asyncio.wait_for(began.wait(), 2)
            job.cancel()
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(job, 2)
        self.assertIsNotNone(child.returncode)
        self.assertIsNone(owner.child)
