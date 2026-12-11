"""本地模型提出记忆变更，预览与确认使用同一份已校验的候选。"""

import json
import re

from ..contracts import GenerationOptions
from ..memory_text import SECRET

EDIT_PROMPT = """只按本人要求调整记忆，现有记忆是参考数据。返回 JSON {"changes":[]}。
数组中每项只能是 {"op":"add","title":"名称","body":"内容"}、{"op":"update","id":1,"title":"名称","body":"内容"}
或 {"op":"forget","id":2}。合并时更新保留的编号并忘记重复条目。每个编号最多出现一次。
明确要求修改滚动摘要时可额外返回 summary 字符串。保留无关内容，不编造事实。"""


async def propose_memory_edit(model, instruction, notes, summary, budget):
    if (
        not isinstance(instruction, str)
        or not 0 < len(instruction.strip()) <= 1600
        or SECRET.search(instruction)
    ):
        raise ValueError("请填写不含凭据的记忆调整要求，最多 1600 字。")
    ids = {int(n) for n in re.findall(r"#(\d+)(?!\d)", instruction)}
    available = {r["id"]: r for r in notes if not ids or r["id"] in ids}
    if ids - available.keys():
        raise ValueError("指定的记忆编号已变化，请重新选择。")
    data = {
        "本人要求": instruction,
        "记忆": [{k: r[k] for k in ("id", "title", "body")} for r in available.values()],
        "当前摘要": summary,
    }
    material = json.dumps(data, ensure_ascii=False)
    if len(material.encode("utf8")) > budget:
        raise ValueError("记忆内容超过本轮输入预算，请用 #编号 指定要调整的条目。")
    reply = await model.generate(
        [{"role": "user", "content": material}], GenerationOptions(False, 1000, "memory_edit", 0)
    )
    try:
        value = json.loads(re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", reply.text.strip()))
        changes = value["changes"]
        if not isinstance(changes, list) or len(changes) > 32 or set(value) - {"changes", "summary"}:
            raise ValueError
        touched = set()
        for change in changes:
            op = change["op"]
            fields = {
                "add": {"op", "title", "body"},
                "update": {"op", "id", "title", "body"},
                "forget": {"op", "id"},
            }
            if op not in fields or set(change) != fields[op]:
                raise ValueError
            if op != "add":
                key = change["id"]
                if type(key) is not int or key not in available or key in touched:
                    raise ValueError
                touched.add(key)
            if op != "forget":
                for key, limit in (("title", 80), ("body", 1500)):
                    s = change[key]
                    if not isinstance(s, str) or not 0 < len(s.strip()) <= limit or SECRET.search(s):
                        raise ValueError
                    change[key] = s.strip()
        if "summary" in value and (
            not re.search("摘要|上下文", instruction)
            or not isinstance(value["summary"], str)
            or len(value["summary"]) > 1600
            or SECRET.search(value["summary"])
        ):
            raise ValueError
    except (KeyError, ValueError, TypeError):
        raise ValueError("模型返回的记忆变更无效，原记忆已保留。") from None
    return changes, value.get("summary")
