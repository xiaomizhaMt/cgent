"""桌面消息恢复的生命周期。与实时接收、自动回复和待办模型互相独立。"""

import asyncio
import time
from difflib import SequenceMatcher
from collections import Counter
from .adapters.mail_history import QQHistory
from .adapters.wechat_desktop import chat_title, WeChatDesktop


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
        self.completed_epoch = None

    def start(self):
        self.last_epoch = None
        self.completed_epoch = None
        if not self.worker or self.worker.done():
            self.worker = asyncio.create_task(self._loop())
            self.app.faults.watch(self.worker, "历史同步")

    async def stop(self):
        if self.worker:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
        self.worker = None

    async def _loop(self):
        a = self.app
        wx_checked = False
        last_wx_check = 0
        while a.session.started and not a.closing:
            try:
                if a.mail.collect:
                    if (
                        not wx_checked
                        or self.wake.is_set()
                        or (not a.tools.wechat.window and time.monotonic() - last_wx_check > 30)
                    ):
                        last_wx_check = time.monotonic()
                        try:
                            await self.restore_wx(check_current=self.wake.is_set())
                        except (RuntimeError, ValueError, OSError) as exc:
                            self.wx_note = "微信历史未能核对 · " + str(exc)[:120]
                            a.faults.notice("微信历史读取", exc)
                            a.rev += 1
                        wx_checked = True
                    r = a.session.qq
                    if r and r.chat and r.chat.connected and not a.session.demo:
                        identity = (r, r.chat.self_id, r.chat.connection_epoch)
                        if identity != self.last_epoch or self.wake.is_set():
                            force = self.wake.is_set()
                            self.wake.clear()
                            self.last_epoch = identity
                            await self.fetch_qq(r, identity, force=force)
                    elif self.wake.is_set():
                        self.wake.clear()
                else:
                    self.qq_note = "本机收件已关闭"
                    wx_checked = False
                    self.last_epoch = None
                    self.wake.clear()
            except (RuntimeError, ValueError, OSError, TypeError) as exc:
                a.log("历史同步未完成，可重试 · " + type(exc).__name__)
                a.faults.notice("历史同步", exc)
            try:
                await asyncio.wait_for(self.wake.wait(), 2)
            except TimeoutError:
                pass

    async def catch_up(self):
        r = self.app.session.qq
        if (not self.app.mail.collect or self.app.session.demo or not r or not r.chat or
                not r.chat.connected or not self.worker):
            return
        identity = (r,r.chat.self_id,r.chat.connection_epoch)
        async with self.sync_lock:
            if self.completed_epoch != identity:
                await self._fetch_qq(r,identity)

    async def fetch_qq(self, r, identity, *, force=False):
        async with self.sync_lock:
            if force or self.completed_epoch!=identity:
                await self._fetch_qq(r,identity)

    async def _fetch_qq(self, r, identity):
        a = self.app
        count = 0

        def alive():
            return (
                a.mail.collect
                and a.session.started
                and not a.closing
                and a.session.qq is r
                and r.chat.connected
                and (r, r.chat.self_id, r.chat.connection_epoch) == identity
            )

        if not alive():
            return
        self.qq_note = "正在读取账号的会话历史"
        a.rev += 1
        targets, issues = await self.reader.targets(r.gateway, r.chat.policy)
        last_refresh = time.monotonic()
        try:
            work = list(targets)
            cycle_start = time.time()
            for idx, (target, name) in enumerate(work):
                if not alive():
                    return
                key = ("QQ", str(r.chat.self_id), target.kind, str(target.number))
                before_page = self.reader.db.scan_page(key)
                added = await self.reader.sync(r.gateway, r.chat.self_id, target, name, alive)
                after_page = self.reader.db.scan_page(key)
                if after_page and after_page != before_page:
                    work.append((target,name))
                elif before_page and not after_page and before_page["upper"] < cycle_start:
                    # 若重开时先续完了旧分页，再从旧上界补到本次上线。
                    work.append((target,name))
                count += added
                self.qq_note = f"QQ 历史已核对 {idx + 1} 批，本轮补收 {count} 条"
                if added:
                    a.mail._signal.set()
                if time.monotonic() - last_refresh >= 1:
                    a.mail.refresh(inbox_only=True)
                    last_refresh = time.monotonic()
                await asyncio.sleep(0.07)
            self.qq_note = f"已检查允许范围内 {len(targets)} 个 QQ 会话，补收 {count} 条。" + (
                "；".join(issues) if issues else "逐会话完整性见下方。"
            )
            if alive() and not issues:
                self.completed_epoch = identity
        finally:
            a.mail.refresh(inbox_only=True)

    async def restore_wx(self, *, check_current=False):
        a = self.app
        bind = a.prefs.get("wx_binding", {})
        remembered = [
            b for b in a.prefs.get("wx_history_bindings", []) if b.get("profile") == a.mail.wx_profile
        ]
        if bind and bind.get("profile") == a.mail.wx_profile and bind not in remembered:
            remembered.append(bind)
        if not remembered:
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
        a.mail.refresh(inbox_only=True)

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
        a.mail.refresh(inbox_only=True)
        if count:
            a.mail._signal.set()
