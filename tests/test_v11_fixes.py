"""Regression tests for v1.1 upstream bug fixes and manual target window selection."""
import base64
from collections import deque
from concurrent.futures import Future
import gzip
from http.client import HTTPConnection
import json
import os
from pathlib import Path
from queue import SimpleQueue
import shutil
import stat
import subprocess
import sys
import tempfile
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

import app
from bsm import (calibrate, capture, config, fsutil, hotkey, kibo_catch, lan,
                 locator, mapdata, poi, render, store, version, widgets)
from bsm.ui import MapWindow


class FileLockAndStorageTests(unittest.TestCase):
    def test_fsutil_replace_retries_permission_error_and_clears_readonly(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            src = root / "src.tmp"
            dst = root / "dst.json"
            src.write_text("new", encoding="utf-8")
            dst.write_text("old", encoding="utf-8")
            os.chmod(dst, stat.S_IREAD)
            real_replace = os.replace
            calls = []

            def flaky_replace(a, b):
                calls.append((a, b))
                if len(calls) < 2:
                    raise PermissionError("locked by antivirus")
                return real_replace(a, b)

            sleeps = []
            with patch("os.replace", side_effect=flaky_replace):
                fsutil.replace(src, dst, retries=4, sleep=sleeps.append)
            self.assertEqual(dst.read_text(encoding="utf-8"), "new")
            self.assertEqual(len(calls), 2)
            self.assertEqual(sleeps, [0.03])
            self.assertTrue(os.stat(dst).st_mode & stat.S_IWRITE)

    def test_config_save_refuses_to_overwrite_locked_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps({"calibration": {"1920x1080": [100, 100, 50]}}), encoding="utf-8")
            with (patch.object(config, "PATH", path),
                  patch.object(config, "read_settings", side_effect=PermissionError("locked")),
                  patch("time.sleep")):
                with self.assertRaises(PermissionError):
                    config.save({"zoom": 2.0})
                with self.assertRaises(PermissionError):
                    config.save_calibration("2560x1440", (1, 2, 3))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["calibration"],
                             {"1920x1080": [100, 100, 50]})

    def test_store_recovers_from_recursion_error_and_stages_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "user.json"
            s = store.UserStore(path)
            s.data["theme"] = "light"
            s.save()
            s.data["theme"] = "dark"
            s.save()
            self.assertEqual(json.loads(s.backup.read_text(encoding="utf-8"))["theme"], "light")
            # Simulate RecursionError while reading primary file.
            with patch.object(store, "_read_profile", side_effect=[RecursionError("deep"), {"theme": "light"}]):
                recovered = store.UserStore(path)
            self.assertEqual(recovered.data["theme"], "light")
            self.assertIn("存档已从备份恢复", recovered.notice)

    def test_mapdata_build_maps_uses_existing_cache_when_stamp_locked(self):
        from zipfile import ZipFile

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tiles = root / "tiles"
            cache = root / "cache"
            tiles.mkdir(parents=True)
            cache.mkdir(parents=True)
            ok, encoded = cv2.imencode(".png", np.full((256, 256, 3), 120, dtype=np.uint8))
            self.assertTrue(ok)
            with ZipFile(tiles / "xysg.zip", "w") as zf:
                zf.writestr("0_0.png", encoded.tobytes())
            for factor in mapdata.LEVELS:
                img_p, mask_p = mapdata.cache_paths(cache, "xysg", factor)
                img_p.write_bytes(b"cached-img")
                mask_p.write_bytes(b"cached-mask")
            (cache / "xysg.json").write_bytes(b"stamp")
            with patch.object(mapdata, "_read_stamp", return_value=mapdata.LOCKED):
                available = mapdata.build_maps(root, regions=["xysg"])
            self.assertEqual(available, ["xysg"])
            self.assertEqual(mapdata.cache_paths(cache, "xysg", 8)[0].read_bytes(), b"cached-img")


