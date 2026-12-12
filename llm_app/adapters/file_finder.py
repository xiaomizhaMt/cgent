"""按文件名进行有界的本机查找。不预建索引，不读取未被选择文件的内容。"""

import asyncio
from bisect import insort
import ctypes
from dataclasses import dataclass
import os
from collections import deque
from pathlib import Path
import re
import secrets
import stat
from threading import Event
import time
import unicodedata

from .local_files import TEXT


SKIP_DIRS = frozenset(
    {
        "node_modules",
        "__pycache__",
        "appdata",
        "windows",
        "program files",
        "program files (x86)",
        "programdata",
        "system volume information",
        "$recycle.bin",
        "tools",
        "models",
        "site-packages",
        "tencent files",
        "xwechat_files",
        "wechat files",
        "anaconda3",
        "miniconda3",
    }
)
NAMES = {
    "desktop": "桌面",
    "documents": "文档",
    "downloads": "下载",
    "project": "当前项目",
    "selected": "所选工作目录",
    "home": "个人目录",
    "all": "所有本地磁盘",
}


def standard_roots(project):
    home = Path.home()
    result = {
        "desktop": home / "Desktop",
        "documents": home / "Documents",
        "downloads": home / "Downloads",
        "project": Path(project),
        "home": home,
    }
    if os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            ) as key:
                for scope, label in (
                    ("desktop", "Desktop"),
                    ("documents", "Personal"),
                    ("downloads", "{374DE290-123F-4565-9164-39C4925E467B}"),
                ):
                    try:
                        result[scope] = Path(os.path.expandvars(winreg.QueryValueEx(key, label)[0]))
                    except OSError:
                        pass
        except OSError:
            pass
    return result


def norm(name):
    return unicodedata.normalize("NFKC", name).casefold().strip()


def _linkish(s):
    return stat.S_ISLNK(s.st_mode) or bool(getattr(s, "st_file_attributes", 0) & 0x400)


def _local(path):
    if not path.is_absolute() or str(path).startswith(("\\\\", "//")):
        return False
    return os.name != "nt" or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) in {2, 3, 6}


def can_read(path):
    return path.suffix.lower() in TEXT | {".docx"} or not path.suffix


@dataclass(frozen=True)
class Hit:
    path: Path
    root: Path
    name: str
    location: str
    score: tuple

    def resolve(self, *, readable=True):
        bound = self.path.resolve(strict=True)
        if (
            bound != self.path
            or not bound.is_relative_to(self.root)
            or _linkish(self.path.lstat())
            or not bound.is_file()
        ):
            raise ValueError("文件位置已变化，请重新查找。")
        if readable and not can_read(bound):
            raise ValueError("已找到该文件，但当前无法读取这种格式。")
        return bound


@dataclass
class ScanResult:
    groups: list[list[Hit]]
    totals: list[int]
    locations: list[str]
    partial: bool
    unreadable: int


def _rank(name, stem, needle, parts):
    if name == needle:
        return 0
    if stem == needle:
        return 1
    if needle in name:
        return 2
    if len(parts) > 1 and all(part in name for part in parts):
        return 3
    return None


