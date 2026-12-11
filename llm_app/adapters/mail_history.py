"""通过已认证的 OneBot 连接只读补收。历史消息直接入库，永不进入回复队列。"""

import asyncio
import math
import re
import time
from ..contracts import ChatTarget
from ..mail_materials import attachment_names
from .onebot import parse_message, source_text
from .mail_store import FIRST_REVIEW_SECONDS


class QQHistory:
    def __init__(self, db, *, page=40, pages=12, clock=time.time):
        self.db, self.page, self.pages, self.clock = db, page, pages, clock

    async def targets(self, gateway, policy):
        targets = []
        issues = []
        for kind, allowed, action, field in (
            ("private", policy.private_ids, "get_friend_list", "user_id"),
            ("group", policy.group_ids, "get_group_list", "group_id"),
        ):
            names = {}
            try:
                data = await gateway.call_action(action)
                if not isinstance(data, list):
                    raise ValueError()
                for obj in data:
                    if not isinstance(obj, dict):
                        continue
                    try:
                        n = ChatTarget(kind, obj.get(field)).number
                    except (TypeError, ValueError):
                        continue
                    names[n] = str(obj.get("remark") or obj.get("group_name") or obj.get("nickname") or "")
            except (ValueError, RuntimeError, OSError, TimeoutError):
                if not allowed:
                    issues.append(("好友" if kind == "private" else "群") + "列表读取失败，范围未确认")
            ids = allowed or names.keys()
            targets.extend((ChatTarget(kind, n), names.get(n, "")) for n in sorted(ids))
        return targets, issues

    async def read_conversation(self, gateway, account, target, name, alive, *, retain=True, limit=60):
        """对话中按需读取选定会话及它引用的消息，不推进后台补收游标。"""
        action = "get_group_msg_history" if target.kind == "group" else "get_friend_msg_history"
        field = "group_id" if target.kind == "group" else "user_id"
        page = await gateway.call_action(
            action, {field: target.number, "message_id": 0, "count": limit, "reverse_order": True}
        )
        if not isinstance(page, dict) or not isinstance(page.get("messages"), list):
            raise ValueError("QQ 未返回可核对的会话历史。")
        verified = {}

        def accept(obj, *, requested=None):
            if not alive() or not isinstance(obj, dict):
                return
            if (
                str(obj.get("self_id", account)) != str(account)
                or obj.get("message_type", target.kind) != target.kind
            ):
                return
            sender = obj.get("sender") or {}
            if not isinstance(sender, dict):
                return
            uid = str(sender.get("user_id") or obj.get("user_id") or "")
            peer = str(target.number)
            if target.kind == "group" and str(obj.get("group_id", "" if requested else peer)) != peer:
                return
            if target.kind == "private" and (
                uid not in {str(account), peer}
                or uid == str(account)
                and str(obj.get("target_id") or obj.get("peer_id") or ("" if requested else peer)) != peer
            ):
                return
            mid = str(obj.get("message_id", ""))
            if not uid.isdigit() or not mid.removeprefix("-").isdigit() or (requested and mid != requested):
                return
            raw = obj.get("message") or obj.get("raw_message") or ""
            text = source_text(raw)
            stamp = obj.get("time")
            if not text.strip() or type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp <= 0:
                return
            verified[mid] = (uid, text, stamp, str(sender.get("card") or sender.get("nickname") or ""), raw)

        for obj in page["messages"]:
            accept(obj)
        # 明确指定会话的查证可继续向前翻页；仅浏览近况时只取一页。
        previous_cursor = None
        for _ in range(2 if limit > 8 else 0):
            if len(page["messages"]) < limit or not verified or not alive():
                break
            oldest = min(verified, key=lambda mid: verified[mid][2])
            if oldest == previous_cursor:
                break
            previous_cursor = oldest
            try:
                page = await gateway.call_action(
                    action,
                    {field: target.number, "message_id": int(oldest), "count": limit, "reverse_order": True},
                )
            except (RuntimeError, ValueError, OSError, TimeoutError):
                break
            if not isinstance(page, dict) or not isinstance(page.get("messages"), list):
                break
            for obj in page["messages"]:
                accept(obj)
        refs = dict.fromkeys(
            ref
            for _, body, _, _, _ in verified.values()
            for ref in re.findall(r"(?:\[引用消息\s+|\[CQ:reply,id=)(-?\d+)", body)
            if ref not in verified
        )
        for mid in list(refs)[: 4 if limit > 8 else 0]:
            if not alive():
                break
            try:
                accept(await gateway.call_action("get_msg", {"message_id": int(mid)}), requested=mid)
            except (RuntimeError, ValueError, OSError, TimeoutError):
                continue
        if not alive():
            raise ValueError("QQ 连接或账号已变化。")
        rows = []
        with self.db.db() as db:
            for mid, (uid, body, stamp, author, raw) in verified.items():
                rid = -(len(rows) + 1)
                if retain:
                    key = ("QQ", str(account), target.kind, str(target.number))
                    self.db.append(
                        *key,
                        name,
                        uid,
                        mid,
                        body,
                        stamp,
                        "outgoing" if uid == str(account) else "incoming",
                        target.kind == "private" or bool(re.search(r"@" + str(account) + r"(?!\d)", body)),
                        origin="history",
                        author=author,
                        file_names=attachment_names(raw),
                        connection=db,
                    )
                    rid = db.execute(
                        "SELECT id FROM mail WHERE (channel,account,kind,target,remote_id)=(?,?,?,?,?)",
                        (*key, mid),
                    ).fetchone()[0]
                rows.append(dict(id=rid, remote_id=mid, stamp=stamp, text=body))
        return rows

    async def sync(self, gateway, account, target, name, alive):
        key = ("QQ", str(account), target.kind, str(target.number))
        prev = self.db.cursor(*key)
        now = self.clock()
        if prev:
            baseline = prev["baseline"]
        else:
            floor = self.db.review_floor("QQ", account)
            baseline = floor if floor is not None else now - FIRST_REVIEW_SECONDS
        # OneBot 时间戳通常只有整秒。后一次检查重叠边界秒，靠会话内的消息编号去重。
        lower = math.floor(baseline) if prev and prev["anchor"] else baseline
        anchor = prev["anchor"] if prev else ""
        checkpoint = self.db.scan_page(key)
        upper = now if not checkpoint else checkpoint["upper"]
        newest = checkpoint["newest"] if checkpoint else ""
        cursor = checkpoint["cursor"] if checkpoint else 0
        count = 0
        note = "尚未确认历史范围"
        finished = False

        def save(note, done=False):
            if alive():
                self.db.finish_scan(
                    key,
                    name,
                    upper if done else baseline,
                    newest if done else anchor,
                    note,
                    None if done else (upper, newest, cursor) if cursor else None,
                )

        action = "get_group_msg_history" if target.kind == "group" else "get_friend_msg_history"
        idfield = "group_id" if target.kind == "group" else "user_id"
        try:
            for _ in range(self.pages):
                if not alive():
                    return 0
                data = await gateway.call_action(
                    action,
                    {
                        idfield: target.number,
                        "message_id": int(cursor),
                        "count": self.page,
                        "reverse_order": True,
                    },
                )
                if not alive():
                    return 0
                raw = data.get("messages") if isinstance(data, dict) else None
                if not isinstance(raw, list):
                    raise ValueError()
                entries = []
                for obj in raw:
                    if not isinstance(obj, dict):
                        raise ValueError()
                    mid = obj.get("message_id")
                    ts = float(obj.get("time", 0))
                    if (
                        isinstance(mid, bool)
                        or not str(mid).lstrip("-").isdigit()
                        or not math.isfinite(ts)
                        or ts <= 0
                    ):
                        raise ValueError()
                    if obj.get("self_id") is not None and str(obj["self_id"]) != str(account):
                        raise ValueError()
                    if obj.get("message_type", target.kind) != target.kind:
                        raise ValueError()
                    sender = obj.get("sender") if isinstance(obj.get("sender"), dict) else {}
                    uid = int(sender.get("user_id") or obj.get("user_id") or 0)
                    if uid <= 0 or (
                        target.kind == "group"
                        and str(obj.get("group_id", target.number)) != str(target.number)
                    ):
                        raise ValueError()
                    if target.kind == "private" and (
                        uid not in (int(account), target.number)
                        or (
                            uid == int(account)
                            and obj.get("target_id")
                            and str(obj["target_id"]) != str(target.number)
                        )
                    ):
                        raise ValueError()
                    entries.append((ts, str(mid), uid, sender, obj))
                entries.sort(key=lambda e: e[0])
                if not entries:
                    note = "接口返回空历史，无法确认关闭期间是否有消息"
                    break
                # 首次获取时记下可核实的最新一条，直到翻到上次边界才推进游标。
                if not newest:
                    newest = next((m for ts, m, *_ in reversed(entries) if ts <= upper), "")
                added = 0
                with self.db.db() as connection:
                    for ts, mid, uid, sender, obj in entries:
                        if not lower <= ts <= upper:
                            continue
                        event = {
                            **obj, "self_id": account, "message_type": target.kind,
                            "post_type": "message_sent" if uid == int(account) else "message",
                            "user_id": uid, idfield: target.number, "target_id": target.number,
                        }
                        e = parse_message(event, int(account))
                        message = obj.get("message") or obj.get("raw_message", "")
                        body = source_text(message)
                        if body:
                            rid = self.db.append(
                                *key, name, uid, mid, body, ts,
                                "outgoing" if uid == int(account) else "incoming",
                                target.kind == "private" or bool(e and e.mentioned_self),
                                origin="history", author=str(sender.get("card") or sender.get("nickname") or ""),
                                file_names=e.file_names if e is not None else attachment_names(message),
                                connection=connection,
                            )
                            added += rid is not None
                count += added
                if (anchor and any(e[1] == anchor for e in entries)) or entries[0][0] < lower:
                    finished = True
                    note = (
                        "已核对至上次记录"
                        if anchor and any(e[1] == anchor for e in entries)
                        else "已核对至上次时间边界，旧消息编号未返回"
                        if prev
                        else "已核对至初始时间边界"
                    )
                    break
                nxt = int(entries[0][1])
                if len(entries) < self.page or not nxt or nxt == int(cursor):
                    note = "已读取接口能返回的记录，未找到上次边界"
                    break
                cursor = nxt
                note = "部分完成，重试将继续读取更早记录"
                save(note)
                await asyncio.sleep(0)
        except (ValueError, TypeError, RuntimeError, OSError, TimeoutError):
            note = "历史接口不可用或返回记录无法核对，已保留进度"
        # 第一轮没有历史锚点但已有少量记录：明确早段未知，下次可从本次最新记录衔接。
        if not anchor and newest and note == "已读取接口能返回的记录，未找到上次边界":
            note = "已建立首条基线，此前历史完整性未知"
            finished = True
        save(note, finished)
        return count