class CaptureAndManualWindowTests(unittest.TestCase):
    def test_is_game_name_variants_and_exclusions(self):
        for valid in ("AzurPromilia", "azurpromilia", "AzurPromiliaJP", "AzurPromilia_JP",
                      "AzurPromilia (EN)", "AzurPromilia-Win64-Shipping", "AzurPromiliaJP-Win64-Shipping"):
            with self.subTest(valid=valid):
                self.assertTrue(capture.is_game_name(valid))
        for invalid in ("AzurPromiliaLauncher", "AzurPromilia_Setup", "AzurPromiliaUpdater",
                        "AzurPromiliaCrash", "Chrome", "AzurPromiliaSomethingVeryLong"):
            with self.subTest(invalid=invalid):
                self.assertFalse(capture.is_game_name(invalid))

    def test_capture_recovers_from_screenshot_error_with_backoff(self):
        from mss.exception import ScreenShotError

        fake_screen = Mock()
        fake_screen.grab.side_effect = [ScreenShotError("display lost"), np.zeros((290, 310, 4), dtype=np.uint8)]
        with (patch("mss.mss", return_value=fake_screen) as factory,
              patch.object(capture, "find_game", return_value=17),
              patch.object(capture, "window_client", return_value=(0, 0, 2560, 1440)),
              patch.object(capture, "foreground", return_value=17, create=True),
              patch.object(capture, "window_from_point", create=True),
              patch.object(capture, "ancestor", return_value=17, create=True),
              patch.object(capture, "load", return_value={"calibration": {"2560x1440": [193, 165, 123]}})):
            cap = capture.Capture()
            frame, state = cap.grab(10.0)
            self.assertIsNone(frame)
            self.assertEqual(state, "抓屏失败")
            self.assertIsNone(cap.screen)
            # Still in backoff window (0.5s)
            frame2, state2 = cap.grab(10.2)
            self.assertIsNone(frame2)
            self.assertEqual(state2, "抓屏失败")
            self.assertEqual(factory.call_count, 1)
            # After backoff elapses, recreates mss and succeeds
            frame3, state3 = cap.grab(10.6)
            self.assertIsNotNone(frame3)
            self.assertIsNone(state3)
            self.assertEqual(factory.call_count, 2)

    def test_manual_target_window_locks_hwnd_and_skips_config_calibration_save(self):
        fake_screen = Mock()
        fake_screen.grab.return_value = np.zeros((290, 310, 4), dtype=np.uint8)
        with (tempfile.TemporaryDirectory() as directory,
              patch.object(config, "PATH", Path(directory) / "config.json"),
              patch("mss.mss", return_value=fake_screen),
              patch.object(capture, "find_game", return_value=99) as finder,
              patch.object(capture, "is_window", side_effect=lambda h: h == 42, create=True),
              patch.object(capture, "window_client", return_value=(0, 0, 1920, 1080)) as client,
              patch.object(capture, "foreground", return_value=42, create=True),
              patch.object(capture, "window_from_point", create=True),
              patch.object(capture, "ancestor", return_value=42, create=True),
              patch.object(capture.Capture, "_calibrate")):
            cap = capture.Capture()
            cap.set_manual_hwnd(42)
            frame, state = cap.grab(0.0)
            self.assertIsNotNone(frame)
            self.assertIsNone(state)
            self.assertEqual(cap.hwnd, 42)
            finder.assert_not_called()

            # Confirmed fix in manual mode must not persist browser/cloud calibration into config.json
            cap.circle = (200.0, 220.0, 90.0)
            cap.report("已定位", 1.0)
            self.assertEqual(config.load()["calibration"], {})

            # Minimized manual window gives friendly status
            client.return_value = None
            frame_min, state_min = cap.grab(2.0)
            self.assertIsNone(frame_min)
            self.assertEqual(state_min, "目标窗口不可见")

            # Closed manual window reports closed status
            cap.set_manual_hwnd(777)
            frame_closed, state_closed = cap.grab(3.0)
            self.assertIsNone(frame_closed)
            self.assertEqual(state_closed, "已选窗口已关闭")

            # Resetting back to auto resumes find_game()
            cap.set_manual_hwnd(None)
            client.return_value = (0, 0, 1920, 1080)
            cap.grab(4.0)
            finder.assert_called()

    def test_calibrate_empty_clipped_roi_is_padded_safely(self):
        bounds, padding = calibrate.clipped_roi((-50, -40, -10, -5), 800, 600)
        self.assertEqual(bounds, (0, 0, 0, 0))
        padded = calibrate.pad_roi(np.zeros((0, 0, 3), dtype=np.uint8), padding)
        self.assertEqual(padded.shape, (35, 40, 3))

    def test_channel_detection_cloud_pages_preferred_window_and_dpi_recalibration(self):
        # TapTap / Chinese titles & channel exe matching; exclude browser / video pages.
        self.assertTrue(capture._matches_local_game("AzurPromilia_TapTap", "UnityWndClass", "", 1920, 1080))
        self.assertTrue(capture._matches_local_game("game_client", "UnrealWindow", "蓝色星原：旅谣", 1920, 1080))
        self.assertFalse(capture._matches_local_game("chrome", "Chrome_WidgetWin_1", "蓝色星原：旅谣 - Chrome", 1920, 1080))
        self.assertTrue(capture.cloud_page("云·蓝色星原：旅谣 - 网易云游戏"))
        self.assertFalse(capture.cloud_page("蓝色星原云玩攻略 - 哔哩哔哩"))
        self.assertFalse(capture.cloud_page("云·蓝色星原 - TapTap 论坛"))

        # preferred_game_window matches exe + class and prefers picked_hwnd / title keyword
        pref = capture.GameWindowPreference({"exe_stem": "chrome", "class": "Chrome_WidgetWin_1", "title": "云·蓝色星原"})
        pref.picked_hwnd = 22
        wins = [
            (11, "chrome", "Chrome_WidgetWin_1", "Google", 1920, 1080),
            (22, "chrome", "Chrome_WidgetWin_1", "云·蓝色星原 - Chrome", 1600, 900),
            (33, "edge", "Chrome_WidgetWin_1", "云·蓝色星原", 1920, 1080),
        ]
        self.assertEqual(capture.preferred_game_window(wins, pref)[0], 22)

        # DPI change triggers recalibration because client_key includes DPI.
        fake_screen = Mock()
        fake_screen.grab.return_value = np.zeros((290, 310, 4), dtype=np.uint8)
        with (patch("mss.mss", return_value=fake_screen),
              patch.object(capture, "find_game", return_value=17),
              patch.object(capture, "window_client", return_value=(0, 0, 1920, 1080)),
              patch.object(capture, "foreground", return_value=17, create=True),
              patch.object(capture, "window_from_point", create=True),
              patch.object(capture, "ancestor", return_value=17, create=True),
              patch.object(capture, "load", return_value={"calibration": {"1920x1080": [144, 123, 92]}}),
              patch.object(capture.Capture, "window_dpi", side_effect=[96, 144]),
              patch.object(capture.Capture, "_calibrate") as cal):
            cap = capture.Capture()
            cap.grab(0.0)
            self.assertEqual(cap.client_key[:3], (17, 1920, 1080))
            self.assertEqual(cap.client_key[4], 96)
            cal.assert_not_called()  # initial same-resolution grab hits calibration cache
            cap.grab(1.0)
            self.assertEqual(cap.client_key[:3], (17, 1920, 1080))
            self.assertEqual(cap.client_key[4], 144)
            # DPI change invalidates cached circle and triggers fresh calibration
            cal.assert_called_once_with(0, 0, 1920, 1080, "1920x1080", recover=False)

    def test_mapdata_read_stamp_retries_transient_oserror(self):
        calls = 0

        def flaky():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise PermissionError("antivirus lock")
            return b"stamp-ok"

        fake_path = Mock()
        fake_path.read_bytes.side_effect = flaky
        out = mapdata._read_stamp(fake_path, sleep=lambda _s: None)
        self.assertEqual(out, b"stamp-ok")
        self.assertEqual(calls, 2)


