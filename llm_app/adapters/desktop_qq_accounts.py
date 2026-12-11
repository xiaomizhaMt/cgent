"""桌面端从已配置的本机 OneBot 接口核实登录身份，不读取 QQ 客户端的登录凭据。"""

import asyncio
from urllib.parse import urlsplit
from ..contracts import MessageConnectionError
from .onebot import OneBotClient
from .snowluma_token import SnowLumaTokenSource


def local_client(cfg, account):
    uid, url = account
    token = SnowLumaTokenSource(cfg.SNOWLUMA_DIR, url, uid, log=lambda _: None)
    return OneBotClient(url, token_provider=token)


class DesktopQQAccounts:
    def __init__(self, candidates, preference, factory, selected, *, timeout=3):
        self.candidates, self.preference = candidates, preference
        self.factory, self.selected = factory, selected
        self.active, self.timeout = None, timeout
        self.primed = False

    @property
    def connected(self):
        return bool(self.active and self.active.connected)

    @property
    def self_id(self):
        return self.active.self_id if self.active else 0

    async def connect(self):
        if self.primed:
            self.primed = False
            if self.connected:
                return self.self_id
        await self.close()
        preferred, pinned = self.preference()
        choices = list(dict.fromkeys(self.candidates()))
        if pinned:
            choices = [a for a in choices if preferred and a[0] == preferred[0]]
        clients = {}
        issues = {}

        async def check(a):
            uid, url = a
            if not uid or urlsplit(url).hostname not in {"127.0.0.1", "localhost", "::1"}:
                return None
            try:
                c = self.factory(a)
                clients[a] = c
                async with asyncio.timeout(self.timeout):
                    actual = await c.connect()
                    if str(actual) != str(uid):
                        issues[a] = "登录身份与配置不符"
                        return None
                    status = await c.call_action("get_status")
                    if (
                        not isinstance(status, dict)
                        or status.get("online") is not True
                        or status.get("good") is False
                    ):
                        issues[a] = "接口未报告在线"
                        return None
                    return a
            except TimeoutError:
                issues[a] = "登录核验超时"
                return None
            except (ValueError, OSError, RuntimeError):
                issues[a] = "接口尚不可用"
                return None

        try:
            online = [a for a in await asyncio.gather(*(check(a) for a in choices)) if a]
            if not online:
                if not choices:
                    raise MessageConnectionError("未找到已配置的本机 QQ 接口。请先在 SnowLuma 配置账号。")
                info = "，".join(f"{urlsplit(a[1]).port or 80} {issues.get(a, '未验证')}" for a in choices)
                raise MessageConnectionError(
                    f"尚无已验证在线的 QQ（{info}）。请保持 QQ 登录，并确认 SnowLuma 已接入。"
                )
            same_account = next((a for a in online if preferred and a[0] == preferred[0]), None)
            target = preferred if preferred in online else same_account
            if target is None and len({uid for uid, _ in online}) == 1:
                target = online[0]
            if target is None:
                raise MessageConnectionError("有多个已登录的 QQ，请在消息里指定一次要使用的账号。")
            self.selected(target)
            self.active = clients.pop(target)
            return self.active.self_id
        finally:
            await asyncio.gather(*(c.close() for c in clients.values()), return_exceptions=True)

    async def prime(self):
        """已有账号接口可用时复用已核验的连接，不重复创建桥接进程。"""
        try:
            await self.connect()
        except MessageConnectionError:
            return False
        self.primed = True
        return True

    async def close(self):
        self.primed = False
        c, self.active = self.active, None
        if c:
            await c.close()

    def _client(self):
        if not self.connected:
            raise MessageConnectionError("QQ 尚未连接。")
        return self.active

    async def next_message(self):
        return await self._client().next_message()

    async def call_action(self, *a, **kw):
        return await self._client().call_action(*a, **kw)

    async def send_text(self, *a, **kw):
        return await self._client().send_text(*a, **kw)
