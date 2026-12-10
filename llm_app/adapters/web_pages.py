"""公网网页读取：有界 HTTP、逐次重定向校验及 HTML 文本提取。"""

import asyncio

import aiohttp
from yarl import URL

from ..contracts import SearchError, WebPage
from .web_http import PublicResolver, normalise_web_url, read_limited, validate_http_limits
from .web_text import clean_text


class PublicWebReader:
    def __init__(self, *, timeout=12.0, max_bytes=1024 * 1024, max_chars=2500):
        validate_http_limits(timeout, max_bytes)
        if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
            raise ValueError("网页正文字数上限必须为正整数。")
        self.timeout, self.max_bytes, self.max_chars = timeout, max_bytes, max_chars

    async def read(self, url: str) -> WebPage:
        current = normalise_web_url(url)
        resolver = PublicResolver()
        try:
            # timeout 包括 DNS、重定向和读取正文；取消后退出 session 并关闭连接。
            async with asyncio.timeout(self.timeout):
                connector = aiohttp.TCPConnector(resolver=resolver, use_dns_cache=False)
                async with aiohttp.ClientSession(
                    connector=connector, timeout=aiohttp.ClientTimeout(total=self.timeout),
                    trust_env=False, auto_decompress=False,
                    headers={"User-Agent": "LocalLLMSearch/1.0", "Accept-Encoding": "identity"},
                ) as session:
                    for redirect in range(4):
                        target = URL(current)
                        # 即使 HTTP 库把数字形式的主机当作 IP，也先统一验证解析后的地址。
                        await resolver.resolve(target.raw_host, target.port)
                        async with session.get(current, allow_redirects=False) as response:
                            if response.status in {301, 302, 303, 307, 308}:
                                location = response.headers.get("Location")
                                if not location or redirect == 3:
                                    raise SearchError("网页重定向次数过多或目标无效。")
                                current = normalise_web_url(str(target.join(URL(location))))
                                continue
                            if response.status != 200:
                                raise SearchError(f"网页返回 HTTP {response.status}，本轮使用搜索摘要。")
                            mime = response.content_type.lower()
                            if mime not in {"text/html", "application/xhtml+xml", "text/plain"}:
                                raise SearchError("当前只读取 HTML 和纯文本网页。")
                            raw = await read_limited(response, self.max_bytes)
                            encoding = response.charset or "utf-8"
                            try:
                                body = raw.decode(encoding, errors="replace")
                            except LookupError:
                                body = raw.decode("utf-8", errors="replace")
                            text = clean_text(body, self.max_chars, html=mime != "text/plain")
                            if not text:
                                raise SearchError("网页未提取到正文，本轮使用搜索摘要。")
                            return WebPage(current, text)
        except SearchError:
            raise
        except (aiohttp.ClientError, OSError, TimeoutError, ValueError) as exc:
            raise SearchError("网页读取失败或超时，本轮使用搜索摘要。") from exc
        finally:
            await resolver.close()