class LocatorFogAndContinuityTests(unittest.TestCase):
    def test_fog_frame_returns_fog_state_and_disables_matchable(self):
        frame = np.full((290, 310, 3), 24, dtype=np.uint8)
        tracker = locator.Tracker(Mock())
        with patch.object(locator, "minimap_visible", return_value=True):
            fix, state, _ = tracker.step(frame, 1.0)
        self.assertIsNone(fix)
        self.assertEqual(state, locator.FOG_STATE)
        self.assertTrue(tracker.fogged)
        self.assertFalse(tracker.matchable)

    def test_weak_track_and_continuity_relock_promote_provisional(self):
        matcher = Mock()
        confirmed = locator.Fix("xysg", 500.0, 500.0, 1.74, 0.72, 0.25)
        tracker = locator.Tracker(matcher)
        tracker.lock(confirmed, 1.0)
        tracker.visible = True
        tracker.matchable = True

        # Weak track with strong local uniqueness keeps provisional lock
        weak = locator.Fix("xysg", 505.0, 502.0, 1.74, 0.43, 0.12)
        matcher.local.return_value = weak
        matcher.continuity.return_value = weak
        with patch.object(locator, "minimap_visible", return_value=True):
            fix, state, _ = tracker.step(object(), 1.2)
        self.assertEqual(fix, weak)
        self.assertEqual(state, "已定位")
        self.assertTrue(tracker.provisional)


