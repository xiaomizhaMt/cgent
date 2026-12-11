import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import assistant
import config
from llm_app.adapters.assistant_store import DesktopStore
from llm_app.adapters.provider_route import ProviderRoute
from llm_app.adapters.source_history import SourceHistory, digest, read_json
from llm_app.contracts import ModelReply
from llm_app.desktop_controller import Controller
from llm_app.repair_patch import candidate

SOURCE = '''def mean_duration(samples):
    """空采样返回零，其他情况返回算术平均值。"""
    return sum(samples) / len(samples)
'''
RELATIVE = "llm_app/sample_stats.py"
FIX = {
    "action": "patch",
    "file": RELATIVE,
    "reason": "空采样时分母为零，应遵守函数的零值约定。",
    "old": "return sum(samples) / len(samples)",
    "new": "return sum(samples) / len(samples) if samples else 0",
}
TEST = """import unittest
from llm_app.sample_stats import mean_duration
class NumericTests(unittest.TestCase):
    def test_existing_fraction(self):
        self.assertEqual(mean_duration([2, 3]), 2.5)
"""


@lru_cache
def sandbox_available():
    if os.name != "nt":
        return bool(shutil.which("bwrap"))
    try:
        return (
            subprocess.run(
                ["wsl.exe", "-d", "Ubuntu", "--exec", "/usr/bin/test", "-x", "/usr/bin/bwrap"],
                capture_output=True,
                check=False,
                timeout=12,
                creationflags=subprocess.CREATE_NO_WINDOW,
            ).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


class AutoRepair(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / RELATIVE
        self.file.parent.mkdir()
        self.file.with_name("__init__.py").touch()
        self.file.write_bytes(SOURCE.encode())
        tests = self.root / "tests"
        tests.mkdir()
        (tests / "test_stats.py").write_text(TEST, encoding="utf8")
        cfg = SimpleNamespace(**{k: v for k, v in vars(config).items() if k.isupper()})
        cfg.PROJECT_DIR = self.root
        cfg.SNOWLUMA_DIR = self.root / "unused"
        self.app = Controller(cfg, no_qq=True, store=DesktopStore(self.root / ".assistant-runtime"))
        self.monitor = self.app.faults
        self.addAsyncCleanup(self.monitor.stop)
        namespace = {"__name__": "llm_app.sample_stats"}
        exec(compile(SOURCE, str(self.file), "exec"), namespace)
        self.fail = namespace["mean_duration"]

    def model(self, *plans):
        mock = AsyncMock()
        plans = iter(plans)

        def answer(messages, options):
            if options.purpose == "repair_expectation":
                self.assertNotIn(FIX["new"], messages[-1]["content"])
                plan = {"known": True, "value": 0, "evidence": "空采样返回零"}
            else:
                plan = next(plans)
            return ModelReply(json.dumps(plan, ensure_ascii=False), "", 0)

        mock.generate.side_effect = answer
        self.app.session.started = True
        self.app.session.service = mock
        return mock

    def fault(self):
        try:
            self.fail([])
        except ZeroDivisionError as exc:
            self.monitor.notice("统计后台", exc)

    def only(self):
        cases = list(self.monitor.history.cases())
        self.assertEqual(len(cases), 1)
        return cases[0][0]

    async def test_worker_captures_and_persists_when_local_model_is_offline(self):
        self.app.log("上一步加载统计组件")
        self.app.logs.append("Authorization: Bearer secret-fixture")
        self.fault()
        self.fault()
        case = self.only()
        self.assertEqual(case.state["stage"], "waiting_model")
        data = (case.folder / "incident.json").read_text(encoding="utf8")
        self.assertIn("上一步加载统计组件", data)
        self.assertNotIn("secret-fixture", data)
        self.assertEqual(json.loads(data)["replay"], {"samples": []})
        reopened = Controller(self.app.cfg, no_qq=True, store=self.app.store)
        self.assertEqual(len(reopened.faults.queue), 1)
        self.app.session.started = True
        model = self.model(
            {"action": "inspect", "target": "logs", "reason": "核对日志"},
            {"action": "report", "reason": "需要更多运行证据"},
        )
        self.monitor.start()
        await self.monitor.task
        self.assertEqual(case.state["stage"], "reported")
        self.assertEqual(
            {call.args[1].purpose for call in model.generate.await_args_list},
            {"fault_repair", "repair_expectation"},
        )

    async def test_uncaught_task_triggers_real_isolated_source_repair(self):
        if not sandbox_available():
            self.skipTest("需要离线 bubblewrap 验证器")
        model = self.model(FIX)

        async def worker():
            self.fail([])

        task = asyncio.create_task(worker())
        self.monitor.watch(task, "采样后台")
        await asyncio.gather(task, return_exceptions=True)
        await self.monitor.task
        case = self.only()
        self.assertEqual(case.state["stage"], "installed", case.state)
        self.assertEqual(model.generate.await_count, 2)
        folder = case.folder / "attempt-1"
        self.assertEqual((folder / "before.py").read_bytes(), SOURCE.encode())
        self.assertEqual((folder / "after.py").read_bytes(), self.file.read_bytes())
        self.assertIn("if samples else 0", (folder / "change.diff").read_text())
        self.assertEqual(read_json(folder / "baseline.json")["probes"][0]["error"], "ZeroDivisionError")
        self.assertTrue(read_json(folder / "candidate.json")["covered"])
        self.assertEqual(read_json(folder / "candidate.json")["failures"], [])
        reopened = SourceHistory(self.root, self.app.store.root)
        self.assertEqual(len(reopened.begin_boot()), 1)
        # 模拟未到就绪检查就退出；下一次启动在导入业务模块前恢复原件。
        self.assertEqual(reopened.begin_boot(), [])
        self.assertEqual(case.state["stage"], "rolled_back")
        self.assertEqual(self.file.read_bytes(), SOURCE.encode())

    async def test_existing_regression_blocks_install_and_keeps_candidate_for_review(self):
        if not sandbox_available():
            self.skipTest("需要离线 bubblewrap 验证器")
        self.model({**FIX, "new": "return 0"}, {"action": "report", "reason": "现有正常输入未通过"})
        self.fault()
        await self.monitor.task
        case = self.only()
        self.assertEqual(case.state["stage"], "reported")
        self.assertEqual(self.file.read_bytes(), SOURCE.encode())
        folder = case.folder / "attempt-1"
        self.assertTrue(read_json(folder / "candidate.json")["failures"])
        self.assertTrue((folder / "change.diff").is_file())

    async def test_log_without_trace_can_search_and_verify_against_existing_test(self):
        if not sandbox_available():
            self.skipTest("需要离线 bubblewrap 验证器")
        test = self.root / "tests/test_stats.py"
        test.write_text(
            TEST + "    def test_empty(self):\n        self.assertEqual(mean_duration([]), 0)\n",
            encoding="utf8",
        )
        self.model(
            {"action": "search", "query": "def mean_duration", "reason": "定位日志中的统计函数"}, FIX
        )
        self.app.logs.append("采样异常，mean_duration 空样本统计失败")
        self.monitor.notice("服务日志")
        await self.monitor.task
        self.assertEqual(self.only().state["stage"], "installed", self.only().state)

    async def test_wrong_but_non_crashing_value_is_rejected(self):
        if not sandbox_available():
            self.skipTest("需要离线 bubblewrap 验证器")
        self.model({**FIX, "new": FIX["new"][:-1] + "47"}, {"action": "report", "reason": "原输入结果不符"})
        self.fault()
        await self.monitor.task
        case = self.only()
        result = read_json(case.folder / "attempt-1" / "candidate.json")
        self.assertFalse(result["probes"][0]["matches_expected"])
        self.assertEqual(self.file.read_bytes(), SOURCE.encode())

    async def test_missing_sandbox_is_reported_without_a_host_execution_fallback(self):
        self.model(FIX)
        with patch(
            "llm_app.desktop_faults.verify",
            AsyncMock(side_effect=FileNotFoundError("bubblewrap unavailable")),
        ):
            self.fault()
            await self.monitor.task
        self.assertEqual(self.only().state["stage"], "reported")
        self.assertEqual(self.file.read_bytes(), SOURCE.encode())
        local = object()
        self.assertIs(
            ProviderRoute(local, SimpleNamespace(remote=object(), allow_private=True)).for_task(
                "fault_repair"
            ),
            local,
        )

    def test_crash_during_install_and_conflicting_edits(self):
        history = self.monitor.history
        case = history.create({"fingerprint": "local-test"})
        before = self.file.read_bytes()
        after = before.replace(b"sum(samples)", b"sum(samples) + 0")
        case.attempt(1, RELATIVE, before, after, "test")
        case.event("applying", "interrupted")
        self.file.write_bytes(after)
        history.begin_boot()
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(case.state["stage"], "rolled_back")
        case.install(self.root)
        manual = after + b"# manual\n"
        self.file.write_bytes(manual)
        self.assertFalse(case.rollback(self.root, "test"))
        self.assertEqual(case.state["current"], digest(manual))
        self.assertEqual(self.file.read_bytes(), manual)

    def test_desktop_entry_restores_patch_when_window_cannot_start(self):
        history = self.monitor.history
        case = history.create({"fingerprint": "boot-test"})
        before = self.file.read_bytes()
        after = before.replace(b"/ len(samples)", b"/ max(1, len(samples))")
        case.attempt(1, RELATIVE, before, after, "isolated repair")
        self.assertTrue(case.install(self.root))
        with (
            patch.object(assistant, "__file__", str(self.root / "assistant.py")),
            patch.object(config, "PROJECT_DIR", self.root),
            patch.object(config, "SNOWLUMA_DIR", self.root / "unused"),
            patch(
                "llm_app.presentation.desktop_host.run_window",
                side_effect=RuntimeError("window unavailable"),
            ),
            self.assertRaisesRegex(RuntimeError, "window unavailable"),
        ):
            assistant.main(["--no-qq"])
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(case.state["stage"], "rolled_back")
        self.assertTrue((case.folder / "attempt-1/change.diff").is_file())

    def test_patch_scope_does_not_accept_a_new_capability_or_module_statement(self):
        frame = {"function": "mean_duration", "line": 3}
        for change in ("return open('some-file').read()", "return 0\n\nx = 5"):
            with self.assertRaises(ValueError):
                candidate(RELATIVE, SOURCE.encode(), frame, {**FIX, "new": change})
        with self.assertRaises(ValueError):
            candidate("llm_app/adapters/source_history.py", SOURCE.encode(), frame, FIX)
