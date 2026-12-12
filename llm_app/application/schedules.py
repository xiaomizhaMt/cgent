"""把桌面主人提出的定时要求转为本机时间表。模型只可选择已实现的任务类型。"""

import json
import re
from datetime import datetime, time, timedelta

from ..contracts import GenerationOptions, ModelError

PLAN_PROMPT = """你给本机用户安排定时任务。用户可以只说明目标，由你选择合理的首次时间与频率。
只返回 JSON 对象，字段为 title（短标题）、kind（reminder 提醒、inbox 检查已收录待办、search 查询公开网页）、
instruction（提醒正文或简短的公开搜索词）、channel（QQ、微信或全部）、first（本机时间 YYYY-MM-DDTHH:MM）、
repeat（once、daily、weekdays、weekly 或 interval）、minutes（interval 的整数分钟，其余为0）。
每天、工作日或每周同一天内有多个时刻时，用 times 数组列出全部 24 小时制 HH:MM，first 为首次执行时刻。
精确遵守用户指定的日期、周几和时间；周期任务 first 是下一次发生时刻。只查询公开资料、所选账号收件或提醒本人，
不发送消息、不执行命令。无法做到的操作返回 {"error":"原因"}。不要把私人资料转成公开搜索词。"""


def schedule_request(text):
    s = text.strip()
    if re.search(r"^(?:不要|不用|取消|删除|暂停)|怎么(?:设置|创建)|如何|[/]search", s):
        return False
    return bool(
        re.search(
            r"^/定时\s|^(?:请|请你|帮我|请帮我)?(?:持续|长期|定期)?(?:跟踪|追踪|监测)|"
            r"^(?:请|帮我)?(?:持续|长期|定期)关注|(?:创建|新建|添加|安排|设置|设个|定个).{0,10}(?:定时任务|定时提醒)|"
            r"(?:每天|每日|每周|每个?工作日|每隔|定期|定时|分钟后|小时后|明[天早晚]).{0,32}"
            r"(?:提醒我|通知我|帮我(?:查|看|整理|跟踪)|追踪|跟踪|检查|汇总|查看)",
            s,
        )
    )


_NUM = r"(?:\d{1,2}|[零〇一二两三四五六七八九十]{1,3})"
_CLOCK = re.compile(
    rf"\s*(凌晨|清晨|早上|早晨|上午|中午|下午|傍晚|晚上|晚间)?\s*({_NUM})\s*"
    rf"(?:[:：](\d{{2}})|[点时](?:钟)?\s*(半|{_NUM}\s*分)?)"
)
_PREFIX = re.compile(r"^(?:/定时\s*|请帮我|帮我|请)?\s*(每天|每日|每个工作日|工作日)\s*")
_CHANNEL = r"(?:QQ|微信)"
_INBOX = re.compile(
    rf"(?:请)?(?:帮我|替我|给我)?(?:查看|检查|看看|查询|汇总|整理|查一下)\s*(?:一下)?(?:我的)?\s*"
    rf"(?P<channels>{_CHANNEL}(?:\s*(?:与|和|及|、|/|以及)\s*{_CHANNEL})?)\s*"
    r"(?:里|中)?(?:今天|今日)?(?:有没有|是否有|是否还有|有无|的)?(?:待办事项|待办|待处理事项)[。！!？? ]*",
    re.I,
)


def _number(value):
    if value.isdecimal():
        return int(value)
    digits = "零一二三四五六七八九"
    value = value.replace("两", "二").replace("〇", "零")
    if value.count("十") == 1:
        left, right = value.split("十")
        if len(left) <= 1 and len(right) <= 1:
            return (digits.index(left) if left else 1) * 10 + (digits.index(right) if right else 0)
    if len(value) == 1 and value in digits:
        return digits.index(value)
    raise ValueError("无法识别时间，请使用 10:00、22:00 这样的时刻。")


def clock_request(text):
    prefix = _PREFIX.match(text.strip())
    if not prefix:
        return None
    rest = text.strip()[prefix.end() :]
    slots = set()
    period = None
    while match := _CLOCK.match(rest):
        raw_period, hour, minute, suffix = match.groups()
        period = raw_period or period
        h = _number(hour)
        m = (
            int(minute)
            if minute
            else 30
            if suffix == "半"
            else _number(suffix[:-1].strip())
            if suffix
            else 0
        )
        if period:
            if h > 12:
                if raw_period in {"凌晨", "清晨", "早上", "早晨", "上午"}:
                    raise ValueError("上午与 24 小时时刻不一致，请核对执行时间。")
                period = None  # 后一个显式 24 小时时刻
            elif period in {"下午", "傍晚", "晚上", "晚间"}:
                h = h % 12 + (0 if h == 12 and period in {"晚上", "晚间"} else 12)
            elif period == "中午":
                h = h + 12 if 1 <= h <= 6 else h
            elif h == 12 and period == "凌晨":
                h = 0
        if not 0 <= h < 24 or not 0 <= m < 60:
            raise ValueError("时刻超出范围，请输入 00:00 至 23:59。")
        slots.add(f"{h:02}:{m:02}")
        rest = rest[match.end() :].lstrip()
        sep = re.match(r"(?:以及|还有|与|和|及|、|，|,)\s*", rest)
        if not sep or not _CLOCK.match(rest[sep.end() :]):
            break
        rest = rest[sep.end() :]
    if not slots:
        return None
    if re.match(r"(?:至|到|起至|-|—|~|～|\d|点|分)", rest):
        return None
    return ("weekdays" if "工作日" in prefix[1] else "daily", sorted(slots), rest.lstrip(" ，,"))