class FileFinder:
    def __init__(self, roots, *, max_entries=70000, timeout=5.0, limit=25):
        self.roots = dict(roots)
        self.max_entries, self.timeout, self.limit = max_entries, timeout, limit
        self.hits = {}

    def drives(self):
        if os.name != "nt":
            return []
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        return [
            letter
            for i, letter in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
            if mask & (1 << i) and _local(Path(letter + ":/"))
        ]

    def _roots(self, scope, selected):
        known = {**self.roots}
        if selected:
            known["selected"] = Path(selected)
        if scope == "common":
            keys = [k for k in ("selected", "project", "desktop", "documents", "downloads") if k in known]
        elif scope == "all":
            return [(drive + " 盘", Path(drive + ":/")) for drive in self.drives()]
        elif scope in NAMES:
            if scope not in known:
                raise ValueError("还没有选定工作目录，可先使用常用位置。")
            keys = [scope]
        elif re.fullmatch(r"drive:[A-Z]", scope or "") and scope[-1] in self.drives():
            return [(scope[-1] + " 盘", Path(scope[-1] + ":/"))]
        else:
            raise ValueError("该搜索位置不可用。")
        dirs = []
        for k in keys:
            p = known[k]
            try:
                if _local(p) and p.is_dir() and not _linkish(p.lstat()):
                    dirs.append((NAMES[k], p.resolve(strict=True)))
            except OSError:
                continue
        if not dirs:
            raise ValueError("该位置没有可读的本地目录。")
        return dirs

    def _scan(self, queries, roots, stop):
        # 每个词保留独立的排名和命中总数，多个关键词共享一次遍历和取消信号。
        needles = []
        for query in queries:
            needle = norm(query)
            if not needle or len(needle) > 180 or any(ch in query for ch in "\0\r\n"):
                raise ValueError("请输入 1～180 个字符的文件名或关键词。")
            needles.append((needle, needle.split()))
        queue = deque((r, r, label) for label, r in roots)
        visited = set()
        seen_files = set()
        hits = [[] for _ in queries]
        totals = [0] * len(queries)
        examined = unreadable = 0
        partial = False
        deadline = time.monotonic() + self.timeout
        while queue:
            if stop.is_set() or time.monotonic() >= deadline or examined >= self.max_entries:
                partial = True
                break
            folder, root, label = queue.popleft()
            if folder in visited:
                continue
            visited.add(folder)
            try:
                if _linkish(folder.lstat()) or not folder.resolve(strict=True).is_relative_to(root):
                    continue
                with os.scandir(folder) as entries:
                    for e in entries:
                        if stop.is_set() or time.monotonic() >= deadline or examined >= self.max_entries:
                            partial = True
                            break
                        examined += 1
                        if e.name.startswith((".", "~$", "$")):
                            continue
                        try:
                            entry_stat = e.stat(follow_symlinks=False)
                            if _linkish(entry_stat):
                                continue
                            if stat.S_ISDIR(entry_stat.st_mode):
                                if e.name.casefold() not in SKIP_DIRS:
                                    queue.append((Path(e.path), root, label))
                                continue
                            if not stat.S_ISREG(entry_stat.st_mode):
                                continue
                            name = norm(e.name)
                            stem = norm(os.path.splitext(e.name)[0])
                            path = None
                            for i, (needle, parts) in enumerate(needles):
                                rank = _rank(name, stem, needle, parts)
                                if rank is None:
                                    continue
                                if path is None:
                                    path = Path(e.path)
                                    if path in seen_files:
                                        break
                                    seen_files.add(path)
                                totals[i] += 1
                                score = (rank, len(name), e.path.casefold())
                                best = hits[i]
                                if len(best) == self.limit and (not best or score >= best[-1].score):
                                    continue
                                insort(best, Hit(path, root, e.name, label, score), key=lambda hit: hit.score)
                                if len(best) > self.limit:
                                    best.pop()
                        except (OSError, ValueError):
                            unreadable += 1
                if partial:
                    break
            except (OSError, ValueError):
                unreadable += 1
        return ScanResult(hits, totals, [label for label, _ in roots], partial, unreadable)

    async def scan(self, queries, scope="common", selected=None):
        roots = self._roots(scope, selected)
        stop = Event()
        try:
            return await asyncio.to_thread(self._scan, queries, roots, stop)
        finally:
            stop.set()

    async def search(self, query, scope="common", selected=None):
        if not isinstance(query, str) or not isinstance(scope, str):
            raise ValueError("查找参数无效。")
        self.hits.clear()
        result = await self.scan([query], scope, selected)
        items = []
        for row in result.groups[0]:
            key = secrets.token_hex(10)
            self.hits[key] = row
            items.append(
                dict(
                    key=key,
                    name=row.name,
                    path=str(row.path),
                    location=row.location,
                    readable=can_read(row.path),
                )
            )
        return dict(
            query=query,
            scope=scope,
            locations=result.locations,
            items=items,
            total=result.totals[0],
            partial=result.partial,
            unreadable=result.unreadable,
        )

    def resolve_hit(self, key, *, readable=True):
        hit = self.hits.get(key)
        if not hit:
            raise ValueError("搜索结果已过期，请重新查找。")
        return hit.resolve(readable=readable)

    @staticmethod
    def _explicit_local(raw):
        if not isinstance(raw, str) or not raw or raw.startswith(("\\\\", "//")) or "\0" in raw:
            raise ValueError("请输入本机文件的完整路径。")
        p = Path(raw).expanduser()
        if not _local(p) or ":" in str(p)[len(p.anchor) :]:
            raise ValueError("请输入本机文件的完整路径。")
        p = p.resolve(strict=True)
        if not _local(p):
            raise ValueError("目标须位于本机磁盘。")
        return p

    @classmethod
    def explicit_folder(cls, raw):
        p = cls._explicit_local(raw)
        if not p.is_dir():
            raise ValueError("所给位置不是本机目录。")
        return p

    @classmethod
    def explicit_file(cls, raw):
        p = cls._explicit_local(raw)
        if not p.is_file():
            raise ValueError("所给位置不是本地文件。")
        return p
