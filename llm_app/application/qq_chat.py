"""QQ 回复用例：白名单、触发、历史和人工接管。仅依赖通用接口与标准化消息。"""
import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from ..contracts import BotStatus, ChatTarget, IncomingMessage, LogSink, ModelReplyObserver, MessageSender, QuestionAnswerer, TextGenerator, qq_number


@dataclass(frozen=True)
class BotPolicy:
    private_ids: frozenset[int] = field(default_factory=frozenset)
    group_ids: frozenset[int] = field(default_factory=frozenset)
    dry_run: bool = True
    initially_enabled: bool = True
    group_prefix: str = "/ai"
    private_prefix: str = ""
    manual_takeover: bool = True
    reply_prefix: str = "[AI] "
    max_input_chars: int = 2000
    max_reply_chars: int = 1000
    history_turns: int = 6
    history_chars: int = 6000
    queue_size: int = 8
    max_event_age: float = 300.0
    reply_interval: float = 2.0
    expected_self_id: int | None = None
    group_mention_prompt: str = "对方在群聊中 @ 了你，没有附加文字。请根据当前聊天上下文简短回应。"
    poke_prompt: str = "对方戳了戳你，请根据当前聊天上下文简短回应。"

    def __post_init__(self):
        object.__setattr__(self, "private_ids", frozenset(qq_number(value) for value in self.private_ids))
        object.__setattr__(self, "group_ids", frozenset(qq_number(value) for value in self.group_ids))
        if self.expected_self_id is not None:
            object.__setattr__(self, "expected_self_id", qq_number(self.expected_self_id))
        if min(self.max_input_chars, self.history_turns, self.history_chars, self.queue_size) <= 0:
            raise ValueError("输入、历史和队列上限必须为正数。")
        if self.max_reply_chars <= len(self.reply_prefix) + 20:
            raise ValueError("回复字数上限太小。")
        if self.max_event_age <= 0 or self.reply_interval < 0:
            raise ValueError("消息有效期和回复间隔配置不合法。")
        if not isinstance(self.group_mention_prompt, str) or len(self.group_mention_prompt) > self.max_input_chars:
            raise ValueError("GROUP_MENTION_PROMPT 必须是字符串，且不能超过 MAX_INPUT_CHARS。")
        if not isinstance(self.poke_prompt, str) or len(self.poke_prompt) > self.max_input_chars:
            raise ValueError("POKE_PROMPT 必须是字符串，且不能超过 MAX_INPUT_CHARS。")

    def allows(self, target: ChatTarget) -> bool:
        """私聊和群聊分别判断：空名单允许全部，非空名单只允许指定对象。"""
        values = self.private_ids if target.kind == "private" else self.group_ids
        return not values or target.number in values

@dataclass(frozen=True)
class ReplyJob:
    message: IncomingMessage
    epoch: int        # 全局开关/连接状态变更时递增，旧任务不能在恢复后补发。
    revision: int     # 单个会话清空或被人工接管时递增。
    queued_at: float