class WorkerAndOcrTests(unittest.TestCase):
    def test_worker_restarts_up_to_five_times_then_reports_error(self):
        worker = app.LiveWorker(5, None)
        worker.stop = Mock()
        worker.stop.is_set.return_value = False
        worker.stop.wait.return_value = False
        calls = 0

        def fail_track(*_):
            nonlocal calls
            calls += 1
            raise RuntimeError("boom")

        with (patch.object(worker, "load_maps", return_value={"xysg": Mock()}),
              patch.object(app, "Matcher"),
              patch.object(app, "Capture", return_value=Mock()),
              patch.object(worker, "track", side_effect=fail_track)):
            worker.run()
        self.assertEqual(calls, 6)
        statuses = [payload for kind, payload in worker.drain() if kind == "status"]
        self.assertIn("定位出错，正在重启定位…", statuses)
        self.assertEqual(statuses[-1], "运行错误，请查看日志")

    def test_sample_optional_isolates_errors_and_pauses_after_five(self):
        worker = app.LiveWorker(5, None)
        calls = 0

        def broken():
            nonlocal calls
            calls += 1
            raise RuntimeError("ocr fail")

        for _ in range(7):
            self.assertIsNone(worker.sample_optional("抓捕识别", broken))
        self.assertEqual(calls, 5)
        self.assertIn("抓捕识别", worker.sampling_paused)

    def test_worker_forwards_manual_target_window_to_capture(self):
        worker = app.LiveWorker(5, None)
        worker.stop = Mock()
        worker.stop.is_set.side_effect = [False, False, True]
        worker.stop.wait.return_value = False
        cap = Mock(window_snapshot=(None, None, None), circle=None, client_key=None, last_good=0)
        calls = []

        def fake_grab(now, cb, defer_recovery=False):
            calls.append(now)
            if len(calls) == 1:
                worker.set_target_window(4242)
            return None, "未找到游戏"

        cap.grab.side_effect = fake_grab
        worker.track(cap, Mock(), Mock())
        self.assertEqual([c.args[0] for c in cap.set_manual_hwnd.call_args_list], [None, 4242])

    def test_winocr_closes_software_bitmap_and_caps_max_dimension(self):
        ocr = kibo_catch.WinOcr()
        ocr._engine = Mock()
        ocr._max_dim = 1000
        ocr._loop = Mock()
        ocr._loop.run_until_complete.return_value = SimpleNamespace(lines=[SimpleNamespace(text="星彩 奇波")])
        exited = []
        created_sizes = []

        class FakeBitmap:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                exited.append(True)
                return False

        fake_imaging = SimpleNamespace(
            BitmapAlphaMode=SimpleNamespace(PREMULTIPLIED=1),
            BitmapPixelFormat=SimpleNamespace(BGRA8=1),
            SoftwareBitmap=SimpleNamespace(
                create_copy_from_buffer=lambda buf, fmt, w, h, alpha: (created_sizes.append((w, h)), FakeBitmap())[1]
            ),
        )
        fake_crypto = SimpleNamespace(CryptographicBuffer=SimpleNamespace(create_from_byte_array=lambda data: data))
        modules = {
            "winrt.windows.graphics.imaging": fake_imaging,
            "winrt.windows.security.cryptography": fake_crypto,
        }
        big_img = np.zeros((300, 2400, 3), dtype=np.uint8)
        with patch.dict(sys.modules, modules):
            text = ocr.recognize(big_img)
        self.assertEqual(text, "星彩奇波")
        self.assertEqual(exited, [True])
        self.assertEqual(len(created_sizes), 1)
        self.assertLessEqual(max(created_sizes[0]), 1000)


class LanAndWebStabilityTests(unittest.TestCase):
    def test_load_token_preserves_existing_file_when_locked(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "lan.json"
            path.write_text('{"token":"abcdefghijkl"}', encoding="utf-8")
            with patch.object(Path, "read_text", side_effect=PermissionError("locked")):
                token = lan.load_token(path)
            self.assertRegex(token, lan.TOKEN)
            self.assertEqual(path.read_text(encoding="utf-8"), '{"token":"abcdefghijkl"}')

    def test_serve_tolerates_transient_oserror(self):
        server = lan.LanServer()
        http = Mock()
        http.stopped = Mock()
        calls = 0

        def handle():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OSError("sleep wake")
            http.stopped.is_set.return_value = True

        http.stopped.is_set.return_value = False
        http.handle_request.side_effect = handle
        server.http = http
        with patch("time.sleep"):
            server.serve()
        self.assertEqual(calls, 2)
        http.server_close.assert_called_once()

    def test_api_state_reports_events_full_header(self):
        with tempfile.TemporaryDirectory() as directory:
            server = lan.LanServer(token_path=Path(directory) / "lan.json")
            port = server.start(port=0, host="127.0.0.1")
            try:
                server.publish_state({"region": "xysg", "state": "已定位"})
                server.clients = lan.SSE_CLIENT_LIMIT
                conn = HTTPConnection("127.0.0.1", port, timeout=3)
                try:
                    conn.request("GET", f"/api/state?k={server.token}")
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.getheader("X-Events-Full"), "1")
                    resp.read()
                finally:
                    conn.close()
            finally:
                server.stop()

    def test_web_min_zoom_unknown_category_and_routes_intact(self):
        html = (Path(__file__).resolve().parents[1] / "bsm/web/index.html").read_text(encoding="utf-8")
        self.assertIn("SSE_STALE_MS", html)
        self.assertIn("X-Events-Full", html)
        self.assertIn("链接已失效，请在电脑上重新扫码", html)
        self.assertIn("function drawRoutes()", html)
        self.assertIn("sweepBar", html)
        self.assertIn("未探索区域", html)
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js unavailable")
        snippet = """
const assert = require("node:assert/strict");
const SIZE = 8192;
let width = 0, height = 0;
function minZoom() { return Math.max(1e-4, Math.min(.08, width / SIZE, height / SIZE)); }
assert.equal(minZoom(), 1e-4);
const categories = {};
const UNKNOWN_CATEGORY = {icon:null, group:"", color:"#586577"};
function category(p) { return categories[p.category] || UNKNOWN_CATEGORY; }
assert.equal(category({category:"unknown"}).color, "#586577");
"""
        subprocess.run([node, "-"], input=snippet, encoding="utf-8",
                       creationflags=0x08000000, check=True)


