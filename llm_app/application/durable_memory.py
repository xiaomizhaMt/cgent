"""显式记忆指令只来自桌面用户，不接受联网资料、模型输出和联系人消息作为指令。"""

import re
from .conversation_memory import Recall


def memory_command(text):
    s = text.strip()
    if s in {"查看记忆", "查看长期记忆", "你记住了什么", "/memory", "列出记忆"}:
        return ("list", "", "")
    if s in {"整理上下文", "/compact", "压缩对话"}:
        return ("compact", "", "")
    m = re.fullmatch(
        r"(?:请|帮我)?(记住|请记住|更正记忆|更新记忆|忘记记忆|忘记|删除记忆)\s*[:：]?\s*(.{1,1650})", s, re.S
    )
    if not m:
        return None
    verb, rest = m.groups()
    rest = rest.strip()
    if verb in {"忘记", "忘记记忆", "删除记忆"}:
        return ("forget", rest, "")
    parts = re.split(r"[:：=]", rest, maxsplit=1)
    title = parts[0].strip() if len(parts) > 1 else rest[:50]
    return (
        "update" if verb in {"更正记忆", "更新记忆"} else "save",
        title,
        (parts[-1] if len(parts) > 1 else rest).strip(),
    )


def explicit_preference(text):
    s = text.strip().rstrip("。")
    if len(s) > 220 or re.search(
        r"[?？\n]|(?:可以吗|好不好|能不能|另外|顺便)|(?:发送给|执行命令|密码|密钥)", s
    ):
        return None
    m = re.fullmatch(
        r"(?:(?:纠正一下|更正一下|改一下)[，,：:]?\s*)?"
        r"(?:(?:以后|今后|下次)(?:请|都|默认)?|我的(?:长期)?偏好是|这个项目的规则是)(.{2,180})", s
    )
    if not m:
        return None
    body = m[1].strip(" ·：:，,")
    if re.search(r"(?:每天|每周|定时|提醒我|帮我发|自动回复|运行命令|打开文件)", body):
        return None
    if re.search(r"群聊|课程群|群通知|群里|消息|待办|代办|收件|通知|发布人|截止", body):
        topic = re.split(r"[，,。]|优先|尽量|只看|改成|改为|应该|必须", body, maxsplit=1)[0]
        return ("save", "收件偏好 · " + (topic or body)[:48], body)
    if s.startswith(("下次", "今后", "以后")) and not re.search(
        r"请|默认|优先|希望|喜欢|记得|习惯|用|尽量|都|别再|改成|避免|不要", body + s[:4]
    ):
        return None
    key = (
        "回答语言"
        if re.fullmatch(
            r"(?:都)?(?:用|使用)?(?:简体中文|中文|英文|英语|繁体中文)(?:来)?(?:回答|回复|作答)?", body
        )
        else body[:50]
    )
    return ("save", key, body)


def supplement(journal, recall, query, before, budget):
    # 预算按 UTF-8 字节保守计费。近期原文、中长期摘要与旁证分别进入提示。
    remaining = budget
    notes = journal.notes()
    from ..memory_text import terms

    keys = set(terms(query))
    notes.sort(key=lambda n: len(keys & set(terms(n["title"] + " " + n["body"]))), reverse=True)
    parts = [recall.summary] if recall.summary else []
    citations = []

    def add(block):
        nonlocal remaining
        size = len(block.encode("utf8")) + 8
        if size > remaining:
            return False
        parts.append(block)
        remaining -= size
        return True

    # 各留部分空间，长期规则不能挤掉用于回答具体问题的来源。
    allowance = max(0, min(4200, remaining // 2))
    for n in notes:
        line = f"主人保存的记忆 #{n['id']} · {n['title']}：{n['body']}"
        size = len(line.encode("utf8")) + 8
        if size <= allowance and add(line):
            allowance -= size
    if remaining >= 96:
        for r in journal.relevant(query, before, recall.history):
            line = f"历史原文 #{r['id']}（{r['time']}，{'用户' if r['kind'] == 'user' else '助手'}）：{r['excerpt']}"
            if add(line):
                citations.append({"id": r["id"], "time": r["time"]})
    return Recall("\n".join(parts), recall.history), citations
