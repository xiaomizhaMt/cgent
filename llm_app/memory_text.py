"""本地检索用词，不依赖在线嵌入服务。保留编号、英文词和中文二／三字片段。"""

import re
import unicodedata

STOP = {
    "什么",
    "么时",
    "时候",
    "之前",
    "请问",
    "帮我",
    "我想",
    "想问",
    "一个",
    "一下",
    "一下子",
    "我的",
    "记得",
    "记忆",
    "是什",
    "是什么",
    "吗",
    "这个",
    "那个",
    "告诉",
    "诉我",
    "我们",
    "一下",
    "今天",
    "你好",
}
SECRET = re.compile(
    r"(?i)\b(?:sk-[\w-]{12,}|bearer\s+\S+|(?:api[_ -]?key|password|token)\s*[:=]\s*\S+)|(?:密码|密钥|口令)\s*[是为:=：]\s*\S+"
)


def terms(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    found = {}
    for word in re.findall(r"[a-z0-9][a-z0-9_.-]*|[\u3400-\u9fff]+", text):
        if word[0].isascii():
            for item in [re.sub(r"[^a-z0-9]", "", word), *re.findall("[a-z0-9]+", word)]:
                if len(item) >= 2:
                    found[item] = None
        else:
            for n in (3, 2):
                for i in range(len(word) - n + 1):
                    item = word[i : i + n]
                    if item not in STOP:
                        found[item] = None
    return list(found)
