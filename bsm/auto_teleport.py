"""地图传送点游戏内自动传送闭环状态机（纯视觉定位 + Win32 键鼠，随时可中止）。"""
from dataclasses import dataclass
import logging
import math
from threading import Event
from time import monotonic, sleep

from . import autoswitch, capture
from .mapdata import REGIONS
from .worldmap_vision import (
    DEFAULT_PROFILE,
    detect_map_screen_state,
    find_worldmap_region_button,
    frame_settled,
    inspect_teleport_panel,
    is_clickable_zoom,
    is_client_minimap_visible,
    is_in_rect,
    match_worldmap_viewport,
)

VK_ESCAPE = 0x1B
VK_RBUTTON = 0x02
USER_MOUSE_ABORT_PX = 28.0


@dataclass(frozen=True)
class TeleportResult:
    ok: bool
    status: str  # "succeeded" | "aborted" | "failed"
    message: str


class _AbortedError(Exception):
    def __init__(self, reason="已取消自动传送"):
        super().__init__(reason)
        self.reason = reason


class Win32TeleportInput:
    """默认 Win32 键鼠与窗口前后台驱动，全部通过标准用户态接口执行。"""

    def is_window(self, hwnd):
        return bool(hwnd and capture.is_window(hwnd))

    def is_foreground(self, hwnd):
        return bool(hwnd and capture.is_window_foreground(hwnd))

    def focus_window(self, hwnd):
        if not hwnd or not capture.is_window(hwnd):
            return False
        if capture.iconic(hwnd):
            capture.show_window_async(hwnd, 9)  # SW_RESTORE
        capture.set_foreground(hwnd)
        return True

    def is_elevated_mismatch(self, hwnd):
        return bool(autoswitch.is_elevated_mismatch(hwnd))

    def window_client(self, hwnd):
        return capture.window_client(hwnd)

    def is_point_on_window(self, hwnd, x, y):
        """校验屏幕坐标 (x, y) 最顶层命中窗口确为目标游戏窗口，防止点击/滚轮误落在本软件或其他置顶窗上。"""
        if not hwnd or not hasattr(capture, "window_from_point") or not hasattr(capture, "ancestor"):
            return True
        pt = capture.w.POINT(int(round(x)), int(round(y)))
        hit = capture.window_from_point(pt)
        if not hit:
            return False
        if hit == hwnd:
            return True
        return capture.ancestor(hit, 2) == hwnd

    def cursor_pos(self):
        return autoswitch.get_cursor_screen()

    def key_down(self, vk):
        return bool(autoswitch._key_down(vk))

    def press_key(self, key):
        return bool(autoswitch.send_key_scancode(key, async_up=False))

    def click(self, x, y):
        return bool(autoswitch.click_mouse_screen(x, y))

    def drag(self, x1, y1, x2, y2, *, abort_check=None):
        return bool(autoswitch.drag_mouse_screen(x1, y1, x2, y2, abort_check=abort_check))

    def scroll(self, x, y, notches, *, abort_check=None):
        return bool(autoswitch.scroll_mouse_screen(x, y, notches, abort_check=abort_check))


class MssWindowGrabber:
    """后台传送线程专用的线程安全客户区抓屏器，避免跨线程复用主定位线程的 GDI 句柄。"""

    def __init__(self, hwnd, client_fn=None):
        self.hwnd = hwnd
        self.client_fn = client_fn or capture.window_client
        self._sct = None

    def __enter__(self):
        import mss
        self._sct = mss.mss()
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._sct is not None:
            try:
                self._sct.close()
            finally:
                self._sct = None

    def grab(self):
        rect = self.client_fn(self.hwnd)
        if rect is None or self._sct is None:
            return None, None
        left, top, width, height = rect
        if width < 200 or height < 120:
            return None, None
        import numpy as np
        raw = self._sct.grab({"left": int(left), "top": int(top), "width": int(width), "height": int(height)})
        frame = np.asarray(raw)[:, :, :3].copy()
        return frame, (int(left), int(top), int(width), int(height))


