from threading import Event
import unittest

import cv2
import numpy as np

from bsm.auto_teleport import AutoTeleportRunner, VK_ESCAPE
from bsm.autoswitch import to_virtual_absolute
from bsm.kibo_catch import OcrBox
from bsm.mapdata import MapData, ROOT
from bsm.poi import Point
from bsm.worldmap_vision import (
    DEFAULT_PROFILE,
    detect_map_screen_state,
    frame_settled,
    inspect_teleport_panel,
    is_clickable_zoom,
    match_worldmap_viewport,
    matches_node_name,
    parse_region_name,
)


def _synth_map_frame(map_data, center_x, center_y, px_per_map, width=1024, height=640, *, add_noise=True):
    """基于真实 MapData(d8) 合成一张模拟游戏内 M 冒险地图截图（含可测投影真值）。"""
    bgr8, _cov8, ox8, oy8 = map_data.levels[8]
    # screen (sx, sy) -> map (cx + (sx - W/2)/s, cy + (sy - H/2)/s) -> d8 (map/8 - ox8)
    inv_s = 1.0 / (8.0 * px_per_map)
    m = np.array([
        [inv_s, 0.0, (center_x / 8.0 - ox8) - (width * 0.5) * inv_s],
        [0.0, inv_s, (center_y / 8.0 - oy8) - (height * 0.5) * inv_s],
    ], dtype=np.float32)
    frame = cv2.warpAffine(
        bgr8, m, (width, height),
        flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
        borderMode=cv2.BORDER_CONSTANT, borderValue=(18, 22, 26),
    )
    if add_noise:
        # 模拟左上/右上/底栏 HUD 与少量白亮图标
        cv2.rectangle(frame, (0, 0), (int(width * 0.14), int(height * 0.08)), (32, 36, 40), -1)
        cv2.rectangle(frame, (int(width * 0.86), int(height * 0.89)), (width, height), (32, 36, 40), -1)
        cv2.circle(frame, (int(width * 0.5), int(height * 0.5)), 8, (245, 245, 245), -1)
    return frame


class FakeInputDriver:
    def __init__(self, sim, *, elevated=False, fg=True, esc_after=None, user_move_after=None):
        self.sim = sim
        self.elevated = elevated
        self.fg = fg
        self.esc_after = esc_after
        self.user_move_after = user_move_after
        self.actions = []
        self.cursor = (100, 100)
        self.ticks = 0

    def is_window(self, hwnd):
        return bool(hwnd)

    def is_foreground(self, hwnd):
        return bool(self.fg)

    def focus_window(self, hwnd):
        return bool(hwnd)

    def is_elevated_mismatch(self, hwnd):
        return bool(self.elevated)

    def window_client(self, hwnd):
        return self.sim.rect

    def cursor_pos(self):
        return self.cursor

    def key_down(self, vk):
        self.ticks += 1
        if vk == VK_ESCAPE and self.esc_after is not None and self.ticks >= self.esc_after:
            return True
        return False

    def press_key(self, key):
        self.actions.append(("key", key))
        self.sim.on_key(key)
        return True

    def click(self, x, y):
        self.actions.append(("click", x, y))
        self.cursor = (x, y)
        if self.user_move_after is not None and len(self.actions) >= self.user_move_after:
            self.cursor = (x + 80, y + 80)
        self.sim.on_click(x - self.sim.rect[0], y - self.sim.rect[1])
        return True

    def drag(self, x1, y1, x2, y2, *, abort_check=None):
        self.actions.append(("drag", x1, y1, x2, y2))
        if abort_check is not None and abort_check():
            return False
        self.cursor = (x2, y2)
        self.sim.on_drag(x2 - x1, y2 - y1)
        return True

    def scroll(self, x, y, notches, *, abort_check=None):
        self.actions.append(("scroll", x, y, notches))
        if abort_check is not None and abort_check():
            return False
        self.cursor = (x, y)
        self.sim.on_scroll(notches)
        return True


