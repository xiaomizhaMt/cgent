"""从桌面设置重置本地内容。只处理已知的数据文件，不删除设置、源码修复档案或用户附件。"""

import json
import re

from .adapters.conversation_store import ConversationJournal
from .adapters.mail_store import MailStore


def reset_saved_data(store, scopes, *, since):
    root = store.root.resolve(strict=True)
    backups = root / "backups"
    if backups.exists() and backups.resolve() != backups:
        raise ValueError("收件备份目录指向了其他位置，未执行重置。")
    # 只匹配 Cgent 重置待办时留下的旧收件快照。
    snapshots = [
        path for path in backups.glob("messages-before-task-reset-*.sqlite3*")
        if re.fullmatch(r"messages-before-task-reset-\d{8}-\d{6}-\d+\.sqlite3(?:-wal|-shm|-journal)?", path.name)
        and path.is_file() and not path.is_symlink()
    ]
    schedules = root / "schedules.json"
    if schedules.exists():
        # 遇到损坏的文件不要用空列表覆盖原来的定时任务。
        data = json.loads(schedules.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
            raise ValueError("无法核对定时任务，未执行重置。")
        data["events"] = []
        for job in data["jobs"]:
            job["last"] = ""
        store.save("schedules", data)

    ConversationJournal(root).clear(forget_notes=True)
    MailStore(root).reset_all(scopes, since)
    for name in ("active-work.json", "computer-progress.json"):
        (root / name).unlink(missing_ok=True)
    for path in snapshots:
        path.unlink(missing_ok=True)
    return len(snapshots)
