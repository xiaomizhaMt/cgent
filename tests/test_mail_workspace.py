from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from llm_app.adapters.mail_store import MailStore
from llm_app.adapters.mail_history import QQHistory, SyncProgress
from llm_app.adapters.wechat_desktop import Bubble, WeChatDesktop, bubble_direction
from llm_app.adapters.windows_desktop import Window
from llm_app.application.inbox_review import review_batch, ReviewFormatError
from llm_app.agenda import calendar_file, appointment
from llm_app.contracts import ChatTarget, ModelReply


class InboxTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = MailStore(self.temp.name)
        self.s = [("QQ", "10000"), ("微信", "本人")]
        self.ts = datetime(2026, 12, 7, 8).timestamp()

    def add(
        self,
        text,
        *,
        target="20000",
        channel="QQ",
        account=None,
        direction="incoming",
        sender="20000",
        seq=None,
    ):
        self.ts += 1
        n = self.store.append(
            channel,
            account or ("10000" if channel == "QQ" else "本人"),
            "private",
            target,
            "小王",
            sender,
            seq or str(self.ts),
            text,
            self.ts,
            direction,
            True,
        )
        return self.store.source(self.s if not account else [(channel, account)], n)

    def task(self, row, title, quote, due=""):
        self.store.commit(
            [row], [{"source": row["id"], "title": title, "quote": quote, "due": due, "ownership": "mine"}]
        )
        return self.store.tasks(self.s)[0]["id"]

    def plan(self, row, state, tid=0, when="2026-12-11T09:00", due="", **extra):
        return {
            "source": row["id"],
            "state": state,
            "for": tid,
            "title": row["text"][:80],
            "quote": row["text"],
            "time_quote": due,
            "remind_at": when,
            **extra,
        }

    def test_restart_exact_full_source_and_other_account_isolation(self):
        text = "甲" * 26000 + "请把报告发给我。\n完整尾段"
        row = self.add(text)
        tid = self.task(row, "发报告", "请把报告发给我。")
        db = MailStore(self.temp.name)
        d = db.details(self.s, tid)
        self.assertEqual(d["events"][0]["text"], text)
        with self.assertRaises(ValueError):
            db.details([("QQ", "99999")], tid)
        db.complete(self.s, tid)
        self.assertEqual(db.details(self.s, tid)["events"][0]["remote_id"], row["remote_id"])
        self.assertEqual(db.tasks(self.s), [])
        db.clear(self.s)
        nextrow = self.add("新的独立任务")
        self.assertNotEqual(self.task(nextrow, "新事项", nextrow["text"]), tid)
        with self.assertRaises(ValueError):
            db.details(self.s, tid)

    def test_change_supersedes_deadline_and_retains_both_messages(self):
        first = self.add("请周五交操作系统报告。")
        tid = self.task(first, "交操作系统报告", first["text"], "周五")
        self.store.edit_task(self.s, tid, follow="", starts="", ends="", remind="2026-12-11T17:00")
        later = self.add("操作系统报告延期到下周一。")
        self.store.commit([later], [], [self.plan(later, "revised", tid, due="下周一")])
        d = self.store.details(self.s, tid)
        self.assertEqual(len(self.store.tasks(self.s)), 1)
        self.assertIn("下周一", d["due"])
        self.assertFalse(d["remind"])
        self.assertEqual([e["text"] for e in d["events"]], [first["text"], later["text"]])
        end = self.add("取消操作系统报告。")
        self.store.commit([end], [], [self.plan(end, "cancelled", tid, when="")])
        self.assertEqual(self.store.details(self.s, tid)["status"], "cancelled")
        self.assertEqual(len(self.store.details(self.s, tid)["events"]), 3)

    def test_manual_cancel_preserves_original_and_closes_reminders_only_for_owner(self):
        row = self.add("请带上明天的会议资料")
        tid = self.task(row, "准备会议资料", row["text"])
        self.store.edit_task(self.s, tid, follow="待我回复", starts="", ends="", remind="2020-01-01T09:00")
        self.assertIn(tid, self.store.agenda(self.s)["reminders"])
        with self.assertRaises(ValueError):
            self.store.cancel([("QQ", "99999")], tid)
        self.store.cancel(self.s, tid)
        store = MailStore(self.temp.name)
        self.assertEqual(store.tasks(self.s), [])
        self.assertEqual(store.agenda(self.s)["reminders"], [])
        self.assertEqual(store.tasks(self.s, active=False)[0]["status"], "cancelled")
        self.assertEqual(store.details(self.s, tid)["events"][0]["text"], row["text"])
        with self.assertRaises(ValueError):
            store.complete(self.s, tid)

    def test_ambiguous_changes_require_owner_and_cannot_cross_profile(self):
        ids = []
        for name in ["操作系统报告", "数据库报告"]:
            r = self.add("请周五提交" + name)
            ids.append(self.task(r, name, r["text"]))
        r = self.add("交报告延期到下周一")
        self.store.commit([r], [], [self.plan(r, "revised", due="下周一", candidates=ids)])
        self.assertEqual({x["task_id"] for x in self.store.candidates(self.s)}, set(ids))
        with self.assertRaises(ValueError):
            self.store.resolve_change([("微信", "本人")], r["id"], ids[0])
        self.store.resolve_change(self.s, r["id"], ids[0])
        self.assertEqual(len(self.store.details(self.s, ids[1])["events"]), 1)
        self.assertEqual(self.store.candidates(self.s), [])
        self.assertEqual(len(self.store.details(self.s, ids[0])["events"]), 2)

    def test_followups_resources_conflict_and_calendar(self):
        a = self.add("我晚点把实验文件发你", direction="outgoing")
        self.store.commit([a], [], [self.plan(a, "mine")])
        b = self.add("麻烦你把材料发我", direction="outgoing")
        self.store.commit([b], [], [self.plan(b, "theirs")])
        self.assertEqual({t["follow"] for t in self.store.tasks(self.s)}, {"待我回复", "等对方回复"})
        r = self.add("周四 15:00 开操作系统讨论会")
        one = self.task(r, "操作系统讨论会", r["text"], "周四 15:00")
        wx = self.add("2026-12-10 15:30 微信开会", channel="微信")
        two = self.task(wx, "微信开会", wx["text"])
        self.assertEqual(self.store.agenda(self.s)["conflicts"], [[one, two]])
        self.assertEqual(self.store.agenda([("微信", "本人")])["conflicts"], [])
        r2 = self.add("操作系统参考资料 https://example.org/report")
        self.store.commit([r2], [])
        self.assertEqual(self.store.details(self.s, one)["suggested"][0]["id"], r2["id"])
        self.store.link_source(self.s, one, r2["id"])
        p = Path(self.temp.name) / "模板.txt"
        p.write_text("sample", encoding="utf8")
        self.store.resource(self.s, one, "文件", str(p))
        d = self.store.details(self.s, one)
        self.assertEqual({r["kind"] for r in d["resources"]}, {"网页", "文件"})
        ics = calendar_file([d])
        self.assertIn(b"BEGIN:VEVENT\r\n", ics)
        self.assertIn(b"DTSTART:", ics)
        self.assertTrue(all(len(line) <= 75 for line in ics.split(b"\r\n")))
        self.assertEqual(calendar_file([dict(d, title="text\nEND:VEVENT")]).count(b"\r\nEND:VEVENT\r\n"), 1)
        self.assertIsNone(appointment("这几天开会", self.ts))

    async def test_model_evidence_validation_and_retry(self):
        r = self.add("明天交报告")
        gen = AsyncMock()
        def response(quote):
            task = dict(source=r["id"], title="交报告", quote=quote, state="mine")
            return ModelReply(json.dumps({"seen":[r["id"]], "actions":[task]}), "", 0)
        gen.generate.side_effect = [response("后台改系统"), response("交报告")]
        context = self.store.follow_context(r)
        with self.assertRaises(ReviewFormatError):
            await review_batch(gen, [r], context)
        self.assertEqual(len(self.store.pending(self.s)), 1)
        self.store.commit_review([r], await review_batch(gen, [r], context))
        self.assertEqual(self.store.tasks(self.s)[0]["quote"], "交报告")
        self.assertFalse(self.store.pending(self.s))

    def test_bad_model_result_can_retry_without_blocking_new_mail(self):
        a = self.add("待重新校验的原文")
        b = self.add("另一条独立请求")
        self.store.defer(a["id"])
        self.assertEqual([r["id"] for r in self.store.pending(self.s)], [b["id"]])
        self.assertEqual(self.store.unprocessed_count(self.s), 2)
        self.store.retry_pending(self.s)
        self.assertEqual(len(self.store.pending(self.s)), 2)

    async def test_local_model_decides_without_keywords_and_closes_from_new_source(self):
        remind = (datetime.now() + timedelta(hours=2)).isoformat(timespec="minutes")
        r = self.add("成稿由我带到会场。", direction="outgoing")
        fake = AsyncMock()

        def answer(plan):
            fake.generate.return_value = ModelReply(
                json.dumps({"seen": [plan["source"]], "actions": [plan]}, ensure_ascii=False), "", 0
            )

        answer(self.plan(r, "mine", when=remind))
        plans = await review_batch(fake, [r], self.store.follow_context(r))
        self.store.commit_review([r], plans)
        tid = self.store.tasks(self.s)[0]["id"]
        d = self.store.details(self.s, tid)
        self.assertEqual(
            (d["follow"], d["remind"], d["follow_origin"]), ("待我回复", remind, "本地模型")
        )
        self.assertIn("没有约定", d["follow_note"])
        self.assertEqual(fake.generate.await_args.args[1].purpose, "inbox_review")
        later = self.add("会场桌面上的成稿就是我带来的。", direction="outgoing")
        context = self.store.follow_context(later)
        self.assertEqual(context["tasks"][0]["id"], tid)
        self.assertEqual(context["messages"][-1]["text"], r["text"])
        answer(self.plan(later, "done", tid, when=""))
        self.store.commit_review([later], await review_batch(fake, [later], context))
        d = self.store.details(self.s, tid)
        self.assertEqual((d["status"], d["remind"]), ("done", ""))
        self.assertEqual(d["events"][-1]["text"], later["text"])

    async def test_no_semantic_fallback_wrong_id_unknown_sender_and_owner_override(self):
        r = self.add("请给我一个回复？")
        self.store.commit([r], [], [])
        self.assertEqual(self.store.tasks(self.s), [])
        first = self.add("我来交")
        p = self.plan(first, "mine")
        self.store.commit([first], [], [p])
        tid = self.store.tasks(self.s)[0]["id"]
        self.store.edit_task(self.s, tid, follow="等对方回复", starts="", ends="", remind="2026-12-15T10:00")
        later = self.add("我交了")
        self.store.commit([later], [], [self.plan(later, "done", tid)])
        d = self.store.details(self.s, tid)
        self.assertEqual((d["status"], d["remind"]), ("open", "2026-12-15T10:00"))
        other = self.add("这件事已完成", target="31000")
        context = self.store.follow_context(other)
        self.assertFalse(context["tasks"])
        fake = AsyncMock()
        for action in (self.plan(other, "done", tid, when=""),
                       self.plan(other, "review", candidates=[tid], when="")):
            fake.generate.return_value = ModelReply(
                json.dumps({"seen":[other["id"]], "actions":[action]}), "", 0
            )
            with self.assertRaises(ReviewFormatError):
                await review_batch(fake, [other], context)
        self.assertEqual(fake.generate.await_count, 2)
        unsure = self.add("材料在这里", channel="微信", direction="unknown")
        fake.generate.return_value = ModelReply(
            json.dumps({"seen":[unsure["id"]], "actions":[self.plan(unsure, "theirs")]}), "", 0
        )
        plan = await review_batch(fake, [unsure], self.store.follow_context(unsure))
        self.assertEqual((plan[0]["state"], plan[0]["remind_at"]), ("review", ""))

    async def test_backfill_restart_page_overlap_cursor_no_resend(self):
        target = ChatTarget("private", 20000)
        clock = [100000.0]
        data = [
            dict(
                message_id=i,
                time=90000 + i,
                sender={"user_id": 20000, "nickname": "小王"},
                message_type="private",
                message=[{"type": "text", "data": {"text": "消息" + str(i)}}],
            )
            for i in range(1, 11)
        ]

        class Gateway:
            def __init__(self):
                self.calls = []

            async def call_action(self, action, params):
                self.calls.append(action)
                assert action == "get_friend_msg_history"
                allowed = [
                    r for r in data if not params["message_id"] or r["message_id"] <= params["message_id"]
                ]
                return {"messages": allowed[-params["count"] :]}

        gw = Gateway()
        key = ("QQ", "10000", "private", "20000")
        self.store.progress(*key, "小王", 90002.0, "2", "上次记录")
        progress = SyncProgress(clock[0])
        await QQHistory(self.store, page=4, pages=1, clock=lambda: clock[0]).sync(
            gw, 10000, target, "小王", lambda: True, progress=progress
        )
        self.assertTrue(progress.again)
        self.assertEqual(self.store.cursor(*key)["anchor"], "2")
        self.assertIsNotNone(self.store.scan_page(key))
        db = MailStore(self.temp.name)
        reader = QQHistory(db, page=4, pages=5, clock=lambda: clock[0])
        clock[0] += 300
        progress = SyncProgress(clock[0])
        failed = AsyncMock()
        failed.call_action.side_effect = TimeoutError()
        await reader.sync(failed, 10000, target, "小王", lambda: True, progress=progress)
        self.assertFalse(progress.again)
        await reader.sync(gw, 10000, target, "小王", lambda: True, progress=progress)
        self.assertTrue(progress.again)
        self.assertEqual(db.cursor(*key)["anchor"], "10")
        self.assertIsNone(db.scan_page(key))
        self.assertIn("上次", db.cursor(*key)["note"])
        n = len(db.recent(self.s))
        await reader.sync(gw, 10000, target, "小王", lambda: True, progress=progress)
        self.assertFalse(progress.again)
        self.assertEqual(len(db.recent(self.s)), n)
        self.assertTrue(all(r["origin"] == "history" for r in db.recent(self.s)))
        self.assertEqual(set(gw.calls), {"get_friend_msg_history"})

    async def test_failed_page_checkpoint_rolls_back_the_messages_with_it(self):
        gw = AsyncMock()
        gw.call_action.return_value = {"messages":[
            dict(message_id=1, time=self.ts, user_id=20000, raw_message="暂未提交")
        ]}
        reader = QQHistory(self.store, clock=lambda: self.ts + 1)
        peer = ChatTarget("private", 20000)
        with patch.object(self.store, "finish_scan", side_effect=OSError("写入失败")):
            with self.assertRaises(OSError):
                await reader.sync(gw, 10000, peer, "小王", lambda: True)
        self.assertEqual(self.store.recent(self.s), [])
        self.assertEqual(await reader.sync(gw, 10000, peer, "小王", lambda: True), 1)

    async def test_empty_invalid_or_wrong_account_never_certify_coverage(self):
        gw = AsyncMock()
        key = ("QQ", "10000", "group", "30000")
        self.store.progress(*key, "群", 10000, "-55", "上次")
        for returned in ({}, {"messages": []}, {"messages": [dict(message_id=1, time=10010, self_id=10001)]}):
            gw.call_action.return_value = returned
            await QQHistory(self.store).sync(gw, 10000, ChatTarget("group", 30000), "群", lambda: True)
            self.assertEqual(self.store.cursor(*key)["anchor"], "-55")
            self.assertEqual(self.store.recent(self.s), [])
        gw.call_action.return_value = []
        targets, issues = await QQHistory(self.store).targets(
            gw, SimpleNamespace(private_ids={20000}, group_ids={30000})
        )
        self.assertEqual({t.number for t, _ in targets}, {20000, 30000})
        self.assertFalse(issues)

    async def test_wechat_history_and_live_direction_are_separate(self):
        wx = WeChatDesktop()
        w = Window(1, 2, "小王 - 微信", "Weixin.exe")
        old = Bubble((1,), "旧消息", "incoming")
        back = Bubble((2,), "刚翻出的旧消息", "incoming")
        new = Bubble((3,), "现在发来的", "incoming")
        with patch(
            "llm_app.adapters.wechat_desktop._inspect",
            side_effect=[[old], [back, old, new], [Bubble((5,), "另一页", "incoming")]],
        ):
            await wx.bind(w)
            results = await wx.poll_rows()
            self.assertEqual([(r[1], r[3]) for r in results], [(back.text, False), (new.text, True)])
            self.assertFalse((await wx.poll_rows())[0][3])
        self.assertEqual(bubble_direction((0, 800), [35], 800), "incoming")
        self.assertEqual(bubble_direction((0, 800), [745], 800), "outgoing")
        self.assertEqual(bubble_direction((0, 800), [], 800), "unknown")
