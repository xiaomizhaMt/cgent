"""列出本机已有的 SnowLuma 账号端点供本人选择。凭据仍由原 TokenSource 读取。"""

import json
import re
from pathlib import Path


def account_choices(config):
    default = (config.EXPECTED_SELF_ID, config.ONEBOT_WS_URL)
    if config.ONEBOT_TOKEN_SOURCE != "snowluma":
        return [default] if default[1] else []
    choices = []
    for path in sorted((Path(config.SNOWLUMA_DIR) / "config").glob("onebot_*.json")):
        m = re.fullmatch(r"onebot_(\d+)", path.stem)
        if not m:
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
            for node in raw["networks"]["wsServers"]:
                if (
                    node.get("enabled", True) is False
                    or str(node.get("role", "Universal")).lower() != "universal"
                ):
                    continue
                host = str(node.get("host", "127.0.0.1")).lower()
                if host not in {"localhost", "127.0.0.1", "0.0.0.0", "::", "::1"}:
                    continue
                addr = "[::1]" if ":" in host else "127.0.0.1"
                port = node["port"]
                if type(port) is not int or not 1 <= port <= 65535:
                    continue
                route = node.get("path") or "/"
                if (
                    not isinstance(route, str)
                    or not route.startswith("/")
                    or any(ch in route for ch in "?#\r\n")
                ):
                    continue
                item = int(m[1]), f"ws://{addr}:{port}{route}"
                if item not in choices:
                    choices.append(item)
        except (OSError, KeyError, UnicodeError, ValueError, TypeError, AttributeError):
            continue
    if default in choices:
        choices.remove(default)
        choices.insert(0, default)
    elif default[1] and not any(uid == default[0] for uid, _ in choices):
        choices.insert(0, default)
    return choices
