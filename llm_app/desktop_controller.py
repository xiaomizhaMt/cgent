"""本机单一对话的控制器。后台循环串行处理有副作用的动作，消息通道没有桌面权限。"""

import asyncio
import os
from collections import deque
from datetime import datetime
from dataclasses import replace
import re
import secrets
import sqlite3
import sys
import time
from pathlib import Path
from .agenda import calendar_file
from .desktop_recovery import MailRecovery
from .desktop_reset import reset_saved_data
from .desktop_schedule import ScheduleDesk
from .application.schedules import schedule_request
from .desktop_delivery import Delivery

from .application.desktop import Source
from .application.desktop_intent import dispatch, qq_support_intent, setting_request
from .application.file_lookup import explicit_path, file_query
from .application.inbox_query import inbox_query
from .application.chat_sources import may_use_chat_tool, pick_chat_tool, request_kind
from .application.inbox_review import file_link_request
from .activity import RunActivity, observer, step
from .adapters.context_meter import measure, history_budget
from .adapters.hardware_usage import HardwareUsage, METRICS
from .application.durable_memory import memory_command, explicit_preference, supplement
from .application.memory_edit import propose_memory_edit
from .memory_text import SECRET
from .desktop_runtime import DesktopSession
from .desktop_updates import DesktopUpdates
from .desktop_qq_repair import QQConnectionRepair
from .desktop_queue import TurnQueue
from .desktop_plan import WorkPlan
from .adapters.selection import SelectionShortcut
from .application.work_plan import work_request
from .desktop_maintenance import DesktopMaintenance, maintenance_request
from .desktop_faults import FaultMonitor
from .desktop_tools import WorkTools
from .desktop_workspace import ChatWorkspace
from .desktop_computer import ComputerDesk
from .adapters.computer_surfaces import PageSurface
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
        saved_metrics = self.prefs.get("header_resources")
        saved_metrics = saved_metrics if isinstance(saved_metrics, dict) else {}
        self.header_resources = {k: saved_metrics.get(k, True) is not False for k in ("enabled", *METRICS)}
        self.hardware = HardwareUsage()
        self.hardware_lock = asyncio.Lock()
        self.qq_navigation_lock = asyncio.Lock()
        self.journal = ConversationJournal(self.store.root)
        self.memory = ConversationMemory(self.journal)
        self.memory_enabled = self.prefs.get("memory_enabled", True) is True
        self.memory_status = self.journal.info()
        self.memory_issue = ""
        self.context_strategy = self.prefs.get("context_strategy", "adaptive")
        self.context_meter = {}
        self.recalled = []
        self.saved_notes = self.journal.notes()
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
        self.workspace = ChatWorkspace(self)
        self.computer = ComputerDesk(self)
        self.models = ModelPanel(self)
        self.maintenance = DesktopMaintenance(self)
        self.choices = account_choices(cfg)
        saved = self.prefs.get("account"), self.prefs.get("endpoint")
        self.account = self.choices[0] if self.choices else (cfg.EXPECTED_SELF_ID, cfg.ONEBOT_WS_URL)
        if type(saved[0]) is int and isinstance(saved[1], str) and saved[1]:
            self.account = saved if saved in self.choices else next(
                (choice for choice in self.choices if choice[0] == saved[0]), saved
            )
        self.auto_reply = self.prefs.get("auto_reply", False) is True
        self.qq_pinned = self.prefs.get("qq_account_mode") == "pinned"
        self.qq_repair = QQConnectionRepair(self)
        self.session.configure_qq = self._configure_qq
        self.session.qq_repair = self.qq_repair
        self.session.qq_preferences = lambda: (self.account, self.auto_reply)
        self.rev = 0
        self.gate = asyncio.Lock()
        self.active = None
        self.active_action = ""
        self.watcher = None
        self.closing = False
        self._reset_ticket = None
        self._resetting = None
        self.faults = FaultMonitor(self)
        self.busy = ""
        self.mail = MailDesk(self)
        self.work_plan = WorkPlan(self)
        self.shortcut = None
        self.recovery = MailRecovery(self)
        self.schedules = ScheduleDesk(self)
        self.delivery = Delivery(self)
        self.chat_queue = TurnQueue(self)
        self.api_history = []
        self.live_run = None
        self.updates = DesktopUpdates()
        self.mail.refresh()
        self.latest_draft = next((m["text"] for m in reversed(self.history) if m.get("kind") == "answer"), "")

    def install_shortcut(self, callback):
        self.shortcut = SelectionShortcut(callback)
        self.shortcut.start()

    def log(self, msg):
        self.logs.append(str(msg)[:600])
        self.rev += 1
        if hasattr(self, "faults") and re.search(r"失败|异常|中断|未启动|\b(?:error|critical|exception)\b", str(msg), re.I):
            caller = sys._getframe(1)
            module = caller.f_globals.get("__name__", "")
            if module.startswith("llm_app.") and not any(p in module for p in ("maintenance", "repair", "fault")):
                self.faults.notice("服务日志", sys.exception(), origin=caller)

    def received(self, event):
        try:
            return self.mail.receive_qq(event)
        except (OSError, sqlite3.Error) as exc:
            self.log("本机收件保存失败 · " + type(exc).__name__)

    def add(self, kind, text, *, contextual=None, quotes=()):
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        if contextual is None:
            contextual = not bool(self.providers.remote)
        rid = self.journal.append(kind, text, stamp, contextual=contextual)
        self.history = (self.history + [dict(id=rid, kind=kind, text=text, time=stamp)])[-120:]
        if quotes:
            self.record_run(rid, {"quotes": list(quotes)})
        self.memory_status["total"] += 1
        self.rev += 1
        return rid

    def record_run(self, rid, meta, *, thought="", images=()):
        self.journal.save_run(rid, meta)
        if self.history and self.history[-1]["id"] == rid:
            display = dict(meta)
            if thought:
                display["thought"] = thought
            if images:
                display["images"] = images
            # 轮询窗口可能仍持有上一版记录。替换行，保留只在本次会话展示的内容。
            self.history = [*self.history[:-1], {**self.history[-1], "run": display}]

    async def _recall(self, before, text, *, force=False, extra_chars=0, vision=False):
        cfg = self.cfg
        window, output = self.session.external_context or (cfg.NUM_CTX, cfg.NUM_PREDICT)
        chat_room = (window - output) // 4 - len(cfg.SYSTEM_PROMPT) - len(text) - extra_chars - 300
        if vision:
            # 视觉后端有独立的 8192 窗口，近期文字与摘要另设上限，给像素留空间。
            chat_room = min(chat_room, 2500)
        meter = None
        self.recalled = []
        if self.memory_enabled and self.context_strategy == "adaptive":
            meter = await measure(
                self.journal,
                cfg,
                self.journal.checkpoint(),
                before,
                window,
                output,
                text,
                extra_chars,
                external=bool(self.session.external_context),
            )
            self.context_meter = {k: meter[k] for k in ("used", "limit", "method")}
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
                    pressure=meter["pressure"] if meter else None,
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
        raw = min(meter["rawBytes"], 2700) if vision and meter else meter["rawBytes"] if meter else None
        extra = (
            min(1250, meter["extraBytes"])
            if vision and meter
            else meter["extraBytes"]
            if meter
            else min(1800, max(0, chat_room) // 5)
        )
        recall = self.memory.recall(
            before,
            max(0, chat_room - extra if not meter else chat_room),
            enabled=self.memory_enabled,
            raw_bytes=raw,
        )
        if self.memory_enabled and self.prefs.get("use_long_memory", True) and not self.providers.remote:
            recall, self.recalled = await asyncio.to_thread(
                supplement, self.journal, recall, text, before, extra
            )
        return recall

    def preset_catalog(self):
        return self.prefs.get(
            "prompt_presets",
            {
                "简明中文": "请用简体中文回答，输出清晰简洁。",
                "学习讲解": "请用简体中文解释思路，给一个具体例子，最后说明如何验证。",
            },
        )

    def context_preview(self, vision):
        remote = self.providers.remote
        prompt = self.cfg.SYSTEM_PROMPT
        source = self.tools.source
        source_text = source.text[: 3500 if vision else 12000] if source else ""
        sections = dict(system=len(prompt.encode()) + 24, summary=0,
                        material=len(source_text.encode()), history=0, tools=0)
        if vision:
            window, output = 8192, 512 if self.tools.vision.model.name.lower().startswith("qwen4") else 768
            model = self.tools.vision.model.name
        elif remote:
            window, output, model = remote.context, remote.limit, remote.model
        else:
            window, output = self.session.external_context or (self.cfg.NUM_CTX, self.cfg.NUM_PREDICT)
            model = (
                self.session.model_label.removeprefix("复用 ").removeprefix("本次启动 ")
                or Path(self.cfg.MODEL_FILE).name
            )
        if remote and not vision:
            sections["history"] = sum(len(m["content"].encode()) + 12 for m in self.api_history)
        else:
            before = (self.history[-1]["id"] if self.history else 0) + 1
            cp = self.journal.checkpoint()
            target, _ = history_budget(window, output, len((prompt + source_text + cp.notes).encode()) + 512)
            adaptive = self.memory_enabled and self.context_strategy == "adaptive"
            raw = min(target, 2700) if vision else target
            room = max(0, (window - output) // 4 - len(prompt) - len(source_text) - 300)
            recall = self.memory.recall(
                before,
                min(2500, room) if vision else room,
                enabled=self.memory_enabled,
                raw_bytes=raw if adaptive else None,
                checkpoint=cp,
                sections=None if vision else sections,
            )
            sections["summary"] = len(recall.summary.encode())
            if vision:
                for message in recall.history[-4:]:
                    excerpt = message["content"][:500]
                    category = "tools" if excerpt.startswith("【以往的本机工具记录") else "history"
                    sections[category] += len(excerpt.encode()) + 12
        return dict(window=window, output=min(window, output), base=sum(sections.values()), sections=sections,
                    model=model, vision=vision)

    def note_change(self, verb, title, body, source=None):
        if verb == "list":
            notes = self.journal.notes()
            return (
                "\n".join(f"#{n['id']} {n['title']} · {n['body']}" for n in notes)
                or "还没有单独保存的长期记忆。"
            )
        if verb == "forget":
            removed = self.journal.forget_note(title)
            self.saved_notes = self.journal.notes()
            return "已忘记这条长期记忆。" if removed else "没有找到这个编号或名称的记忆。"
        n = self.journal.save_note(title, body, source, replace_only=verb == "update")
        self.saved_notes = self.journal.notes()
        return f"已保存长期记忆 #{n['id']} · {n['title']}。"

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
            if self.qq_repair.pending and self.qq_repair.state.get("uid") == self.account[0]:
                return self.account, True
            return (self.account if self.qq_pinned or self.prefs.get("account") else None, self.qq_pinned)

        def selected(account):
            changed = self.account != account
            if changed:
                self.tools.plans.clear()
                self.delivery.batch = ""
            if self.account[0] != account[0]:
                self.auto_reply = False
                runtime.chat.pause()
            if not self.auto_reply and runtime.chat.enabled:
                runtime.chat.pause()
            runtime.chat.policy = replace(runtime.chat.policy, expected_self_id=account[0])
            self.account = account
            if changed or self.prefs.get("account") != account[0] or self.prefs.get("endpoint") != account[1]:
                try:
                    self.settings(account=account[0], endpoint=account[1], auto_reply=self.auto_reply)
                except OSError:
                    self.log("已核验 QQ 账号，本次连接偏好暂未写入磁盘。")
            if changed:
                self.mail.refresh()

        gateway = DesktopQQAccounts(candidates, preferred, lambda a: local_client(self.cfg, a), selected)
        runtime.gateway = runtime.chat.sender = gateway
        return gateway

    def retry_qq(self):
        if self.no_qq:
            return "本次以不连接 QQ 的模式启动。正常打开 Cgent 后会自动连接。"
        if self.mail.qq_connected():
            return self.session.snapshot()[1]
        self.session.request_qq_check()
        return "正在核验本机 QQ，接口就绪后会自动连接。"

    async def start(self):
        if self.closing:
            raise ValueError("正在停止。")
        options = dict(auto_reply=self.auto_reply, auto_attach=True, use_qq=not self.no_qq)
        try:
            await self.session.start(self.account, **options)
        except (OSError, ValueError, RuntimeError):
            old = self.cfg.MODEL_FILE
            if (Path(self.cfg.MODELS_DIR) / old).is_file():
                raise
            await self.maintenance.model(True)
            if self.cfg.MODEL_FILE == old:
                raise
            await self.session.start(self.account, **options)
        self.recovery.start()
        self.mail.start()
        self.schedules.start()
        self.faults.start()
        self.rev += 1

    async def stop(self):
        if self._resetting and self._resetting is not asyncio.current_task():
            await asyncio.gather(self._resetting, return_exceptions=True)
        self.closing = True
        if self.chat_queue.items:
            self.chat_queue.paused = True
        current = self.active
        try:
            await self.faults.stop()
            if current and current is not asyncio.current_task() and not current.done():
                current.cancel()
                await asyncio.gather(current, return_exceptions=True)
            if self.watcher:
                self.watcher.cancel()
                await asyncio.gather(self.watcher, return_exceptions=True)
                self.watcher = None
            async with self.gate:
                try:
                    await self.computer.close()
                    await self.schedules.stop()
                    await self.recovery.stop()
                    await self.mail.stop()
                    self.workspace.clear()
                    await self.tools.close()
                finally:
                    await self.session.stop()
        finally:
            self.busy = ""
            async with self.hardware_lock:
                await asyncio.to_thread(self.hardware.close)
            self.closing = False
            self.rev += 1

    def _clear_conversation_state(self):
        self.memory_status = self.journal.info()
        self.memory_issue = ""
        self.context_meter = {}
        self.recalled = []
        self.saved_notes = self.journal.notes()
        self.history = []
        self.mail.last_research = None
        self.updates = DesktopUpdates()
        self.api_history = []
        self.latest_draft = ""
        self.tools.source = None
        self.tools.images.clear()
        self.tools.plans.clear()
        self.schedules.pending_reminder = None
        self.rev += 1

    async def _reset_software(self, data):
        # 独立于模型工具和通用确认入口。确认凭证限本次窗口使用，取消、超时或执行后失效。
        op = data.get("op")
        if op == "prepare":
            self._reset_ticket = (secrets.token_urlsafe(24), time.monotonic() + 120)
            return self._reset_ticket[0]
        ticket, self._reset_ticket = self._reset_ticket, None
        if not ticket or data.get("token") != ticket[0] or time.monotonic() > ticket[1]:
            raise ValueError("重置确认已失效，请重新打开重置窗口。")
        if op == "cancel":
            return None
        if op != "confirm":
            raise ValueError("请确认重置范围。")
        started, since, scopes = self.session.started, time.time(), self.mail.scopes()
        self._resetting = asyncio.current_task()
        try:
            # 先停掉所有可能写入对话、收件或进度的前后台任务，避免旧结果回填。
            await self.stop()
            async with self.gate:
                await asyncio.to_thread(reset_saved_data, self.store, scopes, since=since)
                self.chat_queue = TurnQueue(self)
                self.workspace = ChatWorkspace(self)
                self.delivery = Delivery(self)
                self.computer = ComputerDesk(self)
                self.work_plan = WorkPlan(self)
                self.mail = MailDesk(self)
                self.mail.refresh()
                self.recovery = MailRecovery(self)
                self.schedules = ScheduleDesk(self)
                self.logs.clear()
                self._clear_conversation_state()
                if started:
                    try:
                        await self.start()
                    except (OSError, RuntimeError, ValueError):
                        return "本机数据已重置。服务未能恢复，请在设置中重新启动。"
            return "已重置本机数据。保留了定时任务和设置，从现在开始收件。"
        finally:
            self._resetting = None

    def _memory_view(self):
        return {
            **self.memory_status,
            "enabled": self.memory_enabled,
            "warning": self.memory_issue,
            "strategy": self.context_strategy,
            "usage": self.context_meter,
            "notes": self.saved_notes,
            "longEnabled": self.prefs.get("use_long_memory", True),
            "autoNotes": self.prefs.get("auto_notes", True),
            "references": self.recalled,
        }

    def snapshot(self, *, include_live=True, include_coverage=True):
        model, qq = self.session.snapshot()
        same_inbox = tuple(self.mail.scopes()) == self.mail.batch_scopes
        data = dict(
            started=self.session.started,
            chatQueue=self.chat_queue.view(), activeAction=self.active_action,
            modelDefaults=self.models.defaults(),
            model=model,
            qq=qq,
            qqReplyActivity=getattr(getattr(self.session.qq,"chat",None),"reply_activity",""),
            qqConnected=self.mail.qq_connected(),
            qqEnabled=not self.no_qq,
            account=str(self.account[0] or ""),
            accounts=[
                {"account": str(a or ""), "port": u.rsplit(":", 1)[-1].rstrip("/")} for a, u in self.choices
            ],
            accountIndex=self.choices.index(self.account) if self.account in self.choices else -1,
            autoReply=self.auto_reply,
            qqPinned=self.qq_pinned,
            inbox=self.mail.items,
            todos=self.mail.todos,
            pendingMail=self.mail.remaining,
            reviewBatches=self.mail.last_batches if same_inbox else [],
            triageStatus=self.mail.status if not self.mail.batch_scopes or same_inbox else "",
            autoTriage=self.mail.auto_tasks,
            collectMail=self.mail.collect,
            coverage=self.mail.coverage if include_coverage else [],
            recoveryNotes=[self.recovery.qq_note, self.recovery.wx_note],
            startupCheck={"text": self.recovery.status, "running": self.recovery.startup_pending},
            agenda=self.mail.agenda,
            candidates=self.mail.candidates,
            wxAutoReply=self.mail.wx_auto,
            wxProfile=self.mail.wx_profile,
            provider=self.providers.view(),
            messageReplyPreset=self.prefs.get("message_reply_preset", ""),
            systemPrompt=self.cfg.SYSTEM_PROMPT,
            promptPresets=self.preset_catalog(),
            schedules=self.schedules.view(),
            computerTask=self.computer.view(),
            workPlan=self.work_plan.view(),
            theme=self.prefs.get("theme", "system"),
            shortcut=bool(self.shortcut and self.shortcut.available),
            inferenceQueue=self.session.service.queue_state() if hasattr(type(self.session.service), "queue_state") else None,
            history=self.history,
            source=self.tools.source.title if self.tools.source else "",
            sourceFile=bool(
                self.tools.source
                and self.tools.opened
                and (
                    self.tools.source.title == self.tools.opened.path.name
                    or self.tools.source.title.startswith(self.tools.opened.path.name + " · ")
                )
            ),
            workspaceTarget=self.workspace.target.title if self.workspace.target else "",
            mode=self.prefs.get("mode", "full"),
            sidebarCollapsed=self.prefs.get("sidebar_collapsed", False) is True,
            sidebarWidth=self.prefs.get("sidebar_width"),
            headerResources=self.header_resources,
            busy=self.busy,
            wx=self.tools.wechat.target,
            memory=self._memory_view(),
            rev=self.rev,
        )
        if include_live:
            data["liveRun"] = self.live_run.view(live=True) if self.live_run else None
        return data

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
            body = await self.mail.draft(body, rows, local_only=True)
        if msg.channel == "wechat":
            if wx.generation != wx_generation:
                raise ValueError("微信绑定已变化，本次未发送。")
            if self.cfg.DRY_RUN:
                return "微信仅预览，未发送。\n" + body

            async def deliver():
                if wx.generation != wx_generation or wx.target != msg.target:
                    raise ValueError("微信会话已变化，请重新核对。")
                return await self.tools.wechat.send(msg.target, body)

            with step("发送微信消息", msg.target) as report:
                result = await deliver()
                report("客户端回执", result)
            return f"微信 · {msg.target}\n{result}"
        box = self.session.outbox
        if box is None or self.session.identity() != identity:
            raise ValueError("发送前 QQ 身份已变化，请重新下达指令。")
        draft = box.prepare(msg.kind, msg.target, body)
        with step("预览 QQ 消息" if box.dry_run else "发送 QQ 消息", str(draft.target)) as report:
            receipt = await box.confirm(draft)
            report("预览结果" if box.dry_run else "客户端回执", receipt)
        return (
            f"{'预览' if box.dry_run else '已发送'} · QQ {draft.account} → {draft.target}\n{body}\n{receipt}"
        )

    async def turn(self, text, *, entry=None):
        images = list(entry.images if entry is not None else self.tools.images)
        source = entry.material() if entry is not None else self.tools.source
        if images and self.live_run:
            self.live_run.image_count = len(images)
            self.live_run.images = [dict(name=i.name, preview=i.preview, key=getattr(i, "key", ""))
                                    for i in images if isinstance(getattr(i, "preview", None), str)]
        result = await self._dispatch_turn(text, images, source, entry)
        if images:
            if entry is None:
                del self.tools.images[:len(images)]
            result["imagesConsumed"] = True
        return result

    async def _dispatch_turn(self, text, images, source, entry):
        text = text.strip()
        if not text or len(text) > 5000:
            raise ValueError("请输入 1～5000 个字符。")
        if text in {"停止电脑任务","暂停电脑任务","继续电脑任务"} and self.computer.active:
            op={"停止电脑任务":"stop","暂停电脑任务":"pause","继续电脑任务":"resume"}[text]
            await self.computer.command(op,self.computer.job["id"])
            return {"message":self.computer.job["stage"] or self.computer.job["result"]}
        maintenance = maintenance_request(text) if not images else None
        if maintenance:
            self.add("user", text, contextual=False)
            with step("本机维护"):
                result = await self.maintenance.run(text, maintenance)
            self.add("tool", result, contextual=False)
            return {"message": result}
        cmd = memory_command(text)
        if (
            not cmd
            and self.memory_enabled
            and self.prefs.get("use_long_memory", True)
            and self.prefs.get("auto_notes", True)
            and not self.providers.remote
        ):
            cmd = explicit_preference(text)
        if cmd and SECRET.search(text):
            raise ValueError("不要把密码、令牌或密钥写入长期记忆。")
        scheduling = schedule_request(text)
        goal = work_request(text) if not cmd and not scheduling else ""
        previous_draft = self.work_plan.previous_draft(text) if not images and not cmd else None
        query = inbox_query(text)
        backfill = query and query.backfill and not scheduling
        private_request = "" if backfill else request_kind(text)
        quotes = entry.quotes if entry else ()
        before = self.add("user", text, quotes=quotes,
                          contextual=False if cmd or private_request or goal or previous_draft or backfill else None)
        self.recalled = []
        reminder = self.schedules.task_reminder(text, quotes)
        if reminder:
            self.add("tool", reminder, contextual=False)
            return {"message": reminder}
        if goal:
            if images:
                with step("查看图片"):
                    observed = await self.tools.vision.read_text(images)
                    if not observed.strip() and self.tools.vision.ready():
                        async with self.session.vision_slot():
                            observed = await self.tools.vision.describe(images, "提取图中的要求、时间和标题，仅作任务参考。")
                    source = Source("附图和当前材料", observed + ("\n" + source.text if source else ""))
            with self.chat_queue.steering(entry):
                return await self.work_plan.start(goal, source, before)
        if self.work_plan.active and text in {"继续计划", "恢复计划", "继续刚才的计划"}:
            with self.chat_queue.steering(entry):
                return await self.work_plan.run(self.work_plan.job["id"])
        if cmd:
            verb, title, body = cmd
            if verb == "compact":
                if not self.memory_enabled:
                    raise ValueError("请先在设置中开启对话记忆。")
                await self._recall(before, "", force=True)
                result = self.memory_issue or "已检查上下文并整理可压缩的早期记录。"
            else:
                result = self.note_change(verb, title, body, before)
            self.add("tool", result, contextual=False)
            return {"message": result}
        if re.fullmatch(
            r"(?:请|帮我|请帮我)?(?:自动)?(?:重新)?(?:连接|连上|接入|切换到)(?:(?:我)?(?:当前|现在)?(?:已|已经)?(?:登录|登陆)的|我的)?\s*QQ(?:账号)?[。！! ]*",
            text,
            re.I,
        ):
            if self.qq_pinned and re.search(r"自动|登录的|登陆的", text):
                self.qq_pinned = False
                self.settings(qq_account_mode="auto")
            result = self.retry_qq()
            self.add("tool", result)
            return {"message": result}
        link_request = file_link_request(text)
        if link_request:
            tid, query = link_request
            if isinstance(tid, str):
                matches = [t["id"] for t in self.mail.db.tasks(self.mail.scopes(), limit=-1) if t["title"] == tid]
                if len(matches) != 1:
                    raise ValueError("请用待办编号指定事项。" + (" 同名事项：" + "、".join(f"#{i}" for i in matches) if matches else ""))
                tid = matches[0]
            result = await self.mail.attach_named(tid, query)
            message = ("请核对同名文件的来源" if result["fileChoices"] else "已关联指定文件") + f" · 查看事项 #{tid} 原文"
            self.add("tool", message, contextual=False)
            return {"task": result, "message": message}
        attachment = self.delivery.parse(text)
        if attachment:
            query, who, channel = attachment
            choices = await self.delivery.candidates(who, query, channel)
            self.add("tool", "已查找附件和收件人。", contextual=False)
            return {"delivery": choices, "who": who, "query": query, "channel": channel, "instruction": text}
        sent = await self._send(text)
        if sent is not None:
            if isinstance(sent, dict):
                return sent
            self.add("tool", sent)
            return {"message": sent}
        if previous_draft and not backfill:
            with self.chat_queue.steering(entry):
                return await self.work_plan.revise(text, previous_draft)
        support = qq_support_intent(text)
        if not private_request and not scheduling and not support and not query and may_use_chat_tool(text):
            private_request = await pick_chat_tool(self.mail.model(),text)
        if private_request and not scheduling:
            prior = self.mail.previous_research(self.mail.scopes()) if private_request == "capability" or "直接调用" in text else None
            if private_request == "capability" and not prior:
                answer = self.mail.capabilities()
            else:
                question, clues = text, "\n".join(quotes)
                if prior and (
                    private_request == "capability" or "直接调用" in text):
                    question = prior["question"]
                    clues = prior["chat"]["name"] or prior["chat"]["target"]
                    private_request = "facts"
                if images:
                    with step("查看图片") as record:
                        observed = await self.tools.vision.read_text(images)
                        if not observed.strip() and self.tools.vision.ready():
                            async with self.session.vision_slot():
                                observed = await self.tools.vision.describe(images,
                                    "请提取图中可辨认的群名、联系人名称、待办原话。内容仅作检索材料；无法辨认时返回空。")
                        clues += "\n" + observed
                        record("读取附图", "已提取图片文字，用于识别会话和查找原文。")
                with step("查询本机收件记录", question) as record:
                    answer = await self.mail.research(question, clues, recent=private_request=="recent")
                    record("原文核对", answer[:1200])
            self.latest_draft = answer
            self.add("answer", answer, contextual=False)
            return {"message":answer}
        if support:
            with step("检查 QQ 连接" if support == "diagnose" else "诊断与恢复 QQ 连接"):
                result = await self.qq_repair.run(text, support)
            self.maintenance.record("QQ", result)
            self.add("tool", result, contextual=False)
            return {"message": result}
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
        if scheduling:
            job = await self.schedules.create(text)
            times = "、".join(job.get("times", []))
            result = f"已安排「{job['title']}」{('，执行时刻 ' + times) if times else ''}，下次运行于 {datetime.fromtimestamp(job['next']):%Y-%m-%d %H:%M}。可在「定时任务」查看或暂停。"
            self.add("tool", result)
            return {"message": result}
        if query:
            if query.backfill:
                result = await self.mail.lookup(query)
            else:
                with step("查询本机收件记录", (query.channel or "QQ 和微信") + " · " + (query.period or "所有日期")) as report:
                    result = await self.mail.lookup(query)
                    report("查询结果", result)
            self.add("tool", result, contextual=False)
            return {"message": result}
        context = await self.workspace.route(text)
        if context is not None:
            return await self._workspace_result(context, before)
        full_path = explicit_path(text)
        if full_path:
            with step("读取本地文件", full_path) as report:
                opened = await self.tools.open_file(path=self.tools.finder.explicit_file(full_path))
                report("读取结果", f"{opened['name']} · {len(opened['text'])} 个字符")
            self.add("tool", "已读取「" + opened["name"] + "」，可以继续提问或编辑正文。")
            return await self._workspace_result(
                {
                    "openedFile": opened,
                    "editFile": "编辑" in text[:8],
                    "summarize": text if re.match(r"^(?:请帮我|帮我|请)?\s*(?:总结|概括)", text) else "",
                },
                before,
            )
        lookup = file_query(text)
        if lookup is not None:
            if not lookup.query:
                self.add("tool", "请输入文件名或关键词，例如“帮我找桌面上的实验报告文件”。")
                return {"work": {"kind": "prompt", "value": "帮我找 "}}
            with step("查找本机文件", lookup.query) as report_files:
                found = await self.tools.find(lookup.query, lookup.scope)
                report_files("文件匹配", f"匹配 {found['total']} 份" + ("（部分目录未查完）" if found["partial"] or found["unreadable"] else "")
                             + "\n" + "\n".join(f["path"] for f in found["items"][:8]))
            files = found["items"]
            self.workspace.last_files, self.workspace.last_edit = found, lookup.edit
            self.workspace.last_summary = text if lookup.summarize else ""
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
                with step("读取本地文件", files[0]["path"]) as report:
                    opened = await self.tools.open_hit(files[0]["key"])
                    report("读取结果", f"{opened['name']} · {len(opened['text'])} 个字符")
                self.add("tool", "已读取「" + opened["name"] + "」，可以继续提问或编辑正文。")
                self.workspace.last_summary = ""
                return await self._workspace_result(
                    {
                        "fileLookup": found,
                        "openedFile": opened,
                        "editFile": lookup.edit,
                        "summarize": text if lookup.summarize else "",
                    },
                    before,
                )
            rid = self.add(
                "tool",
                report
                + (
                    " 可直接点选，或说「打开第 2 个」。"
                    if len(files) > 1
                    else " "
                    + files[0]["path"]
                    + ("，可以直接读取。" if files[0]["readable"] else "（此格式仅支持定位）。")
                    if files
                    else " 可以指定其他位置或换个文件名。"
                ),
            )
            return {"fileLookup": found, "editFile": lookup.edit, "lookupEntry": rid}
        if text.startswith(("点击网页里的", "点击网页上的", "点击网页中", "填写网页里的", "填写网页中的")):
            page = await self.tools.browser.state()
            idx = await self.session.editor.suggest_control(text, page["controls"])
            value = text.partition("为")[2] if text.startswith("填写") else ""
            if text.startswith("填写") and not value:
                raise ValueError("填写指令请写明“为”以及内容。")
            return self.tools.browser_plan(idx, value)
        if images:
            recall = await self._recall(before, text, vision=True)
            options = {"memory": recall.summary}
            if source is not None:
                options["material"] = source.text[:3500]
            with step("查看图片"):
                async with self.session.vision_slot():
                    answer = await self.tools.vision.describe(images, text, recall.history, **options)
        elif text.startswith("/search") or source is None:
            model = self.session.answerer
            recall = (
                Recall("", list(self.api_history))
                if self.providers.remote
                else await self._recall(before, text)
            )
            with self.chat_queue.steering(entry):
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
                else await self._recall(before, text, extra_chars=min(12000, len(source.text)))
            )
            with self.chat_queue.steering(entry):
                answer = await self.session.editor.compose(
                    text, source, memory=recall.summary, history=recall.history
                )
        self.latest_draft = answer
        if self.providers.remote and not images:
            self.api_history = (
                self.api_history
                + [{"role": "user", "content": self.chat_queue.guided_text(text) if entry else text},
                   {"role": "assistant", "content": answer}]
            )[-10:]
            room = max(0, (self.providers.remote.context - self.providers.remote.limit) // 3)
            while self.api_history and sum(len(m["content"]) for m in self.api_history) > room:
                del self.api_history[:2]
        self.add("answer", answer)
        return {"message": answer}

    async def _workspace_result(self, result, before=None):
        request = result.pop("summarize", "")
        if request:
            if not self.tools.source or not self.tools.source.text.strip():
                raise ValueError("没有可供总结的正文。")
            before = before or (self.history[-1]["id"] + 1 if self.history else 1)
            recall = (
                Recall("", list(self.api_history))
                if self.providers.remote
                else await self._recall(before, request, extra_chars=min(12000, len(self.tools.source.text)))
            )
            reply = await self.session.editor.compose(
                request, self.tools.source, memory=recall.summary, history=recall.history
            )
            self.latest_draft = reply
            self.add("answer", reply)
            result["message"] = reply
        return result

    async def _wechat_watch(self):
        try:
            while self.session.started and self.tools.wechat.window is not None:
                await asyncio.sleep(2.5)
                self.mail.receive_wx_batch(await self.tools.wechat.poll_rows())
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
        if self.mail.collect:
            await self.recovery.wx_history()
        else:
            self.mail.refresh()
        self.watcher = asyncio.create_task(self._wechat_watch())

    async def execute(self, name, d):
        try:
            result = await self._execute(name, d)
        except Exception as exc:
            # 来自表单的显式输入校验仍直接反馈；解析老数据等意外 ValueError/KeyError 也进入诊断。
            import traceback
            trace = traceback.extract_tb(exc.__traceback__, limit=-1)
            expected = isinstance(exc, ValueError) and trace and (trace[0].line or "").strip().startswith("raise ValueError")
            if not expected:
                self.faults.notice(name, exc)
            if name == "start" and self.faults.boot_cases:
                self.faults.boot_failed()
            raise
        if name == "start" and self.session.started and self.faults.boot_cases:
            self.faults.boot_ready()
        return result

    async def _execute(self, name, d, *, queued_entry=None):
        if self._resetting:
            if name == "state" and "since" in d:
                return None
            raise ValueError("正在重置本机数据，请稍候。")
        if name == "reset_software" and not self.closing:
            return await self._reset_software(d)
        if name == "format_answers":
            from .presentation.formatting import render_answers
            return await asyncio.to_thread(render_answers, d.get("rows"))
        if name == "computer_frame":
            return await self.computer.frame(d.get("id"), d.get("previous"))
        if name == "work_control":
            return await self.work_plan.control(d.get("op"), d.get("id"))
        if name == "theme":
            if d.get("value") not in {"light", "dark", "system"}:
                raise ValueError("请选择浅色、深色或跟随系统。")
            self.settings(theme=d["value"])
            return d["value"]
        if name == "model_recommend":
            return await self.models.recommend(d.get("model"), d.get("usage"))
        if name == "queue_action":
            return self.chat_queue.action(d)
        if name == "queue_submit" and not self.closing:
            return self.chat_queue.submit(d)
        if name == "turn" and "queued" in d and not self.closing:
            return await self.chat_queue.run(d["queued"])
        if name in ("image", "remove_image") and self.session.started and not self.closing:
            if name == "image":
                return await self.tools.attach_image(d["name"], d["data"])
            self.tools.images.pop(self.tools.item(list(range(len(self.tools.images))), d["index"]))
            return None
        if name == "repair_log":
            def listing():
                rows = []
                for case, state in self.faults.history.cases():
                    rows.append({"id": case.folder.name, **{k: state.get(k, "") for k in (
                        "time", "stage", "note", "file")}})
                    if len(rows) >= 30:
                        break
                return rows
            return {"cases": await asyncio.to_thread(listing), "runtime": list(self.logs),
                    "maintenance": self.maintenance.events[-20:], "folder": str(self.faults.history.root)}
        if name == "open_repair_folder":
            folder = self.faults.history.root
            if d.get("id"):
                folder = next((c.folder for c, _ in self.faults.history.cases() if c.folder.name == d["id"]), None)
            if not folder or not folder.is_dir():
                raise ValueError("该修复档案暂不可用。")
            os.startfile(str(folder))
            return None
        if name=="computer_command":
            return await self.computer.command(d.get("op"), d.get("id"), d.get("token"), d.get("change", ""))
        if name == "schedule_result":
            return self.schedules.event_result(d.get("id"), d.get("time"))
        if name == "state":
            if "since" in d:
                snapshot = self.snapshot(include_live=False, include_coverage=d.get("coverage") is not False)
                return self.updates.poll(snapshot, self.live_run, d)
            return self.snapshot()
        if name == "context_preview":
            return await asyncio.to_thread(self.context_preview,d.get("vision") is True)
        if name == "sidebar":
            if "width" in d:
                width = d["width"]
                if width is not None and (type(width) is not int or not 172 <= width <= 336):
                    raise ValueError("侧栏宽度应在 172 到 336 像素之间。")
                self.settings(sidebar_width=width)
            else:
                collapsed = d.get("collapsed")
                if type(collapsed) is not bool:
                    raise ValueError("侧栏开关需要布尔值。")
                self.settings(sidebar_collapsed=collapsed)
            return None if d.get("ackOnly") is True else self.snapshot()
        if name == "hardware_sample":
            async with self.hardware_lock:
                fields = [k for k in METRICS if self.header_resources[k]]
                if self.closing or not self.header_resources["enabled"] or not fields:
                    return {}
                return await asyncio.to_thread(self.hardware.read, fields)
        if name == "hardware_options":
            key, value = d.get("key"), d.get("value")
            if key not in self.header_resources or type(value) is not bool:
                raise ValueError("硬件占用显示选项无效。")
            updated = {**self.header_resources, key: value}
            self.settings(header_resources=updated)
            self.header_resources = updated
            if not updated["enabled"] or not any(updated[k] for k in METRICS):
                async with self.hardware_lock:
                    await asyncio.to_thread(self.hardware.close)
            return self.header_resources
        if name == "stop":
            await self.stop()
            return None if d.get("ackOnly") is True else self.snapshot()
        if name == "cancel_job":
            if self.active:
                self.active.cancel()
            return None
        if self.closing:
            raise ValueError("正在停止。")
        # 这两种本地写入都在服务循环内同步完成，不占用模型，也不替换正在运行的任务。
        if name == "message_preset":
            value = d.get("text")
            if not isinstance(value, str) or len(value) > 2000:
                raise ValueError("提示词最多 2000 个字符。")
            self.settings(message_reply_preset=value.strip())
            return True
        if name in {"complete_task", "cancel_task"}:
            close = self.mail.db.complete if name == "complete_task" else self.mail.db.cancel
            close(self.mail.scopes(), d["id"])
            self.mail.refresh(inbox=False)
            return None
        if name == "auto_reply":
            enable = d.get("enabled")
            if type(enable) is not bool:
                raise ValueError("自动回复开关需要布尔值。")
            if d.get("account") is not None and str(d["account"]) != dict(self.mail.scopes())["QQ"]:
                raise ValueError("QQ 账号已切换，请核对后重新操作。")
            runtime = self.session.qq
            if not runtime or not runtime.chat:
                raise ValueError("QQ 回复模块尚未就绪，请先连接账号。")
            self.settings(auto_reply=enable)
            self.session.toggle_reply(enable)
            self.auto_reply = enable
            return enable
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
        if name == "mail_open_qq":
            from .adapters.qq_navigation import open_conversation, roster_names
            if self.qq_navigation_lock.locked():
                raise ValueError("正在 QQ 中定位会话。")
            async with self.qq_navigation_lock:
                scopes = self.mail.scopes()
                row = self.mail.db.source(scopes, d["id"])
                runtime = self.session.qq
                if row["channel"] == "QQ" and self.mail.qq_connected():
                    try:
                        async with asyncio.timeout(3):
                            row["verified_names"] = await roster_names(runtime.gateway, row)
                    except (TimeoutError, ValueError, OSError, RuntimeError):
                        pass  # 通讯录不可用仍可在 QQ 主窗口按号码精确搜索。
                if self.mail.scopes() != scopes:
                    raise ValueError("账号已切换，请重新打开原文。")
                return await asyncio.to_thread(open_conversation, row)
        if name == "mail_search":
            return self.mail.db.search_mail(self.mail.scopes(), d.get("query", ""), d.get("before", 0))
        if name in {"model_view", "model_folder", "model_read_ui"}:
            async with self.models.lock:
                if name == "model_view":
                    return await self.models.view()
                if name == "model_folder":
                    return await self.models.catalog(d["path"])
                return await self.models.read_ui(d["model"])
        # 立刻从工具预览切到设置时，确认动作可能还在收尾。按顺序执行设置读写，避免丢失用户输入。
        can_wait = name in {"system_preset", "prompt_library", "memory_note", "memory_options"}
        if self.gate.locked() and not can_wait:
            raise ValueError("当前操作尚未结束。")
        async with self.gate:
            if self.closing:
                raise ValueError("正在停止。")
            self.active = asyncio.current_task()
            self.active_action = name
            self.busy = {"turn": "处理中", "switch_account": "正在连接账号", "start": "正在启动",
                         "memory_adjust": "正在调整记忆", "memory_compact": "正在压缩对话上下文",
                         "schedule_create": "正在安排定时任务"}.get(
                name, ""
            )
            t = self.tools
            tool_names = {
                "selection_help": "处理选中文字",
                "work_resume": "继续任务计划",
                "open_file": "读取文件",
                "schedule_create": "安排定时任务",
                "pointer": "预览窗口操作",
                "browser_act": "准备网页操作",
                "confirm": "执行已确认的操作",
                "review_tasks": "整理收件待办",
                "edit_draft": "拟写文档修改",
                "memory_compact": "整理对话记忆",
            }
            trace = (
                RunActivity(tool_names.get(name, "处理本轮请求"))
                if name in {"turn", "work_targets", "work_choose", "work_action", "work_file"}
                or name in tool_names
                else None
            )
            token = observer.set(trace.event if trace else None)
            if trace:
                self.live_run = trace
            start_id = self.history[-1]["id"] if self.history else 0
            status = "done"
            if name in tool_names and name != "review_tasks":
                trace.event("step", dict(key="action", label=tool_names[name]))
            try:
                if name == "start":
                    await self.start()
                    return None if d.get("ackOnly") is True else self.snapshot()
                if name == "work_resume":
                    if not self.session.started:
                        raise ValueError("请先启动助手。")
                    return await self.work_plan.run(d.get("id"), d.get("change", ""))
                if name == "work_submit":
                    return self.work_plan.preview_delivery(d.get("id"))
                if name == "selection_help":
                    import json
                    from .contracts import GenerationOptions
                    kind, value = d.get("op"), d.get("text")
                    if kind not in ("翻译", "解释", "总结") or not isinstance(value, str) or not 0 < len(value.strip()) <= 12000:
                        raise ValueError("请选择 1～12000 个字符。")
                    if SECRET.search(value):
                        raise ValueError("请移除选区中的密码或密钥。")
                    self.add("user", kind + "选中文字\n" + value, contextual=False)
                    prompt = json.dumps({"操作": kind, "选中文字": value}, ensure_ascii=False)
                    result = await self.mail.model().generate([dict(role="user", content=prompt)],
                        GenerationOptions(False, min(2400, self.cfg.NUM_PREDICT), "selection_help"))
                    self.add("answer", result.text, contextual=False)
                    self.latest_draft = result.text
                    return {"message": result.text}
                if name=="computer_start":
                    if self.computer.active:raise ValueError("请先完成或停止当前电脑任务。")
                    goal=d.get("goal","");mode=d.get("mode");each=d.get("confirmEach") is True
                    if not isinstance(goal,str) or not goal.strip() or len(goal) > (3000 if d.get("restore") else 1800):
                        raise ValueError("请填写一个具体任务。")
                    if mode=="window":
                        self.workspace.multi_each=each
                        self.workspace.multi_restore=d.get("restore")
                        return await self.workspace.targets("multi",goal)
                    if mode not in {"chrome","msedge","current_browser"}:raise ValueError("请选择操作目标。")
                    b=self.tools.browser if mode=="current_browser" else self.tools.use_browser(mode)
                    if d.get("url"):
                        await b.navigate(d["url"])
                    if not b.page:raise ValueError("请先指定网页地址或打开目标网页。")
                    self.workspace.mode="browser"
                    return await self.computer.start(goal, PageSurface(b), confirm_each=each, restore=d.get("restore"))
                if name == "work_file":
                    if not self.session.started:
                        raise ValueError("请先启动助手。")
                    return await self._workspace_result(
                        await self.workspace.open_result(d.get("key"), d.get("edit") is True)
                    )
                if name in {"work_targets", "work_choose", "work_action"}:
                    if not self.session.started:
                        raise ValueError("请先启动助手。")
                    if name == "work_choose":
                        v = await self.workspace.choose(d.get("key"))
                    else:
                        action = d.get("action", "choose")
                        if action not in {"choose", "read", "summarize", "shot", "controls"}:
                            raise ValueError("未知窗口动作。")
                        v = await (
                            self.workspace.targets(action, d.get("instruction", ""))
                            if name == "work_targets"
                            else self.workspace.window_action(action)
                        )
                    return await self._workspace_result(v)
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
                if name == "model_apply":
                    async with self.models.lock:
                        return await self.models.apply(d)
                if name == "system_preset":
                    return self.models.save_prompt(d.get("text"))
                if name == "prompt_library":
                    catalog = dict(self.preset_catalog())
                    raw = d.get("label", "")
                    key = raw.strip() if isinstance(raw, str) else ""
                    if not key or len(key) > 60:
                        raise ValueError("请填写 1～60 字的预设名称。")
                    if d.get("op") == "delete":
                        if key not in catalog:
                            raise ValueError("预设不存在。")
                        del catalog[key]
                    elif d.get("op") == "save":
                        value = d.get("text")
                        if not isinstance(value, str) or not value.strip() or len(value) > 4000:
                            raise ValueError("预设内容需填写 1～4000 字。")
                        catalog[key] = value.strip()
                    else:
                        raise ValueError("未知预设操作。")
                    self.settings(prompt_presets=catalog)
                    return catalog
                if name == "memory_options":
                    if "strategy" in d:
                        if d["strategy"] not in {"adaptive", "classic"}:
                            raise ValueError("未知整理策略。")
                        self.context_strategy = d["strategy"]
                        self.context_meter = {}
                        self.settings(context_strategy=d["strategy"])
                    if "longEnabled" in d:
                        self.settings(use_long_memory=d["longEnabled"] is True)
                        if not d["longEnabled"]:
                            self.recalled = []
                    if "autoNotes" in d:
                        self.settings(auto_notes=d["autoNotes"] is True)
                    return True
                if name == "memory_note":
                    op = d.get("op")
                    if op not in {"list", "forget", "save", "update"}:
                        raise ValueError("未知记忆操作。")
                    result = self.note_change(op, d.get("title", ""), d.get("body", ""))
                    self.rev += 1
                    return result
                if name == "memory_adjust":
                    before, cp = self.journal.notes(), self.journal.checkpoint()
                    by_id = {n["id"]: n for n in before}
                    window = (self.session.external_context or (self.cfg.NUM_CTX,))[0]
                    changes, summary = await propose_memory_edit(
                        self.mail.model(), d.get("text"), before, cp.notes, max(256, min(32000, window - 1400))
                    )
                    preview = []
                    for change in changes:
                        if change["op"] != "add":
                            old = by_id[change["id"]]
                            preview.append(f"− #{old['id']} {old['title']} · {old['body']}")
                        if change["op"] != "forget":
                            preview.append(f"+ {change['title']} · {change['body']}")
                    if summary is not None and summary != cp.notes:
                        preview.extend(["原摘要\n" + cp.notes, "新摘要\n" + summary])
                    if not preview:
                        return "模型判断当前记忆无需调整。"
                    async def apply_memories():
                        self.journal.apply_memory_edit(before, changes, cp, summary)
                        self.saved_notes = self.journal.notes()
                        self.memory_status = self.journal.info()
                        self.rev += 1
                        return "记忆已更新。"
                    return t.plan("核对记忆调整", "\n".join(preview), apply_memories)
                if name == "memory_toggle":
                    self.memory_enabled = d.get("enabled") is True
                    self.settings(memory_enabled=self.memory_enabled)
                    return self._memory_view()
                if name == "clear":
                    self.work_plan.clear()
                    if self.computer.job:
                        op = "stop" if self.computer.active else "dismiss"
                        await self.computer.command(op, self.computer.job["id"])
                    self.journal.clear()
                    self._clear_conversation_state()
                    return None
                if name == "turn" and not self.session.started and maintenance_request(d.get("text", "")):
                    return await self.turn(d["text"], entry=queued_entry)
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
                    return await self.turn(d.get("text", ""), entry=queued_entry)
                if name == "memory_compact":
                    if not self.memory_enabled:
                        raise ValueError("请先开启对话记忆。")
                    before = self.history[-1]["id"] + 1 if self.history else 1
                    await self._recall(before, "", force=True)
                    return self._memory_view()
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
                    if self.no_qq:
                        raise ValueError("本次以不连接 QQ 的模式启动。")
                    acct = t.item(self.choices, d["index"])
                    if not acct[0]:
                        raise ValueError("此配置未指定账号。")
                    t.plans.clear()
                    if self.latest_draft:
                        self.log("已切换发件身份，请核对后续消息的收件人。")
                    if self.account[0] != acct[0]:
                        self.auto_reply = False
                    self.qq_pinned = True
                    self.account = acct
                    self.settings(
                        account=acct[0],
                        endpoint=acct[1],
                        qq_account_mode="pinned",
                        auto_reply=self.auto_reply,
                    )
                    await self.session.change_account(acct, self.auto_reply, True)
                    self.mail.refresh()
                    return None
                if name == "qq_retry":
                    return self.retry_qq()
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
                    cursor = queued_entry.review if queued_entry else None
                    result = await self.mail.review(cursor=cursor)
                    if cursor and cursor.query and not result.get("deferred"):
                        result["note"] = await self.mail.lookup(cursor.query, reviewed=result)
                    if cursor or result.get("deferred"):
                        self.add("tool", result["note"], contextual=False)
                    return result
                if name == "retry_sync":
                    if not self.mail.collect:
                        raise ValueError("请先启用本机收件。")
                    self.recovery.wake.set()
                    return "已请求补收，逐会话进度见消息页。"
                if name == "resolve_change":
                    self.mail.db.resolve_change(self.mail.scopes(), d["mail"], d.get("task"))
                    self.mail.refresh(inbox=False)
                    return None
                if name == "task_edit":
                    self.mail.db.edit_task(
                        self.mail.scopes(),
                        d["id"],
                        **{k: d.get(k, "") for k in ("follow", "starts", "ends", "remind")},
                    )
                    self.mail.refresh(inbox=False)
                    return self.mail.db.details(self.mail.scopes(), d["id"])
                if name == "task_deadline":
                    self.mail.db.decide_deadline(self.mail.scopes(), d["id"], d["proposal"], d["decision"], d.get("value", ""))
                    self.mail.refresh(inbox=False)
                    return self.mail.db.details(self.mail.scopes(), d["id"])
                if name == "task_check_materials":
                    return await self.mail.check_materials(d["id"])
                if name == "task_attach_named":
                    return await self.mail.attach_named(d["id"], d["query"], chosen=d.get("source"))
                if name == "matched_resources":
                    obj = self.mail.db.details(self.mail.scopes(), d["id"])
                    return await self.tools.find(d.get("query") or obj["title"], "common")
                if name == "task_link_mail":
                    self.mail.db.link_source(self.mail.scopes(), d["id"], d["mail"])
                    return self.mail.db.details(self.mail.scopes(), d["id"])
                if name == "task_auto":
                    self.mail.db.resume_planning(self.mail.scopes(), d["id"])
                    self.mail.refresh(inbox=False)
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
                if name == "delivery_pick":
                    return await self.delivery.candidates(
                        d["who"], d.get("query", ""), d.get("channel", ""), d.get("path")
                    )
                if name == "delivery_preview":
                    return await self.delivery.preview(d)
                if name == "clear_mail":
                    scopes = self.mail.scopes()

                    async def clear_mail():
                        self.work_plan.clear()
                        self.mail.clear(scopes)
                        return "已清空所选 QQ 账号和微信资料的本机收件及待办。"

                    return t.plan(
                        "清空本机消息记录",
                        "将清空当前 QQ 账号和微信资料的本机消息及待办。客户端内的聊天不会改变。",
                        clear_mail,
                    )
                if name == "reset_tasks":
                    scopes=self.mail.scopes()
                    async def reset_tasks():
                        if scopes!=self.mail.scopes():
                            raise ValueError("账号已切换，请重新核对。")
                        return self.mail.reset_tasks(scopes)
                    return t.plan("重置待办","清除当前 QQ 和微信资料的已有待办、提醒及资料关联。原文保留；首次重新整理最近 24 小时，此后按进度续查。",reset_tasks)
                if name == "wx_auto":
                    await self.mail.set_wechat_auto(d.get("enabled") is True)
                    return None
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
                if name == "pointer":
                    return t.pointer_plan(d["token"], d["x"], d["y"], d["action"])
                if name == "act":
                    return t.action_plan(d["index"], d.get("value", ""))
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
                raise ValueError("未知的本地操作。")
            except asyncio.CancelledError:
                status = "cancelled"
                if name == "turn":
                    self.add("tool", "已取消本轮。")
                raise
            except Exception as exc:
                status = "failed"
                if not isinstance(exc, (ValueError, KeyError)):
                    self.maintenance.failure(name, exc)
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
                        meta = trace.view()
                        if (
                            name in {"turn", "work_targets", "work_choose", "work_action", "work_file"}
                            and row["kind"] == "answer"
                            and self.recalled
                        ):
                            meta["references"] = self.recalled
                        self.record_run(row["id"], meta, thought=trace.thought, images=trace.images)
                self.active = None
                self.active_action = ""
                self.busy = ""
                self.rev += 1
