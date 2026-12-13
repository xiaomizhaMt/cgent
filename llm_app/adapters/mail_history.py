"""通过已认证的 OneBot 连接只读补收。历史消息直接入库，永不进入回复队列。"""

import asyncio
import math
import re
import time
from dataclasses import dataclass
from ..contracts import ChatTarget
from ..mail_materials import attachment_names
from .onebot import parse_message, source_text
from .mail_store import FIRST_REVIEW_SECONDS


def _entry(obj, account, target, *, requested=None):
    """实时查证与后台补收使用同一套身份、会话、消息编号和时间校验。"""
    if (
        not isinstance(obj, dict)
        or str(obj.get("self_id", account)) != str(account)
        or obj.get("message_type", target.kind) != target.kind
    ):
        raise ValueError("历史记录不属于当前账号或会话类型。")
    mid = str(obj.get("message_id", ""))
    stamp = float(obj.get("time", 0))
    if (
        not mid.removeprefix("-").isascii()
        or not mid.removeprefix("-").isdigit()
        or not math.isfinite(stamp)
        or stamp <= 0
        or (requested is not None and mid != requested)
    ):
        raise ValueError("历史消息的编号或时间无效。")
    sender = obj.get("sender") or {}
    if not isinstance(sender, dict):
        raise ValueError("发送者信息无效。")
    uid = int(sender.get("user_id") or obj.get("user_id") or 0)
    peer = target.number
    if uid <= 0 or (
        target.kind == "group" and str(obj.get("group_id", "" if requested else peer)) != str(peer)
    ):
        raise ValueError("无法核实消息所属群。")
    if target.kind == "private" and (
        uid not in (int(account), peer)
        or uid == int(account)
        and str(obj.get("target_id") or obj.get("peer_id") or ("" if requested else peer)) != str(peer)
    ):
        raise ValueError("无法核实消息所属私聊。")
    return stamp, mid, uid, sender, obj


@dataclass
class HistoryPage:
    cursor: str = ""
    oldest_time: float | None = None
    received: int = 0
    rejected: int = 0
    partial: bool = False


