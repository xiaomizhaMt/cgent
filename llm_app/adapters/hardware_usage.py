"""Windows 标题栏的按需采样。查询在工作线程中运行，复用系统计数器句柄。"""

import ctypes as C
import math
import re
import sys
import time
from uuid import UUID


METRICS = ("vram", "memory", "gpu", "cpu")
D32, U64, HANDLE = C.c_uint32, C.c_uint64, C.c_void_p


class _Memory(C.Structure):
    _fields_ = [("length", D32), ("load", D32), ("total", U64), ("available", U64), ("rest", U64 * 5)]


class _AdapterDesc(C.Structure):
    _fields_ = [
        ("name", C.c_wchar * 128),
        ("ids", D32 * 4),
        ("dedicated", C.c_size_t),
        ("system", C.c_size_t),
        ("shared", C.c_size_t),
        ("low", D32),
        ("high", D32),
        ("flags", D32),
    ]


def _method(ptr, index, result, *args):
    vtable = C.cast(ptr, C.POINTER(C.POINTER(HANDLE))).contents
    return C.WINFUNCTYPE(result, HANDLE, *args)(vtable[index])


def _adapter():
    # IDXGIFactory1::EnumAdapters1 / IDXGIAdapter1::GetDesc1。用 LUID 对上 PDH 的同一块显卡。
    iid = (C.c_ubyte * 16).from_buffer_copy(UUID("770aae78-f26f-4dba-a829-253c83d1b387").bytes_le)
    factory = HANDLE()
    if C.WinDLL("dxgi").CreateDXGIFactory1(C.byref(iid), C.byref(factory)):
        return None
    best = None
    try:
        enum = _method(factory, 12, C.c_long, D32, C.POINTER(HANDLE))
        for i in range(64):
            ptr = HANDLE()
            if enum(factory, i, C.byref(ptr)) != 0:
                break
            try:
                desc = _AdapterDesc()
                if _method(ptr, 10, C.c_long, C.POINTER(_AdapterDesc))(ptr, C.byref(desc)) != 0:
                    continue
                if not desc.flags & 2 and (best is None or desc.dedicated > best[2]):
                    best = (f"luid_0x{desc.high:08x}_0x{desc.low:08x}", desc.name, desc.dedicated)
            finally:
                _method(ptr, 2, D32)(ptr)
    finally:
        _method(factory, 2, D32)(factory)
    return best


class _Value(C.Structure):
    _fields_ = [("status", D32), ("number", C.c_double)]


class _Item(C.Structure):
    _fields_ = [("name", C.c_wchar_p), ("value", _Value)]


def busiest_engine(samples, luid):
    engines = {}
    for name, value in samples:
        match = re.search(r"(luid_0x[0-9a-f]+_0x[0-9a-f]+)_(phys_\d+_eng_\d+)_", name.lower())
        if match and match[1] == luid:
            engines[match[2]] = engines.get(match[2], 0) + value
    if engines:
        return round(min(100, max(engines.values())))
    return None


