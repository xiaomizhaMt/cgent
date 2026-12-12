"""本机 JSON 行协议客户端与服务端；导入此模块不会加载推理引擎或 Jinja2。"""
import asyncio
import json
from dataclasses import asdict, replace
from ..contracts import GenerationOptions, ModelError, ModelReply, ModelRequestHandler, validate_messages
from ..activity import observer

PROTOCOL = "llm-local-v1"
MAX_PACKET_BYTES = 1024 * 1024


def decode_options(value):
    if value is None:
        return GenerationOptions()
    if not isinstance(value, dict) or set(value) - {"thinking", "max_tokens", "temperature", "purpose"}:
        raise ModelError("本机接口只允许覆盖 thinking、max_tokens、temperature 和预定义 purpose。")
    return GenerationOptions(**value)


def encode_packet(packet: dict) -> bytes:
    """JSON 编码负责传递数据；不使用 pickle，不把收到的文本当作 Python 代码执行。"""
    data = json.dumps(packet, ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n"
    if len(data) > MAX_PACKET_BYTES:
        raise ModelError("本机模型请求或回复过长。")
    return data

class ModelRPCClient:
    """QQ 端的模型客户端：只连接已经运行的 chat.py，不启动 llama.cpp。"""

    def __init__(self, host, port, *, options: GenerationOptions | None = None, timeout=300):
        if host != "127.0.0.1":
            raise ValueError("本例的模型通信只使用 127.0.0.1。")
        self.host, self.port = host, port
        self.options = options or GenerationOptions()
        self.timeout = timeout
        self._writers = set()

    async def _request(self, action, **data):
        writer = None
        try:
            async with asyncio.timeout(self.timeout):
                reader, writer = await asyncio.open_connection(
                    self.host, self.port, limit=MAX_PACKET_BYTES,
                )
                self._writers.add(writer)
                writer.write(encode_packet({"protocol": PROTOCOL, "action": action, **data}))
                await writer.drain()
                # 一条连接处理一次请求。连接关闭也可通知服务端取消这个请求。
                while True:
                    raw = await reader.readline()
                    if not raw:
                        raise ModelError("模型模块已断开，本轮不发送；请检查 chat.py 所在终端。")
                    packet = json.loads(raw)
                    if not isinstance(packet, dict) or packet.get("protocol") != PROTOCOL:
                        raise ModelError("本机端口返回了不认识的协议，请检查 MODEL_PORT。")
                    if "event" not in packet: break
                    callback = observer.get()
                    if callback and data.get("stream") and packet["event"] in {"model","text","thought","thought_end","decode_start","count","rate","context_usage","timings","step","ended"}:
                        callback(packet["event"], packet["data"])
                if packet.get("ok") is not True:
                    raise ModelError(packet.get("error", "模型模块拒绝了请求。"))
                return packet["data"]
        except TimeoutError as exc:
            raise ModelError("等待模型模块超时，本轮已取消；不会自动重新生成或发送。") from exc
        except OSError as exc:
            raise ModelError("模型模块未运行或连接中断；请先在另一个终端运行 chat.py。") from exc
        except (ValueError, KeyError, TypeError) as exc:
            raise ModelError("模型接口返回格式异常，请检查端口和 chat.py 日志。") from exc
        finally:
            if writer is not None:
                self._writers.discard(writer)
                writer.close()
                try:
                    await writer.wait_closed()
                except OSError:
                    pass

    async def status(self):
        try:
            return await asyncio.wait_for(self._request("status"), timeout=2)
        except TimeoutError as exc:
            raise ModelError("模型状态查询超时，请检查 chat.py 所在终端。") from exc

    async def generate(self, messages, options: GenerationOptions | None = None):
        effective = replace(self.options, **options.as_dict()) if options is not None else self.options
        data = await self._request("generate", messages=validate_messages(messages), options=effective.as_dict(),
                                   **({"stream":True} if observer.get() else {}))
        try:
            return ModelReply(**data)
        except (TypeError, ValueError) as exc:
            raise ModelError("模型回复格式异常。") from exc

    async def close(self):
        # 关闭 QQ 端自己的请求连接，不向模型服务发送退出命令。
        writers = list(self._writers)
        for writer in writers:
            writer.close()
        await asyncio.gather(*(writer.wait_closed() for writer in writers), return_exceptions=True)

class ModelRPCServer:
    """传输适配器：只做协议编解码与连接管理，不创建模型后端。"""
    def __init__(self, service: ModelRequestHandler, host="127.0.0.1", port=8766):
        if host != "127.0.0.1" or isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
            raise ValueError("模型接口必须绑定 127.0.0.1，端口必须有效。")
        self.service, self.host, self.port = service, host, port
        self.server = None
        self._connections = set()

    async def start(self):
        self.server = await asyncio.start_server(self._handle, self.host, self.port, limit=MAX_PACKET_BYTES)

    async def _handle(self, reader, writer):
        """读取 JSON 请求，并在请求方退出时取消对应生成，避免做无用计算。"""
        current = asyncio.current_task()
        self._connections.add(current)
        generation = disconnect = None
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=5)
            packet = json.loads(raw)
            if not isinstance(packet, dict) or packet.get("protocol") != PROTOCOL:
                raise ModelError("不支持此协议。")
            action = packet.get("action")
            if action == "status":
                data = self.service.status()
            elif action == "generate":
                def forward(event, values):
                    if not writer.is_closing() and writer.transport.get_write_buffer_size() < MAX_PACKET_BYTES:
                        writer.write(encode_packet(dict(protocol=PROTOCOL,event=event,data=values)))
                token = observer.set(forward if packet.get("stream") is True else None)
                try:
                    generation = asyncio.create_task(self.service.generate(validate_messages(packet.get("messages")), decode_options(packet.get("options", {}))))
                finally:
                    observer.reset(token)
                disconnect = asyncio.create_task(reader.read(1))
                done, _ = await asyncio.wait((generation, disconnect), return_when=asyncio.FIRST_COMPLETED)
                if disconnect in done:
                    return  # 本协议不接受连续写入；EOF 表示 QQ 模块已退出/取消本轮。
                data = asdict(await generation)
            else:
                raise ModelError("只支持 status 和 generate；不能从 QQ 端控制模型启停。")
            writer.write(encode_packet({"protocol": PROTOCOL, "ok": True, "data": data}))
            await writer.drain()
        except asyncio.CancelledError:
            # 暂停生成和关闭服务都通过取消任务实现，给仍在线的客户端明确结果。
            if not writer.is_closing():
                try:
                    writer.write(encode_packet({"protocol": PROTOCOL, "ok": False, "error": "模型请求已取消或模型模块已关闭。"}))
                    await writer.drain()
                except OSError:
                    pass
        except Exception as exc:
            error = str(exc) if isinstance(exc, ModelError) else "模型请求失败，请查看 chat.py 的终端。"
            print(f"[模型接口] {type(exc).__name__}: {exc}")
            try:
                writer.write(encode_packet({"protocol": PROTOCOL, "ok": False, "error": error}))
                await writer.drain()
            except OSError:
                pass
        finally:
            tasks = [task for task in (generation, disconnect) if task is not None]
            for task in tasks:
                if not task.done() and not task.cancelling():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            self._connections.discard(current)

    async def close(self):
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
        handlers = list(self._connections)
        for task in handlers:
            task.cancel()
        await asyncio.gather(*handlers, return_exceptions=True)
