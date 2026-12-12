"""微信窗口通道。仅使用用户选择的独立聊天窗口所公开的辅助功能控件。"""

import asyncio
from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import hashlib
import re
import time
from comtypes import COMError, CoInitialize, CoUninitialize
from comtypes.client import CreateObject, GetModule
from .windows_desktop import _windows


def chat_title(title):
    return re.sub(r"\s*[-–—]\s*(?:微信|WeChat|Weixin)\s*$", "", title, flags=re.I).strip()


def eligible(window):
    return window.exe.lower() in {"weixin.exe", "wechat.exe"} and chat_title(window.title).casefold() not in {
        "",
        "微信",
        "wechat",
        "weixin",
        "登录",
        "登录微信",
    }


@dataclass(frozen=True)
class Bubble:
    uid: tuple
    text: str
    direction: str = "unknown"
    sent_stamp: float | None = None


def timeline_stamp(label, now):
    match = re.fullmatch(r"\s*(?:(今天|昨天|前天|(?:星期|周)[一二三四五六日天])|(?:(\d{4})[年/.-])?(\d{1,2})[月/.-](\d{1,2})日?)?\s*(\d{1,2})[:：](\d{2})\s*",label)
    if not match:
        return None
    day, year, month, date, hour, minute = match.groups()
    try:
        value = now.replace(hour=int(hour),minute=int(minute),second=0,microsecond=0)
        if month:
            value = value.replace(year=int(year or now.year),month=int(month),day=int(date))
            if not year and value.date()>now.date():
                value = value.replace(year=value.year-1)
        elif day and day.startswith(("星期","周")):
            weekday = "一二三四五六日".index(day[-1].replace("天","日"))
            value -= timedelta(days=(value.weekday()-weekday)%7)
        elif day in ("昨天","前天"):
            value -= timedelta(days=1 if day=="昨天" else 2)
        return value.timestamp() if value <= now + timedelta(minutes=1) else None
    except (ValueError,OverflowError):
        return None


def bubble_direction(row_bounds, avatar_x, chat_width):
    """只认明确靠左/右的头像控件。整行或文字的宽度不能代表消息方向。"""
    if len(avatar_x) != 1:
        return "unknown"
    left, right = row_bounds
    width = right - left
    if width <= 0 or chat_width <= 0 or width < chat_width * 0.65:
        return "unknown"
    fraction = (avatar_x[0] - left) / width
    return "incoming" if 0 <= fraction <= 0.23 else "outgoing" if 0.77 <= fraction <= 1 else "unknown"


