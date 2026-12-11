"""由运行故障唤醒的本地诊断任务。模型提出改动，宿主复现、验证和记账。"""

import ast
import asyncio
import json
import tempfile
import time
from collections import deque
from contextvars import Context
from datetime import datetime
from pathlib import Path

from .adapters.repair_trial import (
    checkout_revision,
    passed,
    related_tests,
    replay_inputs,
    reproduced,
    same_inputs,
    snapshot,
    verify,
)
from .adapters.source_history import (
    SourceHistory,
    digest,
    read_json,
    source_path,
    write_json,
)
from .application.fault_diagnosis import decision, verified_quote
from .contracts import GenerationOptions
from .repair_evidence import capture, clean, context, function_node, search_sources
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
            try:
                stamp = datetime.fromisoformat(state["time"]).timestamp()
            except (OSError, ValueError, OverflowError):
                continue
            self.recent[state["fingerprint"]] = max(self.recent.get(state["fingerprint"], 0), stamp)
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
                f["file"] == state["file"]
                and f["hash"] == state["after"]
                and any(p["file"] == f["file"] and p["function"] == f["function"] for p in old["frames"])
                for f in frames
            ):
                restored = prior.rollback(project, "新版本在原函数复发相同异常")
                case.event(
                    "reported",
                    ("原改动已回退" if restored else "回退遇到后续编辑") + " · " + prior.folder.name,
                )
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
        packet = {
            "fault": {k: incident[k] for k in ("operation", "error", "detail", "frames", "logs")},
            "functions": [
                {"file": name, "source": src[:1800], "editable": eligible(name, frame)}
                for name, (frame, _, src) in list(sources.items())[:3]
            ],
        }
        packet["fault"]["sample_arguments"] = incident["replay"]
        inspected = set()
        backend = getattr(self.model(), "backend", None)
        model_name = getattr(getattr(backend, "info", None), "model", None)
        case.event(
            "diagnosing",
            "本地模型正在核对运行日志和故障堆栈。",
            local_model=Path(model_name).name if isinstance(model_name, str) else "本机模型服务",
        )
        previous_attempts = len(list(case.folder.glob("attempt-*")))
        last_failure = "本地模型未给出可验证的改动"
        expectation = None
        if frames and incident["replay"] is not None and frames[-1]["file"] in sources:
            frame, data, original = sources[frames[-1]["file"]]
            if eligible(frame["file"], frame) and ast.get_docstring(
                function_node(data.decode("utf-8-sig"), frame)
            ):
                expectation = await self.expected(original, [], incident["replay"])
                write_json(case.folder / "expectation.json", expectation)
                if (
                    expectation.get("known") is True
                    and expectation.get("verified_quote")
                    and "value" in expectation
                ):
                    packet["expected_result"] = {
                        "value": expectation["value"],
                        "source_quote": expectation["verified_quote"],
                    }
        for turn in range(4):
            model = self.model()
            if not model:
                case.event("waiting_model", "等待本地模型恢复。")
                self.queue.appendleft(case)
                return
            async with asyncio.timeout(180):
                reply = await model.generate(
                    [{"role": "user", "content": json.dumps(packet, ensure_ascii=False)}],
                    GenerationOptions(False, 900, "fault_repair", 0.0),
                )
            try:
                action = decision(reply.text)
            except (ValueError, TypeError):
                packet["feedback"] = "仅返回协议规定的 JSON 对象。"
                continue
            reason = clean(action["reason"], 500)
            write_json(
                case.folder / f"decision-{len(list(case.folder.glob('decision-*.json'))) + 1:02}.json",
                {**action, "reason": reason},
            )
            case.event("diagnosing", reason, action=action["action"])
            if action["action"] == "report":
                case.event(
                    "reported", reason + ("。候选未应用，工作区保留原源码。" if previous_attempts else "")
                )
                return
            if action["action"] in ("inspect", "search"):
                target = action.get("target", action.get("query"))
                if target in inspected or len(inspected) >= 2:
                    packet["feedback"] = "材料已完整提供。下一条必须返回 patch 或 report。"
                    continue
                inspected.add(target)
                if action["action"] == "search":
                    matches = await asyncio.to_thread(search_sources, project, target)
                    for name, source in matches.items():
                        sources.setdefault(name, source)
                    packet["inspection"] = {n: v[2][:1400] for n, v in matches.items()}
                else:
                    packet["inspection"] = (
                        sources[target][2]
                        if target in sources
                        else incident["logs"]
                        if target == "logs"
                        else "只能检查已定位的文件或 logs。"
                    )
                packet["feedback"] = (
                    "所请求的材料见 inspection。若已定位原因请给出 patch，证据不足则 report。"
                )
                continue
            rel = action["file"]
            packet["previous_candidate"] = {"old": action["old"], "new": action["new"]}
            if rel not in sources:
                packet["feedback"] = "目标须来自本次故障堆栈。"
                continue
            frame, before, _ = sources[rel]
            try:
                after = candidate(rel, before, frame, action)
            except (ValueError, SyntaxError) as exc:
                last_failure = packet["feedback"] = clean(exc)
                case.event("diagnosing", "候选未进入试验 · " + packet["feedback"])
                continue
            if previous_attempts >= 2:
                break
            previous_attempts += 1
            attempt = case.attempt(previous_attempts, rel, before, after, reason)
            ok, note = await self.trial(case, attempt, incident, frame, before, after, expectation)
            if ok:
                return
            if case.state["stage"] == "conflict":
                return
            last_failure = packet["feedback"] = note
            case.event("diagnosing", note + "。试验副本已丢弃。")
        case.event(
            "reported",
            last_failure.rstrip("。") + "。工作区保留原源码。",
        )

    async def expected(self, source, tests, args):
        evidence = {"original": source, "tests": tests, "input": args}
        async with asyncio.timeout(120):
            reply = await self.model().generate(
                [{"role": "user", "content": json.dumps(evidence, ensure_ascii=False)}],
                GenerationOptions(False, 256, "repair_expectation", 0.0),
            )
        try:
            value = json.loads(reply.text.strip())
        except ValueError:
            value = {}
        if not isinstance(value, dict):
            value = {}
        return {**value, "verified_quote": verified_quote(value.get("evidence"), (source, *tests))}

    async def trial(self, case, attempt, incident, frame, before, after, expectation):
        rel = frame["file"]
        with tempfile.TemporaryDirectory(prefix="cgent-repair-") as tmp:
            copy = Path(tmp)
            copying = asyncio.create_task(asyncio.to_thread(snapshot, self.history.project, copy))
            try:
                revisions = await asyncio.shield(copying)
            except asyncio.CancelledError:
                await asyncio.gather(copying, return_exceptions=True)
                raise
            target = source_path(copy, rel)
            if target.read_bytes() != before:
                case.event("conflict", "项目在诊断期间已更改，保留当前源码。")
                return False, "原始版本已变化"
            args = incident["replay"] if incident["frames"] and frame == incident["frames"][-1] else None
            spec = {
                "file": rel,
                "function": frame["function"],
                "tests": related_tests(copy, rel),
                "inputs": replay_inputs(args),
                "error": incident["error"],
                "sandbox": "bwrap/offline",
                "git_head": await asyncio.to_thread(checkout_revision, self.history.project),
            }
            write_json(attempt / "checks.json", spec)
            base = await verify(copy, spec)
            write_json(attempt / "baseline.json", base)
            if not reproduced(base, incident["error"]):
                return False, "在隔离副本未能复现同位置异常"
            # 若原测试没有为该边界输入断言结果，先根据原约定独立确定期望值。
            # 这个请求看不到候选补丁，因而不能将补丁自身的输出当作标准答案。
            covered_failure = any(
                f["target"]
                and f["error"] == incident["error"]
                or incident["error"] == "ServiceError"
                and f["covered"]
                for f in base["failures"]
            )
            if spec["inputs"] and not covered_failure:
                original_context = context(before.decode("utf-8-sig"), frame)
                tests = [
                    (copy / "tests" / (m + ".py")).read_text(encoding="utf-8-sig")[:1650]
                    for m in spec["tests"][:2]
                ]
                oracle = expectation or {}
                if oracle.get("known") is not True or not oracle.get("verified_quote"):
                    oracle = await self.expected(original_context, tests, spec["inputs"][0])
                write_json(attempt / "expectation.json", oracle)
                if (
                    oracle.get("known") is not True
                    or "value" not in oracle
                    or not verified_quote(oracle.get("evidence"), (original_context, *tests))
                ):
                    return False, "原输入的期望结果缺少可核对的原文依据"
                spec["expected"] = oracle["value"]
                write_json(attempt / "checks.json", spec)
            target.write_bytes(after)
            result = await verify(copy, spec)
            write_json(attempt / "candidate.json", result)
            ok, note = passed(base, result, incident["error"])
            if not ok:
                return False, note
            if not await asyncio.to_thread(same_inputs, self.history.project, revisions):
                case.event("conflict", "验证期间源码或测试已更改，工作区保留当前版本。")
                return False, "验证输入已变化"
            for prior, state in self.history.cases():
                if (
                    prior.folder != case.folder
                    and state.get("file") == rel
                    and state["stage"] in {"applying", "installed", "booting", "rolling_back"}
                ):
                    return False, "该文件已有待启动核验的修复"
            return case.install(self.history.project), note
