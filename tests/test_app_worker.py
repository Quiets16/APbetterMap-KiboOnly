import unittest
from unittest.mock import Mock, patch

import numpy as np

import app
from bsm import capture as cap_mod
from bsm.kibo_catch import CatchFrame
from bsm.locator import FOG_STATE, Fix
from bsm.mount import MountObservation, MountState


class WorkerTests(unittest.TestCase):
    def test_missing_region_does_not_block_local_tracking(self):
        worker = app.LiveWorker(5, None)
        worker.track = Mock()
        with (patch.object(app, "build_maps", return_value=["xysg"]),
              patch.object(app, "MapData") as data,
              patch.object(app, "Matcher") as matcher,
              patch.object(app, "Capture")):
            worker.run()
        events = list(worker.drain())
        maps_events = [event for event in events if event[0] == "maps"]
        self.assertEqual(maps_events, [("maps", {"xysg": data.return_value})])
        loading = [payload for kind, payload in events if kind == "loading"]
        self.assertTrue(loading and loading[0].startswith(("正在读取地图", "正在生成地图缓存")))
        self.assertIsNone(loading[-1])  # 加载结束时收起加载卡片
        matcher.assert_called_once_with({"xysg": data.return_value})
        worker.track.assert_called_once()

    def test_unavailable_game_polls_at_one_hz(self):
        worker = app.LiveWorker(15, None)
        worker.stop = Mock()
        worker.stop.is_set.side_effect = [False, True]
        capture = Mock(window_snapshot=(None, None, None))
        capture.grab.return_value = None, "未找到游戏"
        executor = Mock()
        with patch.object(app, "perf_counter", return_value=0):
            worker.track(capture, Mock(), executor)
        worker.stop.wait.assert_called_once_with(1)
        executor.submit.assert_not_called()

    def test_catch_check_runs_when_non_none_frame_fails_localization_and_clears_on_fix(self):
        worker = app.LiveWorker(15, "xysg")
        worker.sweep_active.set()
        worker.stop = Mock()
        worker.stop.is_set.side_effect = [False, False, True]

        capture = Mock()
        roi_frame = np.full((64, 64, 3), 120, dtype=np.uint8)
        full_frame = np.full((120, 200, 3), 180, dtype=np.uint8)
        capture.grab.side_effect = [(roi_frame, None), (roi_frame, None)]
        capture.grab_client.return_value = full_frame
        capture.grab_mount_roi.return_value = (None, None)
        capture.window_snapshot = (101, (0, 0, 1280, 720), (20, 10, 160, 160))

        tracker = Mock()
        tracker.visible = False
        tracker.region = "xysg"
        tracker.step.side_effect = [
            (None, "小地图不可见", None),
            (Fix("xysg", 100.0, 200.0, 0.9, 1.0), "已定位", "track"),
        ]

        detected = CatchFrame(True, True, prefix="星彩", name="星彩蒜绒", shiny=True)
        with (patch.object(app, "Tracker", return_value=tracker),
              patch.object(app, "analyze_catch_frame", return_value=detected) as analyze_mock,
              patch.object(app, "estimate_heading", return_value=0.0),
              patch.object(app, "perf_counter", side_effect=[1.0, 1.01, 1.02, 1.8, 1.81, 1.82])):
            worker.track(capture, Mock(), Mock())

        self.assertEqual(capture.grab_client.call_count, 1)
        self.assertEqual(capture.grab_mount_roi.call_count, 1)
        analyze_mock.assert_called_once_with(full_frame)
        raw_events = list(worker.drain())
        events = [evt for evt, _ in raw_events]
        self.assertIn("catch_frame", events)
        self.assertIn("catch_clear", events)
        self.assertLess(events.index("catch_frame"), events.index("catch_clear"))
        catch_payload = next(pl for evt, pl in raw_events if evt == "catch_frame")
        self.assertEqual(catch_payload[0], detected)
        self.assertEqual(catch_payload[1].shape, full_frame.shape)

    def test_mount_state_decoupled_from_map_tracking_and_resets_when_game_lost(self):
        worker = app.LiveWorker(15, "xysg")
        worker.sweep_active.set()
        worker.catch_active.clear()
        worker.stop = Mock()
        worker.stop.is_set.side_effect = [False, False, False, False, False, True]

        capture = Mock()
        roi_frame = np.full((64, 64, 3), 120, dtype=np.uint8)
        mount_roi = np.full((90, 260, 3), 80, dtype=np.uint8)
        capture.grab.side_effect = [
            (roi_frame, None),
            (roi_frame, None),
            (roi_frame, None),
            (roi_frame, None),
            (None, "未找到游戏"),
        ]
        capture.grab_mount_roi.return_value = (mount_roi, (1280, 720))
        capture.window_snapshot = (101, (0, 0, 1280, 720), (20, 10, 160, 160))

        tracker = Mock()
        tracker.visible = True
        tracker.matchable = False
        tracker.region = "xysg"
        tracker.step.side_effect = [
            (Fix("xysg", 100.0, 200.0, 0.9, 1.0), "已定位", "track"),
            (Fix("xysg", 100.0, 200.0, 0.9, 1.0), "跟踪中(弱)", "track"),
            (None, "搜索中", None),
            (None, FOG_STATE, None),
            (None, "小地图不可见", None),
        ]

        obs_mounted = MountObservation(MountState(True, True), kind="mounted", reason="standard", layout="height")
        times = []
        for idx in range(5):
            base = 1.0 + idx * 0.4
            times.extend([base, base + 0.01, base + 0.02])

        with (patch.object(app, "Tracker", return_value=tracker),
              patch.object(app, "inspect_mount_state", return_value=obs_mounted) as inspect_mock,
              patch.object(app, "estimate_heading", return_value=0.0),
              patch.object(app, "perf_counter", side_effect=times)):
            worker.track(capture, Mock(), Mock())

        # Mount detection continued during weak tracking, searching, and fog without resetting.
        self.assertEqual(inspect_mock.call_count, 4)
        mount_events = [payload for evt, payload in worker.drain() if evt == "mount_state"]
        self.assertEqual(mount_events, [MountState(True, True), MountState(False, False)])

    def test_mount_state_resets_immediately_on_catch_screen(self):
        worker = app.LiveWorker(15, "xysg")
        worker.sweep_active.set()
        worker.stop = Mock()
        worker.stop.is_set.side_effect = [False, False, True]

        capture = Mock()
        roi_frame = np.full((64, 64, 3), 120, dtype=np.uint8)
        mount_roi = np.full((90, 260, 3), 80, dtype=np.uint8)
        full_frame = np.full((120, 200, 3), 180, dtype=np.uint8)
        capture.grab.side_effect = [(roi_frame, None), (roi_frame, None)]
        capture.grab_mount_roi.return_value = (mount_roi, (1280, 720))
        capture.grab_client.return_value = full_frame
        capture.window_snapshot = (101, (0, 0, 1280, 720), (20, 10, 160, 160))

        tracker = Mock()
        tracker.visible = True
        tracker.matchable = False
        tracker.region = "xysg"
        tracker.step.side_effect = [
            (Fix("xysg", 100.0, 200.0, 0.9, 1.0), "已定位", "track"),
            (None, "小地图不可见", None),
        ]

        obs_mounted = MountObservation(MountState(True, True), kind="mounted", reason="standard")
        with (patch.object(app, "Tracker", return_value=tracker),
              patch.object(app, "inspect_mount_state", return_value=obs_mounted),
              patch.object(app, "analyze_catch_frame", return_value=CatchFrame(True, False)),
              patch.object(app, "estimate_heading", return_value=0.0),
              patch.object(app, "perf_counter", side_effect=[1.0, 1.01, 1.02, 2.0, 2.01, 2.02])):
            worker.track(capture, Mock(), Mock())

        mount_events = [payload for evt, payload in worker.drain() if evt == "mount_state"]
        self.assertEqual(mount_events, [MountState(True, True), MountState(False, False)])

    def test_capture_is_window_foreground_and_unobstructed_mount_roi(self):
        with (patch.object(cap_mod, "foreground", return_value=500, create=True),
              patch.object(cap_mod, "get_window", side_effect=lambda h, _: 100 if h == 500 else 0, create=True)):
            self.assertTrue(cap_mod.is_window_foreground(100))
            self.assertFalse(cap_mod.is_window_foreground(200))

        fake_screen = Mock()
        fake_screen.grab.return_value = np.zeros((100, 300, 4), dtype=np.uint8)
        cap = cap_mod.Capture()
        cap.hwnd = 100
        cap.screen = fake_screen
        with (patch.object(cap_mod, "window_client", return_value=(0, 0, 1920, 1080)),
              patch.object(cap_mod, "is_window_foreground", return_value=False),
              patch.object(cap, "_roi_unobstructed", return_value=True)):
            img, size = cap.grab_mount_roi()
            self.assertIsNotNone(img)
            self.assertEqual(size, (1920, 1080))

        with (patch.object(cap_mod, "window_client", return_value=(0, 0, 1920, 1080)),
              patch.object(cap_mod, "is_window_foreground", return_value=False),
              patch.object(cap, "_roi_unobstructed", return_value=False)):
            img, size = cap.grab_mount_roi()
            self.assertIsNone(img)
            self.assertIsNone(size)


if __name__ == "__main__":
    unittest.main()