class AutoTeleportRunner:
    """将本地地图传送点坐标闭环映射到游戏内 M 冒险地图并完成传送确认。"""

    def __init__(
        self,
        *,
        maps,
        game_hwnd,
        target_region,
        point,
        action="teleport",
        cancel_event=None,
        on_progress=None,
        input_driver=None,
        grabber_factory=None,
        ocr_boxes_fn=None,
        minimap_roi_rel=None,
        minimap_visible_fn=None,
        profile=DEFAULT_PROFILE,
        sleep_fn=sleep,
        clock_fn=monotonic,
        timeout_seconds=18.0,
    ):
        self.maps = maps or {}
        self.game_hwnd = game_hwnd
        self.target_region = target_region
        self.point = point
        self.action = "track" if action == "track" else "teleport"
        self.cancel_event = cancel_event or Event()
        self.on_progress = on_progress
        self.driver = input_driver or Win32TeleportInput()
        self.grabber_factory = grabber_factory or (lambda hwnd: MssWindowGrabber(hwnd, self.driver.window_client))
        self.ocr_boxes_fn = ocr_boxes_fn
        self.minimap_roi_rel = minimap_roi_rel
        self.minimap_visible_fn = minimap_visible_fn or (
            lambda frame: is_client_minimap_visible(frame, self.minimap_roi_rel)
        )
        self.profile = profile
        self.sleep = sleep_fn
        self.clock = clock_fn
        self.timeout_seconds = max(3.0, float(timeout_seconds))
        self._expected_cursor = None
        self._require_foreground = False
        self._self_esc_until = 0.0
        self._deadline = 0.0

    def _emit(self, text):
        if self.on_progress is not None:
            try:
                self.on_progress(text)
            except Exception:  # noqa: BLE001
                logging.debug("自动传送状态回调失败", exc_info=True)

    def _check_abort(self):
        if self.cancel_event.is_set():
            raise _AbortedError("已取消自动传送")
        if self.clock() > self._deadline:
            raise _AbortedError("自动传送超时，已安全中止")
        if self.clock() >= self._self_esc_until and self.driver.key_down(VK_ESCAPE):
            raise _AbortedError("检测到按下 Esc，已中止自动传送")
        if self.driver.key_down(VK_RBUTTON):
            raise _AbortedError("检测到点击右键，已中止自动传送")
        if self._require_foreground and not self.driver.is_foreground(self.game_hwnd):
            raise _AbortedError("游戏窗口失去前台焦点，已中止自动传送")
        if self._expected_cursor is not None:
            pos = self.driver.cursor_pos()
            if pos is not None:
                if math.hypot(pos[0] - self._expected_cursor[0], pos[1] - self._expected_cursor[1]) > USER_MOUSE_ABORT_PX:
                    raise _AbortedError("检测到手动移动鼠标，已中止自动传送")

    def _is_aborted_flag(self):
        try:
            self._check_abort()
            return False
        except _AbortedError:
            return True

    def _wait(self, seconds):
        end = self.clock() + max(0.0, float(seconds))
        while True:
            self._check_abort()
            rem = end - self.clock()
            if rem <= 0:
                return
            self.sleep(min(0.025, rem))

    def _ensure_point_targets_game(self, gx, gy):
        """发送鼠标点击/滚轮/拖拽前硬校验坐标下就是游戏窗口，绝不误操作本软件或遮挡窗。"""
        checker = getattr(self.driver, "is_point_on_window", None)
        if checker is None:
            return
        if checker(self.game_hwnd, gx, gy):
            return
        self.driver.focus_window(self.game_hwnd)
        self._wait(0.12)
        if not checker(self.game_hwnd, gx, gy):
            raise RuntimeError("游戏画面被本软件或其他置顶窗口遮挡，已中止自动传送（请开启自动收起小窗或移开窗口）")

    def _click_client(self, rect, sx, sy):
        self._check_abort()
        gx = int(round(rect[0] + sx))
        gy = int(round(rect[1] + sy))
        self._ensure_point_targets_game(gx, gy)
        self._expected_cursor = None
        if not self.driver.click(gx, gy):
            raise RuntimeError("鼠标点击发送失败（请确认管理员权限）")
        self._expected_cursor = (gx, gy)

    def _drag_client(self, rect, x1, y1, x2, y2):
        self._check_abort()
        gx1, gy1 = int(round(rect[0] + x1)), int(round(rect[1] + y1))
        gx2, gy2 = int(round(rect[0] + x2)), int(round(rect[1] + y2))
        self._ensure_point_targets_game(gx1, gy1)
        self._expected_cursor = None
        ok = self.driver.drag(gx1, gy1, gx2, gy2, abort_check=self._is_aborted_flag)
        self._check_abort()
        if not ok:
            raise RuntimeError("地图拖拽发送失败（请确认管理员权限）")
        self._expected_cursor = (gx2, gy2)

    def _scroll_client(self, rect, sx, sy, notches):
        self._check_abort()
        gx, gy = int(round(rect[0] + sx)), int(round(rect[1] + sy))
        self._ensure_point_targets_game(gx, gy)
        self._expected_cursor = None
        ok = self.driver.scroll(gx, gy, notches, abort_check=self._is_aborted_flag)
        self._check_abort()
        if not ok:
            raise RuntimeError("滚轮缩放发送失败（请确认管理员权限）")
        self._expected_cursor = (gx, gy)

    def _grab_checked(self, grabber):
        self._check_abort()
        frame, rect = grabber.grab()
        if frame is None or rect is None:
            raise RuntimeError("无法获取游戏画面，请保持游戏窗口可见")
        return frame, rect

    def _wait_map_state(self, grabber, wanted_kinds, *, target_region=None, max_wait=3.2, settle=True, use_maps=False):
        """等待游戏界面进入目标状态（自动兼容有无黑屏过渡的两种情况，画面一经就绪立即继续）。"""
        end = self.clock() + max_wait
        prev_frame = None
        last_state = None
        last_pair = (None, None)
        probe_maps = self.maps if use_maps else None
        while self.clock() <= end:
            frame, rect = self._grab_checked(grabber)
            state = detect_map_screen_state(frame, self.ocr_boxes_fn, maps=probe_maps, profile=self.profile)
            last_state = state
            last_pair = (frame, rect)
            region_ok = (target_region is None or state.region is None or state.region == target_region)
            if state.kind in wanted_kinds and region_ok:
                if not settle or frame_settled(prev_frame, frame):
                    return state, frame, rect
                prev_frame = frame
            else:
                prev_frame = None
            self._wait(0.11)
        return last_state, last_pair[0], last_pair[1]

    def _focus_game(self):
        self._emit("正在切回游戏窗口…")
        if not self.driver.focus_window(self.game_hwnd):
            return False
        end = self.clock() + 0.7
        while self.clock() <= end:
            if self.driver.is_foreground(self.game_hwnd):
                self._require_foreground = True
                # 给 DWM 留出约一帧合成时间，避免首帧仍截到本程序收起/切出前的遮挡画面
                self._wait(0.08)
                return True
            self._wait(0.05)
        return False

    def _detect_existing_map(self, grabber):
        """单独识别顶部文字确认当前是否已处于冒险地图或世界地图（已打开则不按 M、不等黑屏）。"""
        self._emit("正在识别顶部文字检查地图状态…")
        last_pair = (None, None)
        for idx in range(2):
            frame, rect = self._grab_checked(grabber)
            last_pair = (frame, rect)
            state = detect_map_screen_state(frame, self.ocr_boxes_fn, maps=self.maps, profile=self.profile)
            logging.info(
                "自动传送界面检测[%d]: kind=%s region=%s tl=%r tc=%r wm_btn=%s",
                idx, state.kind, state.region, state.raw_tl, state.raw_tc, state.worldmap_btn,
            )
            if state.kind in ("adventure_map", "world_map"):
                return state, frame, rect
            if idx == 0:
                self._wait(0.08)
        return None, last_pair[0], last_pair[1]

    def _press_esc_back(self):
        self._check_abort()
        self._self_esc_until = self.clock() + 0.45
        if not self.driver.press_key("esc"):
            raise RuntimeError("发送 Esc 键失败（请确认管理员权限）")

    def _ensure_map_open(self, grabber):
        # 1) 先单独检查顶部文字确认是否已处于地图界面：已处于冒险/世界地图直接继续，不按 M/Esc、不等黑屏
        existing_state, frame, rect = self._detect_existing_map(grabber)
        if existing_state is not None:
            label = "世界地图" if existing_state.kind == "world_map" else "冒险地图"
            self._emit(f"已确认处于{label}，直接定位…")
            return existing_state, frame, rect

        # 2) 非地图界面时：必须小地图可见才能按 M；若小地图不可见则先按 Esc 退回可操作大世界
        minimap_ok = bool(self.minimap_visible_fn(frame))
        logging.info("自动传送前置小地图检查: visible=%s", minimap_ok)
        if not minimap_ok:
            for esc_try in range(3):
                self._emit(f"当前小地图不可见，正在按 Esc 返回可操作界面（{esc_try + 1}/3）…")
                self._press_esc_back()
                self._wait(0.42)
                frame, rect = self._grab_checked(grabber)
                state = detect_map_screen_state(frame, self.ocr_boxes_fn, maps=self.maps, profile=self.profile)
                logging.info(
                    "自动传送 Esc 返回后检测[%d]: kind=%s region=%s tl=%r tc=%r",
                    esc_try + 1, state.kind, state.region, state.raw_tl, state.raw_tc,
                )
                if state.kind in ("adventure_map", "world_map"):
                    return state, frame, rect
                minimap_ok = bool(self.minimap_visible_fn(frame))
                logging.info("自动传送 Esc 返回后小地图检查[%d]: visible=%s", esc_try + 1, minimap_ok)
                if minimap_ok:
                    break
            if not minimap_ok:
                raise RuntimeError("未能回到可操作界面（小地图仍不可见），已中止自动传送")

        # 3) 确认小地图可见后再按 M 打开冒险地图（无需强求先看到黑屏，顶部文字确认后即稳定放行）
        for attempt in range(2):
            self._emit("小地图可见，正在按 M 打开冒险地图…")
            if not self.driver.press_key("m"):
                raise RuntimeError("发送 M 键失败（请确认管理员权限）")
            self._wait(0.22)
            state, frame, rect = self._wait_map_state(
                grabber, ("adventure_map", "world_map"), max_wait=3.2, settle=True, use_maps=True,
            )
            if state is not None and state.kind in ("adventure_map", "world_map"):
                logging.info(
                    "自动传送 M 后确认地图: kind=%s region=%s tl=%r tc=%r",
                    state.kind, state.region, state.raw_tl, state.raw_tc,
                )
                return state, frame, rect
            if attempt == 0:
                self._wait(0.15)
        raise RuntimeError("未能打开游戏大地图（请确认大地图按键为 M 且当前未处于过场/菜单中）")

    def _switch_to_target_region(self, grabber, state, frame, rect):
        target_label = REGIONS.get(self.target_region, self.target_region)
        for _attempt in range(2):
            if state.kind == "adventure_map":
                cur_region = state.region
                if cur_region is None:
                    pose = match_worldmap_viewport(frame, self.maps, profile=self.profile)
                    cur_region = pose.region if pose is not None else None
                if cur_region == self.target_region:
                    return state, frame, rect

                self._emit(f"正在通过「世界地图」切换至{target_label}…")
                btn = state.worldmap_btn
                if btn is None:
                    # 右侧详情面板可能遮住了右下角「世界地图」按钮，点空白地形收起详情栏后重试
                    self._click_client(rect, rect[2] * 0.30, rect[3] * 0.50)
                    self._wait(0.22)
                    frame, rect = self._grab_checked(grabber)
                    state = detect_map_screen_state(frame, self.ocr_boxes_fn, profile=self.profile)
                    btn = state.worldmap_btn
                if btn is None:
                    fb = self.profile.worldmap_btn_fallback
                    btn = (rect[2] * fb[0], rect[3] * fb[1])
                self._click_client(rect, btn[0], btn[1])
                self._wait(0.22)
                state, frame, rect = self._wait_map_state(grabber, ("world_map",), max_wait=2.8, settle=True)
                if state is None or state.kind != "world_map":
                    continue

            if state.kind == "world_map":
                self._emit(f"正在世界地图中进入{target_label}…")
                reg_xy = find_worldmap_region_button(
                    frame, self.target_region, self.ocr_boxes_fn, profile=self.profile,
                )
                if reg_xy is None:
                    raise RuntimeError(f"在世界地图中未识别到「{target_label}」入口")
                self._click_client(rect, reg_xy[0], reg_xy[1])
                self._wait(0.30)
                state, frame, rect = self._wait_map_state(
                    grabber, ("adventure_map",), target_region=self.target_region, max_wait=3.4, settle=True,
                )
                if state is not None and state.kind == "adventure_map":
                    if state.region == self.target_region:
                        return state, frame, rect
                    pose = match_worldmap_viewport(frame, self.maps, region_hint=self.target_region,
                                                   profile=self.profile)
                    if pose is not None and pose.region == self.target_region:
                        return state, frame, rect
        raise RuntimeError(f"跨区域切换至「{target_label}」失败")

    def _align_target(self, grabber, frame, rect):
        w, h = rect[2], rect[3]
        pose = match_worldmap_viewport(frame, self.maps, region_hint=self.target_region, profile=self.profile)
        if pose is None:
            # 默认缩放偶发视野过近/文字遮挡时，先下滚轮缩放到全景再匹配
            self._emit("正在缩小大地图以定位目标…")
            self._scroll_client(rect, w * 0.45, h * 0.50, -10)
            self._wait(0.26)
            frame, rect = self._grab_checked(grabber)
            w, h = rect[2], rect[3]
            pose = match_worldmap_viewport(frame, self.maps, region_hint=self.target_region, profile=self.profile)
            if pose is None:
                raise RuntimeError("未能识别当前游戏大地图视野")

        sx, sy = pose.map_to_client(self.point.x, self.point.y, w, h)
        # 快速路径：当前已在可点击缩放档位且目标就在安全区内，无需多余缩放和拖拽
        if is_clickable_zoom(pose.scale_norm, self.profile) and is_in_rect(sx, sy, w, h, self.profile.safe_rect):
            return sx, sy, frame, rect

        # 推荐策略：远距目标先下滚轮缩至全景，一次定位并把目标拖向屏幕中央，再上滚轮放大到可点击档位
        if pose.scale_norm > self.profile.overview_scale_norm_max and not is_in_rect(sx, sy, w, h, self.profile.safe_rect):
            self._emit(f"正在缩小大地图定位「{self.point.name}」…")
            self._scroll_client(rect, w * 0.45, h * 0.50, -10)
            self._wait(0.24)
            frame, rect = self._grab_checked(grabber)
            w, h = rect[2], rect[3]
            overview = match_worldmap_viewport(frame, self.maps, region_hint=self.target_region, profile=self.profile)
            if overview is not None:
                pose = overview
                sx, sy = pose.map_to_client(self.point.x, self.point.y, w, h)

        # 若当前处于全景低倍缩放，先把目标拖向中央，再上滚轮放大使图标显现
        if not is_clickable_zoom(pose.scale_norm, self.profile):
            self._emit(f"正在对准「{self.point.name}」并放大显示图标…")
            self._drag_toward_center(rect, sx, sy)
            self._wait(0.24)
            self._scroll_client(rect, w * 0.48, h * 0.50, 7)
            self._wait(0.30)
            frame, rect = self._grab_checked(grabber)
            w, h = rect[2], rect[3]

        # 闭环精细对齐（最多 7 轮）
        prev_center = None
        for _step in range(7):
            pose = match_worldmap_viewport(frame, self.maps, region_hint=self.target_region, profile=self.profile)
            if pose is None:
                raise RuntimeError("缩放或拖动后未能重新定位大地图视野")
            if not is_clickable_zoom(pose.scale_norm, self.profile):
                self._scroll_client(rect, w * 0.48, h * 0.50, 4)
                self._wait(0.26)
                frame, rect = self._grab_checked(grabber)
                w, h = rect[2], rect[3]
                continue
            sx, sy = pose.map_to_client(self.point.x, self.point.y, w, h)
            if is_in_rect(sx, sy, w, h, self.profile.safe_rect):
                return sx, sy, frame, rect
            if prev_center is not None and math.hypot(pose.center_x - prev_center[0], pose.center_y - prev_center[1]) < 15.0:
                if is_in_rect(sx, sy, w, h, self.profile.clickable_rect):
                    return sx, sy, frame, rect
                break
            prev_center = (pose.center_x, pose.center_y)
            self._drag_toward_center(rect, sx, sy)
            self._wait(0.24)
            frame, rect = self._grab_checked(grabber)
            w, h = rect[2], rect[3]

        if is_in_rect(sx, sy, w, h, self.profile.clickable_rect):
            return sx, sy, frame, rect
        raise RuntimeError(f"未能将「{self.point.name}」移动至可点击视野内")

    def _drag_toward_center(self, rect, sx, sy):
        w, h = rect[2], rect[3]
        tx, ty = w * 0.48, h * 0.50
        dx, dy = tx - sx, ty - sy
        dist = math.hypot(dx, dy)
        if dist < 24.0:
            return
        max_step = 0.42 * min(w, h)
        if dist > max_step:
            scale = max_step / dist
            dx *= scale
            dy *= scale
        # 选择避开四周 HUD 与右侧按钮的安全拖拽起止点
        x1 = max(w * 0.18, min(w * 0.72, w * 0.48 - dx * 0.5))
        y1 = max(h * 0.18, min(h * 0.80, h * 0.50 - dy * 0.5))
        x2 = max(w * 0.12, min(w * 0.80, x1 + dx))
        y2 = max(h * 0.12, min(h * 0.86, y1 + dy))
        if math.hypot(x2 - x1, y2 - y1) < 12.0:
            return
        self._drag_client(rect, x1, y1, x2, y2)

    def _poll_panel_until_ready(self, grabber, click_xy, *, max_wait=1.35):
        """等待右侧详情页滑入稳定后再读取按钮坐标，避免动画中途误判或漏点传送/追踪键。"""
        end = self.clock() + max_wait
        last_panel = None
        last_frame, last_rect = None, None
        while True:
            frame, rect = self._grab_checked(grabber)
            panel = inspect_teleport_panel(
                frame, self.point.name, click_xy=click_xy,
                ocr_boxes_fn=self.ocr_boxes_fn, action=self.action, profile=self.profile,
            )
            last_panel, last_frame, last_rect = panel, frame, rect
            if panel.status != "none":
                logging.info(
                    "自动传送详情栏检测: action=%s status=%s header=%r button=%r confirm=%s",
                    self.action, panel.status, panel.header_text, panel.button_text, panel.confirm_xy,
                )
                if panel.status == "ready":
                    # 首次检出按钮后再等 0.14s 复读一次，确保右侧详情栏滑入动画完全静止
                    self._wait(0.14)
                    frame2, rect2 = self._grab_checked(grabber)
                    panel2 = inspect_teleport_panel(
                        frame2, self.point.name, click_xy=click_xy,
                        ocr_boxes_fn=self.ocr_boxes_fn, action=self.action, profile=self.profile,
                    )
                    if panel2.status == "ready" and panel2.confirm_xy is not None:
                        return panel2, frame2, rect2
                return panel, frame, rect
            if self.clock() >= end:
                return last_panel, last_frame, last_rect
            self._wait(0.14)

    def _click_and_confirm(self, grabber, sx, sy, rect):
        action_verb = "追踪" if self.action == "track" else "传送"
        for attempt in range(2):
            self._emit(f"正在点击「{self.point.name}」…")
            self._click_client(rect, sx, sy)
            self._wait(0.28)
            panel, frame, rect = self._poll_panel_until_ready(grabber, (sx, sy), max_wait=1.35)
            if panel.status == "disambiguate" and panel.choice_xy is not None:
                self._emit(f"检测到重叠图标，正在选择「{self.point.name}」…")
                self._click_client(rect, panel.choice_xy[0], panel.choice_xy[1])
                self._wait(0.28)
                panel, frame, rect = self._poll_panel_until_ready(grabber, panel.choice_xy, max_wait=1.2)
            if panel.status == "already_tracked":
                return TeleportResult(True, "succeeded", panel.reason or f"「{self.point.name}」已在追踪中")
            if panel.status == "blocked":
                raise RuntimeError(panel.reason or f"「{self.point.name}」尚未解锁或当前无法{action_verb}")
            if panel.status == "wrong_node":
                if attempt == 0:
                    # 点中相邻节点时先点空白处关闭面板，重新匹配后再试一次
                    self._click_client(rect, rect[2] * 0.30, rect[3] * 0.50)
                    self._wait(0.24)
                    frame, rect = self._grab_checked(grabber)
                    pose = match_worldmap_viewport(frame, self.maps, region_hint=self.target_region,
                                                   profile=self.profile)
                    if pose is not None:
                        sx, sy = pose.map_to_client(self.point.x, self.point.y, rect[2], rect[3])
                        continue
                raise RuntimeError(panel.reason or f"选中的目标与「{self.point.name}」不符，已中止")
            if panel.status == "ready" and panel.confirm_xy is not None:
                self._emit(f"正在确认{action_verb}「{self.point.name}」…")
                self._click_client(rect, panel.confirm_xy[0], panel.confirm_xy[1])
                self._wait(0.26)
                if self.action == "track":
                    return TeleportResult(True, "succeeded", f"已发起追踪：{self.point.name}")
                # 验证冒险地图关闭（进入随机加载动画或短距传送完成即视为成功）
                end = self.clock() + 2.5
                while self.clock() <= end:
                    f_after, _r_after = self._grab_checked(grabber)
                    st_after = detect_map_screen_state(f_after, self.ocr_boxes_fn, profile=self.profile)
                    if st_after.kind != "adventure_map":
                        return TeleportResult(True, "succeeded", f"已发起传送：{self.point.name}")
                    self._wait(0.12)
                return TeleportResult(True, "succeeded", f"已点击传送：{self.point.name}")
            if attempt == 0:
                pose = match_worldmap_viewport(frame, self.maps, region_hint=self.target_region,
                                               profile=self.profile)
                if pose is not None:
                    sx, sy = pose.map_to_client(self.point.x, self.point.y, rect[2], rect[3])
        raise RuntimeError(f"未检测到「{self.point.name}」详情面板（可能未解锁、未完全展开或非可{action_verb}目标）")

    def run(self):
        self._deadline = self.clock() + self.timeout_seconds
        try:
            if not self.game_hwnd or not self.driver.is_window(self.game_hwnd):
                return TeleportResult(False, "failed", "未找到游戏窗口，无法自动传送")
            if self.driver.is_elevated_mismatch(self.game_hwnd):
                return TeleportResult(False, "failed", "游戏以管理员权限运行，请点击「一键重启」提权后再自动传送")
            if self.target_region not in self.maps:
                return TeleportResult(False, "failed", "当前区域底图尚未加载完成，请稍后重试")
            if not self._focus_game():
                return TeleportResult(False, "failed", "未能将游戏窗口切换至前台")

            with self.grabber_factory(self.game_hwnd) as grabber:
                state, frame, rect = self._ensure_map_open(grabber)
                state, frame, rect = self._switch_to_target_region(grabber, state, frame, rect)
                sx, sy, frame, rect = self._align_target(grabber, frame, rect)
                return self._click_and_confirm(grabber, sx, sy, rect)
        except _AbortedError as aborted:
            return TeleportResult(False, "aborted", aborted.reason)
        except Exception as error:  # noqa: BLE001
            logging.warning("自动传送未完成: %s", error)
            return TeleportResult(False, "failed", str(error) or "自动传送失败")
