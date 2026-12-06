"""蓝原更好的地图 · 一网打尽（APbetterMap-KiboOnly）入口。"""
import argparse
from collections import OrderedDict, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
import logging
from pathlib import Path
from queue import Empty
import sys
from tempfile import TemporaryFile
from threading import Event, Lock, Thread
from time import perf_counter, sleep

from bsm.version import VERSION

APP_NAME = "蓝原更好的地图 · 一网打尽"
APP_TITLE = f"{APP_NAME} v{VERSION}"
SINGLE_MUTEX_NAME = "Local\\APbetterMap-KiboOnly.single"
WAKE_MESSAGE_NAME = "APbetterMap-KiboOnly.WakeMainWindow"
POLL_EVENT_LIMIT = 64
DISMOUNT_SUPPRESS_SECONDS = 1.2
_RUNTIME_LOCK = Lock()
_RUNTIME_SYMBOLS = None
_LAZY_EXPORTS = frozenset({
    "cv2", "np", "Capture", "configure_process", "load", "setup_logging",
    "estimate_heading", "analyze_catch_frame", "compute_frame_quality",
    "default_ocr", "default_ocr_available", "default_ocr_notice", "is_bottom_white_panel",
    "detect_minimap_special_kibo", "MountMonitor", "MountState",
    "detect_mount_state", "inspect_mobile_mount_state", "inspect_mount_state",
    "StarBondMonitor", "StarBondObservation", "inspect_star_bond_button",
    "inspect_star_bond_cards", "inspect_star_bond_state",
    "FILES", "POIIndex",
    "has_poi_file", "FOG_STATE", "Matcher", "SCALES", "Tracker",
    "WIDE_SCALES", "ROOT", "MapData", "build_maps", "read_image",
})


class LiveEvents:
    """原地合并高频遥测事件（防主线程卡顿后积压），同时保持离散状态事件完整有序。"""

    telemetry = frozenset({"frame", "roi", "ocr_capability"})

    def __init__(self):
        self.pending = OrderedDict()
        self.lock = Lock()

    def put(self, event):
        with self.lock:
            coalesces = event[0] in self.telemetry or event == ("status", "正在校准小地图")
            key = event[0] if coalesces else object()
            self.pending[key] = event
            self.pending.move_to_end(key)

    def get_nowait(self):
        with self.lock:
            if not self.pending:
                raise Empty
            return self.pending.popitem(last=False)[1]


def _load_runtime_symbols():
    global _RUNTIME_SYMBOLS
    if _RUNTIME_SYMBOLS is not None:
        return _RUNTIME_SYMBOLS
    with _RUNTIME_LOCK:
        if _RUNTIME_SYMBOLS is not None:
            return _RUNTIME_SYMBOLS
        import cv2 as _cv2
        import numpy as _np
        from bsm.capture import (
            Capture as _Capture,
            configure_process as _configure_process,
        )
        from bsm.config import load as _load, setup_logging as _setup_logging
        from bsm.heading import estimate_heading as _estimate_heading
        from bsm.kibo_catch import (
            analyze_catch_frame as _analyze_catch_frame,
            compute_frame_quality as _compute_frame_quality,
            default_ocr as _default_ocr,
            default_ocr_available as _default_ocr_available,
            default_ocr_notice as _default_ocr_notice,
            is_bottom_white_panel as _is_bottom_white_panel,
        )
        from bsm.locator import (
            FOG_STATE as _FOG_STATE,
            Matcher as _Matcher,
            SCALES as _SCALES,
            Tracker as _Tracker,
            WIDE_SCALES as _WIDE_SCALES,
        )
        from bsm.mapdata import (
            MapData as _MapData,
            ROOT as _ROOT,
            build_maps as _build_maps,
            read_image as _read_image,
        )
        from bsm.minimap_kibo import detect_minimap_special_kibo as _detect_minimap_special_kibo
        from bsm.mount import (
            MountMonitor as _MountMonitor,
            MountState as _MountState,
            detect_mount_state as _detect_mount_state,
            inspect_mobile_mount_state as _inspect_mobile_mount_state,
            inspect_mount_state as _inspect_mount_state,
        )
        from bsm.star_bond import (
            StarBondMonitor as _StarBondMonitor,
            StarBondObservation as _StarBondObservation,
            inspect_star_bond_button as _inspect_star_bond_button,
            inspect_star_bond_cards as _inspect_star_bond_cards,
            inspect_star_bond_state as _inspect_star_bond_state,
        )
        from bsm.poi import (
            FILES as _FILES,
            POIIndex as _POIIndex,
            has_poi_file as _has_poi_file,
        )

        _RUNTIME_SYMBOLS = {
            "cv2": _cv2,
            "np": _np,
            "Capture": _Capture,
            "configure_process": _configure_process,
            "load": _load,
            "setup_logging": _setup_logging,
            "estimate_heading": _estimate_heading,
            "analyze_catch_frame": _analyze_catch_frame,
            "compute_frame_quality": _compute_frame_quality,
            "default_ocr": _default_ocr,
            "default_ocr_available": _default_ocr_available,
            "default_ocr_notice": _default_ocr_notice,
            "is_bottom_white_panel": _is_bottom_white_panel,
            "detect_minimap_special_kibo": _detect_minimap_special_kibo,
            "MountMonitor": _MountMonitor,
            "MountState": _MountState,
            "detect_mount_state": _detect_mount_state,
            "inspect_mobile_mount_state": _inspect_mobile_mount_state,
            "inspect_mount_state": _inspect_mount_state,
            "StarBondMonitor": _StarBondMonitor,
            "StarBondObservation": _StarBondObservation,
            "inspect_star_bond_button": _inspect_star_bond_button,
            "inspect_star_bond_cards": _inspect_star_bond_cards,
            "inspect_star_bond_state": _inspect_star_bond_state,
            "FILES": _FILES,
            "POIIndex": _POIIndex,
            "has_poi_file": _has_poi_file,
            "FOG_STATE": _FOG_STATE,
            "Matcher": _Matcher,
            "SCALES": _SCALES,
            "Tracker": _Tracker,
            "WIDE_SCALES": _WIDE_SCALES,
            "ROOT": _ROOT,
            "MapData": _MapData,
            "build_maps": _build_maps,
            "read_image": _read_image,
        }
        return _RUNTIME_SYMBOLS


