"""收件批处理的原文覆盖、来源隔离和截止确认。只写临时邮箱。"""

import asyncio
from datetime import datetime
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from llm_app.activity import RunActivity, observer, step
from llm_app.adapters.assistant_store import DesktopStore
from llm_app.adapters.mail_store import MailStore
from llm_app.adapters.onebot import parse_message, source_text
from llm_app.adapters.qq_navigation import open_conversation, roster_names
from llm_app.application.inbox_review import file_link_request, review_batch, ReviewFormatError
from llm_app.mail_materials import file_candidates
from llm_app.contracts import ModelReply
from llm_app.desktop_mail import MailDesk


class InboxReviewTests(IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.model = AsyncMock()
        app = SimpleNamespace(
            store=DesktopStore(self.root),
            account=(12000, ""),
            prefs={},
            closing=False,
            rev=0,
            session=SimpleNamespace(qq=None, demo=False, started=True, service=self.model),
            cfg=SimpleNamespace(NUM_PREDICT=1600),
            gate=asyncio.Lock(),
        )
        self.desk = MailDesk(app)
        self.db, self.scope = self.desk.db, self.desk.scopes()
        self.db.begin_review(self.scope, now=datetime(2026,12,11,9).timestamp())
        self.seq = 0

    def append(self, text, channel="QQ", target="42000"):
        self.seq += 1
        return self.db.append(
            channel,
            dict(self.scope)[channel],
            "private" if channel == "QQ" else "current",
            target,
            "测试会话",
            "",
            self.seq,
            text,
            datetime(2026, 12, 11, 9).timestamp() + self.seq,
            "incoming",
            True,
        )

    def rules(self, decide):
        def respond(messages, options):
            self.assertEqual(options.purpose, "inbox_review")
            data = json.loads(messages[-1]["content"])
            return ModelReply(json.dumps(decide(data), ensure_ascii=False), "", 0)

        self.model.generate.side_effect = respond

    @staticmethod
    def result(data, actions=()):
        return {"seen": [m["id"] for m in data["messages"]], "actions": list(actions)}

    async def test_wechat_batch_rolls_back_before_reply_and_retries_once(self):
        wx = SimpleNamespace(window=True, generation=1, target="测试会话", send=AsyncMock())
        self.desk.app.tools = SimpleNamespace(wechat=wx)
        self.desk.app.faults = Mock()
        self.desk.app.log = Mock()
        self.desk.app.cfg = SimpleNamespace(DRY_RUN=True, MIN_REPLY_INTERVAL=0, BOT_MAX_TOKENS=100)
        self.desk.refresh()
        await self.desk.set_wechat_auto(True)
        self.model.generate.return_value = ModelReply("仅预览", "", 0)
        batch = [("old", "旧原文", "incoming", False), ("in", "新来信", "incoming", True),
                 ("out", "已发送", "outgoing", True), ("end", "未知方向", "unknown", True)]
        key = ("微信", self.desk.wx_profile, "current", wx.target)
        with patch.object(self.db, "progress", side_effect=sqlite3.OperationalError), self.assertRaises(sqlite3.OperationalError):
            self.desk.receive_wx_batch(batch)
        self.assertFalse(self.db.recent(self.scope))
        self.assertIsNone(self.db.cursor(*key))
        self.assertTrue(self.desk._replies.empty())
        self.desk.receive_wx_batch(batch)
        self.desk.receive_wx_batch(batch)
        await asyncio.wait_for(self.desk._replies.join(), 2)
        self.assertEqual(self.desk.remaining, 3)
        self.assertEqual(self.db.cursor(*key)["anchor"], "end")
        self.model.generate.assert_awaited_once()
        self.assertIn("新来信", str(self.model.generate.await_args))
        wx.send.assert_not_called()

    async def test_joint_batch_activity_attachment_deadline_and_restart(self):
        start = self.append("请在下周五前交报告。")
        attachment = self.append("[file 课程模板.docx]")
        for _ in range(6):
            self.append("好")

        def extract(data):
            return self.result(
                data,
                [
                    dict(
                        source=start,
                        title="交报告",
                        state="mine",
                        quote="下周五前交报告",
                        deadline="2026-12-18",
                        basis="原文说下周五前提交",
                    ),
                    dict(
                        source=attachment,
                        previous=start,
                        state="link",
                        title="交报告",
                        quote="课程模板.docx",
                        files=[f"{attachment}:0"],
                    ),
                ],
            )

        self.rules(extract)
        run = RunActivity("收件")
        token = observer.set(run.event)
        try:
            await self.desk.review()
        finally:
            observer.reset(token)
        self.assertEqual(self.model.generate.await_count, 1)
        self.assertEqual(self.desk.remaining, 0)
        (step,) = run.view()["steps"]
        (record,) = step["records"]
        self.assertEqual(len(record["sources"]), 8)
        self.assertIn("关联聊天附件 · 课程模板.docx", record["output"])
        self.assertIn("无需新增", record["output"])
        (t,) = self.db.tasks(self.scope)
        self.assertEqual((t["deadline_at"], t["starts"], t["ends"], t["remind"]), ("", "", "", ""))
        details = self.db.details(self.scope, t["id"])
        self.assertEqual(details["files"], [dict(mail_id=attachment, name="课程模板.docx", kind="聊天附件")])
        proposal = details["deadline_proposal"]
        self.assertEqual(proposal["quote"], "下周五前交报告")
        with self.assertRaises(ValueError):
            self.db.decide_deadline([("QQ", "42000")], t["id"], proposal["id"], "accept")
        self.db.decide_deadline(self.scope, t["id"], proposal["id"], "accept", "2026-12-18T17:30")
        t2 = MailStore(self.root).details(self.scope, t["id"])
        self.assertEqual(t2["deadline_at"], "2026-12-18T17:30")
        self.assertIsNone(t2["deadline_proposal"])
        with self.assertRaises(ValueError):
            self.db.decide_deadline(self.scope, t["id"], proposal["id"], "accept")
        later = self.append("截止改到下周日")
        self.rules(
            lambda d: self.result(
                d,
                [
                    dict(
                        source=later,
                        **{"for": t["id"]},
                        state="revised",
                        title="交报告",
                        quote="截止改到下周日",
                        deadline="2026-12-20",
                        basis="后续消息改期",
                    )
                ],
            )
        )
        await self.desk.review()
        updated = self.db.details(self.scope, t["id"])
        self.assertEqual(updated["deadline_at"], "2026-12-18T17:30")
        self.db.decide_deadline(self.scope, t["id"], updated["deadline_proposal"]["id"], "dismiss")
        self.assertIsNone(self.db.details(self.scope, t["id"])["deadline_proposal"])
        self.assertEqual(self.db.details(self.scope, t["id"])["deadline_at"], "2026-12-18T17:30")

    async def test_review_reuses_connection_without_locking_mail_while_waiting(self):
        ids = [self.append("原文", target=str(peer)) for peer in range(41000,41003)]
        self.desk.refresh()
        seen = []

        def respond(data):
            # 独立连接应能提交新来信，且已提交的上一组不再出现在待处理列表。
            self.assertEqual([row["id"] for row in self.db.pending(self.scope) if row["id"] in ids],
                             ids[len(seen):])
            if not seen:
                self.append("整理期间收到", target="42009")
            seen.extend(row["id"] for row in data["messages"])
            return self.result(data)

        self.rules(respond)
        with (
            patch.object(self.db, "tasks", wraps=self.db.tasks) as tasks,
            patch.object(self.db, "recent", wraps=self.db.recent) as recent,
            patch.object(self.db, "follow_context", wraps=self.db.follow_context) as context,
            step("整理收件") as report,
        ):
            await self.desk.process(self.scope, dict(done=0, deferred=0), report, ids=ids)
        self.assertEqual(seen, ids)
        self.assertEqual(len({call.kwargs["connection"] for call in context.call_args_list}), 1)
        self.assertEqual(self.desk.remaining, 1)
        tasks.assert_not_called()
        recent.assert_not_called()

    async def test_malformed_batch_splits_and_preserves_only_the_failed_source(self):
        good, bad = self.append("好"), self.append("明天开会")
        self.rules(lambda d: {"seen": [m["id"] for m in d["messages"] if m["id"] != bad], "actions": []})
        await self.desk.review()
        self.assertEqual(self.model.generate.await_count, 3)
        self.assertEqual(self.db.source(self.scope, good)["processed"], 1)
        self.assertEqual(self.db.source(self.scope, bad)["processed"], 0)
        self.assertIn("延后重试 1 条", self.desk.status)
        self.rules(lambda d: self.result(d))
        await self.desk.review()
        self.assertEqual(self.desk.remaining, 0)

    async def test_files_cross_chat_and_unknown_quote_are_rejected(self):
        wx = self.append("[文件]报告.pdf", "微信", "资料室")
        qq = self.append("请提交报告")
        row = self.db.source(self.scope, qq)
        context = self.db.follow_context(row)
        self.assertFalse(context["file_sources"])
        for quote, files in [("请提交报告", [f"{wx}:0"]), ("伪造引文", [])]:
            self.rules(
                lambda d: self.result(
                    d, [dict(source=qq, state="mine", title="提交", quote=quote, files=files)]
                )
            )
            with self.assertRaises(ReviewFormatError):
                await review_batch(self.model, [row], context)
        self.db.commit([row], [dict(source=qq, title="交报告", quote="提交报告", due="", ownership="mine")])
        with self.db.db() as db, self.assertRaises(ValueError):
            self.db.attach_source_file(db, 1, dict(source=wx, name="报告.pdf", kind="聊天附件"))

    async def test_explicit_file_choice_for_legacy_task_and_scoped_model_recheck(self):
        task = self.append("归档会议材料", "微信", "项目组")
        self.db.commit(
            [self.db.source(self.scope, task)],
            [dict(source=task, title="归档材料", quote="归档", due="", ownership="mine")],
        )
        a = self.append("文件\n会议资料.pdf\n5 MB", "微信", "项目组")
        b = self.append("[文件]会议资料.pdf", "微信", "项目组")
        self.append("[文件]会议资料.pdf", "微信", "隔壁组")
        choices = await self.desk.attach_named(1, "会议资料.pdf")
        self.assertEqual({a, b}, {item["source"] for item in choices["fileChoices"]})
        selected = await self.desk.attach_named(1, "会议资料.pdf", chosen=b)
        self.assertEqual([f["mail_id"] for f in selected["files"]], [b])
        local = self.root / "会议资料.pdf"
        local.write_bytes(b"fixture")
        details = await self.desk.attach_named(1, "本地文件 " + str(local))
        self.assertEqual(Path(details["resources"][0]["location"]), local.resolve())
        self.rules(
            lambda d: self.result(
                d,
                [
                    dict(
                        source=task,
                        state="mine",
                        **{"for": 1},
                        quote="归档会议材料",
                        title="归档材料",
                        deadline="2026-12-14",
                        basis="推测需要在下周初完成",
                        files=[f"{a}:0"],
                    )
                ],
            )
        )
        details = await self.desk.check_materials(1)
        self.assertEqual(len(details["files"]), 2)
        self.assertEqual(details["deadline_at"], "")
        self.assertEqual(details["deadline_proposal"]["proposed"], "2026-12-14")

    async def test_native_qq_uses_names_only_if_unique_in_current_account(self):
        gateway = AsyncMock()
        gateway.call_action.side_effect = [[dict(user_id=42000, remark="课程组", nickname="好友测试")],
                                           [dict(group_id=98700, group_name="课程组")]]
        self.assertEqual(await roster_names(gateway,dict(kind="private",target="42000")), ["好友测试"])

    def test_protocol_and_attachment_representations(self):
        self.assertEqual(file_link_request("把《模板.docx》关联到待办 #21"), (21, "《模板.docx》"))
        self.assertEqual(file_link_request("为事项「提交报告」关联模板.docx"), ("提交报告", "模板.docx"))
        for kind, target in [("private", "42&other"), ("group", -1), ("current", 42000)]:
            with self.assertRaises(ValueError):
                open_conversation(dict(channel="QQ",kind=kind,target=target))
        card = source_text([{"type": "file", "data": {"file_name": "报告.pdf", "file_id": "id-not-local"}}])
        self.assertEqual(card, "[file 报告.pdf]")
        notice = dict(
            post_type="notice",
            notice_type="group_upload",
            self_id=12000,
            group_id=42000,
            user_id=12345,
            time=100,
            file={"name": "图纸.pdf", "id": "remote"},
        )
        uploaded = parse_message(notice, 12000)
        self.assertEqual(
            (uploaded.target.kind, uploaded.source_text, uploaded.text), ("group", "[file 图纸.pdf]", "")
        )
        self.assertEqual(uploaded.message_id, parse_message(notice, 12000).message_id)
        self.assertIsNone(parse_message(notice, 55555))
        raw = "[CQ:file,name=A&#44;B.pdf,id=opaque]"
        qq = parse_message(
            dict(
                post_type="message",
                message_type="private",
                self_id=12000,
                user_id=42000,
                message_id=1,
                message=raw,
            ),
            12000,
        )
        self.assertEqual(qq.text, "")
        files = file_candidates(
            [dict(id=1, text=qq.source_text), dict(id=2, text="请按《评分细则.docx》完成")]
        )
        self.assertEqual(files["1:0"], dict(source=1, name="A,B.pdf", kind="聊天附件"))
        self.assertEqual(files["2:0"]["kind"], "提及文件")
        typed = file_candidates([dict(id=3, text="[file 模板.docx]", file_names="[]")])
        self.assertEqual(typed["3:0"]["kind"], "提及文件")
        native = file_candidates([dict(id=3, text="[file a]b.docx]", file_names='["a]b.docx"]')])
        self.assertEqual(native["3:0"], dict(source=3, name="a]b.docx", kind="聊天附件"))

    async def test_closed_session_cannot_commit_inflight_result(self):
        mid = self.append("测试")

        def close(d):
            self.desk.app.closing = True
            return self.result(d)

        self.rules(close)
        await self.desk.review()
        self.assertEqual(self.db.source(self.scope, mid)["processed"], 0)
