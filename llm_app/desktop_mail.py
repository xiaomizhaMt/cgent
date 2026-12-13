"""本机消息工作台。收集、事项整理和发送有独立开关，原始来信不会进入桌面指令处理。"""

import asyncio
from contextlib import nullcontext
from dataclasses import dataclass, field
import time
import re
from datetime import datetime
from pathlib import Path

from .adapters.mail_store import MailStore
from .activity import INSERT_PAUSE, step
from .contracts import ChatTarget
from .application.chat_sources import answer_from_sources, choose_target, normalize, relevant_rows, earlier_history, same_conversation
from .adapters.mail_history import HistoryPage
from .application.mail_assistant import draft_reply
from .application.inbox_review import BATCH_SIZE, ReviewFormatError, batches, review_batch
from .application.inbox_query import InboxQuery
from .application.task_grouping import group_tasks
from .mail_materials import file_candidates


@dataclass
class ReviewCursor:
    scopes: list
    ids: list
    generation: int
    query: InboxQuery | None = None
    offset: int = 0
    progress: dict = field(default_factory=lambda: dict(done=0, deferred=0))
    receipt: list = field(default_factory=list)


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
        self._coverage = None
        self._review_scopes = ()
        self._task_lock = asyncio.Lock()
        self.review_task = None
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

    @property
    def coverage(self):
        # 只有展开补收进度时才按会话查找最新消息编号。
        if self._coverage is None:
            self._coverage = self.db.coverage(self.scopes())
        return self._coverage

    def refresh(self, *, inbox=True, tasks=True, connection=None):
        scopes = self.scopes()
        if tuple(scopes) != self._review_scopes:
            self.db.begin_review(scopes)
            inbox = tasks = True
        # 收件、待办分别更新。无新增事项的整理批次只改变积压数。
        with self.db.db(connection) as db, db:
            db.execute("BEGIN")
            remaining = self.db.unprocessed_count(scopes, connection=db)
            if inbox:
                items = self.db.recent(scopes, preview=True, connection=db)
            if tasks:
                todos = self.db.tasks(scopes, limit=-1, connection=db)
                candidates = self.db.candidates(scopes, connection=db)
        if inbox:
            self.items = items
            self._coverage = None
        if tasks:
            self.todos = todos
            self.agenda = self.db.agenda(scopes, active=todos)
            self.candidates = candidates
        self.remaining = remaining
        self._review_scopes = tuple(scopes)
        self.app.rev += 1

    def reset_tasks(self, scopes):
        self.db.reset_tasks(scopes)
        self._generation+=1
        self.last_batches=[]
        self.batch_scopes=()
        self.status="已重置待办，首次整理最近 24 小时。"
        self.refresh()
        self._signal.set()
        return self.status

    def record(
        self, channel, account, kind, target, name, sender, key, text, stamp, direction, addressed, **meta
    ):
        if not self.collect:
            return None
        rid = self.db.append(
            channel, account, kind, target, name, sender, key, text, stamp, direction, addressed, **meta
        )
        if rid is not None:
            self.refresh(tasks=False)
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

    def receive_wx_batch(self, rows):
        """同一轮可见消息和最新检查位置一起提交。只有提交成功的实时来信才排队。"""
        if not rows:
            return
        wx = self.app.tools.wechat
        target = wx.target
        replies = []
        changed = False
        anchor = None
        with self.db.db() if self.collect else nullcontext() as connection:
            for key, text, direction, fresh in rows:
                stamp = time.time()
                if self.collect:
                    rid = self.db.append(
                        "微信", self.wx_profile, "current", target, target, "", key, text,
                        stamp, direction, False, origin="live" if fresh else "history",
                        reviewable=fresh, connection=connection,
                    )
                    if fresh:
                        anchor = key
                    if rid is None:
                        continue
                    changed = True
                if fresh and self.wx_auto and direction == "incoming":
                    replies.append(dict(stamp=stamp, text=text, direction=direction))
            if anchor is not None:
                self.db.progress("微信", self.wx_profile, "current", target, target, time.time(),
                                 anchor, "已读取至本次可见消息", connection=connection)

        if changed or anchor is not None:
            self.refresh(tasks=False)
        if changed:
            self._signal.set()
        for row in replies:
            if self._replies.full():
                self.app.log("微信回复队列已满，剩余来信不补发。")
                break
            self._replies.put_nowait((self._wx_epoch, wx.generation, target, time.monotonic(), row))
        if replies and (self._respond is None or self._respond.done()):
            self._respond = asyncio.create_task(self._wx_replies())
            self.app.faults.watch(self._respond, "微信回复任务")

    def model(self):
        obj = self.app.session.service or self.app.session.owned_service or self.app.session.client
        if obj is None:
            raise ValueError("请先启动本地模型。")
        return obj

    def preferences(self):
        if not getattr(self.app, "memory_enabled", False) or not self.app.prefs.get("use_long_memory", True):
            return []
        return [n["body"][:220] for n in self.app.saved_notes
                if n["title"].startswith("收件偏好 · ")][:8]

    async def draft(self, instruction, rows, *, local_only=False):
        return await draft_reply(
            self.model(), instruction, rows, max_tokens=min(650, self.app.cfg.BOT_MAX_TOKENS),
            local_only=local_only,
        )

    async def check_materials(self, tid):
        scopes = self.scopes()
        t = self.db.details(scopes, tid)
        tid = t["id"]
        latest = next((e["id"] for e in reversed(t["events"]) if e["action"] != "关联资料"), t["mail_id"])
        row = self.db.source(scopes, latest)
        context = self.db.follow_context(row, focus=t)
        plans = await review_batch(self.model(), [row], context, budget=self.app.cfg.NUM_PREDICT, focus=tid)
        if scopes != self.scopes():
            raise ValueError("账号已切换，请重新打开事项。")
        changed = self.db.supplement_task(scopes, tid, plans)
        self.refresh(inbox=False)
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
            # 整轮复用连接，每组单独提交。等待模型时不持有读写事务。
            with self.db.db() as db:
                rows = self.db.pending(scopes, len(ids) if ids is not None else BATCH_SIZE, ids=ids, connection=db)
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
                    plans = []
                    try:
                        context = self.db.follow_context(group[0], connection=db)
                        context["preferences"] = self.preferences()
                        plans = await review_batch(self.model(), group, context, budget=self.app.cfg.NUM_PREDICT)
                        if not active():
                            if tuple(self.scopes()) == self.batch_scopes:
                                record(title, "已停止，原文保留在待整理队列。", status="cancelled", sources=mids, item=item)
                            return 0
                        with db:
                            outcomes = self.db.commit_review(group, plans, connection=db)
                    except asyncio.CancelledError as exc:
                        if tuple(self.scopes()) == self.batch_scopes:
                            paused = exc.args == (INSERT_PAUSE,)
                            record(title, "插入消息处理后从本批继续。" if paused else "已停止，原文保留在待整理队列。",
                                   status="paused" if paused else "cancelled", sources=mids, item=item)
                        raise
                    except (RuntimeError, ValueError, OSError, TimeoutError) as exc:
                        if not active():
                            return 0
                        if isinstance(exc, (ReviewFormatError, ValueError)) and len(group) > 1:
                            mid = len(group) // 2
                            pending[:0] = [group[:mid], group[mid:]]
                            record(title, "结果未通过校验，拆分后重新核对。", status="retry", sources=mids, item=item)
                            continue
                        with db:
                            self.db.defer(*mids, connection=db)
                        progress["deferred"] += len(group)
                        reason = ("原文、事项引用或日期未通过校验" if isinstance(exc, (ValueError, ReviewFormatError))
                                  else "本地模型调用未完成（" + type(exc).__name__ + "）")
                        record(title, reason + "，原文已保留，稍后重试。", status="failed", sources=mids, item=item)
                    else:
                        progress["done"] += len(outcomes)
                        record(title, "\n".join(f"#{r['source']}　{r['text']}" for r in outcomes), sources=mids, item=item)
                    self.status = f"本轮已整理 {progress['done']} 条" + (
                        f" · 延后重试 {progress['deferred']} 条" if progress["deferred"] else "")
                    self.refresh(inbox=False, tasks=bool(plans), connection=db)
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
            # 合并连续来信。正在与用户交互时优先前台；提取失败保留原文和未处理标志。
            runtime = self.app.session.qq
            queue = self.app.chat_queue
            if (self.app.gate.locked() or (queue.items and not queue.paused)
                    or (runtime and runtime.chat and runtime.chat.replying)):
                await asyncio.sleep(1)
                self._signal.set()
                continue
            recovery = self.app.recovery
            if not self.auto_tasks:
                recovery.finish_startup()
                continue
            try:
                with step("整理收件") as report:
                    done = await self.process(self.scopes(), progress, report, background=True)
                # 边补收边提取，启动扫描结束后再统一归并，避免每到一批就重扫全部会话。
                if (not self.remaining or not done) and not (recovery.startup_pending and not recovery.scanned):
                    await self.consolidate(self.scopes(), background=True)
                    recovery.finish_startup()
                if self.remaining:
                    if not done:
                        # 有延后重试的旧原文时，新来信或扫描完成仍能立即唤醒整理。
                        try:
                            await asyncio.wait_for(self._signal.wait(), 15)
                        except TimeoutError:
                            pass
                    self._signal.set()
                else:
                    progress = dict(done=0, deferred=0)
            except (ValueError, OSError, RuntimeError, TimeoutError) as exc:
                self.status = "整理未完成，可以重试 · " + str(exc)[:140]
                recovery.finish_startup(error="本次整理未完成，将重试")
                self.app.faults.notice("收件整理", exc)
                self.app.rev += 1
                await asyncio.sleep(60)
                self._signal.set()

    async def review(self, channel=None, *, query=None, cursor=None):
        if tuple(self.scopes()) != self._review_scopes:
            self.refresh()
        if cursor is None:
            recovery = getattr(self.app, "recovery", None)
            receipt = []
            if recovery and query and query.backfill:
                before = dict(self.scopes())
                with step("补收历史消息", (channel or "QQ 和微信") + " · 按会话从上次检查位置续查") as report:
                    receipt = await recovery.catch_up(channel, force=True)
                    if any(before.get(c) and before[c] != account for c, account in self.scopes()
                           if not channel or c == channel):
                        raise ValueError("补查期间收件账号已切换，请核对当前账号后重试。")
                    for i, note in enumerate(receipt):
                        report("补收进度", note, item=str(i))
            elif recovery and channel != "微信":
                await recovery.catch_up("QQ")
            scopes = [s for s in self.scopes() if not channel or s[0] == channel]
            cursor = ReviewCursor(scopes, self.db.review_ids(scopes, retry=True), self._generation, query, receipt=receipt)
        if cursor.generation != self._generation or not all(s in self.scopes() for s in cursor.scopes):
            raise ValueError("收件范围已变化，本次整理已停止。")
        if asyncio.current_task() is not getattr(self.app, "active", None):
            return await self._review_batches(cursor)
        # 仅前台整理会被插入打断。补收、已提交的批次和其他工具都不重跑。
        queue = self.app.chat_queue
        if not queue.inserting():
            self.review_task = asyncio.create_task(self._review_batches(cursor))
            try:
                return await self.review_task
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling() or self.app.closing:
                    raise
            finally:
                self.review_task = None
        queue.defer_review(cursor)
        self.status = f"已整理 {cursor.progress['done']} 条，插入消息处理后继续。"
        return {"note": self.status, "deferred": True}

    async def _review_batches(self, cursor):
        scopes, ids, progress = cursor.scopes, cursor.ids, cursor.progress
        with step("整理收件", f"本次待核对 {len(ids)} 条 · 按会话分批") as report:
            if not ids:
                report("收件队列", "当前没有待整理的原文。")
            while cursor.offset < len(ids):
                if not all(s in self.scopes() for s in scopes):
                    raise ValueError("收件账号已切换，本次整理已停止。")
                await self.process(scopes, progress, report, ids=ids[cursor.offset:cursor.offset+32])
                cursor.offset += 32
        merged = await self.consolidate(scopes)
        if not all(s in self.scopes() for s in scopes):
            raise ValueError("补查期间收件账号已切换，本次整理已停止。")
        # 对话会按查询范围读取待办和未整理数，不再预读全部事项。
        if cursor.query:
            return {"receipt": cursor.receipt, "processed": progress["done"]}
        tasks = self.db.tasks(scopes, limit=-1)
        pending = self.db.unprocessed_count(scopes)
        return {
            "receipt": cursor.receipt,
            "processed": progress["done"],
            "tasks": tasks,
            "pending": pending,
            "note": (f"已归并 {merged} 个重复或补充条目。" if merged else "") + f"当前有 {len(tasks)} 项未完成事项。"
            + (f"还有 {pending} 条消息待分析。" if pending else ""),
        }

    async def consolidate(self, scopes, *, background=False):
        count = 0
        async with self._task_lock:
            for key,items,digest in self.db.ungrouped_batches(scopes):
                def active():
                    runtime = self.app.session.qq
                    return (self.app.session.started and not self.app.closing and key[:2] in self.scopes()
                            and (not background or self.auto_tasks and not self.app.gate.locked()
                                 and not (runtime and runtime.chat and runtime.chat.replying)))
                if not active():
                    if background:
                        self._signal.set()
                    break
                open_count=sum(t["status"]=="open" for t in items)
                with step("核对同一事项",f"同一会话 · {open_count} 项未完成待办 · {len(items)-open_count} 项归档线索") as report:
                    try:
                        groups = await group_tasks(self.model(), items, current=active, preferences=self.preferences())
                        if groups is None or not active():
                            if background:
                                self._signal.set()
                            break
                        changed = self.db.group_if_current(key,digest,groups)
                    except (ValueError,RuntimeError,OSError,TimeoutError) as exc:
                        note = "待办归并尚未完成，可点「现在整理」重试。"
                        if note not in self.status:
                            self.status = " · ".join(filter(None,(self.status,note)))
                        report("归并结果",note+" "+type(exc).__name__,status="failed",step_status="failed")
                        self.app.rev += 1
                        continue
                    if changed is None:
                        self._signal.set()
                        report("归并结果","核对期间待办已变化，将重新评估。",status="retry")
                    else:
                        report("归并结果",f"已归并或更新 {changed} 个条目。" if changed else "现有事项保持独立。")
                        count += changed
            if count:
                self.status = f"本地模型已归并 {count} 个待办条目，可在事项详情查看各条原文。"
                self.refresh(inbox=False)
        return count

    async def lookup(self, query, *, reviewed=None):
        if query.organize and (query.backfill or query.tasks) and reviewed is None:
            reviewed = await self.review(query.channel, query=query)
            if reviewed.get("deferred"):
                return reviewed["note"]
        scopes = [s for s in self.scopes() if not query.channel or s[0] == query.channel]
        recovery = getattr(self.app, "recovery", None)
        window = recovery.window if query.offline and recovery else None
        total, pending, rows = self.db.inbox_lookup(
            scopes,
            query.interval(),
            tasks=query.tasks,
            incoming=query.incoming,
            mine=query.mine,
            follow=query.follow,
            window=window,
        )
        channels = {c for c, _ in scopes}
        scope = (query.period or ("关闭期间及上次遗漏" if window else "所有日期")) + " · " + (query.channel or "QQ 和微信")
        lines = []
        if query.backfill and reviewed:
            count = rows[0]["matches"] if rows else 0
            result = f" · {count} 项未完成待办" if query.tasks and (count or total and not pending) else ""
            lines.append(f"{scope} · 已收录 {total} 条消息{result}")
            if reviewed["processed"]:
                lines.append(f"本地模型本轮整理了 {reviewed['processed']} 条消息。")
            if recovery and query.tasks:
                recovery.reported(rows)
        else:
            lines.append(f"{scope} · 本机已收录 {total} 条{'来信' if query.incoming else '消息'}。")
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
                scheduled = " · 安排 " + r["scheduled_for"].replace("T"," ") if r["scheduled_for"] else ""
                lines.append(f"• [{role}] {r['title']}{scheduled}{deadline}　{source}　查看事项 #{r['id']} 原文")
            else:
                lines.append(f"• {source}　{r['preview']}　查看消息 #{r['id']} 原文")
        if query.tasks and pending:
            lines.append(f"仍有 {pending} 条尚未整理，暂不能确认全部待办。可以直接说「补查{query.channel or ''}待办」。")
            if self.auto_tasks:
                self._signal.set()
        if query.backfill and reviewed:
            lines.extend(reviewed["receipt"])
            return "\n".join(lines)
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

    def previous_research(self, scopes):
        def valid(ref):
            chat = ref.get("chat") if isinstance(ref, dict) else None
            return (
                isinstance(chat, dict)
                and all(chat.get(k) for k in ("channel", "account", "kind", "target"))
                and dict(scopes).get(chat["channel"]) == chat["account"]
            )

        if self.last_research:
            return self.last_research if valid(self.last_research) else None
        # 旧版记录已保存实际来源链接。只有引文指向唯一会话且和工具读到的会话一致时才恢复。
        history = self.app.history
        for index in range(len(history) - 1, -1, -1):
            row = history[index]
            run = row.get("run") or {}
            if run.get("research"):
                saved = run["research"]
                if not valid(saved):
                    return None
                try:
                    anchor = self.db.source(scopes, saved["before"][1])
                except (KeyError, IndexError, TypeError, ValueError):
                    continue
                if all(anchor[k] == saved["chat"][k] for k in ("channel", "account", "kind", "target")):
                    self.last_research = saved
                    return saved
                continue
            labels = {s.get("detail") for s in run.get("steps", []) if s.get("label") == "读取 QQ 聊天历史"}
            ids = set(re.findall(r"查看消息 #(\d+) 原文", row["text"])) if labels else set()
            if not ids:
                continue
            try:
                sources = [self.db.source(scopes, int(mid)) for mid in ids]
            except ValueError:
                continue
            keys = {tuple(r[k] for k in ("channel", "account", "kind", "target")) for r in sources}
            first = min(sources, key=lambda r: (r["stamp"], r["id"]))
            if len(keys) != 1 or (first["name"] or first["target"]) not in labels:
                continue
            chat = {k: first[k] for k in ("channel", "account", "kind", "target", "name")}
            topic = next((q["text"] for q in reversed(history[:index]) if q["kind"] == "user"), "")
            self.last_research = dict(
                chat=chat,
                question=topic[:1800],
                cursor=first["remote_id"],
                cursor_time=first["stamp"],
                before=[first["stamp"], first["id"]],
            )
            return self.last_research
        return None

    async def _chat_rows(self, chat, scopes, runtime, *, recent=False, previous=None, progress=None):
        label = chat["name"] or chat["target"]
        before = previous.get("before") if previous else None
        rows = self.db.evidence_rows(chat, 2 if recent else 300, before=before)
        note = "本机已收录原文"
        if runtime:

            def alive():
                return self.app.session.qq is runtime and self.qq_connected() and self.scopes() == scopes

            with step("读取 QQ 聊天历史", label) as report:
                status = "done"
                progress = progress or HistoryPage()
                try:
                    fresh = await self.app.recovery.reader.read_conversation(
                        runtime.gateway,
                        chat["account"],
                        ChatTarget(chat["kind"], chat["target"]),
                        label,
                        alive,
                        retain=self.collect,
                        limit=6 if recent else 60,
                        before=previous.get("cursor", "") if previous else "",
                        before_time=previous.get("cursor_time") if previous else None,
                        progress=progress,
                    )
                    combined = {r["remote_id"]: r for r in rows}
                    combined.update((r["remote_id"], r) for r in fresh)
                    rows = sorted(combined.values(), key=lambda r: (r["stamp"], r["id"]))
                    if fresh:
                        note = f"QQ 实时查询 · 已核对 {len(fresh)} 条原文"
                        if progress.partial or progress.rejected:
                            status = "partial"
                            note += (
                                "，后续翻页未完成"
                                if progress.partial
                                else f"，另有 {progress.rejected} 条未通过范围或原文校验"
                            )
                    else:
                        status = "empty" if not progress.rejected else "partial"
                        reason = "未返回更早的原文" if previous else "返回空列表"
                        if progress.rejected:
                            reason = f"返回 {progress.received} 条，未通过会话、时间或正文核对"
                        note = f"QQ {reason}，本机可查 {len(rows)} 条"
                    if self.collect and fresh:
                        self.refresh(tasks=False)
                        self._signal.set()
                except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
                    status = "failed"
                    note = f"QQ 历史请求失败（{type(exc).__name__}），本机可查 {len(rows)} 条"
                report("历史查询", note, status=status, step_status=status)
        elif chat["channel"] == "QQ" and not self.qq_connected():
            note = "QQ 当前未连接，使用本机原文"
        elif chat["channel"] == "微信" and self.collect and self.app.tools.wechat.target == chat["target"]:
            try:
                await self.app.recovery.wx_history()
                rows = self.db.evidence_rows(chat, 2 if recent else 300, before=before)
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
        runtime = self.app.session.qq
        connected = self.qq_connected() and ("QQ", dict(scopes)["QQ"]) in selected
        prior = self.previous_research(scopes) if not recent and same_conversation(question) else None
        if prior and (prior["chat"]["channel"], prior["chat"]["account"]) not in selected:
            prior = None
        if prior and re.search(r"改查|换到|切换到|换个群|换群|群号\s*[:：]?\s*\d+", question):
            prior = None
        # 续查同一会话时已有经原文核对的目标；只有明确点名其他会话时才需要比对列表。
        chats = {}
        explicit = False
        if not prior or re.search(r'[「《“"]', question):
            clue = normalize(question)
            numbers = set(re.findall(r"\d+", question))
            for chat in self.db.conversations(selected):
                key = (chat["channel"], chat["kind"], chat["target"])
                chats[key] = chat
                name = normalize(chat["name"])
                if (len(name) >= 2 and name in clue) or chat["target"] in numbers:
                    explicit = True
                    if prior and chat["name"] and re.search(r'[「《“"]' + re.escape(chat["name"]) + r'[」》”"]', question):
                        if key != tuple(prior["chat"][k] for k in ("channel", "kind", "target")):
                            prior = None
        if (
            not prior
            and not explicit
            and not material
            and (earlier_history(question) or re.search(r"同(?:一个|一)?群|该群|刚才的群", question))
        ):
            return "这次没有可以核对的上一会话，请写明要继续查的群名或号码。"
        allowed = set()
        if prior and connected:
            pinned = prior["chat"]
            if pinned["channel"] == "QQ" and runtime.chat.policy.allows(
                ChatTarget(pinned["kind"], pinned["target"])
            ):
                allowed.add(("QQ", pinned["kind"], pinned["target"]))
        elif connected:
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
        if prior:
            chat = prior["chat"]
        else:
            clue = normalize(question + " " + material)
            related = [
                t
                for t in self.db.tasks(selected, limit=-1)
                if any(len(v) >= 4 and normalize(v) in clue for v in (t["title"], t["quote"]))
            ]
            if related:
                material += "\n对应待办所在会话：" + "、".join(dict.fromkeys(t["name"] for t in related))
            chat = await choose_target(self.model(), list(chats.values()), question, material)
        if not chat:
            return "还无法确定要查的会话。请补充群名、联系人名称或号码。"
        key = (chat["channel"], chat["kind"], chat["target"])
        label = chat["name"] or chat["target"]
        older = prior if prior and earlier_history(question) else None
        page = HistoryPage()
        rows, note = await self._chat_rows(
            chat, scopes, runtime if connected and key in allowed else None, previous=older, progress=page
        )
        header = f"{chat['channel']} · {label} · {note}。"
        if not rows:
            return header + (
                " 当前可读范围内没有找到更早的同会话原文。" if older else " 尚无可用于回答的原文。"
            )
        topic = prior["question"] if prior else question
        request = topic + "\n本轮追问：" + question if prior and topic != question else question
        picked = relevant_rows(rows, request, material)
        asked_at = prior.get("asked_at", time.time()) if prior else time.time()
        answer = await answer_from_sources(self.model(), request, picked, material, asked_at=asked_at,
                                           preferences=self.preferences())
        if scopes != self.scopes():
            raise ValueError("账号已变化，本轮查询已停止。")
        cited = {int(mid) for mid in re.findall(r"查看消息 #(\d+) 原文", answer)}
        anchor = min(
            (r for r in picked if r["id"] in cited), key=lambda r: (r["stamp"], r["id"]), default=rows[0]
        )
        # 本机原文可能比 QQ 已翻到的页还早，两个位置各自推进。接口暂不可用时保留下次重试的位置。
        cursor, cursor_time = anchor["remote_id"], anchor["stamp"]
        if page.cursor and page.oldest_time is not None:
            cursor, cursor_time = page.cursor, page.oldest_time
        elif older and older.get("cursor"):
            cursor, cursor_time = older["cursor"], older.get("cursor_time")
        ref = dict(
            chat=chat, question=topic[:1800], before=[anchor["stamp"], anchor["id"]],
            cursor=cursor, cursor_time=cursor_time, asked_at=asked_at,
        )
        self.last_research = ref
        if self.app.live_run and self.collect:
            self.app.live_run.research = ref
        return header+"\n\n"+answer

    async def stop(self):
        await self.set_wechat_auto(False)
        if self._analysis:
            self._analysis.cancel()
            await asyncio.gather(self._analysis, return_exceptions=True)
        self._analysis = None
