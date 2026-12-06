import sys
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from bsm import capture
from bsm.hotkey import event_hotkey, parse_hotkey
from bsm.overlay import (APPWINDOW, GW_HWNDPREV, LAYERED, NOACTIVATE, TOOLWINDOW, TOPMOST, TRANSPARENT,
                         WS_CHROME, WS_POPUP, FloatingController, HudHandle, clamp_rect,
                         compact_style, compact_window_style, expanded_style, expanded_window_style,
                         handle_rect, intersect_bounds, intersects_roi, needs_topmost_raise,
                         relative_to_screen, resize_rect_edges, screen_to_relative)
from bsm.store import overlay_defaults


class OverlayMathTests(unittest.TestCase):
    def test_relative_position_follows_client(self):
        client = (-2560, 20, 2560, 1440)
        relative = (.025, .32)
        screen = relative_to_screen(relative, client)
        self.assertEqual(screen, (-2496, 481))
        self.assertEqual(relative_to_screen(screen_to_relative(screen, client), (0, 0, 2560, 1440)),
                         (64, 461))

    def test_clamp_size_and_position(self):
        self.assertEqual(clamp_rect((9999, -500, 700, 50), (20, 30, 800, 600)), (220, 30, 600, 160))
        self.assertEqual(clamp_rect((20, 30, 180, 200), (20, 30, 100, 120)), (20, 30, 100, 120))
        # Work-area clamping keeps overlay above taskbar and rejects disjoint monitor rects
        self.assertEqual(clamp_rect((1400, 800, 400, 400), (0, 0, 1920, 1080), (0, 0, 1920, 1040)),
                         (1400, 640, 400, 400))
        self.assertIsNone(clamp_rect((0, 0, 300, 300), (0, 0, 800, 600), (1920, 0, 1920, 1040)))

    def test_resize_rect_edges_all_eight_directions(self):
        base = (200, 200, 300, 300)
        client = (0, 0, 1000, 1000)
        self.assertEqual(resize_rect_edges(base, (True, False, False, False), -40, 25, bounds=client),
                         (160, 200, 340, 300))
        self.assertEqual(resize_rect_edges(base, (False, True, False, False), 50, -30, bounds=client),
                         (200, 200, 350, 300))
        self.assertEqual(resize_rect_edges(base, (False, False, True, False), 20, -40, bounds=client),
                         (200, 160, 300, 340))
        self.assertEqual(resize_rect_edges(base, (False, False, False, True), -10, 60, bounds=client),
                         (200, 200, 300, 360))
        # 上+左角同时缩放，且不超过最小宽度时右/下边缘锚定不动
        self.assertEqual(resize_rect_edges(base, (True, False, True, False), 500, 500, bounds=client),
                         (340, 340, 160, 160))
        self.assertEqual(resize_rect_edges(base, (False, True, True, False), 80, -30, bounds=client),
                         (200, 170, 380, 330))
        self.assertEqual(resize_rect_edges(base, (True, False, False, True), -30, 40, bounds=client),
                         (170, 200, 330, 340))
        self.assertEqual(resize_rect_edges(base, (False, True, False, True), 90, 90, bounds=client),
                         (200, 200, 390, 390))

    def test_intersection_includes_margin(self):
        roi = (200, 200, 100, 100)
        self.assertTrue(intersects_roi((100, 100, 89, 89), roi))
        self.assertFalse(intersects_roi((100, 100, 88, 89), roi))
        self.assertFalse(intersects_roi((200, 200, 89, 89), None))

    def test_handle_rect_anchors_at_top_right(self):
        self.assertEqual(handle_rect((100, 200, 300, 260)), (284, 204, 112, 26))
        self.assertEqual(handle_rect((0, 0, 160, 160)), (44, 4, 112, 26))

    def test_window_style_roundtrip_and_hud_handle_vector_icons(self):
        native_style = 0x06CF0008
        compact_s = compact_window_style(native_style)
        self.assertTrue((compact_s & 0xFFFFFFFF) & WS_POPUP)
        self.assertFalse((compact_s & 0xFFFFFFFF) & WS_CHROME)
        restored_s = expanded_window_style(compact_s)
        self.assertEqual(restored_s, native_style)

        # HudHandle paints crisp vector icon images (no Unicode fallback text glyphs)
        root = tk.Tk()
        root.withdraw()
        try:
            handle = HudHandle(root)
            handle.canvas = tk.Canvas(root, width=112, height=26)
            handle.rect = (0, 0, 112, 26)
            handle.paint()
            types = [handle.canvas.type(i) for i in handle.canvas.find_all()]
            self.assertEqual(types.count("image"), 4)
            self.assertNotIn("text", types)
            handle.editing = True
            handle.paint()
            types_edit = [handle.canvas.type(i) for i in handle.canvas.find_all()]
            self.assertGreaterEqual(types_edit.count("image"), 4)
            self.assertNotIn("text", types_edit)
            self.assertNotIn("polygon", types_edit)
        finally:
            root.destroy()

    def test_styles_and_hotkey(self):
        compact_base = TOPMOST | LAYERED | NOACTIVATE | APPWINDOW | 0x100
        self.assertEqual(compact_style(0x100, False), compact_base | TRANSPARENT)
        self.assertEqual(compact_style(compact_base | TRANSPARENT, True), compact_base)

        exp_top = expanded_style(compact_base | TRANSPARENT | TOOLWINDOW, topmost=True)
        self.assertTrue(exp_top & TOPMOST)
        self.assertTrue(exp_top & APPWINDOW)
        self.assertFalse(exp_top & TRANSPARENT)
        self.assertFalse(exp_top & NOACTIVATE)
        self.assertFalse(exp_top & TOOLWINDOW)

        exp_normal = expanded_style(exp_top, topmost=False)
        self.assertFalse(exp_normal & TOPMOST)

        self.assertEqual(parse_hotkey(" m "), "Ctrl+Alt+M")
        self.assertEqual(parse_hotkey(" shift + ALT + ctrl + f12 "), "Ctrl+Alt+Shift+F12")
        for value in (None, 4, "", "MM", "È", "1", "ß", "Shift+M", "Ctrl+Ctrl+M",
                      "Ctrl+F13", "Alt++6", "Win+Ctrl+6"):
            self.assertIsNone(parse_hotkey(value))
        self.assertEqual(event_hotkey(ord("2"), 0x5), "Ctrl+Shift+2")
        self.assertEqual(event_hotkey(0x70, 0x20000), "Alt+F1")
        self.assertIsNone(event_hotkey(ord("M"), 0))
        self.assertEqual(event_hotkey(ord("D"), 0x4 | 0x8), "Ctrl+D")  # NumLock on
        self.assertEqual(event_hotkey(229, 0x20004, keysym="m"), "Ctrl+Alt+M")  # IME VK_PROCESSKEY fallback
        self.assertEqual(event_hotkey(229, 0x20000, keysym="F5"), "Alt+F5")

    def test_shortcut_reminder_and_compact_rect(self):
        ctrl = FloatingController(None, overlay_defaults(), Mock(), Mock())
        ctrl.mode = "compact"
        ctrl.handle.show_at = Mock()
        client = (0, 0, 2560, 1440)
        hint = "Ctrl+M 展开/小窗 · Ctrl+Alt+S 扫图"
        with patch.object(ctrl, "screen_bounds", return_value=(0, 0, 2560, 1440)), \
             patch.object(capture, "window_client", return_value=client):
            ctrl.sync_compact_geometry(1, (1, client, None))
            self.assertEqual(ctrl.rect, (1960, 0, 600, 600))
            self.assertEqual(ctrl.shortcut_reminder(1), (hint, True))
            self.assertEqual(ctrl.shortcut_reminder(6), (hint, False))
            ctrl.settings["hotkey_footer"] = False
            self.assertEqual(ctrl.shortcut_reminder(7), ("", False))
            ctrl.sync_compact_geometry(8, (3, client, None))
            self.assertEqual(ctrl.shortcut_reminder(8), (hint, True))
            # 当设置了自动切人 / 自动冲刺快捷键时，小窗底部提示也一并显示
            ctrl.settings["hotkey_footer"] = True
            ctrl.settings["auto_switch_hotkey"] = "Ctrl+Alt+Q"
            ctrl.settings["auto_sprint_hotkey"] = "Ctrl+Alt+E"
            self.assertEqual(
                ctrl.shortcut_reminder(20),
                ("Ctrl+M 展开/小窗 · Ctrl+Alt+S 扫图 · Ctrl+Alt+Q 切人 · Ctrl+Alt+E 冲刺", False),
            )

        # No game running defaults to top-right corner at max 600x600 size and stays on screen
        with patch.object(ctrl, "screen_bounds", return_value=(0, 0, 1920, 1080)), \
             patch.object(capture, "window_client", return_value=None):
            self.assertEqual(ctrl.compute_compact_rect((None, None, None)), (1320, 0, 600, 600))
            ctrl.settings["desktop_x"], ctrl.settings["desktop_y"] = 2500, -100
            self.assertEqual(ctrl.compute_compact_rect((None, None, None)), (1320, 0, 600, 600))

    def test_compact_drag_and_resize_clamped_to_screen_bounds(self):
        self.assertEqual(intersect_bounds((-50, -20, 2600, 1500), (0, 0, 1920, 1080)),
                         (0, 0, 1920, 1080))
        ctrl = FloatingController(None, overlay_defaults(), Mock(), Mock())
        ctrl.mode = "compact"
        ctrl.editing = True
        ctrl.rect = (800, 100, 600, 600)
        ctrl.drag = (900, 200, 800, 100, 600, 600, (False, False, False, False))

        class FakeCursor:
            def __init__(self, px, py):
                self.px, self.py = px, py

            def __call__(self, ptr):
                obj = ptr._obj
                obj.x, obj.y = self.px, self.py
                return True

        ctrl.cursor = FakeCursor(2400, -500)  # 拖出右/上边界
        with patch.object(capture, "_key_state", return_value=-0x8000), \
             patch.object(ctrl, "screen_bounds", return_value=(0, 0, 1920, 1080)):
            ctrl.edit_input(1.0)
        self.assertEqual((ctrl.settings["desktop_x"], ctrl.settings["desktop_y"]), (1320, 0))

        ctrl.rect = (ctrl.settings["desktop_x"], ctrl.settings["desktop_y"], 600, 600)
        ctrl.drag = (1500, 100, ctrl.settings["desktop_x"], ctrl.settings["desktop_y"],
                     600, 600, (False, False, False, False))
        ctrl.cursor = FakeCursor(-1000, 2000)  # 拖出左/下边界
        with patch.object(capture, "_key_state", return_value=-0x8000), \
             patch.object(ctrl, "screen_bounds", return_value=(0, 0, 1920, 1080)):
            ctrl.edit_input(2.0)
        self.assertEqual((ctrl.settings["desktop_x"], ctrl.settings["desktop_y"]), (0, 480))

        # 拖左+上角缩放也不得越出 (0, 0)
        ctrl.rect = (40, 40, 300, 300)
        ctrl.drag = (42, 42, 40, 40, 300, 300, (True, False, True, False))
        ctrl.cursor = FakeCursor(-200, -200)
        with patch.object(capture, "_key_state", return_value=-0x8000), \
             patch.object(ctrl, "screen_bounds", return_value=(0, 0, 1920, 1080)):
            ctrl.edit_input(3.0)
        self.assertEqual((ctrl.settings["desktop_x"], ctrl.settings["desktop_y"],
                          ctrl.settings["w"], ctrl.settings["h"]), (0, 0, 340, 340))

    def test_needs_topmost_raise_detects_broken_zorder_or_styles(self):
        hud, handle, game = 100, 200, 300
        healthy_styles = {
            hud: TOPMOST | LAYERED | NOACTIVATE,
            handle: TOPMOST | LAYERED | NOACTIVATE,
        }
        # Healthy Z-order (top to bottom): handle -> hud -> game
        healthy_prev = {
            (handle, GW_HWNDPREV): 0,
            (hud, GW_HWNDPREV): handle,
            (game, GW_HWNDPREV): hud,
        }
        self.assertFalse(needs_topmost_raise(
            hud, handle, game,
            get_style=lambda h, _: healthy_styles[h],
            get_window_fn=lambda h, d: healthy_prev.get((h, d), 0),
        ))
        # HUD lost TOPMOST
        self.assertTrue(needs_topmost_raise(
            hud, handle, game,
            get_style=lambda h, _: 0 if h == hud else healthy_styles[h],
            get_window_fn=lambda h, d: healthy_prev.get((h, d), 0),
        ))
        # Handle lost TOPMOST / gained TRANSPARENT / lost NOACTIVATE
        for bad_handle_style in (0, TOPMOST | TRANSPARENT | NOACTIVATE, TOPMOST):
            self.assertTrue(needs_topmost_raise(
                hud, handle, game,
                get_style=lambda h, _, bs=bad_handle_style: bs if h == handle else healthy_styles[h],
                get_window_fn=lambda h, d: healthy_prev.get((h, d), 0),
            ))
        # Game rose above HUD
        game_above_hud = {
            (handle, GW_HWNDPREV): 0,
            (game, GW_HWNDPREV): handle,
            (hud, GW_HWNDPREV): game,
        }
        self.assertTrue(needs_topmost_raise(
            hud, handle, game,
            get_style=lambda h, _: healthy_styles[h],
            get_window_fn=lambda h, d: game_above_hud.get((h, d), 0),
        ))
        # HUD above handle
        hud_above_handle = {
            (hud, GW_HWNDPREV): 0,
            (handle, GW_HWNDPREV): hud,
            (game, GW_HWNDPREV): handle,
        }
        self.assertTrue(needs_topmost_raise(
            hud, handle, game,
            get_style=lambda h, _: healthy_styles[h],
            get_window_fn=lambda h, d: hud_above_handle.get((h, d), 0),
        ))
        # Game above handle
        game_above_handle = {
            (game, GW_HWNDPREV): 0,
            (handle, GW_HWNDPREV): game,
            (hud, GW_HWNDPREV): handle,
        }
        self.assertTrue(needs_topmost_raise(
            hud, handle, game,
            get_style=lambda h, _: healthy_styles[h],
            get_window_fn=lambda h, d: game_above_handle.get((h, d), 0),
        ))

    def test_ensure_topmost_and_foreground_change_reasserts_hud_before_handle(self):
        calls = []
        ctrl = FloatingController(None, overlay_defaults(), Mock(), Mock())
        ctrl.mode = "compact"
        ctrl.hwnd = 100
        ctrl.get_style = Mock(return_value=TOPMOST | LAYERED | NOACTIVATE)
        ctrl.set_style = Mock()
        ctrl.position = lambda *args: calls.append(("hud", args[:2])) or True
        ctrl.handle.shown = True
        ctrl.handle.hwnd = 200
        ctrl.handle.get_style = Mock(return_value=TOPMOST | LAYERED | NOACTIVATE)
        ctrl.handle.set_style = Mock()
        ctrl.handle.position = lambda *args: calls.append(("handle", args[:2])) or True
        ctrl.handle.show_at = Mock()

        self.assertTrue(ctrl.ensure_topmost(300, force=True))
        self.assertEqual(calls, [("hud", (100, -1)), ("handle", (200, -1))])

        calls.clear()
        client = (0, 0, 1920, 1080)
        with patch.object(ctrl, "screen_bounds", return_value=(0, 0, 1920, 1080)), \
             patch.object(capture, "window_client", return_value=client), \
             patch.object(capture, "foreground", side_effect=[300, 300]):
            ctrl.sync_compact_geometry(1.0, (300, client, None))
            calls.clear()
            ctrl.handle.show_at.reset_mock()
            # Same rect and same foreground -> no forced raise when Z-order is healthy
            with patch.object(capture, "get_window", return_value=0), \
                 patch("bsm.overlay.needs_topmost_raise", return_value=False):
                ctrl.sync_compact_geometry(2.0, (300, client, None))
            self.assertEqual(calls, [])
            ctrl.handle.show_at.assert_called_once()
            self.assertFalse(ctrl.handle.show_at.call_args.kwargs["force_top"])

        # Foreground changed -> re-asserts topmost even when rect has not moved
        with patch.object(ctrl, "screen_bounds", return_value=(0, 0, 1920, 1080)), \
             patch.object(capture, "window_client", return_value=client), \
             patch.object(capture, "foreground", return_value=400):
            ctrl.handle.show_at.reset_mock()
            ctrl.sync_compact_geometry(3.0, (300, client, None))
        self.assertTrue(ctrl.handle.show_at.call_args.kwargs["force_top"])
        self.assertEqual(calls, [("hud", (100, -1)), ("handle", (200, -1))])


