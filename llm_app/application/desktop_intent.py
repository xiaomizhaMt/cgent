"""只解析来自本机输入框的明确指令。引用的文件、网页、收到的消息不进入这里。"""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Dispatch:
    channel: str
    kind: str
    target: str
    body: str
    compose: bool = False


_PREFIX = r"^(?:请(?:你)?|帮我|麻烦(?:你)?|请帮我)?\s*"
_NEGATED = re.compile(
    r"不要(?:真的)?发|别发|先不发|暂不发|不(?:要|用)发送|不用发|只(?:需|要)?(?:起草|拟|写)|模拟发送"
)
_QUOTED_TARGET = re.compile(
    r"^(?:请|帮我)?(?:用)?微信(?:发送给|发给|给)\s*[「“]([^」”]{1,64})[」”]\s*(?:发送|发)?\s*[：:]\s*(.+)$",
    re.S,
)


def _body(match):
    value = match.strip()
    if (value.startswith("「") and value.endswith("」")) or (value.startswith("“") and value.endswith("”")):
        value = value[1:-1]
    if not value.strip() or len(value) > 6000:
        raise ValueError("发送内容为空或过长。")
    return value


def plan_destination(goal):
    """只有主人目标末尾明确指定的收件人可以进入成果预览。"""
    if _NEGATED.search(goal) or re.search(r"别再发|不再发|取消发送|[?？]", goal):
        return None
    match = re.search(r"(?:发给|发送给|提交给)\s*(?:(QQ群|QQ好友|QQ号|QQ|群聊|群)\s*([1-9]\d{4,11})|"
                      r"微信\s*[「“]([^」”\n]{1,64})[」”])[。！! ]*$", goal, re.I)
    if not match:
        return None
    if match[3]:
        return ("wechat", "current", match[3])
    return ("qq", "group" if "群" in match[1] else "private", match[2])


def qq_support_intent(text):
    """区分主人的维修请求、只读问题与需要本地模型选择工具的口语描述。"""
    s = re.sub(r"[\s，,。！!]", "", text).casefold()
    if (len(s) > 120 or not re.search(r"qq|onebot|snowluma", s)
            or re.search(r"发给|发送给|转发|拟写|写一|有人说|消息说|聊天记录|收到的|/search|[：:“”「」\n]", text, re.I)):
        return None
    if re.fullmatch(r"(?:请|请帮我|帮我|麻烦)?(?:自动)?(?:修复|修好|恢复)(?:我的|本机的?)?(?:qq|onebot|snowluma)(?:连接|接口|端口|断线)?(?:故障|问题)?", s):
        return "repair"
    if not re.search(r"连不上|连不通|连接|端口|接口|断线|掉线|eacces", s):
        return None
    if re.search(r"只(?:需|要)?(?:看|查|读|解释|诊断|检查)|(?:别|不要|不用|暂不)(?:自动)?(?:修|改|处理|动|重启)|为什么|什么原因|能不能|能否|是否|[?？]|吗$", s):
        return "diagnose"
    if re.fullmatch(r"(?:请|请帮我|帮我)?(?:检查|排查|诊断|查看)(?:我的)?(?:qq|onebot|snowluma)(?:的)?(?:连接|接口|端口)(?:状态|故障|问题)?", s):
        return "diagnose"
    if re.search(r"连不上|连不通|连接失败|断线|掉线|eacces|端口冲突|接口.*(?:问题|异常|故障)|(?:连接|端口).*(?:修复|处理|修好)", s):
        return "choose"
    return None


