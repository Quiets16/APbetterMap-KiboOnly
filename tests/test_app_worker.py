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
        self.assertEqual(analyze_mock.call_count, 1)
        self.assertIs(analyze_mock.call_args.args[0], full_frame)
        self.assertIn("frame_diff", analyze_mock.call_args.kwargs)
        self.assertIn("sharpness", analyze_mock.call_args.kwargs)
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
        worker.stop.is_set.side_effect = [False, False, False, True]

        capture = Mock()
        roi_frame = np.full((64, 64, 3), 120, dtype=np.uint8)
        mount_roi = np.full((90, 260, 3), 80, dtype=np.uint8)
        full_frame = np.full((120, 200, 3), 180, dtype=np.uint8)
        capture.grab.side_effect = [(roi_frame, None), (roi_frame, None), (roi_frame, None)]
        capture.grab_mount_roi.return_value = (mount_roi, (1280, 720))
        capture.grab_client.return_value = full_frame
        capture.window_snapshot = (101, (0, 0, 1280, 720), (20, 10, 160, 160))

        tracker = Mock()
        tracker.visible = True
        tracker.matchable = False
        tracker.region = "xysg"
        tracker.step.side_effect = [
            (Fix("xysg", 100.0, 200.0, 0.9, 1.0), "已定位", "track"),
            (Fix("xysg", 100.0, 200.0, 0.9, 1.0), "已定位", "track"),
            (None, "小地图不可见", None),
        ]

        obs_mounted = MountObservation(MountState(True, True), kind="mounted", reason="standard")
        with (patch.object(app, "Tracker", return_value=tracker),
              patch.object(app, "inspect_mount_state", return_value=obs_mounted),
              patch.object(app, "analyze_catch_frame", return_value=CatchFrame(True, False)),
              patch.object(app, "estimate_heading", return_value=0.0),
              patch.object(app, "perf_counter", side_effect=[
                  1.0, 1.01, 1.02, 1.4, 1.41, 1.42, 2.0, 2.01, 2.02
              ])):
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

    def test_live_events_coalesces_telemetry_and_preserves_discrete_order(self):
        ev = app.LiveEvents()
        ev.put(("frame", 1))
        ev.put(("maps", {"xysg": "m"}))
        ev.put(("frame", 2))
        ev.put(("status", "正在校准小地图"))
        ev.put(("status", "其他状态"))
        ev.put(("status", "正在校准小地图"))
        ev.put(("ocr_capability", "n1"))
        ev.put(("ocr_capability", "n2"))
        ev.put(("roi", (1, None, None)))
        ev.put(("roi", (2, None, None)))
        ev.put(("mount_state", MountState(True, True)))
        ev.put(("mount_state", MountState(False, False)))

        drained = []
        while True:
            try:
                drained.append(ev.get_nowait())
            except Exception:
                break
        # Telemetry slots keep only the latest value; discrete events preserve full sequence.
        self.assertEqual([p for k, p in drained if k == "frame"], [2])
        self.assertEqual([p for k, p in drained if k == "ocr_capability"], ["n2"])
        self.assertEqual([p for k, p in drained if k == "roi"], [(2, None, None)])
        self.assertEqual([p for k, p in drained if k == "status" and p == "正在校准小地图"], ["正在校准小地图"])
        self.assertIn(("status", "其他状态"), drained)
        self.assertEqual([p for k, p in drained if k == "mount_state"],
                         [MountState(True, True), MountState(False, False)])

    def test_notify_manual_dismount_suppresses_fading_hud_and_clears_early_on_foot(self):
        worker = app.LiveWorker(15, "xysg")
        worker.sweep_active.set()
        worker.catch_active.clear()
        worker.stop = Mock()
        worker.stop.is_set.side_effect = [False, False, False, False, False, False, True]

        capture = Mock(cloud=False, is_foreground=True)
        roi_frame = np.full((64, 64, 3), 120, dtype=np.uint8)
        mount_roi = np.full((90, 260, 3), 80, dtype=np.uint8)
        capture.grab.side_effect = [(roi_frame, None)] * 6
        capture.grab_mount_roi.return_value = (mount_roi, (1280, 720))
        capture.window_snapshot = (101, (0, 0, 1280, 720), (20, 10, 160, 160))

        tracker = Mock(visible=True, matchable=False, region="xysg")
        tracker.step.side_effect = [(Fix("xysg", 100.0, 200.0, 0.9, 1.0), "已定位", "track")] * 6

        obs_mounted = MountObservation(MountState(True, True), kind="mounted", reason="standard")
        obs_foot = MountObservation(MountState(False, False), kind="on_foot", reason="foot_hud")
        # Frames 1-2: 2-frame confirm mounted; then T pressed -> Frame 3 (fading mounted) suppressed;
        # Frame 4: on_foot clears suppression early; Frames 5-6: 2-frame confirm remounted!
        inspect_seq = [obs_mounted, obs_mounted, obs_mounted, obs_foot, obs_mounted, obs_mounted]
        step_idx = 0

        def fake_inspect(*_args, **_kwargs):
            nonlocal step_idx
            res = inspect_seq[step_idx]
            step_idx += 1
            if step_idx == 2:
                worker.notify_manual_dismount()
            return res

        times = []
        for idx in range(6):
            base = 1.0 + idx * 0.35
            times.extend([base, base + 0.01, base + 0.02])

        with (patch.object(app, "Tracker", return_value=tracker),
              patch.object(app, "inspect_mount_state", side_effect=fake_inspect),
              patch.object(app, "estimate_heading", return_value=0.0),
              patch.object(app, "perf_counter", side_effect=times)):
            worker.track(capture, Mock(), Mock())

        mount_events = [payload for evt, payload in worker.drain() if evt == "mount_state"]
        # First mount emits True; Frame 3 fading mount is suppressed; Frames 5-6 remount emit True again.
        self.assertEqual(mount_events, [MountState(True, True), MountState(True, True)])

    def test_star_bond_sampling_error_is_isolated_and_winocr_retries(self):
        worker = app.LiveWorker(15, "xysg")
        # 回归测试：星结识别连续报错应被 sample_optional 隔离并暂停，不可因漏键触发 KeyError
        for i in range(6):
            res = worker.sample_optional("星结识别", Mock(side_effect=RuntimeError("sb boom")), now=10.0 + i)
            self.assertIsNone(res)
        self.assertIn("星结识别", worker.sampling_paused)

        # 未注册的任意新采样特征也应自动被 defaultdict 隔离
        self.assertIsNone(worker.sample_optional("自定义采样", Mock(side_effect=ValueError("bad")), now=20.0))

        from bsm import kibo_catch
        ocr = kibo_catch.WinOcr()
        ocr.disable("系统 OCR 未就绪")
        self.assertTrue(ocr.unavailable)
        self.assertIn("系统 OCR 未就绪", ocr.notice)
        with patch.object(kibo_catch, "monotonic", return_value=ocr._retry_at - 1.0):
            ocr.initialize()
            self.assertTrue(ocr.unavailable)

    def test_catch_check_skipped_when_minimap_visible_during_searching(self):
        worker = app.LiveWorker(15, "xysg")
        worker.sweep_active.set()
        worker.stop = Mock()
        worker.stop.is_set.side_effect = [False, True]

        capture = Mock(cloud=False, is_foreground=True)
        roi_frame = np.full((64, 64, 3), 120, dtype=np.uint8)
        capture.grab.return_value = (roi_frame, None)
        capture.grab_mount_roi.return_value = (None, None)
        capture.window_snapshot = (101, (0, 0, 1280, 720), (20, 10, 160, 160))

        tracker = Mock(visible=True, matchable=True, region="xysg")
        tracker.step.return_value = (None, "搜索中", None)
        tracker.search_due.return_value = False

        with (patch.object(app, "Tracker", return_value=tracker),
              patch.object(app, "analyze_catch_frame") as analyze_mock,
              patch.object(app, "perf_counter", side_effect=[1.0, 1.01, 1.02])):
            worker.track(capture, Mock(), Mock())

        analyze_mock.assert_not_called()
        capture.grab_client.assert_not_called()

    def test_star_bond_checks_only_when_minimap_hidden_and_clears_immediately_on_return(self):
        worker = app.LiveWorker(15, "xysg")
        worker.sweep_active.set()
        worker.catch_active.clear()
        worker.stop = Mock()
        worker.stop.is_set.side_effect = [False, False, False, False, True]

        capture = Mock(cloud=False, is_foreground=True)
        roi_frame = np.full((64, 64, 3), 120, dtype=np.uint8)
        br_roi = np.full((120, 180, 3), 50, dtype=np.uint8)
        left_roi = np.full((320, 100, 3), 50, dtype=np.uint8)
        mount_roi = np.full((90, 260, 3), 80, dtype=np.uint8)
        capture.grab.side_effect = [(roi_frame, None)] * 4
        capture.grab_mount_roi.return_value = (mount_roi, (1280, 720))
        capture.grab_star_bond_br_roi.return_value = (br_roi, (1280, 720))
        capture.grab_star_bond_left_roi.return_value = (left_roi, (1280, 720), (0, 115))
        capture.window_snapshot = (101, (0, 0, 1280, 720), (20, 10, 160, 160))

        # Frame 1: minimap visible -> no Star-Bond grab at all
        # Frame 2: minimap hidden, BR button NOT hit -> early exit, left ROI not grabbed
        # Frame 3: minimap hidden, BR button hit + left 5 cards hit -> star_bond_state=True
        # Frame 4: minimap visible again -> star_bond_state=False immediately (0 grabs)
        vis_seq = [True, False, False, True]
        step_seq = [
            (Fix("xysg", 100.0, 200.0, 0.9, 1.0), "已定位", "track"),
            (None, "小地图不可见", None),
            (None, "小地图不可见", None),
            (Fix("xysg", 100.0, 200.0, 0.9, 1.0), "已定位", "track"),
        ]
        tracker = Mock(matchable=False, region="xysg")
        tracker.visible = True
        idx_box = [0]

        def fake_step(*_args):
            i = idx_box[0]
            idx_box[0] += 1
            tracker.visible = vis_seq[i]
            return step_seq[i]

        tracker.step.side_effect = fake_step
        obs_mounted = MountObservation(MountState(True, True), kind="mounted", reason="standard")
        times = []
        for idx in range(4):
            base = 1.0 + idx * 0.30
            times.extend([base, base + 0.01, base + 0.02])

        with (patch.object(app, "Tracker", return_value=tracker),
              patch.object(app, "inspect_mount_state", return_value=obs_mounted),
              patch.object(app, "inspect_star_bond_button",
                           side_effect=[(False, False, "height", {}), (True, True, "height", {"confidence": 160.0})]),
              patch.object(app, "inspect_star_bond_cards",
                           return_value=(5, True, "height", {"paired_n": 5})) as cards_mock,
              patch.object(app, "estimate_heading", return_value=0.0),
              patch.object(app, "perf_counter", side_effect=times)):
            worker.track(capture, Mock(), Mock())

        # BR ROI grabbed only on Frames 2 & 3 (minimap hidden); Left ROI grabbed only on Frame 3 (button hit).
        self.assertEqual(capture.grab_star_bond_br_roi.call_count, 2)
        self.assertEqual(capture.grab_star_bond_left_roi.call_count, 1)
        self.assertEqual(cards_mock.call_count, 1)
        sb_events = [payload for evt, payload in worker.drain() if evt == "star_bond_state"]
        self.assertEqual(sb_events, [True, False])

    def test_catch_transient_miss_emits_pause_and_only_minimap_return_emits_clear(self):
        worker = app.LiveWorker(15, "xysg")
        worker.sweep_active.set()
        worker.stop = Mock()
        worker.stop.is_set.side_effect = [False, False, False, False, True]

        capture = Mock(cloud=False, is_foreground=True)
        roi_frame = np.full((64, 64, 3), 120, dtype=np.uint8)
        full_frame = np.full((120, 200, 3), 180, dtype=np.uint8)
        capture.grab.side_effect = [(roi_frame, None)] * 4
        capture.grab_client.return_value = full_frame
        capture.grab_mount_roi.return_value = (None, None)
        capture.window_snapshot = (101, (0, 0, 1280, 720), (20, 10, 160, 160))

        tracker = Mock(matchable=False, region="xysg")
        tracker.visible = False
        vis_seq = [False, False, False, True]
        step_seq = [
            (None, "小地图不可见", None),
            (None, "小地图不可见", None),
            (None, "小地图不可见", None),
            (Fix("xysg", 100.0, 200.0, 0.9, 1.0), "已定位", "track"),
        ]
        idx_box = [0]

        def fake_step(*_args):
            i = idx_box[0]
            idx_box[0] += 1
            tracker.visible = vis_seq[i]
            return step_seq[i]

        tracker.step.side_effect = fake_step
        # Frame 1: 结算页命中；Frame 2 & 3: 小地图仍不可见期间连续 2 帧失焦/非结算 -> catch_pause（非 catch_clear）；
        # Frame 4: 回到大世界已定位 -> catch_clear 真正结束会话。
        cf_hit = CatchFrame(True, True, prefix="异色", name="异色布鲁达", shiny=False, strong_anchor=True)
        cf_miss = CatchFrame(False, reject_reason="no_catch_anchor")
        times = []
        for idx in range(4):
            base = 1.0 + idx * 0.35
            times.extend([base, base + 0.01, base + 0.02])

        with (patch.object(app, "Tracker", return_value=tracker),
              patch.object(app, "analyze_catch_frame", side_effect=[cf_hit, cf_miss, cf_miss]),
              patch.object(app, "estimate_heading", return_value=0.0),
              patch.object(app, "perf_counter", side_effect=times)):
            worker.track(capture, Mock(), Mock())

        catch_evts = [evt for evt, _ in worker.drain() if evt.startswith("catch_")]
        self.assertEqual(catch_evts, ["catch_frame", "catch_pause", "catch_clear"])

    def test_canvas_release_handles_uninitialized_dragged_attribute(self):
        from bsm.canvas_view import CanvasViewMixin

        class DummyView(CanvasViewMixin):
            def __init__(self):
                self.mode = "expanded"
                self.drag_origin = None
                self.current_tab = "sweep"

        view = DummyView()
        # 未经历 press() 直接触发 release() 不应抛出 AttributeError: 'dragged'
        view.release(Mock(x=10, y=10))
        self.assertFalse(view.dragged)

    def test_capture_frame_tick_reuses_client_and_foreground_snapshot(self):
        fake_screen = Mock()
        fake_screen.grab.return_value = np.zeros((100, 300, 4), dtype=np.uint8)
        cap = cap_mod.Capture()
        cap.hwnd = 100
        cap.screen = fake_screen
        with (patch.object(cap_mod, "window_client", return_value=(0, 0, 1920, 1080)) as wc,
              patch.object(cap_mod, "is_window_foreground", return_value=True) as fg):
            with cap.frame_tick():
                cap._tick_state = (100, (0, 0, 1920, 1080), True)
                self.assertIsNotNone(cap.grab_mount_roi()[0])
                self.assertIsNotNone(cap.grab_star_bond_br_roi()[0])
                self.assertIsNotNone(cap.grab_catch_panel())
            self.assertEqual(wc.call_count, 0)
            self.assertEqual(fg.call_count, 0)
            # 退出 frame_tick 后应恢复实时查询
            self.assertIsNotNone(cap.grab_mount_roi()[0])
            self.assertEqual(wc.call_count, 1)
            self.assertEqual(fg.call_count, 1)


if __name__ == "__main__":
    unittest.main()
