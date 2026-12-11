"""聊天中可核对的附件名称、文件提及和原文索引。"""

from html import unescape
from datetime import datetime, timedelta
import json
import re
from .agenda import calendar_mentions


def source_fields(row):
    entry = dict(row)
    sent = entry.get("sent_stamp")
    stamp = row["stamp"] if entry.get("channel") == "QQ" or sent is None else sent
    when = datetime.fromtimestamp(stamp)
    return dict(
        stamp=stamp,
        time=when.isoformat(timespec="minutes"),
        weekday="星期" + "一二三四五六日"[when.weekday()],
        week_monday=(when.date() - timedelta(days=when.weekday())).isoformat(),
        clock="发布时间" if entry.get("channel") == "QQ" or sent is not None else "读取时间",
        sender=entry.get("sender", ""),
        author=entry.get("author", ""),
        remote_id=entry.get("remote_id", ""),
        dates=calendar_mentions(row["text"][:1800], stamp)
        if entry.get("channel") == "QQ" or sent is not None
        else [],
        reply_to=re.findall(r"(?:\[引用消息\s+|\[CQ:reply,id=)(-?\d+)", row["text"]),
    )


def file_name(data):
    name = data.get("name") or data.get("file_name") or data.get("filename")
    if not name:
        candidate = data.get("file")
        if isinstance(candidate, str) and re.fullmatch(r"[^:/\\\r\n]+\.\w{1,12}", candidate):
            name = candidate
    return name.strip() if isinstance(name, str) and 0 < len(name.strip()) <= 255 else ""


def attachment_names(message):
    if isinstance(message, str):
        segments = (
            dict(pair.split("=", 1) for pair in match[1].split(",") if "=" in pair)
            for match in re.finditer(r"\[CQ:file,([^\]]+)\]", message)
        )
        names = (unescape(file_name(data)) for data in segments)
    else:
        names = (
            file_name(s["data"])
            for s in message or []
            if isinstance(s, dict) and s.get("type") == "file" and isinstance(s.get("data"), dict)
        )
    return tuple(dict.fromkeys(name for name in names if name))


# 文件名是来源索引，不是本机路径。只接受原文中可辨认的名称。
_CARD = re.compile(
    r"\[(?:file\s+|文件[：:\s]+)([^\]\r\n]{1,240})\]|(?:\[文件\]|(?:^|\n)文件[：:\n])\s*([^\r\n\[\]]{1,180}\.\w{1,12})",
    re.I,
)
_QUOTED = re.compile(r'[《「“"\x60]([^《》「」“”"\x60\r\n]{1,150}\.[a-z0-9]{1,12})[》」”"\x60]', re.I)
_FILE_SIZE = re.compile(r"^([^\r\n/\\]{1,180}\.[a-z0-9]{1,12})\s+\d+(?:\.\d+)?\s*[KMGT]?B\s*$", re.I)
_NAME = re.compile(
    r"(?<![\w./\\])[\w-][\w.()-]{0,119}\.(?:docx?|xlsx?|pptx?|pdf|zip|7z|rar|txt|md|csv|png|jpe?g|py|cpp|json)(?![\w.])",
    re.I,
)


def file_candidates(rows):
    result = {}
    seen = set()
    for row in rows:
        if row["id"] in seen:
            continue
        seen.add(row["id"])
        text = row["text"]
        metadata = row["file_names"] if "file_names" in row.keys() else None
        names = {name: "聊天附件" for name in json.loads(metadata)} if metadata else {}
        label = "聊天附件" if metadata is None else "提及文件"
        for m in _CARD.finditer(text):
            names.setdefault((m[1] or m[2]).strip(), label)
        size = _FILE_SIZE.fullmatch(text.strip())
        if size:
            names.setdefault(size[1].strip(), label)
        if metadata is None:
            for name in attachment_names(text):
                names.setdefault(name, label)
        for pattern in (_QUOTED, _NAME):
            for m in pattern.finditer(text):
                name = m[1] if m.lastindex else m[0]
                if not any(name in previous or previous in name for previous in names):
                    names[name] = "提及文件"
        for index, (name, kind) in enumerate(names.items()):
            if 0 < len(name) <= 255:
                result[f"{row['id']}:{index}"] = dict(source=row["id"], name=name, kind=kind)
    return result
