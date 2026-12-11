"""本机单一对话的控制器。后台循环串行处理有副作用的动作，消息通道没有桌面权限。"""

import asyncio
from collections import deque
from datetime import datetime
from dataclasses import replace
import re
import sqlite3
from pathlib import Path
from .agenda import calendar_file
from .desktop_recovery import MailRecovery
from .desktop_schedule import ScheduleDesk
from .application.schedules import schedule_request
from .desktop_delivery import Delivery

from .application.desktop import Source
from .application.desktop_intent import dispatch, setting_request
from .application.file_lookup import explicit_path, file_query
from .application.inbox_query import inbox_query
from .activity import RunActivity, observer, step
from .desktop_runtime import DesktopSession
from .desktop_tools import WorkTools
from .desktop_models import ModelPanel
from .desktop_mail import MailDesk
from .adapters.provider_vault import ProviderVault
from .adapters.assistant_accounts import account_choices
from .adapters.desktop_qq_accounts import DesktopQQAccounts, local_client
from .adapters.assistant_store import DesktopStore
from .adapters.conversation_store import ConversationJournal
from .application.conversation_memory import ConversationMemory, Recall


class Controller:
    def __init__(self, cfg, *, demo=False, no_qq=False, store=None):
        self.cfg, self.no_qq = cfg, no_qq
        self.store = store or DesktopStore(cfg.PROJECT_DIR / ".assistant-runtime")
        self.prefs = self.store.load("preferences", {})
        self.journal = ConversationJournal(self.store.root)
        self.memory = ConversationMemory(self.journal)
        self.memory_enabled = self.prefs.get("memory_enabled", True) is True
        self.memory_status = self.journal.info()
        self.memory_issue = ""
        self.history = self.journal.latest()
        self.logs = deque(maxlen=100)
        self.providers = ProviderVault(self.store.root)
        self.session = DesktopSession(
            cfg,
            self.log,
            self.received,
            demo=demo,
            reply_persona=self.store.reply_persona,
            vault=self.providers,
        )
        self.tools = WorkTools(cfg, headless=demo)
        self.models = ModelPanel(self)
        self.choices = account_choices(cfg)
        self.account = next(
            (
                x
                for x in self.choices
                if x[0] == self.prefs.get("account") and x[1] == self.prefs.get("endpoint")
            ),
            self.choices[0] if self.choices else (cfg.EXPECTED_SELF_ID, cfg.ONEBOT_WS_URL),
        )
        self.auto_reply = self.prefs.get("auto_reply", False) is True
        self.qq_pinned = self.prefs.get("qq_account_mode") == "pinned"
        self.session.configure_qq = self._configure_qq
        self.rev = 0
        self.gate = asyncio.Lock()
        self.active = None
        self.active_action = ""
        self.watcher = None
        self.closing = False
        self.busy = ""
        self.mail = MailDesk(self)
        self.recovery = MailRecovery(self)
        self.schedules = ScheduleDesk(self)
        self.delivery = Delivery(self)
        self.api_history = []
        self.live_run = None
        self.mail.refresh()
        self.latest_draft = next((m["text"] for m in reversed(self.history) if m.get("kind") == "answer"), "")

    def log(self, msg):
        self.logs.append(str(msg)[:600])
        self.rev += 1

    def received(self, event):
        try:
            return self.mail.receive_qq(event)
        except (OSError, sqlite3.Error) as exc:
            self.log("本机收件保存失败 · " + type(exc).__name__)

    def add(self, kind, text):
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        rid = self.journal.append(kind, text, stamp)
        self.history = (self.history + [dict(id=rid, kind=kind, text=text, time=stamp)])[-120:]
        self.memory_status["total"] += 1
        self.rev += 1
        return rid

    async def _recall(self, before, text, *, force=False, extra_chars=0, vision=False):
        cfg = self.cfg
        window, output = self.session.external_context or (cfg.NUM_CTX, cfg.NUM_PREDICT)
        chat_room = (window - output) // 4 - len(cfg.SYSTEM_PROMPT) - len(text) - extra_chars - 300
        if vision:
            # 视觉后端有独立的 8192 窗口，近期文字与摘要另设上限，给像素留空间。
            chat_room = min(chat_room, 2500)
        if self.memory_enabled:
            previous = self.busy
            self.busy = "整理对话记忆"
            try:
                changed = await self.memory.compact(
                    self.session.service or self.session.owned_service or self.session.client,
                    before,
                    context_size=window,
                    history_budget=max(0, chat_room),
                    force=force,
                    max_batches=5 if force else 2,
                )
                if changed:
                    self.memory_status = self.journal.info()
                    self.log(f"记忆已更新 · 本次整理 {changed} 批，原文仍保留在本机。")
                self.memory_issue = ""
            except (RuntimeError, TimeoutError, OSError, ValueError, sqlite3.Error) as exc:
                self.memory_status = self.journal.info()  # 本次可能已成功提交前一批。
                self.memory_issue = "本次记忆整理未完成，已保存的摘要和待整理原文均保留。下次生成时重试。"
                self.log(self.memory_issue + f"（{type(exc).__name__}）")
            except asyncio.CancelledError:
                self.memory_status = self.journal.info()
                raise
            finally:
                self.busy = previous
        return self.memory.recall(before, max(0, chat_room), enabled=self.memory_enabled)

    def settings(self, **values):
        updated = {**self.prefs, **values}
        self.store.save("preferences", updated)
        self.prefs = updated
        self.rev += 1

    def _configure_qq(self, runtime):
        if self.cfg.ONEBOT_TOKEN_SOURCE != "snowluma":
            return
        def candidates():
            self.choices = account_choices(self.cfg)
            return self.choices
        def preferred():
            return (self.account if self.qq_pinned or self.prefs.get("account") else None, self.qq_pinned)
        def selected(account):
            changed = self.account != account
            if changed:
                self.tools.plans.clear()
                self.delivery.batch = ""
                self.auto_reply = False
                runtime.chat.pause()
            runtime.chat.policy = replace(runtime.chat.policy, expected_self_id=account[0])
            self.account = account
            if changed or self.prefs.get("account") != account[0] or self.prefs.get("endpoint") != account[1]:
                self.settings(account=account[0],endpoint=account[1],auto_reply=self.auto_reply)
            if changed: self.mail.refresh()
        gateway=DesktopQQAccounts(candidates,preferred,lambda a:local_client(self.cfg,a),selected)
        runtime.gateway=runtime.chat.sender=gateway

    def retry_qq(self):
        if self.no_qq: return "本次以不连接 QQ 的模式启动。正常打开 Cgent 后会自动连接。"
        if self.mail.qq_connected(): return self.session.snapshot()[1]
        self.session.qq_wake.set()
        if self.session.qq: self.session.qq.retry_connection()
        return "正在检测已登录的 QQ。接口就绪后会自动连接；自动回复开关保持原状。"

    async def start(self):
        if self.closing:
            raise ValueError("正在停止。")
        await self.session.start(
            self.account, auto_reply=self.auto_reply, auto_attach=True, use_qq=not self.no_qq
        )
        self.mail.start()
        self.recovery.start()
        self.schedules.start()
        self.rev += 1

    async def stop(self):
        self.closing = True
        current = self.active
        try:
            if current and current is not asyncio.current_task() and not current.done():
                current.cancel()
                await asyncio.gather(current, return_exceptions=True)
            if self.watcher:
                self.watcher.cancel()
                await asyncio.gather(self.watcher, return_exceptions=True)
                self.watcher = None
            async with self.gate:
                try:
                    await self.schedules.stop()
                    await self.recovery.stop()
                    await self.mail.stop()
                    await self.tools.close()
                finally:
                    await self.session.stop()
        finally:
            self.busy = ""
            self.closing = False
            self.rev += 1

    def snapshot(self):
        model, qq, url = self.session.snapshot()
        return dict(
            started=self.session.started,
            model=model,
            qq=qq,
            qqConnected=self.mail.qq_connected(),
            qqEnabled=not self.no_qq,
            webui=url,
            account=str(self.account[0] or ""),
            accounts=[
                {"account": str(a or ""), "port": u.rsplit(":", 1)[-1].rstrip("/")} for a, u in self.choices
            ],
            accountIndex=self.choices.index(self.account) if self.account in self.choices else -1,
            autoReply=self.auto_reply,
            qqPinned=self.qq_pinned,
            logs=list(self.logs),
            inbox=self.mail.items,
            todos=self.mail.todos,
            pendingMail=self.mail.remaining,
            triageStatus=self.mail.status,
            autoTriage=self.mail.auto_tasks,
            collectMail=self.mail.collect,
            coverage=self.mail.coverage,
            recoveryNotes=[self.recovery.qq_note, self.recovery.wx_note],
            agenda=self.mail.agenda,
            candidates=self.mail.candidates,
            wxAutoReply=self.mail.wx_auto,
            wxProfile=self.mail.wx_profile,
            provider=self.providers.view(),
            messageReplyPreset=self.prefs.get("message_reply_preset", ""),
            systemPrompt=self.cfg.SYSTEM_PROMPT,
            liveRun=self.live_run.view(live=True) if self.live_run else None,
            schedules=self.schedules.view(),
            history=self.history,
            source=self.tools.source.title if self.tools.source else "",
            mode=self.prefs.get("mode", "full"),
            corner=self.prefs.get("corner", "br"),
            sidebarCollapsed=self.prefs.get("sidebar_collapsed", False) is True,
            busy=self.busy,
            wx=self.tools.wechat.target,
            vision=self.tools.vision.ready(),
            memory={**self.memory_status, "enabled": self.memory_enabled, "warning": self.memory_issue},
            rev=self.rev,
        )

    async def _send(self, instruction):
        msg = dispatch(instruction, self.latest_draft)
        if msg is None:
            if re.match(r"^(?:请|请帮我|帮我)?(?:用)?(?:QQ|微信)?(?:发给|发送给)", instruction, re.I):
                raise ValueError(
                    "请写明收件人和正文，例如“发给 QQ 123456789：明天见”。微信请使用已绑定的会话名。"
                )
            return None
        if msg.channel == "qq":
            # 写作期间重连或换号时不能把一条旧授权套到不同的发件身份上。
            identity = self.session.identity()
            if msg.kind == "named":
                candidates = [
                    r
                    for r in self.mail.db.targets_named(self.mail.scopes(), msg.target)
                    if r["channel"] == "QQ"
                ]
                if len(candidates) != 1:
                    raise ValueError("没有唯一匹配的 QQ 会话，请指定 QQ 号或群号。")
                msg = replace(msg, kind=candidates[0]["kind"], target=candidates[0]["target"])
        else:
            wx = self.tools.wechat
            if wx.target != msg.target or not wx.window:
                raise ValueError("请先绑定指名的微信聊天窗口。")
            wx_generation = wx.generation
        body = msg.body
        if msg.compose:
            rows = self.mail.db.target_history(
                self.mail.scopes(),
                "QQ" if msg.channel == "qq" else "微信",
                msg.kind if msg.channel == "qq" else "current",
                msg.target,
            )
            if "以对方最近来信为依据" in body and not rows:
                raise ValueError("没有该会话的来信上下文。请指明要回复的内容。")
            body = await self.mail.draft(body, rows)
        if msg.channel == "wechat":
            if wx.generation != wx_generation:
                raise ValueError("微信绑定已变化，本次未发送。")
            if self.cfg.DRY_RUN:
                return "微信仅预览，未发送。\n" + body

            async def deliver():
                if wx.generation != wx_generation or wx.target != msg.target:
                    raise ValueError("微信会话已变化，请重新核对。")
                return await self.tools.wechat.send(msg.target, body)

            with step("发送微信消息"):
                result = await deliver()
            return f"微信 · {msg.target}\n{result}"
        box = self.session.outbox
        if box is None or self.session.identity() != identity:
            raise ValueError("发送前 QQ 身份已变化，请重新下达指令。")
        draft = box.prepare(msg.kind, msg.target, body)
        with step("预览 QQ 消息" if box.dry_run else "发送 QQ 消息"):
            receipt = await box.confirm(draft)
        return (
            f"{'预览' if box.dry_run else '已发送'} · QQ {draft.account} → {draft.target}\n{body}\n{receipt}"
        )

    async def turn(self, text):
        text = text.strip()
        if not text or len(text) > 5000:
            raise ValueError("请输入 1～5000 个字符。")
        before = self.add("user", text)
        if self.tools.images:
            imgs = self.tools.images[:]
            if self.live_run:
                self.live_run.image_count = len(imgs)
                self.live_run.images = [
                    dict(name=i.name, preview=i.preview)
                    for i in imgs
                    if isinstance(getattr(i, "preview", None), str)
                ]
            recall = await self._recall(before, text, vision=True)
            with step("查看图片"):
                answer = await self.tools.vision.describe(imgs, text, recall.history, memory=recall.summary)
            del self.tools.images[: len(imgs)]
            if self.session.started:
                self.latest_draft = answer
                self.add("answer", answer)
            return {"message": answer, "imagesConsumed": True}
        if re.fullmatch(r"(?:请|帮我|请帮我)?(?:自动)?(?:重新)?(?:连接|连上|接入)(?:我(?:当前)?(?:已)?登录的|我现在登录的|我的)?\s*QQ(?:账号)?[。！! ]*",text,re.I):
            result=self.retry_qq()
            self.add("tool",result)
            return {"message":result}
        attachment = self.delivery.parse(text)
        if attachment:
            query, who, channel = attachment
            choices = await self.delivery.candidates(who, query, channel)
            self.add("tool", "请在消息页核对发件账号、收件人和附件。")
            return {"panel": "messages", "delivery": choices, "who": who, "query": query}
        sent = await self._send(text)
        if sent is not None:
            if isinstance(sent, dict):
                return sent
            self.add("tool", sent)
            return {"message": sent}
        setting = setting_request(text)
        if setting:
            return self.tools.settings_plan(*setting)
        evidence = re.fullmatch(
            r"(?:请|帮我)?(?:查看|打开|追溯)?(?:待办|事项|提醒)\s*#?(\d+)(?:的)?(?:原文|来源|资料)?", text
        )
        if evidence:
            return {"panel": "messages", "task": self.mail.db.details(self.mail.scopes(), int(evidence[1]))}
        if text in {"/定时", "查看定时任务", "我的定时任务"}:
            return {"panel": "schedules"}
        if schedule_request(text):
            with step("用本地模型安排定时任务"):
                job = await self.schedules.create(text)
            result = f"已安排「{job['title']}」，下次运行于 {datetime.fromtimestamp(job['next']):%Y-%m-%d %H:%M}。可在「定时任务」查看或暂停。"
            self.add("tool", result)
            return {"message": result}
        query = inbox_query(text)
        if query:
            with step(
                "查询本机收件记录", (query.channel or "QQ 和微信") + " · " + (query.period or "所有日期")
            ):
                result = await self.mail.lookup(query)
            self.add("tool", result)
            return {"message": result}
        full_path = explicit_path(text)
        if full_path:
            opened = await self.tools.open_file(path=self.tools.finder.explicit_file(full_path))
            self.add("tool", "已读取 " + full_path + "，可以就这份文件提问。")
            return {"openedFile": opened}
        lookup = file_query(text)
        if lookup is not None:
            if not lookup.query:
                self.add("tool", "请输入文件名或关键词，例如“帮我找桌面上的实验报告文件”。")
                return {"panel": "files"}
            with step("查找本机文件", lookup.query):
                found = await self.tools.find(lookup.query, lookup.scope)
            files = found["items"]
            report = f"查找“{lookup.query}” · {'、'.join(found['locations'])}，找到 {found['total']} 个匹配。"
            if found["partial"] or found["unreadable"]:
                report += " 有位置未查完或无法访问，可指定更小的范围。"
            if (
                lookup.read
                and len(files) == 1
                and found["total"] == 1
                and not (found["partial"] or found["unreadable"])
                and files[0]["readable"]
            ):
                opened = await self.tools.open_hit(files[0]["key"])
                self.add("tool", report + " 已读取 " + opened["path"] + "，可以就这份文件提问。")
                return {"fileLookup": found, "openedFile": opened}
            self.add(
                "tool",
                report + (" 可在文件页选择要打开的路径。" if files else " 可更换关键词或选择其他磁盘。"),
            )
            return {"fileLookup": found, "panel": "files"}
        if text.startswith(("/打开网页 ", "/浏览 ")):
            page = await self.tools.browser.open(text.split(maxsplit=1)[1])
            self.add("tool", "已打开网页 · " + page["title"])
            return {"page": page}
        if text == "/文件":
            return {"panel": "files"}
        if text == "/窗口":
            return {"panel": "desktop"}
        # 显式本机指令可以直接调用面板同一套工具。目标窗口仍由用户选择。
        if text.startswith(("点击网页里的", "点击网页上的", "点击网页中", "填写网页里的", "填写网页中的")):
            page = await self.tools.browser.state()
            idx = await self.session.editor.suggest_control(text, page["controls"])
            value = text.partition("为")[2] if text.startswith("填写") else ""
            if text.startswith("填写") and not value:
                raise ValueError("填写指令请写明“为”以及内容。")
            return self.tools.browser_plan(idx, value)
        if text.startswith(("点击窗口里的", "点击窗口中的", "填写窗口里的", "填写窗口中的")):
            idx = await self.session.editor.suggest_control(text, [c.label for c in self.tools.controls])
            value = text.partition("为")[2] if text.startswith("填写") else ""
            if text.startswith("填写") and not value:
                raise ValueError("填写指令请写明“为”以及内容。")
            return self.tools.action_plan(idx, value)
        if text.startswith(("总结当前网页", "读取当前网页")) and self.tools.browser.page:
            page = await self.tools.browser.state()
            self.tools.source = Source(page["title"], page["text"], page.get("truncated", False))
        if text in ("打开文件夹", "浏览本地文件", "浏览文件"):
            return {"panel": "files"}
        if text in ("查看浏览器", "查看电脑窗口", "操作电脑"):
            return {"panel": "desktop"}
        if text.startswith("/search") or self.tools.source is None:
            model = self.session.answerer
            recall = (
                Recall("", list(self.api_history))
                if self.providers.remote
                else await self._recall(before, text)
            )
            reply = await model.answer(
                recall.history + [{"role": "user", "content": text}], text=text, memory=recall.summary
            )
            answer = reply.text
            if self.live_run and getattr(reply, "thinking", "") and not self.live_run.thought:
                self.live_run.thought = reply.thinking[-32000:]
        else:
            recall = (
                Recall("", list(self.api_history))
                if self.providers.remote
                else await self._recall(before, text, extra_chars=min(12000, len(self.tools.source.text)))
            )
            answer = await self.session.editor.compose(
                text, self.tools.source, memory=recall.summary, history=recall.history
            )
        self.latest_draft = answer
        if self.providers.remote:
            self.api_history = (
                self.api_history
                + [{"role": "user", "content": text}, {"role": "assistant", "content": answer}]
            )[-10:]
            room = max(0, (self.providers.remote.context - self.providers.remote.limit) // 3)
            while self.api_history and sum(len(m["content"]) for m in self.api_history) > room:
                del self.api_history[:2]
        self.add("answer", answer)
        return {"message": answer}

    async def _wechat_watch(self):
        try:
            while self.session.started and self.tools.wechat.window is not None:
                await asyncio.sleep(2.5)
                for key, text, direction, fresh in await self.tools.wechat.poll_rows():
                    self.mail.receive_wx(
                        key, text, direction, fresh=fresh, origin="live" if fresh else "history"
                    )
                    if fresh and self.mail.collect:
                        import time

                        wx = self.tools.wechat
                        self.mail.db.progress(
                            "微信",
                            self.mail.wx_profile,
                            "current",
                            wx.target,
                            wx.target,
                            time.time(),
                            key,
                            "已读取至本次可见消息",
                        )
        except (ValueError, OSError, RuntimeError) as exc:
            self.log("微信同步已停止 · " + str(exc))
            await self.mail.set_wechat_auto(False)
            self.tools.wechat.window = None
            self.tools.wechat.target = ""

    async def bind_wechat(self, window, label, *, remember=True):
        if not isinstance(label, str) or not label.strip() or len(label.strip()) > 60:
            raise ValueError("请输入微信账号本地名称（最多 60 字）。")
        if self.watcher:
            self.watcher.cancel()
            await asyncio.gather(self.watcher, return_exceptions=True)
        await self.mail.set_wechat_auto(False)
        wx = self.tools.wechat
        wx.window = None
        wx.target = ""
        await wx.bind(window)
        self.mail.wx_profile = label.strip()
        if remember:
            binding = {
                "profile": self.mail.wx_profile,
                "target": wx.target,
                "pid": window.pid,
                "hwnd": window.hwnd,
            }
            remembered = [
                b
                for b in self.prefs.get("wx_history_bindings", [])
                if (b.get("profile"), b.get("target")) != (binding["profile"], binding["target"])
            ]
            self.settings(
                wx_profile=self.mail.wx_profile,
                wx_binding=binding,
                wx_history_bindings=[*remembered, binding],
            )
        await self.recovery.wx_history()
        self.mail.refresh()
        self.watcher = asyncio.create_task(self._wechat_watch())

    async def execute(self, name, d):
        if name == "run_progress":
            return self.live_run.view(live=True) if self.live_run else None
        if name == "schedule_result":
            return self.schedules.event_result(d.get("id"), d.get("time"))
        if name == "state":
            return self.snapshot()
        if name == "sidebar":
            collapsed = d.get("collapsed")
            if type(collapsed) is not bool:
                raise ValueError("侧栏开关需要布尔值。")
            self.settings(sidebar_collapsed=collapsed)
            return self.snapshot()
        if name == "stop":
            await self.stop()
            return self.snapshot()
        if name == "cancel_job":
            if self.active:
                self.active.cancel()
            return None
        if self.closing:
            raise ValueError("正在停止。")
        if name == "archive":
            return await asyncio.to_thread(self.journal.search, d.get("query", ""), d.get("before"))
        if name == "archive_entry":
            return await asyncio.to_thread(self.journal.entry, d["id"])
        if name == "task_detail":
            return self.mail.db.details(self.mail.scopes(), d["id"])
        if name == "task_listing":
            return self.mail.db.tasks(self.mail.scopes(), -1, active=False)
        if name == "mail_source":
            return self.mail.db.source(self.mail.scopes(), d["id"])
        if name == "mail_search":
            return self.mail.db.search_mail(self.mail.scopes(), d.get("query", ""), d.get("before", 0))
        # 打开设置会自动扫描模型目录。紧接着点击的记忆动作应等扫描完成。
        wait_for_catalog = self.active_action == "model_view" and name in {
            "memory_toggle",
            "memory_compact",
            "archive_use",
            "system_preset",
            "clear",
        }
        if self.gate.locked() and not wait_for_catalog:
            raise ValueError("当前操作尚未结束。")
        async with self.gate:
            if self.closing:
                raise ValueError("正在停止。")
            self.active = asyncio.current_task()
            self.active_action = name
            self.busy = {"turn": "处理中", "switch_account": "正在连接账号", "start": "正在启动"}.get(
                name, ""
            )
            t = self.tools
            tool_names = {
                "find_files": "查找本机文件",
                "open_file": "读取文件",
                "open_hit": "读取选中文件",
                "schedule_create": "安排定时任务",
                "pointer": "预览窗口操作",
                "browser_act": "准备网页操作",
                "suggest": "选择窗口控件",
                "shot": "读取窗口截图",
                "browser_open": "打开网页",
                "screenshot": "截取窗口",
                "capture": "读取窗口",
                "confirm": "执行已确认的操作",
                "review_tasks": "整理收件待办",
                "edit_draft": "拟写文档修改",
                "mail_draft": "拟写消息",
                "memory_compact": "整理对话记忆",
            }
            trace = (
                RunActivity(tool_names.get(name, "处理本轮请求"))
                if name == "turn" or name in tool_names
                else None
            )
            token = observer.set(trace.event if trace else None)
            if trace:
                self.live_run = trace
            start_id = self.history[-1]["id"] if self.history else 0
            status = "done"
            if name in tool_names:
                trace.event("step", dict(key="action", label=tool_names[name]))
            try:
                if name == "start":
                    await self.start()
                    return self.snapshot()
                if name == "schedule_create":
                    return await self.schedules.create(d.get("text"))
                if name == "schedule_action":
                    await self.schedules.action(d.get("id"), d.get("op"))
                    return self.schedules.view()
                if name == "provider_save":
                    result = self.providers.configure(d)
                    self.api_history = []
                    return result
                if name == "provider_test":
                    if not self.providers.remote:
                        raise ValueError("请先保存并选择第三方 API。")
                    from .contracts import GenerationOptions

                    await self.providers.remote.generate(
                        [{"role": "user", "content": "Reply OK."}], GenerationOptions(max_tokens=24)
                    )
                    return "已收到 " + self.providers.remote.model + " 的文本回复。"
                if name == "model_view":
                    return await self.models.view()
                if name == "model_folder":
                    return await self.models.catalog(d["path"])
                if name == "model_read_ui":
                    return await self.models.read_ui(d["model"])
                if name == "model_apply":
                    return await self.models.apply(d)
                if name == "system_preset":
                    return self.models.save_prompt(d.get("text"))
                if name == "memory_toggle":
                    self.memory_enabled = d.get("enabled") is True
                    self.settings(memory_enabled=self.memory_enabled)
                    return self.snapshot()["memory"]
                if name == "clear":
                    self.journal.clear()
                    self.memory_status = self.journal.info()
                    self.memory_issue = ""
                    self.history = []
                    self.api_history = []
                    self.latest_draft = ""
                    t.source = None
                    t.images.clear()
                    t.plans.clear()
                    self.rev += 1
                    return None
                if not self.session.started:
                    raise ValueError("请先点击启动。")
                if name == "archive_use":
                    row = self.journal.entry(d["id"])
                    excerpt = d.get("selection") or row["text"]
                    if not isinstance(excerpt, str) or excerpt not in row["text"]:
                        raise ValueError("原文选段已失效，请重新打开记录。")
                    if len(excerpt) > 12000:
                        raise ValueError("这条原文较长，请先在原文中选中不超过 12000 个字符。")
                    # 明确选择的原话进入材料框，不转为待执行的聊天命令。
                    t.source = Source(f"历史原文 #{row['id']}", excerpt)
                    return {"title": t.source.title}
                if name == "turn":
                    return await self.turn(d.get("text", ""))
                if name == "memory_compact":
                    if not self.memory_enabled:
                        raise ValueError("请先开启对话记忆。")
                    before = self.history[-1]["id"] + 1 if self.history else 1
                    await self._recall(before, "", force=True)
                    return self.snapshot()["memory"]
                if name == "cancel_plan":
                    t.plans.clear()
                    return None
                if name == "confirm":
                    result = await t.confirm(d["token"])
                    self.add("tool", result["message"] if isinstance(result, dict) else str(result))
                    return result
                if name == "switch_account":
                    if d.get("automatic") is True:
                        self.qq_pinned = False
                        self.settings(qq_account_mode="auto")
                        return self.retry_qq()
                    acct = t.item(self.choices, d["index"])
                    if not acct[0]:
                        raise ValueError("此配置未指定账号。")
                    t.plans.clear()
                    if self.latest_draft:
                        self.log("已切换发件身份，请核对后续消息的收件人。")
                    if self.account != acct: self.auto_reply = False
                    self.qq_pinned = True
                    self.account = acct
                    self.settings(account=acct[0], endpoint=acct[1],qq_account_mode="pinned",auto_reply=self.auto_reply)
                    await self.session.change_account(acct, self.auto_reply, True)
                    self.mail.refresh()
                    return None
                if name == "qq_retry":
                    return self.retry_qq()
                if name == "auto_reply":
                    enable = d["enabled"] is True
                    self.session.toggle_reply(enable)
                    self.auto_reply = enable
                    self.settings(auto_reply=enable)
                    return None
                if name == "message_preset":
                    value = d.get("text")
                    if not isinstance(value, str) or len(value) > 2000:
                        raise ValueError("提示词最多 2000 个字符。")
                    self.settings(message_reply_preset=value.strip())
                    return True
                if name == "collect_mail":
                    self.mail.collect = d.get("enabled") is True
                    self.settings(collect_messages=self.mail.collect)
                    self.recovery.wake.set()
                    return None
                if name == "auto_tasks":
                    self.mail.auto_tasks = d.get("enabled") is True
                    self.settings(auto_inbox_tasks=self.mail.auto_tasks)
                    self.mail._signal.set()
                    return None
                if name == "review_tasks":
                    return await self.mail.review()
                if name == "retry_sync":
                    if not self.mail.collect:
                        raise ValueError("请先启用本机收件。")
                    self.recovery.wake.set()
                    return "已请求补收，逐会话进度见消息页。"
                if name == "resolve_change":
                    self.mail.db.resolve_change(self.mail.scopes(), d["mail"], d.get("task"))
                    self.mail.refresh()
                    return None
                if name == "task_edit":
                    self.mail.db.edit_task(
                        self.mail.scopes(),
                        d["id"],
                        **{k: d.get(k, "") for k in ("follow", "starts", "ends", "remind")},
                    )
                    self.mail.refresh()
                    return self.mail.db.details(self.mail.scopes(), d["id"])
                if name == "matched_resources":
                    obj = self.mail.db.details(self.mail.scopes(), d["id"])
                    return await self.tools.find(d.get("query") or obj["title"], "common")
                if name == "task_link_mail":
                    self.mail.db.link_source(self.mail.scopes(), d["id"], d["mail"])
                    return self.mail.db.details(self.mail.scopes(), d["id"])
                if name == "task_auto":
                    self.mail.db.resume_planning(self.mail.scopes(), d["id"])
                    self.mail.refresh()
                    self.mail._signal.set()
                    return self.mail.db.details(self.mail.scopes(), d["id"])
                if name in ("task_file", "task_url", "task_opened", "task_link_hit"):
                    if name == "task_opened" and not t.opened:
                        raise ValueError("尚未打开本机文件。")
                    self.mail.db.resource(
                        self.mail.scopes(),
                        d["id"],
                        "网页" if name == "task_url" else "文件",
                        d["url"]
                        if name == "task_url"
                        else str(t.opened.path)
                        if name == "task_opened"
                        else str(t.finder.resolve_hit(d["key"], readable=False))
                        if name == "task_link_hit"
                        else d["path"],
                    )
                    return self.mail.db.details(self.mail.scopes(), d["id"])
                if name == "task_open_resource":
                    obj = self.mail.db.details(self.mail.scopes(), d["id"])
                    resource = next((x for x in obj["resources"] if x["id"] == d["resource"]), None)
                    if not resource:
                        raise ValueError("本事项没有这份资料。")
                    if resource["kind"] == "网页":
                        return {"page": await t.browser.open(resource["location"])}
                    return {
                        "openedFile": await t.open_file(path=t.finder.explicit_file(resource["location"]))
                    }
                if name == "ics_save":
                    obj = self.mail.db.details(self.mail.scopes(), d["id"])
                    if obj["status"] != "open" or not obj["starts"] or not obj["ends"]:
                        raise ValueError("请先确认未完成事项的起止时间。")
                    file = Path(d["path"])
                    if file.suffix.lower() != ".ics":
                        file = file.with_suffix(".ics")
                    content = calendar_file([obj])

                    def write():
                        with file.open("xb") as f:
                            f.write(content)

                    async def export():
                        if self.mail.db.details(self.mail.scopes(), obj["id"]) != obj:
                            raise ValueError("事项发生变化，请重新预览。")
                        try:
                            await asyncio.to_thread(write)
                        except FileExistsError:
                            raise ValueError("该文件已存在，请选用新的日历文件名。") from None
                        return "已保存日历文件 " + str(file)

                    return t.plan(
                        "导出日历文件", f"{obj['title']}\n{obj['starts']} ～ {obj['ends']}\n{file}", export
                    )
                if name in ("delivery_find", "delivery_pick"):
                    return await self.delivery.candidates(
                        d["who"], d.get("query", ""), d.get("channel", ""), d.get("path")
                    )
                if name == "delivery_preview":
                    return await self.delivery.preview(d)
                if name == "complete_task":
                    self.mail.db.complete(self.mail.scopes(), d["id"])
                    self.mail.refresh()
                    return None
                if name == "mail_draft":
                    row = self.mail.db.source(self.mail.scopes(), d["id"])
                    return await self.mail.draft("请对所选这条来信拟一条回复。", [row])
                if name == "clear_mail":
                    scopes = self.mail.scopes()

                    async def clear_mail():
                        self.mail.db.clear(scopes)
                        self.mail.refresh()
                        return "已清空所选 QQ 账号和微信资料的本机收件及待办。"

                    return t.plan(
                        "清空本机消息记录",
                        "将清空当前 QQ 账号和微信资料的本机消息及待办。客户端内的聊天不会改变。",
                        clear_mail,
                    )
                if name == "wx_auto":
                    await self.mail.set_wechat_auto(d.get("enabled") is True)
                    return None
                if name == "qq_preview":
                    box = self.session.outbox
                    if box is None:
                        raise ValueError("QQ 尚未连接。")
                    draft = box.prepare(d["kind"], d["target"], d["text"])

                    async def confirm():
                        result = await box.confirm(draft)
                        return f"QQ {draft.account} → {draft.target} · {result}"

                    return t.plan(
                        "确认 QQ 消息", f"从 {draft.account} 发给 {draft.target}\n\n{draft.text}", confirm
                    )
                if name == "new_root":
                    return await asyncio.to_thread(t.files.select, d["path"])
                if name == "find_locations":
                    return t.finder.drives()
                if name == "find_files":
                    return await t.find(d.get("query", ""), d.get("scope", "common"))
                if name == "open_hit":
                    return await t.open_hit(d.get("key", ""))
                if name == "files":
                    return await t.list_files(d.get("rel", ""), d.get("offset", 0))
                if name == "open_file":
                    return await t.open_file(d["rel"])
                if name == "open_picked":
                    return await t.open_file(path=d["path"])
                if name == "paragraph":
                    return t.choose_paragraph(d["index"])
                if name == "edit_draft":
                    if not t.opened:
                        raise ValueError("请先打开文件。")
                    source = d["text"]
                    return await self.session.editor.compose(
                        d["instruction"], Source(t.opened.path.name, source[:12000], len(source) > 12000)
                    )
                if name == "write":
                    return t.save_plan(d["text"], overwrite=True)
                if name == "save_as":
                    return t.save_plan(d["text"], dest=d["path"], use_opened=d.get("edit", False))
                if name == "detach":
                    t.source = None
                    return None
                if name == "image":
                    return await t.attach_image(d["name"], d["data"])
                if name == "remove_image":
                    t.images.pop(t.item(list(range(len(t.images))), d["index"]))
                    return None
                if name == "windows":
                    return await t.refresh_windows()
                if name == "capture":
                    return await t.capture(d["index"])
                if name == "controls":
                    return await t.inspect(d["index"])
                if name == "screenshot":
                    return await t.screenshot(d["index"])
                if name == "pointer":
                    return t.pointer_plan(d["token"], d["x"], d["y"], d["action"])
                if name == "suggest":
                    return await self.session.editor.suggest_control(
                        d["instruction"], [x.label for x in t.controls]
                    )
                if name == "act":
                    return t.action_plan(d["index"], d.get("value", ""))
                if name == "browser_open":
                    return await t.browser.open(d["url"])
                if name == "browser_tabs":
                    return await t.browser.state()
                if name == "browser_switch":
                    return await t.browser.switch(d["index"])
                if name == "browser_act":
                    return t.browser_plan(d["index"], d.get("value", ""))
                if name == "page_source":
                    page = await t.browser.state()
                    if not page["text"]:
                        raise ValueError("没有可读页面。")
                    t.source = Source(page["title"], page["text"], page.get("truncated", False))
                    return {"title": page["title"]}
                if name == "wx_windows":
                    t.wechat_windows = await t.wechat.windows()
                    return [w.label for w in t.wechat_windows]
                if name == "wx_bind":
                    await self.bind_wechat(
                        t.item(t.wechat_windows, d["index"]), d.get("profile", self.mail.wx_profile)
                    )
                    return None
                if name == "wx_preview":
                    target = t.wechat.target
                    body = d["text"]
                    if not target:
                        raise ValueError("请先绑定微信聊天窗口。")
                    if d.get("target") and d["target"] != target:
                        raise ValueError("收件人与当前绑定的微信会话不一致，未创建发送预览。")
                    gen = t.wechat.generation

                    async def wx_send():
                        if t.wechat.generation != gen:
                            raise ValueError("微信绑定已变化，请重新预览。")
                        if self.cfg.DRY_RUN:
                            return "微信仅预览，未发送。"
                        return await t.wechat.send(target, body)

                    return t.plan("确认微信消息", target + "\n\n" + body, wx_send)
                if name == "settings_read":
                    return [
                        dict(key=k, name=v[0], min=v[1], max=v[2], value=t.settings.read(k))
                        for k, v in t.settings.SPECS.items()
                    ]
                if name == "setting":
                    return t.settings_plan(d["key"], d["value"])
                raise ValueError("未知的本地操作。")
            except asyncio.CancelledError:
                status = "cancelled"
                if name == "turn":
                    self.add("tool", "已取消本轮。")
                raise
            except Exception as exc:
                status = "failed"
                if name == "turn":
                    self.add("tool", "本轮未完成 · " + str(exc)[:400])
                raise
            finally:
                observer.reset(token)
                if trace:
                    self.live_run = None
                    trace.finish(status)
                    if name in tool_names and (not self.history or self.history[-1]["id"] == start_id):
                        self.add("tool", tool_names[name])
                    if (
                        self.history
                        and self.history[-1]["id"] > start_id
                        and self.history[-1]["kind"] != "user"
                    ):
                        row = self.history[-1]
                        row["run"] = trace.view()
                        self.journal.save_run(row["id"], row["run"])
                        if trace.thought:
                            row["run"] = {**row["run"], "thought": trace.thought}
                        if trace.images:
                            row["run"] = {**row["run"], "images": trace.images}
                self.active = None
                self.active_action = ""
                self.busy = ""
                self.rev += 1
