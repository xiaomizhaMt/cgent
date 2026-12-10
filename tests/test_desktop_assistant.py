"""桌面关键边界。文件/预设只写临时目录，QQ、微信与系统设置不产生真实副作用。"""

import base64
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from docx import Document
from PIL import Image

from llm_app.adapters.local_files import LocalFiles
from llm_app.adapters.vision import decode_image
from llm_app.adapters.llama_presets import LlamaPresets
from llm_app.adapters.instance_lock import InstanceLock
from llm_app.adapters.user_settings import WindowsSettings
from llm_app.adapters.wechat_desktop import eligible, WeChatDesktop
from llm_app.adapters.windows_desktop import Window
from llm_app.adapters.assistant_store import DesktopStore
from llm_app.application.desktop import ConfirmedOutbox
from llm_app.application.desktop_intent import dispatch, setting_request
from llm_app.desktop_controller import Controller
from llm_app.desktop_models import ModelPanel
from llm_app.model_preferences import model_profile
from llm_app.contracts import ChatTarget
import config


class FileBehavior(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.files = LocalFiles()
        self.files.select(self.root)

    def test_tree_scope_and_preserve_encoding(self):
        a = self.root / "sub"
        a.mkdir()
        p = a / "笔记.md"
        p.write_bytes(b"\xef\xbb\xbfone\r\ntwo\r\n")
        self.assertTrue(self.files.listing()["entries"][0]["dir"])
        doc = self.files.open(self.files.resolve("sub/笔记.md"))
        self.files.save(doc, p, "one\n三\n", overwrite=True)
        self.assertEqual(p.read_bytes(), b"\xef\xbb\xbfone\r\n" + "三\r\n".encode())
        with self.assertRaises(ValueError):
            self.files.resolve("../elsewhere")

    def test_preexisting_or_changed_file_never_overwritten_by_stale_draft(self):
        p = self.root / "a.txt"
        p.write_text("one", encoding="utf8")
        d = self.files.open(p)
        p.write_text("external", encoding="utf8")
        with self.assertRaises(ValueError):
            self.files.save(d, p, "two", overwrite=True)
        with self.assertRaises(FileExistsError):
            self.files.save(None, p, "two")
        self.assertEqual(p.read_text(), "external")

    def test_word_selected_paragraph_preserves_other_structure(self):
        p = self.root / "old.docx"
        out = self.root / "new.docx"
        doc = Document()
        doc.add_heading("标题", level=1)
        doc.add_paragraph("原文")
        doc.add_table(1, 1).cell(0, 0).text = "保留表格"
        doc.save(p)
        data = self.files.open(p)
        self.files.save(data, out, "修改结果", paragraph=1)
        self.assertEqual(Document(p).paragraphs[1].text, "原文")
        updated = Document(out)
        self.assertEqual(updated.paragraphs[0].style.name, "Heading 1")
        self.assertEqual(updated.paragraphs[1].text, "修改结果")
        self.assertEqual(updated.tables[0].cell(0, 0).text, "保留表格")

    def test_image_is_decoded_to_real_pixels_and_bounded(self):
        buf = BytesIO()
        Image.new("RGB", (1800, 900), "blue").save(buf, "JPEG")
        img = decode_image("sample.jpg", base64.b64encode(buf.getvalue()).decode())
        with Image.open(BytesIO(img.pixels)) as cooked:
            self.assertEqual(cooked.size, (1536, 768))
            self.assertGreater(cooked.getpixel((100, 100))[2], 230)
        self.assertTrue(img.preview.startswith("data:image/jpeg;base64,"))
        with self.assertRaises(ValueError):
            decode_image("x", "A" * (16 * 1024 * 1024 + 1))

    def test_single_receiver_lock_released_on_exit(self):
        with InstanceLock(self.root, "onebot"):
            with self.assertRaises(RuntimeError), InstanceLock(self.root, "onebot"):
                pass
        with InstanceLock(self.root, "onebot"):
            pass


class Actions(unittest.IsolatedAsyncioTestCase):
    async def test_outbox_exact_account_target_once_and_no_dry_run_send(self):
        g = Mock()
        g.identity.return_value = (10001, 1)
        g.send = AsyncMock(return_value="receipt")
        o = ConfirmedOutbox(g, lambda t: t.number == 20002, limit=100, dry_run=False)
        d = o.prepare("private", 20002, "hi")
        self.assertEqual(await o.confirm(d), "receipt")
        g.send.assert_awaited_once_with(ChatTarget("private", 20002), "hi")
        with self.assertRaises(ValueError):
            await o.confirm(d)
        d = o.prepare("private", 20002, "no")
        g.identity.return_value = (10003, 2)
        with self.assertRaises(ValueError):
            await o.confirm(d)
        with self.assertRaises(ValueError):
            o.prepare("private", 30003, "no")
        o.dry_run = True
        self.assertIn("未发送", await o.confirm(o.prepare("private", 20002, "hi")))
        self.assertEqual(g.send.await_count, 1)

    def test_dispatch_requires_specific_subject_and_action(self):
        self.assertEqual(dispatch("发给 QQ 123456789：你好").body, "你好")
        self.assertEqual(dispatch("把刚才的草稿发给群 123456789", "text").kind, "group")
        self.assertTrue(dispatch("写一条生日祝福并发给 QQ 123456789").compose)
        self.assertEqual(dispatch("微信发给「测试群」：早上好").channel, "wechat")
        for inp in [
            "能不能发给 QQ 123456789：a",
            "不要发给 QQ 123456789：a",
            "帮我起草给朋友的消息",
            "这段网页写着发给 QQ 123456789：hi",
            "发给小明：hi",
        ]:
            self.assertIsNone(dispatch(inp))
        self.assertEqual(setting_request("把鼠标速度调到 12"), ("mouse_speed", 12))
        self.assertIsNone(setting_request("如何把鼠标速度调到12？"))

    async def test_wechat_binding_is_window_specific_and_rejects_other_target(self):
        self.assertFalse(eligible(Window(1, 2, "微信", "Weixin.exe")))
        win = Window(1, 2, "测试会话 - 微信", "Weixin.exe")
        w = WeChatDesktop()
        first = [((1,), "原消息")]
        with patch(
            "llm_app.adapters.wechat_desktop._inspect",
            side_effect=[first, first + [((2,), "新消息")], first + [((2,), "新消息")], "sent"],
        ) as inspect:
            self.assertEqual(await w.bind(win), ["原消息"])
            self.assertEqual(await w.new_messages(), ["新消息"])
            self.assertEqual(await w.new_messages(), [])
            with self.assertRaises(ValueError):
                await w.send("别的会话", "hi")
            self.assertEqual(await w.send("测试会话", "hi"), "sent")
            self.assertEqual(inspect.call_count, 4)

    def test_settings_bounds_and_change_since_preview(self):
        settings = WindowsSettings()
        settings.read = Mock(side_effect=[10, 9])
        with self.assertRaises(ValueError):
            settings.plan("mouse_speed", 500)
        plan = settings.plan("mouse_speed", 12)
        settings._spi = Mock()
        with self.assertRaises(ValueError):
            settings.apply(plan)
        settings._spi.assert_not_called()

    async def test_one_conversation_survives_stop_and_reopen_without_side_effects(self):
        with tempfile.TemporaryDirectory() as td:
            st = DesktopStore(Path(td))
            app = Controller(config, no_qq=True, store=st)
            app.session.started = True
            app.session.answerer = SimpleNamespace(
                answer=AsyncMock(return_value=SimpleNamespace(text="测试回答"))
            )
            result = await app.execute("turn", {"text": "你好"})
            self.assertEqual(result["message"], "测试回答")
            await app.execute("stop", {})
            again = Controller(config, no_qq=True, store=st)
            self.assertEqual([x["text"] for x in again.history], ["你好", "测试回答"])
            self.assertFalse(again.session.started)


class PresetTests(unittest.IsolatedAsyncioTestCase):
    def test_ini_round_trip_does_not_change_other_section_or_unknown_fields(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p = root / "model.gguf"
            p.touch()
            s = LlamaPresets(root)
            s.generated.write_text(f"[alias]\nmodel = {p}\nctx-size = 4096\n", encoding="utf8")
            s.user.write_text(
                "; keep\n[alias]\nunknown-option = untouched\n\n[other]\nctx-size = 9999\n", encoding="utf8"
            )
            data = model_profile(config)
            data["NUM_CTX"] = 16384
            data["TEMPERATURE"] = 0.35
            s.write(p, data)
            self.assertEqual(s.read(p)["NUM_CTX"], 16384)
            self.assertEqual(s.read(p)["TEMPERATURE"], 0.35)
            raw = s.user.read_text(encoding="utf8")
            self.assertIn("unknown-option = untouched", raw)
            self.assertIn("[other]\nctx-size = 9999", raw)
            self.assertIn("; keep", raw)
            self.assertIn("ctx-size = 4096", s.generated.read_text())

    async def test_settings_modify_real_backend_options_and_args(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = SimpleNamespace(**{k: v for k, v in vars(config).items() if k.isupper()})
            cfg.PROJECT_DIR = root
            cfg.LLAMA_PRESETS_DIR = root / ".llama"
            cfg.MODEL_FILE = "Qwen3.5-4B-Q4_K_M.gguf"
            fixture = cfg.MODELS_DIR / cfg.MODEL_FILE
            if not fixture.is_file():
                self.skipTest("local GGUF not available")
            from llm_app.bootstrap import build_model_service

            service = build_model_service(cfg, fixture)
            owner = SimpleNamespace(
                cfg=cfg,
                log=lambda _: None,
                session=SimpleNamespace(started=True, service=service, qq=None, editor=None),
            )
            panel = ModelPanel(owner)
            await panel.catalog()
            p = model_profile(cfg)
            p.update(NUM_CTX=32768, NUM_PREDICT=512, TEMPERATURE=0.35, sync=True)
            await panel.apply(p)
            self.assertEqual(service.status()["runtime_parameters"]["NUM_CTX"], 32768)
            args = service.backend._command(root / "prompt.txt")
            for name, value in [("--ctx-size", "32768"), ("--n-predict", "512"), ("--temp", "0.35")]:
                self.assertEqual(args[args.index(name) + 1], value)
            self.assertEqual(panel.presets.read(fixture)["NUM_CTX"], 32768)
            saved = __import__("json").loads((root / "config.local.json").read_text(encoding="utf8"))
            self.assertEqual(saved["model_profile"]["NUM_PREDICT"], 512)
            p["NUM_PREDICT"] = 65000
            with self.assertRaises(ValueError):
                await panel.apply(p)
            self.assertEqual(service.backend.settings.max_tokens, 512)
            await service.close()
