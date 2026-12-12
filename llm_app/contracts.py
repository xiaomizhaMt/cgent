"""跨模块契约：只定义数据、校验和接口，不导入配置、网络库或模型引擎。

应用层通过 Protocol 描述“需要什么能力”，具体实现由入口的组装代码提供。
这样可以替换模型引擎或消息平台，而不用改动会话和回复规则。
"""

import math
from dataclasses import dataclass
from typing import Callable, Literal, Protocol, TypedDict, get_args


LogSink = Callable[[str], None]


class ModelError(RuntimeError):
    """模型调用失败、被拒绝或返回了无效数据。"""


class MessageConnectionError(RuntimeError):
    """可向用户显示的消息连接错误；说明中不得包含 Token 或原始认证响应。"""


class SearchError(RuntimeError):
    """可显示的搜索错误；不携带响应正文、凭据或底层网络异常。"""


class Message(TypedDict):
    role: Literal["system", "user", "assistant"]
    content: str


def validate_messages(messages: list[Message]) -> list[Message]:
    if not isinstance(messages, list) or not messages:
        raise ModelError("messages 必须是非空列表。")
    cleaned = []
    for index, item in enumerate(messages):
        if not isinstance(item, dict):
            raise ModelError("每条消息必须包含 role 和 content。")
        role, content = item.get("role"), item.get("content")
        if role not in ("system", "user", "assistant") or not isinstance(content, str):
            raise ModelError("当前只支持 system/user/assistant 的纯文本消息。")
        if role == "system" and index != 0:
            raise ModelError("system 消息只能位于最前面。")
        cleaned.append({"role": role, "content": content})
    if cleaned[-1]["role"] != "user" or not cleaned[-1]["content"].strip():
        raise ModelError("最后一条消息必须是非空的 user 提问。")
    return cleaned


GenerationPurpose = Literal[
    "work_plan", "work_check", "work_draft", "selection_help",
    "chat", "search_decision", "desktop_edit", "desktop_pick", "conversation_summary", "memory_edit",
    "message_reply", "outbound_draft", "message_search_decision", "inbox_tasks", "inbox_followup", "inbox_review", "inbox_group", "inbox_group_verify",
    "schedule_plan", "schedule_report", "computer_step", "fault_repair", "repair_expectation", "inbox_target", "inbox_answer", "chat_tool",
]
_PURPOSES = get_args(GenerationPurpose)


@dataclass(frozen=True)
class GenerationOptions:
    """通用请求选项；None 使用默认值，purpose 仅选择模型服务预定义的任务。"""
    thinking: bool | None = None
    max_tokens: int | None = None
    purpose: GenerationPurpose | None = None
    temperature: float | None = None

    def __post_init__(self):
        if self.purpose is not None and self.purpose not in _PURPOSES:
            raise ModelError("未知的模型任务。")
        if self.temperature is not None and (
            isinstance(self.temperature, bool) or not isinstance(self.temperature, (int, float))
            or not math.isfinite(self.temperature) or not 0 <= self.temperature <= 2
        ):
            raise ModelError("请求 temperature 应为 0～2 的有限数值。")
        if self.thinking is not None and not isinstance(self.thinking, bool):
            raise ModelError("thinking 必须是布尔值。")
        if self.max_tokens is not None and (
            isinstance(self.max_tokens, bool) or not isinstance(self.max_tokens, int)
            or self.max_tokens <= 0
        ):
            raise ModelError("max_tokens 必须是正整数。")

    def as_dict(self):
        return {key: value for key, value in (
            ("thinking", self.thinking), ("max_tokens", self.max_tokens),
            ("purpose", self.purpose), ("temperature", self.temperature)
        ) if value is not None}


@dataclass(frozen=True)
class ModelReply:
    text: str
    thinking: str
    elapsed_seconds: float

    def __post_init__(self):
        if not isinstance(self.text, str) or not self.text.strip() or not isinstance(self.thinking, str):
            raise ModelError("模型没有返回有效的最终回答。")
        if (
            isinstance(self.elapsed_seconds, bool)
            or not isinstance(self.elapsed_seconds, (int, float))
            or not math.isfinite(self.elapsed_seconds) or self.elapsed_seconds < 0
        ):
            raise ModelError("模型返回的耗时无效。")


@dataclass(frozen=True)
class ModelInfo:
    model: str
    context_size: int
    max_tokens: int
    thinking: bool


def qq_number(value) -> int:
    """统一会话标识；不会根据模型输出决定回复对象。"""
    if isinstance(value, bool):
        raise ValueError("QQ 标识不能是布尔值。")
    text = str(value)
    if not text.isascii() or not text.isdigit() or not 0 < int(text) < 2**63:
        raise ValueError("QQ 标识必须是正整数。")
    return int(text)