class _GpuCounters:
    def __init__(self, fields):
        self.adapter = _adapter()
        self.pdh = C.WinDLL("pdh")
        self.pdh.PdhOpenQueryW.argtypes = (C.c_wchar_p, C.c_size_t, C.POINTER(HANDLE))
        self.pdh.PdhAddEnglishCounterW.argtypes = (HANDLE, C.c_wchar_p, C.c_size_t, C.POINTER(HANDLE))
        self.pdh.PdhCollectQueryData.argtypes = (HANDLE,)
        self.pdh.PdhGetFormattedCounterArrayW.argtypes = (HANDLE, D32, C.POINTER(D32), C.POINTER(D32), HANDLE)
        self.pdh.PdhCloseQuery.argtypes = (HANDLE,)
        self.query = HANDLE()
        self.counters = {}
        self.primed = False
        if not self.adapter or self.pdh.PdhOpenQueryW(None, 0, C.byref(self.query)):
            return
        paths = {
            "vram": r"\GPU Adapter Memory(*)\Dedicated Usage",
            "gpu": r"\GPU Engine(*)\Utilization Percentage",
        }
        for key in fields:
            counter = HANDLE()
            if not self.pdh.PdhAddEnglishCounterW(self.query, paths[key], 0, C.byref(counter)):
                self.counters[key] = counter

    def values(self, key):
        if key not in self.counters:
            return []
        size, count = D32(), D32()
        get = self.pdh.PdhGetFormattedCounterArrayW
        args = (self.counters[key], 0x8200, C.byref(size), C.byref(count))  # DOUBLE | NOCAP100
        get(*args, None)
        if not 0 < size.value <= 16 * 1024 * 1024:
            return []
        buf = C.create_string_buffer(size.value)
        if get(*args, buf) != 0:
            return []
        items = C.cast(buf, C.POINTER(_Item))
        return [
            (v.name, v.value.number)
            for v in items[: count.value]
            if v.name and v.value.status in (0, 1) and math.isfinite(v.value.number) and v.value.number >= 0
        ]

    def read(self):
        if not self.adapter:
            return {}
        luid, name, total = self.adapter
        result = {"adapter": name}
        if not self.query or self.pdh.PdhCollectQueryData(self.query):
            self.primed = False
            return result
        if self.primed and "gpu" in self.counters:
            result["gpu"] = busiest_engine(self.values("gpu"), luid)
        self.primed = True
        if "vram" in self.counters and total:
            sizes = [v for key, v in self.values("vram") if key.lower().startswith(luid + "_phys_")]
            if sizes:
                result["vram"] = [round(sum(sizes)), total]
        return result

    def close(self):
        if self.query:
            self.pdh.PdhCloseQuery(self.query)
            self.query = HANDLE()


class HardwareUsage:
    def __init__(self):
        self.previous_cpu = self.gpu = None
        self.fields = ()
        self.sampled = float("-inf")
        self.last = {}

    def close(self):
        if self.gpu:
            self.gpu.close()
        self.gpu = self.previous_cpu = None
        self.fields = ()
        self.last = {}
        self.sampled = float("-inf")

    def read(self, fields):
        fields = tuple(fields)
        if fields != self.fields:
            if self.gpu and (set(fields) ^ set(self.fields)) & {"gpu", "vram"}:
                self.gpu.close()
                self.gpu = None
            if "cpu" not in fields or "cpu" not in self.fields:
                self.previous_cpu = None
            self.last = {}
            self.sampled = float("-inf")
            self.fields = fields
        now = time.monotonic()
        if not fields or now - self.sampled < 2:
            return self.last
        result = {}
        if sys.platform == "win32":
            kernel = C.windll.kernel32
            if "memory" in fields:
                mem = _Memory()
                mem.length = C.sizeof(mem)
                if kernel.GlobalMemoryStatusEx(C.byref(mem)) and mem.total:
                    result["memory"] = [mem.total - mem.available, mem.total]
            if "cpu" in fields:
                idle, system, user = U64(), U64(), U64()
                if kernel.GetSystemTimes(C.byref(idle), C.byref(system), C.byref(user)):
                    total = system.value + user.value
                    if self.previous_cpu:
                        prior_idle, prior_total = self.previous_cpu
                        delta = total - prior_total
                        if 0 <= idle.value - prior_idle <= delta and delta > 0:
                            result["cpu"] = round(100 * (1 - (idle.value - prior_idle) / delta))
                    self.previous_cpu = (idle.value, total)
            gpu_fields = [k for k in ("vram", "gpu") if k in fields]
            if gpu_fields:
                try:
                    if self.gpu is None:
                        self.gpu = _GpuCounters(gpu_fields)
                    result.update(self.gpu.read())
                except (OSError, AttributeError):
                    if self.gpu:
                        self.gpu.close()
                    self.gpu = None
        self.sampled, self.last = now, result
        return result
