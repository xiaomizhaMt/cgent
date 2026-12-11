"""核实模型选出的变更依据。是否同一事项、哪一段被改期，由模型判断。"""

import re
from ..agenda import calendar_mentions, deadline_value


def notice_schema(prior_ids=()):
    text = {"type": "string"}
    rest = {
        "type": "object",
        "properties": {"title": text, "quote": text, "at": text, "time_quote": text},
        "required": ["title", "quote", "at", "time_quote"],
        "additionalProperties": False,
    }
    change = {
        "type": "object",
        "properties": {
            "kind": {"enum": ["活动安排", "提交截止"]},
            "at": text,
            "time_quote": text,
            "from_time_quote": text,
            "prior_source": {"enum": sorted(set(prior_ids))} if prior_ids else {"type": "integer"},
            "prior_quote": text,
            "retained": {"type": "array", "items": rest},
        },
        "required": [
            "kind",
            "at",
            "time_quote",
            "from_time_quote",
            "prior_source",
            "prior_quote",
            "retained",
        ],
        "additionalProperties": False,
    }
    return {"anyOf": [{"type": "null"}, change]}


def _time(value, quote, stamp):
    when = deadline_value(value)
    days = {m["date"] for m in calendar_mentions(quote, stamp)} if stamp is not None else set()
    if len(days) == 1:
        when = next(iter(days)) + when[10:]
    elif days and when[:10] not in days:
        raise ValueError("所选日期不在时间引文内")
    if "T" in when and not re.search(r"\d\s*[:：点时]|[一二两三四五六七八九十]\s*[点时]|正午|午夜", quote):
        return when[:10]
    return when


def notice_title(title, latest_text, latest_title, when):
    """新标题中的具体地点、编号不能只来自另一时段的通知。"""
    for candidate in (title, latest_title):
        numbers = re.findall(r"\d+", candidate)
        places = re.findall(r"实验室|教室|会议室|教学楼", candidate)
        if all(n in latest_text or n in when for n in numbers) and all(p in latest_text for p in places):
            return candidate.strip()[:160]
    return latest_text.strip()[:160]


def verified_change(change, new_id, body, originals, *, new_stamp=None, original_stamps=None):
    if change is None:
        return None
    kinds = {
        "活动安排": "appointment",
        "提交截止": "deadline",
        "appointment": "appointment",
        "deadline": "deadline",
    }
    if not isinstance(change, dict) or change["kind"] not in kinds:
        raise ValueError("无效的变更类型")
    prior = change["prior_source"]
    quote, old = change["time_quote"], change["prior_quote"]
    if not all(isinstance(s, str) and 0 < len(s.strip()) <= 550 for s in (quote, old)) or quote not in body:
        raise ValueError("变更引文与原文不符")
    matches = [mid for mid, raw in originals.items() if old in raw]
    if type(prior) is not int or prior not in matches:
        if len(matches) != 1:
            raise ValueError("变更未唯一指向本事项中的原始引文")
        prior = matches[0]
    moved_from = change.get("from_time_quote", "")
    if not isinstance(moved_from, str) or moved_from not in body:
        raise ValueError("被取消时段的引文不在后续通知中")
    if new_stamp is not None and original_stamps and original_stamps.get(prior) is not None:
        old_days = {m["date"] for m in calendar_mentions(old, original_stamps[prior])}
        removed_days = {m["date"] for m in calendar_mentions(moved_from, new_stamp)}
        if old_days and removed_days and not old_days.intersection(removed_days):
            raise ValueError(
                f"原通知所选安排是 {sorted(old_days)}，后续通知指明被移动的是 {sorted(removed_days)}，请重新核对被改的原文片段"
            )
    retained = []
    if not isinstance(change["retained"], list) or len(change["retained"]) > 8:
        raise ValueError("无效的原通知安排")
    for r in change["retained"]:
        q, title, at, tq = (r[k] for k in ("quote", "title", "at", "time_quote"))
        if not all(isinstance(x, str) for x in (q, title, at, tq)) or not (
            0 < len(q.strip()) <= 550 and 0 < len(title.strip()) <= 160
        ):
            raise ValueError("无效的原通知安排")
        if q not in originals[prior] or tq not in q or (at and not tq):
            raise ValueError("原通知中的其他安排缺少对应引文")
        if q.strip() == old.strip():
            raise ValueError("同一段安排不能同时改期和按原时间保留")
        previous_time = _time(at, tq, (original_stamps or {}).get(prior)) if at else ""
        retained.append(dict(title=title.strip(), quote=q, at=previous_time, time_quote=tq))
    return dict(
        kind=kinds[change["kind"]],
        source=new_id,
        at=_time(change["at"], quote, new_stamp),
        time_quote=quote,
        prior_source=prior,
        prior_quote=old,
        retained=retained,
    )