class SmallBoundaryAndUITests(unittest.TestCase):
    def test_version_is_1_3_2(self):
        self.assertEqual(version.VERSION, "1.4.1")

    def test_scale_length_float_rounding_edge(self):
        # Previously raised ValueError: max() iterable argument is empty
        self.assertEqual(render.scale_length(100 / 1000.0000000000001), 1000)

    def test_poi_decode_text_handles_recursion_error(self):
        payload = base64.b64encode(gzip.compress(b"{}")).decode("ascii")
        with patch("json.loads", side_effect=RecursionError("too deep")):
            with self.assertRaises(ValueError):
                poi.decode_text(f'"{payload}"')

    def test_darklist_drag_thumb_handles_none_bounds(self):
        fake = SimpleNamespace(thumb_drag=(10, 0), rows=(), canvas=Mock(), thumb=lambda: None)
        widgets.DarkList.drag_thumb(fake, SimpleNamespace(y=20))
        self.assertIsNone(fake.thumb_drag)

    def test_hotkey_binding_close_does_not_hang_without_thread_id(self):
        binding = hotkey._Binding("Ctrl+M", Mock(), 1)
        binding.close()  # Must return cleanly without starting/hanging

    def test_settings_target_window_picker_and_fog_chip(self):
        try:
            root = tk.Tk()
            root.withdraw()
        except tk.TclError as err:
            self.skipTest(f"Tk unavailable: {err}")
        worker = app.LiveWorker(5, None)
        real_poll = MapWindow.poll
        with (tempfile.TemporaryDirectory() as directory,
              patch.object(store, "ROOT", Path(directory)),
              patch.object(config, "PATH", Path(directory) / "config.json"),
              patch.object(MapWindow, "poll", lambda self: None)):
            settings = config.load()
            hotkey_mock = Mock(events=SimpleQueue())
            win = MapWindow(root, settings, worker, lambda g: Mock(), hotkey_mock)
            try:
                # Open picker with mocked cloud-gaming window
                sample_windows = [(12345, "蓝色星原 - 网易云游戏 - Chrome", "chrome.exe", 1920, 1080)]
                with patch("bsm.settings_panel.list_candidate_windows", return_value=sample_windows):
                    win.open_target_window_picker()
                    self.assertIsNotNone(win.target_picker)
                    self.assertEqual(len(win._target_picker_items), 1)
                    win._confirm_target_picker(0)
                self.assertEqual(win.target_window_hwnd, 12345)
                self.assertEqual(worker.manual_hwnd, 12345)
                self.assertIn("chrome.exe", win.target_window_text.get())

                win.reset_target_window()
                self.assertIsNone(win.target_window_hwnd)
                self.assertIsNone(worker.manual_hwnd)
                self.assertEqual(win.target_window_text.get(), "当前：自动识别游戏窗口")

                # FOG_STATE maps to "wait" chip level
                worker.events.put(("frame", (0, None, locator.FOG_STATE, 5.0, 5.0, None)))
                with patch.object(root, "after", return_value=None):
                    real_poll(win)
                self.assertEqual(win.chip.text, locator.FOG_STATE)
                self.assertEqual(win.chip.level, "wait")
            finally:
                win.close()


if __name__ == "__main__":
    unittest.main()
