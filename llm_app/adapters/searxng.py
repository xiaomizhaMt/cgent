"""SearXNG 适配器：调用 JSON API 并归一化结果，不调用模型。"""

import json

import aiohttp
from yarl import URL

from ..contracts import LogSink, SearchError, SearchResult
from .web_http import normalise_web_url, read_limited, validate_http_limits
from .web_text import clean_text


def upstream_failures(value) -> list[str]:
    """只展示引擎名和归类原因，不打印上游的原始错误文本或认证信息。"""
    if not isinstance(value, list):
        return ["上游引擎（故障信息格式异常）"] if value else []
    failures = []
    for item in value[:10]:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        name = clean_text(item[0], 40) if isinstance(item[0], str) else "未知引擎"
        raw = item[1].casefold() if isinstance(item[1], str) else ""
        if "captcha" in raw:
            reason = "验证码"
        elif "timeout" in raw or "timed out" in raw:
            reason = "超时"
        elif "too many" in raw or "rate" in raw or "429" in raw:
            reason = "限流"
        elif "suspend" in raw:
            reason = "暂时停用"
        elif "denied" in raw or "forbidden" in raw or "403" in raw:
            reason = "拒绝访问"
        else:
            reason = "请求或解析失败"
        label = f"{name or '未知引擎'}（{reason}）"
        if label not in failures:
            failures.append(label)
    return failures or (["上游引擎（未识别的故障）"] if value else [])


class SearXNGClient:
    def __init__(self, base_url: str, *, timeout=15.0, max_bytes=1024 * 1024,
                 language="zh-CN", log: LogSink = print):
        validate_http_limits(timeout, max_bytes)
        if not isinstance(language, str):
            raise ValueError("WEB_SEARCH_LANGUAGE 必须是语言代码字符串。")
        try:
            url = URL(base_url)
            if (url.scheme not in {"http", "https"} or not url.host or url.user is not None
                    or url.password is not None or url.query_string or url.fragment):
                raise ValueError()
            url.port  # 提前检查非法端口。
        except (ValueError, TypeError) as exc:
            raise ValueError("SEARXNG_URL 应为不含凭据的服务地址，例如 http://127.0.0.1:8888。") from exc
        self.endpoint = url / "search"
        self.timeout, self.max_bytes, self.language, self.log = timeout, max_bytes, language, log

    async def search(self, query: str, limit: int) -> list[SearchResult]:
        if (not isinstance(query, str) or not query.strip() or isinstance(limit, bool)
                or not isinstance(limit, int) or not 1 <= limit <= 10):
            raise SearchError("搜索问题或结果数量无效。")
        params = {"q": query, "format": "json", "categories": "general"}
        if self.language:
            params["language"] = self.language
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout), trust_env=False,
                auto_decompress=False, headers={"Accept-Encoding": "identity"},
            ) as session:
                # 地址来自用户配置；不跟随重定向，以免请求被转交给其他服务。
                async with session.get(self.endpoint, params=params, allow_redirects=False) as response:
                    if response.status == 403:
                        raise SearchError("SearXNG 拒绝请求：请确认已启用 JSON 格式，并检查限流设置。")
                    if response.status != 200:
                        raise SearchError(f"SearXNG 返回 HTTP {response.status}，请检查搜索服务。")
                    payload = json.loads(await read_limited(response, self.max_bytes))
        except SearchError:
            raise
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise SearchError("无法访问 SearXNG 或请求超时，请确认 Docker 搜索容器已启动及 SEARXNG_URL 正确。") from exc
        except (ValueError, UnicodeError) as exc:
            raise SearchError("SearXNG 返回的不是有效 JSON，请检查接口地址与 JSON 配置。") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise SearchError("SearXNG 的搜索结果结构无效。")
        failures = upstream_failures(payload.get("unresponsive_engines"))
        if failures:
            self.log("[联网搜索] 上游异常：" + "、".join(failures))
        results, seen = [], set()
        rejected = {"网址不可用": 0, "格式无效": 0, "重复网址": 0, "标题为空": 0}
        for item in payload["results"]:
            if not isinstance(item, dict):
                rejected["格式无效"] += 1
                continue
            try:
                url = normalise_web_url(item.get("url"))
            except SearchError:
                rejected["网址不可用"] += 1
                continue
            if url in seen:
                rejected["重复网址"] += 1
                continue
            title, content = item.get("title"), item.get("content", "")
            if content is None:
                content = ""  # 摘要是可选项；有标题和合法链接的结果仍可读取正文。
            if not isinstance(title, str) or not isinstance(content, str):
                rejected["格式无效"] += 1
                continue
            title = clean_text(title, 160, html=True)
            if not title:
                rejected["标题为空"] += 1
                continue
            results.append(SearchResult(title, url, clean_text(content, 2500, html=True)))
            seen.add(url)
            if len(results) == limit:
                break
        count = len(payload["results"])
        summary = "、".join(f"{name} {number}" for name, number in rejected.items() if number)
        self.log(f"[联网搜索] SearXNG 原始结果 {count} 条，采用 {len(results)} 条。"
                 + (f"已检查结果中跳过：{summary}。" if summary else ""))
        if count and not results:
            raise SearchError(f"SearXNG 返回 {count} 条，但均因网址或格式被过滤（{summary}）；请检查结果格式。")
        if not results and failures:
            detail = "、".join(failures)
            raise SearchError(
                f"本轮没有可用结果，上游引擎报告：{detail}。"
                "请检查 SearXNG 引擎状态及容器联网情况；本轮未生成最终回答。"
            )
        return results
