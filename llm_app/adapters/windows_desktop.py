"""在本机选定的窗口中使用 Windows UI Automation。句柄和控件标识不交给模型。"""

import asyncio
import ctypes
from ctypes import wintypes
from ctypes import POINTER
from dataclasses import dataclass
from pathlib import PureWindowsPath
import os


@dataclass(frozen=True)
class Window:
    hwnd: int
    pid: int
    title: str
    exe: str

    @property
    def label(self):
        return f"{self.exe} · {self.title[:100]}  ({self.pid}/{self.hwnd:X})"


@dataclass(frozen=True)
class Control:
    window: Window
    runtime_id: tuple
    name: str
    kind: str

    @property
    def label(self):
        return ("按钮" if self.kind == "button" else "输入框") + " · " + (self.name[:80] or "无名称")


def _windows(*, include_hidden=False):
    import sys

    if sys.platform != "win32":
        raise RuntimeError("读取桌面窗口需要 Windows。")
    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def proto(lib, name, args, result):
        fn = getattr(lib, name)
        fn.argtypes, fn.restype = args, result
        return fn

    enum = proto(user, "EnumWindows", [callback, wintypes.LPARAM], wintypes.BOOL)
    visible = proto(user, "IsWindowVisible", [wintypes.HWND], wintypes.BOOL)
    title = proto(user, "GetWindowTextW", [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int)
    owner = proto(user, "GetWindowThreadProcessId", [wintypes.HWND, POINTER(wintypes.DWORD)], wintypes.DWORD)
    open_proc = proto(kernel, "OpenProcess", [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE)
    image = proto(
        kernel,
        "QueryFullProcessImageNameW",
        [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, POINTER(wintypes.DWORD)],
        wintypes.BOOL,
    )
    close = proto(kernel, "CloseHandle", [wintypes.HANDLE], wintypes.BOOL)
    found = []

    @callback
    def collect(hwnd, _):
        if include_hidden or visible(hwnd):
            label = ctypes.create_unicode_buffer(600)
            pid = wintypes.DWORD()
            owner(hwnd, ctypes.byref(pid))
            if title(hwnd, label, len(label)) and pid.value != os.getpid():
                proc = open_proc(0x1000, False, pid.value)
                if proc:
                    try:
                        buf = ctypes.create_unicode_buffer(32768)
                        size = wintypes.DWORD(len(buf))
                        if image(proc, 0, buf, ctypes.byref(size)):
                            found.append(
                                Window(hwnd, pid.value, label.value, PureWindowsPath(buf.value).name)
                            )
                    finally:
                        close(proc)
        return True

    if not enum(collect, 0):
        raise ctypes.WinError(ctypes.get_last_error())
    return found


def _window_rects(user, hwnd, automation_rect):
    # Pillow 的窗口捕获在不同桌面/DPI 下可能使用客户区。将其原点映射到屏幕。
    client, outer, origin = wintypes.RECT(), wintypes.RECT(), wintypes.POINT()
    user.GetClientRect.argtypes = [wintypes.HWND, POINTER(wintypes.RECT)]
    user.ClientToScreen.argtypes = [wintypes.HWND, POINTER(wintypes.POINT)]
    user.GetWindowRect.argtypes = [wintypes.HWND, POINTER(wintypes.RECT)]
    rects=[]
    if user.GetClientRect(hwnd, ctypes.byref(client)) and user.ClientToScreen(hwnd, ctypes.byref(origin)):
        rects.append(wintypes.RECT(origin.x,origin.y,origin.x+client.right,origin.y+client.bottom))
    if user.GetWindowRect(hwnd,ctypes.byref(outer)):
        rects.append(outer)
    dwm=wintypes.RECT()
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd),9,ctypes.byref(dwm),ctypes.sizeof(dwm))==0:
        rects.append(dwm)
    return [*rects,automation_rect]


