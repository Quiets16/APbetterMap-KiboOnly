"""游戏窗口定位与只读抓屏。"""
from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
import logging
import math
import os
from pathlib import PureWindowsPath
import re
import sys

import numpy as np

from .calibrate import (calibrate_minimap, clipped_roi, pad_roi, plausible,
                        prior_circle, prior_distance, roi_bounds, search_size)
from .config import load, save_calibration
from .mount import mount_roi

DPI_AWARENESS_RESULT = None
REFERENCE_ROI = (40, 20, 350, 310)
SHELL_CLASSES = frozenset({
    "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
    "Windows.UI.Core.CoreWindow",
})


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
    global DPI_AWARENESS_RESULT
    DPI_AWARENESS_RESULT = c.WinDLL("shcore").SetProcessDpiAwareness(2)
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


# 国服窗口/进程叫 AzurPromilia；日服等其他服在后面带区服后缀（玩家反馈日服是 …JP）。
# 后缀只认 2~6 个字母，排除启动器、安装、更新程序。
GAME_NAME = re.compile(r"azur[\s_-]*promilia[\s_-]*(.*)")
SHIPPING = re.compile(r"[\s_-]+(?:win64(?:[\s_-]+shipping)?|shipping)$")
SERVER = re.compile(r"[a-z]{2,6}[0-9]{0,2}")
NOT_GAME = {"setup", "update", "patch", "launch", "launcher", "helper", "config",
            "repair", "crash", "report", "uninst", "demo", "editor", "test", "updater"}


def is_game_name(name):
    match = GAME_NAME.fullmatch(SHIPPING.sub("", name.strip().casefold()))
    if not match:
        return False
    suffix = match[1]
    if not suffix:
        return True
    brackets = {"(": ")", "（": "）", "[": "]", "［": "］"}
    if suffix[0] in brackets and suffix[-1] == brackets[suffix[0]]:
        suffix = suffix[1:-1].strip()
    return bool(SERVER.fullmatch(suffix)) and suffix.rstrip("0123456789") not in NOT_GAME


