"""本地演示用消息连接，不建立网络，也不能发送真实消息。"""

import asyncio


class DemoMessageConnection:
    connected = False

    async def connect(self):
        self.connected = True
        return 10000

    async def next_message(self):
        await asyncio.Future()

    async def send_text(self, target, text):
        raise RuntimeError("演示模式禁止发送真实消息。")

    async def close(self):
        self.connected = False
