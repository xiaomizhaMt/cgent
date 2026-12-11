import asyncio
import json
import time
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from websockets.asyncio.server import serve

import config
from llm_app.adapters.assistant_store import DesktopStore
from llm_app.adapters.hardware_usage import HardwareUsage, busiest_engine
from llm_app.adapters.mail_history import QQHistory
from llm_app.adapters.mail_store import FIRST_REVIEW_SECONDS, MailStore
from llm_app.adapters.onebot import OneBotClient, parse_message
from llm_app.adapters.wechat_desktop import timeline_stamp
from llm_app.application.qq_chat import QQChatService, BotPolicy
from llm_app.application.chat_sources import request_kind
from llm_app.application.models import ModelService
from llm_app.contracts import ChatTarget, IncomingMessage, ModelReply
from llm_app.desktop_controller import Controller


class LocalTools(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = SimpleNamespace(**{k: v for k, v in vars(config).items() if k.isupper()})
        self.cfg.PROJECT_DIR = self.root
        self.cfg.SNOWLUMA_DIR = self.root / "bridge"

    def controller(self):
        return Controller(self.cfg, no_qq=True, store=DesktopStore(self.root / "private"))

    async def test_group_archives_every_message_but_replies_only_to_direct_mention(self):
        gateway=AsyncMock(); gateway.connected=True; gateway.send_text.return_value="88"
        model=AsyncMock(); model.generate.return_value=ModelReply("测试群回执","",0)
        received=[]
        chat=QQChatService(model,gateway,BotPolicy(dry_run=False,reply_interval=0),on_incoming=received.append,log=lambda _:None)
        chat.connection_changed(True,12000)
        examples=["普通群消息","/ai 单独的触发词","[CQ:at,qq=all] 通知","[CQ:at,qq=11999] 你好",
                  "[CQ:at,name=测试,qq=12000] 你好",
                  [{"type":"at","data":{"qq":"12000"}},{"type":"text","data":{"text":"请回复"}}]]
        worker=asyncio.create_task(chat.worker())
        try:
            for i,body in enumerate(examples):
                e=parse_message(dict(self_id=12000,time=time.time(),user_id=45000,group_id=42000,
                                message_id=i+1,message_type="group",post_type="message",message=body),12000)
                chat.handle_message(e)
            await asyncio.wait_for(chat.wait_idle(),3)
            self.assertEqual(len(received),len(examples))
            self.assertEqual(model.generate.await_count,2)
            self.assertEqual(gateway.send_text.await_count,2)
            chat.pause()
            paused=parse_message(dict(self_id=12000,time=time.time(),user_id=45000,group_id=42000,message_id=30,
                                      message_type="group",post_type="message",message="[CQ:at,qq=12000] 收到吗"),12000)
            chat.handle_message(paused);await chat.wait_idle()
            self.assertEqual(gateway.send_text.await_count,2)
        finally:
            chat.stop();worker.cancel();await asyncio.gather(worker,return_exceptions=True)

    def test_first_day_then_incremental_through_shutdown_and_late_backfill(self):
        db = MailStore(self.root)
        scope = [("QQ", "12000")]
        day = 86400
        start = 100 * day

        def add(stamp, key):
            return db.append(
                "QQ", 12000, "private", 42000, "fixture", 42000, key, "消息", stamp, "incoming", True
            )

        old = add(start - FIRST_REVIEW_SECONDS - 1, "old")
        edge = add(start - FIRST_REVIEW_SECONDS, "edge")
        db.begin_review(scope, now=start)
        self.assertEqual(db.review_ids(scope), [edge])
        self.assertEqual(db.source(scope, old)["processed"], 2)
        db.commit([db.source(scope, edge)], [])
        db = MailStore(self.root)
        db.begin_review(scope, now=start + 30 * day)
        late = add(start - 7200, "late")
        gap = add(start + 8 * day, "gap")
        add(start - 15 * day, "outside")
        self.assertEqual(db.review_ids(scope), [late, gap])
        self.assertEqual(db.unprocessed_count(scope), 2)
        self.assertNotIn(old, [r["id"] for r in db.follow_context(db.source(scope, gap))["messages"]])

    async def test_history_window_boundaries_and_empty_retry(self):
        db = MailStore(self.root)
        scope = [("QQ", "12000")]
        t = [100 * 86400]
        peer = ChatTarget("group", 42000)
        db.begin_review(scope, now=t[0])

        def msg(mid, stamp):
            return dict(
                message_id=mid,
                time=stamp,
                message_type="group",
                group_id=42000,
                sender={"user_id": 44000},
                message="通知",
            )

        rows = [msg(1, t[0] - 86401), msg(2, t[0] - 6 * 3600)]
        gateway = AsyncMock()
        gateway.call_action.side_effect = lambda *_: {"messages": list(rows)}
        reader = QQHistory(db, clock=lambda: t[0])
        await reader.sync(gateway, 12000, peer, "测试群", lambda: True)
        self.assertEqual([r["remote_id"] for r in db.recent(scope)], ["2"])
        end = t[0]
        t[0] += 25 * 86400
        rows.clear()
        await reader.sync(gateway, 12000, peer, "测试群", lambda: True)
        self.assertEqual(db.cursor("QQ", "12000", "group", "42000")["baseline"], end)
        rows += [msg(2, end - 6 * 3600), msg(3, end + 2 * 86400), msg(4, t[0] - 86400)]
        await reader.sync(gateway, 12000, peer, "测试群", lambda: True)
        self.assertEqual([r["remote_id"] for r in db.recent(scope)], ["2", "3", "4"])
        self.assertEqual(db.cursor("QQ", "12000", "group", "42000")["baseline"], t[0])
        self.assertEqual(
            datetime.fromtimestamp(timeline_stamp("昨天 09:30", datetime(2026, 12, 11, 9))),
            datetime(2026, 12, 10, 9, 30),
        )

    def test_reset_only_todos_keeps_sources_receipts_other_accounts_and_next_id(self):
        db=MailStore(self.root)
        scope=[("QQ","12000")]
        start=100*86400
        m1=db.append("QQ",12000,"private",42000,"测试","42000",1,"旧资料",start-86401,"incoming",True,live_event=True)
        m2=db.append("QQ",12000,"private",42000,"测试","42000",2,"新材料",start-86400,"incoming",True,live_event=True)
        other=db.append("QQ",13000,"private",42000,"另一资料","42000",1,"其他账号",start,"incoming",True)
        for owner,mid in [(scope,m1),(scope,m2),([("QQ","13000")],other)]:
            row=db.source(owner,mid)
            db.commit([row],[dict(source=mid,title=row["text"],quote=row["text"],due="",ownership="mine")])
        old_ids=[t["id"] for t in db.tasks(scope)]
        result=db.reset_tasks(scope,now=start)
        self.assertEqual((result["removed"],result["pending"],result["since"]),(2,1,start-86400))
        self.assertEqual(db.review_ids(scope),[m2])
        self.assertEqual(db.source(scope,m1)["live_seen"],1)
        self.assertEqual(len(db.recent(scope)),2)
        self.assertFalse(db.tasks(scope,active=False))
        self.assertEqual(len(db.tasks([("QQ","13000")])),1)
        db.commit([db.source(scope,m2)],[dict(source=m2,title="新材料",quote="新材料",due="",ownership="mine")])
        self.assertGreater(db.tasks(scope)[0]["id"],max(old_ids))

    async def test_qq_tool_is_used_with_and_without_image_and_cannot_use_foreign_quote(self):
        c = self.controller()
        c.account = (12000, "ws://127.0.0.1:3")
        c.session.started = True
        now = time.time()
        group = "26年自然语言处理课程-本科生"
        calls = []

        class Gateway:
            connected = True

            async def call_action(self, action, params=None):
                calls.append(action)
                if action == "get_friend_list":
                    return []
                if action == "get_group_list":
                    return [dict(group_id=42000, group_name=group)]
                if action == "get_group_msg_history":
                    return {
                        "messages": [
                            dict(
                                message_id=82,
                                time=now,
                                user_id=44000,
                                group_id=42000,
                                message=[
                                    {"type": "reply", "data": {"id": "80"}},
                                    {"type": "text", "data": {"text": "周一交实验。"}},
                                ],
                            ),
                            dict(
                                message_id=89, time=now, user_id=44444, group_id=42001, message="不属于这个群"
                            ),
                        ]
                    }
                if action == "get_msg":
                    return dict(
                        message_id=80,
                        time=now - 1,
                        user_id=44000,
                        group_id=42000,
                        message="周一到教学楼 302 上课",
                    )
                raise AssertionError(action)

        c.session.qq = SimpleNamespace(
            gateway=Gateway(),
            chat=SimpleNamespace(
                self_id=12000, connected=True, policy=BotPolicy(group_ids=frozenset({42000}))
            ),
        )

        class Engine:
            async def generate(self, messages, options):
                self.last = options.purpose
                payload = json.loads(messages[-1]["content"])
                rows = payload["messages"]
                assert all("不属于这个群" not in r["text"] for r in rows)
                row = next(r for r in rows if "302" in r["text"])
                return ModelReply(
                    json.dumps(
                        dict(
                            answer="原通知给出的教室是 302。",
                            facts=[dict(source=row["id"], quote="教学楼 302")],
                        )
                    ),
                    "",
                    0,
                )

        c.session.service = Engine()
        c.session.answerer = AsyncMock()
        c.tools.vision.read_text = AsyncMock(return_value=group)
        c.tools.vision.describe = AsyncMock(side_effect=AssertionError("不应单独回答截图"))
        c.tools.images = [SimpleNamespace(key="photo", name="测试图片", preview="thumbnail")]
        result = await c.turn("图中这两条待办合为一条，去聊天中查看周一具体要交什么，在哪个教室")
        self.assertIn("302", result["message"])
        self.assertIn("查看消息 #", result["message"])
        self.assertTrue(result["imagesConsumed"])
        self.assertFalse(c.tools.images)
        self.assertEqual(c.session.service.last, "inbox_answer")
        self.assertIn("get_msg", calls)
        answer = await c.turn("查看qq的聊天")
        self.assertIn("QQ 实时查询", answer["message"])
        self.assertEqual(calls.count("get_group_msg_history"), 2)
        c.session.answerer.answer.assert_not_called()
        self.assertEqual(request_kind("你自己不是可以查看到qq的聊天吗"), "capability")

    async def test_live_greeting_after_simultaneous_history_is_sent_once(self):
        c = self.controller()
        c.account = (12000, "")
        gateway = AsyncMock()
        gateway.connected = True
        gateway.send_text.return_value = "123"
        model = AsyncMock()
        model.generate.return_value = ModelReply("模拟回复", "", 0)
        chat = QQChatService(
            model,
            gateway,
            BotPolicy(initially_enabled=False, dry_run=False, reply_interval=0),
            log=lambda _: None,
            on_incoming=c.received,
        )
        c.session.qq = SimpleNamespace(chat=chat, gateway=gateway)
        chat.connection_changed(True, 12000)
        epoch = chat.connection_epoch
        async with c.gate:
            self.assertTrue(await c.execute("auto_reply", {"enabled": True, "account": "12000"}))
        self.assertEqual(chat.connection_epoch, epoch)
        target = ChatTarget("private", 42000)
        stamp = time.time()
        c.mail.db.append(
            "QQ",
            12000,
            "private",
            42000,
            "测试人",
            42000,
            "31",
            "你好",
            stamp,
            "incoming",
            True,
            origin="history",
        )
        e = IncomingMessage(target, "31", 42000, "你好", False, False, stamp)
        worker = asyncio.create_task(chat.worker())
        try:
            chat.handle_message(e)
            chat.handle_message(e)
            await asyncio.wait_for(chat.wait_idle(), 2)
            gateway.send_text.assert_awaited_once_with(target, "[AI] 模拟回复")
            self.assertIn("发送回执 123", chat.reply_activity)
        finally:
            chat.stop()
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    async def test_real_onebot_transport_read_and_reply_only_to_loopback_receiver(self):
        calls = []
        peer = asyncio.get_running_loop().create_future()
        event = dict(
            time=time.time(),
            self_id=12000,
            post_type="message",
            message_type="private",
            user_id=42000,
            sender={"user_id": 42000},
            message_id=55,
            message="你好",
        )

        async def onebot(socket):
            peer.set_result(socket)
            async for raw in socket:
                req = json.loads(raw)
                action = req["action"]
                calls.append((action, req.get("params", {})))
                data = {
                    "get_login_info": {"user_id": 12000},
                    "get_friend_list": [{"user_id": 42000, "nickname": "测试人"}],
                    "get_group_list": [],
                    "get_recent_contact": [{"chat_type": 1, "peer_uin": "42000"}],
                    "get_friend_msg_history": {"messages": [event]},
                    "send_private_msg": {"message_id": 99},
                }[action]
                await socket.send(
                    json.dumps({"status": "ok", "retcode": 0, "data": data, "echo": req["echo"]})
                )

        async with serve(onebot, "127.0.0.1", 0) as server:
            gateway = OneBotClient(f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}", timeout=4)
            c = self.controller()
            c.account = (12000, "")
            c.session.started = True
            model = AsyncMock()
            model.generate.return_value = ModelReply("本机测试回复", "", 0)
            chat = QQChatService(
                model,
                gateway,
                BotPolicy(dry_run=False, reply_interval=0, reply_prefix=""),
                on_incoming=c.received,
                log=lambda _: None,
            )
            try:
                chat.connection_changed(True, await gateway.connect())
                c.session.qq = SimpleNamespace(chat=chat, gateway=gateway)
                answer = await c.turn("查看qq的聊天")
                self.assertIn("QQ 实时查询", answer["message"])
                self.assertIn("你好", answer["message"])
                worker = asyncio.create_task(chat.worker())
                try:
                    await (await peer).send(json.dumps(event))
                    chat.handle_message(await asyncio.wait_for(gateway.next_message(), 3))
                    await asyncio.wait_for(chat.wait_idle(), 3)
                finally:
                    chat.stop()
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)
                sent = [params for action, params in calls if action == "send_private_msg"]
                self.assertEqual(len(sent), 1)
                self.assertEqual(str(sent[0]["user_id"]), "42000")
                self.assertIn("99", chat.reply_activity)
            finally:
                await gateway.close()

    async def test_wechat_first_dates_and_later_anchor(self):
        c = self.controller()
        wx = c.tools.wechat
        wx.window = SimpleNamespace()
        wx.target = "测试窗口"
        wx.generation = 1
        floor = c.mail.db.review_floor("微信", c.mail.wx_profile)
        wx.history_times = {"old": floor - 1, "recent": floor + 3600}
        wx.history = AsyncMock(
            return_value=[
                ("old", "旧资料", "incoming"),
                ("recent", "周内资料", "incoming"),
                ("unknown", "没有日期", "incoming"),
            ]
        )
        await c.recovery.wx_history()
        self.assertEqual([r["text"] for r in c.mail.db.pending(c.mail.scopes())], ["周内资料"])
        wx.history.return_value = [("unknown", "没有日期", "incoming"), ("later", "上次之后", "incoming")]
        await c.recovery.wx_history()
        self.assertEqual([r["text"] for r in c.mail.db.pending(c.mail.scopes())], ["周内资料", "上次之后"])
        self.assertEqual(c.mail.db.cursor("微信", c.mail.wx_profile, "current", wx.target)["anchor"], "later")

    async def test_metric_preferences_survive_restart_and_disable_work_while_busy(self):
        c = self.controller()
        c.hardware = Mock()
        c.hardware.read.return_value = {"gpu": 75}
        async with c.gate:
            await c.execute("hardware_options", {"key": "cpu", "value": False})
            self.assertEqual(await c.execute("hardware_sample", {}), {"gpu": 75})
            c.hardware.read.assert_called_once_with(["vram", "memory", "gpu"])
            await c.execute("hardware_options", {"key": "enabled", "value": False})
            self.assertEqual(await c.execute("hardware_sample", {}), {})
        self.assertFalse(self.controller().snapshot()["headerResources"]["enabled"])
        self.assertFalse(self.controller().snapshot()["headerResources"]["cpu"])
        c.hardware.close.assert_called_once()
        luid = "luid_0x00000000_0x000090ab"

        def engine(pid, n):
            return f"pid_{pid}_{luid}_phys_0_eng_{n}_engtype_3D"

        self.assertEqual(
            busiest_engine([(engine(3, 1), 13), (engine(4, 1), 51), (engine(5, 2), 60)], luid), 64
        )
        self.assertIsNone(busiest_engine([], luid))
        h = HardwareUsage()
        with patch("llm_app.adapters.hardware_usage._GpuCounters") as counters:
            counters.return_value.read.return_value = {"gpu": 33}
            with patch("llm_app.adapters.hardware_usage.sys.platform", "win32"):
                self.assertEqual(h.read(["gpu"]), h.read(["gpu"]))
            counters.return_value.read.assert_called_once()
        h.close()

    async def test_visual_slot_waits_for_inference_and_releases_only_owned_weights(self):
        entered, release = asyncio.Event(), asyncio.Event()

        class Backend:
            async def release_weights(self):
                entered.set()

        svc = ModelService(Backend(), "测试")

        async def owner():
            async with svc.vision_slot():
                await release.wait()

        async with svc._lock:
            work = asyncio.create_task(owner())
            await asyncio.sleep(0)
            self.assertFalse(entered.is_set())
        await asyncio.wait_for(entered.wait(), 1)
        self.assertTrue(svc._lock.locked())
        release.set()
        await work
