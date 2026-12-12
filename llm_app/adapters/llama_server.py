"""仅连接本实例启动的回环模型服务，在连续请求间复用权重和相同的提示前缀。"""

import asyncio
import json
import math
import re
import secrets
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import aiohttp

from ..activity import emit, observer
from ..contracts import ModelError
from .llama_process import LlamaProcess, finish_cleanup
from .output_stream import OutputParts


class ServerUnsupported(Exception):
    """当前安装没有相容的服务入口，可以在提交推理前使用原 completion 入口。"""


def server_command(executable):
    path = Path(executable)
    if path.stem.lower() == "llama":
        return [str(path), "server"]
    sibling = path.with_name("llama-server" + path.suffix)
    if path.stem.lower() in {"llama-completion", "llama-cli"} and sibling.is_file():
        return [str(sibling)]
    return None


class LocalLlamaServer:
    def __init__(self, command, settings):
        self.command, self.settings = command, settings
        self.process = LlamaProcess()
        self.logs = self.client = None
        self.port = None

    async def _drain_logs(self, stream, ready):
        unsupported = False
        try:
            # 日志仅用于确认自己的监听端口。继续排空管道，避免满管道阻塞推理。
            tail = b""
            while chunk := await stream.read(8192):
                if ready.done():
                    continue
                lines = (tail + chunk).split(b"\n")
                tail = lines.pop()[-4096:]
                for line in lines:
                    if re.search(
                        rb"""(?:unknown|unrecognized|invalid|unexpected|unsupported)\s+(?:(?:sub)?command[:\s"']+server\b|(?:arguments?|option|flag)[:\s"']+-)""",
                        line,
                        re.IGNORECASE,
                    ):
                        unsupported = True
                    bound = re.search(rb"listening on http://([^/\s]+):(\d+)\b", line)
                    if bound:
                        port = int(bound[2])
                        if bound[1] not in {b"127.0.0.1", b"localhost"}:
                            ready.set_exception(ModelError("模型服务报告了非回环监听地址。"))
                        elif 0 < port <= 65535:
                            ready.set_result(port)
                        else:
                            ready.set_exception(ServerUnsupported())
                        break
        finally:
            if not ready.done():
                error = ServerUnsupported() if unsupported else ModelError("本机模型服务在就绪前退出。")
                ready.set_exception(error)

    async def _start(self):
        if self.process.child and self.process.child.returncode is None and self.port:
            return
        await self.close()
        s = self.settings
        secret = secrets.token_urlsafe(32)
        ready = asyncio.get_running_loop().create_future()
        try:
            with TemporaryDirectory(prefix="cgent-llama-") as directory:
                key = Path(directory) / "key"
                key.write_text(secret + "\n", encoding="ascii")
                args = [
                    *self.command,
                    *s.engine_args(),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "0",
                    "--api-key-file",
                    str(key),
                    "--parallel",
                    "1",
                    "--cache-ram",
                    "0",
                    "--no-webui",
                    "--no-slots",
                    "--no-warmup",
                    "--sleep-idle-seconds",
                    str(s.keep_alive_seconds),
                ]
                try:
                    child = await self.process.start(args, s.work_dir, merged=True)
                except FileNotFoundError as exc:
                    raise ServerUnsupported() from exc
                self.logs = asyncio.create_task(self._drain_logs(child.stdout, ready))
                self.port = await ready
            self.client = aiohttp.ClientSession(
                headers={"Authorization": "Bearer " + secret},
                trust_env=False,
                cookie_jar=aiohttp.DummyCookieJar(),
                timeout=aiohttp.ClientTimeout(total=None),
            )
        except BaseException:
            ready.cancel()
            await finish_cleanup(self.close())
            raise

    async def complete(self, prompt, settings, *, json_schema=None):
        loading = not (self.process.child and self.process.child.returncode is None and self.port)
        started = time.monotonic()
        await self._start()
        emit("timings", load=time.monotonic() - started if loading else 0)
        parts = OutputParts(settings.thinking, cli_footer=False) if observer.get() else None
        # llama-completion 的 --file 会剥掉文件末尾的一个换行，两个入口应接收相同的 token 序列。
        payload = {
            "prompt": prompt.removesuffix("\n"),
            "n_predict": settings.max_tokens,
            "temperature": settings.temperature,
            "top_p": settings.top_p,
            "top_k": settings.top_k,
            "min_p": settings.min_p,
            "stream": parts is not None,
            "cache_prompt": True,
            "timings_per_token": parts is not None,
            "response_fields": ["content", "stop", "truncated", "tokens_evaluated", "tokens_predicted", "timings"],
        }
        if settings.seed is not None:
            payload["seed"] = settings.seed
        if json_schema:
            payload["json_schema"] = json_schema
        chunks = []
        try:
            async with self.client.post(
                f"http://127.0.0.1:{self.port}/completion", json=payload, allow_redirects=False
            ) as response:
                if response.status != 200:
                    raise ModelError(f"本机模型服务返回 HTTP {response.status}。")
                if parts is None:
                    packet = await response.json(content_type=None)
                    content = self._content(packet)
                    if packet.get("stop") is True:
                        return content
                    raise ModelError("本机模型输出中断。")
                async for line in response.content:
                    if not line.startswith(b"data:"):
                        continue
                    packet = json.loads(line[5:])
                    chunk = self._content(packet)
                    if chunk:
                        chunks.append(chunk)
                        parts.feed(chunk)
                    timings = packet.get("timings") or {}
                    if not isinstance(timings, dict):
                        raise ModelError("本机模型返回了无效的生成计量。")
                    n = timings.get("predicted_n", packet.get("tokens_predicted"))
                    rate = timings.get("predicted_per_second")
                    if type(n) is int and n >= 0:
                        emit("count", tokens=n)
                    if type(rate) in (float, int) and math.isfinite(rate) and rate > 0:
                        emit("rate", value=rate)
                    if packet.get("stop") is True:
                        emit("timings", **{
                            label: timings[key] / 1000 for key, label in (("prompt_ms", "prompt"), ("predicted_ms", "decode"))
                            if type(timings.get(key)) in (int, float)
                        })
                        input_n = packet.get("tokens_evaluated")
                        if input_n is None and all(type(timings.get(k)) is int for k in ("prompt_n","cache_n")):
                            input_n = timings["prompt_n"]+timings["cache_n"]
                        if type(input_n) is int and type(n) is int:
                            emit("context_usage",window=settings.context_size,input=input_n,output=n)
                        parts.feed("", final=True)
                        return "".join(chunks)
        except (aiohttp.ClientError, ValueError, UnicodeError) as exc:
            raise ModelError("本机模型连接中断或返回无效数据。") from exc
        raise ModelError("本机模型输出中断。")

    @staticmethod
    def _content(packet):
        if not isinstance(packet, dict) or "error" in packet:
            raise ModelError("本机模型生成未完成。")
        if packet.get("truncated"):
            raise ModelError("输入超过本地模型上下文，请缩短材料或调整上下文。")
        chunk = packet.get("content")
        if not isinstance(chunk, str):
            raise ModelError("本机模型返回了无效文本。")
        return chunk

    async def close(self):
        try:
            if self.client:
                await self.client.close()
            await self.process.close()
        finally:
            if self.logs:
                await asyncio.gather(self.logs, return_exceptions=True)
            self.client = self.logs = self.port = None
