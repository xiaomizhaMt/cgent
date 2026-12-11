"""由运行故障唤醒的本地诊断任务。模型提出改动，宿主复现、验证和记账。"""

import asyncio
import json
import tempfile
import time
from collections import deque
from contextvars import Context
from datetime import datetime
from pathlib import Path

from .adapters.repair_trial import passed, related_tests, replay_inputs, reproduced, snapshot, verify
from .adapters.source_history import SourceHistory, digest, read_json, source_path, write_json
from .application.fault_diagnosis import decision
from .contracts import GenerationOptions
from .repair_evidence import capture, clean, context
from .repair_patch import candidate, eligible


class FaultMonitor:
    def __init__(self, app):
        self.app = app
        self.history = SourceHistory(app.cfg.PROJECT_DIR, app.store.root)
        self.queue = deque()
        self.task = None
        self.recent = {}
        self.boot_cases = []
        for case, state in self.history.cases():
            self.recent[state["fingerprint"]] = max(self.recent.get(state["fingerprint"], 0),
                                                    datetime.fromisoformat(state["time"]).timestamp())
            if state["stage"] in {"queued", "waiting_model", "diagnosing", "testing"}:
                self.queue.append(case)

    def notice(self, operation, exc=None, *, origin=None):
        if self.app.closing or isinstance(exc, asyncio.CancelledError):
            return
        try:
            incident = capture(self.history.project, operation, exc, list(self.app.logs), origin=origin)
            key = incident["fingerprint"]
            now = time.time()
            if now - self.recent.get(key, 0) < 3600:
                return
            self.recent[key] = now
            self.recent = {k: t for k, t in self.recent.items() if now - t < 3600}
            case = self.history.create(incident)
            if len(self.queue) >= 8:
                case.event("reported", "本机诊断队列已满，故障证据已保留。")
                return
            self.queue.append(case)
            if not self.model():
                case.event("waiting_model", "等待本机模型恢复后诊断。")
            self.start()
        except (OSError, ValueError, TypeError) as err:
            self.app.logs.append("故障存档暂未完成 · " + type(err).__name__)

    def model(self):
        session = self.app.session
        return (session.service or session.owned_service or session.client) if session.started else None

    def start(self):
        if self.queue and self.model() and not self.app.closing and (self.task is None or self.task.done()):
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            self.task = loop.create_task(self.work(), context=Context())

    async def stop(self):
        if self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.task = None

    def watch(self, task, name):
        def finished(done):
            if not done.cancelled() and (exc := done.exception()) is not None:
                self.notice(name, exc)
        task.add_done_callback(finished)

    def boot_ready(self):
        for case in self.boot_cases:
            case.event("healthy", "新进程已加载源码，服务启动和桌面状态读取成功。")
        self.boot_cases.clear()

    def boot_failed(self):
        for case in self.boot_cases:
            case.rollback(self.history.project, "试启动未能完成")
        self.boot_cases.clear()

    async def work(self):
        while self.queue and self.model() and not self.app.closing:
            case = self.queue.popleft()
            try:
                await self.diagnose(case)
            except asyncio.CancelledError:
                if case.state["stage"] in {"queued", "waiting_model", "testing", "diagnosing"}:
                    case.event("queued", "服务暂停，下次启动继续诊断。")
                    self.queue.appendleft(case)
                raise
            except Exception as exc:
                if case.state["stage"] == "applying":
                    case.rollback(self.history.project, "应用过程未完成")
                else:
                    case.event("reported", "本次诊断未能完成 · " + clean(exc))
            finally:
                state = case.state
                self.app.maintenance.record("后台修复", state["note"] + " · " + case.folder.name)

    async def diagnose(self, case):
        incident = read_json(case.folder / "incident.json")
        frames = incident["frames"]
        project = self.history.project
        # 已在新进程激活的补丁若复发同类异常，撤销本次改动，保留两次故障的对应关系。
        for prior, state in self.history.cases():
            if state["stage"] != "healthy":
                continue
            old = read_json(prior.folder / "incident.json")
            if old["error"] == incident["error"] and any(
                f["file"] == state["file"] and f["hash"] == state["after"]
                and any(p["file"] == f["file"] and p["function"] == f["function"] for p in old["frames"])
                for f in frames
            ):
                restored = prior.rollback(project, "新版本在原函数复发相同异常")
                case.event("reported", ("原改动已回退" if restored else "回退遇到后续编辑") + " · " + prior.folder.name)
                return
        sources = {}
        for frame in reversed(frames):
            rel = frame["file"]
            if rel in sources:
                continue
            try:
                data = source_path(project, rel).read_bytes()
                if digest(data) == frame["hash"]:
                    sources[rel] = (frame, data, context(data.decode("utf-8-sig"), frame))
            except (OSError, ValueError, SyntaxError):
                continue
        packet = {"fault": {k: incident[k] for k in ("operation", "error", "detail", "frames", "logs")},
                  "functions": [{"file": name, "source": src[:1800], "editable": eligible(name, frame)}
                                for name, (frame, _, src) in list(sources.items())[:3]]}
        case.event("diagnosing", "本地模型正在核对运行日志和故障堆栈。")
        previous_attempts = len(list(case.folder.glob("attempt-*")))
        for turn in range(4):
            model = self.model()
            if not model:
                case.event("waiting_model", "等待本地模型恢复。")
                self.queue.appendleft(case)
                return
            async with asyncio.timeout(180):
                reply = await model.generate([{"role": "user", "content": json.dumps(packet, ensure_ascii=False)}],
                                             GenerationOptions(False, 900, "fault_repair", 0.0))
            try:
                action = decision(reply.text)
            except (ValueError, TypeError):
                packet["feedback"] = "仅返回协议规定的 JSON 对象。"
                continue
            reason = clean(action["reason"], 500)
            case.event("diagnosing", reason, action=action["action"])
            if action["action"] == "report":
                case.event("reported", reason)
                return
            if action["action"] == "inspect":
                target = action["target"]
                packet["inspection"] = sources[target][2] if target in sources else incident["logs"] if target == "logs" else "只能检查上述文件或 logs。"
                continue
            rel = action["file"]
            if rel not in sources:
                packet["feedback"] = "目标须来自本次故障堆栈。"
                continue
            frame, before, _ = sources[rel]
            try:
                after = candidate(rel, before, frame, action)
            except (ValueError, SyntaxError) as exc:
                packet["feedback"] = clean(exc)
                case.event("diagnosing", "候选未进入试验 · " + packet["feedback"])
                continue
            if previous_attempts >= 2:
                break
            previous_attempts += 1
            attempt = case.attempt(previous_attempts, rel, before, after, reason)
            ok, note = await self.trial(case, attempt, incident, frame, before, after)
            if ok:
                return
            if case.state["stage"] == "conflict":
                return
            packet["feedback"] = note
            case.event("diagnosing", note + "。试验副本已丢弃。")
        case.event("reported", packet.get("feedback", "本地模型未给出可验证的改动。") + "。工作区源码未应用候选改动。")

    async def trial(self, case, attempt, incident, frame, before, after):
        rel = frame["file"]
        with tempfile.TemporaryDirectory(prefix="cgent-repair-") as tmp:
            copy = Path(tmp)
            await asyncio.to_thread(snapshot, self.history.project, copy)
            target = source_path(copy, rel)
            if target.read_bytes() != before:
                case.event("conflict", "项目在诊断期间已更改，保留当前源码。")
                return False, "原始版本已变化"
            args = incident["replay"] if frame == incident["frames"][-1] else None
            spec = {"file": rel, "function": frame["function"], "tests": related_tests(copy, rel),
                    "inputs": replay_inputs(args)}
            write_json(attempt / "checks.json", spec)
            base = await verify(copy, spec)
            write_json(attempt / "baseline.json", base)
            if not reproduced(base, incident["error"]):
                return False, "在隔离副本未能复现同位置异常"
            target.write_bytes(after)
            result = await verify(copy, spec)
            write_json(attempt / "candidate.json", result)
            ok, note = passed(base, result, incident["error"])
            if not ok:
                return False, note
            for prior, state in self.history.cases():
                if prior.folder != case.folder and state.get("file") == rel and state["stage"] in {"applying", "installed", "booting", "rolling_back"}:
                    return False, "该文件已有待启动核验的修复"
            return case.install(self.history.project), note
