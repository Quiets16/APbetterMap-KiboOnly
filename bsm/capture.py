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
from time import monotonic

from .config import load, save_calibration

DPI_AWARENESS_RESULT = None


def __getattr__(name):
    if name == "calibrate_minimap":
        from .calibrate import calibrate_minimap
        globals()["calibrate_minimap"] = calibrate_minimap
        return calibrate_minimap
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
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
    allow_set_foreground = bind(user, "AllowSetForegroundWindow", w.BOOL, w.DWORD)
    find_window = bind(user, "FindWindowW", w.HWND, w.LPCWSTR, w.LPCWSTR)
    post_message = bind(user, "PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    register_window_message = bind(user, "RegisterWindowMessageW", w.UINT, w.LPCWSTR)
    _change_msg_filter_ex = (
        bind(user, "ChangeWindowMessageFilterEx", w.BOOL, w.HWND, w.UINT, w.DWORD, c.c_void_p)
        if hasattr(user, "ChangeWindowMessageFilterEx") else None
    )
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
    get_dpi_for_window = (
        bind(user, "GetDpiForWindow", w.UINT, w.HWND) if hasattr(user, "GetDpiForWindow") else None
    )

    def allow_window_message(hwnd, message):
        if not hwnd or not message or _change_msg_filter_ex is None:
            return False
        try:
            return bool(_change_msg_filter_ex(hwnd, message, 1, None))  # MSGFLT_ALLOW
        except OSError:
            return False

    def install_subclass(callback, subclass_id, *targets):
        handler = SUBCLASS_PROC(callback)
        installed = [hwnd for hwnd in targets if hwnd and set_subclass(hwnd, handler, subclass_id, 0)]
        return handler, installed


def enable_dpi_awareness():
    if sys.platform != "win32":
        return
    global DPI_AWARENESS_RESULT
    if DPI_AWARENESS_RESULT is None:
        try:
            DPI_AWARENESS_RESULT = c.WinDLL("shcore").SetProcessDpiAwareness(2)
        except OSError:
            DPI_AWARENESS_RESULT = -1


def lower_process_priority():
    if sys.platform != "win32":
        return
    current = bind(kernel, "GetCurrentProcess", w.HANDLE)
    set_priority = bind(kernel, "SetPriorityClass", w.BOOL, w.HANDLE, w.DWORD)
    set_priority(current(), 0x4000)


def configure_process():
    if sys.platform != "win32":
        return
    enable_dpi_awareness()
    lower_process_priority()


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
ENGINE_CLASSES = {"UnrealWindow", "UnityWndClass"}
LATIN_TITLE = re.compile(r"azur[\s_-]*promilia")
CHANNEL_EXE = re.compile(r"(?:tap(?:tap)?[\s_-]*azur[\s_-]*promilia|"
                         r"azur[\s_-]*promilia[\s_-]*tap(?:tap)?)")
WEB_BROWSERS = {"chrome", "msedge", "firefox", "opera", "brave", "vivaldi", "arc", "360se", "360chrome",
                "qqbrowser", "sogouexplorer", "2345explorer", "liebao", "maxthon", "quark", "chromium"}
NOT_CLOUD_PAGE = ("哔哩哔哩", "bilibili", "视频", "攻略", "wiki", "百科", "贴吧", "知乎", "抖音",
                  "小红书", "youtube", "直播", "地图工具", "taptap")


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


def game_title_keyword(title):
    title = title.casefold()
    for keyword in ("蓝色星原", "旅谣"):
        if keyword in title:
            return keyword
    if LATIN_TITLE.search(title):
        return "azur promilia"
    return "云·" if "云·" in title else ""


def web_browser(exe_stem):
    return exe_stem.casefold() in WEB_BROWSERS


def cloud_page(title):
    title = title.casefold()
    return (("云" in title or "cloud" in title) and game_title_keyword(title) != ""
            and not any(word in title for word in NOT_CLOUD_PAGE))


def browser_window(class_name):
    name = class_name.casefold()
    return name == "mozillawindowclass" or name.startswith("chrome_widgetwin_")


def eligible_game_window(exe_stem, class_name, title):
    stem, title = exe_stem.casefold(), title.casefold()
    return (not browser_window(class_name)
            and not any(word in stem or word in title for word in NOT_GAME))


def game_title_fallback(title, class_name, width, height):
    low = title.casefold()
    return (class_name in ENGINE_CLASSES and width >= 640 and height >= 360
            and not any(word in low for word in NOT_GAME)
            and (is_game_name(title) or game_title_keyword(low) not in ("", "云·")))


def _matches_local_game(exe_stem, class_name, title, width, height):
    name = exe_stem.casefold()
    if (not eligible_game_window(exe_stem, class_name, title) or "云·" in title
            or "cloud" in name or "stream" in name):
        return False
    return bool(
        is_game_name(exe_stem)
        or CHANNEL_EXE.fullmatch(SHIPPING.sub("", name))
        or (class_name in ENGINE_CLASSES and "promilia" in name)
        or game_title_fallback(title, class_name, width, height)
    )


def window_info(hwnd):
    """查询窗口的 (exe_stem, class_name, title)，无法获取时返回 None。"""
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        if not is_window(hwnd):
            return None
        cls_buf = c.create_unicode_buffer(256)
        cls = cls_buf.value if window_class(hwnd, cls_buf, len(cls_buf)) else ""
        title_buf = c.create_unicode_buffer(512)
        text = title_buf.value.strip() if window_title(hwnd, title_buf, len(title_buf)) else ""
        pid = w.DWORD()
        window_pid(hwnd, c.byref(pid))
        stem = ""
        if pid.value:
            handle = open_process(0x1000, False, pid.value)
            if handle:
                try:
                    path = c.create_unicode_buffer(32768)
                    size = w.DWORD(len(path))
                    if process_image(handle, 0, path, c.byref(size)):
                        exe = PureWindowsPath(path.value)
                        if exe.suffix.casefold() == ".exe":
                            stem = exe.stem
                finally:
                    close_handle(handle)
        if not cls and not stem:
            return None
        return stem, cls, text
    except OSError:
        return None


class GameWindowPreference(dict):
    """用户持久化的目标窗口偏好，附带运行时匹配的句柄。"""
    hwnd = None
    picked_hwnd = None


def preferred_game_window(windows, preferred):
    """从窗口列表 [(hwnd, exe_stem, class_name, title, w, h), ...] 中按偏好选出最佳匹配。"""
    if not preferred:
        return None
    pref_cls = str(preferred.get("class") or "")
    pref_stem = str(preferred.get("exe_stem") or "")
    pref_title = str(preferred.get("title") or "")
    if not pref_cls or not pref_stem:
        return None
    keyword = game_title_keyword(pref_title) if browser_window(pref_cls) else ""
    picked = getattr(preferred, "picked_hwnd", None)

    def rank(window):
        hwnd, _, _, title, width, height = window
        matches = (bool(LATIN_TITLE.search(title.casefold())) if keyword == "azur promilia"
                   else bool(keyword and keyword in title.casefold()))
        exact_pick = hwnd == picked and (matches or title == pref_title)
        return matches, exact_pick, width * height

    matches = (window for window in windows
               if window[1].casefold() == pref_stem.casefold()
               and window[2] == pref_cls)
    return max(matches, key=rank, default=None)


def is_game_window(hwnd):
    """判断给定窗口句柄是否属于游戏本体（启动时仅在游戏前台时抑制抢焦点，避免双击启动被资源管理器盖住）。"""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        if not is_window(hwnd):
            return False
        rect = w.RECT()
        if not client_rect(hwnd, c.byref(rect)) or rect.right < 640 or rect.bottom < 360:
            return False
        info = window_info(hwnd)
        if info is None:
            return False
        stem, cls, text = info
        return _matches_local_game(stem, cls, text, rect.right, rect.bottom)
    except OSError:
        return False


def list_windows(*, include_minimized=False):
    """枚举满足基本尺寸要求的顶层窗口，返回 [(hwnd, exe_stem, class_name, title, w, h), ...]。"""
    if sys.platform != "win32":
        return []
    windows = []
    checked = {}
    own_pid = os.getpid()
    path = c.create_unicode_buffer(32768)
    title = c.create_unicode_buffer(512)
    class_name = c.create_unicode_buffer(256)

    @enum_proc
    def visit(hwnd, _):
        if not visible(hwnd) or (not include_minimized and iconic(hwnd)):
            return True
        rect = w.RECT()
        if not client_rect(hwnd, c.byref(rect)) or rect.right < 640 or rect.bottom < 360:
            return True
        pid = w.DWORD()
        window_pid(hwnd, c.byref(pid))
        if pid.value == own_pid:
            return True
        kind = class_name.value if window_class(hwnd, class_name, len(class_name)) else ""
        caption = title.value if window_title(hwnd, title, len(title)) else ""
        if pid.value not in checked:
            handle = open_process(0x1000, False, pid.value)
            stem = ""
            if handle:
                try:
                    size = w.DWORD(len(path))
                    if process_image(handle, 0, path, c.byref(size)):
                        exe = PureWindowsPath(path.value)
                        if exe.suffix.casefold() == ".exe":
                            stem = exe.stem
                finally:
                    close_handle(handle)
            checked[pid.value] = stem
        windows.append((int(hwnd), checked[pid.value], kind, caption, int(rect.right), int(rect.bottom)))
        return True

    enum_windows(visit, 0)
    return windows


def find_game(preferred=None):
    windows = list_windows()
    selected = preferred_game_window(windows, preferred)
    if isinstance(preferred, GameWindowPreference):
        preferred.hwnd = selected[0] if selected else None
    if selected is not None:
        return selected[0]
    candidates = []
    front = foreground()
    for hwnd, stem, kind, title, width, height in windows:
        if _matches_local_game(stem, kind, title, width, height):
            candidates.append((hwnd == front, width * height, hwnd))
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
        stem = exe_path.stem if (exe_path and exe_path.suffix.casefold() == ".exe") else ""
        is_game = bool(
            _matches_local_game(stem, cls, text, rect.right, rect.bottom)
            or (cloud_page(text) if browser_window(cls) or web_browser(stem) else bool(game_title_keyword(text)))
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
    from .calibrate import clipped_roi, roi_bounds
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
        self.preferred_window = None
        self.cloud = False
        self.viewport = None
        self.next_viewport_check = 0
        self.viewport_misses = 0
        self.hwnd = None
        self.next_find = 0
        self.next_calibration = 0
        self.last_good = 0
        self.client_key = None
        self.circle = None
        self.check_cache = False
        self.logged_calibration = None
        self._manual_cloud_cache = (None, False)
        self._tick_state = None
        self._last_grab_safe_warn = -1e9
        self._window_snapshot = (None, None, None)
        self._manual_cloud_cache = (None, False)
        self._tick_active = False
        self._tick_state = None  # (hwnd, client, is_foreground)
        self.overlay_rect = None
        self.calibration = load()["calibration"]

    def close(self):
        if self.screen is not None:
            try:
                self.screen.close()
            finally:
                self.screen = None

    def _reset_target_state(self):
        self.next_find = 0
        self.next_calibration = 0
        self.next_viewport_check = 0
        self.viewport = None
        self.viewport_misses = 0
        self.client_key = None
        self.circle = None
        self.circle_source = "default"
        self.recovery_index = 0
        self.check_cache = False
        self.logged_calibration = None
        self._manual_cloud_cache = (None, False)
        self._tick_state = None

    def set_manual_hwnd(self, hwnd):
        hwnd = int(hwnd) if hwnd else None
        if hwnd == self.manual_hwnd:
            return
        self.manual_hwnd = hwnd
        self.hwnd = hwnd
        if hwnd is None:
            self.preferred_window = None
            self.cloud = False
        self._reset_target_state()

    def set_preferred_window(self, pref):
        """设置持久化的目标窗口偏好（dict 或 GameWindowPreference；None 表示恢复自动）。"""
        if pref is None:
            if self.preferred_window is None and self.manual_hwnd is None:
                return
            self.preferred_window = None
            self.manual_hwnd = None
            self.hwnd = None
            self.cloud = False
            self._reset_target_state()
            return
        wrapped = pref if isinstance(pref, GameWindowPreference) else GameWindowPreference(pref)
        if isinstance(pref, dict) and "picked_hwnd" in pref:
            wrapped.picked_hwnd = pref.get("picked_hwnd")
            wrapped.pop("picked_hwnd", None)
        self.preferred_window = wrapped
        self.manual_hwnd = None
        self.hwnd = None
        self._reset_target_state()

    def window_dpi(self):
        fn = globals().get("get_dpi_for_window")
        if self.hwnd and sys.platform == "win32" and fn is not None:
            try:
                return fn(self.hwnd) or None
            except OSError:
                return None
        return None

    def begin_tick(self):
        self._tick_active = True
        self._tick_state = None

    def end_tick(self):
        self._tick_active = False
        self._tick_state = None

    @contextmanager
    def frame_tick(self):
        """单帧采集上下文：本帧内复用 _grab_window 已获取的客户区矩形与前台状态，避免重复 Win32 查询。"""
        self.begin_tick()
        try:
            yield
        finally:
            self.end_tick()

    def _current_client_and_fg(self):
        if not self.hwnd:
            return None, False
        if self._tick_active and self._tick_state is not None and self._tick_state[0] == self.hwnd:
            return self._tick_state[1], self._tick_state[2]
        return window_client(self.hwnd), is_window_foreground(self.hwnd)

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
            if self.circle is not None and self.manual_hwnd is None and not self.cloud:
                width, height = self.client_key[1:3]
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
        import numpy as np
        return np.asarray(self.screen.grab(roi))[:, :, :3].copy()

    def _grab_safe(self, roi):
        from mss.exception import ScreenShotError
        if self.screen is None:
            return None
        try:
            return self._grab(roi)
        except ScreenShotError as error:
            now = monotonic()
            if now - getattr(self, "_last_grab_safe_warn", -1e9) >= 30.0:
                self._last_grab_safe_warn = now
                logging.warning("局部辅助区域抓屏失败（已安全忽略）: %s", error)
            return None

    def _foreground_client(self):
        client, fg = self._current_client_and_fg()
        return client if fg else None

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
        client, fg = self._current_client_and_fg()
        if client is None:
            return None, None
        left, top, width, height = client
        from .mount import mount_roi
        roi = mount_roi(width, height)
        if roi is None:
            return None, None
        rx, ry, rw, rh = roi
        if not fg and not self._roi_unobstructed(left + rx, top + ry, rw, rh):
            return None, None
        return self._grab_safe(dict(left=left + rx, top=top + ry, width=rw, height=rh)), (width, height)

    def grab_star_bond_br_roi(self):
        """仅截取右下角星结靶心键小区域（约整屏 4–5% 像素），供星结界面快速预检。"""
        client, fg = self._current_client_and_fg()
        if client is None:
            return None, None
        left, top, width, height = client
        from .star_bond import star_bond_br_roi
        roi = star_bond_br_roi(width, height)
        if roi is None:
            return None, None
        rx, ry, rw, rh = roi
        if not fg and not self._roi_unobstructed(left + rx, top + ry, rw, rh):
            return None, None
        return self._grab_safe(dict(left=left + rx, top=top + ry, width=rw, height=rh)), (width, height)

    def grab_star_bond_left_roi(self):
        """仅截取左侧 1/2/3... 星结卡纵列窄条（约整屏 7–8% 像素），供星结界面二次确认。"""
        client, fg = self._current_client_and_fg()
        if client is None:
            return None, None, None
        left, top, width, height = client
        from .star_bond import star_bond_left_roi
        roi = star_bond_left_roi(width, height)
        if roi is None:
            return None, None, None
        rx, ry, rw, rh = roi
        if not fg and not self._roi_unobstructed(left + rx, top + ry, rw, rh):
            return None, None, None
        return self._grab_safe(dict(left=left + rx, top=top + ry, width=rw, height=rh)), (width, height), (rx, ry)

    def grab_cloud_view(self):
        """在云游戏模式下截取已去除标题栏/黑边后的游戏画面，供手机版 UI 骑乘识别使用。"""
        if not self.cloud or not self.viewport:
            return None
        client, fg = self._current_client_and_fg()
        if client is None:
            return None
        left, top, width, height = client
        vx, vy, vw, vh = self.viewport
        if vx < 0 or vy < 0 or vx + vw > width or vy + vh > height or vw < 500 or vh < 300:
            return None
        if not fg and not self._roi_unobstructed(left + vx, top + vy, vw, vh):
            return None
        return self._grab_safe(dict(left=left + vx, top=top + vy, width=vw, height=vh))

    def occluded(self, left, top, width, height):
        """检查给定屏幕区域是否与当前未隐身的悬浮小窗重叠。"""
        if not self.overlay_rect:
            return False
        from .overlay import intersects_roi
        return intersects_roi(self.overlay_rect, (left, top, width, height), margin=0)

    def _calibrate(self, left, top, width, height, size, *, recover=False, cloud_frame=None):
        if self.cloud:
            frame = (cloud_frame if cloud_frame is not None
                     else self._grab(dict(left=left, top=top, width=width, height=height)))
            from .calibrate import calibrate_cloud_minimap
            detection, source, self.viewport = calibrate_cloud_minimap(frame)
            if detection is not None:
                self._use_circle(size, detection[:3], source)
            if self.client_key is not None:
                self.client_key = (*self.client_key[:6], self.viewport)
            return
        # Give each crop a search window before switching to the next recovery mode.
        mode = self.recovery_index % 3
        if recover:
            self.recovery_index += 1
            if mode == 1:
                self.circle = None
                self.circle_source = "default"
                self.check_cache = False
                return
        from .calibrate import prior_circle, roi_bounds, search_size
        sw, sh = search_size(width, height)
        clipped_search = self.occluded(left, top, sw, sh)
        search_areas = [(sw, sh)]
        if clipped_search:
            # 保留客户区左上角原点，避开邻近悬浮小窗尝试左侧/上方未遮挡子区域继续校准。
            ox, oy, _, _ = self.overlay_rect
            clear_width = max(0, ox - left)
            clear_height = max(0, oy - top)
            _, _, expected_right, expected_bottom = roi_bounds(
                *(self.circle or prior_circle(width, height))
            )
            search_areas = sorted(
                [(clear_width, sh), (sw, clear_height)],
                key=lambda area: (area[0] >= expected_right and area[1] >= expected_bottom,
                                  area[0] * area[1]),
                reverse=True,
            )
        cached = self.circle if self.check_cache and not recover else None
        cal_fn = globals().get("calibrate_minimap")
        if cal_fn is None:
            from .calibrate import calibrate_minimap as cal_fn
            globals()["calibrate_minimap"] = cal_fn
        for area_w, area_h in search_areas:
            if min(area_w, area_h) < 20:
                continue
            frame = self._grab(dict(left=left, top=top, width=area_w, height=area_h))
            detection, source = cal_fn(frame, (width, height), cached,
                                       prefer_hough=recover and mode == 0)
            if detection is None:
                continue
            if clipped_search:
                _, _, right, bottom = roi_bounds(*detection[:3])
                if right > area_w or bottom > area_h:
                    continue
            self.check_cache = False
            self._use_circle(size, detection[:3], source)
            return
        if not clipped_search and min(sw, sh) >= 20:
            self.check_cache = False

    def grab(self, now, calibrating=lambda: None, *, defer_recovery=False):
        from mss.exception import ScreenShotError
        if now < self.retry_screen_at:
            return None, "抓屏失败"
        try:
            if self.screen is None:
                self.screen = self.screen_factory()
            result = self._grab_window(now, calibrating, defer_recovery)
        except ScreenShotError as error:
            try:
                self.close()
            except ScreenShotError:
                logging.debug("关闭抓屏失败", exc_info=True)
            if self.screen_backoff <= 0.51:
                logging.warning("抓屏异常，将按退避 %.1fs 重建抓屏实例: %s", self.screen_backoff, error)
            self.retry_screen_at = now + self.screen_backoff
            self.screen_backoff = min(8, 2 * self.screen_backoff)
            self.next_find = self.next_calibration = now
            self._window_snapshot = (self.hwnd, None, None)
            self.is_foreground = False
            return None, "抓屏失败"
        self.screen_backoff = .5
        return result

    def _detect_cloud(self, preference):
        if isinstance(preference, GameWindowPreference) and self.hwnd and preference.hwnd == self.hwnd:
            cls = str(preference.get("class") or "")
            return bool(cls and cls not in ENGINE_CLASSES)
        if self.manual_hwnd is not None and self.hwnd == self.manual_hwnd:
            cached_hwnd, cached_val = self._manual_cloud_cache
            if cached_hwnd == self.hwnd:
                return cached_val
            info = window_info(self.hwnd)
            result = bool(info is not None and info[1] and info[1] not in ENGINE_CLASSES)
            if info is not None and info[1]:
                self._manual_cloud_cache = (self.hwnd, result)
            return result
        return False

    def _grab_window(self, now, calibrating, defer_recovery):
        preference = self.preferred_window
        if self.manual_hwnd is not None:
            if not is_window(self.manual_hwnd):
                self.hwnd = None
                self.is_foreground = False
                self.cloud = False
                self.client_key = None
                self._window_snapshot = (None, None, None)
                self._tick_state = None
                return None, "已选窗口已关闭"
            self.hwnd = self.manual_hwnd
        elif now >= self.next_find:
            self.hwnd = find_game(preference) if preference is not None else find_game()
            self.next_find = now + 1
        cloud = self._detect_cloud(preference)
        self.is_foreground = is_window_foreground(self.hwnd)
        client = window_client(self.hwnd)
        if self._tick_active:
            self._tick_state = (self.hwnd, client, self.is_foreground)
        if client is None:
            self.client_key = None
            self._window_snapshot = (self.hwnd, None, None)
            return None, ("目标窗口不可见" if self.manual_hwnd is not None else "未找到游戏")
        left, top, width, height = client
        monitor = None
        if sys.platform == "win32" and hasattr(globals().get("monitor_from_window", None), "__call__"):
            try:
                monitor = monitor_from_window(self.hwnd, 2)
            except (OSError, c.ArgumentError, TypeError):
                monitor = None
        key = self.hwnd, width, height, monitor, self.window_dpi(), cloud
        size = f"{width}x{height}"
        if self.client_key is None or key != self.client_key[:6]:
            old_key = self.client_key
            self.cloud = cloud
            self.viewport = None
            self.next_viewport_check = now
            self.viewport_misses = 0
            self.client_key = (*key, None)
            self.last_good = now
            self.check_cache = False
            self.logged_calibration = None
            info = window_info(self.hwnd)
            exe_stem = info[0] if info and info[0] else "-"
            win_cls = info[1] if info and info[1] else "-"
            logging.info(
                "目标窗口已切换: exe=%s class=%s size=%s dpi=%s cloud=%s manual=%s",
                exe_stem, win_cls, size, key[4], bool(cloud),
                bool(self.manual_hwnd is not None or preference is not None),
            )
            same_geometry = old_key is None or old_key[3:5] == key[3:5]
            cached = (self.calibration.get(size)
                      if self.manual_hwnd is None and not cloud and same_geometry else None)
            self.circle = None
            self.circle_source = "default"
            self.recovery_index = 0
            self.next_calibration = now
            if (isinstance(cached, list) and len(cached) == 3
                    and all(type(value) in (int, float) and math.isfinite(value) for value in cached)):
                from .calibrate import plausible, prior_circle, prior_distance
                x, y, r = cached
                if plausible(x, y, r, height) and r <= x < width-r and r <= y < height-r:
                    self.circle = tuple(cached)
                    self.circle_source = "cache"
                    self.check_cache = prior_distance(self.circle, prior_circle(width, height)) > .05
                    if not self.check_cache:
                        self._use_circle(size, self.circle, "cache")
        cloud_frame = None
        if cloud and self.circle is not None and self.is_foreground and now >= self.next_viewport_check:
            self.next_viewport_check = now + 2.0
            cloud_frame = self._grab(dict(left=left, top=top, width=width, height=height))
            from .calibrate import game_viewport
            viewport = game_viewport(cloud_frame)
            self.viewport_misses = self.viewport_misses + 1 if viewport is None else 0
            changed = (self.viewport is not None and self.viewport_misses >= 2 if viewport is None
                       else self.viewport is None or any(abs(a - b) > 8 for a, b in zip(viewport, self.viewport)))
            if changed:
                self.viewport = viewport
                self.client_key = (*key, viewport)
                self.circle = None
                self.circle_source = "default"
                self.next_calibration = self.last_good = now
        recover = now - self.last_good >= 10
        recovery_due = max(self.next_calibration, self.last_good + 10)
        if recover:
            calibrate = not defer_recovery or self.recovery_index > 0 or now >= recovery_due + 4
        else:
            calibrate = self.circle is None or self.check_cache
        if now >= self.next_calibration and calibrate and self.is_foreground:
            self.next_calibration = now + (5 if recover else 3)
            calibrating()
            if cloud_frame is None:
                self._calibrate(*client, size, recover=recover)
            else:
                self._calibrate(*client, size, recover=recover, cloud_frame=cloud_frame)
        if cloud and self.circle is None:
            self._window_snapshot = (self.hwnd, client, None)
            return None, "小地图不可见"
        roi, padding = capture_roi(*client, self.circle)
        screen_roi = tuple(roi[k] for k in ("left", "top", "width", "height")) if roi else None
        self._window_snapshot = (self.hwnd, client, screen_roi)
        if roi is None:
            return None, "小地图不可见"
        from .calibrate import pad_roi
        if not roi["width"] or not roi["height"]:
            import numpy as np
            return pad_roi(np.zeros((0, 0, 3), dtype=np.uint8), padding), None
        center = w.POINT(roi["left"] + roi["width"]//2, roi["top"] + roi["height"]//2)
        if ancestor(window_from_point(center), 2) != self.hwnd:
            return None, "小地图不可见"
        frame = self._grab(roi)
        return pad_roi(frame, padding), None
