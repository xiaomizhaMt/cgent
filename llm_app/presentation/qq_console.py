"""QQ 终端命令适配器。联系人消息不会进入这段控制命令解析逻辑。"""

import asyncio
from ..application.qq_runtime import QQRuntime
from ..application.qq_chat import BotPolicy
from ..contracts import BotStatus, ChatTarget, IncomingMessage, LogSink, ModelReply, ModelReplyObserver
from .console import run_console


CONTROL_HELP = (
    "/status 查看状态 | /pause 暂停 | /resume 恢复 | /clear 清空历史 | /quit 退出\n"
    "会话控制示例：/pause private 123456789，/resume group 123456789\n"
    "/wait 等待队列处理完成；命令只在这个本机终端生效。"
)


def make_thinking_logger(log: LogSink = print, *, thinking_requested: bool | None = None) -> ModelReplyObserver:
    """把模型思考显示在本机终端；与 QQ 发送逻辑分开。"""
    def show(message: IncomingMessage, reply: ModelReply):
        content = reply.thinking.strip()
        if not content:
            if thinking_requested is True:
                content = "（本轮已请求思考，但模型返回的思考文字为空，可能直接给出了回答。）"
            elif thinking_requested is False:
                content = "（本轮 QQ 请求未开启思考；修改 BOT_THINK 并保存后，需重启 qq_bot.py。）"
            else:
                content = "（本轮未返回可显示的思考内容。）"
        requested = "未提供" if thinking_requested is None else "开" if thinking_requested else "关"
        log(
            f"\n【模型思考】{message.target} | 提问者={message.sender_id} | 思考请求={requested} | 模型耗时={reply.elapsed_seconds:.1f} 秒\n"
            f"{content}\n【思考显示结束】\n"
        )
    return show


def format_reply_scope(policy: BotPolicy):
    private = f"仅 {len(policy.private_ids)} 个 QQ" if policy.private_ids else "全部"
    groups = f"仅 {len(policy.group_ids)} 个群" if policy.group_ids else "全部"
    trigger = f"@本账号或 {policy.group_prefix} 前缀" if policy.group_prefix else "@本账号"
    if policy.poke_prompt.strip():
        trigger += "或戳本账号"
    return f"回复范围：私聊={private} | 群聊={groups}（需{trigger}）"


def format_status(status: BotStatus):
    paused = ", ".join(str(target) for target in status.paused) or "无"
    return (
        f"连接={'已连接' if status.connected else '未连接'} | QQ={status.self_id or '未知'} | "
        f"自动回复={'开' if status.enabled else '关'} | "
        f"发送模式={'仅预览' if status.dry_run else '实际发送'} | "
        f"排队={status.queued} | 已处理={status.completed} | 失败={status.failed} | 暂停会话={paused}"
    )


class QQConsole:
    def __init__(self, runtime: QQRuntime, log=print):
        self.runtime, self.log = runtime, log

    async def handle_line(self, line):
        text = line.strip()
        if not text:
            return True
        parts = text.split()
        name = parts[0]
        if name in ("/quit", "/exit"):
            self.runtime.request_stop()
            return False
        if self.runtime.setup_only:
            if name == "/status":
                self.log("[QQ 配置引导] " + self.runtime.bridge.status)
            else:
                self.log("当前为 QQ 配置引导；/status 查看状态，/quit 退出。请配置 config.py 后重启 QQ 组。")
            return True
        chat = self.runtime.chat
        if name == "/status":
            self.log(format_status(chat.status()))
            self.log(format_reply_scope(chat.policy))
            if self.runtime.bridge is not None:
                self.log("SnowLuma：" + self.runtime.bridge.status)
            try:
                info = await self.runtime.model.status()
                self.log(f"模型组：{info['model']}，{'可用' if info['enabled'] else '已暂停'}")
            except Exception as exc:
                self.log(f"模型组不可用：{exc}")
        elif name in ("/pause", "/resume", "/clear"):
            target = None
            if len(parts) == 3:
                target = ChatTarget(parts[1], parts[2])
            elif len(parts) != 1:
                raise ValueError("示例：/pause，或 /pause private 123456789")
            getattr(chat, name[1:])(target)
            self.log(format_status(chat.status()))
        elif name == "/wait":
            await chat.wait_idle()
        elif name in ("/help", "/?"):
            self.log(CONTROL_HELP)
        elif self.runtime.demo and (not text.startswith("/") or (
            chat.answerer is not None and chat.answerer.is_command(text)
        )):
            self.runtime.inject_demo_text(text)
        else:
            self.log("未知命令。" + CONTROL_HELP)
        return True

    def start_console(self, read_line=None):
        intro = "[QQ 配置引导] /status 查看状态 | /quit 退出" if self.runtime.setup_only else CONTROL_HELP
        if not self.runtime.setup_only:
            intro += "\n" + format_reply_scope(self.runtime.chat.policy)
            if self.runtime.chat.answerer is not None:
                prefix = self.runtime.chat.answerer.command_prefix
                intro += f"\n联网提问：私聊 {prefix} 问题；群聊 @本账号 {prefix} 问题（同一条消息）。"
                intro += f"\n普通对话自动判断联网：{'开' if self.runtime.chat.answerer.automatic_search else '关'}。"
        run_console(self.runtime, self.handle_line, prompt="bot> ", intro=intro, log=self.log, read_line=read_line)


async def demo_once(runtime: QQRuntime, message: str):
    running = asyncio.create_task(runtime.run())
    ready = asyncio.create_task(runtime.wait_ready())
    try:
        done, _ = await asyncio.wait((running, ready), return_when=asyncio.FIRST_COMPLETED)
        if running in done:
            await running
            raise RuntimeError("演示在就绪前结束。")
        await ready
        runtime.inject_demo_text(message)
        await runtime.chat.wait_idle()
        if runtime.chat.completed_replies == 0:
            raise RuntimeError("演示没有生成可发送的回答，请查看上方诊断信息。")
    finally:
        ready.cancel()
        runtime.request_stop()
        await asyncio.gather(ready, return_exceptions=True)
        await running