def _ensure_runtime_imports():
    """延迟加载 OpenCV/NumPy 与定位识别依赖，让主窗口先秒开显示再在后台初始化引擎。"""
    symbols = _load_runtime_symbols()
    # 使用 setdefault 保留单测通过 patch.object(app, ...) 注入的替身，同时补回退栈删除的符号。
    ns = globals()
    for key, value in symbols.items():
        ns.setdefault(key, value)


def __getattr__(name):
    if name in _LAZY_EXPORTS:
        symbols = _load_runtime_symbols()
        value = symbols[name]
        globals().setdefault(name, value)
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def map_error_message(error):
    return f"地图文件读取失败：{error}。请完整解压到可写的普通文件夹后重试"


class LiveWorker:
    def __init__(self, hz, region):
        self.events = LiveEvents()
        self.stop = Event()
        self.sweep_active = Event()
        self.catch_active = Event()
        self.catch_active.set()
        self.map_retry = Event()
        self._dismount_event = Event()
        self._target_lock = Lock()
        self._target_dirty = Event()
        self.manual_hwnd = None
        self.preferred_window = None
        self.overlay_rect = None
        self.sampling_paused = set()
        self.sampling_errors = defaultdict(deque)
        for _feat in ("抓捕识别", "骑乘识别", "小地图特殊奇波", "星结识别"):
            self.sampling_errors[_feat] = deque()
        self.region = region
        self.map_error = None
        self.period = 1 / min(15, max(1, hz))

    def set_target_window(self, hwnd):
        """设置手动目标窗口句柄（None 表示恢复自动识别游戏窗口）。"""
        with self._target_lock:
            self.manual_hwnd = int(hwnd) if hwnd else None
            if self.manual_hwnd is None:
                self.preferred_window = None
        self._target_dirty.set()

    def set_preferred_window(self, pref):
        """设置持久化的目标窗口偏好（None 表示恢复自动识别游戏窗口）。"""
        with self._target_lock:
            if isinstance(pref, dict):
                copied = dict(pref)
                picked = getattr(pref, "picked_hwnd", None)
                if picked is not None:
                    copied["picked_hwnd"] = int(picked)
                self.preferred_window = copied
            else:
                self.preferred_window = None
            self.manual_hwnd = None
        self._target_dirty.set()

    def notify_manual_dismount(self):
        """玩家在游戏内按下 T 键解除骑乘：立即重置骑乘去抖并短暂抑制动画残影弹回。"""
        self._dismount_event.set()

    def _current_target_state(self):
        with self._target_lock:
            return self.manual_hwnd, (dict(self.preferred_window) if self.preferred_window else None)

    def _current_target_window(self):
        with self._target_lock:
            return self.manual_hwnd

    @staticmethod
    def count_recent_failure(failures, now=None, window=60):
        now = perf_counter() if now is None else now
        failures.append(now)
        while failures and now - failures[0] > window:
            failures.popleft()
        return len(failures)

    def sample_optional(self, feature, action, *args, now=None):
        """隔离抓捕/骑乘等可选采样的异常，避免单次截屏或 OpenCV 报错打死核心定位线程。"""
        if feature in self.sampling_paused:
            return None
        try:
            return action(*args)
        except Exception:
            count = self.count_recent_failure(self.sampling_errors[feature], now=now)
            if count == 1 or count >= 5:
                logging.exception("%s出错（近 60 秒第 %d 次）", feature, count)
            else:
                logging.warning("%s出错（近 60 秒第 %d 次）", feature, count)
            if count >= 5:
                self.sampling_paused.add(feature)
                logging.warning("%s连续出错已自动暂停，核心定位继续运行", feature)
            return None

    def drain(self):
        for _ in range(POLL_EVENT_LIMIT):
            try:
                yield self.events.get_nowait()
            except Empty:
                return

    def status(self, value):
        self.events.put(("status", value))

    def load_maps(self):
        """逐个区域准备地图：先上次所在的区域，准备好一个就立刻显示，不必等三张都好。"""
        _ensure_runtime_imports()
        from bsm.mapdata import LEVELS, REGIONS, cache_paths
        first = self.region or getattr(self, "prefer", None)
        order = sorted(REGIONS, key=lambda region: region != first)
        cache = ROOT / "maps" / "cache"
        maps, points = {}, {}
        errors = []
        for i, region in enumerate(order, 1):
            name = REGIONS[region]
            try:
                cold = not all(path.is_file() for d in LEVELS for path in cache_paths(cache, region, d))
                self.events.put(("loading", f"正在生成地图缓存 {i}/{len(order)}：{name}" if cold
                                 else f"正在读取地图 {i}/{len(order)}：{name}"))
                for available in build_maps(regions=[region]):
                    maps[available] = MapData(available, preload_d2=(i == 1))
            except (OSError, cv2.error) as error:
                logging.exception("区域 %s 的地图载入失败", region)
                errors.append(f"{name}：{error}")
                continue
            if region not in maps:
                continue
            self.events.put(("maps", dict(maps)))
            if has_poi_file(region, ROOT):
                try:
                    points[region] = POIIndex.load(region)
                except (OSError, ValueError, KeyError):
                    logging.exception("区域 %s 的点位载入失败", region)
                self.events.put(("pois", dict(points)))
        self.map_error = map_error_message(errors[0]) if errors else None
        self.events.put(("loading", self.map_error))
        if self.map_error:
            self.status(self.map_error)
        return maps

    def reload_requested(self):
        if self.map_retry.is_set():
            self.map_retry.clear()
            maps = self.load_maps()
            if not maps and self.map_error is None:
                self.events.put(("loading", "地图文件读取失败：未找到地图瓦片"))
            return maps
        return None

    def run(self):
        try:
            _ensure_runtime_imports()
            cv2.setNumThreads(2)
            if getattr(self, "lower_priority_on_start", False):
                from bsm.capture import lower_process_priority
                lower_process_priority()
            # Cache building already discovers usable regions independently,
            # including native maps and regions with partial tile coverage.
            maps = self.load_maps()
            if self.stop.is_set():
                return
            if not maps and self.map_error is None:
                self.events.put(("loading", "地图文件读取失败：未找到地图瓦片"))
            while not maps and not self.stop.wait(.1):
                maps = self.reload_requested() or {}
            if self.stop.is_set() or not maps:
                return
            failures = deque()
            while not self.stop.is_set():
                matcher = Matcher(maps)
                capture = Capture()
                try:
                    with ThreadPoolExecutor(max_workers=1) as executor:
                        self.track(capture, matcher, executor)
                    return
                except Exception:
                    logging.exception("定位线程出错")
                    if self.stop.is_set():
                        return
                    if self.count_recent_failure(failures) > 5:
                        self.status("运行错误，请查看日志")
                        return
                    self.status("定位出错，正在重启定位…")
                    if self.stop.wait(1):
                        return
                finally:
                    capture.close()
        except Exception:
            logging.exception("地图工作线程错误")
            self.status("运行错误，请查看日志")

    def track(self, capture, matcher, executor):
        _ensure_runtime_imports()
        tracker = Tracker(matcher, self.region)
        epoch = 0
        next_wide = 0.0
        pending = None
        last_time = None
        previous_state = None
        previous_window = (None, None, None)
        next_catch_check = 0.0
        catch_screen_active = False
        catch_session_open = False
        catch_absent_frames = 0
        catch_fast_until = 0.0
        prev_catch_thumb = None
        last_catch_reject = ("", -1e9)
        mount_monitor = MountMonitor()
        next_mount_check = 0.0
        last_mount_state = MountState()
        dismount_suppress_until = 0.0
        star_bond_monitor = StarBondMonitor()
        next_star_bond_check = 0.0
        last_star_bond = False
        prev_minimap_visible = True
        next_kibo_check = 0.0
        kibo_tracking_active = False
        kibo_last_hit = -1e9
        last_ocr_notice = None

        def _apply_target_to_capture():
            hwnd_val, pref_val = self._current_target_state()
            if pref_val is not None and hasattr(capture, "set_preferred_window"):
                capture.set_preferred_window(pref_val)
            elif hasattr(capture, "set_manual_hwnd"):
                if pref_val is None and hasattr(capture, "set_preferred_window") and hwnd_val is None:
                    capture.set_preferred_window(None)
                capture.set_manual_hwnd(hwnd_val)

        _apply_target_to_capture()
        self._target_dirty.clear()
        while not self.stop.is_set():
            refreshed = self.reload_requested()
            if refreshed:
                matcher = Matcher(refreshed)
                tracker = Tracker(matcher, tracker.region)
                epoch += 1
            if self._target_dirty.is_set():
                self._target_dirty.clear()
                _apply_target_to_capture()
                tracker = Tracker(matcher, tracker.region)
                epoch += 1
                next_wide = 0.0
            start = perf_counter()
            if self._dismount_event.is_set():
                self._dismount_event.clear()
                mount_monitor.reset()
                last_mount_state = MountState()
                dismount_suppress_until = start + DISMOUNT_SUPPRESS_SECONDS
            calibrating = False

            def show_calibration():
                nonlocal calibrating
                calibrating = True
                self.status("正在校准小地图")

            previous_key = getattr(capture, "client_key", None)
            capture.overlay_rect = self.overlay_rect
            tick_capture = capture if isinstance(capture, Capture) else None
            if tick_capture is not None:
                tick_capture.begin_tick()
            try:
                previous_circle = capture.circle
                defer = tracker.matchable and bool(pending or tracker.candidate)
                try:
                    frame, capture_state = capture.grab(start, show_calibration, defer_recovery=defer)
                except TypeError:
                    frame, capture_state = capture.grab(start, show_calibration)
            except Exception:
                if previous_state != "抓屏失败":
                    logging.exception("抓屏失败")
                frame, capture_state = None, "抓屏失败"
            snapshot = capture.window_snapshot
            if (capture.circle != previous_circle
                    or getattr(capture, "client_key", None) != previous_key
                    or snapshot[0] != previous_window[0]):
                tracker = Tracker(matcher, tracker.region)
                epoch += 1
            if snapshot != previous_window:
                previous_window = snapshot
                self.events.put(("roi", snapshot))
            was_visible = tracker.visible
            was_matchable = tracker.matchable
            fix, state, _ = tracker.step(frame, start)
            if (tracker.visible != was_visible or tracker.matchable != was_matchable
                    or (pending and fix and not tracker.provisional)):
                epoch += 1
            if pending and pending[0].done():
                future, request_epoch, sample_time, scope = pending
                try:
                    vote, elapsed = future.result()
                    logging.debug("全图搜索 %.1f 毫秒", elapsed)
                    if request_epoch == epoch and tracker.matchable:
                        tracker.last_search_s = elapsed / 1000
                        if start - sample_time > tracker.freshness:
                            tracker.finish_search(None, sample_time, scope, completed=start)
                        else:
                            verified = tracker.verify_search(vote, frame, start, sample_time, scope)
                            if verified:
                                fix = verified
                                state = "已定位"
                except Exception:
                    logging.exception("全图搜索失败")
                    if request_epoch == epoch and tracker.matchable:
                        tracker.finish_search(None, sample_time, scope, completed=start)
                pending = None
            state = capture_state or state
            if state == FOG_STATE:
                # 已看到带迷雾的小地图说明裁剪框仍有效，不要误触发重校准。
                capture.last_good = start
            capture.report(state, start)
            if (tracker.matchable and (not fix or tracker.provisional is True)
                    and pending is None and tracker.search_due(start)):
                scope = tracker.search_region
                last_good = getattr(capture, "last_good", start)
                if not isinstance(last_good, (int, float)):
                    last_good = start
                candidate = tracker.candidate if isinstance(tracker.candidate, tuple) else None
                temporal = tracker.temporal if isinstance(tracker.temporal, tuple) else None
                wide = ((tracker.provisional is True or start - last_good >= 10)
                        and start >= next_wide and not (candidate or temporal))
                scales = SCALES
                if wide:
                    next_wide = start + 9
                    scales = WIDE_SCALES
                elif candidate and candidate[0].scale not in SCALES:
                    scales = (*SCALES, candidate[0].scale)
                future = executor.submit(timed_search, matcher, frame, scope, scales,
                                         tracker.prepared_clean)
                pending = future, epoch, start, scope
            located = frame is not None and fix is not None and state == "已定位"
            norm_frame = (
                tracker.prepared_norm
                if (getattr(tracker, "prepared_frame", None) is frame
                    and isinstance(getattr(tracker, "prepared_norm", None), np.ndarray))
                else frame
            )
            heading = estimate_heading(norm_frame) if located else None
            elapsed = (perf_counter()-start)*1000
            fps = 1/(start-last_time) if last_time is not None else 0
            last_time = start
            if state != previous_state:
                logging.info("%s", state)
                previous_state = state
            display_state = "正在校准小地图" if calibrating and capture_state != "抓屏失败" else state
            self.events.put(("frame", (0, fix, display_state, elapsed, fps, heading)))
            if located:
                if start >= next_kibo_check:
                    next_kibo_check = start + 0.25
                    kibo_hits = self.sample_optional("小地图特殊奇波", detect_minimap_special_kibo, norm_frame)
                    if kibo_hits:
                        kibo_tracking_active = True
                        kibo_last_hit = start
                        self.events.put(("minimap_kibo", (fix, tuple(kibo_hits), start)))
                    elif kibo_tracking_active:
                        self.events.put(("minimap_kibo", (fix, (), start)))
                        if start - kibo_last_hit > 2.5:
                            kibo_tracking_active = False
            elif kibo_tracking_active:
                kibo_tracking_active = False
                self.events.put(("minimap_kibo_clear", None))
            minimap_vis = bool(tracker.visible) and state != "小地图不可见"
            if self.sweep_active.is_set() and self.catch_active.is_set():
                if (not minimap_vis
                        and not located
                        and not last_star_bond
                        and capture_state not in ("未找到游戏", "抓屏失败", "已选窗口已关闭", "目标窗口不可见")
                        and start >= next_catch_check):
                    in_fast_window = catch_screen_active or start < catch_fast_until
                    next_catch_check = start + (0.15 if in_fast_window else 0.25)

                    def _check_catch():
                        should_grab_full = True
                        if hasattr(capture, "grab_catch_panel"):
                            panel = capture.grab_catch_panel()
                            if isinstance(panel, np.ndarray):
                                should_grab_full = is_bottom_white_panel(panel)
                            elif isinstance(capture, Capture):
                                should_grab_full = False
                        if not should_grab_full:
                            return None, None, False, None
                        full_frame = capture.grab_client()
                        if full_frame is None:
                            return None, None, False, None
                        thumb, fdiff, sharp = compute_frame_quality(full_frame, prev_catch_thumb)
                        try:
                            res = analyze_catch_frame(full_frame, frame_diff=fdiff, sharpness=sharp)
                        except TypeError:
                            res = analyze_catch_frame(full_frame)
                        return res, full_frame, True, thumb

                    checked = self.sample_optional("抓捕识别", _check_catch)
                    ocr_notice = default_ocr_notice()
                    if ocr_notice != last_ocr_notice:
                        last_ocr_notice = ocr_notice
                        self.events.put(("ocr_capability", ocr_notice))
                    if checked is not None:
                        catch_result, full_frame, panel_hit, new_thumb = checked
                    else:
                        catch_result, full_frame, panel_hit, new_thumb = (None, None, False, None)
                    if panel_hit:
                        prev_catch_thumb = new_thumb
                        catch_fast_until = start + 1.5
                        next_catch_check = start + 0.15
                    else:
                        prev_catch_thumb = None
                    if catch_result is not None and catch_result.is_catch_screen:
                        catch_absent_frames = 0
                        catch_screen_active = True
                        catch_session_open = True
                        shot = full_frame.copy() if catch_result.is_special else None
                        self.events.put(("catch_frame", (catch_result, shot)))
                    else:
                        if catch_result is not None and getattr(catch_result, "reject_reason", "") not in ("", "no_bottom_panel", "empty_frame", "ocr_unavailable"):
                            reason = catch_result.reject_reason
                            if reason != last_catch_reject[0] or start - last_catch_reject[1] >= 10.0:
                                logging.info("自动截图拦截非结算界面: reason=%s", reason)
                                last_catch_reject = (reason, start)
                        if catch_screen_active:
                            # 小地图仍未恢复期间（切窗失焦/点查看详情/单帧 OCR 漏检）：连续 2 帧缺失才发软暂停，
                            # 仅保底提交未落盘缓冲帧而不清空会话锁，彻底防止返回同一结算页后重复截第二张。
                            catch_absent_frames += 1
                            if catch_absent_frames >= 2:
                                catch_screen_active = False
                                catch_absent_frames = 0
                                self.events.put(("catch_pause", None))
                elif ((minimap_vis or located or last_star_bond
                       or capture_state in ("未找到游戏", "已选窗口已关闭", "目标窗口不可见"))
                      and (catch_screen_active or catch_session_open or prev_catch_thumb is not None)):
                    prev_catch_thumb = None
                    catch_fast_until = 0.0
                    catch_absent_frames = 0
                    if catch_screen_active or catch_session_open:
                        catch_screen_active = False
                        catch_session_open = False
                        self.events.put(("catch_clear", None))
            elif catch_screen_active or catch_session_open or prev_catch_thumb is not None:
                prev_catch_thumb = None
                catch_fast_until = 0.0
                catch_absent_frames = 0
                if catch_screen_active or catch_session_open:
                    catch_screen_active = False
                    catch_session_open = False
                    self.events.put(("catch_clear", None))
            star_bond_eligible = (
                self.sweep_active.is_set()
                and not catch_screen_active
                and capture_state not in ("未找到游戏", "抓屏失败", "已选窗口已关闭", "目标窗口不可见")
            )
            if star_bond_eligible:
                if minimap_vis:
                    if last_star_bond or star_bond_monitor.active:
                        star_bond_monitor.update(
                            StarBondObservation(active=False, reason="minimap_visible"),
                            minimap_visible=True,
                        )
                        if last_star_bond:
                            logging.info("星结状态变化: True -> False (reason=minimap_visible)")
                            last_star_bond = False
                            self.events.put(("star_bond_state", False))
                else:
                    if prev_minimap_visible or start >= next_star_bond_check:
                        next_star_bond_check = start + 0.18

                        def _check_star_bond():
                            obs = None
                            is_cloud = (getattr(capture, "cloud", False) is True
                                        and isinstance(getattr(capture, "viewport", None), tuple))
                            if is_cloud and hasattr(capture, "grab_cloud_view"):
                                view = capture.grab_cloud_view()
                                if isinstance(view, np.ndarray):
                                    obs = inspect_star_bond_state(
                                        view, minimap_visible=False,
                                        preferred_layout=star_bond_monitor.preferred_layout,
                                    )
                            if obs is None and hasattr(capture, "grab_star_bond_br_roi"):
                                br_res = capture.grab_star_bond_br_roi()
                                if (isinstance(br_res, tuple) and len(br_res) == 2
                                        and isinstance(br_res[0], np.ndarray)):
                                    br_frame, client_size = br_res
                                    btn_hit, btn_strong, lay, btn_m = inspect_star_bond_button(
                                        br_frame, client_size,
                                        preferred_layout=star_bond_monitor.preferred_layout,
                                    )
                                    if not btn_hit:
                                        obs = StarBondObservation(
                                            active=False, button_hit=False, cards_hit=False,
                                            reason="no_button", layout=lay, metrics=btn_m,
                                        )
                                    else:
                                        left_res = (capture.grab_star_bond_left_roi()
                                                    if hasattr(capture, "grab_star_bond_left_roi") else None)
                                        if (isinstance(left_res, tuple) and len(left_res) == 3
                                                and isinstance(left_res[0], np.ndarray)):
                                            left_frame, l_size, l_origin = left_res
                                            card_n, has_glow, card_lay, card_m = inspect_star_bond_cards(
                                                left_frame, l_size, roi_origin=l_origin, preferred_layout=lay,
                                            )
                                            cards_hit = bool(
                                                card_n >= 2 or (card_n == 1 and has_glow and btn_strong)
                                            )
                                            obs = StarBondObservation(
                                                active=cards_hit, button_hit=True, cards_hit=cards_hit,
                                                reason=("star_bond_full" if card_n >= 2
                                                        else "star_bond_single_card" if cards_hit
                                                        else "no_cards"),
                                                layout=card_lay, metrics={**btn_m, **card_m},
                                            )
                            if obs is None:
                                return None
                            return star_bond_monitor.update(obs, minimap_visible=False)

                        sb_active = self.sample_optional("星结识别", _check_star_bond, now=start)
                        if sb_active is not None and sb_active != last_star_bond:
                            obs = star_bond_monitor.last_observation
                            m = obs.metrics
                            logging.info(
                                "星结状态变化: %s -> %s (reason=%s, layout=%s, btn=%s, cards=%s, "
                                "paired=%s, conf=%s, r1=%s, r2=%s)",
                                last_star_bond, sb_active, obs.reason, obs.layout,
                                obs.button_hit, obs.cards_hit, m.get("paired_n", "-"),
                                m.get("confidence", "-"), m.get("r1", "-"), m.get("r2", "-"),
                            )
                            last_star_bond = sb_active
                            self.events.put(("star_bond_state", sb_active))
            elif last_star_bond or star_bond_monitor.active:
                if last_star_bond:
                    logging.info("星结状态重置: True -> False")
                star_bond_monitor.reset()
                last_star_bond = False
                self.events.put(("star_bond_state", False))
            prev_minimap_visible = minimap_vis
            mount_eligible = (
                self.sweep_active.is_set()
                and not catch_screen_active
                and capture_state not in ("未找到游戏", "抓屏失败", "已选窗口已关闭", "目标窗口不可见")
            )
            if mount_eligible and not last_star_bond:
                if start >= next_mount_check:
                    next_mount_check = start + 0.25

                    def _check_mount():
                        nonlocal dismount_suppress_until
                        obs = None
                        is_cloud = (getattr(capture, "cloud", False) is True
                                    and isinstance(getattr(capture, "viewport", None), tuple))
                        if is_cloud and hasattr(capture, "grab_cloud_view"):
                            view = capture.grab_cloud_view()
                            if view is not None:
                                obs = inspect_mobile_mount_state(view)
                                if obs.kind == "no_hud":
                                    obs = inspect_mount_state(
                                        view, preferred_layout=mount_monitor.preferred_layout
                                    )
                        if obs is None:
                            roi_frame, client_size = capture.grab_mount_roi()
                            if roi_frame is None:
                                return None
                            use_ocr = default_ocr_available()
                            obs = inspect_mount_state(
                                roi_frame,
                                client_size,
                                preferred_layout=mount_monitor.preferred_layout,
                                ocr_fn=default_ocr if use_ocr else None,
                                ocr_available_fn=default_ocr_available if use_ocr else None,
                                preferred_text_band=mount_monitor.preferred_text_band,
                                minimap_visible=minimap_vis,
                            )
                        if start < dismount_suppress_until:
                            if obs.kind == "on_foot":
                                dismount_suppress_until = 0.0
                            elif obs.kind == "mounted":
                                return MountState(False, False)
                        return mount_monitor.update_observation(obs)

                    mstate = self.sample_optional("骑乘识别", _check_mount, now=start)
                    if mstate is not None and mstate != last_mount_state:
                        if mstate.mounted != last_mount_state.mounted:
                            obs = mount_monitor.last_observation
                            m = obs.metrics
                            logging.info(
                                "骑乘状态变化: %s -> %s (kind=%s, reason=%s, layout=%s, "
                                "s2_v=%s, bg_v=%s, dc=%s, rx=%s, k2=%s, k3=%s, k4=%s, keycaps=%s, ocr=%s)",
                                last_mount_state.mounted, mstate.mounted, obs.kind, obs.reason, obs.layout,
                                m.get("s2_v", "-"), m.get("bg_v", "-"), m.get("s2_dc", "-"),
                                m.get("s2_rx", "-"), m.get("k2", "-"), m.get("k3", "-"), m.get("k4", "-"),
                                m.get("keycaps", "-"),
                                f"b{m['ocr_band']}:{m.get('ocr_text', '')}" if "ocr_band" in m else "-",
                            )
                        last_mount_state = mstate
                        self.events.put(("mount_state", mstate))
            elif not mount_eligible and last_mount_state != MountState():
                if last_mount_state.mounted:
                    reason = (
                        "sweep_off" if not self.sweep_active.is_set()
                        else "catch_screen" if catch_screen_active
                        else str(capture_state)
                    )
                    logging.info("骑乘状态重置: True -> False (reason=%s)", reason)
                mount_monitor.reset()
                last_mount_state = MountState()
                self.events.put(("mount_state", last_mount_state))
            if tick_capture is not None:
                tick_capture.end_tick()
            period = 1 if capture_state in ("未找到游戏", "已选窗口已关闭") else self.period
            self.stop.wait(max(0, period - (perf_counter()-start)))