class FakeGameSim:
    """可编程模拟游戏大地图（含黑屏过渡、跨区世界地图、滚轮缩放、拖拽、重叠弹窗、随机加载）。"""

    def __init__(self, maps, *, start_region="xysg", start_center=(4100.0, 4200.0),
                 start_px_per_map=0.45, start_screen="gameplay",
                 target_point=None, overlap_popup=False, locked=False,
                 rect=(100, 50, 1024, 640)):
        self.maps = maps
        self.region = start_region
        self.center = list(start_center)
        self.px_per_map = float(start_px_per_map)
        self.screen = start_screen  # gameplay | black | adventure_map | world_map | loading
        self.black_frames_left = 0
        self.target_point = target_point
        self.overlap_popup = overlap_popup
        self.locked = locked
        self.panel_open = False
        self.overlap_open = False
        self.rect = rect
        self.confirm_box = (890.0, 596.0)
        self.worldmap_btn = (960.0, 614.0)
        self.wm_regions = {"xysg": (483.0, 303.0), "fls": (603.0, 420.0), "xll": (426.0, 434.0)}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def on_key(self, key):
        if key == "m" and self.screen == "gameplay":
            self.screen = "black"
            self.black_frames_left = 2
        elif key == "esc" and self.screen == "menu":
            self.screen = "gameplay"

    def on_scroll(self, notches):
        if self.screen != "adventure_map":
            return
        if notches < 0:
            self.px_per_map = max(0.125, self.px_per_map * (0.82 ** abs(notches)))
        else:
            self.px_per_map = min(0.55, self.px_per_map * (1.22 ** notches))

    def on_drag(self, dx, dy):
        if self.screen != "adventure_map":
            return
        self.center[0] = max(800.0, min(7400.0, self.center[0] - dx / self.px_per_map))
        self.center[1] = max(800.0, min(7400.0, self.center[1] - dy / self.px_per_map))

    def on_click(self, sx, sy):
        if self.screen == "adventure_map":
            if self.panel_open and abs(sx - self.confirm_box[0]) < 60 and abs(sy - self.confirm_box[1]) < 35:
                self.screen = "loading"
                self.panel_open = False
                return
            if not self.panel_open and abs(sx - self.worldmap_btn[0]) < 55 and abs(sy - self.worldmap_btn[1]) < 30:
                self.screen = "world_map"
                return
            if self.overlap_open:
                self.overlap_open = False
                self.panel_open = True
                return
            if self.target_point is not None and is_clickable_zoom(self.px_per_map / self.rect[3]):
                tx = self.rect[2] * 0.5 + (self.target_point.x - self.center[0]) * self.px_per_map
                ty = self.rect[3] * 0.5 + (self.target_point.y - self.center[1]) * self.px_per_map
                if abs(sx - tx) <= 24 and abs(sy - ty) <= 24:
                    if self.overlap_popup:
                        self.overlap_open = True
                    else:
                        self.panel_open = True
                    return
            self.panel_open = False
        elif self.screen == "world_map":
            for reg, (rx, ry) in self.wm_regions.items():
                if abs(sx - rx) < 60 and abs(sy - ry) < 40:
                    self.region = reg
                    self.screen = "adventure_map"
                    self.center = [3600.0, 3800.0]
                    self.px_per_map = 0.45
                    return

    def grab(self):
        w, h = self.rect[2], self.rect[3]
        if self.screen == "black":
            if self.black_frames_left > 0:
                self.black_frames_left -= 1
                return np.zeros((h, w, 3), dtype=np.uint8), self.rect
            self.screen = "adventure_map"
        if self.screen in ("gameplay", "loading", "menu"):
            frame = np.full((h, w, 3), 20 if self.screen == "loading" else 65, dtype=np.uint8)
            frame[0, 0] = (1, 1, 1) if self.screen == "gameplay" else (2, 2, 2)
            return frame, self.rect
        if self.screen == "world_map":
            frame = np.full((h, w, 3), 140, dtype=np.uint8)
            frame[0, 0] = (3, 3, 3)
            return frame, self.rect
        reg = self.region if self.region in self.maps else "xysg"
        frame = _synth_map_frame(self.maps[reg], self.center[0], self.center[1], self.px_per_map, w, h, add_noise=False)
        frame[0, 0] = (4, 4, 4)
        return frame, self.rect

    def ocr_boxes(self, roi, scale=None):
        h, w = roi.shape[:2]
        if self.screen in ("gameplay", "black", "loading", "menu"):
            return []
        if self.screen == "world_map":
            if w < 220 and h < 90:
                return [OcrBox("世界地图", 20, 14, 90, 22)]
            if h < 90:
                return []
            return [
                OcrBox("新芽山谷", self.wm_regions["xysg"][0] - self.rect[2] * 0.20 - 30,
                       self.wm_regions["xysg"][1] - self.rect[3] * 0.25 - 10, 60, 20),
                OcrBox("弗利斯城邦", self.wm_regions["fls"][0] - self.rect[2] * 0.20 - 35,
                       self.wm_regions["fls"][1] - self.rect[3] * 0.25 - 10, 70, 20),
            ]
        # 精确使用调用尺寸特征（基于 1024x640 与 DEFAULT_PROFILE ROI 尺寸）
        if 175 <= w <= 192 and 56 <= h <= 68:
            return [OcrBox("冒险地图", 26, 15, 76, 20)]
        if 275 <= w <= 298 and 56 <= h <= 68:
            names = {"xysg": "新芽山谷", "fls": "弗利斯城邦", "xll": "夏露露村"}
            return [OcrBox(names[self.region], 80, 18, 80, 20)]
        if 145 <= w <= 160 and 70 <= h <= 85:
            return [] if self.panel_open else [OcrBox("世界地图", 66, 44, 52, 16)]
        if 240 <= w <= 265 and 76 <= h <= 92:
            if not self.panel_open or self.target_point is None:
                return []
            return [OcrBox(self.target_point.name, 26, 20, 150, 24)]
        if 238 <= w <= 252 and 64 <= h <= 78:
            if not self.panel_open:
                return []
            if self.locked:
                return [OcrBox("追踪", 110, 32, 40, 18)]
            return [OcrBox("传送", 112, 34, 24, 14)]
        if self.overlap_open and self.target_point is not None:
            return [OcrBox(self.target_point.name, w * 0.4, h * 0.4, 80, 20)]
        return []


class WorldMapVisionAndInputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.maps = {}
        for reg in ("xysg", "fls"):
            if (ROOT / "maps" / "cache" / f"{reg}_z7_d8.jpg").is_file():
                cls.maps[reg] = MapData(reg, preload_d2=False)

    def test_virtual_desktop_absolute_mapping_handles_multimonitor_negative_origin(self):
        # 主屏 1920x1080
        self.assertEqual(to_virtual_absolute(0, 0, (0, 0, 1920, 1080)), (0, 0))
        self.assertEqual(to_virtual_absolute(1919, 1079, (0, 0, 1920, 1080)), (65535, 65535))
        # 左侧副屏位于 [-1920, 0)，总虚拟桌面宽 3840
        bounds = (-1920, 0, 3840, 1080)
        self.assertEqual(to_virtual_absolute(-1920, 0, bounds), (0, 0))
        nx, ny = to_virtual_absolute(0, 540, bounds)
        self.assertAlmostEqual(nx, 32776, delta=20)
        self.assertAlmostEqual(ny, 32798, delta=40)

    def test_region_and_node_name_matching(self):
        self.assertEqual(parse_region_name("新芽山谷"), "xysg")
        self.assertEqual(parse_region_name("新山谷"), "xysg")
        self.assertEqual(parse_region_name("弗利斯城邦"), "fls")
        self.assertEqual(parse_region_name("夏露露村"), "xll")
        self.assertIsNone(parse_region_name("加载中"))

        self.assertTrue(matches_node_name("沪风障山坞．简易节点 新芽山谷", "风障山坞·简易节点"))
        self.assertTrue(matches_node_name("雾叶密林星脉节点", "雾叶密林·星脉节点"))
        self.assertFalse(matches_node_name("缘岩山地·星脉节点", "风障山坞·简易节点"))

    def test_frame_settled_and_dark_detection(self):
        dark = np.zeros((320, 480, 3), dtype=np.uint8)
        bright_a = np.full((320, 480, 3), 90, dtype=np.uint8)
        bright_b = np.full((320, 480, 3), 91, dtype=np.uint8)
        bright_moved = np.full((320, 480, 3), 130, dtype=np.uint8)
        self.assertFalse(frame_settled(dark, dark))
        self.assertFalse(frame_settled(bright_a, bright_moved))
        self.assertTrue(frame_settled(bright_a, bright_b))

    def test_synth_worldmap_matching_precision_across_scales_and_regions(self):
        if len(self.maps) < 2:
            self.skipTest("需要本地地图缓存 d8")
        cases = [
            ("xysg", 5444.9, 3820.4, 0.38),
            ("xysg", 4090.0, 4270.0, 0.13),
            ("fls", 2020.0, 3995.0, 0.48),
        ]
        for reg, cx, cy, scale in cases:
            frame = _synth_map_frame(self.maps[reg], cx, cy, scale, 1024, 640)
            pose = match_worldmap_viewport(frame, self.maps)
            self.assertIsNotNone(pose, f"failed on {reg} scale={scale}")
            self.assertEqual(pose.region, reg)
            self.assertGreater(pose.score, 0.80)
            sx, sy = pose.map_to_client(cx, cy, 1024, 640)
            self.assertLess(abs(sx - 512.0), 6.0)
            self.assertLess(abs(sy - 320.0), 6.0)

        # 纯暗画面门控：std < 6.0 直接拒绝
        dark = np.full((640, 1024, 3), 18, dtype=np.uint8)
        self.assertIsNone(match_worldmap_viewport(dark, self.maps))

    def test_detect_screen_and_panel_states(self):
        blank = np.full((640, 1024, 3), 80, dtype=np.uint8)
        st = detect_map_screen_state(blank, ocr_boxes_fn=lambda img, scale=None: [])
        self.assertEqual(st.kind, "other")

        def fake_panel_ocr(img, scale=None):
            h, w = img.shape[:2]
            if 76 <= h <= 92:
                return [OcrBox("风障山坞·简易节点", 10, 10, 120, 20)]
            if 64 <= h <= 78:
                return [OcrBox("传送", 100, 30, 30, 16)]
            return []

        ready = inspect_teleport_panel(blank, "风障山坞·简易节点", ocr_boxes_fn=fake_panel_ocr)
        self.assertEqual(ready.status, "ready")
        self.assertIsNotNone(ready.confirm_xy)

        wrong = inspect_teleport_panel(blank, "狼嚎平原·星脉节点", ocr_boxes_fn=fake_panel_ocr)
        self.assertEqual(wrong.status, "wrong_node")

    def test_runner_same_region_nearby_and_far_zoom_out_alignment(self):
        if len(self.maps) < 2:
            self.skipTest("需要本地地图缓存 d8")
        # 1) 非可操作菜单页：小地图不可见时先按 Esc 回到大世界再按 M -> 直接点击确认
        pt_near = Point("tp_near", "风障山坞·简易节点", "传送设施", 5444.9, 3820.4)
        sim_near = FakeGameSim(
            self.maps, start_region="xysg", start_center=(5440.0, 3820.0),
            start_px_per_map=0.40, start_screen="menu", target_point=pt_near,
        )
        drv_near = FakeInputDriver(sim_near)
        res_near = AutoTeleportRunner(
            maps=self.maps, game_hwnd=1234, target_region="xysg", point=pt_near,
            input_driver=drv_near, grabber_factory=lambda _h: sim_near,
            ocr_boxes_fn=sim_near.ocr_boxes,
            minimap_visible_fn=lambda _f: sim_near.screen == "gameplay",
            sleep_fn=lambda _t: None,
        ).run()
        self.assertTrue(res_near.ok, res_near.message)
        self.assertEqual(res_near.status, "succeeded")
        self.assertEqual(sim_near.screen, "loading")
        self.assertIn(("key", "esc"), drv_near.actions)
        self.assertIn(("key", "m"), drv_near.actions)
        self.assertLess(drv_near.actions.index(("key", "esc")), drv_near.actions.index(("key", "m")))
        # 近距无需滚轮缩放
        self.assertFalse(any(a[0] == "scroll" for a in drv_near.actions))

        # 2) 远距同区：先下滚轮全景定位 -> 拖向中央 -> 上滚轮放大显图标 -> 点击确认
        pt_far = Point("tp_far", "雾叶密林·星脉节点", "传送设施", 2508.2, 4147.1)
        sim_far = FakeGameSim(
            self.maps, start_region="xysg", start_center=(5600.0, 4200.0),
            start_px_per_map=0.48, start_screen="adventure_map", target_point=pt_far,
        )
        drv_far = FakeInputDriver(sim_far)
        res_far = AutoTeleportRunner(
            maps=self.maps, game_hwnd=1234, target_region="xysg", point=pt_far,
            input_driver=drv_far, grabber_factory=lambda _h: sim_far,
            ocr_boxes_fn=sim_far.ocr_boxes, sleep_fn=lambda _t: None,
        ).run()
        self.assertTrue(res_far.ok, res_far.message)
        scrolls = [a[3] for a in drv_far.actions if a[0] == "scroll"]
        self.assertTrue(any(n < 0 for n in scrolls), f"expected zoom-out scroll, got {scrolls}")
        self.assertTrue(any(n > 0 for n in scrolls), f"expected zoom-in scroll, got {scrolls}")
        self.assertTrue(any(a[0] == "drag" for a in drv_far.actions))

    def test_runner_cross_region_overlap_locked_and_safety_aborts(self):
        if len(self.maps) < 2:
            self.skipTest("需要本地地图缓存 d8")
        # 1) 跨区域（新芽山谷 -> 弗利斯城邦）+ 重叠图标消歧
        pt_fls = Point("tp_fls", "缤纷巡游团·简易节点", "传送设施", 2018.9, 3995.3)
        sim_cross = FakeGameSim(
            self.maps, start_region="xysg", start_center=(4100.0, 4200.0),
            start_px_per_map=0.42, start_screen="adventure_map",
            target_point=pt_fls, overlap_popup=True,
        )
        drv_cross = FakeInputDriver(sim_cross)
        res_cross = AutoTeleportRunner(
            maps=self.maps, game_hwnd=1234, target_region="fls", point=pt_fls,
            input_driver=drv_cross, grabber_factory=lambda _h: sim_cross,
            ocr_boxes_fn=sim_cross.ocr_boxes, sleep_fn=lambda _t: None,
        ).run()
        self.assertTrue(res_cross.ok, res_cross.message)
        self.assertEqual(sim_cross.region, "fls")
        self.assertEqual(sim_cross.screen, "loading")

        # 2) 未解锁节点（游戏内显示为「追踪」）安全阻断；而可追踪首领（action="track"）应成功点击追踪
        sim_locked = FakeGameSim(
            self.maps, start_region="fls", start_center=(2018.9, 3995.3),
            start_px_per_map=0.45, start_screen="adventure_map",
            target_point=pt_fls, locked=True,
        )
        res_locked = AutoTeleportRunner(
            maps=self.maps, game_hwnd=1234, target_region="fls", point=pt_fls,
            input_driver=FakeInputDriver(sim_locked), grabber_factory=lambda _h: sim_locked,
            ocr_boxes_fn=sim_locked.ocr_boxes, sleep_fn=lambda _t: None,
        ).run()
        self.assertFalse(res_locked.ok)
        self.assertIn("追踪", res_locked.message)

        sim_track = FakeGameSim(
            self.maps, start_region="fls", start_center=(2018.9, 3995.3),
            start_px_per_map=0.45, start_screen="adventure_map",
            target_point=pt_fls, locked=True,
        )
        res_track = AutoTeleportRunner(
            maps=self.maps, game_hwnd=1234, target_region="fls", point=pt_fls,
            action="track",
            input_driver=FakeInputDriver(sim_track), grabber_factory=lambda _h: sim_track,
            ocr_boxes_fn=sim_track.ocr_boxes, sleep_fn=lambda _t: None,
        ).run()
        self.assertTrue(res_track.ok, res_track.message)
        self.assertIn("追踪", res_track.message)

        # 3) 权限不匹配阻断
        res_admin = AutoTeleportRunner(
            maps=self.maps, game_hwnd=1234, target_region="fls", point=pt_fls,
            input_driver=FakeInputDriver(sim_locked, elevated=True),
            grabber_factory=lambda _h: sim_locked,
            ocr_boxes_fn=sim_locked.ocr_boxes, sleep_fn=lambda _t: None,
        ).run()
        self.assertFalse(res_admin.ok)
        self.assertIn("管理员", res_admin.message)

        # 4) 按 Esc 立即中止
        sim_esc = FakeGameSim(
            self.maps, start_region="fls", start_center=(2018.9, 3995.3),
            start_px_per_map=0.45, start_screen="gameplay", target_point=pt_fls,
        )
        res_esc = AutoTeleportRunner(
            maps=self.maps, game_hwnd=1234, target_region="fls", point=pt_fls,
            input_driver=FakeInputDriver(sim_esc, esc_after=2),
            grabber_factory=lambda _h: sim_esc,
            ocr_boxes_fn=sim_esc.ocr_boxes,
            minimap_visible_fn=lambda _f: sim_esc.screen == "gameplay",
            sleep_fn=lambda _t: None,
        ).run()
        self.assertEqual(res_esc.status, "aborted")
        self.assertIn("Esc", res_esc.message)

        # 5) 手动移动鼠标立即中止
        sim_mv = FakeGameSim(
            self.maps, start_region="fls", start_center=(2018.9, 3995.3),
            start_px_per_map=0.45, start_screen="adventure_map", target_point=pt_fls,
        )
        res_mv = AutoTeleportRunner(
            maps=self.maps, game_hwnd=1234, target_region="fls", point=pt_fls,
            input_driver=FakeInputDriver(sim_mv, user_move_after=1),
            grabber_factory=lambda _h: sim_mv,
            ocr_boxes_fn=sim_mv.ocr_boxes, sleep_fn=lambda _t: None,
        ).run()
        self.assertEqual(res_mv.status, "aborted")
        self.assertIn("鼠标", res_mv.message)

        # 6) 外部 cancel_event 立即中止
        cancel = Event()
        cancel.set()
        res_cancel = AutoTeleportRunner(
            maps=self.maps, game_hwnd=1234, target_region="fls", point=pt_fls,
            cancel_event=cancel,
            input_driver=FakeInputDriver(sim_mv),
            grabber_factory=lambda _h: sim_mv,
            ocr_boxes_fn=sim_mv.ocr_boxes, sleep_fn=lambda _t: None,
        ).run()
        self.assertEqual(res_cancel.status, "aborted")


if __name__ == "__main__":
    unittest.main()
