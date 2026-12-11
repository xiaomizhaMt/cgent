"""提取项目堆栈、技术日志和可在隔离副本重放的普通数据。"""

import ast
import hashlib
import json
import math
import re
from pathlib import Path

from .adapters.source_history import digest, source_path

PRIVATE = re.compile(
    r"password|passwd|token|secret|api.?key|authorization|cookie|密码|密钥|口令|Bearer\s|\bsk-", re.I
)
_PRIVATE_ARG = re.compile(
    r"password|token|secret|cookie|credential|prompt|text|content|message|address|url|path|file|account|sender|recipient|email|phone|^id$|_id$",
    re.I,
)


def clean(value, limit=360):
    line = " ".join(str(value).split())
    if PRIVATE.search(line):
        return "（含凭据标记的行已省略）"
    line = re.sub(r"https?://\S+|[\w.+-]+@[\w.-]+\.[a-zA-Z]+", "[地址]", line)
    line = re.sub(r"(?i)(?:[a-z]:[\\/]|/(?:home|Users)/)[^,，；;]*", "[本机路径]", line)
    line = re.sub(r"(?<!\w)\d{6,}(?!\w)|[A-Za-z0-9_+/=-]{36,}", "[标识]", line)
    return line[:limit]


def technical_logs(lines):
    return [
        clean(s)
        for s in lines
        if not re.search(r"\[(?:已发送|预览|来信|原文)|消息正文|截图内容|回复正文|收件人", str(s))
    ][-12:]


def plain(value, depth=0):
    if depth > 3:
        raise ValueError
    if value is None or type(value) is bool:
        return value
    if type(value) in (int, float) and math.isfinite(value) and abs(value) <= 100_000:
        return value
    if type(value) is str:
        # 文本用同类占位串复现类型/空值边界，原聊天、文件路径不进入源码修复档案。
        if value in {"", "once", "interval", "daily", "weekly", "active", "done", "auto"}:
            return value
        return "sample"
    if type(value) in (list, tuple) and len(value) <= 10:
        return [plain(v, depth + 1) for v in value]
    if (
        type(value) is dict
        and len(value) <= 10
        and all(
            type(k) is str and re.fullmatch("[a-z][a-z0-9_]{0,24}", k) and not _PRIVATE_ARG.search(k)
            for k in value
        )
    ):
        return {k: plain(v, depth + 1) for k, v in value.items()}
    raise ValueError


def capture(project, operation, exc, logs, *, origin=None):
    root = Path(project).resolve()
    frames = []
    replay = None
    trace = exc.__traceback__ if exc is not None else None
    observed = []
    while trace:
        observed.append((trace.tb_frame, trace.tb_lineno))
        trace = trace.tb_next
    if not observed and origin:
        observed.append((origin, origin.f_lineno))
    for frame, line in observed[-16:]:
        try:
            name = Path(frame.f_code.co_filename).resolve().relative_to(root).as_posix()
            path = source_path(root, name)
            raw = path.read_bytes()
        except (OSError, ValueError):
            continue
        code = frame.f_code
        frames.append({"file": name, "function": code.co_qualname, "line": line, "hash": digest(raw)})
        replay = None
        if exc is None or "." in code.co_qualname or code.co_flags & (4 | 8 | 32 | 128):
            continue
        names = code.co_varnames[: code.co_argcount + code.co_kwonlyargcount]
        try:
            if code.co_posonlyargcount or len(names) > 8 or any(_PRIVATE_ARG.search(n) for n in names):
                continue
            replay = {n: plain(frame.f_locals[n]) for n in names}
        except (ValueError, KeyError, OverflowError):
            pass
    kind = type(exc).__name__ if exc is not None else "ServiceError"
    detail = clean(exc) if exc is not None else clean(logs[-1] if logs else operation)
    site = frames[-1] if frames else {}
    fingerprint = hashlib.sha256(
        json.dumps(
            [
                None if exc is not None and frames else operation,
                kind,
                site.get("file"),
                site.get("function"),
                site.get("hash"),
                getattr(exc, "errno", None),
                re.sub(r"\b\d+(?:\.\d+)?\b", "#", detail[:100]),
            ],
            ensure_ascii=False,
        ).encode()
    ).hexdigest()
    return {
        "operation": clean(operation, 60),
        "error": kind,
        "detail": detail,
        "frames": frames[-6:],
        "logs": technical_logs(logs),
        "replay": replay,
        "fingerprint": fingerprint,
    }


def function_node(source, frame):
    tree = ast.parse(source)
    nodes = [
        n
        for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        and n.name == frame["function"].split(".")[-1]
        and n.lineno <= frame["line"] <= n.end_lineno
    ]
    if not nodes:
        raise ValueError("故障位置不在可定位的函数内。")
    return min(nodes, key=lambda n: n.end_lineno - n.lineno)


def context(source, frame, limit=5500):
    node = function_node(source, frame)
    lines = source.splitlines()
    start, end = node.lineno - 1, node.end_lineno
    if len("\n".join(lines[start:end])) > limit:
        start, end = max(start, frame["line"] - 14), min(end, frame["line"] + 12)
    return "\n".join(lines[start:end])[:limit]


def search_sources(project, query):
    if not 3 <= len(query.strip()) <= 100 or "\n" in query or PRIVATE.search(query):
        return {}
    found = {}
    for file in sorted((project / "llm_app").rglob("*.py")):
        rel = file.relative_to(project).as_posix()
        try:
            raw = source_path(project, rel).read_bytes()
            source = raw.decode("utf-8-sig")
            if query.casefold() not in source.casefold():
                continue
            tree = ast.parse(source)
            lines = source.splitlines()
            for node in ast.walk(tree):
                if not isinstance(node, ast.FunctionDef):
                    continue
                for number in range(node.lineno, node.end_lineno + 1):
                    if query.casefold() in lines[number - 1].casefold():
                        frame = {"file": rel, "function": node.name, "line": number, "hash": digest(raw)}
                        found[rel] = frame, raw, context(source, frame)
                        break
                if rel in found:
                    break
        except (ValueError, SyntaxError, OSError):
            continue
        if len(found) == 4:
            break
    return found