@dataclass
class SyncProgress:
    cycle_start: float
    again: bool = False
    complete: bool = False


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

    async def read_conversation(
        self,
        gateway,
        account,
        target,
        name,
        alive,
        *,
        retain=True,
        limit=60,
        before="",
        before_time=None,
        progress=None,
    ):
        """对话中按需读取选定会话及它引用的消息，不推进后台补收游标。"""
        action = "get_group_msg_history" if target.kind == "group" else "get_friend_msg_history"
        field = "group_id" if target.kind == "group" else "user_id"
        progress = progress if progress is not None else HistoryPage()
        if before and not str(before).removeprefix("-").isdigit():
            raise ValueError("QQ 历史分页位置无效。")
        verified = {}

        def accept(obj, *, requested=None):
            if not alive():
                return None
            try:
                stamp, mid, uid, sender, _ = _entry(obj, account, target, requested=requested)
            except (ValueError, TypeError, OverflowError):
                return None
            raw = obj.get("message") or obj.get("raw_message") or ""
            text = source_text(raw)
            if not text.strip() or before_time is not None and stamp > before_time:
                return None
            verified[mid] = (
                str(uid),
                text,
                stamp,
                str(sender.get("card") or sender.get("nickname") or ""),
                raw,
            )
            return mid

        cursor = str(before or "")
        visited = {cursor}
        # SnowLuma 会在同一请求内继续向服务器拉取，互动查询使用小页，保留已返回的结果。
        page_size = min(limit, 8 if cursor else 20)
        for page_no in range(3 if limit > 8 else 1):
            if not alive():
                raise ValueError("QQ 连接或账号已变化。")
            remaining = limit - (len(verified) - int(str(before) in verified))
            if remaining <= 0:
                break
            count = min(page_size, remaining + int(bool(cursor)))
            try:
                page = await gateway.call_action(
                    action,
                    {
                        field: target.number,
                        "message_id": int(cursor or 0),
                        "count": count,
                        "reverse_order": True,
                    },
                )
            except (RuntimeError, ValueError, OSError, TimeoutError):
                if not page_no:
                    raise
                progress.partial = True
                break
            if not isinstance(page, dict) or not isinstance(page.get("messages"), list):
                if not page_no:
                    raise ValueError("QQ 历史响应缺少消息列表。")
                progress.partial = True
                break
            raw = page["messages"]
            progress.received += len(raw)
            ids = [mid for obj in raw if (mid := accept(obj)) is not None]
            progress.rejected += len(raw) - len(ids)
            advanced = [mid for mid in ids if mid not in visited]
            if not advanced:
                break
            oldest = min(advanced, key=lambda mid: verified[mid][2])
            cursor = progress.cursor = oldest
            progress.oldest_time = verified[oldest][2]
            visited.update(ids)
            if len(raw) < count:
                break
        if before:
            verified.pop(str(before), None)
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
                if retain and stamp >= self.db.reset_at:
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
                rows.append(dict(id=rid, remote_id=mid, stamp=stamp, author=author, sender=uid, text=body))
        return rows

    async def sync(self, gateway, account, target, name, alive, *, progress=None):
        key = ("QQ", str(account), target.kind, str(target.number))
        with self.db.db() as db:
            db.execute("BEGIN")
            prev = self.db.cursor(*key, connection=db)
            floor = self.db.review_floor("QQ", account, connection=db)
            checkpoint = self.db.scan_page(key, connection=db)
        now = self.clock()
        if prev:
            baseline = max(prev["baseline"], floor) if floor is not None else prev["baseline"]
        else:
            baseline = floor if floor is not None else now - FIRST_REVIEW_SECONDS
        # OneBot 时间戳通常只有整秒。后一次检查重叠边界秒，靠会话内的消息编号去重。
        lower = math.floor(baseline) if prev and prev["anchor"] else baseline
        anchor = prev["anchor"] if prev else ""
        upper = now if not checkpoint else checkpoint["upper"]
        newest = checkpoint["newest"] if checkpoint else ""
        cursor = checkpoint["cursor"] if checkpoint else 0
        count = 0

        def save(note, done=False, connection=None, *, verified=False):
            if alive():
                page = (upper, newest, cursor) if cursor and not done else None
                self.db.finish_scan(
                    key,
                    name,
                    upper if done else baseline,
                    newest if done else anchor,
                    note,
                    page, connection=connection,
                )
                if progress is not None:
                    progress.complete = verified
                    # 续完旧分页后再补上其上界至今的间隔。停在同一页的失败不循环重试。
                    if page:
                        progress.again = not checkpoint or page != (
                            checkpoint["upper"], checkpoint["newest"], checkpoint["cursor"]
                        )
                    else:
                        progress.again = bool(checkpoint and upper < progress.cycle_start)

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
                entries = [_entry(obj,account,target) for obj in raw]
                entries.sort(key=lambda e: e[0])
                if not entries:
                    save("接口返回空历史，无法确认关闭期间是否有消息")
                    return count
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
                        body = e.source_text if e and e.source_text else source_text(message)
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
                    # 原文和分页位置在同一事务中落盘。只有越过边界时才推进整轮的检查时间。
                    anchor_found = bool(anchor) and any(e[1] == anchor for e in entries)
                    crossed = entries[0][0] < lower
                    nxt = int(entries[0][1])
                    more = False
                    if anchor_found or crossed:
                        note = "已核对至上次记录" if anchor_found else (
                            "已核对至上次时间边界，旧消息编号未返回" if prev else "已核对至初始时间边界"
                        )
                        save(note, True, connection, verified=True)
                    elif len(entries) < self.page or not nxt or nxt == int(cursor):
                        initial = not anchor and bool(newest)
                        note = "已建立首条基线，此前历史完整性未知" if initial else "已读取接口能返回的记录，未找到上次边界"
                        save(note, initial, connection)
                    else:
                        cursor = nxt
                        more = True
                        save("部分完成，重试将继续读取更早记录", connection=connection)
                count += added
                if not more:
                    return count
                await asyncio.sleep(0)
        except (ValueError, TypeError, RuntimeError, OSError, TimeoutError):
            save("历史接口不可用或返回记录无法核对，已保留进度")
        return count
