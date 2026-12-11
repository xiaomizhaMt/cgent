"""本机消息工作台。收集、事项整理和发送有独立开关，原始来信不会进入桌面指令处理。"""

import asyncio
import time
from datetime import datetime

from .adapters.mail_store import MailStore
from .application.mail_assistant import draft_reply, extract_tasks, chunks
from .application.followup import plan_followups


class MailDesk:
    def __init__(self, owner):
        self.app = owner
        self.db = MailStore(owner.store.root)
        self.collect = owner.prefs.get("collect_messages", True) is True
        self.auto_tasks = owner.prefs.get("auto_inbox_tasks", True) is True
        self.wx_profile = owner.prefs.get("wx_profile", "本机微信")
        self.wx_auto = False
        self.status = ""
        self.items = []
        self.todos = []
        self.remaining = 0
        self._task_lock = asyncio.Lock()
        self._analysis = self._respond = None
        self._signal = asyncio.Event()
        self._replies = asyncio.Queue(maxsize=8)
        self._wx_epoch = 0

    def scopes(self):
        n = self.app.account[0]
        r = self.app.session.qq
        if self.app.session.demo:
            n = 10000
        if r and r.chat and r.chat.connected and (self.app.session.demo or not n or n == r.chat.self_id):
            n = r.chat.self_id
        return [("QQ", str(n) if n else ""), ("微信", self.wx_profile)]

    def qq_connected(self):
        r = self.app.session.qq
        return bool(
            r and r.chat and r.chat.connected and str(r.chat.self_id) == dict(self.scopes()).get("QQ")
        )

    def refresh(self):
        scopes = self.scopes()
        self.items = [{**r, "text": r["text"][:600]} for r in self.db.recent(scopes)]
        self.todos = self.db.tasks(scopes, limit=-1)
        self.agenda = self.db.agenda(scopes, active=self.todos)
        self.candidates = self.db.candidates(scopes)
        self.coverage = self.db.coverage(scopes)
        self.remaining = self.db.unprocessed_count(scopes)
        self.app.rev += 1

    def record(
        self, channel, account, kind, target, name, sender, key, text, stamp, direction, addressed, **meta
    ):
        if not self.collect:
            return None
        rid = self.db.append(
            channel, account, kind, target, name, sender, key, text, stamp, direction, addressed, **meta
        )
        if rid is not None:
            self.refresh()
            self._signal.set()
        return rid

    def receive_qq(self, e):
        runtime = self.app.session.qq
        account = runtime.chat.self_id if runtime and runtime.chat and runtime.chat.connected else None
        if not account:
            return
        row = self.record(
            "QQ",
            account,
            e.target.kind,
            e.target.number,
            e.target_name,
            e.sender_id,
            e.message_id,
            e.source_text or e.text or "（提及或戳一戳）",
            e.timestamp,
            "outgoing" if e.from_self else "incoming",
            e.target.kind == "private" or e.mentioned_self or e.poked_self,
            author=e.sender_name,
        )
        if self.collect and row is None:
            return False

    def receive_wx(self, key, text, direction, *, fresh, origin="live"):
        wx = self.app.tools.wechat
        row = dict(
            channel="微信",
            account=self.wx_profile,
            kind="current",
            target=wx.target,
            name=wx.target,
            sender="",
            remote_id=key,
            text=text,
            stamp=time.time(),
            direction=direction,
            addressed=False,
        )
        rid = self.record(
            "微信",
            self.wx_profile,
            "current",
            wx.target,
            wx.target,
            "",
            key,
            text,
            row["stamp"],
            direction,
            False,
            origin=origin,
        )
        # 初始化时读到的可见旧消息和方向不明的气泡可供人工整理，不触发自动回复。
        if not (fresh and self.wx_auto and direction == "incoming" and (not self.collect or rid is not None)):
            return rid
        if self._replies.full():
            self.app.log("微信回复队列已满，本条不补发。")
            return
        self._replies.put_nowait((self._wx_epoch, wx.generation, wx.target, time.monotonic(), row))
        if self._respond is None or self._respond.done():
            self._respond = asyncio.create_task(self._wx_replies())
            self.app.faults.watch(self._respond, "微信回复任务")

    def model(self):
        obj = self.app.session.service or self.app.session.owned_service or self.app.session.client
        if obj is None:
            raise ValueError("请先启动本地模型。")
        return obj

    async def draft(self, instruction, rows, *, local_only=False):
        return await draft_reply(
            self.model(), instruction, rows, max_tokens=min(650, self.app.cfg.BOT_MAX_TOKENS),
            local_only=local_only,
        )

    async def set_wechat_auto(self, enabled):
        wx = self.app.tools.wechat
        if enabled and not wx.window:
            raise ValueError("请先绑定要回复的微信聊天窗口。")
        self.wx_auto = enabled
        self._wx_epoch += 1
        if self._respond and not self._respond.done():
            self._respond.cancel()
            await asyncio.gather(self._respond, return_exceptions=True)
        while not self._replies.empty():
            self._replies.get_nowait()
            self._replies.task_done()
        self.app.rev += 1

    async def _wx_replies(self):
        wx = self.app.tools.wechat
        while not self._replies.empty():
            epoch, generation, target, at, row = await self._replies.get()

            def current():
                return (
                    self.app.session.started
                    and self.wx_auto
                    and self._wx_epoch == epoch
                    and wx.generation == generation
                    and wx.target == target
                    and wx.window is not None
                    and time.monotonic() - at < 180
                )

            try:
                if not current():
                    continue
                text = await self.draft("请直接回复这条刚收到的微信消息。", [row])
                if not current():
                    continue
                if self.app.cfg.DRY_RUN:
                    self.app.log("微信自动回复已预览，未发送。")
                else:
                    receipt = await wx.send(target, text[: min(6000, self.app.cfg.MAX_REPLY_CHARS)])
                    self.app.log(receipt)
                await asyncio.sleep(max(0.0, self.app.cfg.MIN_REPLY_INTERVAL))
            except (ValueError, OSError, RuntimeError) as exc:
                self.app.log("微信自动回复未完成 · " + str(exc)[:220])
                self.app.faults.notice("微信回复", exc)
            finally:
                self._replies.task_done()

    async def process(self, *, background=False, channel=None):
        async with self._task_lock:
            scopes = self.scopes()
            if channel:
                scopes = [s for s in scopes if s[0] == channel]
            rows = self.db.pending(scopes, 4)
            if not rows:
                return 0
            total = 0
            planned = 0
            deferred = []
            for r in rows:
                # 按消息顺序提交，让下一条看到同批上一条刚建立的跟进。
                try:
                    tasks = await extract_tasks(self.model(), [r], budget=min(650, self.app.cfg.NUM_PREDICT))
                    context = self.db.follow_context(r)
                    plans = []
                    for part in chunks(r["text"]):
                        for p in await plan_followups(self.model(), {**r, "text": part}, context):
                            if not any(
                                (q["source"], q["for"], q["quote"]) == (p["source"], p["for"], p["quote"])
                                for q in plans
                            ):
                                plans.append(p)
                except (RuntimeError, ValueError, OSError, TimeoutError):
                    self.db.defer(r["id"])
                    deferred.append(str(r["id"]))
                    continue
                if (
                    not self.app.session.started
                    or self.app.closing
                    or (background and not self.auto_tasks)
                    or not all(s in self.scopes() for s in scopes)
                ):
                    return total
                self.db.commit([r], tasks, plans)
                total += 1
                planned += len(plans)
            self.status = f"本地模型已整理 {total} 条消息，作出 {planned} 项跟进判断"
            if deferred:
                self.status += "。原文 #" + ", #".join(deferred) + " 暂未整理成功，保留并稍后重试"
            self.refresh()
            return len(rows)

    def start(self):
        if self._analysis is None or self._analysis.done():
            self._signal.set()
            self._analysis = asyncio.create_task(self._auto_loop())
            self.app.faults.watch(self._analysis, "收件整理")

    async def _auto_loop(self):
        while self.app.session.started and not self.app.closing:
            await self._signal.wait()
            self._signal.clear()
            if not self.auto_tasks or not self.remaining:
                continue
            # 合并连续来信。正在与用户交互时优先前台；提取失败保留原文和未处理标志。
            await asyncio.sleep(3)
            if not self.auto_tasks:
                continue
            if self.app.gate.locked():
                self._signal.set()
                continue
            try:
                done = await self.process(background=True)
                if self.remaining:
                    if not done:
                        await asyncio.sleep(15)
                    self._signal.set()
            except (ValueError, OSError, RuntimeError, TimeoutError) as exc:
                self.status = "整理未完成，可以重试 · " + str(exc)[:140]
                self.app.faults.notice("收件整理", exc)
                self.app.rev += 1
                await asyncio.sleep(60)
                self._signal.set()

    async def review(self, channel=None, *, follow=None):
        scopes = [s for s in self.scopes() if not channel or s[0] == channel]
        self.db.retry_pending(scopes)
        for _ in range((self.db.unprocessed_count(scopes) + 3) // 4):
            if not await self.process(channel=channel):
                break
        tasks = self.db.tasks(scopes, limit=-1)
        if follow:
            tasks = [t for t in tasks if t["follow"] == follow]
        pending = self.db.unprocessed_count([s for s in self.scopes() if not channel or s[0] == channel])
        return {
            "tasks": tasks,
            "follow": follow,
            "pending": pending,
            "note": f"已提取 {len(tasks)} 项未完成事项。"
            + (f"还有 {pending} 条消息待分析。" if pending else ""),
        }

    async def lookup(self, query):
        scopes = [s for s in self.scopes() if not query.channel or s[0] == query.channel]
        if query.organize and query.tasks:
            await self.review(query.channel)
        total, pending, rows = self.db.inbox_lookup(
            scopes,
            query.interval(),
            tasks=query.tasks,
            incoming=query.incoming,
            mine=query.mine,
            follow=query.follow,
        )
        channels = {c for c, _ in scopes}
        scope = (query.period or "所有日期") + " · " + (query.channel or "QQ 和微信")
        lines = [f"{scope} · 本机已收录 {total} 条{'来信' if query.incoming else '消息'}。"]
        if query.tasks:
            if not total:
                lines.append("这个范围还没有消息可供判断，不能确认有没有待办。")
            else:
                lines.append(f"已整理的记录中有 {rows[0]['matches'] if rows else 0} 项相关的未完成事项。")
        if len(rows) and rows[0]["matches"] > len(rows):
            lines.append(f"下面列出最近 {len(rows)} 项。")
        for r in rows:
            label = datetime.fromtimestamp(r["stamp"]).strftime("%m-%d %H:%M")
            source = f"{label} · {r['channel']} · {r['name'] or r['target']}"
            if query.tasks:
                role = r["follow"] or ("待核对" if r["ownership"] == "uncertain" else "待我处理")
                lines.append(f"• [{role}] {r['title']}　{source}　查看事项 #{r['id']} 原文")
            else:
                lines.append(f"• {source}　{r['preview']}　查看消息 #{r['id']} 原文")
        if query.tasks and pending:
            lines.append(f"仍有 {pending} 条尚未整理。可在消息页点「现在整理」后再查。")
            if self.auto_tasks:
                self._signal.set()
        if not self.collect:
            lines.append("已关闭「在本机保存来信」，目前只能查以前收录的记录。")
        if "QQ" in channels:
            if not self.qq_connected():
                lines.append(
                    "所选 QQ 尚未连接。Cgent 会自动检测本机已登录账号；检测进度和接口状态见「消息 → QQ 连接」。"
                )
            else:
                lines.append("QQ 只统计所选账号已收录的消息，完整性见「消息 → 关闭期间的消息 · 补收进度」。")
        if "微信" in channels:
            lines.append("微信按客户端读取时间查询，只覆盖已绑定且可读取的窗口。")
        return "\n".join(lines)

    async def stop(self):
        await self.set_wechat_auto(False)
        if self._analysis:
            self._analysis.cancel()
            await asyncio.gather(self._analysis, return_exceptions=True)
        self._analysis = None

    def formatted_tasks(self, data):
        if not data["tasks"]:
            return (
                "目前没有已识别为“" + data["follow"] + "”的事项。"
                if data.get("follow")
                else "目前已整理的来信中没有明确待办。"
            ) + (f" 还有 {data['pending']} 条待整理。" if data["pending"] else "")
        lines = []
        for t in data["tasks"][:12]:
            label = t["follow"] or ("待核对" if t["ownership"] == "uncertain" else "待办")
            lines.append(
                f"• [{label}] {t['title']}"
                + (f"（{t['due']}）" if t["due"] else "")
                + (f" · 提醒 {t['remind'].replace('T', ' ')}" if t["remind"] else "")
                + f"\n  {t['channel']} · {t['name'] or t['target']} · “{t['quote']}” · 查看事项 #{t['id']} 原文"
            )
        return "\n".join(lines) + "\n" + data["note"]
