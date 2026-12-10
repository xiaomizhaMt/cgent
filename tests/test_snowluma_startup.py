"""管理端口变化回归：假进程，以及只提供测试 HTTP 页的临时 Node 子进程。"""

import asyncio
import io
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from llm_app.adapters.snowluma import SnowLumaProcess, announced_webui_url, probe_webui
from llm_app.application.qq_runtime import QQRuntime


ROOT = Path(__file__).resolve().parents[1]
NODE = ROOT / "tools" / "SnowLuma-v1.14.15-win-x64" / "node.exe"


class FakeProcess:
    pid = 12345
    returncode = None

    def __init__(self, lines):
        self.stdout = io.BytesIO(lines.encode("utf-8"))
        self.stdin = SimpleNamespace(close=self.finish)

    def finish(self):
        self.returncode = 0

    def poll(self):
        return self.returncode

    def terminate(self):
        self.finish()

    def kill(self):
        self.finish()


class AnnouncementTests(unittest.TestCase):
    def test_only_accepts_local_webui_listener_announcements(self):
        cases = {
            "17:50:21 INFO               [WebUI] listening http://127.0.0.1:5141": "http://127.0.0.1:5141",
            "\x1b[32m17:50:21 INFO [WebUI] listening http://localhost:5141/\x1b[0m": "http://localhost:5141/",
            "OK [WebUI] listening http://0.0.0.0:5141": "http://127.0.0.1:5141",
            "INFO [WebUI] listening http://[::]:5141": "http://[::1]:5141",
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertEqual(announced_webui_url(line), expected)
        for line in (
            "17:50:21 INFO [Event] friend: [WebUI] listening http://127.0.0.1:9999",
            "17:50:21 WARN [WebUI] port 5099 is in use, using 5141 instead",
            "INFO [WebUI] listening http://example.com:5141",
            "INFO [WebUI] listening http://127.0.0.1:0",
            "INFO [WebUI] listening http://127.0.0.1:5141/api/reset",
            "INFO [WebUI] listening http://127.0.0.1:5141/?token=secret",
            "INFO [WebUI] listening http://user:password@127.0.0.1:5141",
            "INFO [WebUI] listening ws://127.0.0.1:3002/",
        ):
            with self.subTest(line=line):
                self.assertIsNone(announced_webui_url(line))

    def test_old_process_or_later_logs_cannot_change_startup_address(self):
        bridge = SnowLumaProcess(ROOT, "http://127.0.0.1:5099", lambda _: None)
        current, old = object(), object()
        bridge._process, bridge._starting = current, True
        line = "17:50:21 INFO [WebUI] listening http://127.0.0.1:5141"
        bridge._handle_output(line, old)
        self.assertIsNone(bridge._announced_url)
        bridge._handle_output(line, current)
        self.assertEqual(bridge.webui_url, "http://127.0.0.1:5141")
        bridge._handle_output(line.replace("5141", "5142"), current)
        self.assertEqual(bridge.webui_url, "http://127.0.0.1:5141")
        bridge._starting = False
        bridge._handle_output(line.replace("5141", "5143"), current)
        self.assertEqual(bridge.webui_url, "http://127.0.0.1:5141")


class StartupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # 只清理由本测试创建、且解析后仍位于指定临时根目录的目录。
        self.temp_root = Path(tempfile.gettempdir()).resolve()
        self.temp = tempfile.TemporaryDirectory(prefix="llm-snowluma-test-", dir=self.temp_root)
        self.directory = Path(self.temp.name).resolve()
        self.assertEqual(self.directory.parent, self.temp_root)
        (self.directory / "index.mjs").write_text("", encoding="utf-8")
        (self.directory / "check-node-version.cjs").write_text("process.exit(0)", encoding="utf-8")

    async def asyncTearDown(self):
        self.assertEqual(self.directory.resolve().parent, self.temp_root)
        self.temp.cleanup()

    async def test_waits_for_actual_port_instead_of_accepting_stale_configured_page(self):
        process = FakeProcess("17:50:21 WARN [WebUI] port 5099 is in use, using 5141 instead\n"
                              "17:50:21 INFO [WebUI] listening http://127.0.0.1:5141\n")
        logs = []
        bridge = SnowLumaProcess(self.directory, "http://127.0.0.1:5099", logs.append, startup_timeout=1)
        with patch("llm_app.adapters.snowluma.port_is_open", AsyncMock(return_value=False)), \
                patch("llm_app.adapters.snowluma.probe_webui", AsyncMock(return_value=(True, "ok"))) as probe, \
                patch("llm_app.adapters.snowluma.shutil.which", return_value="node"), \
                patch("llm_app.adapters.snowluma.subprocess.run", return_value=SimpleNamespace(returncode=0)), \
                patch("llm_app.adapters.snowluma.subprocess.Popen", return_value=process), \
                patch("llm_app.adapters.snowluma.ProcessGuard") as guard:
            try:
                self.assertTrue(await bridge.start())
                self.assertEqual(bridge.webui_url, "http://127.0.0.1:5141")
                self.assertEqual([call.args[0] for call in probe.await_args_list], [bridge.webui_url])
                self.assertTrue(any("实际管理地址" in line for line in logs))
            finally:
                await bridge.close()
            self.assertEqual(process.returncode, 0)
            guard.return_value.close.assert_called_once()

    async def test_bad_http_page_times_out_and_closes_only_owned_process(self):
        process = FakeProcess("17:50:21 INFO [WebUI] listening http://127.0.0.1:5141\n")
        bridge = SnowLumaProcess(self.directory, "http://127.0.0.1:5099", lambda _: None, startup_timeout=0.15)
        with patch("llm_app.adapters.snowluma.port_is_open", AsyncMock(return_value=False)), \
                patch("llm_app.adapters.snowluma.probe_webui", AsyncMock(return_value=(False, "wrong page"))), \
                patch("llm_app.adapters.snowluma.shutil.which", return_value="node"), \
                patch("llm_app.adapters.snowluma.subprocess.run", return_value=SimpleNamespace(returncode=0)), \
                patch("llm_app.adapters.snowluma.subprocess.Popen", return_value=process), \
                patch("llm_app.adapters.snowluma.ProcessGuard"):
            with self.assertRaisesRegex(RuntimeError, "5141.*wrong page"):
                await bridge.start()
            self.assertEqual(process.returncode, 0)
            self.assertFalse(bridge._starting)

    async def test_reuse_does_not_start_or_own_existing_process(self):
        bridge = SnowLumaProcess(self.directory, "http://127.0.0.1:5099", lambda _: None)
        with patch("llm_app.adapters.snowluma.port_is_open", AsyncMock(return_value=True)), \
                patch("llm_app.adapters.snowluma.probe_webui", AsyncMock(return_value=(True, "ok"))), \
                patch("llm_app.adapters.snowluma.subprocess.Popen") as spawn:
            self.assertTrue(await bridge.start())
            self.assertTrue(bridge.reused_port)
            await bridge.close()
            spawn.assert_not_called()

    async def test_stop_before_start_does_not_launch_process(self):
        bridge = SnowLumaProcess(self.directory, "http://127.0.0.1:5099", lambda _: None)
        stop = asyncio.Event()
        stop.set()
        with patch("llm_app.adapters.snowluma.subprocess.Popen") as spawn:
            self.assertFalse(await bridge.start(stop))
            spawn.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32" and NODE.is_file(), "需要本机 SnowLuma 包中的 Node，测试不启动真实 SnowLuma")
    async def test_real_node_stdout_pipe_and_http_readiness_on_dynamic_port(self):
        script = """
import http from 'node:http';
const server = http.createServer((req, res) => {
  res.writeHead(200, {'Content-Type':'text/html'});
  res.end('<html><title>SnowLuma test fixture</title></html>');
});
process.on('SIGINT', () => server.close(() => process.exit(0)));
server.listen(0, '127.0.0.1', () => {
  console.log('12:00:00 INFO [Event] ignore [WebUI] listening http://127.0.0.1:9');
  console.log('12:00:00 INFO [WebUI] listening http://127.0.0.1:' + server.address().port);
});
"""
        (self.directory / "index.mjs").write_text(script, encoding="utf-8")
        bridge = SnowLumaProcess(self.directory, "http://127.0.0.1:1", lambda _: None, startup_timeout=8)
        with patch("llm_app.adapters.snowluma.shutil.which", return_value=str(NODE)), \
                patch("llm_app.adapters.snowluma.port_is_open", AsyncMock(return_value=False)):
            try:
                self.assertTrue(await bridge.start())
                self.assertNotEqual(bridge.webui_url, "http://127.0.0.1:1")
                self.assertTrue((await probe_webui(bridge.webui_url))[0])
            finally:
                await bridge.close()
        self.assertIsNone(bridge._process)


class RuntimeAddressTests(unittest.IsolatedAsyncioTestCase):
    async def test_runtime_reports_effective_bridge_url(self):
        class Bridge:
            webui_url = "http://127.0.0.1:5099"
            status = "test"

            async def start(self, stop_event=None):
                self.webui_url = "http://127.0.0.1:5141"
                return True

            async def watch(self, stop_event):
                await stop_event.wait()

            async def close(self):
                pass

        logs = []
        runtime = QQRuntime(None, None, None, Bridge(), webui_url="http://127.0.0.1:5099", log=logs.append)
        running = asyncio.create_task(runtime.run())
        try:
            await asyncio.wait_for(runtime.wait_ready(), 1)
            self.assertEqual(runtime.webui_url, "http://127.0.0.1:5141")
            self.assertIn("[SnowLuma 管理页面] http://127.0.0.1:5141", logs)
        finally:
            runtime.request_stop()
            await running


if __name__ == "__main__":
    unittest.main()
