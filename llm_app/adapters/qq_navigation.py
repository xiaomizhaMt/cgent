"""用 Windows QQ 主窗口的辅助功能控件定位会话。"""

import ctypes
from ctypes import wintypes
import re
import sys
import time

from ..contracts import qq_number
from .windows_desktop import _windows


async def roster_names(gateway, row):
    """只允许用当前账号通讯录中唯一对应目标号码的名称直接点最近会话。"""
    records = []
    for kind, action, number, labels in (
        ("private", "get_friend_list", "user_id", ("remark", "nickname")),
        ("group", "get_group_list", "group_id", ("group_name",)),
    ):
        entries = await gateway.call_action(action)
        if not isinstance(entries, list):
            return []
        for r in entries:
            if not isinstance(r, dict):
                continue
            records.append(
                (
                    kind,
                    str(r.get(number, "")),
                    {r[k].strip() for k in labels if isinstance(r.get(k), str) and r[k].strip()},
                )
            )
    target = (row["kind"], str(row["target"]))
    names = {n for kind, num, ns in records if (kind, num) == target for n in ns}
    return sorted(n for n in names if all((kind, num) == target or n not in ns for kind, num, ns in records))


class _QQWindow:
    def __init__(self, api, u, win):
        self.api, self.u = api, u
        self.root = api.ElementFromHandle(win.hwnd)

    def nodes(self, scope, kind):
        arr = scope.FindAll(
            self.u.TreeScope_Descendants,
            self.api.CreatePropertyCondition(self.u.UIA_ControlTypePropertyId, kind),
        )
        return [arr.GetElement(i) for i in range(arr.Length)]

    def text(self, el):
        return [
            (x.CurrentName or "").strip()
            for x in self.nodes(el, self.u.UIA_TextControlTypeId)
            if not x.CurrentIsOffscreen
        ]

    def invoke(self, el):
        el.GetCurrentPattern(self.u.UIA_InvokePatternId).QueryInterface(
            self.u.IUIAutomationInvokePattern
        ).Invoke()

    def headers(self):
        # QQ 标题本身可以是按钮。消息气泡里的昵称不能用来确认会话。
        arr = self.root.FindAll(
            self.u.TreeScope_Descendants,
            self.api.CreatePropertyCondition(self.u.UIA_ClassNamePropertyId, "chat-header__contact-name"),
        )
        labels = set()
        for i in range(arr.Length):
            el = arr.GetElement(i)
            if not el.CurrentIsOffscreen:
                labels.update([el.CurrentName.strip(), *self.text(el)])
        return labels - {""}

    def recent(self, names):
        hits = []
        for el in self.nodes(self.root, self.u.UIA_GroupControlTypeId):
            if el.CurrentIsOffscreen or "recent-contact-item" not in el.CurrentClassName.split():
                continue
            labels = self.text(el)
            if labels and labels[0] in names:
                hits.append((el, labels[0]))
        return hits

    def search(self, number, kind, saved_name):
        walker = self.api.ControlViewWalker

        def search_box():
            fields = [
                el
                for el in self.nodes(self.root, self.u.UIA_EditControlTypeId)
                if not el.CurrentIsOffscreen
                and not el.CurrentIsPassword
                and "main-search__search-input" in walker.GetParentElement(el).CurrentClassName.split()
            ]
            if len(fields) != 1:
                raise ValueError("未找到 QQ 主窗口的搜索框，请打开消息页后重试。")
            field = fields[0]
            return field, field.GetCurrentPattern(self.u.UIA_ValuePatternId).QueryInterface(
                self.u.IUIAutomationValuePattern
            )

        field, value = search_box()
        if value.CurrentValue not in ("", number):
            raise ValueError("QQ 搜索框已有内容，请完成当前搜索后再打开会话。")
        self.invoke(walker.GetParentElement(field))
        time.sleep(0.25)
        field, value = search_box()
        if value.CurrentValue not in ("", number):
            raise ValueError("QQ 正在进行其他搜索，请稍后重试。")
        field.SetFocus()
        value.SetValue(number)
        match_number = re.compile(r"(?<![0-9])" + number + r"(?![0-9])")
        category = {"private": {"联系人", "好友"}, "group": {"群聊", "群"}}[kind]
        condition = self.api.CreateOrCondition(
            self.api.CreatePropertyCondition(self.u.UIA_ControlTypePropertyId, self.u.UIA_TextControlTypeId),
            self.api.CreatePropertyCondition(
                self.u.UIA_ControlTypePropertyId, self.u.UIA_ListItemControlTypeId
            ),
        )
        stop = time.monotonic() + 4
        appeared = False
        while time.monotonic() < stop:
            current = value.CurrentValue
            if not current and not appeared:
                time.sleep(0.08)
                field, value = search_box()
                continue
            if current != number:
                raise ValueError("QQ 搜索内容已变化，已停止定位。")
            appeared = True
            arr = self.root.FindAll(self.u.TreeScope_Descendants, condition)
            section, hits = "", []
            for i in range(arr.Length):
                el = arr.GetElement(i)
                if el.CurrentIsOffscreen:
                    continue
                label = el.CurrentName.strip()
                if el.CurrentControlType == self.u.UIA_TextControlTypeId and label in {
                    "联系人",
                    "好友",
                    "群聊",
                    "群",
                    "聊天记录",
                    "消息记录",
                    "文件",
                    "群成员",
                    "网络搜索",
                    "更多",
                }:
                    section = label
                elif section in category and "search-result-item" in el.CurrentClassName.split():
                    if (
                        match_number.search(label)
                        and "群成员" not in label
                        and "global" not in el.CurrentClassName.split()
                    ):
                        # QQ 群搜索还会列出“包含这个 QQ 号的群”。只认结果本身的号码。
                        own_number = re.search(
                            r"[（(]\s*"
                            + number
                            + r"\s*[)）]|(?:QQ号|群号|账号)\s*[:：]?\s*"
                            + number
                            + r"(?!\d)",
                            label,
                            re.I,
                        )
                        if label.strip() == number or own_number:
                            hits.append((el, label))
            if len(hits) == 1:
                self.invoke(hits[0][0])
                result_name = re.split(r"[（(]|(?:QQ号|群号|账号)\s*[:：]", hits[0][1], maxsplit=1)[0].strip()
                return {s for s in (saved_name, number, result_name) if s}
            if len(hits) > 1:
                break
            time.sleep(0.16)
        raise ValueError("QQ 已搜索号码 " + number + "，未核实唯一的会话结果。可在 QQ 搜索结果中选择。")


