"""游戏窗口定位与只读抓屏。"""
from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
import logging
import math
from pathlib import PureWindowsPath
import sys

import numpy as np

from .calibrate import (calibrate_minimap, clipped_roi, pad_roi, plausible,
                        prior_circle, prior_distance, roi_bounds, search_size)
from .config import load, save_calibration
from .mount import mount_roi

REFERENCE_ROI = (40, 20, 350, 310)


def scaled_roi(left, top, width, height):
    if width <= 0 or height <= 0:
        return None
    scale = height / 1440
    x1, y1, x2, y2 = (round(v * scale) for v in REFERENCE_ROI)
    if x2 > width or y2 > height or x1 >= x2 or y1 >= y2:
        return None
    return {"left": left+x1, "top": top+y1, "width": x2-x1, "height": y2-y1}


if sys.platform == "win32":
    user = c.WinDLL("user32", use_last_error=True)
    kernel = c.WinDLL("kernel32", use_last_error=True)
    enum_proc = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

    def bind(library, name, result, *args):
        function = getattr(library, name)
        function.restype, function.argtypes = result, args
        return function

    enum_windows = bind(user, "EnumWindows", w.BOOL, enum_proc, w.LPARAM)
    window_pid = bind(user, "GetWindowThreadProcessId", w.DWORD, w.HWND, c.POINTER(w.DWORD))
    window_class = bind(user, "GetClassNameW", c.c_int, w.HWND, w.LPWSTR, c.c_int)
    window_title = bind(user, "GetWindowTextW", c.c_int, w.HWND, w.LPWSTR, c.c_int)
    visible = bind(user, "IsWindowVisible", w.BOOL, w.HWND)
    iconic = bind(user, "IsIconic", w.BOOL, w.HWND)
    client_rect = bind(user, "GetClientRect", w.BOOL, w.HWND, c.POINTER(w.RECT))
    client_to_screen = bind(user, "ClientToScreen", w.BOOL, w.HWND, c.POINTER(w.POINT))
    window_from_point = bind(user, "WindowFromPoint", w.HWND, w.POINT)
    ancestor = bind(user, "GetAncestor", w.HWND, w.HWND, w.UINT)
    foreground = bind(user, "GetForegroundWindow", w.HWND)
    hook_proc = c.WINFUNCTYPE(w.LPARAM, c.c_int, w.WPARAM, w.LPARAM)
    set_hook = bind(user, "SetWindowsHookExW", w.HHOOK, c.c_int, hook_proc, w.HINSTANCE, w.DWORD)
    next_hook = bind(user, "CallNextHookEx", w.LPARAM, w.HHOOK, c.c_int, w.WPARAM, w.LPARAM)
    unhook = bind(user, "UnhookWindowsHookEx", w.BOOL, w.HHOOK)
    thread_id = bind(kernel, "GetCurrentThreadId", w.DWORD)
    show_window = bind(user, "ShowWindow", w.BOOL, w.HWND, c.c_int)
    # 从 Tk 回调里改变 Tk 窗口的显示状态必须用异步版本：同步 ShowWindow 会立即重入 Tk 窗口过程，
    # 在没有 Python 线程状态时触发 PyEval_RestoreThread 致命错误（进程直接退出）。
    show_window_async = bind(user, "ShowWindowAsync", w.BOOL, w.HWND, c.c_int)
    set_foreground = bind(user, "SetForegroundWindow", w.BOOL, w.HWND)
    is_window = bind(user, "IsWindow", w.BOOL, w.HWND)
    _key_state = bind(user, "GetAsyncKeyState", c.c_short, c.c_int)

    def mouse_down():
        return any(_key_state(k) & 0x8000 for k in (1, 2, 0x12))  # 鼠标左右键或 Alt 按住 = 用户在主动切换
    open_process = bind(kernel, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
    close_handle = bind(kernel, "CloseHandle", w.BOOL, w.HANDLE)
    process_image = bind(kernel, "QueryFullProcessImageNameW", w.BOOL, w.HANDLE,
                         w.DWORD, w.LPWSTR, c.POINTER(w.DWORD))
    get_window_long = bind(user, "GetWindowLongW", w.LONG, w.HWND, c.c_int)
    set_window_long = bind(user, "SetWindowLongW", w.LONG, w.HWND, c.c_int, w.LONG)
    set_window_pos = bind(user, "SetWindowPos", w.BOOL, w.HWND, w.HWND, *([c.c_int] * 4), w.UINT)
    set_display_affinity = bind(user, "SetWindowDisplayAffinity", w.BOOL, w.HWND, w.DWORD)
    cursor_pos = bind(user, "GetCursorPos", w.BOOL, c.POINTER(w.POINT))

    class MONITORINFO(c.Structure):
        _fields_ = [
            ("cbSize", w.DWORD),
            ("rcMonitor", w.RECT),
            ("rcWork", w.RECT),
            ("dwFlags", w.DWORD),
        ]

    monitor_from_rect = bind(user, "MonitorFromRect", w.HMONITOR, c.POINTER(w.RECT), w.DWORD)
    monitor_from_window = bind(user, "MonitorFromWindow", w.HMONITOR, w.HWND, w.DWORD)
    get_monitor_info = bind(user, "GetMonitorInfoW", w.BOOL, w.HMONITOR, c.POINTER(MONITORINFO))
    get_window = bind(user, "GetWindow", w.HWND, w.HWND, w.UINT)
    _comctl32 = c.WinDLL("comctl32")
    SUBCLASS_PROC = c.WINFUNCTYPE(w.LPARAM, w.HWND, w.UINT, w.WPARAM, w.LPARAM, c.c_size_t, c.c_size_t)
    set_subclass = bind(_comctl32, "SetWindowSubclass", w.BOOL, w.HWND, SUBCLASS_PROC, c.c_size_t, c.c_size_t)
    remove_subclass = bind(_comctl32, "RemoveWindowSubclass", w.BOOL, w.HWND, SUBCLASS_PROC, c.c_size_t)
    def_subclass = bind(_comctl32, "DefSubclassProc", w.LPARAM, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    dwm_set_window_attribute = bind(c.WinDLL("dwmapi"), "DwmSetWindowAttribute", w.LONG,
                                    w.HWND, w.DWORD, c.c_void_p, w.DWORD)

    def install_subclass(callback, subclass_id, *targets):
        handler = SUBCLASS_PROC(callback)
        installed = [hwnd for hwnd in targets if hwnd and set_subclass(hwnd, handler, subclass_id, 0)]
        return handler, installed


def configure_process():
    if sys.platform != "win32":
        return
    c.WinDLL("shcore").SetProcessDpiAwareness(2)
    current = bind(kernel, "GetCurrentProcess", w.HANDLE)
    set_priority = bind(kernel, "SetPriorityClass", w.BOOL, w.HANDLE, w.DWORD)
    set_priority(current(), 0x4000)


@contextmanager
def suppress_startup_activation():
    @hook_proc
    def prevent_activation(code, wp, lp):
        if code == 5:  # HCBT_ACTIVATE
            return 1
        return next_hook(None, code, wp, lp)

    hook = set_hook(5, prevent_activation, None, thread_id())  # WH_CBT
    if not hook:
        raise c.WinError(c.get_last_error())
    try:
        yield
    finally:
        unhook(hook)


def game_title_fallback(title, class_name, width, height):
    return (title == "AzurPromilia" and class_name in {"UnrealWindow", "UnityWndClass"}
            and width >= 640 and height >= 360)


def find_game():
    candidates = []
    front = foreground()
    checked = {}
    path = c.create_unicode_buffer(32768)
    title = c.create_unicode_buffer(512)
    class_name = c.create_unicode_buffer(256)

    @enum_proc
    def visit(hwnd, _):
        if not visible(hwnd) or iconic(hwnd):
            return True
        pid = w.DWORD()
        window_pid(hwnd, c.byref(pid))
        if pid.value not in checked:
            handle = open_process(0x1000, False, pid.value)
            game = False
            if handle:
                try:
                    size = w.DWORD(len(path))
                    if process_image(handle, 0, path, c.byref(size)):
                        game = PureWindowsPath(path.value).name.casefold() == "azurpromilia.exe"
                finally:
                    close_handle(handle)
            checked[pid.value] = game
        rect = w.RECT()
        if not client_rect(hwnd, c.byref(rect)) or rect.right <= 0 or rect.bottom <= 0:
            return True
        area = rect.right * rect.bottom
        if checked[pid.value]:
            candidates.append((hwnd == front, area, hwnd))
        elif window_title(hwnd, title, len(title)) and title.value == "AzurPromilia":
            if (window_class(hwnd, class_name, len(class_name))
                    and game_title_fallback(title.value, class_name.value, rect.right, rect.bottom)):
                candidates.append((hwnd == front, area, hwnd))
        return True

    enum_windows(visit, 0)
    return max(candidates, default=(False, 0, None))[2]


def window_client(hwnd):
    origin, rect = w.POINT(), w.RECT()
    if (not hwnd or not visible(hwnd) or iconic(hwnd)
            or not client_rect(hwnd, c.byref(rect))
            or not client_to_screen(hwnd, c.byref(origin))):
        return None
    if rect.right > 0 and rect.bottom > 0:
        return origin.x, origin.y, rect.right, rect.bottom


def capture_roi(left, top, width, height, circle):
    if circle is None:
        return scaled_roi(left, top, width, height), (0, 0, 0, 0)
    (x1, y1, x2, y2), padding = clipped_roi(roi_bounds(*circle), width, height)
    return dict(left=left+x1, top=top+y1, width=x2-x1, height=y2-y1), padding


class Capture:
    def __init__(self):
        import mss
        self.screen = mss.mss()
        self.hwnd = None
        self.next_find = 0
        self.next_calibration = 0
        self.last_good = 0
        self.client_key = None
        self.circle = None
        self.check_cache = False
        self.logged_calibration = None
        self._window_snapshot = (None, None, None)
        self.calibration = load()["calibration"]

    def close(self):
        self.screen.close()

    @property
    def window_snapshot(self):
        return self._window_snapshot

    def report(self, state, now):
        if self.client_key is None:
            return
        if state == "已定位" or state.startswith("跟踪中"):
            self.last_good = now
        if state == "已定位" and self.circle is not None:
            _, width, height = self.client_key
            self._save_calibration(f"{width}x{height}")

    def _save_calibration(self, size):
        if self.calibration.get(size) == list(self.circle):
            return
        try:
            save_calibration(size, self.circle)
        except OSError:
            logging.exception("保存小地图校准失败")
        else:
            self.calibration[size] = list(self.circle)

    def _use_circle(self, size, circle, source):
        self.circle = circle
        previous = self.logged_calibration
        if (previous is None or previous[:2] != (size, source)
                or max(abs(a-b) for a, b in zip(previous[2], circle)) > 2):
            logging.info("小地图校准: %s %s -> 中心(%.0f,%.0f) 半径%.0f", size, source, *circle)
            self.logged_calibration = size, source, circle

    def _grab(self, roi):
        return np.asarray(self.screen.grab(roi))[:, :, :3].copy()

    def _foreground_client(self):
        if not self.hwnd or foreground() != self.hwnd:
            return None
        return window_client(self.hwnd)

    def grab_client(self):
        """在游戏窗口处于前台时截取完整客户区画面（供抓捕结算识别）。"""
        client = self._foreground_client()
        if client is None:
            return None
        left, top, width, height = client
        return self._grab(dict(left=left, top=top, width=width, height=height))

    def grab_catch_panel(self):
        """仅截取底部提示面板小区域（约整屏 14% 像素）预检是否可能处于抓捕结算界面。"""
        client = self._foreground_client()
        if client is None:
            return None
        left, top, width, height = client
        if height < 120 or width < 200:
            return None
        x1, x2 = int(width * 0.20), int(width * 0.80)
        y1, y2 = int(height * 0.68), int(height * 0.92)
        if x2 <= x1 or y2 <= y1:
            return None
        return self._grab(dict(left=left + x1, top=top + y1, width=x2 - x1, height=y2 - y1))

    def grab_mount_roi(self):
        """仅截取右下角技能栏区域（供骑乘与冲刺冷却识别，避免整屏拷贝）。"""
        client = self._foreground_client()
        if client is None:
            return None, None
        left, top, width, height = client
        roi = mount_roi(width, height)
        if roi is None:
            return None, None
        rx, ry, rw, rh = roi
        return self._grab(dict(left=left + rx, top=top + ry, width=rw, height=rh)), (width, height)

    def _calibrate(self, left, top, width, height, size):
        sw, sh = search_size(width, height)
        if min(sw, sh) < 20:
            return
        frame = self._grab(dict(left=left, top=top, width=sw, height=sh))
        cached = self.circle if self.check_cache else None
        detection, source = calibrate_minimap(frame, (width, height), cached)
        self.check_cache = False
        if detection is not None:
            self._use_circle(size, detection[:3], source)
            if prior_distance(self.circle, prior_circle(width, height)) <= .05:
                self._save_calibration(size)

    def grab(self, now, calibrating=lambda: None):
        if now >= self.next_find:
            self.hwnd = find_game()
            self.next_find = now + 1
        client = window_client(self.hwnd)
        if client is None:
            self.client_key = None
            self._window_snapshot = (self.hwnd, None, None)
            return None, "未找到游戏"
        left, top, width, height = client
        key = self.hwnd, width, height
        size = f"{width}x{height}"
        if key != self.client_key:
            self.client_key = key
            self.last_good = now
            self.check_cache = False
            self.logged_calibration = None
            cached = self.calibration.get(size)
            self.circle = None
            if (isinstance(cached, list) and len(cached) == 3
                    and all(type(value) in (int, float) and math.isfinite(value) for value in cached)):
                x, y, r = cached
                if plausible(x, y, r, height) and r <= x < width-r and r <= y < height-r:
                    self.circle = tuple(cached)
                    self.check_cache = prior_distance(self.circle, prior_circle(width, height)) > .05
                    if not self.check_cache:
                        self._use_circle(size, self.circle, "cache")
        stale = now-self.last_good > 6
        if (now >= self.next_calibration and (self.circle is None or self.check_cache or stale)
                and foreground() == self.hwnd):
            self.next_calibration = now + 3
            calibrating()
            self._calibrate(*client, size)
        roi, padding = capture_roi(*client, self.circle)
        screen_roi = tuple(roi[k] for k in ("left", "top", "width", "height")) if roi else None
        self._window_snapshot = (self.hwnd, client, screen_roi)
        if roi is None:
            return None, "小地图不可见"
        center = w.POINT(roi["left"] + roi["width"]//2, roi["top"] + roi["height"]//2)
        if ancestor(window_from_point(center), 2) != self.hwnd:
            return None, "小地图不可见"
        return pad_roi(self._grab(roi), padding), None
