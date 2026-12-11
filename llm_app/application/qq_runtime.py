"""QQ 组生命周期用例。依赖注入的连接与进程接口，不创建具体适配器。"""

import asyncio
import time
from ..contracts import ChatTarget, IncomingMessage, LogSink, ManagedBridge, MessageConnection, MessageConnectionError, ModelConnection
from .qq_chat import QQChatService


class QQRuntime:
    def __init__(
        self, chat: QQChatService | None, model: ModelConnection | None,
        gateway: MessageConnection | None, bridge: ManagedBridge | None,
        *, demo=False, webui_url="", log: LogSink = print,
    ):
        self.chat, self.model, self.gateway, self.bridge = chat, model, gateway, bridge
        self.demo, self.webui_url, self.log = demo, webui_url, log
        self.setup_only = chat is None
        if self.setup_only and bridge is None:
            raise ValueError("QQ 配置引导需要一个接入程序。")
        if not self.setup_only and (model is None or gateway is None):
            raise ValueError("QQ 回复用例需要模型连接和消息连接。")
        self._ready = asyncio.Event()
        self._stop = asyncio.Event()
        self._retry = asyncio.Event()
        self._demo_number = 0
        self.on_connection_failure = None

    async def wait_ready(self):
        await self._ready.wait()

    def request_stop(self):
        self._stop.set()
        self._retry.set()

    def retry_connection(self):
        self._retry.set()

    async def _network_loop(self):
        delay = 1
        while not self._stop.is_set():
            established = False
            try:
                own_id = await self.gateway.connect()
                expected = self.chat.policy.expected_self_id
                if expected is not None and own_id != expected:
                    self.log("[账号不符] 已停止，请检查 config.py 的 EXPECTED_SELF_ID 与接入账号。")
                    self.request_stop()
                    return
                self.chat.connection_changed(True, own_id)
                established = True
                attached=time.time()
                self.log(f"[已连接] 登录 QQ：{own_id}")
                delay = 1
                while not self._stop.is_set():
                    # 原始 OneBot JSON 已经在适配器内转换为 IncomingMessage。
                    msg=await self.gateway.next_message()
                    # 接入端可能在握手后回放最近事件。桌面版只收录这些事件，不追发自动回复。
                    if self.chat.on_incoming and msg.timestamp<int(attached) and self.chat.policy.allows(msg.target):
                        from dataclasses import replace
                        self.chat.on_incoming(replace(msg,replayed=True))
                        self.chat.activity(msg.target, "连接前的历史回放，仅收录")
                    else:self.chat.handle_message(msg)
            except asyncio.CancelledError:
                raise
            except MessageConnectionError as exc:
                # 只显示适配器整理过的说明，不把原始认证异常或 Token 输出到终端。
                self.log(f"[连接中断] {exc} {delay} 秒后重连。")
            except Exception as exc:
                self.log(f"[连接中断] {type(exc).__name__}，{delay} 秒后重连。")
            finally:
                self.chat.connection_changed(False)
                await self.gateway.close()
            if (not established and not self._stop.is_set() and self.on_connection_failure
                    and await self.on_connection_failure()):
                return
            try:
                await asyncio.wait_for(self._retry.wait(), timeout=delay)
            except TimeoutError:
                pass
            self._retry.clear()
            delay = min(delay * 2, 30)

    async def run(self):
        tasks = []
        try:
            if self.bridge is not None:
                if not await self.bridge.start(self._stop):
                    return
                self.webui_url = self.bridge.webui_url
                tasks.append(asyncio.create_task(self.bridge.watch(self._stop)))
                self.log(f"[SnowLuma 管理页面] {self.webui_url}")
            if self.setup_only:
                self.log(
                    "[QQ 配置引导] ONEBOT_WS_URL 为空，当前只运行 SnowLuma。\n"
                    "请在管理页面完成 QQ 接入与 OneBot 正向 WebSocket 配置。\n"
                    "然后填写 config.py 的接口与白名单，退出 QQ 组后重新运行；默认自动读取本机 SnowLuma Token。"
                )
            else:
                tasks.append(asyncio.create_task(self.chat.worker()))
                if self.demo:
                    own_id = await self.gateway.connect()
                    self.chat.connection_changed(True, own_id)
                    self.log("[本地演示] 模拟 private:10001，不连接 QQ，回复只在终端显示。")
                else:
                    tasks.append(asyncio.create_task(self._network_loop()))
                self.log("[模型调用] 请另行运行 chat.py；QQ 组不会启动或停止模型组。")
            self._ready.set()
            await self._stop.wait()
        finally:
            self.request_stop()
            if self.chat is not None:
                self.chat.stop()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            # 这里只关闭本组持有的连接；模型连接 close 不等于远端模型服务 close。
            resources = [obj for obj in (self.gateway, self.model, self.bridge) if obj is not None]
            for result in await asyncio.gather(*(obj.close() for obj in resources), return_exceptions=True):
                if isinstance(result, BaseException):
                    self.log(f"[退出清理] {type(result).__name__}: {result}")

    def inject_demo_text(self, text):
        if not self.demo or self.chat is None:
            raise ValueError("只有演示模式可以注入模拟消息。")
        self._demo_number += 1
        self.chat.handle_message(IncomingMessage(
            target=ChatTarget("private", 10001), message_id=str(self._demo_number),
            sender_id=10001, text=text, mentioned_self=False, from_self=False,
            timestamp=time.time(),
        ))