def open_conversation(row):
    if row["channel"] != "QQ" or row["kind"] not in {"private", "group"}:
        raise ValueError("这条原文没有对应的 QQ 会话。")
    number = str(qq_number(row["target"]))
    if sys.platform != "win32":
        raise ValueError("打开会话需要 Windows QQ。")
    from comtypes import COMError, CoInitialize, CoUninitialize
    from comtypes.client import CreateObject, GetModule

    CoInitialize()
    try:
        u = GetModule("UIAutomationCore.dll")
        api = CreateObject(u.CUIAutomation, interface=u.IUIAutomation)
        windows = []
        for w in _windows(include_hidden=True):
            if w.exe.casefold() != "qq.exe" or w.title != "QQ":
                continue
            root = api.ElementFromHandle(w.hwnd)
            if root.FindFirst(
                u.TreeScope_Descendants,
                api.CreatePropertyCondition(u.UIA_ClassNamePropertyId, "q-search main-search__search-input"),
            ):
                windows.append(w)
        if len(windows) != 1:
            raise ValueError(
                "请打开来源账号的 QQ 消息页。"
                if not windows
                else "有多个 QQ 账号窗口，请在来源账号中搜索 " + number
            )
        win = windows[0]
        user = ctypes.windll.user32
        hwnd = wintypes.HWND(win.hwnd)
        if user.IsIconic(hwnd) or not user.IsWindowVisible(hwnd):
            user.ShowWindowAsync(hwnd, 9)
        foreground = bool(user.SetForegroundWindow(hwnd))
        window = _QQWindow(api, u, win)
        if not window.root.CurrentIsEnabled:
            raise ValueError("QQ 主窗口正被对话框占用，请先关闭 QQ 中的提示。")
        names = set(row.get("verified_names", ()))
        recent = window.recent(names) if names else []
        if len(recent) == 1:
            item, label = recent[0]
            if label not in window.headers():
                window.invoke(item)
            expected = {label}
        else:
            expected = window.search(number, row["kind"], row.get("name", ""))
        for _ in range(20):
            headers = window.headers()
            if headers & expected:
                return "已定位 QQ 会话，可按原文时间查看消息。" + (
                    "" if foreground else " 若窗口在后台，请点击任务栏 QQ。"
                )
            time.sleep(0.12)
        raise ValueError("已选择 QQ 搜索结果，客户端尚未显示可核对的会话标题。")
    except (COMError, OSError, AttributeError) as exc:
        raise ValueError("无法操作 QQ 当前界面，请关闭弹窗并返回消息页后重试。") from exc
    finally:
        CoUninitialize()
