"""以当前显示器工作区定位，兼容任务栏、负坐标和高 DPI。"""

import ctypes
from ctypes import wintypes


CORNERS = ("br", "bl", "tr", "tl")


class _MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("monitor", wintypes.RECT),
        ("work", wintypes.RECT),
        ("flags", wintypes.DWORD),
    ]


def _rect(r):
    return r.left, r.top, r.right, r.bottom


def _geometry(user, hwnd):
    user.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
    user.MonitorFromWindow.restype = wintypes.HANDLE
    user.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_MonitorInfo))
    user.GetDpiForWindow.argtypes = (wintypes.HWND,)
    user.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    info, rect = _MonitorInfo(), wintypes.RECT()
    info.cbSize = ctypes.sizeof(info)
    if not user.GetMonitorInfoW(
        user.MonitorFromWindow(hwnd, 2), ctypes.byref(info)
    ) or not user.GetWindowRect(hwnd, ctypes.byref(rect)):
        raise ctypes.WinError()
    return _rect(info.work), _rect(rect), (user.GetDpiForWindow(hwnd) or 96) / 96


def _placement(work, current, scale, mode, corner=None, preferred="br"):
    """在同一物理坐标系比较窗口中心与四个停靠目标，避免多屏和 DPI 换算偏移。"""
    left, top, right, bottom = work
    margin = round(10 * scale)
    w, h = (460, 565) if mode == "dock" else (1110, 760)
    w = max(1, min(round(w * scale), right - left - 2 * margin))
    h = max(1, min(round(h * scale), bottom - top - 2 * margin))
    if mode == "full":
        return (left + (right - left - w) // 2, top + (bottom - top - h) // 2, w, h), None
    if mode != "dock" or (corner is not None and corner not in CORNERS):
        raise ValueError("无效的窗口布局。")
    spots = {
        c: (
            left + margin if c[1] == "l" else right - margin - w,
            top + margin if c[0] == "t" else bottom - margin - h,
        )
        for c in CORNERS
    }
    if corner is None:
        cx, cy = current[0] + current[2], current[1] + current[3]

        def distance(c):
            x, y = spots[c]
            # 使用中心坐标的两倍，平分时优先上次停靠的角，首次默认右下。
            return (2 * x + w - cx) ** 2 + (2 * y + h - cy) ** 2, c != preferred

        corner = min(CORNERS, key=distance)
    return (*spots[corner], w, h), corner


def place(window, mode, corner=None, *, preferred="br"):
    user = ctypes.WinDLL("user32", use_last_error=True)
    hwnd = window.native.Handle.ToInt64()
    user.ShowWindowAsync.argtypes = (wintypes.HWND, ctypes.c_int)
    if mode == "minimize":
        user.ShowWindowAsync(hwnd, 6)
        return
    work, current, scale = _geometry(user, hwnd)
    (x, y, w, h), actual = _placement(work, current, scale, mode, corner, preferred)
    user.ShowWindowAsync(hwnd, 9)
    user.SetWindowPos.argtypes = (
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    )
    # 通过窗口消息队列异步移动、缩放和置顶，避免 WebView 的 .NET UI 线程与 Python 互等。
    if not user.SetWindowPos(
        hwnd,
        -1 if mode == "dock" else -2,
        x,
        y,
        w,
        h,
        0x4000 | 0x0040,
    ):
        raise ctypes.WinError()
    return actual
