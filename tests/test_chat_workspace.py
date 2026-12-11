import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from websockets.asyncio.server import serve
import config
from llm_app.adapters.assistant_store import DesktopStore
from llm_app.adapters.context_meter import measure
from llm_app.adapters.desktop_qq_accounts import DesktopQQAccounts
from llm_app.adapters.file_finder import FileFinder
from llm_app.adapters.onebot import OneBotClient
from llm_app.adapters.windows_desktop import Control, Window
from llm_app.contracts import MessageConnectionError, ModelReply
from llm_app.desktop_controller import Controller
from llm_app.application.qq_chat import BotPolicy


class Workspace(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.cfg = SimpleNamespace(**{k: v for k, v in vars(config).items() if k.isupper()})
        self.cfg.PROJECT_DIR = self.root
        self.cfg.NUM_CTX = 65536
        self.cfg.NUM_PREDICT = 8192
        self.cfg.SYSTEM_PROMPT = "请用简体中文回答，输出清晰简洁。"
        self.store = DesktopStore(self.root / "state")
        self.c = self.new()
        self.addAsyncCleanup(self.c.stop)

    def new(self):
        with patch("llm_app.desktop_controller.account_choices", return_value=[]):
            c = Controller(self.cfg, no_qq=True, store=self.store)
        c.session.started = True
        c.session.service = AsyncMock()
        c.session.service.generate.return_value = ModelReply('{"notes":["讨论过项目安排。"]}', "", 0.01)
        c.session.answerer = SimpleNamespace(answer=AsyncMock(return_value=ModelReply("回答", "", 0.01)))
        c.session.editor = AsyncMock()
        c.session.editor.compose.return_value = "根据所选页面生成的摘要"
        return c

    async def test_adaptive_keeps_short_turns_then_recalls_omitted_older_correction(self):
        c = self.c
        first = c.add("user", "蓝桥项目的交付编号为 HX-4817，原计划周五。")
        corrected = c.add("user", "更正，蓝桥项目的交付改到下周一，编号不变。")
        for i in range(16):
            c.add("user", f"无关的练习第{i}轮")
            c.add("answer", "收到")
        await c.execute("turn", {"text": "说说其他事情"})
        c.session.service.generate.assert_not_called()
        self.assertIn("HX-4817", str(c.session.answerer.answer.await_args.args))
        await c.execute("memory_compact", {})
        self.assertGreater(c.journal.info()["covered"], 0)
        c2 = self.new()
        try:
            await c2.execute("turn", {"text": "蓝桥项目的交付编号和最终日期是什么？"})
            prompt = c2.session.answerer.answer.await_args.kwargs["memory"]
            for s in ("HX-4817", "下周一", f"原文 #{first}", f"原文 #{corrected}"):
                self.assertIn(s, prompt)
            ids = [r["id"] for r in c2.history[-1]["run"]["references"]]
            self.assertIn(first, ids)
            self.assertIn(corrected, ids)
            self.assertNotIn("HX-4817", str(c2.session.answerer.answer.await_args.args))
        finally:
            await c2.stop()

    async def test_durable_rules_update_forget_pause_and_never_become_tool_authority(self):
        c = self.c
        await c.execute("turn", {"text": "记住 回答风格：先给结论，再给理由"})
        await c.execute("turn", {"text": "更正记忆 回答风格：只列三点"})
        await c.execute("turn", {"text": "以后请用简体中文回答"})
        notes = c.journal.notes()
        self.assertEqual(len(notes), 2)
        await c.execute("turn", {"text": "普通提问"})
        req = c.session.answerer.answer.await_args
        self.assertIn("只列三点", req.kwargs["memory"])
        self.assertNotIn("先给结论", str(req))
        self.assertNotIn("更正记忆", str(req.args))
        await c.execute("turn", {"text": "忘记记忆 回答风格"})
        await c.execute("turn", {"text": "你的回答风格是什么？"})
        self.assertNotIn("只列三点", str(c.session.answerer.answer.await_args))
        await c.execute("memory_options", {"longEnabled": False})
        await c.execute("turn", {"text": "普通提问"})
        self.assertNotIn("主人保存", str(c.session.answerer.answer.await_args))
        with self.assertRaises(ValueError):
            await c.execute("turn", {"text": "记住 账号：密码是test-password"})
        self.assertNotIn("test-password", str(c.journal.latest()))
        await c.execute("clear", {})
        self.assertFalse(c.journal.latest())
        self.assertEqual(c.journal.notes()[0]["title"], "回答语言")
        self.assertIsNone(c.journal.notes()[0]["source_id"])

    async def test_api_history_and_private_tool_result_excluded_from_automatic_lookup(self):
        c = self.c
        c.add("tool", "蓝桥私聊秘密 abc-430", contextual=False)
        await c.execute("turn", {"text": "记住 事项：蓝桥保密事项"})
        c.providers.configure(
            dict(active="api", base="http://127.0.0.1:1", model="fixture", key="", context=8192, limit=200)
        )
        await c.execute("turn", {"text": "蓝桥远程标记 QA-6479"})
        self.assertNotIn("蓝桥保密事项", str(c.session.answerer.answer.await_args))
        self.assertFalse(c.journal.relevant("蓝桥远程标记", 100))
        await c.execute("provider_save", {"active": "local"})
        await c.execute("turn", {"text": "查看上次蓝桥的标记"})
        self.assertNotIn("QA-6479", str(c.session.answerer.answer.await_args))
        self.assertNotIn("abc-430", str(c.session.answerer.answer.await_args))

    async def test_budget_reserves_output_and_uses_tokenizer_when_available(self):
        c = self.c
        c.add("user", "alpha 标记 " * 850)
        cp = c.journal.checkpoint()
        low = await measure(c.journal, self.cfg, cp, 100, 4096, 3000, "本轮问题", 0, external=True)
        self.assertTrue(low["pressure"])
        self.assertIn("上界", low["method"])
        wide = await measure(c.journal, self.cfg, cp, 100, 262144, 2048, "问题", 0, external=True)
        self.assertFalse(wide["pressure"])
        self.assertGreater(wide["limit"], low["limit"])
        with (
            patch("llm_app.adapters.context_meter.shutil.which", return_value="fake-tokenize"),
            patch(
                "llm_app.adapters.context_meter.subprocess.run",
                return_value=SimpleNamespace(stdout=b"Total number of tokens: 50", returncode=0),
            ),
        ):
            precise = await measure(c.journal, self.cfg, cp, 100, 4096, 2048, "问题")
            self.assertFalse(precise["pressure"])
            self.assertIn("分词器", precise["method"])

    async def test_unique_files_ambiguity_folder_and_edit_are_in_chat(self):
        path = self.root / "files"
        path.mkdir()
        (path / "提纲.txt").write_text("第一份", encoding="utf8")
        self.c.tools.finder = FileFinder({"desktop": path, "project": path})
        result = await self.c.execute("turn", {"text": "读取桌面上的提纲.txt"})
        self.assertEqual(result["openedFile"]["text"], "第一份")
        self.assertNotIn("panel", result)
        (path / "旧版").mkdir()
        (path / "旧版" / "提纲.txt").write_text("旧稿", encoding="utf8")
        result = await self.c.execute("turn", {"text": "编辑桌面上的提纲.txt"})
        self.assertEqual(len(result["fileLookup"]["items"]), 2)
        self.assertNotIn("panel", result)
        chosen = await self.c.execute("turn", {"text": "编辑第2个"})
        self.assertTrue(chosen["editFile"])
        self.assertEqual(chosen["openedFile"]["path"], result["fileLookup"]["items"][1]["path"])
        folder = await self.c.execute("turn", {"text": "列出 " + str(path)})
        self.assertEqual(folder["work"]["kind"], "folder")
        self.assertEqual(folder["work"]["total"], 2)
        summary = await self.c.execute("turn", {"text": "帮我总结桌面上的提纲.txt"})
        hit = summary["fileLookup"]["items"][0]
        self.c.session.editor.compose.assert_not_called()
        result = await self.c.execute("work_file", {"key": hit["key"]})
        self.assertEqual(result["message"], self.c.session.editor.compose.return_value)
        self.assertIn(
            Path(hit["path"]).read_text(encoding="utf8"), str(self.c.session.editor.compose.await_args)
        )

    async def test_browser_choice_summary_and_preview(self):
        c = self.c
        w1, w2 = Window(3, 10, "课程 A", "chrome.exe"), Window(5, 17, "课程 B", "chrome.exe")
        other = Window(6, 31, "编辑中", "notepad.exe")
        d = AsyncMock()
        d.windows.return_value = [w1, w2, other]
        d.page.return_value = ("课程 B", "示例正文", False)
        d.controls.return_value = [Control(w2, (1, 2), "保存", "button")]
        c.tools.desktop = d
        r = await c.execute("turn", {"text": "帮我总结 Chrome 当前页面"})
        self.assertEqual(len(r["work"]["items"]), 2)
        d.page.assert_not_called()
        key = r["work"]["items"][1]["key"]
        r = await c.execute("work_choose", {"key": key})
        d.page.assert_awaited_once_with(w2)
        self.assertIn("示例正文", str(c.session.editor.compose.await_args))
        with self.assertRaises(ValueError):
            await c.execute("work_choose", {"key": key})
        r = await c.execute("work_action", {"action": "controls"})
        self.assertEqual(r["work"]["items"][0]["name"], "保存")
        p = await c.execute("act", {"index": 0, "value": ""})
        d.act.assert_not_called()
        await c.execute("confirm", {"token": p["plan"]})
        d.act.assert_awaited_once()

    async def test_named_presets_save_apply_and_remove_without_touching_others(self):
        c = self.c
        await c.execute("prompt_library", {"op": "save", "label": "我的模板", "text": "先说重点"})
        self.assertEqual(self.cfg.SYSTEM_PROMPT, "请用简体中文回答，输出清晰简洁。")
        await c.execute("system_preset", {"text": c.preset_catalog()["我的模板"]})
        self.assertEqual(
            json.loads((self.root / "config.local.json").read_text(encoding="utf8"))["SYSTEM_PROMPT"],
            "先说重点",
        )
        await c.execute("prompt_library", {"op": "delete", "label": "我的模板"})
        self.assertNotIn("我的模板", c.preset_catalog())
        self.assertEqual(self.cfg.SYSTEM_PROMPT, "先说重点")

    async def test_verified_switch_drops_old_send_authority_and_retries_bridge_failure(self):
        c = self.c
        c.account = (12345, "ws://localhost:1")
        c.auto_reply = True
        c.tools.plans["old"] = lambda: None
        c.delivery.batch = "old"
        chat = SimpleNamespace(policy=BotPolicy(expected_self_id=12345), enabled=True)
        chat.pause = lambda: setattr(chat, "enabled", False)
        rt = SimpleNamespace(chat=chat)
        conn = c._configure_qq(rt)
        conn.selected((43210, "ws://localhost:2"))
        self.assertEqual(chat.policy.expected_self_id, 43210)
        self.assertFalse(c.auto_reply or chat.enabled or c.tools.plans or c.delivery.batch)
        self.assertFalse(c.store.load("preferences", {})["auto_reply"])
        s = c.session
        s.demo = False
        first, second = asyncio.Event(), asyncio.Event()

        async def attempt(*_):
            if not first.is_set():
                first.set()
                s.qq_error = "接口未就绪"
                return
            second.set()
            await asyncio.Future()

        with patch.object(s, "_run_qq", side_effect=attempt):
            s.qq_task = asyncio.create_task(s._maintain_qq(c.account, False, True))
            await asyncio.wait_for(first.wait(), 2)
            s.qq_wake.set()
            await asyncio.wait_for(second.wait(), 2)
            await asyncio.wait_for(s._stop_qq(), 2)
            self.assertIsNone(s.qq_task)


class Connections(unittest.IsolatedAsyncioTestCase):
    async def test_detects_actual_online_account_without_sending_and_refuses_mismatch(self):
        actions = []

        async def server(sock):
            async for m in sock:
                p = json.loads(m)
                actions.append(p["action"])
                value = (
                    {"user_id": 43210} if p["action"] == "get_login_info" else {"online": True, "good": True}
                )
                await sock.send(json.dumps({"status": "ok", "retcode": 0, "echo": p["echo"], "data": value}))

        async with serve(server, "127.0.0.1", 0) as listener:
            url = f"ws://127.0.0.1:{listener.sockets[0].getsockname()[1]}"
            old = (12345, url)
            new = (43210, url)
            chosen = []
            link = DesktopQQAccounts(
                lambda: [old, new], lambda: (old, False), lambda a: OneBotClient(a[1]), chosen.append
            )
            try:
                self.assertEqual(await link.connect(), new[0])
                self.assertEqual(chosen, [new])
                self.assertTrue(link.connected)
                self.assertEqual(set(actions), {"get_login_info", "get_status"})
            finally:
                await link.close()
            pinned = DesktopQQAccounts(
                lambda: [old, new], lambda: (old, True), lambda a: OneBotClient(a[1]), chosen.append
            )
            with self.assertRaisesRegex(MessageConnectionError, "身份"):
                await pinned.connect()
            self.assertFalse(pinned.connected)

    async def test_two_accounts_or_offline_need_a_verified_choice(self):
        a, b = (10001, "ws://127.0.0.1:1"), (10002, "ws://127.0.0.1:2")
        clients = []

        def factory(v):
            c = AsyncMock()
            c.self_id = v[0]
            c.connected = True
            c.connect.return_value = v[0]
            c.call_action.return_value = {"online": True}
            clients.append(c)
            return c

        w = DesktopQQAccounts(lambda: [a, b], lambda: (None, False), factory, lambda _: None)
        with self.assertRaisesRegex(MessageConnectionError, "多个"):
            await w.connect()
        for c in clients:
            c.close.assert_awaited_once()
        w.preference = lambda: (b, False)
        self.assertTrue(await w.prime())
        count = len(clients)
        self.assertEqual(await w.connect(), b[0])
        self.assertEqual(len(clients), count)
        await w.close()
