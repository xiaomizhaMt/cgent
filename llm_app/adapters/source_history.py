"""可脱离桌面程序读取的修复档案。启动前恢复只依赖 Python 标准库。"""

import difflib
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from uuid import uuid4

PROTECTED = re.compile(
    r"__init__\.py|repair|fault|source_history|desktop_controller|desktop_maintenance|bootstrap|contracts|"
    r"auth|secret|token|vault|permission|instance_lock|process_guard|llama_process|llama_server|delivery|outbox|"
    r"computer|qq_|onebot|snowluma|wechat|provider|desktop_intent|user_settings|model_rpc|"
    r"windows_desktop|assistant_browser|/models\.py|/presentation/"
)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def atomic(path, data, *, expected=None):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".cgent-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        if expected is not None and digest(path.read_bytes()) != expected:
            raise ValueError("文件已被其他操作更改。")
        if expected is not None:
            # CPython 可能用秒级 mtime 与文件长度校验 pyc，照顾同秒、等长的修复和回退。
            old_time = int(path.stat().st_mtime)
            if int(os.stat(name).st_mtime) == old_time:
                os.utime(name, (old_time + 1, old_time + 1))
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def write_json(path, value):
    atomic(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"))


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def source_path(project, relative):
    parts = PurePosixPath(relative).parts
    if (
        not parts
        or parts[0] != "llm_app"
        or not relative.endswith(".py")
        or "\\" in relative
        or not all(s.isidentifier() for s in (*parts[:-1], parts[-1][:-3]))
    ):
        raise ValueError("目标须是 Cgent 项目内的 Python 模块。")
    root = Path(project).resolve()
    path = root.joinpath(*parts)
    if path.resolve() != path or not path.is_file() or path.stat().st_size > 256_000:
        raise ValueError("目标源码不可用或已变更。")
    return path


class RepairCase:
    def __init__(self, folder):
        self.folder = Path(folder)

    @property
    def state(self):
        return read_json(self.folder / "state.json")

    def event(self, stage, note, **fields):
        path = self.folder / "state.json"
        current = read_json(path) if path.is_file() else {}
        row = {"time": timestamp(), "stage": stage, "note": note, **fields}
        # 历史按行追加，state.json 用于崩溃后确定下一步。
        with (self.folder / "events.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            out.flush()
            os.fsync(out.fileno())
        write_json(path, {**current, **row})

    def attempt(self, number, relative, before, after, reason):
        folder = self.folder / f"attempt-{number}"
        folder.mkdir()
        for key, data in (("before.py", before), ("after.py", after)):
            atomic(folder / key, data)
        delta = difflib.unified_diff(
            before.decode("utf-8-sig").splitlines(keepends=True),
            after.decode("utf-8-sig").splitlines(keepends=True),
            fromfile="before/" + relative,
            tofile="after/" + relative,
        )
        atomic(folder / "change.diff", "".join(delta).encode("utf-8"))
        self.event(
            "testing", reason, attempt=number, file=relative, before=digest(before), after=digest(after)
        )
        return folder

    def _files(self, project):
        state = self.state
        if PROTECTED.search(state["file"]):
            raise ValueError("该源码属于修复或权限边界。")
        path = source_path(project, state["file"])
        if not isinstance(state["attempt"], int) or not 1 <= state["attempt"] <= 2:
            raise ValueError("无效的修复轮次。")
        folder = self.folder / f"attempt-{state['attempt']}"
        before, after = (folder / "before.py").read_bytes(), (folder / "after.py").read_bytes()
        if digest(before) != state["before"] or digest(after) != state["after"]:
            raise ValueError("源码备份与记录的 SHA-256 不一致。")
        return path, before, after

    def install(self, project):
        path, before, after = self._files(project)
        if path.read_bytes() != before:
            self.event("conflict", "验证期间工作区源码已变化，保留当前版本。")
            return False
        self.event("applying", "副本验证通过，开始原子替换。")
        atomic(path, after, expected=digest(before))
        self.event("installed", "已写入验证通过的源码，等待下一次桌面启动核验。")
        return True

    def rollback(self, project, reason):
        path, before, after = self._files(project)
        self.event("rolling_back", reason)
        current = path.read_bytes()
        if current != before:
            if current != after:
                self.event("conflict", "当前源码已有后续编辑，保留现状。", current=digest(current))
                return False
            atomic(path, before, expected=digest(after))
        self.event("rolled_back", reason + "。原源码已恢复。")
        return True


class SourceHistory:
    def __init__(self, project, runtime):
        self.project = Path(project).resolve()
        self.root = Path(runtime).resolve() / "repairs"

    def create(self, incident):
        if self.root.resolve() != self.root:
            raise ValueError("修复档案目录指向其他位置。")
        name = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:12]
        case = RepairCase(self.root / name)
        case.folder.mkdir(parents=True)
        write_json(case.folder / "incident.json", incident)
        case.event("queued", "已捕获故障。", fingerprint=incident["fingerprint"])
        return case

    def cases(self):
        try:
            folders = sorted(self.root.iterdir(), reverse=True)
        except OSError:
            return
        for folder in folders:
            if (
                re.fullmatch(r"\d{8}-\d{6}-[a-f0-9]{12}", folder.name)
                and folder.resolve() == folder
                and (folder / "state.json").is_file()
            ):
                case = RepairCase(folder)
                try:
                    state = case.state
                    if not isinstance(state, dict) or not all(
                        isinstance(state.get(k), str) for k in ("fingerprint", "time", "stage", "note")
                    ):
                        continue
                except (OSError, ValueError):
                    continue
                yield case, state

    def begin_boot(self):
        trials = []
        for case, state in self.cases():
            try:
                if state["stage"] in {"applying", "rolling_back", "booting"}:
                    case.rollback(self.project, "上次写入或试启动中断")
                elif state["stage"] == "installed":
                    path = source_path(self.project, state["file"])
                    if digest(path.read_bytes()) == state["after"]:
                        case.event("booting", "启动入口开始加载新版本。")
                        trials.append(case)
                    else:
                        case.event("conflict", "启动前检测到后续源码编辑，保留当前版本。")
            except (OSError, KeyError, TypeError, ValueError) as exc:
                case.event("conflict", "启动前无法确认备份或源码版本 · " + type(exc).__name__)
        return trials
