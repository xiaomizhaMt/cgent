"""当前桌面会话的待发送消息。每条绑定提交时的图片和材料，只有队首能被领取一次。"""

import asyncio
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass

from .application.desktop_intent import dispatch
from .application.turn_guidance import guidance
from .desktop_maintenance import maintenance_request


@dataclass
class QueuedTurn:
    id: str
    text: str
    images: tuple
    source: object
    scope: tuple
    provider: tuple | None


class TurnQueue:
    def __init__(self, app):
        self.app = app
        self.items = []
        self.seen = deque(maxlen=128)
        self.active = None
        self.task = None
        self.paused = False
        self.generating = None
        self.guides = []
        self.entry = None

    def scope(self):
        return self.app.account[0], self.app.mail.wx_profile, self.app.tools.wechat.target

    def provider(self):
        remote = self.app.providers.remote
        return (remote.base, remote.model) if remote else None

    def current_task(self):
        if self.task:
            return self.task
        if self.app.active_action in {"turn", "work_resume", "selection_help", "schedule_create", "memory_compact", "memory_adjust"}:
            return self.app.active
        return None

    def view(self):
        return {
            "rev": self.app.rev,
            "paused": self.paused,
            "active": self.active,
            "mode": self.app.prefs.get("send_mode", "queue"),
            "canGuide": self.generating is not None and not self.generating.done() and not self.paused,
            "items": [
                {
                    "id": i.id,
                    "text": i.text,
                    "images": [p.name for p in i.images],
                    "source": i.source.title if i.source else "",
                    "canGuide": self.can_guide(i),
                }
                for i in self.items
            ],
        }

    def can_guide(self, item):
        return (
            not self.paused
            and self.entry is not None
            and not item.images
            and item.provider == self.entry.provider == self.provider()
            and (item.source is None or item.source == self.entry.source)
            and sum(map(len, self.guides)) + len(item.text) <= 5000
            and self.generating is not None
            and not self.generating.done()
        )

    @contextmanager
    def steering(self, entry):
        token = guidance.set(self.generate if entry is not None and self.entry is entry else None)
        try:
            yield
        finally:
            guidance.reset(token)

    def guided_text(self, original):
        return original + "".join("\n\n用户补充要求\n" + text for text in self.guides)

    def guide(self, item, active_id):
        if self.active != active_id or not self.can_guide(item):
            raise ValueError("当前生成阶段已变化，这条消息仍在队列中。")
        self.app.add("user", item.text)
        self.items.remove(item)
        self.guides.append(item.text)
        self.generating.cancel()

    async def generate(self, model, messages, options):
        while True:
            revision = len(self.guides)
            final = {**messages[-1], "content": self.guided_text(messages[-1]["content"])}
            self.generating = asyncio.create_task(model.generate([*messages[:-1], final], options))
            self.app.rev += 1
            try:
                result = await self.generating
                if len(self.guides) == revision:
                    return result
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling() or len(self.guides) == revision:
                    raise
            finally:
                self.generating = None
                self.app.rev += 1
            # 丢弃旧草稿，保留已完成的工具步骤。仅重新生成回答，不重新进入 turn 分派。
            if run := self.app.live_run:
                run.text = run.thought = ""
                run.thought_done = False
                mark = f"guide-{len(self.guides)}"
                run.event("step", {"key": mark, "label": "插入本轮引导"})
                run.event("ended", {"key": mark, "ok": True})

    @staticmethod
    def text(value):
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= 5000:
            raise ValueError("请输入 1～5000 个字符。")
        return value.strip()

    def submit(self, data):
        key = data.get("id")
        if not isinstance(key, str) or not 1 <= len(key) <= 80:
            raise ValueError("消息编号无效。")
        if key in self.seen or any(i.id == key for i in self.items):
            return self.view()
        if len(self.items) >= 20:
            raise ValueError("已有 20 条待发送消息，请先处理或移除其中一条。")
        text = self.text(data.get("text"))
        if not self.app.session.started and not maintenance_request(text):
            raise ValueError("请先启动助手。")
        tools = self.app.tools
        item = QueuedTurn(key, text, tuple(tools.images), tools.source, self.scope(), self.provider())
        active = self.current_task()
        interrupt = not self.paused and active and self.app.prefs.get("send_mode") == "interrupt"
        self.items.insert(0 if interrupt else len(self.items), item)
        tools.images.clear()
        self.seen.append(key)
        self.app.rev += 1
        if self.app.prefs.get("send_mode") == "steer" and self.can_guide(item):
            self.guide(item, self.active)
        if interrupt:
            active.cancel()
        return self.view()

    def action(self, data):
        op = data.get("op")
        if op == "pause":
            self.paused = True
            task = self.current_task()
            if task and (not data.get("active") or self.active == data["active"]):
                task.cancel()
        elif op == "resume":
            self.paused = False
        elif op == "mode" and data.get("mode") in {"queue", "steer", "interrupt"}:
            self.app.settings(send_mode=data["mode"])
        elif op in {"edit", "remove", "guide", "first"}:
            item = next((i for i in self.items if i.id == data.get("id")), None)
            if item is None:
                raise ValueError("这条消息已经离开队列。")
            if op == "edit":
                item.text = self.text(data.get("text"))
                item.scope = self.scope()
                item.provider = self.provider()
            elif op == "guide":
                self.guide(item, data.get("active"))
            elif op == "first":
                self.items.remove(item)
                self.items.insert(0, item)
            else:
                self.items.remove(item)
        else:
            raise ValueError("未知队列操作。")
        self.app.rev += 1
        return self.view()

    async def run(self, key):
        app = self.app
        if self.paused or self.task or app.gate.locked() or not self.items or self.items[0].id != key:
            return {"queueWaiting": True}
        item = self.items[0]
        if item.provider != self.provider():
            self.paused = True
            app.rev += 1
            raise ValueError("排队期间模型来源已变化，请编辑或移除该条消息。")
        if not app.session.started and not maintenance_request(item.text):
            self.paused = True
            app.rev += 1
            raise ValueError("服务已停止，待发送消息已保留。")
        scope = self.scope()
        if item.scope != scope:
            try:
                outgoing = dispatch(item.text, app.latest_draft)
                channel = outgoing.channel if outgoing else None
                if not channel and (attachment := app.delivery.parse(item.text)):
                    channel = {"QQ": "qq", "微信": "wechat", "": "both"}[attachment[2]]
            except ValueError:
                channel = "both"
            if (channel in {"qq", "both"} and item.scope[0] != scope[0]) or (
                channel in {"wechat", "both"} and item.scope[1:] != scope[1:]
            ):
                self.paused = True
                app.rev += 1
                raise ValueError("排队期间发件身份或绑定会话已变化，请编辑或移除该条消息。")
        self.items.pop(0)
        self.active, self.task = key, asyncio.current_task()
        self.entry = item
        self.guides = []
        app.rev += 1
        try:
            result = await app._execute("turn", {"text": item.text}, queued_entry=item)
            if (
                self.items
                and isinstance(result, dict)
                and any(k in result for k in ("plan", "delivery", "work"))
            ):
                self.paused = True
            return result
        except asyncio.CancelledError:
            return {"cancelled": True}
        except Exception:
            if self.items:
                self.paused = True
            raise
        finally:
            self.active = self.task = None
            self.entry = None
            self.guides = []
            app.rev += 1
