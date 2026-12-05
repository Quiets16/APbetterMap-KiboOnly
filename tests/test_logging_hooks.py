import logging
import sys
import threading
import unittest

from bsm import config


class LoggingHooksTests(unittest.TestCase):
    def test_install_exception_hooks_logs_uncaught_thread_error(self):
        orig_sys = sys.excepthook
        orig_thr = getattr(threading, "excepthook", None)
        orig_installed = config._HOOKS_INSTALLED
        try:
            config._HOOKS_INSTALLED = False
            config.install_exception_hooks()
            self.assertTrue(config._HOOKS_INSTALLED)

            def _boom():
                raise RuntimeError("thread-crash-sentinel")

            with self.assertLogs(level="ERROR") as captured:
                t = threading.Thread(target=_boom, name="测试异常线程")
                t.start()
                t.join(timeout=5)
            joined = "\n".join(captured.output)
            self.assertIn("后台线程 [测试异常线程] 未捕获异常", joined)
            self.assertIn("thread-crash-sentinel", joined)
        finally:
            sys.excepthook = orig_sys
            if orig_thr is not None:
                threading.excepthook = orig_thr
            config._HOOKS_INSTALLED = orig_installed

    def test_log_environment_summary_emits_structured_info(self):
        with self.assertLogs(level="INFO") as captured:
            config.log_environment_summary(
                "1.3", {"hz": 5}, is_admin=True, target_window=None,
                screen_size="2560x1600", dpi_scale=1.5,
            )
        joined = "\n".join(captured.output)
        self.assertIn("启动环境:", joined)
        self.assertIn("version=1.3", joined)
        self.assertIn("admin=True", joined)
        self.assertIn("screen=2560x1600", joined)
        self.assertIn("dpi_scale=1.50", joined)
        self.assertIn("target=auto", joined)

    def test_capture_logs_target_window_switch_once_per_geometry_change(self):
        from unittest.mock import Mock, patch
        import numpy as np
        from bsm import capture as cap_mod

        fake_screen = Mock()
        fake_screen.grab.return_value = np.zeros((160, 160, 4), dtype=np.uint8)
        cap = cap_mod.Capture()
        cap.screen = fake_screen
        cap.calibration = {}
        with (patch.object(cap_mod, "find_game", return_value=777),
              patch.object(cap_mod, "is_window_foreground", return_value=True),
              patch.object(cap_mod, "window_client", return_value=(0, 0, 1920, 1080)),
              patch.object(cap_mod, "window_info", return_value=("AzurPromilia", "UnityWndClass", "蓝色星原")),
              patch.object(cap_mod, "monitor_from_window", return_value=1, create=True),
              patch.object(cap_mod, "window_from_point", return_value=777, create=True),
              patch.object(cap_mod, "ancestor", return_value=777, create=True),
              patch.object(cap, "window_dpi", return_value=96),
              patch.object(cap, "_calibrate")):
            with self.assertLogs(level="INFO") as captured:
                cap.grab(1.0)
                cap.grab(1.2)
        switch_lines = [line for line in captured.output if "目标窗口已切换:" in line]
        self.assertEqual(len(switch_lines), 1)
        self.assertIn("exe=AzurPromilia", switch_lines[0])
        self.assertIn("class=UnityWndClass", switch_lines[0])
        self.assertIn("size=1920x1080", switch_lines[0])
        self.assertIn("dpi=96", switch_lines[0])
        self.assertNotIn("蓝色星原", switch_lines[0])


if __name__ == "__main__":
    unittest.main()
