"""可溯源事项的匹配、时间解析与日历导出。只使用来信原话或主人的手动修订。"""

from datetime import date, datetime, time, timedelta, timezone
import re
from uuid import uuid5, NAMESPACE_URL


def deadline_value(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d(?:T\d\d:\d\d)?", value):
        raise ValueError("截止日期格式无效。")
    datetime.fromisoformat(value)
    return value


_DAY = re.compile(r"(?P<year>20\d{2})[-/.年](?P<month>\d{1,2})[-/.月](?P<day>\d{1,2})日?|(?P<relative>今天|今日|昨天|昨日|明天|明日|后天|前天)|(?P<week>下下|下|上|本|这)?(?:周|星期)(?P<weekday>[一二三四五六日天])")


def calendar_mentions(text, stamp):
    """计算原文日期词的日历坐标，不据此决定两条消息是否相关。"""
    base = datetime.fromtimestamp(stamp).date()
    result = []
    for match in _DAY.finditer(text):
        if match["year"]:
            try:
                day = date(int(match["year"]), int(match["month"]), int(match["day"]))
            except ValueError:
                continue
        elif match["relative"]:
            n = {"今天": 0, "今日": 0, "昨天": -1, "昨日": -1, "明天": 1, "明日": 1, "后天": 2, "前天": -2}[
                match["relative"]
            ]
            day = base + timedelta(days=n)
        else:
            idx = "一二三四五六日".index(match["weekday"].replace("天", "日"))
            n = {"下下": 2, "下": 1, "上": -1, "本": 0, "这": 0, None: 0}[match["week"]]
            day = base + timedelta(days=idx - base.weekday() + 7 * n)
            if not match["week"] and day < base:
                day += timedelta(days=7)
        result.append(dict(text=match[0], date=day.isoformat()))
    return result


def appointment(text, stamp):
    """只推导原文有日期和可辨认钟点的时间段；其他期限保留原话。"""
    dates = calendar_mentions(text, stamp)
    if not dates:
        return None
    explicit = next((m for m in dates if m["text"][:1].isdigit()), dates[0])
    day = date.fromisoformat(explicit["date"])

    def clock_number(m):
        digits = "零一二三四五六七八九"
        word = m[0].replace("两", "二")
        if "十" in word:
            tens, ones = word.split("十", 1)
            if (
                len(tens) <= 1
                and len(ones) <= 1
                and (not tens or tens in digits)
                and (not ones or ones in digits)
            ):
                return str((digits.index(tens) if tens else 1) * 10 + (digits.index(ones) if ones else 0))
        return str(digits.index(word)) if len(word) == 1 and word in digits else word

    text = re.sub(r"[零一二两三四五六七八九十]{1,3}(?=[点时])", clock_number, text)
    matches = list(
        re.finditer(
            r"(上午|下午|晚上|中午|早上)?\s*(?<!\d)(\d{1,2})(?:[:：](\d{2})|[点时](半|\d{1,2}分?)?)", text
        )
    )
    if not matches:
        return None
    times = []
    for i, m in enumerate(matches[:2]):
        h = int(m[2])
        n = int(m[3] or (30 if m[4] == "半" else (m[4] or "0").rstrip("分")))
        if (m[1] or (matches[0][1] if i else "")) in ("下午", "晚上", "中午") and h < 12:
            h += 12
        if h >= 24 or n >= 60:
            return None
        times.append(datetime.combine(day, time(h, n)))
    end = times[1] if len(times) > 1 else times[0] + timedelta(hours=1)
    if end <= times[0]:
        return None
    return (times[0].isoformat(timespec="minutes"), end.isoformat(timespec="minutes"))


def valid_interval(start, end):
    try:
        a, b = datetime.fromisoformat(start), datetime.fromisoformat(end)
        if a.tzinfo or b.tzinfo or b <= a:
            raise ValueError()
    except (ValueError, TypeError):
        raise ValueError("请确认本地开始和结束时间，结束须晚于开始。") from None
    return a.isoformat(timespec="minutes"), b.isoformat(timespec="minutes")


def calendar_file(items):
    def esc(s):
        return re.sub(
            r"\r\n|\r|\n", r"\\n", str(s).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
        )

    def utc(s):
        return datetime.fromisoformat(s).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    def fold(s):
        line = b""
        parts = []
        for char in s:
            ch = char.encode()
            if len(line) + len(ch) > 75:
                parts.append(line)
                line = b" "
            line += ch
        return b"\r\n".join([*parts, line])

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Cgent//Personal agenda//ZH-CN",
        "CALSCALE:GREGORIAN",
    ]
    for r in items:
        uid = uuid5(
            NAMESPACE_URL,
            "/".join(str(r[k]) for k in ("channel", "account", "kind", "target", "remote_id", "id")),
        )
        lines += [
            "BEGIN:VEVENT",
            "UID:" + str(uid) + "@cgent.local",
            "DTSTAMP:" + stamp,
            "DTSTART:" + utc(r["starts"]),
            "DTEND:" + utc(r["ends"]),
            "SUMMARY:" + esc(r["title"]),
            "DESCRIPTION:"
            + esc(f"{r['channel']} · {r['name'] or r['target']} · 原文 #{r['mail_id']}\n{r['quote']}"),
            "END:VEVENT",
        ]
    return b"\r\n".join(fold(s) for s in [*lines, "END:VCALENDAR"]) + b"\r\n"
