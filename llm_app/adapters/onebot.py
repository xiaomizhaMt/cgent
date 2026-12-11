"""OneBot v11 适配器：把平台事件转换成通用 IncomingMessage，并发送纯文本。"""
import asyncio
import hashlib
import json
import math
import re
import time
import uuid
from typing import Callable
from urllib.parse import urlsplit
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHeaderValue, InvalidStatus
from ..mail_materials import attachment_names, file_name
from ..contracts import ChatTarget, IncomingMessage, MessageConnectionError, qq_number


class QQConnectionError(MessageConnectionError):
    pass

class QQActionError(RuntimeError):
    pass

def _parse_poke_notice(event: dict, self_id: int) -> IncomingMessage | None:
    """将定向戳一戳通知转换成会话事件；只接收别人戳本账号。"""
    if event.get("notice_type") != "notify" or event.get("sub_type") != "poke":
        return None
    try:
        own_id = qq_number(self_id)
        if qq_number(event.get("self_id")) != own_id or qq_number(event.get("target_id")) != own_id:
            return None
        group_id = event.get("group_id")
        if isinstance(group_id, bool):
            return None
        if group_id in (None, 0, "0"):
            # SnowLuma 私聊的 user_id 是会话对端，sender_id 才是实际戳人者。
            peer_id = qq_number(event.get("user_id"))
            sender_id = qq_number(event.get("sender_id", peer_id))
            if sender_id != peer_id:
                return None  # 对端与发送者不符时，不猜测该回复谁。
            target = ChatTarget("private", peer_id)
        else:
            sender_id = qq_number(event.get("user_id"))
            target = ChatTarget("group", group_id)
        if sender_id == own_id:
            return None
        raw_time = event.get("time")
        if isinstance(raw_time, bool):
            return None
        timestamp = float(raw_time)
        if not math.isfinite(timestamp) or timestamp <= 0:
            return None
    except (ValueError, TypeError, OverflowError):
        return None
    # 通知没有标准 message_id，用会话、双方账号与事件时间生成稳定的去重标识。
    # 同一发送者在同一时间戳的重复通知会合并，不能凭空区分没有独立编号的事件。
    message_id = f"poke:{own_id}:{sender_id}:{target}:{timestamp}"
    return IncomingMessage(target, message_id, sender_id, "", False, False, timestamp, poked_self=True)


def source_text(message):
    """另存文字与可见消息段标记。模型的触发文本不替代来信原文。"""
    if isinstance(message,str):return message
    parts=[]
    for seg in message if isinstance(message,list) else []:
        if not isinstance(seg,dict) or not isinstance(seg.get("data"),dict):continue
        k,d=seg.get("type"),seg["data"]
        if k=="text":parts.append(str(d.get("text","")))
        elif k=="at":parts.append("@"+str(d.get("qq","")))
        elif k=="reply":parts.append("[引用消息 "+str(d.get("id",""))+"]")
        elif k=="file":
            name = file_name(d)
            parts.append("[file " + str(name) + "]" if name else "[file]")
        else:parts.append("["+str(k or "消息段")+(" "+str(d["name"]) if d.get("name") else "")+"]")
    return "".join(parts)


def _file_notice(event, self_id):
    group = event.get("notice_type") == "group_upload"
    try:
        owner = qq_number(event["self_id"])
        sender = qq_number(event["user_id"])
        target = ChatTarget("group", event["group_id"]) if group else ChatTarget("private", sender)
        file = event["file"]
        name = file["name"]
        fid = file.get("id") or (file.get("url") if not group else None)
        stamp = float(event["time"])
        if (owner != self_id or not group and sender == owner or not isinstance(name, str) or not 0 < len(name.strip()) <= 255
                or not isinstance(fid, (str, int)) or not fid or not math.isfinite(stamp) or stamp <= 0):
            return None
    except (ValueError, KeyError, TypeError, OverflowError):
        return None
    # 通知只有文件 ID。将其用于本地去重，不能当作可访问的文件路径。
    fingerprint = hashlib.sha256(f"{sender}:{stamp}:{fid}".encode()).hexdigest()[:24]
    return IncomingMessage(target, "file:" + fingerprint, sender, "", False, sender == owner, stamp,
                           source_text=source_text([{"type":"file", "data":{"name":name}}]), file_names=(name,))


