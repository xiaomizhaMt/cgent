"""桌面进程持有的定时任务；最小化继续，退出停止，重开合并错过的轮次。"""

import asyncio
import re
import time
from datetime import datetime, timedelta
from uuid import uuid4
from .activity import observer, step
from .application.inbox_query import InboxQuery
from .application.schedules import advance, explicit_inbox_plan, plan_schedule, task_reminder_request, time_choice
from .contracts import GenerationOptions


class ScheduleDesk:
    def __init__(self, app):
        self.app = app
        self.data = app.store.load("schedules", {"jobs": [], "events": []})
        self.wake = asyncio.Event()
        self.loop = self.active = None
        self.running = ""
        self._view = None
        self.pending_reminder = None

    def save(self):
        self._view = None
        self.app.store.save("schedules", self.data)
        self.app.rev += 1
        self.wake.set()

    def view(self):
        if self._view is not None:
            return self._view
        keys = ("id", "title", "instruction", "kind", "repeat", "minutes", "status", "next")
        self._view = {
            "jobs": [
                {**{k: j[k] for k in keys}, "times": list(j.get("times", [])), "running": self.running == j["id"]}
                for j in self.data["jobs"]
            ],
            "events": [
                {**e, "result": e["result"][:260], "more": len(e["result"]) > 260}
                for e in self.data["events"][:60]
            ],
        }
        return self._view

    def event_result(self, job_id, stamp):
        event = next((e for e in self.data["events"] if e["id"] == job_id and e["time"] == stamp), None)
        if not event:
            raise ValueError("这条活动已不在最近记录中。")
        return event["result"]

    async def create(self, text):
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 1800:
            raise ValueError("请输入 1～1800 字的定时要求。")
        now = datetime.now()
        plan = explicit_inbox_plan(text, now)
        if plan is None:
            with step("用本地模型安排定时任务") as report:
                plan = await plan_schedule(self.app.mail.model(), text, now=now)
                report("时间表", f"{plan['title']} · 下次 {datetime.fromtimestamp(plan['next']):%Y-%m-%d %H:%M}")
        return self._save_new(plan, text)

    def _save_new(self, plan, text):
        plan.update(
            id=uuid4().hex, status="active", scopes=dict(self.app.mail.scopes()), last="", request=text
        )
        self.data["jobs"].append(plan)
        try:
            self.save()
        except Exception:
            self.data["jobs"].pop()
            raise
        return plan

    def task_reminder(self, text, quotes=()):
        """相对日期只从当前账号的待办取，确认只对紧接着的主人输入有效。"""
        pending, self.pending_reminder = self.pending_reminder, None
        if task_reminder_request(text):
            material = "\n".join((text, *quotes))
            ids = set(re.findall(r"(?:待办|事项)\s*#(\d+)", material))
            matches = [t for t in self.app.mail.todos
                       if (str(t["id"]) in ids if ids else t["title"] in material)]
            if len(matches) != 1 or not matches[0]["scheduled_for"]:
                return "未设置提醒。请引用一项有安排时间的待办，或写明待办编号、提醒日期和时间。"
            task = matches[0]
            day = datetime.fromisoformat(task["scheduled_for"]).date() - timedelta(days=1)
            self.pending_reminder = (task["id"], task["scheduled_for"], day, self.app.mail.scopes())
            return f"「{task['title']}」的前一天是 {day}。几点提醒你？可以回复“20:00”。"
        if quotes or not (slot := time_choice(text)):
            return None
        if not pending:
            # 旧版文字回复可能提出了时间，但没有建立可确认的本机任务。
            last = next((m["text"] for m in reversed(self.app.history[:-1]) if m["kind"] == "user"), "")
            if task_reminder_request(last):
                return "没有可确认的提醒，本次未创建任务。请重新引用待办并说明提醒要求。"
            return None
        tid, scheduled, day, scopes = pending
        task = next((t for t in self.app.mail.todos if t["id"] == tid), None)
        if not task or scopes != self.app.mail.scopes() or task["scheduled_for"] != scheduled:
            return "待办或账号已变化，未创建提醒。请重新选择待办。"
        at = datetime.fromisoformat(f"{day}T{slot}").timestamp()
        if at <= time.time():
            return "这个时刻已过，未创建提醒。"
        title = task["title"]
        plan = dict(title=title[:75], instruction=title + " · " + scheduled.replace("T", " "),
                    kind="reminder", channel="全部", repeat="once", minutes=0, first=at, next=at)
        self._save_new(plan, text)
        return f"已设置「{title}」的单次提醒，时间为 {day} {slot}。可在「定时任务」查看。"

    async def action(self, key, op):
        job = next((j for j in self.data["jobs"] if j["id"] == key), None)
        if not job:
            raise ValueError("任务不存在或已移除。")
        if op not in {"pause", "resume", "now", "delete"}:
            raise ValueError("未知任务操作。")
        if self.running == key and self.active:
            self.active.cancel()
            await asyncio.gather(self.active, return_exceptions=True)
        if op == "delete":
            self.data["jobs"].remove(job)
        elif op == "pause":
            job["status"] = "paused"
        else:
            job["status"] = "active"
            now = time.time()
            job["next"] = now if op == "now" else (advance(job, now) or now)
        self.save()

    def start(self):
        if self.loop is None or self.loop.done():
            self.loop = asyncio.create_task(self.worker())
            self.app.faults.watch(self.loop, "定时任务调度")

    async def stop(self):
        self.pending_reminder = None
        if self.loop:
            self.loop.cancel()
        if self.active:
            self.active.cancel()
        await asyncio.gather(*(t for t in (self.loop, self.active) if t), return_exceptions=True)
        self.loop = self.active = None
        self.running = ""

    async def worker(self):
        token = observer.set(None)
        try:
            while self.app.session.started and not self.app.closing:
                self.wake.clear()
                # 启动补查会在收件和整理都结束后唤醒调度器。其他类型的提醒照常运行。
                checking = self.app.recovery.startup_pending
                due = min(
                    (j for j in self.data["jobs"] if j["status"] == "active"
                     and not (checking and j["kind"] == "inbox")),
                    key=lambda j: j["next"], default=None
                )
                if due and due["next"] <= time.time() and not self.app.gate.locked():
                    self.active = asyncio.create_task(self.run_job(due))
                    try:
                        await asyncio.shield(self.active)
                    except asyncio.CancelledError:
                        if asyncio.current_task().cancelling():
                            raise
                    finally:
                        self.active = None
                    continue
                delay = max(0.5, min(30, due["next"] - time.time())) if due else 30
                try:
                    await asyncio.wait_for(self.wake.wait(), delay)
                except TimeoutError:
                    pass
        finally:
            observer.reset(token)

    async def run_job(self, job):
        self.running = job["id"]
        startup_inbox = job["kind"] == "inbox" and job["next"] <= self.app.recovery.started_at
        self._view = None
        self.app.rev += 1
        try:
            try:
                if job["kind"] == "reminder":
                    result = job["instruction"]
                elif job["kind"] == "inbox":
                    channel = None if job["channel"] == "全部" else job["channel"]
                    current = dict(self.app.mail.scopes())
                    if any(
                        current.get(c) != job["scopes"].get(c)
                        for c in ([channel] if channel else ["QQ", "微信"])
                    ):
                        raise ValueError("当前账号与创建任务时不同，未读取收件。")
                    result = await self.app.mail.lookup(InboxQuery(True, channel, job.get("period", "今天"), mine=True))
                else:
                    query = "/search " + job["instruction"]
                    reply = await self.app.session.answerer.answer(
                        [{"role": "user", "content": query}],
                        text=query,
                        options=GenerationOptions(False, 600, "schedule_report"),
                    )
                    result = reply.text
                state = "unchanged" if result == job.get("last") and job["kind"] != "reminder" else "done"
            except (RuntimeError, ValueError, OSError, TimeoutError) as exc:
                state, result = "failed", str(exc)[:350]
                self.app.faults.notice("定时任务执行", exc)
            stamp = time.time()
            upcoming = advance(job, stamp)
            if upcoming is None:
                job["status"] = "failed" if state == "failed" else "done"
            job["next"] = upcoming
            if state != "failed":
                job["last"] = result[:12000]
            self.data["events"] = [
                dict(id=job["id"], title=job["title"], time=stamp, state=state, result=result[:12000]),
                *self.data["events"][:119],
            ]
            self.save()
            if state == "done" and not startup_inbox:
                self.app.add("tool", "定时任务 · " + job["title"] + "\n" + result[:3500],
                             contextual=False if job["kind"] == "inbox" else None)
        finally:
            self.running = ""
            self._view = None
            self.app.rev += 1
