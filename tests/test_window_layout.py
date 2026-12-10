"""桌面窗口布局规则，不依赖真实显示器数量或屏幕分辨率。"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread

from llm_app.adapters.window_position import _placement
from llm_app.adapters.assistant_store import DesktopStore


class DockPlacementTests(unittest.TestCase):
    def test_nearest_corner_on_scaled_secondary_monitor_uses_usable_work_area(self):
        # 模拟位于主屏左侧、缩放 150% 的屏幕。工作区排除了左侧任务栏。
        work = (-2496, -144, 0, 1296)
        for corner, center, expected in (
            ("tl", (-1800, 240), (-2481, -129)),
            ("tr", (-700, 240), (-705, -129)),
            ("bl", (-1800, 950), (-2481, 433)),
            ("br", (-700, 950), (-705, 433)),
        ):
            with self.subTest(corner=corner):
                x, y = center
                rect = (x - 350, y - 280, x + 350, y + 280)
                (left, top, width, height), chosen = _placement(work, rect, 1.5, "dock")
                self.assertEqual(chosen, corner)
                self.assertEqual((left, top, width, height), (*expected, 690, 848))

    def test_center_tie_is_stable_across_toggles(self):
        work = (0, 0, 1920, 1080)
        rect = (405, 160, 1515, 920)
        for previous in ("br", "tl"):
            self.assertEqual(_placement(work, rect, 1, "dock", preferred=previous)[1], previous)
        self.assertEqual(_placement(work, rect, 1, "dock")[1], "br")

    def test_restore_old_saved_corner_and_expand_in_small_work_area(self):
        work = (50, 35, 440, 555)
        (x, y, w, h), selected = _placement(work, (60, 45, 300, 400), 1, "dock", "br")
        self.assertEqual(selected, "br")
        self.assertEqual((x, y, w, h), (60, 45, 370, 500))
        bounds, selected = _placement(work, (x, y, x + w, y + h), 1, "full")
        self.assertIsNone(selected)
        self.assertEqual(bounds, (60, 45, 370, 500))

    def test_saved_sidebar_state_survives_a_short_lived_reader_on_windows(self):
        import sys

        if sys.platform != "win32":
            self.skipTest("Windows 文件共享语义")
        with TemporaryDirectory() as tmp:
            store = DesktopStore(tmp)
            store.save("preferences", {"sidebar_collapsed": False})
            ready = Event()

            def brief_read():
                with (Path(tmp) / "preferences.json").open("rb") as stream:
                    ready.set()
                    stream.read()
                    Event().wait(0.04)

            reader = Thread(target=brief_read)
            reader.start()
            try:
                self.assertTrue(ready.wait(2))
                store.save("preferences", {"sidebar_collapsed": True})
            finally:
                reader.join()
            self.assertTrue(DesktopStore(tmp).load("preferences", {})["sidebar_collapsed"])
