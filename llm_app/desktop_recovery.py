"""桌面消息恢复的生命周期。与实时接收、自动回复和待办模型互相独立。"""

import asyncio
import time
from difflib import SequenceMatcher
from collections import Counter, deque
from .adapters.mail_history import QQHistory, SyncProgress
from .adapters.wechat_desktop import chat_title, WeChatDesktop

QQ_SCAN_WORKERS = 3
QQ_SCAN_SPACING = 0.07


class MailRecovery:
    def __init__(self, app):
        self.app = app
        self.reader = QQHistory(app.mail.db)
        self.worker = None
        self.wake = asyncio.Event()
        self.qq_note = "等待所选 QQ 连接"
        self.wx_note = "尚未绑定微信会话"
        self.last_epoch = None
        self.sync_lock = asyncio.Lock()
        self.wx_lock = asyncio.Lock()
        self.completed_epoch = None
        self.started_at = 0
        self.window = None
        self.startup_pending = self.scanned = False
        self._status = ""
        self._waiting_qq = False
        self.qq_incomplete = False
        self._before = {}
        self._reported = False
        self._scopes = ()

    @property
    def status(self):
        if not self.startup_pending:
            return self._status
        if self.sync_lock.locked():
            return "启动补查 · " + self.qq_note
        if self.wx_lock.locked():
            return "启动补查 · 正在核对微信会话"
        if not self.scanned:
            return "启动补查 · 等待本机连接"
        return f"启动补查 · 本地模型整理中，剩余 {self.app.mail.remaining} 条"

    def _begin(self):
        mail = self.app.mail
        scopes = tuple(mail.scopes())
        if self.window is None or self._scopes != scopes:
            self.window = mail.db.review_window(scopes, self.started_at, retry=mail.collect and mail.auto_tasks)
        self._scopes = scopes
        self._before = {t["id"]: t for t in mail.todos}
        self._reported = False
        self.startup_pending = True
        self.scanned = False

    def reported(self, rows):
        if self.startup_pending:
            # 只排除本轮已展示的项目。按渠道或日期筛选时，其他变动仍需通知。
            ids = {r["id"] for r in rows}
            self._before.update((t["id"], t) for t in self.app.mail.todos if t["id"] in ids)
            self._reported = True

    def finish_startup(self, *, error=""):
        """后台整理已处理本轮可用原文。只把实际发生变化的事项写入对话。"""
        if not self.startup_pending or not self.scanned:
            return
        a, mail = self.app, self.app.mail
        if a.gate.locked():
            mail._signal.set()
            return
        changes = []
        if self._scopes == tuple(mail.scopes()) and mail.collect and mail.auto_tasks:
            current = {t["id"]: t for t in mail.todos}
            missing = self._before.keys() - current.keys()
            if missing:
                closed = mail.db.tasks(self._scopes, -1, active=False, ids=missing)
                current.update((t["id"], t) for t in closed)
            for tid, task in current.items():
                if task == self._before.get(tid):
                    continue
                label = {"done":"已完成", "cancelled":"已取消"}.get(
                    task["status"], "变更" if tid in self._before else "新增"
                )
                at = task["scheduled_for"] or task["deadline_at"]
                when = " · " + at.replace("T", " ") if at else ""
                changes.append(f"• {label} · {task['title']}{when}　查看事项 #{tid} 原文")
        self.startup_pending = False
        self._before.clear()
        notes = []
        if not mail.collect:
            notes.append("本机收件已关闭")
        elif not mail.auto_tasks:
            notes.append("自动整理已关闭")
        elif error:
            notes.append(error)
        elif mail.remaining:
            notes.append(f"仍有 {mail.remaining} 条待整理")
        elif changes:
            notes.append(f"{len(changes)} 项待办有更新")
        else:
            notes.append("已核对收录记录" if self._reported else "已整理的记录中没有待办变化")
        if self._waiting_qq:
            notes.append("QQ 连接后继续")
        elif mail.collect and self.qq_incomplete:
            notes.append("部分 QQ 历史未核实")
        if mail.collect and not a.tools.wechat.window and not a.prefs.get("wx_history_bindings"):
            notes.append("微信未绑定")
        elif mail.collect and ("未能" in self.wx_note or "未确认" in self.wx_note):
            notes.append("部分微信历史未核实")
        self._status = "启动补查 · " + " · ".join(notes)
        if changes:
            lines = [self._status, *changes[:12]]
            if len(changes) > 12:
                lines.append(f"另有 {len(changes)-12} 项变更，可在消息页查看。")
            a.add("tool", "\n".join(lines), contextual=False)
            self._status = ""  # 摘要已显示，不在输入框上方重复同一条通知。
        a.schedules.wake.set()
        a.rev += 1

    def start(self):
        if self.worker and not self.worker.done():
            return
        self.started_at = time.time()
        self.window = None
        self.qq_incomplete = False
        self.last_epoch = None
        self.completed_epoch = None
        self._waiting_qq = False
        self.wake.clear()
        self._begin()
        self.worker = asyncio.create_task(self._loop())
        self.app.faults.watch(self.worker, "历史同步")

    async def stop(self):
        if self.worker:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
        self.worker = None
        self.startup_pending = self.scanned = False
        self._status = ""
        self._before.clear()

    async def _loop(self):
        a = self.app
        wx_checked = False
        last_wx_check = 0
        while a.session.started and not a.closing:
            initial = self.startup_pending and not self.scanned
            try:
                if a.mail.collect:
                    if (
                        not wx_checked
                        or self.wake.is_set()
                        or (not a.tools.wechat.window and time.monotonic() - last_wx_check > 30)
                    ):
                        last_wx_check = time.monotonic()
                        await self._check_wx(check_current=initial or self.wake.is_set())
                        wx_checked = True
                    if initial:
                        await self._wait_qq()
                    r = a.session.qq
                    if a.mail.qq_connected() and not a.session.demo:
                        identity = (r, r.chat.self_id, r.chat.connection_epoch)
                        switched = self._scopes != tuple(a.mail.scopes())
                        if self._waiting_qq or (initial and switched):
                            # 登录晚于启动或自动识别到了另一个账号，重新锁定范围。
                            if not self.startup_pending or switched:
                                self._begin()
                            initial = True
                            self.scanned = False
                            self._waiting_qq = False
                        if identity != self.last_epoch or self.wake.is_set():
                            force = self.wake.is_set()
                            self.wake.clear()
                            self.last_epoch = identity
                            await self.fetch_qq(r, identity, force=force)
                    else:
                        if initial:
                            self._waiting_qq = not a.no_qq and not a.session.demo
                            self.qq_note = "QQ 尚未连接，连接后自动补查" if self._waiting_qq else "本次未启用 QQ 补查"
                        self.wake.clear()
                else:
                    self.qq_note = "本机收件已关闭"
                    wx_checked = False
                    self.last_epoch = None
                    self.wake.clear()
            except (RuntimeError, ValueError, OSError, TypeError) as exc:
                self.qq_incomplete = True
                self.qq_note = "QQ 历史未核实，将保留原补收进度"
                a.log("历史同步未完成，可重试 · " + type(exc).__name__)
                a.faults.notice("历史同步", exc)
            if initial and not a.closing:
                self.scanned = True
                a.mail._signal.set()
                a.rev += 1
            try:
                await asyncio.wait_for(self.wake.wait(), 2)
            except TimeoutError:
                pass

    async def _wait_qq(self):
        a = self.app
        if a.no_qq or a.session.demo or a.mail.qq_connected() or not a.session.qq_task:
            return
        try:
            await asyncio.wait_for(a.session.qq_checked.wait(), 10)
        except TimeoutError:
            pass  # 不让离线账号阻塞微信与本机已收录的待办。

    async def _check_wx(self, *, check_current):
        joined = self.wx_lock.locked()
        async with self.wx_lock:
            if joined:
                return
            try:
                await self.restore_wx(check_current=check_current)
            except (RuntimeError, ValueError, OSError) as exc:
                self.wx_note = "微信历史未能核对 · " + str(exc)[:120]
                self.app.faults.notice("微信历史读取", exc)
                self.app.rev += 1

    async def catch_up(self, channel=None, *, force=False):
        """对话补查可越过同一连接已查过的标记，正在执行的同一轮只等一次。"""
        a = self.app
        if not a.mail.collect:
            return ["本机收件已关闭，未读取客户端。"]
        notes = []
        if channel != "微信":
            if force:
                if (not a.no_qq and not a.session.demo and not a.mail.qq_connected()
                        and a.session.qq_task and a.session.qq_checked.is_set()):
                    a.session.request_qq_check()
                await self._wait_qq()
            r = a.session.qq
            if not a.session.demo and a.mail.qq_connected():
                identity = (r, r.chat.self_id, r.chat.connection_epoch)
                try:
                    await self.fetch_qq(r, identity, force=force and not self.startup_pending)
                except (RuntimeError, ValueError, OSError, TypeError) as exc:
                    self.qq_incomplete = True
                    self.qq_note = "QQ 历史未核实，已保留补收进度"
                    a.faults.notice("历史同步", exc)
                notes.append(self.qq_note)
            else:
                notes.append("QQ 尚未连接，无法确认关闭期间的全部消息。")
        if channel != "QQ" and force:
            if not self.startup_pending or self.wx_lock.locked():
                await self._check_wx(check_current=True)
            notes.append(self.wx_note)
        return notes

    async def fetch_qq(self, r, identity, *, force=False):
        joined = self.sync_lock.locked()
        async with self.sync_lock:
            if self.completed_epoch != identity or (force and not joined):
                self.completed_epoch = None
                await self._fetch_qq(r,identity)

    async def _fetch_qq(self, r, identity):
        a = self.app

        def alive():
            return (
                a.mail.collect
                and a.session.started
                and not a.closing
                and a.session.qq is r
                and a.mail.qq_connected()
                and (r, r.chat.self_id, r.chat.connection_epoch) == identity
            )

        if not alive():
            return
        self.qq_note = "正在读取账号的会话历史"
        a.rev += 1
        try:
            targets, issues = await self.reader.targets(r.gateway, r.chat.policy)
            count, incomplete = await self._scan_qq(r, targets, alive)
            if not alive():
                return
            self.qq_incomplete = bool(incomplete or issues or not targets)
            self.qq_note = f"核对了 {len(targets)} 个 QQ 会话，"
            if self.qq_incomplete:
                self.qq_note += f"已补收 {count} 条。" if targets else "未能确认收件范围。"
            else:
                self.qq_note += f"补收 {count} 条。" if count else "本轮没有新收件。"
            if incomplete:
                self.qq_note += f"其中 {incomplete} 个会话的历史未完全核实。"
            if issues:
                self.qq_note += "部分范围未核实。" + "、".join(issues)
            self.completed_epoch = identity
        finally:
            if not alive():
                self.qq_incomplete = True
                self.qq_note = "QQ 连接已变化，未核实的历史将在连接后继续补查。"
            a.mail.refresh(tasks=False)

    async def _scan_qq(self, runtime, targets, alive):
        """仅重叠不同会话的只读等待。同一会话落盘后才能再入队，保留批次启动间隔。"""
        work = deque(targets)
        total = len(work)
        checked = added = incomplete = 0
        cycle_start = time.time()
        next_start = last_refresh = time.monotonic()
        pacing = asyncio.Lock()
        mail = self.app.mail

        async def worker():
            nonlocal total, checked, added, incomplete, next_start, last_refresh
            while work and alive():
                target, name = work.popleft()
                async with pacing:
                    delay = next_start - time.monotonic()
                    if delay > 0:
                        await asyncio.sleep(delay)
                    if not alive():
                        return
                    next_start = time.monotonic() + QQ_SCAN_SPACING
                progress = SyncProgress(cycle_start)
                n = await self.reader.sync(runtime.gateway, runtime.chat.self_id, target, name,
                                           alive, progress=progress)
                if not alive():
                    return
                if progress.again:
                    work.append((target, name))
                    total += 1
                elif not progress.complete:
                    incomplete += 1
                checked += 1
                added += n
                self.qq_note = f"QQ 已核对 {checked}/{total} 批，补收 {added} 条"
                if n:
                    mail._signal.set()
                if time.monotonic() - last_refresh >= 1:
                    mail.refresh(tasks=False)
                    last_refresh = time.monotonic()

        workers = [asyncio.create_task(worker()) for _ in range(min(total, QQ_SCAN_WORKERS))]
        try:
            await asyncio.gather(*workers)
        finally:
            # 有一个读取异常、用户暂停或切换账号时，不留下仍能写入收件库的子任务。
            for task in workers:
                task.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
        return added, incomplete

    async def restore_wx(self, *, check_current=False):
        a = self.app
        bind = a.prefs.get("wx_binding", {})
        remembered = [
            b for b in a.prefs.get("wx_history_bindings", []) if b.get("profile") == a.mail.wx_profile
        ]
        if bind and bind.get("profile") == a.mail.wx_profile and bind not in remembered:
            remembered.append(bind)
        if not remembered:
            if check_current and a.tools.wechat.window:
                await self.wx_history()
            else:
                self.wx_note = "微信尚未绑定可读取的会话。"
            return
        windows = await a.tools.wechat.windows()
        unresolved = 0
        for b in remembered:
            if a.mail.wx_profile != b["profile"] or not a.mail.collect:
                return
            same = [
                w
                for w in windows
                if (w.pid, w.hwnd, chat_title(w.title)) == (b.get("pid"), b.get("hwnd"), b.get("target"))
            ]
            if len(same) != 1:
                unresolved += 1
                scope = ("微信", b["profile"], "current", b["target"])
                prev = a.mail.db.cursor(*scope) or {"baseline": 0, "anchor": ""}
                a.mail.db.progress(
                    *scope,
                    b["target"],
                    prev["baseline"],
                    prev["anchor"],
                    "窗口已关闭或微信已重启，未确认；需用原账号重绑",
                )
                continue
            live = a.tools.wechat
            if live.window and live.window.pid == same[0].pid and live.window.hwnd == same[0].hwnd:
                if check_current:
                    await self.wx_history()
            elif b == bind and not live.window:
                await a.bind_wechat(same[0], a.mail.wx_profile, remember=False)
            else:
                # 以前绑定的其他窗口只读补收，不能改变当前微信发件目标。
                reader = WeChatDesktop()
                try:
                    await reader.bind(same[0])
                    await self.wx_history(reader)
                except (OSError, ValueError, RuntimeError):
                    unresolved += 1
                    scope = ("微信", b["profile"], "current", b["target"])
                    prev = a.mail.db.cursor(*scope) or {"baseline": 0, "anchor": ""}
                    a.mail.db.progress(
                        *scope,
                        b["target"],
                        prev["baseline"],
                        prev["anchor"],
                        "未能读取聊天列表，完整性未确认",
                    )
        if unresolved:
            self.wx_note = f"{unresolved} 个已绑定微信会话未能读取。请在原账号打开独立窗口并重绑。"
        a.mail.refresh(tasks=False)

    async def wx_history(self, reader=None):
        a = self.app
        wx = reader or a.tools.wechat
        if not wx.window or not a.mail.collect:
            return
        scope = ("微信", a.mail.wx_profile, "current", wx.target)
        # UIA 没有跨客户端进程稳定的消息 ID。只在唯一、连续的上下文中复用已有记录。
        old = a.mail.db.session_tail(*scope)
        generation = wx.generation
        prev = a.mail.db.cursor(*scope)
        anchor = prev["anchor"] if prev else ""
        since = prev["baseline"] if anchor else a.mail.db.review_floor(*scope[:2])
        rows = await wx.history(since=since,anchor=anchor)
        if not a.mail.collect or generation != wx.generation or scope[1] != a.mail.wx_profile:
            return
        row_keys = {r["remote_id"] for r in old}
        old_text = [r["text"] for r in old]
        new_text = [r[1] for r in rows]
        overlap = {}
        if old and not any(k in row_keys for k, _, _ in rows):
            old_pairs = Counter(zip(old_text, old_text[1:]))
            new_pairs = Counter(zip(new_text, new_text[1:]))
            for block in SequenceMatcher(None, old_text, new_text, autojunk=False).get_matching_blocks():
                if block.size < 2:
                    continue
                if not any(
                    old_pairs[(new_text[i], new_text[i + 1])]
                    == new_pairs[(new_text[i], new_text[i + 1])]
                    == 1
                    for i in range(block.b, block.b + block.size - 1)
                ):
                    continue
                for j in range(block.size):
                    overlap[block.b + j] = old[block.a + j]["remote_id"]
        count = 0
        with a.mail.db.db() as connection:
            times = getattr(wx, "history_times", {})
            times = times if isinstance(times,dict) else {}
            positions = [i for i,(k,_,_) in enumerate(rows) if anchor and (k==anchor or overlap.get(i)==anchor)]
            last_index = positions[0] if len(positions)==1 else None
            unknown = 0
            for idx, (key, text, direction) in enumerate(rows):
                if idx not in overlap:
                    sent_stamp = times.get(key)
                    eligible = sent_stamp is not None or last_index is not None and idx>last_index
                    rid = a.mail.db.append(*scope, wx.target, "", key, text, time.time(), direction,
                                           False, origin="history", connection=connection,
                                           reviewable=eligible, sent_stamp=sent_stamp)
                    count += rid is not None
                    unknown += int(rid is not None and not eligible)
        reached = last_index is not None
        self.wx_note = f"微信本次补收 {count} 条。" + (
            "已找到上次记录。客户端只公开了可读取的文字。"
            if reached
            else "未能确认完整时段，只收录客户端公开的记录。"
        )
        if overlap:
            self.wx_note += " 已按相邻原文去重，跨窗口的消息编号无法验证。"
        if unknown:
            self.wx_note += f" {unknown} 条历史缺少可核验日期或上次位置，仅归档。"
        last = overlap.get(len(rows) - 1, rows[-1][0]) if rows else anchor
        if anchor and not reached:
            last = anchor
        end = prev["baseline"] if prev and anchor and not reached else time.time()
        a.mail.db.progress(*scope, wx.target, end, last, self.wx_note)
        a.mail.refresh(tasks=False)
        if count:
            a.mail._signal.set()
