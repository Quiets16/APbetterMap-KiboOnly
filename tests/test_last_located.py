"""回归测试：最后一次定位在地图上保留黄点，点击定位或黄点自动放大并居中定位。"""
from pathlib import Path
import queue
import tempfile
from threading import Event
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import bsm.ui as ui
from bsm.locator import Fix
from bsm.store import UserStore


class _Worker:
    def __init__(self):
        self.events = queue.SimpleQueue()
        self.stop = Event()

    def drain(self):
        while True:
            try:
                yield self.events.get_nowait()
            except queue.Empty:
                return


class _NoHotkey:
    events = queue.SimpleQueue()

    def start(self, _letter):
        pass


class LastLocatedMarkerAndZoomTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
            self.root.withdraw()
        except tk.TclError as err:
            self.skipTest(f"Tk unavailable: {err}")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self._destroy_root)
        store_path = Path(self.tmp.name) / "user.json"
        with patch.object(ui, "UserStore", lambda: UserStore(store_path)):
            self.win = ui.MapWindow(
                self.root,
                {"region": "auto", "zoom": 1.0, "geometry": "980x760+0+0", "hz": 5},
                _Worker(),
                lambda *a, **k: Mock(),
                _NoHotkey(),
            )
        self.root.geometry("980x760+0+0")
        self.root.update_idletasks()
        self._p_w = patch.object(self.win.canvas, "winfo_width", return_value=640)
        self._p_h = patch.object(self.win.canvas, "winfo_height", return_value=640)
        self._p_w.start()
        self._p_h.start()
        self.addCleanup(self._p_w.stop)
        self.addCleanup(self._p_h.stop)
        self.win.draw()

    def _destroy_root(self):
        try:
            self.win.worker.stop.set()
            self.win.cancel_timers(SimpleNamespace(widget=self.root))
        except Exception:
            pass
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def _flush_draw(self):
        if getattr(self.win, "draw_timer", None) is not None:
            try:
                self.root.after_cancel(self.win.draw_timer)
            except tk.TclError:
                pass
            self.win.draw_timer = None
            self.win.draw_pending = False
        self.win.draw()

    def _emit_frame(self, fix, state, heading=90):
        if self.win.poll_timer is not None:
            try:
                self.root.after_cancel(self.win.poll_timer)
            except tk.TclError:
                pass
            self.win.poll_timer = None
        self.win.worker.events.put(("frame", (self.win.generation, fix, state, 5.0, 5.0, heading)))
        self.win.poll()
        self._flush_draw()

    def test_last_located_yellow_dot_lifecycle(self):
        w = self.win
        c = w.canvas
        self.assertEqual(c.itemcget(w.player, "state"), "hidden")
        self.assertEqual(c.itemcget(w.last_player, "state"), "hidden")

        # 实时定位时显示角色箭头，隐藏上次定位黄点
        self._emit_frame(Fix("xysg", 2600.0, 3100.0, 1.7, 0.85, 0.25), "已定位", heading=45)
        self.assertEqual(c.itemcget(w.player, "state"), "normal")
        self.assertEqual(c.itemcget(w.last_player, "state"), "hidden")
        self.assertEqual(w.last_located_fix, ("xysg", 2600.0, 3100.0))

        # 定位丢失后隐藏实时箭头，在最后一次定位坐标处保留黄点
        self._emit_frame(None, "小地图不可见", heading=None)
        self.assertEqual(c.itemcget(w.player, "state"), "hidden")
        self.assertEqual(c.itemcget(w.last_player, "state"), "normal")

        # 切换到其他区域时不显示原区域黄点，切回后恢复显示
        w.set_region("fls")
        w.draw()
        self.assertEqual(c.itemcget(w.last_player, "state"), "hidden")
        w.set_region("xysg")
        w.draw()
        self.assertEqual(c.itemcget(w.last_player, "state"), "normal")

        # 恢复实时定位后重新隐藏黄点、显示实时箭头
        self._emit_frame(Fix("xysg", 2750.0, 3250.0, 1.7, 0.88, 0.3), "已定位", heading=120)
        self.assertEqual(c.itemcget(w.player, "state"), "normal")
        self.assertEqual(c.itemcget(w.last_player, "state"), "hidden")

    def test_locate_button_zooms_in_and_centers_for_live_and_last_fix(self):
        w = self.win
        self._emit_frame(Fix("xysg", 2600.0, 3100.0, 1.7, 0.85, 0.25), "已定位", heading=0)

        # 实时定位且手动缩小到全图视野后，点击定位应放大并居中到当前位置
        w.zoom = 0.12
        w.follow = False
        w.center = (5500.0, 5500.0)
        w.update_follow()
        self.assertEqual(w.follow_button.label, "定位")
        w.toggle_follow()
        self.assertTrue(w.follow)
        self.assertGreaterEqual(w.zoom, w.LOCATE_MIN_ZOOM)
        self.assertAlmostEqual(w.center[0], 2600.0, delta=2.0)
        self.assertAlmostEqual(w.center[1], 3100.0, delta=2.0)

        # 已经放大到更高倍率时，点击定位只回中不缩小
        w.zoom = 1.8
        w.follow = False
        w.center = (5000.0, 5000.0)
        w.toggle_follow()
        self.assertAlmostEqual(w.zoom, 1.8)
        self.assertAlmostEqual(w.center[0], 2600.0, delta=2.0)
        self.assertAlmostEqual(w.center[1], 3100.0, delta=2.0)

        # 定位丢失、跨区且缩小视野后，点击定位应切回上次区域、放大并居中到黄点
        self._emit_frame(None, "小地图不可见", heading=None)
        w.zoom = 0.12
        w.preview_zoom = 0.12
        w.set_region("fls", remember_zoom=False)
        w.preview_zoom = 0.10
        w.center = (4096.0, 4096.0)
        w.follow = False
        w.toggle_follow()
        w.draw()
        self.assertEqual(w.region, "xysg")
        self.assertTrue(w.follow)
        self.assertGreaterEqual(w.view_zoom(), w.LOCATE_MIN_ZOOM)
        self.assertAlmostEqual(w.center[0], 2600.0, delta=2.0)
        self.assertAlmostEqual(w.center[1], 3100.0, delta=2.0)
        self.assertEqual(w.canvas.itemcget(w.last_player, "state"), "normal")

        # 恢复实时定位后仍保持放大倍率，不回弹到旧的 0.12
        self._emit_frame(Fix("xysg", 2620.0, 3110.0, 1.7, 0.85, 0.25), "已定位", heading=0)
        self.assertGreaterEqual(w.view_zoom(), w.LOCATE_MIN_ZOOM)

        # 仍在跟随态但处于缩小视野时，先放大定位，再点一次才解除跟随
        self._emit_frame(None, "小地图不可见", heading=None)
        w.preview_zoom = 0.12
        w.follow = True
        w.toggle_follow()
        self.assertTrue(w.follow)
        self.assertGreaterEqual(w.view_zoom(), w.LOCATE_MIN_ZOOM)
        w.toggle_follow()
        self.assertFalse(w.follow)

        # 夏露露村按 REGION_ZOOM_FACTOR=2.0 同比放大
        w.last_located_fix = ("xll", 4000.0, 4000.0)
        w.set_region("xll", remember_zoom=False)
        w.preview_zoom = 0.25
        w.center = (3600.0, 3600.0)
        w.follow = False
        w.toggle_follow()
        self.assertGreaterEqual(w.view_zoom(), w.LOCATE_MIN_ZOOM * 2.0)
        self.assertAlmostEqual(w.center[0], 4000.0, delta=2.0)
        self.assertAlmostEqual(w.center[1], 4000.0, delta=2.0)

    def test_click_and_hover_yellow_dot_zooms_in(self):
        w = self.win
        self._emit_frame(Fix("xysg", 2600.0, 3100.0, 1.7, 0.85, 0.25), "已定位", heading=0)
        self._emit_frame(None, "小地图不可见", heading=None)
        w.preview_zoom = 0.10
        w.center = (4096.0, 4096.0)
        w.follow = False
        w.draw()

        lx, ly = w.canvas.coords(w.last_player)
        w.hover(SimpleNamespace(x=lx, y=ly))
        self.assertEqual(w.canvas.itemcget(w.tooltip, "state"), "normal")
        self.assertIn("上次定位位置", w.canvas.itemcget(w.tooltip, "text"))

        w.press(SimpleNamespace(x=lx, y=ly))
        w.release(SimpleNamespace(x=lx, y=ly))
        self.assertTrue(w.follow)
        self.assertGreaterEqual(w.view_zoom(), w.LOCATE_MIN_ZOOM)
        self.assertAlmostEqual(w.center[0], 2600.0, delta=2.0)
        self.assertAlmostEqual(w.center[1], 3100.0, delta=2.0)

    def test_lan_state_and_web_include_last_located_fix(self):
        w = self.win
        w.last_located_fix = ("xysg", 2600.0, 3100.0)
        w.set_region("xysg", remember_zoom=False)
        w.lan = Mock(tile_revision=1, icon_revision=1, clients=0, failed=False)
        w.lan.lock = Mock(__enter__=lambda s: None, __exit__=lambda s, *a: None)
        w.lan.next_sweep_action.side_effect = queue.Empty
        w.lan_dirty = False
        w.lan_sweep_dirty = False
        w.lan_published = 0.0
        w.poll_lan(10.0)
        published = w.lan.publish_state.call_args.args[0]
        self.assertEqual((published["last_x"], published["last_y"]), (2600.0, 3100.0))

        w.set_region("fls", remember_zoom=False)
        w.lan_sweep_dirty = False
        w.poll_lan(11.0)
        published_other = w.lan.publish_state.call_args.args[0]
        self.assertIsNone(published_other["last_x"])
        self.assertIsNone(published_other["last_y"])

        html = (Path(__file__).resolve().parents[1] / "bsm/web/index.html").read_text(encoding="utf-8")
        self.assertIn("function locateTarget()", html)
        self.assertIn("function locateZoom()", html)
        self.assertIn("state.last_x", html)


if __name__ == "__main__":
    unittest.main()