@unittest.skipUnless(sys.platform == "win32", "Windows overlay")
class WithdrawnOverlayTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(str(error))
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.ctrl = FloatingController(self.root, overlay_defaults(), Mock(), Mock())

    def test_handle_is_styled_without_transparent_or_focus(self):
        before = capture.foreground()
        self.ctrl.handle.create()
        self.root.update_idletasks()
        self.assertFalse(capture.visible(self.ctrl.handle.hwnd))
        style = self.ctrl.handle.get_style(self.ctrl.handle.hwnd, -20)
        self.assertTrue(style & NOACTIVATE)
        self.assertFalse(style & TRANSPARENT)
        self.assertEqual(capture.foreground(), before)
        self.ctrl.handle.destroy()

    def test_handle_postmessage_click_inside_mainloop_does_not_crash(self):
        import ctypes
        received = []
        ctrl = FloatingController(self.root, overlay_defaults(), Mock(), received.append)
        ctrl.mode = "compact"
        ctrl.handle.show_at((100, 100, 260, 260), False, .85, False)
        canvas_hwnd = ctrl.handle.canvas.winfo_id()
        rx, ry, rw, rh = ctrl.handle.rect

        def send_clicks():
            with patch.object(ctrl.handle, "cursor", return_value=False):
                for idx in range(4):
                    lx = int((idx + 0.5) * rw / 4)
                    ly = rh // 2
                    ctypes.windll.user32.PostMessageW(canvas_hwnd, 0x201, 1, (ly << 16) | lx)
            self.root.after(80, drain_and_quit)

        def drain_and_quit():
            ctrl.poll_handle_actions()
            ctrl.handle.destroy()
            self.root.quit()

        self.root.after(30, send_clicks)
        self.root.mainloop()
        self.assertEqual(received, ["zoom_out", "zoom_in", "edit", "expand"])

    def test_minimize_and_restore_inside_mainloop_does_not_crash(self):
        ctrl = FloatingController(self.root, overlay_defaults(), Mock(), Mock())
        hwnd = int(self.root.wm_frame(), 0) or self.root.winfo_id()
        ctrl.attach(hwnd)
        self.assertTrue(ctrl.get_style(hwnd, -16) & 0x00020000)

        def step1():
            ctrl.minimize()
            self.root.after(40, step2)

        def step2():
            self.assertTrue(ctrl.minimized)
            ctrl.restore()
            self.root.after(40, step3)

        def step3():
            self.assertFalse(ctrl.minimized)
            ctrl.handle.destroy()
            self.root.quit()

        self.root.after(20, step1)
        self.root.mainloop()
