"""网页请求的地址和响应边界。可信搜索服务与不可信结果网址分别处理。"""

import asyncio
import ipaddress
import math
import socket

from aiohttp.abc import AbstractResolver
from yarl import URL

from ..contracts import SearchError


def validate_http_limits(timeout, max_bytes):
    if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout) or timeout <= 0):
        raise ValueError("HTTP 超时必须是有限正数。")
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not 1024 <= max_bytes <= 10 * 1024 * 1024:
        raise ValueError("HTTP 响应上限应在 1 KB～10 MB 之间。")


def public_address(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if not ip.is_global or ip.is_multicast or ip.is_unspecified:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return public_address(str(ip.ipv4_mapped))
        # 排除可嵌入 IPv4 地址的转换范围，避免借由转换网关绕过本地地址检查。
        if any(ip in net for net in (
            ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"),
            ipaddress.ip_network("2002::/16"), ipaddress.ip_network("2001::/32"),
        )):
            return False
    return True


def normalise_web_url(value: str) -> str:
    """只接受普通公网网页网址；DNS 检查在真正请求前进行。"""
    if (not isinstance(value, str) or not value or len(value) > 2048
            or "\\" in value or any(ord(c) <= 32 or ord(c) == 127 for c in value)):
        raise SearchError("网页网址格式无效。")
    try:
        url = URL(value)
        host = url.host
        if (url.scheme not in {"http", "https"} or not host or url.user is not None
                or url.password is not None or url.port not in {80, 443} or "%" in host):
            raise ValueError()
        name = host.rstrip(".").lower()
        if name == "localhost" or name.endswith((".localhost", ".local", ".internal")):
            raise ValueError()
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is not None and not public_address(str(ip)):
            raise ValueError()
        return str(url.with_fragment(None))
    except (ValueError, UnicodeError) as exc:
        raise SearchError("网页读取仅支持不含凭据的公网 HTTP/HTTPS 地址和常用端口。") from exc


class PublicResolver(AbstractResolver):
    """先验证全部 DNS 地址，再固定本次读取使用的解析结果。

    单纯先检查 DNS、随后让 HTTP 库重新解析会留下地址切换窗口；缓存由本次
    PageReader.read 独享，连接器也使用同一份地址，从而避免二次解析到内网。
    """
    def __init__(self):
        self._addresses = {}

    async def resolve(self, host, port=0, family=socket.AF_UNSPEC):
        key = (host, port)
        if key not in self._addresses:
            records = await asyncio.get_running_loop().getaddrinfo(
                host, port, family=family, type=socket.SOCK_STREAM,
            )
            if not records or any(not public_address(record[4][0]) for record in records):
                raise SearchError("已跳过指向本机、内网或保留地址的网页。")
            self._addresses[key] = [
                {"hostname": host, "host": address[0], "port": port, "family": fam,
                 "proto": proto, "flags": socket.AI_NUMERICHOST}
                for fam, _, proto, _, address in records
            ]
        return list(self._addresses[key])

    async def close(self):
        self._addresses.clear()


async def read_limited(response, max_bytes: int) -> bytes:
    # 不自动解压响应，避免小型压缩包展开为巨量数据。普通服务器会响应 identity。
    if response.headers.get("Content-Encoding", "identity").lower() not in {"", "identity"}:
        raise SearchError("网页返回了不支持的压缩格式，已跳过。")
    if response.content_length is not None and response.content_length > max_bytes:
        raise SearchError("网页或搜索响应超过大小上限，已跳过。")
    body = bytearray()
    async for chunk in response.content.iter_chunked(32768):
        if len(body) + len(chunk) > max_bytes:
            raise SearchError("网页或搜索响应超过大小上限，已跳过。")
        body.extend(chunk)
    return bytes(body)
