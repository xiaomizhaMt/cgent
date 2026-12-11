import asyncio
import copy
import json
import socket
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from websockets.asyncio.server import serve

import config
from llm_app.adapters import onebot_ports
from llm_app.adapters.assistant_store import DesktopStore
from llm_app.application.desktop_intent import qq_support_intent
from llm_app.desktop_controller import Controller


def write_account(root, uid, http, ws):
    folder = root / "config"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"onebot_{uid}.json"
    path.write_text(
        json.dumps(
            {
                "otherOptions": {"whitelist": [10002], "label": "原配置"},
                "networks": {
                    "httpServers": [
                        {
                            "host": "127.0.0.1",
                            "port": http,
                            "accessToken": "http-fixture",
                        }
                    ],
                    "wsServers": [
                        {
                            "host": "127.0.0.1",
                            "port": ws,
                            "path": "/qq",
                            "accessToken": "ws-fixture",
                        }
                    ],
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf8",
    )
    return path


def endpoint(port):
    return 10001, f"ws://127.0.0.1:{port}/qq"


class PortEvidence(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = write_account(self.root, 10001, 3000, 3001)
        self.other = write_account(self.root, 10002, 18880, 19001)
        self.probe = lambda p: {3000: 10013, 3001: 10013, 18881: 10048}.get(p, 0)

    def plan(self, **overrides):
        checks = {
            "excluded": {3000, 3001, 18882},
            "probe": self.probe,
            "listening": lambda p: False,
        }
        return onebot_ports.plan_account_ports(
            self.root, endpoint(3001), **(checks | overrides)
        )

    def test_only_selected_loopback_ports_change_and_repair_is_idempotent(self):
        original = self.path.read_bytes()
        other = self.other.read_bytes()
        plan = self.plan()
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(
            [(m.old, m.new) for m in plan.moves], [(3000, 18883), (3001, 18884)]
        )
        updated, _ = onebot_ports.apply_account_ports(
            self.root, endpoint(3001), plan, probe=self.probe
        )
        self.assertEqual(updated, endpoint(18884))
        expected = json.loads(original)
        expected["networks"]["httpServers"][0]["port"] = 18883
        expected["networks"]["wsServers"][0]["port"] = 18884
        self.assertEqual(json.loads(self.path.read_bytes()), expected)
        self.assertEqual(self.other.read_bytes(), other)
        saved = self.path.read_bytes()
        self.assertEqual(
            onebot_ports.repair_account_ports(
                self.root, updated, excluded={3000, 3001}, probe=self.probe
            ),
            (updated, []),
        )
        self.assertEqual(self.path.read_bytes(), saved)

    def test_exclusion_and_bind_denial_and_no_listener_are_all_required(self):
        for options in (
            {"excluded": set()},
            {"probe": lambda _: 10048},
            {"listening": lambda _: True},
        ):
            with self.subTest(options=options):
                self.assertFalse(self.plan(**options).moves)
        current = json.loads(self.path.read_bytes())
        for section in current["networks"].values():
            section[0]["host"] = "0.0.0.0"
        self.path.write_text(json.dumps(current), encoding="utf8")
        self.assertFalse(self.plan().moves)

    def test_raced_config_account_and_port_are_rejected_before_write(self):
        plan = self.plan()
        for account, probe in [
            (endpoint(9999), self.probe),
            (endpoint(3001), lambda _: 10048),
        ]:
            original = self.path.read_bytes()
            with self.assertRaises(ValueError):
                onebot_ports.apply_account_ports(self.root, account, plan, probe=probe)
            self.assertEqual(self.path.read_bytes(), original)
        changed = self.path.read_bytes() + b"\n"
        self.path.write_bytes(changed)
        with self.assertRaisesRegex(ValueError, "变化"):
            onebot_ports.apply_account_ports(
                self.root, endpoint(3001), plan, probe=self.probe
            )
        self.assertEqual(self.path.read_bytes(), changed)


class DesktopRepair(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        # 系统分配测试源端口，所有 QQ/模型数据与真实安装隔离。
        with socket.socket() as a, socket.socket() as b, socket.socket() as ui:
            for sock in (a, b, ui):
                sock.bind(("127.0.0.1", 0))
            self.http, self.ws, ui_port = (sock.getsockname()[1] for sock in (a, b, ui))
        self.cfg = SimpleNamespace(
            **{k: v for k, v in vars(config).items() if k.isupper()}
        )
        self.cfg.PROJECT_DIR = self.root
        self.cfg.SNOWLUMA_DIR = self.root / "bridge"
        self.cfg.SNOWLUMA_WEBUI_URL = f"http://127.0.0.1:{ui_port}"
        self.cfg.EXPECTED_SELF_ID, self.cfg.ONEBOT_WS_URL = endpoint(self.ws)
        self.cfg.ONEBOT_TOKEN_SOURCE = "snowluma"
        self.cfg.AUTO_START_SNOWLUMA = True
        self.path = write_account(self.cfg.SNOWLUMA_DIR, 10001, self.http, self.ws)
        self.store = DesktopStore(self.root / "state")
        self.store.save(
            "preferences",
            {
                "account": 10001,
                "endpoint": endpoint(self.ws)[1],
                "qq_account_mode": "pinned",
                "auto_reply": True,
            },
        )
        self.app = Controller(self.cfg, store=self.store)
        self.session = self.app.session
        self.session.started = True
        self.addAsyncCleanup(self.session.stop)
        self.blocked = False
        self.actions = []
        self.login_id = 10001
        self.starts = []
        self.stops = []
        self.assertEqual(self.app.account, endpoint(self.ws))
        self.migrated = asyncio.Event()
        real_probe = onebot_ports.probe_bind

        def probe(port):
            if self.blocked and port in {self.http, self.ws}:
                return 10013
            return real_probe(port)

        self.enterContext(patch.object(onebot_ports, "probe_bind", probe))
        self.enterContext(
            patch.object(
                onebot_ports,
                "excluded_tcp_ports",
                lambda: {self.http, self.ws} if self.blocked else set(),
            )
        )

    async def onebot(self, sock):
        async for raw in sock:
            call = json.loads(raw)
            action = call["action"]
            self.actions.append(action)
            data = {
                "get_login_info": {"user_id": self.login_id},
                "get_status": {"online": True, "good": True},
            }[action]
            await sock.send(
                json.dumps(
                    {"status": "ok", "retcode": 0, "echo": call["echo"], "data": data}
                )
            )

    def launch(self):
        fixture = self

        class Bridge:
            def __init__(self, directory, webui_url, *args, **kwargs):
                self.webui_url = webui_url
                self.owns_running_process = False
                self.server = None

            async def start(self, _stop):
                port = json.loads(fixture.path.read_bytes())["networks"]["wsServers"][
                    0
                ]["port"]
                self.server = await serve(fixture.onebot, "127.0.0.1", port)
                self.owns_running_process = True
                fixture.starts.append(port)
                if port != fixture.ws:
                    fixture.migrated.set()
                return True

            async def watch(self, stop):
                await stop.wait()

            async def close(self):
                if self.server:
                    self.server.close()
                    await self.server.wait_closed()
                if self.owns_running_process:
                    fixture.stops.append(self)
                self.owns_running_process = False

        self.enterContext(patch("llm_app.adapters.snowluma.SnowLumaProcess", Bridge))
        self.session.qq_task = asyncio.create_task(
            self.session._maintain_qq(self.app.account, True, True)
        )

    async def assert_recovered(self):
        await asyncio.wait_for(self.migrated.wait(), 12)
        await asyncio.wait_for(self.session.qq_verified.wait(), 5)
        self.assertEqual(self.session.identity()[0], 10001)
        self.assertTrue(self.app.auto_reply and self.session.qq.chat.enabled)
        self.assertEqual(
            self.store.load("preferences", {})["endpoint"], self.app.account[1]
        )
        self.assertEqual(set(self.actions), {"get_login_info", "get_status"})
        result = (await self.app.turn("修复 QQ 连接"))["message"]
        self.assertIn("已核验在线", result)
        self.assertIn(f"WS {self.ws} → {self.starts[-1]}", result)
        self.assertNotIn("fixture", result)

    async def test_repair_before_managed_bridge_starts(self):
        self.blocked = True
        self.launch()
        await self.assert_recovered()
        self.assertEqual(len(self.starts), 1)

    async def test_live_disconnect_recovers_without_a_user_command(self):
        self.launch()
        await asyncio.wait_for(self.session.qq_verified.wait(), 8)
        self.assertEqual(self.starts, [self.ws])
        self.blocked = True
        server = self.session.qq.bridge.server
        server.close()
        await server.wait_closed()
        await self.assert_recovered()
        self.assertEqual(len(self.starts), 2)
        self.assertEqual(len(self.stops), 1)

    async def test_wrong_login_restores_ports_and_preferences_without_another_repair(
        self,
    ):
        self.blocked = True
        self.login_id = 10002
        self.app.qq_repair.verification_timeout = 1
        original = json.loads(self.path.read_bytes())
        self.launch()
        await asyncio.wait_for(self.migrated.wait(), 10)
        async with asyncio.timeout(6):
            while self.app.qq_repair.state.get("stage") != "reverted":
                await asyncio.sleep(0.05)
        self.assertEqual(json.loads(self.path.read_bytes()), original)
        self.assertEqual(self.app.account, endpoint(self.ws))
        self.assertEqual(
            self.store.load("preferences", {})["endpoint"], endpoint(self.ws)[1]
        )
        self.assertFalse(self.session.qq_verified.is_set())
        self.assertTrue(self.app.auto_reply)
        report = (await self.app.turn("查看上次修复记录"))["message"]
        self.assertIn("已回退", report)
        self.assertFalse(await self.app.qq_repair.prepare(lambda: True))
        self.assertNotIn("fixture", str(self.store.load("qq-port-recovery", {})))

    async def test_resume_interrupted_repair_preserves_intervening_edits(self):
        self.blocked = True
        self.assertTrue(await self.app.qq_repair.prepare(lambda: True))
        changed = json.loads(self.path.read_bytes())
        changed["otherOptions"]["label"] = "本人后来编辑"
        self.path.write_text(json.dumps(changed), encoding="utf8")
        reopened = Controller(self.cfg, store=self.store)
        self.assertTrue(reopened.qq_repair.pending)
        self.assertTrue(reopened.qq_repair.rollback("核验未完成"))
        saved = json.loads(self.path.read_bytes())
        self.assertEqual(saved["otherOptions"]["label"], "本人后来编辑")
        self.assertEqual(saved["networks"]["wsServers"][0]["port"], self.ws)

    async def test_rollback_keeps_a_manually_replaced_port_and_reports_conflict(self):
        self.blocked = True
        self.assertTrue(await self.app.qq_repair.prepare(lambda: True))
        settings = json.loads(self.path.read_bytes())
        settings["networks"]["wsServers"][0]["port"] = 17778
        manual = json.dumps(settings).encode()
        self.path.write_bytes(manual)
        self.assertFalse(self.app.qq_repair.rollback("核验未完成"))
        self.assertEqual(self.path.read_bytes(), manual)
        self.assertIn("回退未完成", self.app.maintenance.latest("QQ"))

    async def test_diagnosis_model_selection_and_external_instance(self):
        self.blocked = True
        self.cfg.AUTO_START_SNOWLUMA = False
        original = self.path.read_bytes()
        self.session.editor = SimpleNamespace(suggest_control=AsyncMock(return_value=1))
        with patch.object(self.session, "request_qq_check") as wake:
            info = (await self.app.turn("先不要修复，只检查 QQ 端口"))["message"]
            self.assertIn(f"WS {self.ws}", info)
            wake.assert_not_called()
            info = (await self.app.turn("QQ 又连不上了，帮我处理一下"))["message"]
            wake.assert_called_once()
            self.assertIn("外部", info)
            self.session.editor.suggest_control.assert_awaited_once()
            self.session.editor.suggest_control.side_effect = ValueError(
                "invalid selection"
            )
            await self.app.turn("QQ 又连不上了，帮我处理一下")
            self.assertEqual(wake.call_count, 1)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(self.session.qq_verified.is_set())

    async def test_lost_ownership_and_stale_preference(self):
        self.blocked = True
        self.session.qq = SimpleNamespace(
            bridge=SimpleNamespace(owns_running_process=False)
        )
        original = self.path.read_bytes()
        self.assertFalse(await self.session._on_qq_unavailable(self.session.qq))
        self.session.qq = None
        self.assertFalse(await self.app.qq_repair.prepare(lambda: False))
        self.assertEqual(self.path.read_bytes(), original)
        changed = copy.deepcopy(json.loads(original))
        changed["networks"]["wsServers"][0]["port"] = 17777
        self.path.write_text(json.dumps(changed), encoding="utf8")
        restored = Controller(self.cfg, store=self.store)
        self.assertEqual(restored.account, endpoint(17777))
        self.assertTrue(restored.qq_pinned and restored.auto_reply)

    def test_unrelated_chat_and_quoted_instructions_are_not_repair_requests(self):
        for text in (
            "发给 QQ 10001：修复QQ连接",
            "查看QQ聊天记录，我想找端口冲突的那条",
            "如何写一天QQ工作日志",
        ):
            self.assertIsNone(qq_support_intent(text))
        self.assertEqual(qq_support_intent("为什么QQ连不上？"), "diagnose")