def game_title_fallback(title, class_name, width, height):
    return (is_game_name(title) and class_name in {"UnrealWindow", "UnityWndClass"}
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
                        exe = PureWindowsPath(path.value)
                        game = exe.suffix.casefold() == ".exe" and is_game_name(exe.stem)
                finally:
                    close_handle(handle)
            checked[pid.value] = game
        rect = w.RECT()
        if not client_rect(hwnd, c.byref(rect)) or rect.right < 640 or rect.bottom < 360:
            return True
        area = rect.right * rect.bottom
        if checked[pid.value]:
            candidates.append((hwnd == front, area, hwnd))
        elif window_title(hwnd, title, len(title)) and is_game_name(title.value):
            if (window_class(hwnd, class_name, len(class_name))
                    and game_title_fallback(title.value, class_name.value, rect.right, rect.bottom)):
                candidates.append((hwnd == front, area, hwnd))
        return True

    enum_windows(visit, 0)
    return max(candidates, default=(False, 0, None))[2]


def list_candidate_windows(exclude_pid=None):
    """枚举当前可选的顶层窗口（用于云玩/浏览器/串流手动选定目标窗口）。"""
    if sys.platform != "win32":
        return []
    if exclude_pid is None:
        exclude_pid = os.getpid()
    results = []
    exe_by_pid = {}
    path = c.create_unicode_buffer(32768)
    title = c.create_unicode_buffer(512)
    class_name = c.create_unicode_buffer(256)

    @enum_proc
    def visit(hwnd, _):
        if not visible(hwnd) or iconic(hwnd):
            return True
        pid = w.DWORD()
        window_pid(hwnd, c.byref(pid))
        if pid.value == exclude_pid:
            return True
        if not window_title(hwnd, title, len(title)):
            return True
        text = title.value.strip()
        if not text:
            return True
        cls = class_name.value if window_class(hwnd, class_name, len(class_name)) else ""
        if cls in SHELL_CLASSES:
            return True
        rect = w.RECT()
        if not client_rect(hwnd, c.byref(rect)) or rect.right < 640 or rect.bottom < 360:
            return True
        if pid.value not in exe_by_pid:
            exe_name = ""
            handle = open_process(0x1000, False, pid.value)
            if handle:
                try:
                    size = w.DWORD(len(path))
                    if process_image(handle, 0, path, c.byref(size)):
                        exe_name = PureWindowsPath(path.value).name
                finally:
                    close_handle(handle)
            exe_by_pid[pid.value] = exe_name
        exe_name = exe_by_pid[pid.value]
        exe_path = PureWindowsPath(exe_name) if exe_name else None
        is_game = bool(
            (exe_path and exe_path.suffix.casefold() == ".exe" and is_game_name(exe_path.stem))
            or game_title_fallback(text, cls, rect.right, rect.bottom)
        )
        results.append((not is_game, -(rect.right * rect.bottom), text.casefold(),
                        (int(hwnd), text, exe_name, int(rect.right), int(rect.bottom))))
        return True

    enum_windows(visit, 0)
    results.sort(key=lambda item: item[:3])
    return [item[3] for item in results]


def window_client(hwnd):
    origin, rect = w.POINT(), w.RECT()
    if (not hwnd or not visible(hwnd) or iconic(hwnd)
            or not client_rect(hwnd, c.byref(rect))
            or not client_to_screen(hwnd, c.byref(origin))):
        return None
    if rect.right > 0 and rect.bottom > 0:
        return origin.x, origin.y, rect.right, rect.bottom


def is_window_foreground(target_hwnd):
    """判断目标游戏窗口（或其所属附属窗口）当前是否位于前台。"""
    if not target_hwnd:
        return False
    fg_fn = globals().get("foreground")
    if fg_fn is None:
        return False
    fg = fg_fn()
    if not fg:
        return False
    if fg == target_hwnd:
        return True
    gw_fn = globals().get("get_window")
    if gw_fn is not None:
        owner = gw_fn(fg, 4)  # GW_OWNER
        if owner == target_hwnd:
            return True
    return False


def capture_roi(left, top, width, height, circle):
    if circle is None:
        return scaled_roi(left, top, width, height), (0, 0, 0, 0)
    (x1, y1, x2, y2), padding = clipped_roi(roi_bounds(*circle), width, height)
    return dict(left=left+x1, top=top+y1, width=x2-x1, height=y2-y1), padding


def stable_circle(previous, current):
    if previous is not None and current is not None:
        if max(math.dist(previous[:2], current[:2]), abs(previous[2]-current[2])) <= 1.5:
            return previous
    return current


class Capture:
    def __init__(self):
        import mss
        self.screen_factory = mss.mss
        self.screen = None
        self.retry_screen_at = 0
        self.screen_backoff = .5
        self.recovery_index = 0
        self.circle_source = "default"
        self.is_foreground = False
        self.manual_hwnd = None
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
        if self.screen is not None:
            try:
                self.screen.close()
            finally:
                self.screen = None

    def set_manual_hwnd(self, hwnd):
        hwnd = int(hwnd) if hwnd else None
        if hwnd == self.manual_hwnd:
            return
        self.manual_hwnd = hwnd
        self.hwnd = hwnd
        self.next_find = 0
        self.next_calibration = 0
        self.client_key = None
        self.circle = None
        self.circle_source = "default"
        self.recovery_index = 0
        self.check_cache = False
        self.logged_calibration = None

    @property
    def window_snapshot(self):
        return self._window_snapshot

    def report(self, state, now):
        if self.client_key is None:
            return
        if state == "已定位" or state.startswith("跟踪中"):
            self.last_good = now
        if state == "已定位":
            self.recovery_index = 0
            if self.circle is not None and self.manual_hwnd is None:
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
        circle = stable_circle(self.circle, circle)
        if circle is not self.circle or self.circle_source == "default":
            self.circle_source = source
        self.circle = circle
        previous = self.logged_calibration
        if (previous is None or previous[:2] != (size, source)
                or max(abs(a-b) for a, b in zip(previous[2], circle)) > 2):
            logging.info("小地图校准: %s %s -> 中心(%.0f,%.0f) 半径%.0f", size, source, *circle)
            self.logged_calibration = size, source, circle

    def _grab(self, roi):
        return np.asarray(self.screen.grab(roi))[:, :, :3].copy()

    def _grab_safe(self, roi):
        from mss.exception import ScreenShotError
        if self.screen is None:
            return None
        try:
            return self._grab(roi)
        except ScreenShotError:
            return None

    def _foreground_client(self):
        if not self.hwnd or not is_window_foreground(self.hwnd):
            return None
        return window_client(self.hwnd)

    def _roi_unobstructed(self, left, top, width, height):
        """在游戏非前台时检查右下角技能栏采样点是否未被其他窗口遮挡。"""
        wfp = globals().get("window_from_point")
        anc = globals().get("ancestor")
        if not self.hwnd or wfp is None or anc is None or width <= 0 or height <= 0:
            return False
        for fx, fy in ((0.30, 0.45), (0.60, 0.45), (0.85, 0.55)):
            pt = w.POINT(left + int(width * fx), top + int(height * fy))
            hit = wfp(pt)
            if not hit or anc(hit, 2) != self.hwnd:
                return False
        return True

    def grab_client(self):
        """在游戏窗口处于前台时截取完整客户区画面（供抓捕结算识别）。"""
        client = self._foreground_client()
        if client is None:
            return None
        left, top, width, height = client
        return self._grab_safe(dict(left=left, top=top, width=width, height=height))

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
        return self._grab_safe(dict(left=left + x1, top=top + y1, width=x2 - x1, height=y2 - y1))

    def grab_mount_roi(self):
        """仅截取右下角技能栏区域（前台或右下角未被遮挡时均可用，避免整屏拷贝）。"""
        if not self.hwnd:
            return None, None
        client = window_client(self.hwnd)
        if client is None:
            return None, None
        left, top, width, height = client
        roi = mount_roi(width, height)
        if roi is None:
            return None, None
        rx, ry, rw, rh = roi
        if not is_window_foreground(self.hwnd) and not self._roi_unobstructed(left + rx, top + ry, rw, rh):
            return None, None
        return self._grab_safe(dict(left=left + rx, top=top + ry, width=rw, height=rh)), (width, height)

    def _calibrate(self, left, top, width, height, size, *, recover=False):
        # Give each crop a search window before switching to the next recovery mode.
        mode = self.recovery_index % 3
        if recover:
            self.recovery_index += 1
            if mode == 1:
                self.circle = None
                self.circle_source = "default"
                self.check_cache = False
                return
        sw, sh = search_size(width, height)
        if min(sw, sh) < 20:
            return
        frame = self._grab(dict(left=left, top=top, width=sw, height=sh))
        cached = self.circle if self.check_cache and not recover else None
        detection, source = calibrate_minimap(frame, (width, height), cached,
                                              prefer_hough=recover and mode == 0)
        self.check_cache = False
        if detection is not None:
            self._use_circle(size, detection[:3], source)

    def grab(self, now, calibrating=lambda: None, *, defer_recovery=False):
        from mss.exception import ScreenShotError
        if now < self.retry_screen_at:
            return None, "抓屏失败"
        try:
            if self.screen is None:
                self.screen = self.screen_factory()
            result = self._grab_window(now, calibrating, defer_recovery)
        except ScreenShotError:
            try:
                self.close()
            except ScreenShotError:
                logging.debug("关闭抓屏失败", exc_info=True)
            self.retry_screen_at = now + self.screen_backoff
            self.screen_backoff = min(8, 2 * self.screen_backoff)
            self.next_find = self.next_calibration = now
            self._window_snapshot = (self.hwnd, None, None)
            self.is_foreground = False
            return None, "抓屏失败"
        self.screen_backoff = .5
        return result

    def _grab_window(self, now, calibrating, defer_recovery):
        if self.manual_hwnd is not None:
            if not is_window(self.manual_hwnd):
                self.hwnd = None
                self.is_foreground = False
                self.client_key = None
                self._window_snapshot = (None, None, None)
                return None, "已选窗口已关闭"
            self.hwnd = self.manual_hwnd
        elif now >= self.next_find:
            self.hwnd = find_game()
            self.next_find = now + 1
        self.is_foreground = is_window_foreground(self.hwnd)
        client = window_client(self.hwnd)
        if client is None:
            self.client_key = None
            self._window_snapshot = (self.hwnd, None, None)
            return None, ("目标窗口不可见" if self.manual_hwnd is not None else "未找到游戏")
        left, top, width, height = client
        key = self.hwnd, width, height
        size = f"{width}x{height}"
        if key != self.client_key:
            self.client_key = key
            self.last_good = now
            self.check_cache = False
            self.logged_calibration = None
            cached = self.calibration.get(size) if self.manual_hwnd is None else None
            self.circle = None
            self.circle_source = "default"
            self.recovery_index = 0
            self.next_calibration = now
            if (isinstance(cached, list) and len(cached) == 3
                    and all(type(value) in (int, float) and math.isfinite(value) for value in cached)):
                x, y, r = cached
                if plausible(x, y, r, height) and r <= x < width-r and r <= y < height-r:
                    self.circle = tuple(cached)
                    self.circle_source = "cache"
                    self.check_cache = prior_distance(self.circle, prior_circle(width, height)) > .05
                    if not self.check_cache:
                        self._use_circle(size, self.circle, "cache")
        recover = now - self.last_good >= 10
        recovery_due = max(self.next_calibration, self.last_good + 10)
        if recover:
            calibrate = not defer_recovery or self.recovery_index > 0 or now >= recovery_due + 4
        else:
            calibrate = self.circle is None or self.check_cache
        if now >= self.next_calibration and calibrate and self.is_foreground:
            self.next_calibration = now + (5 if recover else 3)
            calibrating()
            self._calibrate(*client, size, recover=recover)
        roi, padding = capture_roi(*client, self.circle)
        screen_roi = tuple(roi[k] for k in ("left", "top", "width", "height")) if roi else None
        self._window_snapshot = (self.hwnd, client, screen_roi)
        if roi is None:
            return None, "小地图不可见"
        if not roi["width"] or not roi["height"]:
            return pad_roi(np.zeros((0, 0, 3), dtype=np.uint8), padding), None
        center = w.POINT(roi["left"] + roi["width"]//2, roi["top"] + roi["height"]//2)
        if ancestor(window_from_point(center), 2) != self.hwnd:
            return None, "小地图不可见"
        return pad_roi(self._grab(roi), padding), None
