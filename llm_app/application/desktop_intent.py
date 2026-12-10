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
        + r"(?:写|拟)(?:一条|一段|一句)?(.{1,180}?)[，, ]*(?:并|然后|直接)?(?:用QQ|通过QQ)?(?:发送给|发给)\s*(QQ好友|QQ号|QQ|好友|QQ群|群聊|群)?\s*([1-9]\d{4,11})[。！! ]*",
        text.strip(),
        re.I,
    )
    if composed:
        return Dispatch(
            "qq",
            "group" if composed[2] and "群" in composed[2] else "private",
            composed[3],
            composed[1],
            True,
        )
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