def _inspect(win, mode, selected=None, value="", limit=12000):
    from comtypes import CoInitialize, CoUninitialize, COMError
    from comtypes.client import GetModule, CreateObject

    if not any(w.hwnd == win.hwnd and w.pid == win.pid and w.exe == win.exe for w in _windows()):
        raise ValueError("这个窗口已经关闭或发生变化，请重新选择。")
    CoInitialize()
    try:
        u = GetModule("UIAutomationCore.dll")
        api = CreateObject(u.CUIAutomation, interface=u.IUIAutomation)
        root = api.ElementFromHandle(win.hwnd)

        def pattern(el, pattern_id, interface):
            return el.GetCurrentPattern(pattern_id).QueryInterface(interface)

        if mode in ("point", "wheel"):
            r=next((bounds for bounds in _window_rects(ctypes.windll.user32,win.hwnd,root.CurrentBoundingRectangle)
                    if list(selected["rect"])==[bounds.left,bounds.top,bounds.right,bounds.bottom]),None)
            live = next((w for w in _windows() if w.hwnd == win.hwnd and w.pid == win.pid), None)
            if not live or live.title != win.title or r is None:
                raise ValueError("窗口已移动或切换，请重新截图。")
            user = ctypes.windll.user32
            if user.GetForegroundWindow() != win.hwnd:
                user.ShowWindow(win.hwnd, 9)
                user.SetForegroundWindow(win.hwnd)
            if user.GetForegroundWindow() != win.hwnd:
                raise ValueError("Windows 未允许切换到目标窗口，请先手动置前。")
            x, y = r.left + selected["x"], r.top + selected["y"]
            if not r.left <= x < r.right or not r.top <= y < r.bottom:
                raise ValueError("所选点已超出目标窗口。")
            user.WindowFromPoint.argtypes = [wintypes.POINT]
            user.WindowFromPoint.restype = wintypes.HWND
            user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
            user.GetAncestor.restype = wintypes.HWND
            hit = user.WindowFromPoint(wintypes.POINT(x, y))
            if not hit or user.GetAncestor(hit, 2) != win.hwnd:
                raise ValueError("选中的位置被其他窗口遮挡，请重新截图。")
            user.SetCursorPos(x, y)
            if mode == "point":
                user.mouse_event(2, 0, 0, 0, 0)
                user.mouse_event(4, 0, 0, 0, 0)
            else:
                user.mouse_event(0x800, 0, 0, 120 if value == "up" else -120, 0)
            return
        if mode in ("capture","frame"):
            import base64
            from io import BytesIO
            from PIL import ImageGrab

            r = root.CurrentBoundingRectangle
            if r.right <= r.left or r.bottom <= r.top or (r.right - r.left) * (r.bottom - r.top) > 32000000:
                raise ValueError("请恢复目标窗口后重试。")
            # PrintWindow 只取所选窗口，避免将叠在其上方的其他应用截入图片。
            shot = ImageGrab.grab(window=win.hwnd)
            from .window_frame import usable,graphics_frame
            if not usable(shot):
                if ctypes.windll.user32.IsIconic(wintypes.HWND(win.hwnd)):raise ValueError("目标窗口已最小化，请先恢复窗口。")
                shot=graphics_frame(win.hwnd)
            r=next((bounds for bounds in _window_rects(ctypes.windll.user32,win.hwnd,r)
                    if shot.size==(bounds.right-bounds.left,bounds.bottom-bounds.top)),None)
            if r is None:
                raise ValueError("窗口 DPI 或边框发生变化，请还原窗口后重试。")
            full = (shot.width, shot.height)
            if mode=="frame":
                return shot.convert("RGB"),[r.left,r.top,r.right,r.bottom]
            shot.thumbnail((1050, 710))
            buf = BytesIO()
            shot.convert("RGB").save(buf, "JPEG", quality=80)
            return dict(
                preview="data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii"),
                width=full[0],
                height=full[1],
                rect=[r.left, r.top, r.right, r.bottom],
            )
        if mode == "page":
            if win.exe.lower() not in {"msedge.exe", "chrome.exe", "firefox.exe", "brave.exe"}:
                raise ValueError("请选择 Edge、Chrome、Firefox 或 Brave 的网页窗口。")
            cond = api.CreatePropertyCondition(u.UIA_ControlTypePropertyId, u.UIA_DocumentControlTypeId)
            docs = root.FindAll(u.TreeScope_Descendants, cond)
            for i in range(min(32, docs.Length)):
                el = docs.GetElement(i)
                if el.CurrentIsOffscreen or el.CurrentIsPassword:
                    continue
                try:
                    body = pattern(el, u.UIA_TextPatternId, u.IUIAutomationTextPattern).DocumentRange.GetText(
                        limit + 1
                    )
                except (COMError, ValueError, AttributeError):
                    continue
                if body and body.strip():
                    return el.CurrentName or win.title, body[:limit].strip(), len(body) > limit
            raise ValueError("该标签页没有提供可读正文。请在浏览器中打开页面，或将选中文字粘贴到材料框。")
        agent_mode = mode in {"task_view","task_act","task_value","task_scroll"}
        if agent_mode:
            from .window_observation import task_access
            return task_access(u,api,root,win,mode,selected,value,pattern,Control)
        condition = api.CreateOrCondition(
            api.CreatePropertyCondition(u.UIA_ControlTypePropertyId, u.UIA_ButtonControlTypeId),
            api.CreatePropertyCondition(u.UIA_ControlTypePropertyId, u.UIA_EditControlTypeId),
        )
        elements = root.FindAll(u.TreeScope_Descendants, condition)
        controls = []
        for i in range(min(250, elements.Length)):
            el = elements.GetElement(i)
            try:
                if el.CurrentIsOffscreen or el.CurrentIsPassword or not el.CurrentIsEnabled:
                    continue
                item = Control(
                    win,
                    tuple(el.GetRuntimeId()),
                    el.CurrentName or "",
                    "button" if el.CurrentControlType == u.UIA_ButtonControlTypeId else "edit",
                )
            except (COMError, ValueError):
                continue
            if mode == "list":
                controls.append(item)
            elif item == selected:
                if item.kind == "button":
                    pattern(el, u.UIA_InvokePatternId, u.IUIAutomationInvokePattern).Invoke()
                else:
                    edit = pattern(el, u.UIA_ValuePatternId, u.IUIAutomationValuePattern)
                    if edit.CurrentIsReadOnly:
                        raise ValueError("这个输入框为只读。")
                    edit.SetValue(value)
                return
        if mode == "list":
            return controls
        raise ValueError("控件已变化，请重新读取窗口控件。")
    except (COMError, AttributeError) as exc:
        raise RuntimeError("目标程序没有提供所需的 Windows 辅助功能接口。") from exc
    finally:
        CoUninitialize()