def timed_search(matcher, frame, region, scales=None, clean=None):
    _ensure_runtime_imports()
    if scales is None:
        scales = SCALES
    start = perf_counter()
    if clean is None:
        fix = matcher.global_search(frame, scales, region)
    else:
        fix = matcher.global_search(frame, scales, region, clean=clean)
    elapsed = (perf_counter()-start)*1000
    if scales is WIDE_SCALES:
        logging.info("宽范围搜索 %.1f 毫秒，最佳比例 %s，分数 %s", elapsed,
                     f"{fix.scale:.2f}" if fix else "—", f"{fix.score:.3f}" if fix else "—")
    return fix, elapsed


def make_lan(maps_getter):
    from bsm.lan import LanServer
    return LanServer(maps_getter)


def _acquire_single_instance(wait_single=False):
    """创建命名互斥锁进行单实例检测（使用 use_last_error=True 避免 GetLastError 竞态）。"""
    if sys.platform != "win32":
        return None, False
    import ctypes
    from ctypes import wintypes as w
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create_mutex = kernel.CreateMutexW
    create_mutex.restype = w.HANDLE
    create_mutex.argtypes = (w.LPVOID, w.BOOL, w.LPCWSTR)
    close_handle = kernel.CloseHandle
    close_handle.restype = w.BOOL
    close_handle.argtypes = (w.HANDLE,)

    def _try_once():
        handle = create_mutex(None, False, SINGLE_MUTEX_NAME)
        err = ctypes.get_last_error()
        # 183 = ERROR_ALREADY_EXISTS；5 = ERROR_ACCESS_DENIED（已有管理员实例持有互斥锁）
        already = (err == 183) or (not handle and err == 5)
        return handle, already

    handle, already = _try_once()
    if already and wait_single:
        for _ in range(35):
            if handle:
                close_handle(handle)
            sleep(0.15)
            handle, already = _try_once()
            if not already:
                break
    return handle, already


