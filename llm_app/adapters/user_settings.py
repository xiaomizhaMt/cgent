"""当前 Windows 用户的可读写设置。仅接受下表的有界整数，不执行 shell。"""

import ctypes
from ctypes import wintypes


class WindowsSettings:
    # 名称、取值范围、读取/写入编号、写入值所在参数
    SPECS = {
        "mouse_speed": ("鼠标指针速度", 1, 20, 0x70, 0x71, "pv"),
        "wheel_lines": ("滚轮每格滚动行数", 0, 100, 0x68, 0x69, "ui"),
        "keyboard_speed": ("键盘重复速度", 0, 31, 0x0A, 0x0B, "ui"),
    }

    def __init__(self):
        fn = ctypes.WinDLL("user32", use_last_error=True).SystemParametersInfoW
        fn.argtypes = (wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT)
        fn.restype = wintypes.BOOL
        self._spi = fn

    def read(self, key):
        spec = self.SPECS[key]
        out = wintypes.UINT()
        if not self._spi(spec[3], 0, ctypes.byref(out), 0):
            raise ctypes.WinError(ctypes.get_last_error())
        return out.value

    def plan(self, key, target):
        if key not in self.SPECS:
            raise ValueError("这项系统设置尚未实现。")
        name, lo, hi, *_ = self.SPECS[key]
        if type(target) is not int or not lo <= target <= hi:
            raise ValueError(f"{name}支持的范围是 {lo} 到 {hi}。")
        return dict(key=key, name=name, old=self.read(key), value=target)

    def apply(self, plan):
        key, value = plan["key"], plan["value"]
        current = self.plan(key, value)
        if current["old"] != plan["old"]:
            raise ValueError("设置已在别处发生变化，请重新预览。")
        *_, action, slot = self.SPECS[key]
        if not self._spi(action, value if slot == "ui" else 0, value if slot == "pv" else None, 3):
            raise ctypes.WinError(ctypes.get_last_error())
        result = self.read(key)
        if result != value:
            raise RuntimeError(f"Windows 读回的值为 {result}，与请求不一致。")
        return f"{plan['name']}已从 {plan['old']} 调整为 {result}。"
