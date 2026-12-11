"""可选的兼容 Chat Completions 的 HTTP 模型。禁止携带凭据跳转，不输出原始错误正文。"""

import ipaddress
import json
import time
import aiohttp
from yarl import URL
from ..contracts import GenerationOptions, ModelError, ModelInfo, ModelReply
from .web_http import read_limited
from ..activity import observer, emit
from .output_stream import OutputParts


def api_url(raw):
    try:
        url = URL(raw.strip())
        local = url.host == "localhost" or (url.host is not None and _loopback(url.host))
        if (
            not url.host
            or (url.scheme != "https" and not (local and url.scheme == "http"))
            or url.user is not None
            or url.password is not None
            or url.query_string
            or url.fragment
        ):
            raise ValueError()
        url.port
        return str(url).rstrip("/")
    except (ValueError, TypeError, AttributeError):
        raise ValueError("请填写 HTTPS API 基础地址。本机服务也可以使用回环 HTTP。") from None


def _loopback(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class CompatibleAPI:
    caps_output = True

    def __init__(self, base, model, key, *, context=32768, limit=2048, timeout=90):
        self.base = api_url(base)
        if not isinstance(model, str) or not model.strip() or len(model) > 160 or not model.isprintable():
            raise ValueError("请输入有效的第三方模型 ID。")
        if not isinstance(key, str) or any(not 33 <= ord(c) < 127 for c in key) or len(key) > 4096:
            raise ValueError("API 密钥格式无效。")
        if (
            type(context) is not int
            or type(limit) is not int
            or not 2048 <= context <= 2097152
            or not 1 <= limit < context - 256
        ):
            raise ValueError("请为第三方模型设置有效的上下文和输出上限。")
        self.model = model.strip()
        self._key = key
        self.context = context
        self.limit = limit
        self.timeout = timeout

    @property
    def info(self):
        return ModelInfo(self.model, self.context, self.limit, False)

    async def generate(self, messages, options=None):
        options = options or GenerationOptions()
        body = {
            "model": self.model,
            "messages": messages,
            "stream": observer.get() is not None,
            "max_tokens": min(options.max_tokens or self.limit, self.limit),
        }
        if options.temperature is not None:
            body["temperature"] = options.temperature
        if body["stream"]:
            body["stream_options"] = {"include_usage": True}
        headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
        if self._key:
            headers["Authorization"] = "Bearer " + self._key
        endpoint = self.base if self.base.endswith("/chat/completions") else self.base + "/chat/completions"
        start = time.monotonic()
        try:
            async with aiohttp.ClientSession(
                trust_env=False,
                headers=headers,
                auto_decompress=False,
                timeout=aiohttp.ClientTimeout(total=self.timeout),
            ) as session:
                for _ in range(3):
                    async with session.post(endpoint, json=body, allow_redirects=False) as r:
                        if r.status != 200:
                            if r.status in (400, 422) and body["stream"]:
                                issue = (await r.content.read(4096)).lower()
                                if b"stream_options" in issue and "stream_options" in body:
                                    del body["stream_options"]
                                    continue
                                if b"stream" in issue and any(
                                    w in issue for w in (b"support", b"unknown", b"allow")
                                ):
                                    body["stream"] = False
                                    body.pop("stream_options", None)
                                    continue
                            raise ModelError(
                                f"第三方 API 返回 HTTP {r.status}，请核对地址、模型、密钥或服务额度。"
                            )
                        if r.content_type == "text/event-stream":
                            return await self._stream(r, start)
                        payload = json.loads(await read_limited(r, 2 * 1024 * 1024))
                        break
            self._usage(payload)
            message = payload["choices"][0]["message"]
            return self._reply(message["content"], message.get("reasoning_content"), start)
        except ModelError:
            raise
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise ModelError("第三方 API 连接失败或超时。") from exc
        except (KeyError, TypeError, ValueError, IndexError, RuntimeError) as exc:
            raise ModelError("第三方 API 未返回兼容的文本回答。") from exc

    async def close(self):
        pass

    def _usage(self, packet):
        usage = packet.get("usage") or {}
        if isinstance(usage, dict) and type(usage.get("completion_tokens")) is int:
            emit("count", tokens=usage["completion_tokens"])
            if type(usage.get("prompt_tokens")) is int:
                emit("context_usage",window=self.context,input=usage["prompt_tokens"],output=usage["completion_tokens"])

    @staticmethod
    def _reply(answer, thought, start):
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("缺少回答")
        answer = answer.strip()
        thought = thought if isinstance(thought, str) else ""
        if answer.startswith("<think>") or "</think>" in answer:
            prefix, end, answer = answer.removeprefix("<think>").partition("</think>")
            if not end or not answer.strip():
                raise ModelError("API 未返回思考后的正文。")
            thought = thought or prefix
        if "<think>" in answer:
            raise ModelError("API 返回了未分离的思考文字。")
        return ModelReply(answer.strip(), thought.strip(), time.monotonic() - start)

    async def _stream(self, response, start):
        text, thought, size, finished = [], [], 0, False
        parser = OutputParts()
        async for raw in response.content:
            size += len(raw)
            if size > 2 * 1024 * 1024:
                raise ModelError("API 流式回复过长。")
            if not raw.startswith(b"data:"):
                continue
            value = raw[5:].strip()
            if value == b"[DONE]":
                finished = True
                break
            if not value:
                continue
            p = json.loads(value)
            if p.get("error"):
                raise ModelError("API 流式回复中断。")
            self._usage(p)
            for choice in (p.get("choices") or [])[:1]:
                delta = choice.get("delta") or {}
                if isinstance(delta.get("content"), str):
                    text.append(delta["content"])
                    parser.feed(delta["content"])
                if isinstance(delta.get("reasoning_content"), str):
                    thought.append(delta["reasoning_content"])
                    emit("thought", delta=delta["reasoning_content"])
                if choice.get("finish_reason"):
                    finished = True
        parser.feed("", final=True)
        ans = "".join(text).strip()
        if not finished or not ans:
            raise ModelError("API 未返回完整的流式回答。")
        return self._reply(ans, "".join(thought), start)
