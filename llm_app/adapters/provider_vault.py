"""第三方 API 配置保存在忽略上传的本机目录。密钥使用当前 Windows 用户的 DPAPI。"""

import base64
import ctypes
from ctypes import wintypes

from .assistant_store import DesktopStore
from .compatible_api import api_url, CompatibleAPI


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def protect(data, *, decrypt=False):
    crypto = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    inp, out = Blob(len(data), buf), Blob()
    fn = crypto.CryptUnprotectData if decrypt else crypto.CryptProtectData
    fn.argtypes = [
        ctypes.POINTER(Blob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(Blob),
    ]
    fn.restype = wintypes.BOOL
    if not fn(ctypes.byref(inp), None, None, None, None, 1, ctypes.byref(out)):
        raise ValueError("Windows 无法读取或保存该用户的 API 密钥，请重新填写。")
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        ctypes.memset(out.data, 0, out.size)
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        kernel.LocalFree.restype = ctypes.c_void_p
        kernel.LocalFree(out.data)


class ProviderVault:
    def __init__(self, root):
        self.store = DesktopStore(root)
        self.data = self.store.load("model-provider", {})
        self.remote = None
        self.allow_private = self.data.get("private") is True
        if self.data.get("active") == "api":
            try:
                self.remote = self._make(self.data)
            except (OSError, ValueError, UnicodeError, KeyError, TypeError):
                self.remote = None
                self.issue = "原来的 API 配置无法读取，当前使用本地模型，请重新填写。"
            else:
                self.issue = ""
        else:
            self.issue = ""

    def _make(self, v):
        key = protect(base64.b64decode(v["cipher"]), decrypt=True).decode() if v.get("cipher") else ""
        return CompatibleAPI(v["base"], v["model"], key, context=v["context"], limit=v["limit"])

    def view(self):
        d = self.data
        return dict(
            active="api" if self.remote else "local",
            base=d.get("base", ""),
            model=d.get("model", ""),
            context=d.get("context", 32768),
            limit=d.get("limit", 2048),
            private=self.allow_private,
            hasKey=bool(d.get("cipher")),
            issue=self.issue,
        )

    def configure(self, d):
        active = d.get("active")
        if active not in {"local", "api"}:
            raise ValueError("未知模型来源。")
        if active == "local":
            updated = {**self.data, "active": "local", "private": False}
            if d.get("forget") is True:
                updated = {"active": "local", "private": False}
            remote = None
        else:
            base = api_url(d["base"])
            key = d.get("key", "")
            if not isinstance(key, str) or len(key) > 4096:
                raise ValueError("无效 API 密钥。")
            # 更换基础地址时，旧密钥绝不自动跟随。
            cipher = (
                self.data.get("cipher", "")
                if base == self.data.get("base") and d.get("forget") is not True
                else ""
            )
            if key:
                if any(not 33 <= ord(c) <= 126 for c in key):
                    raise ValueError("密钥应仅由可见 ASCII 字符组成。")
                cipher = base64.b64encode(protect(key.encode())).decode()
            updated = dict(
                active=active,
                base=base,
                model=d["model"],
                context=d.get("context", 32768),
                limit=d.get("limit", 2048),
                private=d.get("private") is True,
                cipher=cipher,
            )
            remote = self._make(updated)
        self.store.save("model-provider", updated)
        self.data, self.remote, self.allow_private, self.issue = (
            updated,
            remote,
            updated.get("private") is True,
            "",
        )
        return self.view()