def _bubble_key(window, target, row):
    raw = f"{window.pid}:{window.hwnd}:{target}:{row.uid}:{row.text}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _inspect(window, target, send=None, *, history=False, since=None, anchor=""):
    live = next(
        (w for w in _windows() if w.hwnd == window.hwnd and w.pid == window.pid and eligible(w)), None
    )
    if not live or chat_title(live.title) != target:
        raise ValueError("微信目标已关闭或窗口标题已变化，请重新选择独立聊天窗口。")
    CoInitialize()
    try:
        u = GetModule("UIAutomationCore.dll")
        api = CreateObject(u.CUIAutomation, interface=u.IUIAutomation)
        root = api.ElementFromHandle(live.hwnd)

        def items(el, kind):
            array = el.FindAll(
                u.TreeScope_Descendants, api.CreatePropertyCondition(u.UIA_ControlTypePropertyId, kind)
            )
            return [array.GetElement(i) for i in range(max(0, array.Length - 200), array.Length)]

        if send is None:
            lists = [
                el
                for el in items(root, u.UIA_ListControlTypeId)
                if (el.CurrentName or "").strip().casefold()
                in {"消息", "消息列表", "聊天消息", "聊天记录", "messages", "message list", "chat history"}
            ]
            if len(lists) != 1:
                raise ValueError("微信未向辅助功能公开唯一的消息列表。请打开独立聊天窗口；当前不能验证读取。")
            listing = lists[0]

            def capture():
                result = []
                outer = listing.CurrentBoundingRectangle
                labels = []
                if history:
                    for node in items(listing, u.UIA_TextControlTypeId):
                        if re.search("time|timestamp", (node.CurrentClassName or "")+" "+(node.CurrentAutomationId or ""), re.I):
                            stamp = timeline_stamp(node.CurrentName or "",datetime.now())
                            if stamp is not None:
                                labels.append((node.CurrentBoundingRectangle.top,stamp))
                    labels.sort()
                for el in items(listing, u.UIA_ListItemControlTypeId)[-160:]:
                    bubble = read_bubble(el, outer)
                    if bubble:
                        position = el.CurrentBoundingRectangle.top
                        stamp = next((v for y,v in reversed(labels) if y<=position),None)
                        if stamp is not None:
                            bubble = replace(bubble,sent_stamp=stamp)
                        result.append(bubble)
                return result

            def read_bubble(el, outer):
                text = el.CurrentName or ""
                if not text or text.strip().casefold() in {"文件", "[文件]", "file", "[file]"}:
                    lines = [x.CurrentName.strip() for x in items(el, u.UIA_TextControlTypeId) if x.CurrentName]
                    if text:
                        lines = ["[文件]", *(v for v in lines if v.casefold() not in {"文件", "[文件]", "file", "[file]"})]
                    text = ("\n" if text else " ").join(lines)
                if text.strip():
                    avatars = []
                    for tag in (u.UIA_ButtonControlTypeId, u.UIA_ImageControlTypeId):
                        for node in items(el, tag):
                            name = (node.CurrentName or "").strip()
                            rid = (node.CurrentAutomationId or "").lower()
                            if name.endswith("头像") or name.casefold().endswith("avatar") or "avatar" in rid:
                                rect = node.CurrentBoundingRectangle
                                if rect.right > rect.left:
                                    avatars.append((rect.left + rect.right) // 2)
                    row = el.CurrentBoundingRectangle
                    return Bubble(
                        tuple(el.GetRuntimeId()),
                        text.strip(),
                        bubble_direction(
                            (row.left, row.right), sorted(set(avatars)), outer.right - outer.left
                        ),
                    )

            first = capture()
            if not history:
                return first
            # 只滚动该聊天公开的消息列表，最后恢复阅读位置。不读取微信的私有数据库。
            try:
                scroll = listing.GetCurrentPattern(u.UIA_ScrollPatternId).QueryInterface(
                    u.IUIAutomationScrollPattern
                )
                initial = scroll.CurrentVerticalScrollPercent
            except (COMError, AttributeError, ValueError):
                return first
            if initial < 0:
                return first
            rows = []
            known = set()
            try:
                scroll.SetScrollPercent(-1, 100.0)
                time.sleep(0.15)
                for index in range(80):
                    part = capture()
                    addition = [b for b in part if (b.uid, b.text) not in known]
                    rows = addition + rows
                    known.update((b.uid, b.text) for b in part)
                    reached = any((anchor and _bubble_key(window,target,b)==anchor) or
                                  (since is not None and b.sent_stamp is not None and b.sent_stamp<since) for b in part)
                    if reached or not addition or scroll.CurrentVerticalScrollPercent <= 0:
                        break
                    if index >= 11 and not anchor and not any(b.sent_stamp is not None for b in rows):
                        break
                    scroll.Scroll(2, 0)  # NoAmount, LargeDecrement
                    time.sleep(0.12)
            except (COMError, AttributeError):
                pass
            finally:
                try:
                    scroll.SetScrollPercent(-1, initial)
                except COMError:
                    pass
            return rows or first
        inputs = [
            el
            for el in items(root, u.UIA_EditControlTypeId)
            if el.CurrentIsEnabled
            and not el.CurrentIsOffscreen
            and not el.CurrentIsPassword
            and (el.CurrentName or "").strip().casefold() not in {"搜索", "search"}
        ]
        buttons = [
            el
            for el in items(root, u.UIA_ButtonControlTypeId)
            if el.CurrentIsEnabled
            and not el.CurrentIsOffscreen
            and re.fullmatch(
                r"(?:发送|send)(?:\s*[\(（]s[\)）])?", (el.CurrentName or "").strip(), flags=re.I
            )
        ]
        if len(inputs) != 1 or len(buttons) != 1:
            raise ValueError("微信未提供唯一的输入框和发送按钮，未发送。")
        setter = inputs[0].GetCurrentPattern(u.UIA_ValuePatternId).QueryInterface(u.IUIAutomationValuePattern)
        invoke = (
            buttons[0].GetCurrentPattern(u.UIA_InvokePatternId).QueryInterface(u.IUIAutomationInvokePattern)
        )
        if setter.CurrentIsReadOnly or setter.CurrentValue:
            raise ValueError("微信输入框只读或已有草稿，未发送。")
        setter.SetValue(send)
        if setter.CurrentValue != send or not any(
            w.hwnd == live.hwnd and w.pid == live.pid and chat_title(w.title) == target for w in _windows()
        ):
            raise ValueError("微信目标或草稿已变化，未点击发送。")
        invoke.Invoke()
        return "已点击微信发送按钮，客户端未提供送达回执。"
    except (COMError, AttributeError) as exc:
        raise ValueError("当前微信控件不支持这个操作。请在客户端确认草稿和发送状态，不会自动重试。") from exc
    finally:
        CoUninitialize()


class WeChatDesktop:
    def __init__(self):
        self.window = None
        self.target = ""
        self.seen = set()
        self._recent = deque(maxlen=1024)
        self._sent = deque(maxlen=64)
        self.generation = 0
        self._tail = None
        self._serial = asyncio.Lock()

    async def windows(self):
        return [w for w in await asyncio.to_thread(_windows) if eligible(w)]

    async def bind(self, window):
        async with self._serial:
            target = chat_title(window.title)
            if not eligible(window):
                raise ValueError("请选择微信中的独立聊天窗口。")
            snapshot = await asyncio.to_thread(_inspect, window, target)
            snapshot = [r if isinstance(r, Bubble) else Bubble(*r) for r in snapshot]
            self.window, self.target = window, target
            self.generation += 1
            self._recent.clear()
            self._sent.clear()
            self._recent.extend(self.key(r) for r in snapshot)
            self.seen = set(self._recent)
            self._tail = self._recent[-1] if self._recent else ""
            return [r.text for r in snapshot[-8:]]

    def key(self, row):
        # HWND/PID 命名空间只标识当前客户端会话，不读取微信内部数据库。
        return _bubble_key(self.window,self.target,row)

    async def history(self, *, since=None, anchor=""):
        async with self._serial:
            if not self.window:
                return []
            snapshot = await asyncio.to_thread(_inspect, self.window, self.target, history=True,since=since,anchor=anchor)
            rows = [r if isinstance(r, Bubble) else Bubble(*r) for r in snapshot]
            self.history_times = {}
            result = []
            for row in rows:
                key = self.key(row)
                if row.sent_stamp is not None:
                    self.history_times[key] = row.sent_stamp
                result.append((key, row.text, row.direction))
            return result

    async def poll_rows(self):
        async with self._serial:
            if self.window is None:
                return []
            snapshot = await asyncio.to_thread(_inspect, self.window, self.target)
            rows = [r if isinstance(r, Bubble) else Bubble(*r) for r in snapshot]
            after_tail = self._tail == ""
            last = self._tail
            result = []
            for row in rows:
                last = key = self.key(row)
                fresh = after_tail
                if key == self._tail:
                    after_tail = True
                if key in self.seen:
                    continue
                self.seen.add(key)
                self._recent.append(key)
                direction = row.direction
                if row.text in self._sent:
                    direction = "outgoing"
                    self._sent.remove(row.text)
                result.append((key, row.text, direction, fresh))
            self._tail = last
            if result:
                self.seen = set(self._recent)
            return result

    async def new_rows(self):
        return [(k, t, d) for k, t, d, _ in await self.poll_rows()]

    async def new_messages(self):
        return [text for _, text, _ in await self.new_rows()]

    async def send(self, target, text):
        async with self._serial:
            if self.window is None or target != self.target or not text.strip() or len(text) > 6000:
                raise ValueError("请核对已绑定的微信会话和消息正文。")
            receipt = await asyncio.to_thread(_inspect, self.window, target, text)
            self._sent.append(text.strip())
            return receipt

    async def send_file(self, target, path):
        """仅通过该窗口所属的文件对话框选择文件，无法识别控件时停止。"""
        async with self._serial:
            if not self.window or target != self.target:
                raise ValueError("微信目标会话已变化。")
            return await asyncio.to_thread(_send_file, self.window, target, path)


def _send_file(window, target, path):
    import ctypes
    from ctypes import wintypes

    user = ctypes.windll.user32
    user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user.GetAncestor.restype = wintypes.HWND

    def live():
        return any(
            w.pid == window.pid and w.hwnd == window.hwnd and eligible(w) and chat_title(w.title) == target
            for w in _windows()
        )

    def owned(w):
        return w.pid == window.pid and user.GetAncestor(w.hwnd, 3) == window.hwnd and w.hwnd != window.hwnd

    if not live():
        raise ValueError("微信目标已关闭。")
    CoInitialize()
    try:
        u = GetModule("UIAutomationCore.dll")
        api = CreateObject(u.CUIAutomation, interface=u.IUIAutomation)

        def controls(root, kind):
            els = root.FindAll(
                u.TreeScope_Descendants, api.CreatePropertyCondition(u.UIA_ControlTypePropertyId, kind)
            )
            return [
                els.GetElement(i)
                for i in range(els.Length)
                if els.GetElement(i).CurrentIsEnabled and not els.GetElement(i).CurrentIsOffscreen
            ]

        def button(root, names):
            buttons = [
                b
                for b in controls(root, u.UIA_ButtonControlTypeId)
                if (b.CurrentName or "").strip().casefold() in names
            ]
            if len(buttons) != 1:
                raise ValueError("微信未公开唯一的文件发送控件。请在客户端核对，本次不重试。")
            return (
                buttons[0]
                .GetCurrentPattern(u.UIA_InvokePatternId)
                .QueryInterface(u.IUIAutomationInvokePattern)
            )

        root = api.ElementFromHandle(window.hwnd)
        before = {w.hwnd for w in _windows() if owned(w)}
        if before:
            raise ValueError("微信已有对话框，请先处理，以免使用错误窗口。")
        button(root, {"发送文件", "文件", "send file", "send files"}).Invoke()
        dialog = None
        for _ in range(25):
            options = [
                w
                for w in _windows()
                if owned(w) and w.title.strip().casefold() in {"打开", "选择文件", "open", "选择要发送的文件"}
            ]
            if len(options) == 1:
                dialog = options[0]
                break
            time.sleep(0.12)
        if not dialog or not live():
            raise ValueError("未确认微信专属文件选择框，未提交附件。")
        win = api.ElementFromHandle(dialog.hwnd)
        edits = [
            e
            for e in controls(win, u.UIA_EditControlTypeId)
            if e.CurrentAutomationId == "1148"
            or (e.CurrentName or "").strip().lower().startswith(("文件名", "file name"))
        ]
        if len(edits) != 1:
            raise ValueError("微信文件框不能安全填写，未提交附件。")
        v = edits[0].GetCurrentPattern(u.UIA_ValuePatternId).QueryInterface(u.IUIAutomationValuePattern)
        v.SetValue(str(path))
        if v.CurrentValue != str(path) or not live() or not owned(dialog):
            raise ValueError("微信文件路径或目标已变化，未提交附件。")
        button(win, {"打开", "打开(o)", "open", "open(o)"}).Invoke()
        return "已将核对的附件提交给微信。若客户端弹出二次确认，请在微信核对。未取得送达回执。"
    except (COMError, AttributeError) as exc:
        raise ValueError("微信不支持此文件控件，请在该会话中核对结果；不会自动重复发送。") from exc
    finally:
        CoUninitialize()
