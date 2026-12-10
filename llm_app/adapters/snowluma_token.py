"""从本机 SnowLuma 配置读取 OneBot Token，不把凭据复制进项目配置。

此适配器只负责读取凭据；不启动 SnowLuma，不登录 QQ，也不发送消息。
由 bootstrap 将它作为一个可调用对象注入 OneBotClient，业务层无需了解文件格式。
"""

import ipaddress
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from ..contracts import LogSink, MessageConnectionError, qq_number


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _host_matches(bind_host, target_host: str) -> bool:
    """监听所有网卡的地址也能接受本机连接；具体回环地址则必须匹配。"""
    if not isinstance(bind_host, str):
        return False
    bind_host = bind_host.lower().strip().strip("[]")
    if target_host == "localhost":
        return bind_host in {"localhost", "127.0.0.1", "::1", "0.0.0.0", "::"}
    target_ip = ipaddress.ip_address(target_host)
    wildcard = "0.0.0.0" if target_ip.version == 4 else "::"
    if bind_host in {target_host, wildcard}:
        return True
    return bind_host == "localhost" and target_host in {"127.0.0.1", "::1"}


class SnowLumaTokenSource:
    def __init__(self, directory: Path, url: str, expected_self_id=None, log: LogSink = print):
        parsed = urlsplit(url)
        self.host = parsed.hostname or ""
        # 自动读取本机凭据只用于本机接口，避免改了 URL 后把本地 Token 发往远端。
        # 远程接口或其他接入工具由用户显式选择 environment 模式。
        if parsed.scheme not in {"ws", "wss"} or not _is_loopback(self.host):
            raise ValueError("SnowLuma 自动 Token 仅用于回环地址；其他接口请将 ONEBOT_TOKEN_SOURCE 改为 environment。")
        self.port = parsed.port or (443 if parsed.scheme == "wss" else 80)
        self.path = parsed.path or "/"
        self.directory = Path(directory) / "config"
        self.expected_self_id = None if expected_self_id is None else qq_number(expected_self_id)
        self.log = log
        self._reported = False

    def _config_files(self) -> list[Path]:
        if self.expected_self_id is not None:
            path = self.directory / f"onebot_{self.expected_self_id}.json"
            if not path.is_file():
                raise MessageConnectionError("指定 QQ 的 SnowLuma 配置尚未生成，请完成账号接入并核对 EXPECTED_SELF_ID。")
            return [path]
        account_files = sorted(
            path for path in self.directory.glob("onebot_*.json")
            if re.fullmatch(r"onebot_[1-9][0-9]*\.json", path.name)
        )
        if account_files:
            return account_files
        # 账号级配置优先，只有尚无账号文件时才尝试全局默认。
        # 不把旧的全局 Token 与已生成的账号 Token 混用。
        default = self.directory / "onebot.json"
        if default.is_file():
            return [default]
        raise MessageConnectionError("尚未找到 SnowLuma OneBot 配置，请检查 SNOWLUMA_DIR 并先在管理台接入 QQ、保存 WS 服务端配置。")

    def __call__(self) -> str:
        """每次建立连接时读取，兼容首次启动生成文件以及断线后 Token 更新。

        构造对象时不读文件：那时 SnowLuma 可能还没有启动。
        QQRuntime 先启动接入程序，再由 OneBotClient.connect 调用这里。
        """
        matches = []
        try:
            for path in self._config_files():
                data = json.loads(path.read_text(encoding="utf-8-sig"))
                networks = data.get("networks", {}) if isinstance(data, dict) else None
                if not isinstance(networks, dict) or not isinstance(networks.get("wsServers", []), list):
                    raise MessageConnectionError("SnowLuma OneBot 配置格式无效，请在管理台检查并重新保存。")
                for entry in networks.get("wsServers", []):
                    if not isinstance(entry, dict) or entry.get("enabled", True) is False:
                        continue
                    if (
                        _host_matches(entry.get("host", "0.0.0.0"), self.host)
                        and entry.get("port") == self.port
                        and (entry.get("path") or "/") == self.path
                        and str(entry.get("role", "Universal")).lower() == "universal"
                    ):
                        matches.append(entry)
        except (OSError, UnicodeError, json.JSONDecodeError):
            # JSONDecodeError 等异常可能带有文件内容，因此不直接打印原始异常。
            raise MessageConnectionError("无法读取 SnowLuma OneBot 配置，请检查目录、文件权限和 JSON 格式。") from None
        if not matches:
            raise MessageConnectionError("没有匹配的 SnowLuma WS 服务端，请核对地址、端口、路径、启用开关及 Universal 角色。")
        if len(matches) != 1:
            raise MessageConnectionError("多个 SnowLuma WS 配置匹配，请设置 EXPECTED_SELF_ID 选择 QQ 账号，并确保该账号只有一个匹配的 WS 服务端。")
        token = matches[0].get("accessToken")
        if not isinstance(token, str) or not token:
            raise MessageConnectionError("匹配的 SnowLuma WS 服务端缺少授权 Token，请在管理台保存接口配置。")
        if not self._reported:
            self.log("[OneBot Token] 已自动读取本机 SnowLuma 配置。")
            self._reported = True
        return token
