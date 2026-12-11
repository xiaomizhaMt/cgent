"""检查 Windows TCP 保留范围，按证据迁移所选 QQ 的本机接口。"""

import hashlib
import json
import os
import re
import socket
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


def excluded_tcp_ports():
    if os.name != "nt":
        return set()
    netsh = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32" / "netsh.exe"
    try:
        result = subprocess.run(
            [
                str(netsh),
                "interface",
                "ipv4",
                "show",
                "excludedportrange",
                "protocol=tcp",
            ],
            capture_output=True,
            check=False,
            timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise OSError("读取 Windows TCP 保留范围超时。") from exc
    if result.returncode:
        raise OSError("Windows TCP 保留范围读取失败。")
    ranges = re.findall(
        rb"(?m)^[ \t]*(\d{1,5})[ \t]+(\d{1,5})[ \t]*\*?[ \t\r]*$", result.stdout
    )
    return {
        port
        for a, b in ranges
        if 0 < int(a) <= int(b) <= 65535
        for port in range(int(a), int(b) + 1)
    }


def probe_bind(port):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(("127.0.0.1", port))
        return 0
    except OSError as exc:
        return getattr(exc, "winerror", None) or exc.errno


def has_listener(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        return sock.connect_ex(("127.0.0.1", port)) == 0


@dataclass(frozen=True)
class PortMove:
    section: str
    index: int
    old: int
    new: int

    @property
    def protocol(self):
        return "WS" if self.section == "wsServers" else "HTTP"


@dataclass(frozen=True)
class PortPlan:
    account: tuple
    original_hash: bytes
    moves: tuple[PortMove, ...]

    @property
    def endpoint(self):
        url = urlsplit(self.account[1])
        for move in self.moves:
            if move.section == "wsServers":
                return urlunsplit(
                    (url.scheme, f"{url.hostname}:{move.new}", url.path or "/", "", "")
                )
        return self.account[1]


def _nodes(config, section):
    networks = config.get("networks") if isinstance(config, dict) else None
    if not isinstance(networks, dict):
        raise ValueError("OneBot 网络配置格式有误。")  # noqa: TRY004 -- 校验磁盘 JSON 的内容
    nodes = networks.get(section, [])
    if not isinstance(nodes, list):
        raise ValueError("OneBot 接口列表配置格式有误。")  # noqa: TRY004 -- 校验磁盘 JSON 的内容
    return nodes


def _local_node(node):
    return (
        isinstance(node, dict)
        and node.get("enabled", True) is not False
        and node.get("host") in {"localhost", "127.0.0.1"}
        and type(node.get("port")) is int
        and 1 <= node["port"] <= 65535
    )


def plan_account_ports(
    directory, account, *, excluded=None, probe=None, listening=None
):
    """先核对系统排除表、绑定错误和监听状态。计划只含端口变更，不携带凭据。"""
    uid, address = account
    empty = PortPlan(account, b"", ())
    if not str(uid).isdigit() or not address:
        return empty
    url = urlsplit(address)
    if (
        url.scheme != "ws"
        or url.hostname not in ("127.0.0.1", "localhost")
        or url.username is not None
        or url.password is not None
        or url.query
        or url.fragment
    ):
        return empty
    folder = Path(directory) / "config"
    path = folder / f"onebot_{uid}.json"
    if not path.is_file():
        return empty
    raw = path.read_bytes()
    config = json.loads(raw.decode("utf-8-sig"))
    ws = next(
        (
            i
            for i, node in enumerate(_nodes(config, "wsServers"))
            if _local_node(node)
            and str(node.get("role", "Universal")).lower() == "universal"
            and node["port"] == url.port
            and (node.get("path") or "/") == (url.path or "/")
        ),
        None,
    )
    if ws is None:
        return empty
    probe = probe or probe_bind
    listening = listening or has_listener
    excluded = excluded_tcp_ports() if excluded is None else excluded
    candidates = [
        ("httpServers", i, node) for i, node in enumerate(_nodes(config, "httpServers"))
    ]
    candidates.append(("wsServers", ws, _nodes(config, "wsServers")[ws]))
    conflicts = [
        (section, i, node["port"])
        for section, i, node in candidates
        if _local_node(node)
        and node["port"] in excluded
        and probe(node["port"]) == 10013
        and not listening(node["port"])
    ]
    if not conflicts:
        return empty
    occupied = set(excluded)
    for other in folder.glob("onebot_*.json"):
        # 只有读全其他账号的配置，才能为新端口排除已配置但当前离线的监听器。
        settings = json.loads(other.read_text(encoding="utf-8-sig"))
        for section in ("httpServers", "wsServers"):
            occupied.update(
                n["port"]
                for n in _nodes(settings, section)
                if isinstance(n, dict) and type(n.get("port")) is int
            )
    moves = []
    for section, index, old in conflicts:
        start = 18881 if section == "wsServers" else 18880
        new = next(
            (p for p in range(start, 20000) if p not in occupied and probe(p) == 0),
            None,
        )
        if new is None:
            raise ValueError("未找到可用的本机回环端口。")
        occupied.add(new)
        moves.append(PortMove(section, index, old, new))
    return PortPlan(account, hashlib.sha256(raw).digest(), tuple(moves))


def apply_account_ports(directory, account, plan, *, probe=None):
    if account != plan.account:
        raise ValueError("所选 QQ 接口已变更，请重新检测。")
    if not plan.moves:
        return account, []
    probe = probe or probe_bind
    path = Path(directory) / "config" / f"onebot_{account[0]}.json"
    original = path.read_bytes()
    if hashlib.sha256(original).digest() != plan.original_hash:
        raise ValueError("QQ 配置在检查期间发生变化，请重新检测。")
    config = json.loads(original.decode("utf-8-sig"))
    for move in plan.moves:
        if probe(move.new) != 0:
            raise ValueError("候选端口已被占用，请重新检测。")
        _nodes(config, move.section)[move.index]["port"] = move.new
    _write_config(path, original, config)
    return (account[0], plan.endpoint), [(m.protocol, m.old, m.new) for m in plan.moves]


def _write_config(path, original, config):
    fd, name = tempfile.mkstemp(prefix=".cgent-onebot-", dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf8") as stream:
            json.dump(config, stream, ensure_ascii=False, indent=2)
        if path.read_bytes() != original:
            raise ValueError("QQ 配置在写入前发生变化，请重新检测。")
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def restore_account_ports(directory, account, moves):
    """仅撤销仍处于本次迁移状态的字段。任一接口被人修改则保留整份配置。"""
    uid, address = account
    if type(uid) is not int or uid <= 0:
        raise ValueError("待回退的账号无效。")
    path = Path(directory) / "config" / f"onebot_{uid}.json"
    original = path.read_bytes()
    config = json.loads(original.decode("utf-8-sig"))
    changed = False
    for move in moves:
        if (
            move.section not in {"httpServers", "wsServers"}
            or type(move.index) is not int
            or move.index < 0
            or any(
                type(p) is not int or not 1 <= p <= 65535 for p in (move.old, move.new)
            )
        ):
            raise ValueError("待回退的端口记录无效。")
        nodes = _nodes(config, move.section)
        node = nodes[move.index] if move.index < len(nodes) else None
        if not _local_node(node) or node["port"] not in (move.old, move.new):
            raise ValueError("接口已被其他操作修改，保留当前配置。")
        if move.section == "wsServers" and (node.get("path") or "/") != (
            urlsplit(address).path or "/"
        ):
            raise ValueError("接口路径已变更，保留当前配置。")
        changed |= node["port"] == move.new
        node["port"] = move.old
    if changed:
        _write_config(path, original, config)


def repair_account_ports(
    directory, account, *, excluded=None, probe=None, listening=None
):
    plan = plan_account_ports(
        directory, account, excluded=excluded, probe=probe, listening=listening
    )
    return apply_account_ports(directory, account, plan, probe=probe)
