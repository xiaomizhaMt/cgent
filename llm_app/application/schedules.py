"""把桌面主人提出的定时要求转为本机时间表。模型只可选择已实现的任务类型。"""

from datetime import datetime, timedelta
import json
import re
from ..contracts import GenerationOptions, ModelError

PLAN_PROMPT = """你给本机用户安排定时任务。用户可以只说明目标，由你选择合理的首次时间与频率。
只返回 JSON 对象，字段为 title（短标题）、kind（reminder 提醒、inbox 检查已收录待办、search 查询公开网页）、
instruction（提醒正文或简短的公开搜索词）、channel（QQ、微信或全部）、first（本机时间 YYYY-MM-DDTHH:MM）、
repeat（once、daily、weekdays、weekly 或 interval）、minutes（interval 的整数分钟，其余为0）。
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
    candidate = datetime.combine(now.date(), origin.time())
    while (
        candidate <= now
        or (rule == "weekdays" and candidate.weekday() > 4)
        or (rule == "weekly" and candidate.weekday() != origin.weekday())
    ):
        candidate += timedelta(days=1)
    return candidate.timestamp()


def validate_plan(raw, now):
    value = json.loads(re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", raw.strip(), flags=re.I))
    if not isinstance(value, dict):
        raise ValueError("计划格式无效")
    if value.get("error"):
        raise ModelError(str(value["error"])[:180])
    job = {k: value[k] for k in ("title", "kind", "instruction", "channel", "first", "repeat", "minutes")}
    for k, limit in (("title", 75), ("instruction", 480)):
        if not isinstance(job[k], str) or not 0 < len(job[k].strip()) <= limit:
            raise ValueError("标题或内容无效")
        job[k] = job[k].strip()
    if job["kind"] not in {"reminder", "inbox", "search"} or job["channel"] not in {"QQ", "微信", "全部"}:
        raise ValueError("不支持的定时任务类型")
    if job["repeat"] not in {"once", "daily", "weekdays", "weekly", "interval"}:
        raise ValueError("重复规则无效")
    if type(job["minutes"]) is not int or (job["repeat"] == "interval" and not 1 <= job["minutes"] <= 525600):
        raise ValueError("重复间隔无效")
    first = datetime.strptime(job["first"], "%Y-%m-%dT%H:%M")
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
    data = {"本机时间": now.isoformat(timespec="seconds"), "星期": now.isoweekday(), "用户要求": text}
    for _ in range(2):
        reply = await model.generate(
            [{"role": "user", "content": json.dumps(data, ensure_ascii=False)}],
            GenerationOptions(False, 600, "schedule_plan", 0),
        )
        try:
            return validate_plan(reply.text, now)
        except (ValueError, TypeError, KeyError) as exc:
            data["校验反馈"] = str(exc)[:150]
    raise ValueError("本地模型未给出有效时间表。请写明首次时间和重复频率，再试一次。")