@dataclass(frozen=True)
class ChatTarget:
    kind: Literal["private", "group"]
    number: int

    def __post_init__(self):
        if self.kind not in ("private", "group"):
            raise ValueError("聊天类型只能是 private 或 group。")
        object.__setattr__(self, "number", qq_number(self.number))

    def __str__(self):
        return f"{self.kind}:{self.number}"


@dataclass(frozen=True)
class IncomingMessage:
    """已解析的消息，业务层不需要认识 OneBot JSON 或 CQ 码。

    仅 @ 或戳本账号时 text 可以为空；如何补充模型输入由业务层决定。
    """
    target: ChatTarget
    message_id: str
    sender_id: int
    text: str
    mentioned_self: bool
    from_self: bool
    timestamp: float
    poked_self: bool = False
    target_name: str = ""
    source_text: str = ""
    sender_name: str = ""
    file_names: tuple[str, ...] | None = None
    replayed: bool = False

    def __post_init__(self):
        if not isinstance(self.target, ChatTarget) or not isinstance(self.message_id, str) or not self.message_id:
            raise ValueError("消息目标和标识无效。")
        object.__setattr__(self, "sender_id", qq_number(self.sender_id))
        if not isinstance(self.text, str) or not isinstance(self.mentioned_self, bool) or not isinstance(self.from_self, bool):
            raise ValueError("标准化消息的文本或标记无效。")
        if not isinstance(self.poked_self, bool):
            raise ValueError("戳一戳标记必须是布尔值。")
        if isinstance(self.timestamp, bool) or not isinstance(self.timestamp, (int, float)) or not math.isfinite(self.timestamp):
            raise ValueError("消息时间戳无效。")


# 展示层可订阅生成结果；回调不负责 QQ 发送，也不修改消息或模型结果。
ModelReplyObserver = Callable[[IncomingMessage, ModelReply], None]


@dataclass(frozen=True)
class BotStatus:
    connected: bool
    self_id: int
    enabled: bool
    dry_run: bool
    queued: int
    completed: int
    failed: int
    paused: tuple[ChatTarget, ...]


class TextGenerator(Protocol):
    async def generate(self, messages: list[Message], options: GenerationOptions | None = None) -> ModelReply: ...


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    snippet: str


@dataclass(frozen=True)
class WebPage:
    url: str
    text: str


class SearchProvider(Protocol):
    async def search(self, query: str, limit: int) -> list[SearchResult]: ...


@dataclass(frozen=True)
class SearchDecision:
    search: bool
    query: str = ""

    def __post_init__(self):
        if not isinstance(self.search, bool) or not isinstance(self.query, str):
            raise SearchError("模型联网判断的字段类型无效。")
        if self.search and not self.query.strip():
            raise SearchError("模型选择了搜索，但没有给出查询词。")
        if not self.search and self.query:
            raise SearchError("模型选择直接回答时，query 应为空字符串。")


class SearchDecider(Protocol):
    async def decide(self, messages: list[Message], *, text: str) -> SearchDecision: ...


class PageReader(Protocol):
    async def read(self, url: str) -> WebPage: ...


class QuestionAnswerer(Protocol):
    """对话用例可选的回答策略；不改变底层模型生成与 RPC 协议。

    text 是本轮原始提问，用于识别命令；messages 可包含群成员标记和历史。
    两者分开传递，搜索模块就不必解析 QQ 特有的文本格式。
    """
    command_prefix: str
    automatic_search: bool
    def is_command(self, text: str) -> bool: ...
    async def answer(self, messages: list[Message], *, text: str,
                     options: GenerationOptions | None = None, memory: str = "") -> ModelReply: ...


class ModelBackend(TextGenerator, Protocol):
    @property
    def info(self) -> ModelInfo: ...
    async def close(self) -> None: ...


class ModelConnection(TextGenerator, Protocol):
    async def status(self) -> dict: ...
    async def close(self) -> None: ...


class MessageSender(Protocol):
    @property
    def connected(self) -> bool: ...
    async def send_text(self, target: ChatTarget, text: str) -> str: ...


class MessageConnection(MessageSender, Protocol):
    async def connect(self) -> int: ...
    async def next_message(self) -> IncomingMessage: ...
    async def close(self) -> None: ...


class StopSignal(Protocol):
    def is_set(self) -> bool: ...
    async def wait(self) -> bool: ...


class ManagedBridge(Protocol):
    @property
    def status(self) -> str: ...
    @property
    def webui_url(self) -> str: ...
    async def start(self, stop_event: StopSignal | None = None) -> bool: ...
    async def watch(self, stop_event: StopSignal) -> None: ...
    async def close(self) -> None: ...


class ModelRequestHandler(TextGenerator, Protocol):
    def status(self) -> dict: ...


class Listener(Protocol):
    async def start(self) -> None: ...
    async def close(self) -> None: ...


class ConsoleRuntime(Protocol):
    async def run(self) -> None: ...
    async def wait_ready(self) -> None: ...
    def request_stop(self) -> None: ...