def parse_message(event: dict, self_id: int) -> IncomingMessage | None:
    """解析文字、@ 和戳一戳；媒体内容本身不会传给文字模型。"""
    if not isinstance(event, dict):
        return None
    if event.get("post_type") == "notice":
        if event.get("notice_type") in ("group_upload", "offline_file"):
            return _file_notice(event, self_id)
        return _parse_poke_notice(event, self_id)
    if event.get("post_type") not in ("message", "message_sent"):
        return None
    if event.get("message_type") not in ("private", "group"):
        return None
    try:
        if qq_number(event.get("self_id")) != self_id:
            return None
        user_id = qq_number(event.get("user_id"))
        sender = event.get("sender")
        if not isinstance(sender, dict):
            sender = {}
        sender_id = qq_number(sender.get("user_id", user_id))
        from_self = event.get("post_type") == "message_sent" or self_id in (user_id, sender_id)
        if event["message_type"] == "group":
            target = ChatTarget("group", event.get("group_id"))
        elif from_self:
            # 不同接入工具对自己发出的私聊使用不同扩展字段。
            peer = event.get("target_id") or event.get("peer_id")
            if peer is None and user_id != self_id:
                peer = user_id
            if peer is None or qq_number(peer) == self_id:
                return None  # 无法确定对端时不猜测，避免暂停错误的聊天。
            target = ChatTarget("private", peer)
        else:
            target = ChatTarget("private", user_id)
        message_id = event.get("message_id")
        if isinstance(message_id, bool) or not isinstance(message_id, (int, str)):
            return None
        if not str(message_id).removeprefix("-").isdigit():
            return None
        timestamp = float(event.get("time", time.time()))
        if not math.isfinite(timestamp):
            return None
    except (ValueError, TypeError):
        return None

    text_parts, mentioned, has_poke = [], False, False
    message = event.get("message")
    if isinstance(message, list):
        for segment in message:
            if not isinstance(segment, dict):
                continue
            data = segment.get("data") or {}
            if not isinstance(data, dict):
                continue
            if segment.get("type") == "text" and isinstance(data.get("text"), str):
                text_parts.append(data["text"])
            elif segment.get("type") == "at":
                mentioned = mentioned or str(data.get("qq")) == str(self_id)
            elif segment.get("type") == "poke":
                has_poke = True
    elif isinstance(message, str):
        # 兼容 CQ 字符串格式。推荐在 QQ 接入工具中选择“消息段数组”。
        mentioned = any(
            ("qq=" + str(self_id)) in segment[1].split(",")
            for segment in re.finditer(r"\[CQ:at,([^\]]+)\]", message)
        )
        has_poke = bool(re.search(r"\[CQ:poke(?:,|\])", message))
        text = re.sub(r"\[CQ:[^\]]*\]", "", message)
        for encoded, decoded in (("&#91;", "["), ("&#93;", "]"), ("&#44;", ","), ("&amp;", "&")):
            text = text.replace(encoded, decoded)
        text_parts.append(text)
    else:
        return None
    text = "".join(text_parts).strip()
    # 私聊戳一戳消息的接收对象就是本账号；群内消息段若无对象，必须同时 @ 本账号。
    poked_self = has_poke and not from_self and (target.kind == "private" or mentioned)
    # OneBot 将 @ 放在独立的 at 消息段中；纯 @ 消息的 text 必然为空。
    # 保留“别人群内 @ 本账号”的空正文事件，交给业务层决定如何回应。
    # 此处不编造用户问题；图片/空消息/@全体/@其他账号仍不会凭空触发模型。
    has_file = ("[CQ:file," in message if isinstance(message, str) else
                any(isinstance(seg, dict) and seg.get("type") == "file" for seg in message))
    if not text and not has_file and not poked_self and not (target.kind == "group" and mentioned and not from_self):
        return None
    sender = event.get("sender")
    name = event.get("group_name") if target.kind == "group" else (
        sender.get("remark") or sender.get("nickname") if isinstance(sender,dict) else "")
    return IncomingMessage(target, str(message_id), sender_id, text, mentioned, from_self, timestamp,
                           poked_self=poked_self, target_name=name[:100] if isinstance(name,str) else "",
                           source_text=source_text(message),
                           file_names=attachment_names(message),
                           sender_name=str((sender or {}).get("card") or (sender or {}).get("nickname") or "")[:120] if isinstance(sender,dict) else "")

