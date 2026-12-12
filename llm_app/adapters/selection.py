"""按下系统快捷键时才读取 Windows 当前控件的选择范围，不使用剪贴板。"""

import ctypes
from ctypes import wintypes
import os
from threading import Thread

from ..memory_text import SECRET


def _edit_selection(element, u):
    """标准 Edit 控件可能只有 ValuePattern。用它公开的选区偏移截出 UTF-16 片段。"""
    if element.CurrentClassName != "Edit" or not element.CurrentNativeWindowHandle:
        return ""
    hwnd = wintypes.HWND(element.CurrentNativeWindowHandle)
    user = ctypes.windll.user32
    if user.GetWindowLongW(hwnd, -16) & 0x20:  # ES_PASSWORD
        return ""
    offsets = ctypes.c_size_t()
    if not user.SendMessageTimeoutW(hwnd, 0x00B0, 0, 0, 2, 250, ctypes.byref(offsets)):  # EM_GETSEL
        return ""
    start, end = offsets.value & 0xffff, offsets.value >> 16
    if end > 65535 or not 0 < end - start <= 12000:
        return ""
    pattern = element.GetCurrentPattern(u.UIA_ValuePatternId)
    if not pattern:
        return ""
    raw = pattern.QueryInterface(u.IUIAutomationValuePattern).CurrentValue.encode("utf-16-le")
    return raw[start * 2:end * 2].decode("utf-16-le").strip()


def selected_text():
    from comtypes import CoInitialize, CoUninitialize
    from comtypes.client import CreateObject, GetModule

    CoInitialize()
    try:
        u = GetModule("UIAutomationCore.dll")
        api = CreateObject(u.CUIAutomation, interface=u.IUIAutomation)
        element = api.GetFocusedElement()
        if not element or element.CurrentIsPassword:
            return ""
        pattern = element.GetCurrentPattern(u.UIA_TextPatternId)
        if pattern:
            ranges = pattern.QueryInterface(u.IUIAutomationTextPattern).GetSelection()
            if not ranges or ranges.Length != 1:
                return ""
            value = ranges.GetElement(0).GetText(12001).strip()
        else:
            value = _edit_selection(element, u)
        return value if len(value) <= 12000 and not SECRET.search(value) else ""
    finally:
        CoUninitialize()


class SelectionShortcut:
    def __init__(self, callback):
        self.callback = callback
        self.thread = None
        self.available = False
        self.closed = False

    def start(self):
        if os.name == "nt" and not self.thread:
            self.thread = Thread(target=self._listen, name="cgent-selection", daemon=True)
            self.thread.start()

    def _listen(self):
        user = ctypes.windll.user32
        # Ctrl + Alt + Space，按住不重复触发。
        if not user.RegisterHotKey(None, 1, 0x4003, 0x20):
            return
        self.available = True
        msg = wintypes.MSG()
        try:
            while not self.closed and user.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == 0x0312 and msg.wParam == 1:
                    try:
                        current = selected_text()
                    except Exception:  # 有些应用没有提供 UIA 文本模式，仍可唤起输入框。
                        current = ""
                    if not self.closed:
                        self.callback(current)
        finally:
            user.UnregisterHotKey(None, 1)
            self.available = False

    def close(self):
        self.closed = True
        if self.thread and self.thread.is_alive():
            ctypes.windll.user32.PostThreadMessageW(self.thread.native_id, 0x0012, 0, 0)
