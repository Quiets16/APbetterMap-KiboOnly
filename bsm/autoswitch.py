"""扫图自动按 1/2/3 切换角色、骑乘自动冲刺与手动切人边沿检测（仅游戏前台且骑乘时触发）。"""
import ctypes as c
from ctypes import wintypes as w
import logging
from pathlib import Path
import subprocess
import sys
from threading import Lock, Thread
from time import perf_counter, sleep

from . import capture

KEY_SCANCODES = {
    "1": 0x02, "2": 0x03, "3": 0x04, "4": 0x05,
    "shift": 0x2A, "m": 0x32, "esc": 0x01,
}
KEY_VK = {"1": 0x31, "2": 0x32, "3": 0x33, "4": 0x34}

# 自动切人始终拦截 Alt / Win（防呼出鼠标/切窗或 Win+1/2/3 切任务栏）。
SWITCH_BLOCK_MODIFIERS = (0x12, 0x5B, 0x5C)  # Alt, LWin, RWin
# 可配置的「按住暂停自动切人」按键映射（默认空格/Ctrl，支持在 user.json 白名单自定义）。
HOLD_KEY_VK = {"space": 0x20, "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "tab": 0x09}
DEFAULT_HOLD_KEYS = ("space", "ctrl")
DEFAULT_HOLD_RESUME_DELAY = 0.35
# 自动冲刺在已按住 Shift 或 Alt / Win 时暂停（按住 Space 上升或 Ctrl 下降时不阻断）。
SPRINT_BLOCK_MODIFIERS = (0x10, 0x12, 0x5B, 0x5C)  # Shift, Alt, LWin, RWin
# 坐骑上下马按键 T（按下上升沿即刻解除骑乘状态，不等待读屏；排除 Ctrl/Alt/Win 组合键）。
DISMOUNT_KEY_VK = 0x54  # 'T'
DISMOUNT_IGNORE_MODIFIERS = (0x11, 0x12, 0x5B, 0x5C)  # Ctrl, Alt, LWin, RWin

KEY_HOLD_SECONDS = 0.055
SELF_PRESS_GUARD_SECONDS = 0.25

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000
WHEEL_DELTA = 120
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
ULONG_PTR = c.c_uint64 if c.sizeof(c.c_void_p) == 8 else c.c_uint32


class MOUSEINPUT(c.Structure):
    _fields_ = [
        ("dx", w.LONG),
        ("dy", w.LONG),
        ("mouseData", w.DWORD),
        ("dwFlags", w.DWORD),
        ("time", w.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(c.Structure):
    _fields_ = [
        ("wVk", w.WORD),
        ("wScan", w.WORD),
        ("dwFlags", w.DWORD),
        ("time", w.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(c.Structure):
    _fields_ = [
        ("uMsg", w.DWORD),
        ("wParamL", w.WORD),
        ("wParamH", w.WORD),
    ]


class _INPUT_UNION(c.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(c.Structure):
    _anonymous_ = ("_u",)
    _fields_ = [
        ("type", w.DWORD),
        ("_u", _INPUT_UNION),
    ]


_SEND_LOCK = Lock()
_ADMIN_ERR_LOGGED = set()
if sys.platform == "win32":
    _send_input = capture.bind(capture.user, "SendInput", w.UINT, w.UINT, c.POINTER(INPUT), c.c_int)
    _get_system_metrics = capture.bind(capture.user, "GetSystemMetrics", c.c_int, c.c_int)
    _advapi = c.WinDLL("advapi32", use_last_error=True)
    _open_process_token = capture.bind(_advapi, "OpenProcessToken", w.BOOL, w.HANDLE, w.DWORD, c.POINTER(w.HANDLE))
    _get_token_info = capture.bind(_advapi, "GetTokenInformation", w.BOOL, w.HANDLE, c.c_int, c.c_void_p,
                                   w.DWORD, c.POINTER(w.DWORD))
    _current_process = capture.bind(capture.kernel, "GetCurrentProcess", w.HANDLE)
else:
    _send_input = None
    _get_system_metrics = None


def virtual_screen_bounds():
    """返回多屏虚拟桌面边界 (vx, vy, vw, vh)，用于高 DPI 与负坐标副屏的绝对鼠标定位。"""
    if _get_system_metrics is None:
        return 0, 0, 1920, 1080
    vx = int(_get_system_metrics(SM_XVIRTUALSCREEN))
    vy = int(_get_system_metrics(SM_YVIRTUALSCREEN))
    vw = max(1, int(_get_system_metrics(SM_CXVIRTUALSCREEN)))
    vh = max(1, int(_get_system_metrics(SM_CYVIRTUALSCREEN)))
    return vx, vy, vw, vh


def to_virtual_absolute(x, y, bounds=None):
    """将虚拟桌面物理像素坐标映射为 SendInput VIRTUALDESK 所需的 [0, 65535] 绝对坐标。"""
    vx, vy, vw, vh = virtual_screen_bounds() if bounds is None else bounds
    den_x = max(1, int(vw) - 1)
    den_y = max(1, int(vh) - 1)
    nx = int(round((float(x) - vx) * 65535.0 / den_x))
    ny = int(round((float(y) - vy) * 65535.0 / den_y))
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def get_cursor_screen():
    """读取当前鼠标物理屏幕坐标 (x, y)，失败返回 None。"""
    if sys.platform != "win32" or not hasattr(capture, "cursor_pos"):
        return None
    pt = w.POINT()
    if capture.cursor_pos(c.byref(pt)):
        return int(pt.x), int(pt.y)
    return None


def _send_mouse_event(flags, dx=0, dy=0, mouse_data=0):
    if _send_input is None:
        return False
    event = INPUT(type=INPUT_MOUSE)
    event.mi = MOUSEINPUT(
        dx=int(dx),
        dy=int(dy),
        mouseData=int(mouse_data) & 0xFFFFFFFF,
        dwFlags=int(flags),
        time=0,
        dwExtraInfo=0,
    )
    return _send_input(1, c.byref(event), c.sizeof(INPUT)) == 1


def move_mouse_screen(x, y, bounds=None):
    """将光标移动至虚拟桌面指定物理坐标 (x, y)。"""
    nx, ny = to_virtual_absolute(x, y, bounds=bounds)
    with _SEND_LOCK:
        return _send_mouse_event(
            MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
            dx=nx, dy=ny,
        )


def click_mouse_screen(x, y, *, hold_seconds=0.045, pre_delay=0.035, bounds=None):
    """移动光标并执行一次左键单击。"""
    if not move_mouse_screen(x, y, bounds=bounds):
        return False
    if pre_delay > 0:
        sleep(pre_delay)
    with _SEND_LOCK:
        ok1 = _send_mouse_event(MOUSEEVENTF_LEFTDOWN)
    if not ok1:
        return False
    try:
        sleep(max(0.02, float(hold_seconds)))
    finally:
        with _SEND_LOCK:
            ok2 = _send_mouse_event(MOUSEEVENTF_LEFTUP)
    return bool(ok1 and ok2)


def drag_mouse_screen(x1, y1, x2, y2, *, steps=10, duration=0.22,
                      hold_before=0.035, hold_after=0.045, abort_check=None, bounds=None):
    """按缓出曲线执行一次左键拖拽并在松手前短暂停顿消除地图惯性；任意中止均确保释放左键。"""
    vbounds = virtual_screen_bounds() if bounds is None else bounds
    if not move_mouse_screen(x1, y1, bounds=vbounds):
        return False
    if hold_before > 0:
        sleep(hold_before)
    if abort_check is not None and abort_check():
        return False
    with _SEND_LOCK:
        ok_down = _send_mouse_event(MOUSEEVENTF_LEFTDOWN)
    if not ok_down:
        return False
    aborted = False
    try:
        n_steps = max(2, int(steps))
        step_dt = max(0.008, float(duration) / n_steps)
        sleep(0.025)
        for i in range(1, n_steps + 1):
            if abort_check is not None and abort_check():
                aborted = True
                return False
            t = i / float(n_steps)
            eased = 1.0 - (1.0 - t) * (1.0 - t)
            cx = x1 + (x2 - x1) * eased
            cy = y1 + (y2 - y1) * eased
            if not move_mouse_screen(cx, cy, bounds=vbounds):
                return False
            sleep(step_dt)
        if hold_after > 0:
            sleep(hold_after)
    finally:
        with _SEND_LOCK:
            ok_up = _send_mouse_event(MOUSEEVENTF_LEFTUP)
    return (not aborted) and bool(ok_up)


def scroll_mouse_screen(x, y, notches, *, step_delay=0.028, abort_check=None, bounds=None):
    """将光标定位至 (x, y) 并分段发送滚轮刻度（正数放大/向上，负数缩小/向下）。"""
    count = int(round(notches))
    if count == 0:
        return True
    if not move_mouse_screen(x, y, bounds=bounds):
        return False
    sleep(0.025)
    direction = 1 if count > 0 else -1
    for _ in range(abs(count)):
        if abort_check is not None and abort_check():
            return False
        with _SEND_LOCK:
            ok = _send_mouse_event(MOUSEEVENTF_WHEEL, mouse_data=direction * WHEEL_DELTA)
        if not ok:
            return False
        if step_delay > 0:
            sleep(step_delay)
    return True


def _send_scancode_event(scan_code, flags):
    if _send_input is None:
        return False
    event = INPUT(type=INPUT_KEYBOARD)
    event.ki = KEYBDINPUT(wVk=0, wScan=scan_code, dwFlags=flags, time=0, dwExtraInfo=0)
    return _send_input(1, c.byref(event), c.sizeof(INPUT)) == 1


def send_key_scancode(key, async_up=True, on_error=None, hold_seconds=KEY_HOLD_SECONDS):
    """通过 Win32 SendInput 发送硬件扫描码按键。"""
    scan = KEY_SCANCODES.get(str(key))
    if scan is None or _send_input is None:
        return False
    hold = max(0.02, float(hold_seconds))

    def _emit():
        with _SEND_LOCK:
            ok1 = _send_scancode_event(scan, KEYEVENTF_SCANCODE)
            err1 = c.get_last_error() if not ok1 else 0
            sleep(hold)
            ok2 = _send_scancode_event(scan, KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP)
            err2 = c.get_last_error() if not ok2 else 0
        if not (ok1 and ok2):
            logging.warning(
                "自动按键发送失败: key=%s ok_down=%s(err=%s) ok_up=%s(err=%s)",
                key, ok1, err1, ok2, err2,
            )
            return False
        return True

    if not async_up:
        return _emit()

    def worker():
        if not _emit() and on_error is not None:
            on_error()

    Thread(target=worker, daemon=True, name="自动切人按键").start()
    return True


def _process_elevated(handle):
    token = w.HANDLE()
    if not _open_process_token(handle, 0x0008, c.byref(token)):  # TOKEN_QUERY
        return None
    try:
        elevated = w.DWORD()
        needed = w.DWORD()
        if _get_token_info(token, 20, c.byref(elevated), c.sizeof(elevated), c.byref(needed)):  # TokenElevation
            return bool(elevated.value)
        return None
    finally:
        capture.close_handle(token)


def is_process_admin():
    """返回当前进程是否以管理员权限运行。"""
    if sys.platform != "win32":
        return False
    try:
        elevated = _process_elevated(_current_process())
        if elevated is not None:
            return bool(elevated)
        return bool(c.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        if "is_process_admin" not in _ADMIN_ERR_LOGGED:
            _ADMIN_ERR_LOGGED.add("is_process_admin")
            logging.warning("检测当前进程管理员权限失败", exc_info=True)
        return False


def is_elevated_mismatch(game_hwnd):
    """检查游戏是否以管理员权限运行而本程序为普通权限（会导致 SendInput 被 UIPI 拦截）。"""
    if sys.platform != "win32" or not game_hwnd:
        return False
    try:
        if is_process_admin():
            return False
        pid = w.DWORD()
        capture.window_pid(game_hwnd, c.byref(pid))
        if not pid.value:
            return False
        handle = capture.open_process(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            # 普通权限无法打开受保护/高权限进程句柄时通常就是权限不匹配
            return True
        try:
            game_elevated = _process_elevated(handle)
            return bool(game_elevated)
        finally:
            capture.close_handle(handle)
    except Exception:  # noqa: BLE001
        if "is_elevated_mismatch" not in _ADMIN_ERR_LOGGED:
            _ADMIN_ERR_LOGGED.add("is_elevated_mismatch")
            logging.warning("检测目标游戏窗口提权状态失败", exc_info=True)
        return False


def restart_as_admin():
    """以管理员权限（UAC）重新启动当前程序。"""
    if sys.platform != "win32":
        return False
    if getattr(sys, "frozen", False):
        exe = sys.executable
        argv = list(sys.argv[1:])
        cwd = str(Path(sys.executable).resolve().parent)
    else:
        script = str(Path(sys.argv[0]).resolve())
        exe = sys.executable
        argv = [script, *sys.argv[1:]]
        cwd = str(Path(sys.argv[0]).resolve().parent)
    if "--wait-single" not in argv:
        argv.append("--wait-single")
    params = subprocess.list2cmdline(argv)
    try:
        rc = c.windll.shell32.ShellExecuteW(None, "runas", exe, params, cwd, 1)
    except OSError:
        logging.warning("请求管理员权限重启失败", exc_info=True)
        return False
    if not (rc and rc > 32):
        logging.warning("请求管理员权限重启未成功 (ShellExecuteW rc=%s)", rc)
        return False
    return True


def _key_down(vk):
    if sys.platform != "win32":
        return False
    return bool(capture._key_state(vk) & 0x8000)


def resolve_hold_keys(hold_keys):
    """把 "space"/"ctrl" 之类的键名（或 VK 整数）解析为去重后的 VK 元组。"""
    if hold_keys is None:
        names = DEFAULT_HOLD_KEYS
    elif isinstance(hold_keys, (str, int)):
        names = (hold_keys,)
    else:
        names = tuple(hold_keys)
    vks = []
    for item in names:
        if isinstance(item, bool):
            continue
        if isinstance(item, int):
            vk = item
        elif isinstance(item, str):
            vk = HOLD_KEY_VK.get(item.strip().lower())
        else:
            vk = None
        if vk and vk not in vks:
            vks.append(vk)
    return tuple(vks)


class DismountKeyWatcher:
    """监听游戏前台骑乘状态下按下 T 键（上升沿），立即触发解除骑乘而无需等待读屏。"""

    def __init__(self, vk=DISMOUNT_KEY_VK, key_reader=None):
        self.vk = int(vk)
        self.key_reader = key_reader or _key_down
        self._prev_down = False

    def reset(self):
        self._prev_down = False

    def poll(self, *, game_foreground, mounted):
        down = bool(self.key_reader(self.vk))
        rising = down and not self._prev_down
        self._prev_down = down
        if not (rising and game_foreground and mounted):
            return False
        if any(self.key_reader(mod) for mod in DISMOUNT_IGNORE_MODIFIERS):
            return False
        return True


class AutoSwitcher:
    """定时按 1/2/3 循环切换角色，同时监听玩家手动按 1/2/3 同步下标与扫描触发。"""

    def __init__(self, keys=None, interval=2.8, sender=None, key_reader=None, fg_reset_grace=1.5,
                 hold_keys=None, hold_resume_delay=DEFAULT_HOLD_RESUME_DELAY):
        cleaned = [k for k in (keys or ("1", "2", "3")) if k in KEY_VK]
        self.keys = cleaned or ["1", "2", "3"]
        self.interval = round(min(15.0, max(1.0, float(interval))), 1)
        self.sender = sender or (lambda k: send_key_scancode(k, async_up=True, on_error=self._mark_error))
        self.key_reader = key_reader or _key_down
        self.fg_reset_grace = max(0.0, float(fg_reset_grace))
        self.hold_keys = resolve_hold_keys(hold_keys)
        self.hold_resume_delay = max(0.0, float(hold_resume_delay))
        self.index = 0
        self.next_press = 0.0
        self.paused_until = 0.0
        self._self_press_key = None
        self._self_press_until = 0.0
        self._fg_lost_since = None
        self._prev_manual = {k: False for k in KEY_VK}
        self.send_failed = False
        self.last_block_reason = None

    def _mark_error(self):
        self.send_failed = True

    def configure(self, keys=None, interval=None, hold_keys=None):
        if keys is not None:
            cleaned = [k for k in keys if k in KEY_VK]
            if cleaned:
                self.keys = cleaned
        if interval is not None:
            self.interval = round(min(15.0, max(1.0, float(interval))), 1)
        if hold_keys is not None:
            self.hold_keys = resolve_hold_keys(hold_keys)

    def pause_for(self, seconds, now=None):
        t = perf_counter() if now is None else now
        self.paused_until = max(self.paused_until, t + seconds)

    def modifiers_down(self):
        return any(self.key_reader(vk) for vk in SWITCH_BLOCK_MODIFIERS)

    def holding(self):
        """玩家正按住可配置让路键（默认空格/Ctrl）时返回 True。"""
        return any(self.key_reader(vk) for vk in self.hold_keys)

    def poll_manual_keys(self, game_foreground, now=None, *, suppress=False):
        t = perf_counter() if now is None else now
        pressed_key = None
        for key, vk in KEY_VK.items():
            down = bool(self.key_reader(vk))
            is_self = key == self._self_press_key and t < self._self_press_until
            if not suppress and down and not self._prev_manual[key] and game_foreground and not is_self:
                pressed_key = key
            self._prev_manual[key] = down
        if suppress:
            return False
        if pressed_key is not None:
            self.next_press = t + self.interval
            if pressed_key in self.keys:
                self.index = (self.keys.index(pressed_key) + 1) % len(self.keys)
            return True
        return False

    def step(self, now, *, active, game_foreground, located=True, mounted=True, star_bond=False):
        """返回 (auto_pressed, manual_pressed)。"""
        manual_pressed = self.poll_manual_keys(game_foreground, now, suppress=bool(star_bond))
        if not active:
            self.next_press = 0.0
            self._fg_lost_since = None
            self.last_block_reason = "inactive"
            return False, manual_pressed
        if star_bond:
            self.next_press = 0.0
            self._fg_lost_since = None
            self.last_block_reason = "star_bond"
            return False, False
        if not located:
            self.next_press = 0.0
            self._fg_lost_since = None
            self.last_block_reason = "not_located"
            return False, manual_pressed
        if not mounted:
            self.next_press = 0.0
            self._fg_lost_since = None
            self.last_block_reason = "not_mounted"
            return False, manual_pressed
        if not game_foreground:
            if self._fg_lost_since is None:
                self._fg_lost_since = now
            if now - self._fg_lost_since >= self.fg_reset_grace:
                self.next_press = 0.0
            self.last_block_reason = "not_foreground"
            return False, manual_pressed
        self._fg_lost_since = None
        if self.next_press == 0.0:
            self.next_press = now + self.interval
        if self.modifiers_down():
            self.next_press = max(self.next_press, now + self.hold_resume_delay)
            self.last_block_reason = "modifier"
            return False, manual_pressed
        if self.holding():
            # 按住期间仍正常计时，仅将下一次切人下界顺延至松手后 hold_resume_delay（默认 0.35s），
            # 顺延满即直接切人，避免松手瞬间补刀也无需重等一整轮间隔。
            self.next_press = max(self.next_press, now + self.hold_resume_delay)
            self.last_block_reason = "hold_key"
            return False, manual_pressed
        if now < self.paused_until:
            self.last_block_reason = "paused"
            return False, manual_pressed
        self.last_block_reason = None
        if now + 1e-6 >= self.next_press:
            key = self.keys[self.index % len(self.keys)]
            self.index += 1
            self._self_press_key = key
            self._self_press_until = now + SELF_PRESS_GUARD_SECONDS
            self.next_press = now + self.interval
            ok = self.sender(key)
            if not ok:
                self.send_failed = True
                self.last_block_reason = "send_failed"
            return bool(ok), manual_pressed
        return False, manual_pressed


class AutoSprint:
    """骑乘期间检测到坐骑冲刺冷却结束（Shift 就绪）时自动点按 Shift。"""

    def __init__(self, min_interval=1.2, sender=None, key_reader=None):
        self.min_interval = max(0.5, float(min_interval))
        self.sender = sender or (lambda: send_key_scancode("shift", async_up=True, on_error=self._mark_error))
        self.key_reader = key_reader or _key_down
        self.next_allowed = 0.0
        self.paused_until = 0.0
        self.send_failed = False
        self.last_block_reason = None

    def _mark_error(self):
        self.send_failed = True

    def pause_for(self, seconds, now=None):
        t = perf_counter() if now is None else now
        self.paused_until = max(self.paused_until, t + seconds)

    def modifiers_down(self):
        return any(self.key_reader(vk) for vk in SPRINT_BLOCK_MODIFIERS)

    def step(self, now, *, active, game_foreground, located=True, mounted=True, dash_ready=False,
             star_bond=False):
        if not active:
            self.last_block_reason = "inactive"
            return False
        if star_bond:
            self.last_block_reason = "star_bond"
            return False
        if not located:
            self.last_block_reason = "not_located"
            return False
        if not mounted:
            self.last_block_reason = "not_mounted"
            return False
        if not game_foreground:
            self.last_block_reason = "not_foreground"
            return False
        if not dash_ready:
            self.last_block_reason = "dash_cooldown"
            return False
        if now < self.paused_until:
            self.last_block_reason = "paused"
            return False
        if now < self.next_allowed:
            self.last_block_reason = "cooldown"
            return False
        if self.modifiers_down():
            self.last_block_reason = "modifier"
            return False
        self.last_block_reason = None
        self.next_allowed = now + self.min_interval
        ok = self.sender()
        if not ok:
            self.send_failed = True
            self.last_block_reason = "send_failed"
        return bool(ok)
