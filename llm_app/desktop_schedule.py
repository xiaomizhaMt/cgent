"""桌面进程持有的定时任务；最小化继续，退出停止，重开合并错过的轮次。"""

import asyncio
import time
from datetime import datetime
from uuid import uuid4
from .activity import observer, step
from .application.inbox_query import InboxQuery
from .application.schedules import advance, explicit_inbox_plan, plan_schedule
from .contracts import GenerationOptions


class ScheduleDesk:
    def __init__(self, app):
        self.app = app
        self.data = app.store.load("schedules", {"jobs": [], "events": []})
        self.wake = asyncio.Event()
        self.loop = self.active = None
        self.running = ""
        self._view = None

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
        plan.update(
            id=uuid4().hex, status="active", scopes=dict(self.app.mail.scopes()), last="", request=text
        )
        self.data["jobs"].append(plan)
        self.save()
        return plan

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
                due = min(
                    (j for j in self.data["jobs"] if j["status"] == "active"), key=lambda j: j["next"], default=None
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
            if state == "done":
                self.app.add("tool", "定时任务 · " + job["title"] + "\n" + result[:3500])
        finally:
            self.running = ""
            self._view = None
            self.app.rev += 1