class WindowsDesktop:
    async def task_view(self,window):
        return await asyncio.to_thread(_inspect,window,"task_view")

    async def task_act(self,control,value=""):
        return await asyncio.to_thread(_inspect,control.window,"task_act",control,value)

    async def task_value(self,control,value):
        return await asyncio.to_thread(_inspect,control.window,"task_value",control,value)

    async def task_scroll(self,window,direction):
        return await asyncio.to_thread(_inspect,window,"task_scroll",value=direction)
    async def frame(self,window):
        return await asyncio.to_thread(_inspect,window,"frame")
    async def windows(self):
        return await asyncio.to_thread(_windows)

    async def page(self, window, limit=12000):
        return await asyncio.to_thread(_inspect, window, "page", limit=limit)

    async def controls(self, window):
        return await asyncio.to_thread(_inspect, window, "list")

    async def act(self, control, value=""):
        if len(value) > 3000:
            raise ValueError("单次填写最多 3000 个字符。")
        return await asyncio.to_thread(_inspect, control.window, "act", control, value)

    async def capture(self, window):
        return await asyncio.to_thread(_inspect, window, "capture")

    async def pointer(self, window, point, action):
        return await asyncio.to_thread(
            _inspect, window, "point" if action == "click" else "wheel", point, action
        )
