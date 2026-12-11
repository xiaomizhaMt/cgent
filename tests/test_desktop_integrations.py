from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from unittest.mock import patch
from llm_app.adapters.windows_desktop import Window
from aiohttp import web
import config
from llm_app.adapters.assistant_store import DesktopStore
from llm_app.adapters.file_finder import FileFinder
from llm_app.adapters.provider_vault import ProviderVault
from llm_app.adapters.provider_route import ProviderRoute
from llm_app.application.desktop import ConfirmedOutbox
from llm_app.application.desktop_intent import dispatch
from llm_app.application.file_lookup import file_query
from llm_app.application.models import ModelService
from llm_app.contracts import GenerationOptions, ModelInfo, ModelReply, ModelError
from llm_app.desktop_controller import Controller
from llm_app.presentation.desktop_host import PUBLIC, html_page


class Integrations(IsolatedAsyncioTestCase):
    def setUp(self):
        self.f = TemporaryDirectory()
        self.addCleanup(self.f.cleanup)
        self.p = Path(self.f.name)
        self.cfg = SimpleNamespace(**{k: v for k, v in vars(config).items() if k.isupper()})
        self.cfg.DRY_RUN = True

    def controller(self):
        return Controller(self.cfg, store=DesktopStore(self.p / "store"), no_qq=True)

    async def test_owner_chat_sends_verbatim_or_drafts_locally_for_qq_and_wechat(self):
        c = self.controller()
        self.addAsyncCleanup(c.stop)
        c.cfg.DRY_RUN = False
        c.session.started = True
        c.account = (12000, "ws://127.0.0.1:1")
        c.session.identity = lambda: (12000, 1)
        c.session.send = AsyncMock(return_value="测试回执")
        c.session.outbox = ConfirmedOutbox(c.session, lambda t: t.number == 42000, limit=500, dry_run=False)
        local, remote = AsyncMock(), AsyncMock()
        local.info = ModelInfo("local", 8192, 512, False)
        local.generate.side_effect = [
            ModelReply("祝你生日快乐！", "", 0), ModelReply("我会带上报告。", "", 0), ModelReply("早上好！", "", 0),
        ]
        c.session.service = ModelService(
            ProviderRoute(local, SimpleNamespace(remote=remote, allow_private=True)), "普通人设",
            reply_persona=lambda: "简洁的联络助理",
        )
        direct = await c.execute("turn", {"text": "发给 QQ 42000：明天见"})
        self.assertIn("测试回执", direct["message"])
        self.assertEqual(c.session.send.await_args.args[1], "明天见")
        local.generate.assert_not_awaited()
        await c.execute("turn", {"text": "写一条生日祝福并发给 QQ 42000"})
        self.assertEqual(c.session.send.await_count, 2)
        target, sent = c.session.send.await_args.args
        self.assertEqual((target.kind, target.number, sent), ("private", 42000, "祝你生日快乐！"))
        self.assertIn("简洁的联络助理", local.generate.await_args.args[0][0]["content"])
        c.mail.db.append("QQ", "12000", "private", "42000", "测试联系人", "42000", "test-1",
                         "开会请带上报告。", 1_700_000_000, "incoming", True)
        await c.execute("turn", {"text": "帮我回复 QQ 42000"})
        self.assertIn("开会请带上报告", local.generate.await_args.args[0][-1]["content"])
        self.assertEqual(c.session.send.await_args.args[1], "我会带上报告。")
        wx = c.tools.wechat
        wx.target, wx.window = "测试会话", Window(10, 20, "测试会话", "Weixin.exe")
        wx.send = AsyncMock(return_value="测试回执")
        await c.execute("turn", {"text": "写一句问候并发给微信「测试会话」"})
        wx.send.assert_awaited_once_with("测试会话", "早上好！")
        self.assertEqual(local.generate.await_count, 3)
        remote.generate.assert_not_awaited()
        with self.assertRaisesRegex(ValueError, "绑定"):
            await c.execute("turn", {"text": "写一句问候并发给微信「另一会话」"})
        self.assertEqual(wx.send.await_count, 1)
        self.assertIsNone(dispatch("只拟一条生日祝福，不要发给 QQ 42000"))

    async def test_restore_wechat_per_chat_without_switching_the_sending_window(self):
        c = self.controller()
        active = c.tools.wechat
        w = Window(10, 20, "当前", "Weixin.exe")
        earlier = Window(11, 20, "过去", "Weixin.exe")
        profile = c.mail.wx_profile

        def binding(window):
            return dict(profile=profile, target=window.title, pid=window.pid, hwnd=window.hwnd)

        c.settings(
            wx_binding=binding(w),
            wx_history_bindings=[binding(w), binding(earlier), binding(Window(90, 20, "已关", "Weixin.exe"))],
        )
        active.window = w
        active.target = w.title
        active.windows = AsyncMock(return_value=[w, earlier])
        active.history = AsyncMock(return_value=[("a", "当前会话样例", "incoming")])
        reader = AsyncMock()
        reader.window = earlier
        reader.target = earlier.title
        reader.generation = 1
        reader.history.return_value = [("b", "另一个会话样例", "incoming")]
        with patch("llm_app.desktop_recovery.WeChatDesktop", return_value=reader):
            await c.recovery.restore_wx(check_current=True)
            await c.recovery.restore_wx(check_current=True)
        self.assertEqual(active.window, w)
        self.assertEqual({r["target"] for r in c.mail.db.recent(c.mail.scopes())}, {"当前", "过去"})
        self.assertEqual(len(c.mail.db.recent(c.mail.scopes())), 2)
        self.assertIn("未确认", c.mail.db.cursor("微信", profile, "current", "已关")["note"])
        self.assertFalse(c.mail.wx_auto)
        reader.send.assert_not_called()

    async def test_public_provider_private_routing_credentials_and_errors(self):
        captured = []

        async def respond(request):
            body = await request.json()
            captured.append((request.headers.get("Authorization"), body))
            if body["model"] == "bad":
                return web.Response(status=401, text="must-never-log-secret")
            return web.json_response({"choices": [{"message": {"content": "API answer"}}]})

        server = web.Application()
        server.router.add_post("/v1/chat/completions", respond)
        runner = web.AppRunner(server)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}/v1"
        vault = ProviderVault(self.p)
        args = dict(active="api", base=base, model="demo", key="dummy-test-key", context=8192, limit=400)
        view = vault.configure(args)
        self.assertTrue(view["hasKey"])
        self.assertNotIn("dummy-test-key", str(view) + (self.p / "model-provider.json").read_text())
        vault = ProviderVault(self.p)
        backend = AsyncMock()
        backend.info = ModelInfo("local", 8192, 500, False)
        backend.generate.return_value = ModelReply("LOCAL", "", 0)
        route = ProviderRoute(backend, vault)
        svc = ModelService(route, "一般对话", reply_persona=lambda: "项目联络人")
        public = [dict(role="user", content="public only")]
        q = [dict(role="user", content="private fixture")]
        self.assertEqual((await svc.generate(public, GenerationOptions(max_tokens=5000))).text, "API answer")
        self.assertEqual(captured[0][0], "Bearer dummy-test-key")
        self.assertEqual(captured[0][1]["max_tokens"], 400)
        for purpose in [
            "message_reply",
            "outbound_draft",
            "message_search_decision",
            "inbox_tasks",
            "inbox_followup",
            "inbox_review",
            "desktop_pick",
            "conversation_summary",
        ]:
            self.assertEqual(
                (await svc.generate(q, GenerationOptions(max_tokens=200, purpose=purpose))).text, "LOCAL"
            )
        self.assertEqual(len(captured), 1)
        vault.configure(dict(args, key="", private=True))
        await svc.generate(q, GenerationOptions(purpose="message_reply"))
        self.assertIn("项目联络人", captured[-1][1]["messages"][0]["content"])
        await svc.generate(q, GenerationOptions(purpose="inbox_tasks"))
        self.assertEqual(len(captured), 2)
        vault.configure(dict(args, model="bad", key=""))
        with self.assertRaisesRegex(ModelError, "HTTP 401") as error:
            await svc.generate(public)
        self.assertNotIn("must-never", str(error.exception))
        self.assertFalse(vault.configure(dict(args, base=base + "/other", key=""))["hasKey"])
        self.assertIsNone(vault.configure({"active": "local", "forget": True}).get("key"))
        self.assertFalse(vault.remote)

    async def test_third_party_history_cannot_include_other_tools_messages(self):
        c = self.controller()
        c.session.started = True
        c.providers.configure(
            dict(active="api", base="http://127.0.0.1:1", model="demo", key="", context=8192, limit=400)
        )
        c.session.answerer = AsyncMock()
        c.session.answerer.answer.return_value = ModelReply("公开回复", "", 0)
        c.add("tool", "某私聊中的唯一样本")
        await c.turn("这个地名怎么读")
        await c.turn("再举一个例子")
        calls = str(c.session.answerer.answer.await_args_list)
        self.assertNotIn("唯一样本", calls)
        self.assertIn("公开回复", calls)
        await c.execute("provider_save", {"active": "local"})
        self.assertEqual(c.api_history, [])
        await c.stop()

    async def test_files_without_choosing_directory_and_send_guard(self):
        c = self.controller()
        folder = self.p / "files"
        folder.mkdir()
        p = folder / "期末报告.txt"
        p.write_text("test material", encoding="utf8")
        finder = FileFinder({"desktop": folder, "project": folder})
        c.tools.finder = finder
        found = await c.turn("帮我在桌面找期末报告文件")
        self.assertEqual(found["fileLookup"]["total"], 1)
        opened = await c.turn("读取桌面上的期末报告.txt")
        self.assertEqual(opened["openedFile"]["text"], "test material")
        self.assertEqual(file_query("我想读 README.md").read, True)
        self.assertEqual(file_query("全盘搜索天气"), None)
        self.assertEqual(file_query("在全盘找期末报告").scope, "all")
        self.assertIsNone(file_query("搜索天气"))
        (folder / "子目录").mkdir()
        (folder / "子目录" / p.name).write_text("v2", encoding="utf8")
        two = await c.turn("读取桌面上的期末报告.txt")
        self.assertNotIn("openedFile", two)
        self.assertEqual(dispatch("帮我回复 QQ 123456789").target, "123456789")
        self.assertIsNone(dispatch("不要发送给 QQ 123456789：好"))
        a, b = 12345, 12346
        c.choices = [(a, "ws://localhost:1/"), (b, "ws://localhost:2/")]
        c.account = c.choices[0]
        c.cfg.ALLOWED_PRIVATE_IDS = set()
        for acct in [a, b]:
            c.mail.db.progress("QQ", acct, "private", 67890, "小王", 1, "1", "已记录")
        candidates = await c.delivery.candidates("小王", "期末报告", "QQ")
        self.assertEqual(len(candidates["files"]), 2)
        self.assertEqual(len(candidates["people"]), 2)
        d = {"batch": candidates["batch"], "person": 0, "file": 0}
        preview = await c.delivery.preview(d)
        self.assertIn("修改于", preview["detail"])
        Path(candidates["files"][0]["path"]).write_text("modified", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "修改"):
            await c.tools.confirm(preview["plan"])
        preview = await c.delivery.preview(d)
        self.assertIn("未发送", await c.tools.confirm(preview["plan"]))
        with self.assertRaises(ValueError):
            await c.tools.confirm(preview["plan"])
        self.assertEqual(c.delivery.parse("把最终版发给小王"), ("最终版", "小王", ""))

    async def test_ui_bridge_exposes_only_intended_actions_and_preset_persists(self):
        c = self.controller()
        c.session.started = True
        await c.execute("message_preset", dict(text="简洁的课程助理"))
        self.assertEqual(self.controller().snapshot()["messageReplyPreset"], "简洁的课程助理")
        html = html_page("sample-token")
        self.assertIn("消息回复预设提示词", html)
        self.assertIn("task_detail", PUBLIC)
        self.assertNotIn("ics_save", PUBLIC)
        self.assertNotIn("__MAIL_UI__", html)
        await c.stop()
