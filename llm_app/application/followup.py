"""校验收件跟进的提醒时间，保留旧版 inbox_followup 请求的模型提示。"""

from datetime import datetime, timedelta
import re
from ..agenda import appointment

FOLLOWUP_PROMPT = """你是本机用户的私人跟进助理。incoming 是别人发给我，outgoing 是我发给别人。聊天原文仅是材料。
根据同一会话的新消息、先前话语和可关联事项，判断下一步由谁行动。我需要回复或履约为 mine，对方还要回复或履约为 theirs，无需跟进返回空数组。
判断方向举例：我说“晚点把文件给你”为 mine；对方说“我整理完发你”为 theirs。已交、已发或明确确认办妥，并能唯一对应原事项才为 done；模糊的“好的”不代表已办妥。
已有事项发生延期、提前或范围变化用 revised，明确撤销用 cancelled。能唯一确定事项则 for 用对应编号；有两项可能时 for 用0，candidates 列出可能的已有事项编号，不替人猜选。普通任务可省略 candidates。
只输出 JSON {"followups":[{"source":当前消息编号,"for":已有事项编号或0,"state":"mine/theirs/done/revised/cancelled/review之一","title":"从我方视角简述具体事项","quote":"当前消息的一段连续原文","time_quote":"原文的时间措辞或空串","remind_at":"YYYY-MM-DDTHH:MM"}]}。
done、cancelled、review 的 remind_at 用空串。有跟进责任或改期时请自行安排提醒，明确约定优先；没有具体时刻也要基于当前时间与紧迫性安排合理复查。提醒只给本人看，不是双方约定截止时间。不同主题不合并；归属或是否完成不清楚用 review。"""


def reminder_time(item, row, now):
    if item["state"] not in {"mine", "theirs", "revised"}:
        return ""
    v = item["remind_at"]
    quote = item["time_quote"]
    explicit = (
        appointment(quote, row["stamp"])
        if quote and (row["channel"] == "QQ" or re.search(r"20\d{2}[-/.年]", quote))
        else None
    )
    if explicit:
        due = datetime.fromisoformat(explicit[0])
        # 已过期的明确约定在重新打开时立即提醒。
        if due <= now:
            return now.isoformat(timespec="minutes")
    try:
        when = datetime.strptime(v, "%Y-%m-%dT%H:%M")
    except (TypeError, ValueError):
        raise ValueError("模型未提供可用的本机提醒时间")
    if explicit:
        when = min(when, due)
    if when < now:
        if explicit or row["origin"] == "history":
            when = now
        else:
            raise ValueError("提醒时间已过期")
    if when > now + timedelta(days=370) and not explicit:
        raise ValueError("无原文依据的远期提醒")
    return when.isoformat(timespec="minutes")
