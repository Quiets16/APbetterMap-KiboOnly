"""启动耗时优化、延迟导入与单实例唤醒回归测试。"""
from contextlib import ExitStack, nullcontext
from pathlib import Path
from queue import SimpleQueue
import subprocess
import sys
from tempfile import TemporaryDirectory
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

import app
from bsm import config, overlay, sweep, ui, widgets
from bsm.store import UserStore
from bsm.theme import C, set_palette


class FakeHotkey:
    def __init__(self):
        self.events = SimpleQueue()

    def start(self, _combo):
        return True

    def stop(self):
        pass


class FakeLan:
    def __init__(self, _maps_getter):
        pass

    def stop(self, wait=True):
        pass


class StartupTests(unittest.TestCase):
    def test_ui_imports_defer_opencv_numpy_and_asyncio(self):
        root_dir = str(Path(__file__).resolve().parents[1])
        code = (
            "import json, sys;"
            "import app, bsm.ui;"
            "print(json.dumps({m: (m in sys.modules) for m in ('cv2', 'numpy', 'asyncio', 'mss')}))"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=root_dir,
            capture_output=True,
            text=True,
            check=True,
        )
        import json
        loaded = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(loaded, {"cv2": False, "numpy": False, "asyncio": False, "mss": False})

    def test_show_activates_from_explorer_and_preserves_game_focus(self):
        with ExitStack() as stack:
            temp = Path(stack.enter_context(TemporaryDirectory())).resolve()
            stack.enter_context(patch.object(config, "PATH", temp / "config.json"))
            stack.enter_context(patch.object(ui, "UserStore", lambda: UserStore(temp / "user.json")))
            stack.enter_context(patch.object(sweep, "ROOT", temp))
            stack.enter_context(patch.object(ui, "ROOT", temp))
            stack.enter_context(patch.object(ui, "dark_title"))
            stack.enter_context(patch.object(ui, "ancestor", return_value=12345))
            stack.enter_context(patch.object(ui, "is_process_admin", return_value=False))
            stack.enter_context(patch.object(overlay.HudHandle, "show_at"))
            stack.enter_context(patch.object(overlay.HudHandle, "hide"))
            stack.callback(set_palette, C.name)
            stack.callback(widgets.set_scale, widgets.SCALE)

            root = tk.Tk()
            root.withdraw()
            stack.callback(root.destroy)
            worker = app.LiveWorker(5, "xysg")
            win = ui.MapWindow(root, config.load(), worker, FakeLan,
                               FakeHotkey(), FakeHotkey(), FakeHotkey())
            stack.callback(lambda: win.cancel_timers(Mock(widget=root)))

            # 1) 验证展开态采用 Windows 原生标题栏（无自定义关闭/最小化按钮），且所有图标均为矢量绘制
            self.assertFalse(root.overrideredirect())
            self.assertFalse(hasattr(win, "close_button"))
            self.assertFalse(hasattr(win, "min_button"))
            self.assertNotIn("📷", win.catch_gallery_btn.label)
            self.assertIsNotNone(win.catch_gallery_btn.icon_image)
            self.assertIsNotNone(win.compact_button.icon_image)
            self.assertIsNotNone(win.theme_button.icon_image)
            self.assertIsNotNone(win.help_button.icon_image)

            # 2) 从资源管理器/桌面双击启动（previous 不是游戏）：直接激活置前，不启动抢回前台守卫
            with (patch.object(ui, "is_game_window", return_value=False),
                  patch.object(ui, "suppress_startup_activation") as suppress,
                  patch.object(ui, "show_window") as show_win,
                  patch.object(ui, "set_foreground") as set_fg,
                  patch.object(win.root, "deiconify"),
                  patch.object(win.overlay, "attach"),
                  patch.object(win.overlay, "apply_window_mode")):
                win.show(previous=9999)
                suppress.assert_not_called()
                show_win.assert_called_with(12345, 5)
                set_fg.assert_called_with(12345)
                self.assertIsNone(getattr(win, "startup_guard_timer", None))

            # 3) 游戏在前台时启动（previous 是游戏）：维持无焦点展示并启用前台守卫
            with (patch.object(ui, "is_game_window", return_value=True),
                  patch.object(ui, "suppress_startup_activation", return_value=nullcontext()) as suppress,
                  patch.object(ui, "set_noactivate", return_value=False),
                  patch.object(ui, "show_window") as show_win,
                  patch.object(ui, "foreground", return_value=12345),
                  patch.object(ui, "mouse_down", return_value=False),
                  patch.object(ui, "is_window", return_value=True),
                  patch.object(ui, "set_foreground") as set_fg,
                  patch.object(win.root, "deiconify"),
                  patch.object(win.overlay, "attach"),
                  patch.object(win.overlay, "apply_window_mode")):
                win.show(previous=8888)
                suppress.assert_called_once()
                show_win.assert_called_with(12345, 4)
                set_fg.assert_called_with(8888)
                self.assertIsNotNone(getattr(win, "startup_guard_timer", None))

    def test_wake_message_expands_compact_and_relocates_offscreen_window(self):
        with ExitStack() as stack:
            temp = Path(stack.enter_context(TemporaryDirectory())).resolve()
            stack.enter_context(patch.object(config, "PATH", temp / "config.json"))
            stack.enter_context(patch.object(ui, "UserStore", lambda: UserStore(temp / "user.json")))
            stack.enter_context(patch.object(sweep, "ROOT", temp))
            stack.enter_context(patch.object(ui, "ROOT", temp))
            stack.enter_context(patch.object(ui, "dark_title"))
            stack.enter_context(patch.object(ui, "ancestor", return_value=12345))
            stack.enter_context(patch.object(ui, "is_process_admin", return_value=False))
            stack.enter_context(patch.object(overlay.HudHandle, "show_at"))
            stack.enter_context(patch.object(overlay.HudHandle, "hide"))
            stack.callback(set_palette, C.name)
            stack.callback(widgets.set_scale, widgets.SCALE)

            root = tk.Tk()
            root.withdraw()
            stack.callback(root.destroy)
            worker = app.LiveWorker(5, "xysg")
            win = ui.MapWindow(root, config.load(), worker, FakeLan,
                               FakeHotkey(), FakeHotkey(), FakeHotkey())
            stack.callback(lambda: win.cancel_timers(Mock(widget=root)))
            win.overlay.hwnd = 54321

            with patch.object(overlay.capture, "window_client", return_value=None):
                win.enter_compact()
            self.assertEqual(win.mode, "compact")

            win.overlay._wake_pending = True
            with (patch.object(ui, "monitor_from_window", return_value=0),
                  patch.object(ui, "set_window_pos") as set_pos,
                  patch.object(ui, "iconic", return_value=True),
                  patch.object(ui, "show_window_async") as show_async,
                  patch.object(ui, "set_foreground") as set_fg,
                  patch.object(win.root, "lift")):
                win.poll_overlay(10.0)
                self.assertEqual(win.mode, "expanded")
                self.assertFalse(win.overlay._wake_pending)
                set_pos.assert_called_once()
                show_async.assert_called_with(54321, 9)
                set_fg.assert_called_with(54321)

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_single_instance_detects_access_denied_as_already_running(self):
        fake_kernel = Mock()
        fake_kernel.CreateMutexW.return_value = 0
        with (patch("ctypes.WinDLL", return_value=fake_kernel),
              patch("ctypes.get_last_error", return_value=5)):
            handle, already = app._acquire_single_instance(wait_single=False)
            self.assertEqual(handle, 0)
            self.assertTrue(already)


if __name__ == "__main__":
    unittest.main()
