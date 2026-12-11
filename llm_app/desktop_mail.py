"""本机消息工作台。收集、事项整理和发送有独立开关，原始来信不会进入桌面指令处理。"""

import asyncio
import time
import re
from datetime import datetime
from pathlib import Path

from .adapters.mail_store import MailStore
from .activity import step
from .contracts import ChatTarget
from .application.chat_sources import answer_from_sources, choose_target, normalize, relevant_rows
from .application.mail_assistant import draft_reply
from .application.inbox_review import BATCH_SIZE, ReviewFormatError, batches, review_batch
from .mail_materials import file_candidates


class MailDesk:
    def __init__(self, owner):
        self.app = owner
        self.db = MailStore(owner.store.root)
        self.collect = owner.prefs.get("collect_messages", True) is True
        self.auto_tasks = owner.prefs.get("auto_inbox_tasks", True) is True
        self.wx_profile = owner.prefs.get("wx_profile", "本机微信")
        self.wx_auto = False
        self.status = ""
        self.last_batches = []
        self.batch_scopes = ()
        self._generation = 0
        self.last_research = None
        self.items = []
        self.todos = []
        self.remaining = 0
        self._review_scopes = ()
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
            r and r.chat and r.chat.connected and r.gateway and r.gateway.connected
            and str(r.chat.self_id) == dict(self.scopes()).get("QQ")
        )

    def clear(self, scopes):
        self.db.clear(scopes)
        self._generation += 1
        self.last_research = None
        self.last_batches, self.batch_scopes, self.status = [], (), ""
        self._review_scopes = ()
        self.refresh()

    def refresh(self):
        scopes = self.scopes()
        self.ensure_review_scope(scopes)
        self.items = [{**r, "text": r["text"][:600]} for r in self.db.recent(scopes)]
        self.todos = self.db.tasks(scopes, limit=-1)
        self.agenda = self.db.agenda(scopes, active=self.todos)
        self.candidates = self.db.candidates(scopes)
        self.coverage = self.db.coverage(scopes)
        self.remaining = self.db.unprocessed_count(scopes)
        self.app.rev += 1

    def ensure_review_scope(self, scopes):
        if tuple(scopes) != self._review_scopes:
            self.db.begin_review(scopes)
            self._review_scopes = tuple(scopes)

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
            file_names=e.file_names,
            live_event=True,
            origin="replay" if e.replayed else "live",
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
            reviewable=fresh,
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

    async def check_materials(self, tid):
        scopes = self.scopes()
        t = self.db.details(scopes, tid)
        latest = next((e["id"] for e in reversed(t["events"]) if e["action"] != "关联资料"), t["mail_id"])
        row = self.db.source(scopes, latest)
        context = self.db.follow_context(row)
        context.update(tasks=[{k: t[k] for k in ("id", "title", "quote", "follow", "deadline_at")}],
                       file_sources=self.db.conversation_files(row))
        plans = await review_batch(self.model(), [row], context, budget=self.app.cfg.NUM_PREDICT, focus=tid)
        if scopes != self.scopes():
            raise ValueError("账号已切换，请重新打开事项。")
        changed = self.db.supplement_task(scopes, tid, plans)
        self.refresh()
        return {**self.db.details(scopes, tid), "reviewNote": f"已核对 · 新增 {changed} 项关联或截止建议"}

    async def attach_named(self, tid, query, *, chosen=None):
        scopes = self.scopes()
        task = self.db.details(scopes, tid)
        query = query.strip().strip("“”「」《》\"'")
        if not query or len(query) > 300:
            raise ValueError("请指明文件名或完整路径。")
        options = []
        local = query.startswith("本地文件")
        chat_only = query.startswith("聊天附件")
        name = re.sub(r"^(?:本地文件|聊天附件|附件|文件)(?:[：:\s]+|(?=[《「“\"]|[A-Za-z]:))", "", query).strip(" “”“「」《》\"'")
        if not name:
            raise ValueError("请写出文件名或完整路径。")
        path = Path(name)
        if path.is_absolute():
            self.db.resource(scopes, tid, "文件", name)
        else:
            source_files = file_candidates(self.db.conversation_files(task, name=name)).values()
            matches = [f for f in source_files if f["name"].casefold() == name.casefold()]
            if chosen is not None:
                matches = [f for f in matches if f["source"] == chosen]
                if not matches:
                    raise ValueError("找不到这条来源中的指定文件。")
            if matches and not local:
                if len(matches) == 1:
                    with self.db.db() as db:
                        self.db.attach_source_file(db, tid, matches[0])
                else:
                    options = [dict(label=f["kind"] + " · 原文 #" + str(f["source"]), source=f["source"]) for f in matches]
            else:
                if chat_only:
                    raise ValueError("在该会话中未找到这个附件名。")
                found = await self.app.tools.find(name, "common")
                if scopes != self.scopes():
                    raise ValueError("账号已切换，请重新打开事项。")
                hits = [f for f in found["items"] if f["name"].casefold() == name.casefold()]
                if not hits:
                    raise ValueError("未找到这个名称的文件，可指定完整路径。")
                if len(hits) == 1 and len(found["items"]) == found["total"] and not (found["partial"] or found["unreadable"]):
                    self.db.resource(scopes, tid, "文件", str(self.app.tools.finder.resolve_hit(hits[0]["key"], readable=False)))
                else:
                    options = [dict(label=f["path"], key=f["key"]) for f in hits]
        return {**self.db.details(scopes, tid), "fileChoices": options, "fileQuery": query}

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

    async def process(self, scopes, progress, report, *, background=False, ids=None):
        async with self._task_lock:
            rows = self.db.pending(scopes, len(ids) if ids is not None else BATCH_SIZE, ids=ids)
            generation = self._generation
            def active():
                return (self.app.session.started and not self.app.closing and all(s in self.scopes() for s in scopes)
                        and generation == self._generation and (not background or self.auto_tasks))

            def record(*args, **kwargs):
                entry = report(*args, **kwargs)
                identity = tuple(self.scopes())
                previous = self.last_batches if identity == self.batch_scopes else []
                self.batch_scopes = identity
                self.last_batches = ([r for r in previous if r["id"] != entry["id"]] + [entry])[-12:]
                self.app.rev += 1

            pending = list(batches(rows))
            while pending and active() and not (background and self.app.gate.locked()):
                group = pending.pop(0)
                mids = [r["id"] for r in group]
                title = f"{group[0]['channel']} · {group[0]['name'] or group[0]['target']} · {len(group)} 条"
                item = "-".join(map(str, mids))
                record(title, "正在核对待办、跟进、截止建议和相关文件", status="running", sources=mids, item=item)
                self.status = f"本轮已整理 {progress['done']} 条 · 正在分析 {title}"
                self.app.rev += 1
                try:
                    context = self.db.follow_context(group[0])
                    plans = await review_batch(self.model(), group, context, budget=self.app.cfg.NUM_PREDICT)
                    if not active():
                        if tuple(self.scopes()) == self.batch_scopes:
                            record(title, "已停止，原文保留在待整理队列。", status="cancelled", sources=mids, item=item)
                        return 0
                    outcomes = self.db.commit_review(group, plans)
                except asyncio.CancelledError:
                    if tuple(self.scopes()) == self.batch_scopes:
                        record(title, "已停止，原文保留在待整理队列。", status="cancelled", sources=mids, item=item)
                    raise
                except (RuntimeError, ValueError, OSError, TimeoutError) as exc:
                    if not active():
                        return 0
                    if isinstance(exc, (ReviewFormatError, ValueError)) and len(group) > 1:
                        mid = len(group) // 2
                        pending[:0] = [group[:mid], group[mid:]]
                        record(title, "结果未通过校验，拆分后重新核对。", status="retry", sources=mids, item=item)
                        continue
                    for rid in mids:
                        self.db.defer(rid)
                    progress["deferred"] += len(group)
                    reason = ("原文、事项引用或日期未通过校验" if isinstance(exc, (ValueError, ReviewFormatError))
                              else "本地模型调用未完成（" + type(exc).__name__ + "）")
                    record(title, reason + "，原文已保留，稍后重试。", status="failed", sources=mids, item=item)
                else:
                    progress["done"] += len(outcomes)
                    record(title, "\n".join(f"#{r['source']}　{r['text']}" for r in outcomes), sources=mids, item=item)
                self.status = f"本轮已整理 {progress['done']} 条" + (
                    f" · 延后重试 {progress['deferred']} 条" if progress["deferred"] else "")
                self.refresh()
            return len(rows)

    def start(self):
        if self._analysis is None or self._analysis.done():
            self._signal.set()
            self._analysis = asyncio.create_task(self._auto_loop())
            self.app.faults.watch(self._analysis, "收件整理")

    async def _auto_loop(self):
        progress = dict(done=0, deferred=0)
        while self.app.session.started and not self.app.closing:
            await self._signal.wait()
            self._signal.clear()
            if not self.auto_tasks or not self.remaining:
                continue
            # 合并连续来信。正在与用户交互时优先前台；提取失败保留原文和未处理标志。
            runtime = self.app.session.qq
            if self.app.gate.locked() or (runtime and runtime.chat and runtime.chat.replying):
                await asyncio.sleep(1)
                self._signal.set()
                continue
            try:
                with step("整理收件") as report:
                    done = await self.process(self.scopes(), progress, report, background=True)
                if self.remaining:
                    if not done:
                        await asyncio.sleep(15)
                    self._signal.set()
                else:
                    progress = dict(done=0, deferred=0)
            except (ValueError, OSError, RuntimeError, TimeoutError) as exc:
                self.status = "整理未完成，可以重试 · " + str(exc)[:140]
                self.app.faults.notice("收件整理", exc)
                self.app.rev += 1
                await asyncio.sleep(60)
                self._signal.set()

    async def review(self, channel=None, *, follow=None):
        self.ensure_review_scope(self.scopes())
        recovery = getattr(self.app, "recovery", None)
        if recovery and channel != "微信":
            await recovery.catch_up()
        scopes = [s for s in self.scopes() if not channel or s[0] == channel]
        self.db.retry_pending(scopes)
        ids = self.db.review_ids(scopes)
        progress = dict(done=0, deferred=0)
        with step("整理收件", f"本次待核对 {len(ids)} 条 · 按会话分批") as report:
            if not ids:
                report("收件队列", "当前没有待整理的原文。")
            for start in range(0, len(ids), 32):
                if not all(s in self.scopes() for s in scopes):
                    raise ValueError("收件账号已切换，本次整理已停止。")
                await self.process(scopes, progress, report, ids=ids[start:start+32])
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
                deadline = " · 截止 " + r["deadline_at"].replace("T", " ") if r["deadline_at"] else ""
                lines.append(f"• [{role}] {r['title']}{deadline}　{source}　查看事项 #{r['id']} 原文")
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

    def capabilities(self):
        scopes = self.scopes()
        count, pending, _ = self.db.inbox_lookup(
            scopes, None, tasks=False, incoming=False, mine=False, follow="", limit=0
        )
        qq = (
            "QQ 已连接，可以直接调用 QQ 接口读取选定会话的历史和引用原文。"
            if self.qq_connected()
            else "QQ 当前未连接，可以查询本机已经收录的原文。"
        )
        return (
            qq + f" 当前账号范围内已收录 {count} 条原文，{pending} 条待整理。微信可读取已绑定会话公开的消息。"
        )

    async def _chat_rows(self, chat, scopes, runtime, *, recent=False):
        label = chat["name"] or chat["target"]
        rows = self.db.evidence_rows(chat, 2 if recent else 300)
        note = "本机已收录原文"
        if runtime:

            def alive():
                return self.app.session.qq is runtime and self.qq_connected() and self.scopes() == scopes

            with step("读取 QQ 聊天历史", label) as report:
                try:
                    fresh = await self.app.recovery.reader.read_conversation(
                        runtime.gateway,
                        chat["account"],
                        ChatTarget(chat["kind"], chat["target"]),
                        label,
                        alive,
                        retain=self.collect,
                        limit=6 if recent else 60,
                    )
                    combined = {r["remote_id"]: r for r in rows}
                    combined.update((r["remote_id"], r) for r in fresh)
                    rows = sorted(combined.values(), key=lambda r: (r["stamp"], r["id"]))
                    note = (
                        f"QQ 实时查询 · 接口返回 {len(fresh)} 条原文"
                        if fresh
                        else "QQ 未返回可核对的消息，使用本机原文"
                    )
                    if self.collect and fresh:
                        self.refresh()
                        self._signal.set()
                except (OSError, ValueError, RuntimeError, TimeoutError):
                    note = "QQ 接口暂不可读，使用本机原文"
                report("历史查询", note)
        elif chat["channel"] == "QQ" and not self.qq_connected():
            note = "QQ 当前未连接，使用本机原文"
        elif chat["channel"] == "微信" and self.collect and self.app.tools.wechat.target == chat["target"]:
            try:
                await self.app.recovery.wx_history()
                rows = self.db.evidence_rows(chat, 2 if recent else 300)
                note = "已读取绑定的微信会话和本机原文"
            except (OSError, ValueError, RuntimeError, TimeoutError):
                note = "微信窗口暂不可读，使用本机原文"
        if self.scopes() != scopes:
            raise ValueError("账号已切换，请重新查询。")
        return (rows[-2:] if recent else rows), note

    async def research(self, question, material="", *, recent=False):
        scopes = self.scopes()
        qq, wx = "qq" in question.casefold(), "微信" in question
        if (not wx or qq) and not self.app.no_qq and not self.app.session.demo and not self.qq_connected():
            self.app.session.request_qq_check()
            try:
                await asyncio.wait_for(self.app.session.qq_verified.wait(), 3)
            except TimeoutError:
                pass
            current = self.scopes()
            if dict(scopes)["QQ"] and current != scopes:
                raise ValueError("QQ 账号已切换，请重新查询。")
            scopes = current
        selected = [s for s in scopes if qq == wx or s[0] == ("QQ" if qq else "微信")]
        chats = {(c["channel"], c["kind"], c["target"]): c for c in self.db.conversations(selected)}
        runtime = self.app.session.qq
        connected = self.qq_connected() and ("QQ", dict(scopes)["QQ"]) in selected
        allowed = set()
        if connected:
            with step("读取 QQ 会话列表") as report:
                targets, issues = await self.app.recovery.reader.targets(runtime.gateway, runtime.chat.policy)
                for target, name in targets:
                    key = ("QQ", target.kind, str(target.number))
                    allowed.add(key)
                    if name or key not in chats:
                        chats[key] = dict(
                            channel="QQ",
                            account=str(runtime.chat.self_id),
                            kind=target.kind,
                            target=str(target.number),
                            name=name,
                        )
                report(
                    "会话列表",
                    f"可读取 {len(allowed)} 个会话" + (" · " + "、".join(issues) if issues else ""),
                )
        if scopes != self.scopes():
            raise ValueError("账号已切换，请重新查询。")
        if recent:
            lines = []
            seen = set()
            ordered = self.db.recent(selected)[::-1]
            if not ordered and connected:
                try:
                    recent_chats = await runtime.gateway.call_action("get_recent_contact", {"count": 6})
                except (RuntimeError, ValueError, OSError, TimeoutError):
                    recent_chats = []
                for entry in recent_chats if isinstance(recent_chats, list) else []:
                    if not isinstance(entry, dict):
                        continue
                    kind = entry.get("chat_type")
                    kind = (
                        "group"
                        if kind in (2, "2", "group")
                        else "private"
                        if kind in (1, "1", "private")
                        else ""
                    )
                    key = ("QQ", kind, str(entry.get("peer_uin") or entry.get("peer_id") or ""))
                    if key in allowed:
                        ordered.append(chats[key])
                if not ordered and len(allowed) == 1:
                    ordered.append(chats[next(iter(allowed))])
            for r in ordered:
                key = (r["channel"], r["kind"], r["target"])
                if key in seen or key not in chats:
                    continue
                seen.add(key)
                chat = chats[key]
                name = chat["name"] or chat["target"]
                rows, label = await self._chat_rows(
                    chat, scopes, runtime if connected and key in allowed else None, recent=True
                )
                lines.append(f"{name} · {label}")
                lines.extend(
                    f"“{row['text'][:150]}”　"
                    + (f"查看消息 #{row['id']} 原文" if row["id"] > 0 else "QQ 消息 " + row["remote_id"])
                    for row in rows
                )
                if len(seen) >= 3:
                    break
            if lines:
                return "\n".join(lines)
            return "当前尚无已收录的近期会话。" + (
                " QQ 已连接，可指定要读取的会话：" + "、".join(c["name"] for c in list(chats.values())[:8])
                if chats
                else ""
            )
        clue = normalize(question + " " + material)
        related = [
            t
            for t in self.db.tasks(selected, limit=-1)
            if any(len(v) >= 4 and normalize(v) in clue for v in (t["title"], t["quote"]))
        ]
        if related:
            material += "\n对应待办所在会话：" + "、".join(dict.fromkeys(t["name"] for t in related))
        elif (
            not material.strip()
            and self.last_research
            and self.last_research[0] == tuple(scopes)
            and re.search(r"刚才|上面|那个群|这个群|那条|接着", question)
        ):
            material = "上轮已核对的会话：" + self.last_research[3]
        chat = await choose_target(self.model(), list(chats.values()), question, material)
        if not chat:
            return "还无法确定要查的会话。请补充群名、联系人名称或号码。"
        self.last_research = (tuple(scopes), question, material[:1800], chat["name"])
        key = (chat["channel"], chat["kind"], chat["target"])
        label = chat["name"] or chat["target"]
        rows, note = await self._chat_rows(chat, scopes, runtime if connected and key in allowed else None)
        header = f"{chat['channel']} · {label} · {note}。"
        if not rows:
            return header + " 尚无可用于回答的原文。"
        picked = relevant_rows(rows, question, material)
        answer = await answer_from_sources(self.model(), question, picked, material)
        if scopes != self.scopes():
            raise ValueError("账号已变化，本轮查询已停止。")
        return header + "\n\n" + answer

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
                + (f" · 截止 {t['deadline_at'].replace('T', ' ')}" if t.get("deadline_at") else "")
                + (f" · 截止待确认 {t['suggested_deadline'].replace('T', ' ')}" if t.get("suggested_deadline") else "")
                + (f"（{t['due']}）" if t["due"] else "")
                + (f" · 提醒 {t['remind'].replace('T', ' ')}" if t["remind"] else "")
                + f"\n  {t['channel']} · {t['name'] or t['target']} · “{t['quote']}” · 查看事项 #{t['id']} 原文"
            )
        return "\n".join(lines) + "\n" + data["note"]
