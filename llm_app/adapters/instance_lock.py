"""操作系统持有的本项目单实例锁。进程退出后锁自动释放，不按 PID 清理进程。"""

import os
from pathlib import Path


class InstanceLock:
    def __init__(self, project: Path, name: str):
        self.path = Path(project) / ".assistant-runtime" / (name + ".lock")
        self.file = None

    def __enter__(self):
        self.path.parent.mkdir(exist_ok=True)
        f = self.path.open("a+b")
        try:
            if f.seek(0, os.SEEK_END) == 0:
                f.write(b"\0")
                f.flush()
            f.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            f.close()
            which = "QQ 已由另一个入口管理" if self.path.stem == "onebot" else "电脑助手已经打开"
            raise RuntimeError(f"{which}，请使用已经打开的窗口。") from exc
        self.file = f
        return self

    def __exit__(self, *_):
        if self.file is not None:
            self.file.close()
            self.file = None