def time_choice(text):
    """只接受一个独立时刻，用于回答上一步的时间确认。"""
    if len(text) > 48 or not any(ch in text for ch in ":：点时"):
        return None
    value = re.sub(r"^(?:那就|就定在|就选|改成|改到|就)", "", text.strip())
    value = re.sub(r"(?:就(?:可以|行|好)|可以|吧|即可|就够了)?了?[。！!～~]*$", "", value).strip()
    if not _CLOCK.fullmatch(value):
        return None
    try:
        clock = clock_request("每天" + value)
        return clock[1][0] if clock else None
    except ValueError:
        return None


def task_reminder_request(text):
    return bool(re.search(r"(?:前一[天日晚]|提前一[天晚])(?:的)?(?:早上|上午|下午|晚上|傍晚)?(?:请|帮我)?提醒我[。！! ]*$", text)
                and not re.search(r"不要|不用|取消|如何|怎么|如果|/search", text))


def explicit_inbox_plan(text, now):
    clock = clock_request(text)
    if not clock:
        return None
    rule, times, goal = clock
    match = _INBOX.fullmatch(goal)
    if not match:
        return None
    channels = match["channels"].upper()
    channel = "全部" if "QQ" in channels and "微信" in channels else "QQ" if "QQ" in channels else "微信"
    title = f"检查{' QQ 和微信' if channel == '全部' else ' QQ' if channel == 'QQ' else '微信'}待办"
    day = now.date()
    while rule == "weekdays" and day.weekday() > 4:
        day += timedelta(days=1)
    job = {
        "kind": "inbox",
        "title": title,
        "instruction": title,
        "channel": channel,
        "repeat": rule,
        "times": times,
        "period": "今天" if re.search("今天|今日", goal) else "",
        "minutes": 0,
        "first": datetime.combine(day, time.fromisoformat(times[0])).timestamp(),
    }
    job["next"] = advance(job, now.timestamp())
    return job


def advance(job, after):
    rule, first = job["repeat"], job["first"]
    if after < first:
        return first
    if rule == "once":
        return None
    if rule == "interval":
        period = job["minutes"] * 60
        return first + (int((after - first) // period) + 1) * period
    origin, now = datetime.fromtimestamp(first), datetime.fromtimestamp(after)
    slots = [time.fromisoformat(s) for s in job["times"]] if job.get("times") else [origin.time()]
    day = now.date()
    while True:
        if (rule != "weekdays" or day.weekday() < 5) and (
            rule != "weekly" or day.weekday() == origin.weekday()
        ):
            for slot in slots:
                candidate = datetime.combine(day, slot).timestamp()
                if candidate > after:
                    return candidate
        day += timedelta(days=1)


def validate_plan(raw, now, clock=None):
    value = json.loads(re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", raw.strip(), flags=re.I))
    if not isinstance(value, dict):
        raise ValueError("计划格式无效")
    if value.get("error"):
        raise ModelError(str(value["error"])[:180])
    if clock:
        rule, slots, _ = clock
        value.update(repeat=rule, times=slots, minutes=0, first=now.strftime("%Y-%m-%dT") + slots[0])
    job = {k: value[k] for k in ("title", "kind", "instruction", "channel", "first", "repeat", "minutes")}
    for k, limit in (("title", 75), ("instruction", 480)):
        if not isinstance(job[k], str) or not 0 < len(job[k].strip()) <= limit:
            raise ValueError("标题或内容无效")
        job[k] = job[k].strip()
    if job["kind"] not in {"reminder", "inbox", "search"} or job["channel"] not in {"QQ", "微信", "全部"}:
        raise ValueError("不支持的定时任务类型")
    if job["repeat"] not in {"once", "daily", "weekdays", "weekly", "interval"}:
        raise ValueError("重复规则无效")
    if type(job["minutes"]) is not int or (
        job["repeat"] == "interval" and not 1 <= job["minutes"] <= 525600
    ):
        raise ValueError("重复间隔无效")
    first = datetime.strptime(job["first"], "%Y-%m-%dT%H:%M")
    if value.get("times") not in (None, []):
        slots = value["times"]
        if (
            job["repeat"] not in {"daily", "weekdays", "weekly"}
            or not isinstance(slots, list)
            or not slots
            or any(
                not isinstance(s, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", s) for s in slots
            )
            or first.strftime("%H:%M") not in slots
        ):
            raise ValueError("times 应包含首次时刻，各项使用 24 小时制 HH:MM")
        job["times"] = sorted(set(slots))
    if job["repeat"] == "weekdays":
        while first.weekday() > 4:
            first += timedelta(days=1)
    job["first"] = first.timestamp()
    if job["repeat"] == "once" and job["first"] < now.replace(second=0, microsecond=0).timestamp():
        raise ValueError("首次运行时间已过")
    job["next"] = job["first"] if job["repeat"] == "once" else advance(job, now.timestamp())
    return job


async def plan_schedule(model, text, *, now=None):
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= 1800:
        raise ValueError("请输入 1～1800 字的要求。")
    now = now or datetime.now()
    clock = clock_request(text)
    data = {"本机时间": now.isoformat(timespec="seconds"), "星期": now.isoweekday(), "用户要求": text}
    if clock:
        data["已识别的重复规则"], data["已识别的执行时刻"] = clock[:2]
    for _ in range(2):
        reply = await model.generate(
            [{"role": "user", "content": json.dumps(data, ensure_ascii=False)}],
            GenerationOptions(False, 600, "schedule_plan", 0),
        )
        try:
            return validate_plan(reply.text, now, clock)
        except (ValueError, TypeError, KeyError) as exc:
            data["校验反馈"] = str(exc)[:150]
    raise ValueError("计划未通过校验 · " + data["校验反馈"])
