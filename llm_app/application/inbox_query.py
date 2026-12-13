"""识别主人在桌面对话中查收件、补查和整理待办的请求，不代发消息。"""

from dataclasses import dataclass
from datetime import datetime, time, timedelta
import re
import unicodedata


@dataclass(frozen=True)
class InboxQuery:
    tasks: bool
    channel: str | None
    period: str = ""
    incoming: bool = False
    mine: bool = False
    follow: str = ""
    organize: bool = False
    backfill: bool = False
    offline: bool = False

    def interval(self, now=None):
        today = (now or datetime.now()).date()
        offsets = {
            "今天": (0, 1),
            "昨天": (-1, 0),
            "前天": (-2, -1),
            "本周": (-today.weekday(), 1),
            "上周": (-today.weekday() - 7, -today.weekday()),
            "近七天": (-6, 1),
        }
        if self.period not in offsets:
            return None
        return tuple(
            datetime.combine(today + timedelta(days=i), time.min).timestamp() for i in offsets[self.period]
        )


def inbox_query(text):
    s = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).casefold().strip("。!?")
    if (
        not s
        or len(s) > 180
        or re.search(
            r"^(?:/search|如果|假如|解释|介绍|举例)|如何|怎么(?:查看|查询|恢复|导出|设置)|为什么|"
            r"别(?:查|看)|不要(?:查|看)|^(?:请|帮我)?(?:发送|发给)|(?:转发|代发|删除|清空|导出|编写|写个|写一|举个例)|提示词|教程|"
            r"(?:不要|别|不用|无需|禁止|停止|取消|怎么|如何).{0,8}(?:补查|补差|补收|补拉|同步|补读|补检)|补差价",
            s,
        )
    ):
        return None
    qq, wx = "qq" in s, "微信" in s
    channel = "QQ" if qq and not wx else "微信" if wx and not qq else None
    mine = bool(re.search(r"我(?:要|该|需要|得|还有什么要)(?:去)?(?:做|办|处理|回复)|让我|交给我|需要我", s))
    follow = (
        "等对方回复"
        if re.search(r"等(?:谁|对方)回复", s)
        else "待我回复"
        if re.search(r"待我回复|还有什么要回复", s)
        else ""
    )
    tasks = bool(mine or follow or re.search(r"待办|代办|待处理|任务|要我动手", s))
    history = bool(re.search(r"消息|来信|聊天记录|聊天历史|历史记录|发来|谁.{0,6}发", s))
    offline = bool(re.search(
        r"(?:关闭|关机|离线|没开|没运行|未运行|退出|关掉|不在线|不在)(?:时|后|以来|的?期间|这段|那段)"
        r"|上次(?:检查|补查|退出|关闭)(?:后|以来)|离线消息", s
    ))
    action = r"(?:补查|补差|补收|补拉|补读|补检|重新同步|重新检查)"
    bare = re.fullmatch(r"(?:请|麻烦|能不能|可以)?(?:帮我|给我)?(?:再|去)?" + action + r"(?:一次|一下|一遍|下)?(?:吧|吗)?", s)
    backfill = bool(bare or (
        (qq or wx or history or tasks or offline or "收件" in s or "聊天" in s)
        and (re.search(action, s) or "补一下" in s or offline and re.search(r"查|看|整理|有没有|有无|哪些|有什么|收到了|漏了", s))
        and not re.search(r"只(?:查|看|用)(?:本地|本机|已收录)|是否支持|是什么|是什么意思|设置里|功能介绍|举例|不用补|无需补", s)
    ))
    if backfill:
        # “补查一下”默认核对待办。明确只要消息原文时仍按消息列表返回。
        tasks = tasks or not history
    if mine and not (backfill or qq or wx or history or follow or re.search(r"待办|代办|待处理|任务|要我动手", s)):
        return None
    request = bool(
        re.search(
            r"^(?:请|帮我|替我|麻烦|能否|可以|能不能|我想)?(?:帮我)?(?:查|看|读|打开|列|整理|总结|显示|回顾)|"
            r"有没有|有哪些|有什么|有谁|谁.{0,6}发|我在等谁|还有什么|了吗|了什么|有.*吗",
            s,
        )
    )
    named_history = bool(
        re.fullmatch(
            r"(?:我的)?(?:今天|昨天|最近)?(?:qq|微信)的?(?:今天|昨天|最近)?的?(?:历史消息|消息|聊天记录|聊天历史|历史记录)",
            s,
        )
    )
    if (
        not backfill
        and s != "/待办"
        and not named_history
        and not (request and (tasks or (history and (qq or wx or "来信" in s))))
    ):
        return None
    period = next((p for p in ("今天", "昨天", "前天", "本周", "上周") if p in s), "")
    if not period and re.search(r"最近[7七]天|近[7七]天|过去[7七]天", s):
        period = "近七天"
    if "今日" in s:
        period = "今天"
    if "这周" in s:
        period = "本周"
    incoming = bool(re.search(r"来信|发来|发给我|给我发|收到|交给我|让我", s))
    return InboxQuery(tasks, channel, period, incoming, mine, follow,
                      backfill or s.startswith(("整理", "帮我整理")), backfill, offline)
