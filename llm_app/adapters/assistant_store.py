"""用户偏好等小型 JSON 的原子读写。桌面对话由 ConversationJournal 保存。"""

import json
import os
import tempfile
import time
from pathlib import Path


class DesktopStore:
    def __init__(self, root):
        self.root = Path(root)

    def load(self, name, fallback):
        try:
            value = json.loads((self.root / (name + ".json")).read_text(encoding="utf-8"))
            return value if isinstance(value, type(fallback)) else fallback
        except (FileNotFoundError, UnicodeError, ValueError):
            return fallback

    def reply_persona(self):
        value = self.load("preferences", {}).get("message_reply_preset", "")
        return value.strip()[:2000] if isinstance(value, str) else ""

    def save(self, name, value):
        self.root.mkdir(exist_ok=True, parents=True)
        fd, temp = tempfile.mkstemp(dir=self.root, prefix="state-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(value, f, ensure_ascii=False)
            dest = self.root / (name + ".json")
            # Windows 上另一个读取句柄可能暂时不允许替换；始终保持整份 JSON 原子提交。
            for delay in (0.02, 0.04, 0.08, None):
                try:
                    os.replace(temp, dest)
                    break
                except PermissionError as exc:
                    if delay is None or getattr(exc, "winerror", None) not in (5, 32, 33):
                        raise
                    time.sleep(delay)
        finally:
            Path(temp).unlink(missing_ok=True)