class OneBotClient:
    """一条 WebSocket 同时接收事件和 API 响应；只允许一个协程执行 recv。"""

    def __init__(self, url: str, access_token: str = "", timeout: float = 15.0,
                 *, token_provider: Callable[[], str] | None = None):
        parsed = urlsplit(url)
        if parsed.scheme not in ("ws", "wss") or not parsed.hostname:
            raise ValueError("请填写 ws:// 或 wss:// 开头的正向 WebSocket 地址。")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("地址中不要放凭据或查询参数；请通过 ONEBOT_TOKEN_SOURCE 选择令牌来源。")
        if parsed.path.rstrip("/") in ("/api", "/event"):
            raise ValueError("请使用同时支持 API 和事件的根接口，而不是 /api 或 /event。")
        self.url = url
        self._token = access_token
        self._token_provider = token_provider
        self.timeout = timeout
        self.self_id = 0
        self.connected = False
        self._socket = None
        self._reader = None
        self._pending = {}
        self._events = asyncio.Queue(maxsize=256)
        self._send_lock = asyncio.Lock()

    async def connect(self):
        await self.close()
        self._events = asyncio.Queue(maxsize=256)
        # Token 只在内存和 Authorization 请求头中使用，不打印也不写入新文件。
        # 提供者每次连接时重新读取；自动模式不会被旧终端的环境变量覆盖。
        token = self._token_provider() if self._token_provider is not None else self._token
        if not isinstance(token, str) or any(not 33 <= ord(char) <= 126 for char in token):
            raise QQConnectionError("OneBot Token 含有无效字符；请使用真实授权 Token，不能填写中文说明、空格或换行。")
        headers = {"Authorization": "Bearer " + token} if token else {}
        # proxy=None：明确直连配置的接入工具，避免系统代理转发本机 QQ 接口。
        try:
            self._socket = await connect(
                self.url, additional_headers=headers, proxy=None,
                open_timeout=10, close_timeout=3, ping_interval=20, ping_timeout=20,
                max_size=1024 * 1024, max_queue=32,
            )
        except InvalidStatus as exc:
            status = exc.response.status_code
            hint = "授权 Token 被拒绝，请检查令牌来源与 WS 服务端配置" if status in {401, 403} else "请核对 WS 地址、路径和服务是否就绪"
            raise QQConnectionError(f"OneBot 握手失败（HTTP {status}）：{hint}。") from None
        except InvalidHeaderValue:
            raise QQConnectionError("OneBot 握手的 HTTP 头无效，请检查授权 Token 与 WS 接口配置。") from None
        except ConnectionRefusedError:
            raise QQConnectionError("OneBot WS 端口尚未监听，请确认 SnowLuma 账号在线且 WS 服务端已启用。") from None
        except TimeoutError:
            raise QQConnectionError("连接 OneBot WS 超时，请检查接口地址和接入程序状态。") from None
        self.connected = True
        self._reader = asyncio.create_task(self._read_loop())
        try:
            info = await self.call_action("get_login_info")
            self.self_id = qq_number(info["user_id"])
        except BaseException:
            await self.close()
            raise
        return self.self_id

    async def _read_loop(self):
        try:
            async for raw in self._socket:
                try:
                    packet = json.loads(raw)
                except (ValueError, UnicodeError):
                    continue
                if not isinstance(packet, dict):
                    continue
                # echo 是我们生成的请求编号，用它找到正在等待的 Future。
                echo = packet.get("echo")
                if isinstance(echo, str) and echo in self._pending:
                    future = self._pending[echo]
                    if not future.done():
                        future.set_result(packet)
                elif "post_type" in packet:
                    try:
                        self._events.put_nowait(packet)
                    except asyncio.QueueFull:
                        # 消费不过来时丢弃新事件，不无限积累联系人消息。
                        pass
        except ConnectionClosed:
            pass
        finally:
            self.connected = False
            for future in list(self._pending.values()):
                if not future.done():
                    future.set_exception(QQConnectionError("QQ 接入连接已断开。"))
            # 清掉旧事件并放入结束标志，唤醒等待消息的协程。
            while not self._events.empty():
                self._events.get_nowait()
            self._events.put_nowait(None)

    async def next_event(self) -> dict:
        event = await self._events.get()
        if event is None:
            raise QQConnectionError("事件连接已断开。")
        return event

    async def call_action(self, action: str, params: dict | None = None) -> dict:
        """调用 OneBot API。超时后不自动重发，发送动作可能已经到达 QQ。"""
        if not self.connected or self._socket is None:
            raise QQConnectionError("QQ 接入工具尚未连接。")
        echo = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self._pending[echo] = future
        try:
            async with self._send_lock:
                await self._socket.send(json.dumps({
                    "action": action, "params": params or {}, "echo": echo,
                }, ensure_ascii=False))
            try:
                response = await asyncio.wait_for(future, self.timeout)
            except TimeoutError as exc:
                raise QQConnectionError("接口响应超时，执行结果未知；不会自动重复发送。") from exc
            if response.get("status") != "ok" or response.get("retcode") != 0:
                raise QQActionError(
                    f"OneBot 调用失败：{action}，retcode={response.get('retcode')}。"
                )
            data=response.get("data")
            return {} if data is None else data
        except ConnectionClosed as exc:
            raise QQConnectionError("调用期间连接断开，执行结果可能未知。") from exc
        finally:
            self._pending.pop(echo, None)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                # 发送阶段恰好断线时，Future 也可能已被接收协程置为异常。
                # 读取异常状态，避免产生“Future exception was never retrieved”警告。
                future.exception()

    async def send_text(self, target: ChatTarget, text: str) -> str:
        """发送纯文本。发送对象必须由机器人主程序的白名单检查决定。"""
        if not isinstance(text, str) or not text.strip():
            raise ValueError("不能发送空消息。")
        action = "send_private_msg" if target.kind == "private" else "send_group_msg"
        id_field = "user_id" if target.kind == "private" else "group_id"
        data = await self.call_action(action, {
            id_field: target.number,
            # 使用 text 消息段，模型输出中的 [CQ:...] 不会变成 @全体、图片等动作。
            "message": [{"type": "text", "data": {"text": text}}],
        })
        if "message_id" not in data:
            raise QQActionError("发送接口没有返回 message_id，不能确认结果；不会自动重发。")
        return str(data["message_id"])

    async def close(self):
        self.connected = False
        if self._socket is not None:
            await self._socket.close()
            self._socket = None
        if self._reader is not None:
            self._reader.cancel()
            await asyncio.gather(self._reader, return_exceptions=True)
            self._reader = None

    async def next_message(self) -> IncomingMessage:
        """接入层消化无关事件，应用层只接收标准化消息。"""
        while True:
            message = parse_message(await self.next_event(), self.self_id)
            if message is not None:
                return message
