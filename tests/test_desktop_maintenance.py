import json
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import config
from llm_app.adapters.assistant_store import DesktopStore
from llm_app.adapters.conversation_store import ConversationJournal
from llm_app.desktop_controller import Controller
from llm_app.desktop_maintenance import maintenance_request


class Maintenance(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        cfg = SimpleNamespace(**{k: v for k, v in vars(config).items() if k.isupper()})
        cfg.PROJECT_DIR = self.root
        cfg.MODELS_DIR = self.root / "models"
        cfg.MODEL_FILE = "old/chat.gguf"
        cfg.SNOWLUMA_DIR = self.root / "unused"
        self.cfg = cfg
        self.store = DesktopStore(self.root / "state")
        self.app = Controller(cfg, store=self.store, no_qq=True)
        self.prefs = self.root / "config.local.json"
        self.prefs.write_text('{"keep": true}', encoding="utf8")

    def model_file(self, folder):
        path = self.cfg.MODELS_DIR / folder / "chat.gguf"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"GGUF\x03\x00\x00\x00")
        return path

    async def test_offline_chat_verifies_model_before_saving(self):
        self.model_file("new")
        trial = AsyncMock()
        with patch("llm_app.desktop_models.LlamaCppBackend", return_value=trial):
            trial.generate.side_effect = RuntimeError("fixture failure")
            failed = await self.app.execute("turn", {"text": "修复模型路径"})
            self.assertIn("原路径设置保留", failed["message"])
            self.assertEqual(self.cfg.MODEL_FILE, "old/chat.gguf")
            self.assertEqual(self.prefs.read_text(), '{"keep": true}')
            trial.generate.side_effect = None
            fixed = await self.app.execute("turn", {"text": "修复模型路径"})
            self.assertIn("验证通过", fixed["message"])
            self.assertEqual(self.cfg.MODEL_FILE, "new/chat.gguf")
            saved = json.loads(self.prefs.read_bytes())
            self.assertTrue(saved["keep"])
            self.assertEqual(saved["model_profile"]["MODEL_FILE"], "new/chat.gguf")
            self.assertEqual(trial.close.await_count, 2)
        self.assertIn(
            "模型",
            (await self.app.execute("turn", {"text": "查看修复记录"}))["message"],
        )

    async def test_ambiguous_gguf_and_concurrent_settings_are_preserved(self):
        self.model_file("one")
        second = self.model_file("two")
        with patch("llm_app.desktop_models.LlamaCppBackend") as backend:
            result = await self.app.maintenance.model(True)
            self.assertIn("2 个同名候选", result)
            backend.assert_not_called()
            second.unlink()
            trial = AsyncMock()
            backend.return_value = trial

            async def edit(*_):
                self.prefs.write_text('{"myEdit":true}', encoding="utf8")

            trial.generate.side_effect = edit
            result = await self.app.maintenance.model(True)
            self.assertIn("原路径设置保留", result)
            self.assertEqual(self.prefs.read_text(), '{"myEdit":true}')
            self.assertEqual(self.cfg.MODEL_FILE, "old/chat.gguf")

    async def test_start_recovers_missing_model_without_an_editor(self):
        self.model_file("new")
        self.app.session.start = AsyncMock(
            side_effect=[FileNotFoundError("missing GGUF"), None]
        )
        with (
            patch("llm_app.desktop_models.LlamaCppBackend", return_value=AsyncMock()),
            patch.object(self.app.mail, "start"),
            patch.object(self.app.recovery, "start"),
            patch.object(self.app.schedules, "start"),
        ):
            await self.app.start()
        self.assertEqual(self.app.session.start.await_count, 2)
        self.assertEqual(self.cfg.MODEL_FILE, "new/chat.gguf")

    async def test_index_repair_checks_sources_and_excludes_private_text(self):
        journal = self.app.journal
        normal = journal.append("answer", "项目蓝色标签", "now")
        private = journal.append("user", "私有输入材料", "now", contextual=False)
        secret = journal.append("user", "token=fixture1234567", "now")
        with journal._db() as db:
            db.execute("DELETE FROM recall_index WHERE rowid=?", (normal,))
            db.execute(
                "INSERT INTO recall_index(rowid,terms) VALUES(?,?)",
                (private, "应该移除"),
            )
        check = await self.app.maintenance.memory(False)
        self.assertIn("2 条差异", check)
        result = await self.app.execute("turn", {"text": "修复记忆检索"})
        self.assertIn("重建并核验", result["message"])
        with journal._db() as db:
            self.assertEqual(
                [r[0] for r in db.execute("SELECT rowid FROM recall_index")], [normal]
            )
            self.assertTrue(
                db.execute("SELECT 1 FROM messages WHERE id=?", (secret,)).fetchone()
            )
        self.assertEqual(journal.check_recall_index(), 0)

    async def test_failed_index_rebuild_rolls_back_and_records_survive_restart(self):
        journal = self.app.journal
        row = journal.append("user", "需要保留原文", "today")
        with journal._db() as db:
            db.execute("UPDATE recall_index SET terms='old' WHERE rowid=?", (row,))
        original_db = journal._db

        @contextmanager
        def reject_write():
            with original_db() as db:

                def authorize(action, table, *_):
                    return (
                        sqlite3.SQLITE_DENY
                        if action == sqlite3.SQLITE_INSERT and table == "recall_index"
                        else sqlite3.SQLITE_OK
                    )

                db.set_authorizer(authorize)
                yield db

        with patch.object(journal, "_db", reject_write):
            result = await self.app.maintenance.memory(True)
        self.assertIn("事务未提交", result)
        with journal._db() as db:
            self.assertEqual(
                db.execute("SELECT terms FROM recall_index").fetchone()[0], "old"
            )
            self.assertEqual(
                db.execute("SELECT text FROM messages WHERE id=?", (row,)).fetchone()[
                    0
                ],
                "需要保留原文",
            )
            db.execute("DROP TABLE recall_index")
        self.assertEqual(ConversationJournal(self.store.root).check_recall_index(), 0)
        reopened = Controller(self.cfg, store=self.store, no_qq=True)
        self.assertIn("事务未提交", reopened.maintenance.latest("记忆检索"))

    async def test_failed_browser_trial_closes_candidate_and_retains_old_session(self):
        b = self.app.tools.browser
        b.driver = AsyncMock()
        b.browser = Mock()
        b.browser.is_connected.return_value = False
        original = b.driver, b.browser
        driver = AsyncMock()
        browser = driver.chromium.launch.return_value
        context = browser.new_context.return_value
        context.set_default_timeout = Mock()
        context.new_page.return_value.title.side_effect = RuntimeError("fixture")
        api = Mock()
        api.start = AsyncMock(return_value=driver)
        with patch(
            "llm_app.adapters.assistant_browser.async_playwright", return_value=api
        ):
            msg = await self.app.maintenance.browser("修复浏览器", True, explicit=True)
            self.assertIn("核验失败", msg)
            browser.close.assert_awaited_once()
            driver.stop.assert_awaited_once()
            self.assertEqual((b.driver, b.browser), original)
            context.new_page.return_value.title.side_effect = None
            msg = await self.app.maintenance.browser("修复浏览器", True, explicit=True)
            self.assertIn("通过", msg)
            original[0].stop.assert_awaited_once()

    def test_diagnostic_routes_are_scoped_to_local_owner_requests(self):
        self.assertEqual(maintenance_request("Cgent 自检"), ("all", "diagnose"))
        self.assertEqual(maintenance_request("帮我修复 Chrome"), ("browser", "repair"))
        self.assertIsNone(maintenance_request("帮我用浏览器找一下附近的门店"))
        self.assertIsNone(maintenance_request("发给 QQ 10001：修复 Cgent"))
        self.assertEqual(
            maintenance_request("浏览器打不开，帮我处理一下"), ("browser", "choose")
        )