def bring_existing_window_to_front(wait_seconds=3.0):
    """已经开着一个时：唤醒并把它的窗口调到最前面（支持最小化、小窗穿透态、管理员实例及启动中交接）；
    如果窗口所在的显示器已断开（窗口在所有屏幕之外），先挪回主屏幕。"""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes as w
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
    except OSError:
        pass
    user = ctypes.WinDLL("user32", use_last_error=True)

    def _bind(name, restype, *argtypes):
        fn = getattr(user, name)
        fn.restype = restype
        fn.argtypes = argtypes
        return fn

    find_window = _bind("FindWindowW", w.HWND, w.LPCWSTR, w.LPCWSTR)
    is_iconic = _bind("IsIconic", w.BOOL, w.HWND)
    show_window = _bind("ShowWindow", w.BOOL, w.HWND, ctypes.c_int)
    set_foreground = _bind("SetForegroundWindow", w.BOOL, w.HWND)
    monitor_from_window = _bind("MonitorFromWindow", w.HMONITOR, w.HWND, w.DWORD)
    set_window_pos = _bind("SetWindowPos", w.BOOL, w.HWND, w.HWND, *([ctypes.c_int] * 4), w.UINT)
    get_window_pid = _bind("GetWindowThreadProcessId", w.DWORD, w.HWND, ctypes.POINTER(w.DWORD))
    allow_set_fg = _bind("AllowSetForegroundWindow", w.BOOL, w.DWORD)
    register_msg = _bind("RegisterWindowMessageW", w.UINT, w.LPCWSTR)
    post_message = _bind("PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)

    enum_proc = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    enum_windows = _bind("EnumWindows", w.BOOL, enum_proc, w.LPARAM)
    get_window_text = _bind("GetWindowTextW", ctypes.c_int, w.HWND, w.LPWSTR, ctypes.c_int)

    def _find_main_hwnd():
        found = find_window(None, APP_TITLE)
        if found:
            return found
        buf = ctypes.create_unicode_buffer(256)
        matched = [0]

        @enum_proc
        def _visit(h, _):
            if get_window_text(h, buf, len(buf)):
                t = buf.value
                if (t == APP_NAME or t.startswith(f"{APP_NAME} v")) and "小窗工具条" not in t and "使用说明" not in t:
                    matched[0] = h
                    return False
            return True

        enum_windows(_visit, 0)
        return matched[0]

    hwnd = _find_main_hwnd()
    if not hwnd and wait_seconds > 0:
        deadline = perf_counter() + float(wait_seconds)
        while not hwnd and perf_counter() < deadline:
            sleep(0.05)
            hwnd = _find_main_hwnd()
    if not hwnd:
        return False
    pid = w.DWORD()
    get_window_pid(hwnd, ctypes.byref(pid))
    if pid.value:
        allow_set_fg(pid.value)
    wake_msg = register_msg(WAKE_MESSAGE_NAME)
    if wake_msg:
        post_message(hwnd, wake_msg, 0, 0)
    if is_iconic(hwnd):
        show_window(hwnd, 9)  # SW_RESTORE
    if not monitor_from_window(hwnd, 0):  # MONITOR_DEFAULTTONULL：不在任何显示器上
        set_window_pos(hwnd, None, 80, 80, 0, 0, 0x0001 | 0x0004)  # NOSIZE | NOZORDER
    show_window(hwnd, 5)  # SW_SHOW
    set_foreground(hwnd)
    return True


def _show_fatal_error(error):
    """无控制台打包模式下若启动异常，弹出原生错误提示框，避免静默退出表现为“点击无反应”。"""
    if sys.platform != "win32" or sys.stderr is not None:
        return
    try:
        import ctypes
        from ctypes import wintypes as w
        user = ctypes.WinDLL("user32", use_last_error=True)
        msg_box = user.MessageBoxW
        msg_box.restype = ctypes.c_int
        msg_box.argtypes = (w.HWND, w.LPCWSTR, w.LPCWSTR, w.UINT)
        msg_box(
            None,
            f"程序启动失败：{error}\n\n请查看软件目录下 logs/bsm.log 获取详细信息。",
            APP_TITLE,
            0x00000010,  # MB_OK | MB_ICONERROR
        )
    except OSError:
        pass


def main():
    parser = argparse.ArgumentParser(description="蓝原更好的地图 · 一网打尽 APbetterMap-KiboOnly")
    parser.add_argument("--wait-single", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    # 最先做单实例检测（不加载 OpenCV/Tk/PIL，重复双击可在百毫秒内直接唤起已有窗口）
    _mutex, already_running = _acquire_single_instance(wait_single=args.wait_single)
    if already_running:
        if _mutex and sys.platform == "win32":
            import ctypes
            from ctypes import wintypes as w
            close_handle = ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle
            close_handle.argtypes = (w.HANDLE,)
            close_handle(w.HANDLE(_mutex))
        bring_existing_window_to_front()
        return

    hotkey = switch_hotkey = sprint_hotkey = sweep_hotkey = locate_hotkey = None
    try:
        from bsm.capture import enable_dpi_awareness, foreground
        from bsm.config import (
            install_exception_hooks,
            load as load_config,
            log_environment_summary,
            setup_logging as init_logging,
        )
        from bsm.mapdata import RESOURCES, ROOT as APP_ROOT
        from bsm.version import VERSION

        enable_dpi_awareness()
        startup_error = None
        try:
            with TemporaryFile(dir=APP_ROOT):
                pass
            init_logging(console=sys.stderr is not None)
            install_exception_hooks()
        except OSError as error:
            startup_error = map_error_message(f"软件目录或日志目录无法写入（{error}）")

        previous = foreground()  # 启动前的前台窗口（仅当为游戏窗口时避免抢焦点）
        try:  # 让任务栏显示本软件自己的图标，而不是 Python 的
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("APbetterMap-KiboOnly")
        except (AttributeError, OSError):
            pass

        import tkinter as tk
        from bsm.hotkey import FALLBACK_OVERLAY_KEYS, GlobalHotkey
        from bsm.ui import MapWindow

        settings = load_config()
        settings.pop("calibration", None)
        hotkey = GlobalHotkey(binding_id=1)
        switch_hotkey = GlobalHotkey(binding_id=2)
        sprint_hotkey = GlobalHotkey(binding_id=3)
        sweep_hotkey = GlobalHotkey(binding_id=4)
        locate_hotkey = GlobalHotkey(binding_id=5)

        root = tk.Tk()
        root.withdraw()
        icon = RESOURCES / "assets" / "app.ico"
        if icon.exists():
            try:
                root.iconbitmap(default=str(icon))
            except tk.TclError:
                logging.warning("无法设置窗口图标", exc_info=True)
        worker = LiveWorker(float(settings["hz"]), None)
        worker.prefer = settings.get("last_region")  # 先加载上次所在的区域
        worker.lower_priority_on_start = True
        window = MapWindow(
            root, settings, worker, make_lan, hotkey,
            switch_hotkey, sprint_hotkey, sweep_hotkey, locate_hotkey,
        )
        from bsm import widgets as _widgets
        try:
            screen_size = f"{root.winfo_screenwidth()}x{root.winfo_screenheight()}"
        except tk.TclError:
            screen_size = None
        log_environment_summary(
            VERSION, settings,
            is_admin=getattr(window, "is_admin", False),
            target_window=window.store.data.get("target_window"),
            screen_size=screen_size,
            dpi_scale=getattr(_widgets, "SCALE", None),
        )
        window.show(previous)
        if startup_error:
            window.show_loading(startup_error)
            window.status.set(startup_error)
        else:
            window.show_loading("正在初始化地图引擎…")
        # 先把主窗口完整绘制到屏幕，再启动后台线程加载 OpenCV 与地图缓存，避免首帧被阻塞
        root.update()
        Thread(target=worker.run, daemon=True, name="地图定位").start()
        saved_hk = window.overlay.settings["hotkey"]
        if not hotkey.start(saved_hk):
            used = {
                window.overlay.settings.get(k, "")
                for k in ("sweep_hotkey", "locate_hotkey", "auto_switch_hotkey", "auto_sprint_hotkey")
            }
            recovered = None
            for cand in FALLBACK_OVERLAY_KEYS:
                if cand != saved_hk and cand not in used and hotkey.start(cand):
                    recovered = cand
                    break
            if recovered:
                window.overlay.settings["hotkey"] = recovered
                for btn in window.hotkey_control("hotkey")[0]:
                    btn.update_label(recovered, False)
                window._refresh_hotkey_tips()
                window.schedule_save()
                logging.warning("展开/小窗快捷键 %s 被占用，已自动回退为 %s", saved_hk, recovered)
                window.overlay_key_notice.set(f"原快捷键 {saved_hk} 被占用，已自动切换为 {recovered}")
                window.status.set(f"原快捷键 {saved_hk} 被其他程序占用，已自动切换为 {recovered}")
            else:
                window.overlay_key_notice.set("快捷键被占用")
        for key, binding in (
            ("sweep_hotkey", sweep_hotkey),
            ("locate_hotkey", locate_hotkey),
            ("auto_switch_hotkey", switch_hotkey),
            ("auto_sprint_hotkey", sprint_hotkey),
        ):
            combo = window.overlay.settings.get(key, "")
            if combo and not binding.start(combo):
                window.overlay_key_notice.set("快捷键被占用")
        if not startup_error:
            window.schedule_startup_update_check()
        root.mainloop()
    except Exception as error:
        logging.exception("蓝原更好的地图 · 一网打尽启动失败")
        _show_fatal_error(error)
    finally:
        for binding in (hotkey, switch_hotkey, sprint_hotkey, sweep_hotkey, locate_hotkey):
            if binding is not None:
                binding.stop()
        if _mutex and sys.platform == "win32":
            import ctypes
            from ctypes import wintypes as w
            close_handle = ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle
            close_handle.argtypes = (w.HANDLE,)
            close_handle(w.HANDLE(_mutex))


if __name__ == "__main__":
    main()

