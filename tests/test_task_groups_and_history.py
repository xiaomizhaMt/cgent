"""验证多条原文对应同一事项、同群追问及上下文计量，数据仅写入临时目录。"""

import json
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

import config
from llm_app.activity import RunActivity, observer
from llm_app.adapters.assistant_store import DesktopStore
from llm_app.adapters.mail_history import HistoryPage, QQHistory
from llm_app.adapters.mail_store import MailStore
from llm_app.application.chat_sources import answer_from_sources, request_kind
from llm_app.application.inbox_review import review_batch
from llm_app.application.qq_chat import BotPolicy
from llm_app.application.task_grouping import group_tasks
from llm_app.contracts import ChatTarget, ModelError, ModelReply
from llm_app.desktop_controller import Controller


class TasksAndHistory(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        cfg = SimpleNamespace(**{k: v for k, v in vars(config).items() if k.isupper()})
        cfg.PROJECT_DIR = cfg.SNOWLUMA_DIR = self.root
        self.c = Controller(cfg, no_qq=True, store=DesktopStore(self.root / "private"))
        self.c.account = (12000, "")
        self.c.session.started = True
        self.mail = self.c.mail
        self.scopes = self.mail.scopes()
        self.db = self.mail.db
        self.t = datetime(2026, 12, 11, 7).timestamp()
        self.db.begin_review(self.scopes, now=self.t)

    def source(self, mid, body, target=42000):
        return self.db.append(
            "QQ",
            "12000",
            "group",
            str(target),
            "测试课程",
            44000,
            str(mid),
            body,
            self.t + mid,
            "incoming",
            False,
        )

    def task(self, mid, body):
        source = self.source(mid, body)
        self.db.commit(
            [self.db.source(self.scopes, source)],
            [dict(source=source, title=body, quote=body, due="", ownership="uncertain")],
        )
        return source, self.db.tasks(self.scopes)[0]["id"]

    async def test_existing_items_consolidate_with_no_new_mail_and_survive_restart(self):
        s1, a = self.task(1, "周五提交纸质作业")
        s2, b = self.task(2, "打印时首页请写学号")
        _, other = self.task(3, "没检查过的同学另外去实验室检查")
        self.db.edit_task(self.scopes, a, follow="待我回复", starts="", ends="", remind="2026-12-18T09:00")
        with self.db.db() as db:
            self.db.propose_deadline(db, b, s2, "2026-12-18", "来源要求", "首页请写学号")
        self.db.resource(self.scopes, b, "网页", "https://example.org/course")
        self.c.session.service = AsyncMock()
        assigned = {
            str(a): None,
            str(b): dict(same_as=a, title="提交纸质作业", quote="首页请写学号", anchor_quote="提交纸质作业"),
            str(other): None,
        }

        def decide(messages, options):
            obj = (
                {"assignments": assigned}
                if options.purpose == "inbox_group"
                else {
                    "decision": dict(
                        kind="补充",
                        prior_key="P1",
                        current_key="N1",
                        from_key="",
                        title="提交纸质作业",
                        when="",
                        keep=[],
                    )
                }
            )
            return ModelReply(json.dumps(obj, ensure_ascii=False), "", 0)

        self.c.session.service.generate.side_effect = decide
        report = await self.mail.review()
        self.assertEqual(self.c.session.service.generate.await_args.args[1].purpose, "inbox_group_verify")
        self.assertEqual(len(report["tasks"]), 2)
        await self.mail.review()
        self.assertEqual(self.c.session.service.generate.await_count, 2)
        store = MailStore(self.root / "private")
        row = store.details(self.scopes, b)
        self.assertEqual((row["id"], row["title"], row["remind"]), (a, "提交纸质作业", "2026-12-18T09:00"))
        self.assertEqual({e["id"] for e in row["events"]}, {s1, s2})
        self.assertEqual(row["resources"][0]["location"], "https://example.org/course")
        store.decide_deadline(self.scopes, b, row["deadline_proposal"]["id"], "accept")
        self.assertEqual(store.details(self.scopes, a)["deadline_at"], "2026-12-18")
        _, _, found = store.inbox_lookup(self.scopes, None, tasks=True, incoming=True, mine=False, follow="")
        self.assertEqual({r["id"] for r in found}, {a, other})
        self.assertEqual(len(store.tasks(self.scopes, active=False)), 2)
        with self.assertRaises(ValueError):
            store.details([("QQ", "99999")], b)
        store.complete(self.scopes, b)
        self.assertEqual([r["id"] for r in store.tasks(self.scopes)], [other])
        self.assertEqual(store.source(self.scopes, s2)["text"], "打印时首页请写学号")

    async def test_invalid_cross_scope_and_changed_state_never_merge(self):
        s1, a = self.task(1, "提交报告")
        s2, b = self.task(2, "注明姓名")
        ((key, items, digest),) = self.db.ungrouped_batches(self.scopes)
        model = AsyncMock()
        model.generate.return_value = ModelReply(
            json.dumps(
                {
                    "assignments": {
                        str(a): None,
                        str(b): dict(same_as=a, title="报告", quote="不存在", anchor_quote="报告"),
                    }
                }
            ),
            "",
            0,
        )
        with self.assertRaises(ModelError):
            await group_tasks(model, items)
        with self.assertRaises(ValueError):
            self.db.group_if_current(key, digest, [dict(title="非法合并", members=[a, 99])])
        self.db.edit_task(self.scopes, b, follow="", starts="", ends="", remind="2026-12-20T09:00")
        self.assertIsNone(self.db.group_if_current(key, digest, [dict(title="报告", members=[a, b])]))
        for tid, mid, date, quote in [(a, s1, "2026-12-18", "提交报告"), (b, s2, "2026-12-20", "注明姓名")]:
            with self.db.db() as db:
                self.db.propose_deadline(db, tid, mid, date, "已核对", quote)
            self.db.decide_deadline(
                self.scopes, tid, self.db.details(self.scopes, tid)["deadline_proposal"]["id"], "accept"
            )
        ((key, items, digest),) = self.db.ungrouped_batches(self.scopes)
        self.assertEqual(self.db.group_if_current(key, digest, [dict(title="报告", members=[a, b])]), 0)
        self.assertEqual(len(self.db.tasks(self.scopes)), 2)

    async def test_same_batch_and_later_supplements_retain_all_sources(self):
        first = self.source(1, "请交报告")
        second = self.source(2, "封面要写姓名")
        rows = self.db.pending(self.scopes)
        engine = AsyncMock()
        engine.generate.return_value = ModelReply(
            json.dumps(
                dict(
                    seen=[first, second],
                    actions=[
                        dict(source=first, state="mine", title="交报告", quote="交报告"),
                        dict(
                            source=second,
                            state="supplement",
                            previous=first,
                            title="交含署名封面的报告",
                            quote="封面要写姓名",
                        ),
                    ],
                )
            ),
            "",
            0,
        )
        self.db.commit_review(rows, await review_batch(engine, rows, self.db.follow_context(rows[0])))
        (task,) = self.db.tasks(self.scopes)
        self.db.edit_task(self.scopes, task["id"], follow="待我回复", starts="", ends="", remind="")
        third = self.source(3, "电子版也交一份")
        row = self.db.source(self.scopes, third)
        engine.generate.return_value = ModelReply(
            json.dumps(
                dict(
                    seen=[third],
                    actions=[
                        dict(
                            source=third,
                            state="supplement",
                            **{"for": task["id"]},
                            title="提交署名报告及电子版",
                            quote="电子版也交一份",
                        )
                    ],
                )
            ),
            "",
            0,
        )
        self.db.commit_review([row], await review_batch(engine, [row], self.db.follow_context(row)))
        self.assertEqual(self.db.tasks(self.scopes)[0]["source_count"], 3)
        self.assertEqual(
            {e["id"] for e in self.db.details(self.scopes, task["id"])["events"]}, {first, second, third}
        )

    async def test_earlier_query_pins_group_and_cursor_after_reopen(self):
        self.source(1, "先前的课程通知")
        latest = self.source(2, "周一上午九点上课")
        chat = dict(channel="QQ", account="12000", kind="group", target="42000", name="测试课程")
        ref = dict(
            chat=chat,
            question="周一在哪里上课",
            before=[self.t + 2, latest],
            cursor="2",
            cursor_time=self.t + 2,
        )
        self.c.history = [dict(id=1, kind="answer", text="原文", run={"research": ref})]
        gateway = AsyncMock()
        gateway.connected = True
        gateway.call_action.return_value = {"messages": []}
        self.c.session.qq = SimpleNamespace(
            gateway=gateway, chat=SimpleNamespace(self_id=12000, connected=True, policy=BotPolicy())
        )
        self.c.session.service = AsyncMock()
        question = "在哪个实验室，查看同群聊更早的聊天记录"
        self.assertEqual(request_kind(question), "facts")
        trace = RunActivity("查证")
        token = observer.set(trace.event)
        try:
            reply = await self.mail.research(question)
        finally:
            observer.reset(token)
        self.assertIn("测试课程", reply)
        self.assertIn("周一", reply)
        action, params = gateway.call_action.await_args.args
        self.assertEqual(
            (action, params["group_id"], params["message_id"]), ("get_group_msg_history", 42000, 2)
        )
        gateway.call_action.assert_awaited_once()
        self.assertEqual(trace.view()["steps"][-1]["status"], "empty")
        self.assertEqual(self.mail.last_research["cursor"], "2")
        self.assertLess(self.mail.last_research["before"][0], ref["before"][0])
        self.c.account = (99999, "")
        self.c.session.qq = None
        self.assertIsNone(self.mail.previous_research(self.mail.scopes()))

    async def test_friday_room_cannot_become_monday_room(self):
        rows = [
            dict(id=1, remote_id="1", stamp=self.t, text="本周五上午九点到616实验室！下周一不用到实验室！"),
            dict(id=2, remote_id="2", stamp=self.t + 1, text="今天改到下周一上午九点，大家互相通知。"),
        ]
        answer = await answer_from_sources(AsyncMock(), "下周一在哪个实验室", rows, "")
        self.assertIn("不能确认周一", answer)
        self.assertIn("本周五上午九点到616实验室", answer)

    async def test_small_qq_history_pages_preserve_progress_on_timeout(self):
        gateway = AsyncMock()
        requests = []

        async def fetch(action, params):
            self.assertEqual(action, "get_group_msg_history")
            requests.append((params["message_id"], params["count"]))
            if len(requests) == 3:
                raise TimeoutError()
            return {"messages": [dict(message_id=n, time=self.t+n, user_id=44000, group_id=42000,
                                      raw_message=f"消息 {n}")
                                 for n in range(params["message_id"]-params["count"]+1, params["message_id"]+1)]}

        gateway.call_action.side_effect = fetch
        progress = HistoryPage()
        rows = await QQHistory(self.db).read_conversation(
            gateway, 12000, ChatTarget("group", 42000), "课程群", lambda: True,
            before="50", before_time=self.t+50, retain=False, progress=progress,
        )
        self.assertEqual(requests, [(50, 8), (43, 8), (36, 8)])
        self.assertEqual({int(r["remote_id"]) for r in rows}, set(range(36, 50)))
        self.assertEqual((progress.cursor, progress.oldest_time, progress.partial), ("36", self.t+36, True))

    async def test_context_window_estimate_and_actual_reading_are_separate(self):
        self.c.session.external_context = (32768, 4096)
        self.c.add("user", "第一个问题", contextual=True)
        local = await self.c.execute("context_preview", {})
        self.assertEqual((local["window"], local["output"]), (32768, 4096))
        self.assertGreaterEqual(local["base"], len("第一个问题".encode()))
        vision = await self.c.execute("context_preview", {"vision": True})
        self.assertEqual(vision["window"], 8192)
        self.assertTrue(vision["vision"])
        trace = RunActivity("计量")
        trace.event("model", {"name": "测试"})
        trace.event("context_usage", dict(window=32768, input=4123, output=143))
        self.assertEqual(trace.view()["contextUsage"], dict(window=32768, input=4123, output=143))
        trace.event("model", {"name": "另一模型"})
        self.assertNotIn("contextUsage", trace.view())

    async def test_model_moves_existing_schedule_and_preserves_other_action_and_all_sources(self):
        # 旧通知后入库，主事项仍按模型选中的原通知定位，不能按较小的自增编号选择。
        new_body = "今天不集中交流了，改到下周一上午9点。"
        later, duplicate = self.task(9, new_body)
        old_body = "本周五上午9点集中交流。下周五交项目报告。请另外归还设备。"
        old, base = self.task(1, old_body)
        ((key, items, digest),) = self.db.ungrouped_batches(self.scopes)
        self.assertEqual(items[0]["id"], base)
        engine = AsyncMock()

        def route(messages, options):
            data = json.loads(messages[-1]["content"])
            if options.purpose == "inbox_group":
                self.assertEqual(data[0]["chat"]["target"], "42000")
                self.assertEqual(data[0]["sources"][0]["sender"], "44000")
                self.assertTrue(data[0]["sources"][0]["time"] and data[0]["sources"][0]["weekday"])
                obj = {"assignments": {str(base): None, str(duplicate): "reschedule"}}
            else:
                obj = {
                    "decision": dict(
                        kind="活动改期",
                        prior_key="P1",
                        current_key="N2",
                        from_key="N1",
                        title="集中交流",
                        when="",
                        keep=["P2", "P3"],
                    )
                }
            return ModelReply(json.dumps(obj, ensure_ascii=False), "", 0)

        engine.generate.side_effect = route
        groups = await group_tasks(engine, items)
        self.assertEqual(self.db.group_if_current(key, digest, groups), 1)
        actual = self.db.details(self.scopes, duplicate)
        self.assertEqual(
            (actual["id"], actual["scheduled_for"], actual["starts"], actual["ends"]),
            (base, "2026-12-14T09:00", "2026-12-14T09:00", "2026-12-14T10:00"),
        )
        self.assertEqual(actual["time_changes"][0]["prior_source"], old)
        self.assertEqual(actual["time_changes"][0]["mail_id"], later)
        others = {x["quote"]: x for x in self.db.tasks(self.scopes) if x["id"] != base}
        self.assertEqual(set(others), {"下周五交项目报告", "请另外归还设备"})
        kept = others["下周五交项目报告"]
        self.assertEqual(kept["scheduled_for"], "2026-12-18")
        self.assertEqual(kept["starts"], "")
        self.assertEqual(others["请另外归还设备"]["scheduled_for"], "")
        self.assertFalse(self.db.ungrouped_batches(self.scopes))

    async def test_new_message_applies_date_only_change_and_human_confirms_deadline(self):
        first, tid = self.task(1, "本周五检查项目")
        mid = self.source(2, "改在下周一检查")
        row = self.db.source(self.scopes, mid)
        model = AsyncMock()
        change = dict(
            kind="appointment",
            at="2026-12-15T09:00",
            time_quote="下周一",
            prior_source=first,
            prior_quote="本周五检查项目",
            retained=[],
        )
        action = {
            "source": mid,
            "for": tid,
            "state": "revised",
            "title": "检查项目",
            "quote": "改在下周一检查",
            "change": change,
        }
        model.generate.return_value = ModelReply(
            json.dumps({"seen": [mid], "actions": [action]}, ensure_ascii=False), "", 0
        )
        self.db.commit_review([row], await review_batch(model, [row], self.db.follow_context(row)))
        current = self.db.details(self.scopes, tid)
        self.assertEqual((current["scheduled_for"], current["starts"]), ("2026-12-14", ""))
        self.assertEqual(len(self.db.tasks(self.scopes)), 1)
        next_mid = self.source(3, "下周三截止")
        row = self.db.source(self.scopes, next_mid)
        change.update(kind="deadline", at="2026-12-16", time_quote="下周三截止")
        action.update(source=next_mid, quote="下周三截止")
        model.generate.return_value = ModelReply(
            json.dumps({"seen": [next_mid], "actions": [action]}, ensure_ascii=False), "", 0
        )
        self.db.commit_review([row], await review_batch(model, [row], self.db.follow_context(row)))
        current = self.db.details(self.scopes, tid)
        self.assertEqual(current["scheduled_for"], "2026-12-14")
        self.assertEqual(current["deadline_at"], "")
        self.assertEqual(current["deadline_proposal"]["proposed"], "2026-12-16")

    async def test_archived_correction_changes_open_task_without_reopening_notice(self):
        old, base = self.task(1, "周五来现场检查作品")
        new, archived = self.task(2, "今天免检，下周一检查")
        self.db.complete(self.scopes, archived)
        ((key, items, digest),) = self.db.ungrouped_batches(self.scopes)
        self.assertEqual([r["status"] for r in items], ["open", "done"])
        model = AsyncMock()
        decisions = [
            {"assignments": {str(base): None, str(archived): None}},
            {
                "decision": dict(
                    kind="活动改期",
                    prior_key="P1",
                    current_key="N2",
                    from_key="N1",
                    title="现场检查作品",
                    when="",
                    keep=[],
                )
            },
        ]
        model.generate.side_effect = [ModelReply(json.dumps(d, ensure_ascii=False), "", 0) for d in decisions]
        self.assertEqual(self.db.group_if_current(key, digest, await group_tasks(model, items)), 1)
        self.assertEqual(self.db.details(self.scopes, base)["scheduled_for"], "2026-12-14")
        self.assertEqual(self.db.details(self.scopes, archived)["status"], "done")
        self.assertEqual(self.db.details(self.scopes, base)["time_changes"][0]["mail_id"], new)
        self.assertFalse(self.db.ungrouped_batches(self.scopes))
