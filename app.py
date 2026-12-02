"""蓝原更好的地图 · 一网打尽（APbetterMap-KiboOnly）入口。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import logging
from pathlib import Path
from queue import Empty, SimpleQueue
import sys
from tempfile import TemporaryFile
from threading import Event, Thread
from time import perf_counter, sleep

import cv2
import numpy as np

from bsm.capture import Capture, configure_process
from bsm.config import load, setup_logging
from bsm.heading import estimate_heading
from bsm.kibo_catch import analyze_catch_frame, is_bottom_white_panel
from bsm.mount import MountMonitor, MountState, detect_mount_state
from bsm.poi import FILES, POIIndex, has_poi_file
from bsm.locator import Matcher, SCALES, Tracker
from bsm.mapdata import ROOT, MapData, build_maps, read_image


def map_error_message(error):
    return f"地图文件读取失败：{error}。请完整解压到可写的普通文件夹后重试"


class LiveWorker:
    def __init__(self, hz, region):
        self.events = SimpleQueue()
        self.stop = Event()
        self.sweep_active = Event()
        self.catch_active = Event()
        self.catch_active.set()
        self.map_retry = Event()
        self.region = region
        self.map_error = None
        self.period = 1 / min(15, max(1, hz))

    def drain(self):
        while True:
            try:
                yield self.events.get_nowait()
            except Empty:
                return

    def status(self, value):
        self.events.put(("status", value))

    def load_maps(self):
        """逐个区域准备地图：先上次所在的区域，准备好一个就立刻显示，不必等三张都好。"""
        from bsm.mapdata import REGIONS, cache_paths
        first = self.region or getattr(self, "prefer", None)
        order = sorted(REGIONS, key=lambda region: region != first)
        cache = ROOT / "maps" / "cache"
        maps, points = {}, {}
        errors = []
        for i, region in enumerate(order, 1):
            name = REGIONS[region]
            try:
                cold = not all(path.is_file() for path in cache_paths(cache, region, 2))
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
            matcher = Matcher(maps)
            capture = Capture()
            try:
                with ThreadPoolExecutor(max_workers=1) as executor:
                    self.track(capture, matcher, executor)
            finally:
                capture.close()
        except Exception:
            logging.exception("地图工作线程错误")
            self.status("运行错误，请查看日志")

    def track(self, capture, matcher, executor):
        tracker = Tracker(matcher, self.region)
        epoch = 0
        pending = None
        last_time = None
        previous_state = None
        previous_window = (None, None, None)
        next_catch_check = 0.0
        catch_screen_active = False
        mount_monitor = MountMonitor()
        next_mount_check = 0.0
        last_mount_state = MountState()
        while not self.stop.is_set():
            refreshed = self.reload_requested()
            if refreshed:
                matcher = Matcher(refreshed)
                tracker = Tracker(matcher, tracker.region)
                epoch += 1
            start = perf_counter()
            calibrating = False

            def show_calibration():
                nonlocal calibrating
                calibrating = True
                self.status("正在校准小地图")

            try:
                previous_circle = capture.circle
                frame, capture_state = capture.grab(start, show_calibration)
            except Exception:
                if previous_state != "抓屏失败":
                    logging.exception("抓屏失败")
                frame, capture_state = None, "抓屏失败"
            snapshot = capture.window_snapshot
            if capture.circle != previous_circle or snapshot[0] != previous_window[0]:
                tracker = Tracker(matcher, tracker.region)
                epoch += 1
            if snapshot != previous_window:
                previous_window = snapshot
                self.events.put(("roi", snapshot))
            was_visible = tracker.visible
            fix, state, _ = tracker.step(frame, start)
            if tracker.visible != was_visible or (pending and fix):
                epoch += 1
            if pending and pending[0].done():
                future, request_epoch, sample_time, scope = pending
                try:
                    vote, elapsed = future.result()
                    logging.debug("全图搜索 %.1f 毫秒", elapsed)
                    if request_epoch == epoch and tracker.visible and start-sample_time <= 5:
                        fix = tracker.verify_search(vote, frame, start, sample_time, scope)
                        if fix:
                            state = "已定位"
                except Exception:
                    logging.exception("全图搜索失败")
                pending = None
            state = capture_state or state
            capture.report(state, start)
            if tracker.visible and not fix and pending is None and tracker.search_due(start):
                scope = tracker.search_region
                pending = executor.submit(timed_search, matcher, frame, scope), epoch, start, scope
            located = frame is not None and fix is not None and state == "已定位"
            heading = estimate_heading(frame) if located else None
            elapsed = (perf_counter()-start)*1000
            fps = 1/(start-last_time) if last_time is not None else 0
            last_time = start
            if state != previous_state:
                logging.info("%s", state)
                previous_state = state
            display_state = "正在校准小地图" if calibrating and capture_state != "抓屏失败" else state
            self.events.put(("frame", (0, fix, display_state, elapsed, fps, heading)))
            if self.sweep_active.is_set() and self.catch_active.is_set():
                if not located and capture_state not in ("未找到游戏", "抓屏失败") and start >= next_catch_check:
                    next_catch_check = start + 0.6
                    should_grab_full = True
                    if hasattr(capture, "grab_catch_panel"):
                        panel = capture.grab_catch_panel()
                        if isinstance(panel, np.ndarray):
                            should_grab_full = is_bottom_white_panel(panel)
                        elif isinstance(capture, Capture):
                            should_grab_full = False
                    full_frame = capture.grab_client() if should_grab_full else None
                    if full_frame is not None:
                        catch_result = analyze_catch_frame(full_frame)
                        if catch_result.is_catch_screen:
                            catch_screen_active = True
                            shot = full_frame.copy() if catch_result.is_special else None
                            self.events.put(("catch_frame", (catch_result, shot)))
                        elif catch_screen_active:
                            catch_screen_active = False
                            self.events.put(("catch_clear", None))
                    elif catch_screen_active:
                        catch_screen_active = False
                        self.events.put(("catch_clear", None))
                elif located and catch_screen_active:
                    catch_screen_active = False
                    self.events.put(("catch_clear", None))
            elif catch_screen_active:
                catch_screen_active = False
                self.events.put(("catch_clear", None))
            if self.sweep_active.is_set() and located:
                if start >= next_mount_check:
                    next_mount_check = start + 0.25
                    roi_frame, client_size = capture.grab_mount_roi()
                    if roi_frame is not None:
                        mstate = mount_monitor.update(detect_mount_state(roi_frame, client_size))
                        if mstate != last_mount_state:
                            last_mount_state = mstate
                            self.events.put(("mount_state", mstate))
            elif last_mount_state != MountState():
                mount_monitor.reset()
                last_mount_state = MountState()
                self.events.put(("mount_state", last_mount_state))
            period = 1 if capture_state == "未找到游戏" else self.period
            self.stop.wait(max(0, period - (perf_counter()-start)))


def timed_search(matcher, frame, region):
    start = perf_counter()
    fix = matcher.global_search(frame, SCALES, region)
    return fix, (perf_counter()-start)*1000


def replay(folder, matcher, region=None):
    tracker = Tracker(matcher, region)
    paths = sorted(folder.glob("*.png"))
    if not paths:
        raise ValueError(f"目录中没有截图 {folder}")
    for index, path in enumerate(paths):
        now = int(path.stem)/5 if path.stem.isdecimal() else index/5
        frame = read_image(path)
        start = perf_counter()
        fix, state, mode = tracker.step(frame, now)
        tracking_ms = (perf_counter()-start)*1000 if mode else None
        global_ms = None
        if not fix and state != "小地图不可见" and tracker.search_due(now):
            scope = tracker.search_region
            vote, global_ms = timed_search(matcher, frame, scope)
            fix = tracker.finish_search(vote, now, scope)
            if fix:
                state = "已定位"
        yield path, now, fix, state, tracking_ms, global_ms


def selftest(folder):
    maps = {region: MapData(region) for region in build_maps(status=print)}
    matcher = Matcher(maps)
    total = locked = 0
    for path, now, fix, state, _, _ in replay(folder, matcher):
        frame = read_image(path)
        heading = estimate_heading(frame) if state != "小地图不可见" else None
        total += state != "小地图不可见"
        locked += state == "已定位"
        coordinates = (f"{fix.region} {fix.x:.0f},{fix.y:.0f} "
                       f"分数={fix.score:.3f}") if fix else "—"
        angle = "—" if heading is None else f"{heading:.0f}°"
        print(f"{path.name} {state} {coordinates} 朝向={angle}")
    if total:
        print(f"定位 {locked}/{total} ({locked/total:.1%})")


def make_lan(maps_getter):
    from bsm.lan import LanServer
    return LanServer(maps_getter)


def bring_existing_window_to_front():
    """已经开着一个时：把它的窗口调到最前面（用户主动双击启动，属于正常激活）；
    如果窗口所在的显示器已断开（窗口在所有屏幕之外），先挪回主屏幕。"""
    import ctypes
    from ctypes import wintypes as w
    from bsm import capture as cap
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except OSError:
        pass
    hwnd = cap.user.FindWindowW(None, "蓝原更好的地图 · 一网打尽")
    if not hwnd:
        return
    if cap.iconic(hwnd):
        cap.show_window(hwnd, 9)  # SW_RESTORE
    if not cap.monitor_from_window(w.HWND(hwnd), 0):  # MONITOR_DEFAULTTONULL：不在任何显示器上
        cap.set_window_pos(w.HWND(hwnd), None, 80, 80, 0, 0, 0x0001 | 0x0004)  # NOSIZE | NOZORDER
    cap.show_window(hwnd, 5)  # SW_SHOW
    cap.set_foreground(hwnd)


def main():
    parser = argparse.ArgumentParser(description="蓝原更好的地图 · 一网打尽 APbetterMap-KiboOnly")
    parser.add_argument("--selftest", type=Path, metavar="截图目录", help="离线跟踪截图")
    parser.add_argument("--wait-single", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    cv2.setNumThreads(2)
    if args.selftest:
        selftest(args.selftest)
        return
    import ctypes
    # 单实例：已经开着就直接退出（不弹窗、不抢焦点）；管理员重启交接时短等旧实例释放互斥锁
    _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\APbetterMap-KiboOnly.single")
    if ctypes.windll.kernel32.GetLastError() == 183 and args.wait_single:
        for _ in range(35):
            if _mutex:
                ctypes.windll.kernel32.CloseHandle(_mutex)
            sleep(0.15)
            _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\APbetterMap-KiboOnly.single")
            if ctypes.windll.kernel32.GetLastError() != 183:
                break
    if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        bring_existing_window_to_front()
        return
    configure_process()
    startup_error = None
    try:
        with TemporaryFile(dir=ROOT):
            pass
        setup_logging(console=sys.stderr is not None)
    except OSError as error:
        startup_error = map_error_message(f"软件目录或日志目录无法写入（{error}）")
    import tkinter as tk
    from bsm.ui import MapWindow
    settings = load()
    from bsm.hotkey import GlobalHotkey
    hotkey = GlobalHotkey(binding_id=1)
    switch_hotkey = GlobalHotkey(binding_id=2)
    sprint_hotkey = GlobalHotkey(binding_id=3)
    try:
        from bsm.capture import foreground
        previous = foreground()  # 启动前的前台窗口（通常是游戏），稍后还给它
        try:  # 让任务栏显示本软件自己的图标，而不是 Python 的
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("APbetterMap-KiboOnly")
        except (AttributeError, OSError):
            pass
        root = tk.Tk()
        root.withdraw()
        from bsm.mapdata import RESOURCES
        icon = RESOURCES / "assets" / "app.ico"
        if icon.exists():
            root.iconbitmap(default=str(icon))
        worker = LiveWorker(float(settings["hz"]), None)
        worker.prefer = settings.get("last_region")  # 先加载上次所在的区域
        if startup_error:
            worker.events.put(("loading", startup_error))
            worker.status(startup_error)
        Thread(target=worker.run, daemon=True, name="地图定位").start()
        window = MapWindow(root, settings, worker, make_lan, hotkey, switch_hotkey, sprint_hotkey)
        window.show(previous)
        if not hotkey.start(window.overlay.settings["hotkey"]):
            window.overlay_key_notice.set("快捷键被占用")
        for key, binding in (("auto_switch_hotkey", switch_hotkey), ("auto_sprint_hotkey", sprint_hotkey)):
            combo = window.overlay.settings.get(key, "")
            if combo and not binding.start(combo):
                window.overlay_key_notice.set("快捷键被占用")
        root.mainloop()
    except Exception:
        logging.exception("蓝原更好的地图 · 一网打尽启动失败")
    finally:
        hotkey.stop()
        switch_hotkey.stop()
        sprint_hotkey.stop()


if __name__ == "__main__":
    main()