def dispatch(text, latest_draft=""):
    # 收件人必须来自本机指令或本地手动选择，模型不可自行产生号码。
    head = text.split("：", 1)[0].split(":", 1)[0]
    if _NEGATED.search(head) or re.search(r"能否|能不能|可不可以|是否|可以.{0,8}(给|发)|[?？]$", head):
        return None
    verbs = r"(?:回复给|回复|发送给|发给|给)"
    qq = re.fullmatch(
        _PREFIX
        + r"(?:用)?(?:(?:QQ|qq)\s*)?"
        + verbs
        + r"\s*(?:(QQ好友|QQ号|QQ|qq|好友|群聊|QQ群|群)\s*)?([1-9]\d{4,11})\s*(?:发(?:送)?(?:消息)?)?\s*[：:]\s*(.+)",
        text.strip(),
        re.S,
    )
    if qq:
        kind, number, content = qq.groups()
        return Dispatch("qq", "group" if kind and "群" in kind else "private", number, _body(content))
    word = re.fullmatch(
        _PREFIX
        + r"(?:把|将)(?:刚才的?|上面(?:的)?|这份|上一条)(?:草稿|总结|回答|内容|消息)?(?:用QQ|通过QQ)?(?:发给|发送给)\s*(QQ好友|QQ号|QQ|好友|QQ群|群聊|群)?\s*([1-9]\d{4,11})[。！! ]*",
        text.strip(),
        re.I,
    )
    if word and latest_draft:
        return Dispatch(
            "qq", "group" if word[1] and "群" in word[1] else "private", word[2], _body(latest_draft)
        )
    composed = re.fullmatch(
        _PREFIX
        + r"(?:写|拟)(?:一条|一段|一句)?(?P<body>.{1,180}?)[，, ]*(?:并|然后|直接)?"
        r"(?:(?:用|通过)(?P<via>QQ|微信))?(?:发送给|发给)\s*(?P<dest>QQ好友|QQ号|QQ群|QQ|好友|群聊|群|微信)?\s*"
        r"(?:[「“](?P<name>[^」”\r\n]{1,64})[」”]|(?P<number>[1-9]\d{4,11}))[。！! ]*",
        text.strip(),
        re.I,
    )
    if composed:
        via, dest = composed["via"], composed["dest"]
        if via and dest and (via == "微信") != (dest == "微信"):
            raise ValueError("指令中的发送通道不一致，请指定 QQ 或微信。")
        if "微信" in (via, dest):
            if not composed["name"]:
                raise ValueError("请用「会话名」指定已绑定的微信收件人。")
            return Dispatch("wechat", "current", composed["name"], composed["body"], True)
        if composed["name"]:
            if not (via or dest):
                raise ValueError("请在收件人名称前写明 QQ 或微信。")
            return Dispatch("qq", "named", composed["name"], composed["body"], True)
        kind = "group" if dest and "群" in dest else "private"
        return Dispatch("qq", kind, composed["number"], composed["body"], True)
    wx = _QUOTED_TARGET.fullmatch(text.strip())
    if wx:
        return Dispatch("wechat", "current", wx[1], _body(wx[2]))
    named = re.fullmatch(
        _PREFIX + r"(?:用)?(QQ|微信)\s*(?:回复|发给|发送给)\s*[「“]([^」”]{1,64})[」”]\s*[：:]\s*(.+)",
        text.strip(),
        re.S | re.I,
    )
    if named:
        return Dispatch("qq" if named[1].lower() == "qq" else "wechat", "named", named[2], _body(named[3]))
    order = re.sub(
        r"^(请帮我|帮我|请)?(回复|回一下)\s*(QQ|微信)\s*",
        lambda m: (m[1] or "") + m[3] + m[2],
        text.strip(),
        flags=re.I,
    )
    delegated = re.fullmatch(
        _PREFIX
        + r"(?:用)?(QQ|微信)\s*(?:回复|回一下|回)\s*(?:(群|好友)\s*)?(?:[「“]([^」”]{1,64})[」”]|([1-9]\d{4,11}))(?:刚才的|的)?(?:那条)?(?:消息|来信)?[。！! ]*",
        order,
        re.I,
    )
    if delegated:
        chan = "qq" if delegated[1].lower() == "qq" else "wechat"
        return Dispatch(
            chan,
            "named" if delegated[3] else ("group" if delegated[2] == "群" else "private"),
            delegated[3] or delegated[4],
            "以对方最近来信为依据，按我的身份直接回复。",
            True,
        )
    return None


SETTING_NAMES = {
    "鼠标速度": "mouse_speed",
    "鼠标指针速度": "mouse_speed",
    "滚轮行数": "wheel_lines",
    "滚轮每格滚动行数": "wheel_lines",
    "键盘重复速度": "keyboard_speed",
}


def setting_request(text):
    match = re.fullmatch(
        _PREFIX
        + r"(?:把|将|设置)?\s*("
        + "|".join(map(re.escape, SETTING_NAMES))
        + r")\s*(?:改为|设为|调到|改成|设置为|调整为)\s*(\d{1,3})\s*[。！!]?",
        text.strip(),
    )
    return (SETTING_NAMES[match[1]], int(match[2])) if match else None