class QQChatService:
    """业务逻辑与通信、模型分开，便于用模拟接口独立验证。"""

    def __init__(self, model: TextGenerator, sender: MessageSender, policy: BotPolicy, log: LogSink = print,
                 *, on_model_reply: ModelReplyObserver | None = None, answerer: QuestionAnswerer | None = None,
                 on_incoming=None):
        self.model, self.sender, self.policy, self.log = model, sender, policy, log
        self.on_model_reply = on_model_reply
        self.answerer = answerer
        self.on_incoming = on_incoming
        self.enabled = policy.initially_enabled
        self.connected = False
        self.self_id = 0
        self.stopping = False
        self.epoch = 0
        self.connection_epoch = 0
        self.paused = set()
        self.revisions = {}
        self.histories = {}  # 每个好友或群独立保存历史，不相互混用。
        self._queue = asyncio.Queue(maxsize=policy.queue_size)
        self.active_generation = None
        self.active_target = None
        self._seen = OrderedDict()
        self._own_message_ids = OrderedDict()
        self._own_texts = {}  # 在发送前登记，处理“自己消息的事件先于接口响应到达”的情况。
        self._last_reply = {}
        self.completed_replies = 0
        self.failed_replies = 0
        self.reply_activity = ""

    def activity(self, target, message):
        self.reply_activity = f"{time.strftime('%H:%M:%S')} · {target} · {message}"

    @property
    def replying(self):
        return self.active_target is not None or not self._queue.empty()

    def connection_changed(self, connected: bool, self_id: int = 0):
        self.epoch += 1
        self.connection_epoch += 1
        self._cancel_generation()
        self.connected = connected
        if connected:
            if self.self_id and self.self_id != self_id:
                # 同一接口切换账号时，不能沿用另一个账号的聊天历史。
                self.histories.clear()
                self.reply_activity = ""
                self._seen.clear()
                self.paused.clear()
                self._own_message_ids.clear()
                self._own_texts.clear()
                self._last_reply.clear()
            self.self_id = self_id

    def _cancel_generation(self, target=None):
        if (
            self.active_generation and not self.active_generation.cancelling()
            and (target is None or target == self.active_target)
        ):
            self.active_generation.cancel()

    def pause(self, target=None):
        if target is None:
            self.enabled = False
            self.epoch += 1
        else:
            self.paused.add(target)
            self.revisions[target] = self.revisions.get(target, 0) + 1
        self._cancel_generation(target)

    def resume(self, target=None):
        if target is None:
            if self.enabled:
                return
            self.epoch += 1
            self.enabled = True
        else:
            if target not in self.paused:
                return
            self.paused.discard(target)
            self.revisions[target] = self.revisions.get(target, 0) + 1

    def clear(self, target=None):
        if target is None:
            self.histories.clear()
            self.epoch += 1
        else:
            self.histories.pop(target, None)
            self.revisions[target] = self.revisions.get(target, 0) + 1
        self._cancel_generation(target)

    @staticmethod
    def _remember(cache, key, limit=2048):
        cache[key] = None
        cache.move_to_end(key)
        while len(cache) > limit:
            cache.popitem(last=False)

    @staticmethod
    def _strip_prefix(text, prefix):
        if not prefix:
            return text
        if text == prefix:
            return ""
        if text.startswith(prefix + " "):
            return text[len(prefix):].strip()
        return None

    def _trigger_text(self, message):
        if message.target.kind == "group" and not message.mentioned_self:
            return None
        if message.poked_self and self.policy.poke_prompt.strip():
            # 戳一戳与 @ 一样可直接呼叫；有附言则使用附言，没有则补充事件说明。
            prefix = self.policy.private_prefix if message.target.kind == "private" else self.policy.group_prefix
            stripped = self._strip_prefix(message.text, prefix)
            text = message.text if stripped is None else stripped
            return text or self.policy.poke_prompt.strip()
        if message.target.kind == "private":
            return self._strip_prefix(message.text, self.policy.private_prefix)
        if message.mentioned_self:
            stripped = self._strip_prefix(message.text, self.policy.group_prefix)
            text = message.text if stripped is None else stripped
            # “仅 @”没有可直接发给模型的问题，但确实是在呼叫机器人。
            # 使用可配置的事件说明作为本轮输入；回复仍由模型结合系统提示和历史生成。
            # 留空 group_mention_prompt 可关闭这种触发，恢复为仅处理 @ + 正文。
            return text or self.policy.group_mention_prompt.strip()
        return None

    def handle_message(self, message: IncomingMessage):
        """此函数只做快速筛选和入队，不在 WebSocket 接收回调里等待模型。"""
        if not isinstance(message, IncomingMessage):
            raise TypeError("业务层只接收标准化的 IncomingMessage。")
        if not self.policy.allows(message.target):
            return
        age = time.time() - message.timestamp
        if age > self.policy.max_event_age or age < -60:
            return
        identity = (message.target, message.message_id)
        if identity in self._seen:
            return
        self._remember(self._seen, identity)

        if message.from_self:
            if self.on_incoming is not None and self.connected:
                self.on_incoming(message)
            # 所有自己发送的消息都不会再次触发模型，从根源上避免自问自答。
            now = time.monotonic()
            self._own_texts = {key: expiry for key, expiry in self._own_texts.items() if expiry > now}
            known_bot_message = (
                identity in self._own_message_ids
                or (message.target, message.text) in self._own_texts
            )
            if self.policy.manual_takeover and not known_bot_message:
                self.pause(message.target)
                self.log(f"[人工接管] {message.target} 已暂停，可用 /resume 恢复指定会话。")
            return

        # 本地收件箱也遵守账号范围、去重和时效；暂停自动回复仍能查看新消息。
        if self.on_incoming is not None and self.connected:
            if self.on_incoming(message) is False:
                self.activity(message.target, "已收录过的实时事件")
                return
        if message.target.kind == "group" and not message.mentioned_self:
            return
        if not self.connected or not self.enabled or message.target in self.paused:
            if self.connected:
                self.activity(message.target, "此会话已由人工接管" if message.target in self.paused else "收件时自动回复已关闭")
            return
        text = self._trigger_text(message)
        if not text:
            self.activity(message.target, "未满足该会话的触发条件")
            return
        if len(text) > self.policy.max_input_chars:
            self.log(f"[忽略] {message.target} 输入过长。")
            return
        if message.poked_self and self.policy.poke_prompt.strip():
            self.log(f"[戳一戳触发] {message.target}，发送者={message.sender_id}。")
        elif message.target.kind == "group" and message.mentioned_self and not message.text:
            self.log(f"[仅 @ 触发] {message.target}，将根据上下文生成回应。")
        message = replace(message, text=text)
        job = ReplyJob(message, self.epoch, self.revisions.get(message.target, 0), time.monotonic())
        try:
            self._queue.put_nowait(job)
            self.activity(message.target, "已入队，等待模型")
            self.log(f"[收到] {message.target}，已加入生成队列。")
        except asyncio.QueueFull:
            self.activity(message.target, "回复队列已满")
            self.log("[忽略] 等待队列已满，没有启动额外模型进程。")

    def _current(self, job):
        """生成前和发送前都要检查，不能只在收到消息时检查一次开关。"""
        target = job.message.target
        return (
            not self.stopping and self.connected and self.sender.connected and self.enabled
            and job.epoch == self.epoch
            and job.revision == self.revisions.get(target, 0)
            and target not in self.paused and self.policy.allows(target)
            and (target.kind == "private" or job.message.mentioned_self)
            and time.monotonic() - job.queued_at <= self.policy.max_event_age
        )

    def _messages(self, message):
        history = list(self.histories.get(message.target, []))
        # 历史以 user/assistant 成对删除，不留下孤立的 assistant。
        while history and (
            len(history) > self.policy.history_turns * 2
            or sum(len(item["content"]) for item in history) > self.policy.history_chars
        ):
            del history[:2]
        text = message.text
        if message.target.kind == "group":
            text = f"群成员 QQ {message.sender_id}：{text}"
        return history + [{"role": "user", "content": text}]

    async def worker(self):
        """唯一的生成工作协程：按顺序处理任务，避免同时加载多个大模型。"""
        while not self.stopping:
            job = await self._queue.get()
            sending = False
            try:
                if not self._current(job):
                    self.activity(job.message.target, "账号、开关或有效期已变化，本条已停止")
                    continue
                delay = self.policy.reply_interval - (
                    time.monotonic() - self._last_reply.get(job.message.target, 0)
                )
                if delay > 0:
                    await asyncio.sleep(delay)
                if not self._current(job):
                    continue
                messages = self._messages(job.message)
                self.active_target = job.message.target
                self.activity(job.message.target, "正在生成回复")
                # 回答策略负责搜索等前置处理，QQ 用例只管理目标、历史和发送。
                # 整个策略属于同一个可取消任务，暂停时也会取消尚未完成的网络读取。
                generation = (self.answerer.answer(messages, text=job.message.text)
                              if self.answerer is not None else self.model.generate(messages))
                self.active_generation = asyncio.create_task(generation)
                try:
                    result = await self.active_generation
                except asyncio.CancelledError:
                    if self.stopping:
                        raise
                    self.log("[取消] 本轮生成已停止，未发送回复。")
                    self.activity(job.message.target, "生成已取消")
                    continue
                finally:
                    self.active_generation = None
                if not self._current(job):
                    self.activity(job.message.target, "生成后状态已变化，未发送")
                    self.log("[丢弃] 状态已变化，本轮结果不再发送。")
                    continue

                # 生成结果交给展示回调；思考内容不进入发送正文或后续聊天历史。
                if self.on_model_reply is not None:
                    try:
                        self.on_model_reply(job.message, result)
                    except Exception as exc:
                        self.log(f"[终端显示失败] {type(exc).__name__}，继续处理最终回答。")
                body = result.text
                budget = self.policy.max_reply_chars - len(self.policy.reply_prefix)
                if len(body) > budget:
                    suffix = "…（回复过长，已截断）"
                    body = body[:budget - len(suffix)] + suffix
                text = self.policy.reply_prefix + body
                if self.policy.dry_run:
                    self.activity(job.message.target, "仅预览")
                    self.log(f"[预览，不发送] {job.message.target}\n{text}\n")
                else:
                    # 目标取自已检查的消息事件，绝不让模型指定 QQ 号或群号。
                    # 登记文本指纹后才发请求，避免程序自己的消息被误判成人工接管。
                    now = time.monotonic()
                    self._own_texts = {key: expiry for key, expiry in self._own_texts.items() if expiry > now}
                    if len(self._own_texts) >= 2048:
                        self._own_texts.pop(next(iter(self._own_texts)))
                    self._own_texts[(job.message.target, text.strip())] = time.monotonic() + 60
                    sending = True
                    self.activity(job.message.target, "回复已生成，等待 QQ 发送回执")
                    sent_id = await self.sender.send_text(job.message.target, text)
                    self._remember(self._own_message_ids, (job.message.target, sent_id))
                    self.log(f"[已发送] {job.message.target}，message_id={sent_id}")
                    self.activity(job.message.target, f"QQ 已返回发送回执 {sent_id}")
                self._last_reply[job.message.target] = time.monotonic()
                self.completed_replies += 1
                if self._current(job):
                    # 只有本轮成功处理后才提交历史。出错、取消和过期都不污染下一轮。
                    self.histories[job.message.target] = (
                        messages + [{"role": "assistant", "content": body}]
                    )[-self.policy.history_turns * 2:]
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.failed_replies += 1
                reason = str(exc).splitlines()[0][:140] if str(exc) else type(exc).__name__
                self.activity(job.message.target, ("QQ 发送回执未确认 · " if sending else "生成失败 · ") + reason)
                # 诊断只显示在本地，不把堆栈、模型路径等错误发给 QQ 联系人。
                self.log(f"[失败，未重试] {type(exc).__name__}: {exc}")
            finally:
                self.active_target = None
                self._queue.task_done()

    def status(self) -> BotStatus:
        """返回不可变状态快照；具体中文显示文本由终端界面决定。"""
        return BotStatus(
            connected=self.connected, self_id=self.self_id, enabled=self.enabled,
            dry_run=self.policy.dry_run, queued=self._queue.qsize(),
            completed=self.completed_replies, failed=self.failed_replies,
            paused=tuple(sorted(self.paused, key=str)),
        )

    async def wait_idle(self):
        await self._queue.join()

    def stop(self):
        self.stopping = True
        self.pause()
        while not self._queue.empty():
            self._queue.get_nowait()
            self._queue.task_done()
