"""真实控制器、临时收件库和模拟消息接口。没有外发或公网访问。"""

import asyncio
import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

import config
from llm_app.adapters.assistant_store import DesktopStore
from llm_app.application.inbox_query import inbox_query
from llm_app.contracts import ModelReply
from llm_app.desktop_controller import Controller


QUESTION = "补收cgent关闭期间的qq有没有什么代办"


class CatchUp(IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cfg = SimpleNamespace(**{k: v for k, v in vars(config).items() if k.isupper()})
        self.cfg.PROJECT_DIR = self.cfg.SNOWLUMA_DIR = self.root
        self.store = DesktopStore(self.root / "private")
        self.entries = []
        self.now = int(time.time())
        self.history_calls = 0
        self.c = self.controller()

    def controller(self):
        with patch("llm_app.desktop_controller.account_choices", return_value=[]):
            c = Controller(self.cfg, store=self.store, no_qq=True)
        self.addAsyncCleanup(c.stop)
        c.account = (23000, "")
        c.mail.refresh()
        c.recovery.reader.clock = lambda: self.now
        c.session.started = True
        c.session.answerer = SimpleNamespace(answer=AsyncMock(side_effect=AssertionError("不能走联网问答")))
        c.session.service = SimpleNamespace(generate=AsyncMock(side_effect=self.generate), close=AsyncMock())
        chat = SimpleNamespace(self_id=23000, connected=True, connection_epoch=1, replying=False, enabled=True,
                               policy=SimpleNamespace(private_ids=[42000], group_ids=[]))
        gateway = SimpleNamespace(connected=True, call_action=AsyncMock(side_effect=self.gateway),
                                  send_text=AsyncMock(side_effect=AssertionError("不可回复历史")))
        c.session.qq = SimpleNamespace(chat=chat, gateway=gateway, bridge=None, request_stop=Mock())
        return c

    def entry(self, mid, text, age=5):
        self.entries.append(dict(time=self.now-age, message_id=mid, user_id=42000,
                                 message_type="private", raw_message=text))

    async def gateway(self, name, data=None):
        if name == "get_friend_list":
            return [{"user_id":42000, "nickname":"测试会话"}]
        if name == "get_group_list":
            return []
        self.assertEqual(name, "get_friend_msg_history")
        self.history_calls += 1
        return {"messages": self.entries}

    def generate(self, messages, options):
        self.assertEqual(options.purpose, "inbox_review")
        data = json.loads(messages[-1]["content"])
        actions = []
        for row in data["messages"]:
            if row["text"].startswith("请提交"):
                actions.append(dict(source=row["id"], state="mine", title="提交报告", quote=row["text"]))
            if row["text"] == "报告已经交了":
                actions.append(dict(source=row["id"], state="done", title="提交报告", quote=row["text"],
                                    **{"for": data["tasks"][0]["id"]}))
        reply = {"seen": [row["id"] for row in data["messages"]], "actions": actions}
        return ModelReply(json.dumps(reply, ensure_ascii=False), "", 0)

    async def settle(self, c):
        async with asyncio.timeout(6):
            while c.recovery.startup_pending:
                await asyncio.sleep(0.02)

    def test_request_scope_and_negatives(self):
        for text in (QUESTION, "补查关闭期间的 QQ 待办", "帮我补差一下qq的待办", "补收 QQ 离线消息看看有没有待办"):
            q = inbox_query(text)
            self.assertTrue(q.organize and q.tasks and q.backfill)
            self.assertEqual(q.channel, "QQ")
        self.assertTrue(inbox_query(QUESTION).offline)
        self.assertIsNone(inbox_query("补差").channel)
        self.assertEqual(inbox_query("补查微信待办").channel, "微信")
        self.assertFalse(inbox_query("查看QQ待办").organize)
        for text in ("不要补查QQ待办", "怎么补收QQ消息", "如何补查待办", "帮我补查资料", "补差价", "/search QQ 补查"):
            self.assertIsNone(inbox_query(text), text)

    async def test_question_refreshes_even_after_same_login_was_checked(self):
        c = self.c
        self.entry(1, "很久以前", age=90000)
        await c.recovery.catch_up("QQ", force=True)
        self.now += 10
        self.entry(2, "请提交实验报告", age=0)
        c.mail.auto_tasks = False
        result = await c.execute("turn", {"text": QUESTION})
        self.assertEqual(self.history_calls, 2)
        self.assertIn("提交报告", result["message"])
        self.assertIn("查看事项 #", result["message"])
        self.assertNotIn("现在整理", result["message"])
        self.assertEqual(c.mail.remaining, 0)
        self.assertEqual(c.session.service.generate.await_count, 1)
        c.session.qq.gateway.send_text.assert_not_called()
        self.assertIn("补收历史消息", [s["label"] for s in c.history[-1]["run"]["steps"]])

    async def test_new_and_completed_only_once_and_no_unchanged_report_on_reopen(self):
        self.entry(1, "旧消息", age=90000)
        self.entry(2, "请提交实验报告")
        c = self.c
        c.recovery.start()
        c.mail.start()
        c.recovery.start()
        await self.settle(c)
        self.assertEqual(self.history_calls, 1)
        self.assertEqual(len(c.history), 1)
        self.assertIn("新增 · 提交报告", c.history[0]["text"])
        self.assertEqual(c.mail.remaining, 0)
        await c.stop()
        c = self.controller()
        c.recovery.start()
        c.mail.start()
        await self.settle(c)
        self.assertEqual(self.history_calls, 2)
        self.assertEqual(len(c.history), 1)
        self.assertIn("没有待办变化", c.recovery.status)
        c.session.service.generate.assert_not_awaited()
        self.assertNotIn("提交报告", (await c.execute("turn", {"text":QUESTION}))["message"])
        await c.stop()
        self.now += 10
        self.entry(3, "报告已经交了", age=0)
        c = self.controller()
        c.recovery.start()
        c.mail.start()
        await self.settle(c)
        self.assertIn("已完成 · 提交报告", c.history[-1]["text"])
        self.assertFalse(c.mail.todos)

    async def test_manual_request_joins_startup_and_overdue_job_waits(self):
        c = self.c
        self.entry(1, "请提交实验报告")
        entered, release = asyncio.Event(), asyncio.Event()
        async def blocked(name, data=None):
            if name == "get_friend_msg_history":
                entered.set()
                await release.wait()
            return await self.gateway(name, data)
        c.session.qq.gateway.call_action.side_effect = blocked
        job = await c.schedules.create("每天早上10点检查QQ待办")
        job["next"] -= 86400
        c.recovery.start()
        c.mail.start()
        c.schedules.start()
        await asyncio.wait_for(entered.wait(), 2)
        request = asyncio.create_task(c.execute("turn", {"text":QUESTION}))
        await asyncio.sleep(.05)
        self.assertFalse(request.done())
        self.assertFalse(c.schedules.data["events"])
        release.set()
        self.assertIn("提交报告", (await asyncio.wait_for(request, 3))["message"])
        await self.settle(c)
        async with asyncio.timeout(2):
            while not c.schedules.data["events"]:
                await asyncio.sleep(.01)
        self.assertIn("提交报告", c.schedules.data["events"][0]["result"])
        self.assertFalse(any(m["text"].startswith(("定时任务 ·", "启动补查 ·")) for m in c.history))
        self.assertEqual(self.history_calls, 1)
        self.assertEqual(c.session.service.generate.await_count, 1)

    async def test_channel_isolation_and_collection_off(self):
        c = self.c
        c.tools.wechat.window = SimpleNamespace()
        c.tools.wechat.target = "测试窗口"
        c.tools.wechat.history = AsyncMock(return_value=[("w1","请提交微信报告","incoming")])
        c.tools.wechat.history_times = {"w1": self.now}
        result = await c.execute("turn", {"text":"补查微信待办"})
        self.assertIn("提交报告", result["message"])
        self.assertEqual(self.history_calls, 0)
        c.mail.collect = False
        result = await c.execute("turn", {"text":"补差"})
        self.assertIn("收件已关闭", result["message"])
        self.assertEqual(self.history_calls, 0)
        c.tools.wechat.history.assert_awaited_once()

    async def test_login_after_open_triggers_first_scan_and_partial_result_stays_visible(self):
        c = self.c
        c.no_qq = False
        c.session.qq.chat.connected = False
        c.session.qq_task = asyncio.create_task(asyncio.Event().wait())
        self.entry(1, "普通消息")
        c.recovery.start()
        c.mail.start()
        await asyncio.sleep(.05)
        self.assertTrue(c.recovery.startup_pending)
        self.assertFalse(self.history_calls)
        c.session.qq.chat.connected = True
        c.session.qq_checked.set()
        await self.settle(c)
        self.assertEqual(self.history_calls, 1)
        self.assertEqual(c.session.service.generate.await_count, 1)
        self.assertIn("未核实", c.recovery.status)
        self.assertFalse(c.history)

    async def test_offline_window_includes_backlog_and_excludes_later_live_messages(self):
        c = self.c
        c.mail.auto_tasks = False
        self.entry(1, "较早", age=90000)
        db = c.mail.db
        db.append("QQ", "23000", "private", "42000", "测试", "42000", "22",
                  "请提交上次漏查的报告", self.now-30, "incoming", True)
        c.recovery.start()
        c.mail.start()
        await self.settle(c)
        self.assertIn("自动整理已关闭", c.recovery.status)
        c.session.service.generate.assert_not_awaited()
        db.append("QQ", "23000", "private", "42001", "测试", "42001", "23",
                  "打开之后的新消息", self.now+60, "incoming", True)
        answer = (await c.execute("turn", {"text":QUESTION}))["message"]
        self.assertIn("已收录 1 条消息", answer)
        self.assertIn("提交报告", answer)
        original = (await c.execute("turn", {"text":"补收关闭期间的 QQ 消息"}))["message"]
        self.assertIn("上次漏查", original)
        self.assertNotIn("打开之后", original)
        self.assertFalse(c.mail.auto_tasks)

    async def test_account_change_during_manual_check_never_reports_other_mail(self):
        c = self.c
        async def switch(*args, **kwargs):
            c.account = (55000, "")
            return ["其他账号"]
        with patch.object(c.recovery, "catch_up", side_effect=switch):
            with self.assertRaisesRegex(ValueError, "账号已切换"):
                await c.execute("turn", {"text": QUESTION})
        self.assertNotIn("其他账号", str(c.history))
        c.session.service.generate.assert_not_awaited()

    async def test_parallel_history_is_bounded_and_each_page_finishes_before_its_successor(self):
        c = self.c
        recovery = c.recovery
        qq = c.session.qq
        qq.chat.policy.private_ids = list(range(42000, 42008))
        entered, release = asyncio.Event(), asyncio.Event()
        active, calls = set(), []

        async def sync(gateway, account, peer, name, alive, *, progress):
            self.assertTrue(alive())
            self.assertNotIn(peer.number, active)
            active.add(peer.number)
            calls.append(peer.number)
            if len(active) == 3:
                entered.set()
            self.assertLessEqual(len(active), 3)
            try:
                await release.wait()
                progress.again = peer.number == 42000 and calls.count(42000) == 1
                progress.complete = not progress.again
                return 0
            finally:
                active.remove(peer.number)

        with patch.object(recovery.reader, "sync", side_effect=sync):
            task = asyncio.create_task(recovery.catch_up("QQ", force=True))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                self.assertEqual(len(calls), 3)
            finally:
                release.set()
                await asyncio.wait_for(task, 4)
        self.assertCountEqual(calls, [*qq.chat.policy.private_ids, 42000])
        self.assertFalse(active)
        self.assertFalse(recovery.qq_incomplete)
        qq.gateway.send_text.assert_not_called()

    async def test_cancel_joins_all_readers_and_late_results_cannot_commit(self):
        c = self.c
        qq = c.session.qq
        qq.chat.policy.private_ids = list(range(42000, 42007))
        active = set()
        entered = asyncio.Event()

        async def blocked(name, data=None):
            if name != "get_friend_msg_history":
                return []
            active.add(data["user_id"])
            if len(active) == 3:
                entered.set()
            try:
                await asyncio.Future()
            finally:
                active.remove(data["user_id"])

        qq.gateway.call_action.side_effect = blocked
        task = asyncio.create_task(c.recovery.catch_up("QQ", force=True))
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(active)
        self.assertIsNone(c.recovery.completed_epoch)
        self.assertFalse(c.mail.db.coverage(c.mail.scopes()))
