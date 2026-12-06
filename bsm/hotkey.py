"""Windows thread-owned global hotkeys & foreground-scoped hotkey watcher."""
import ctypes as c
from ctypes import wintypes as w
import logging
from queue import SimpleQueue
import re
import sys
from threading import Event, Thread

from . import capture

WM_QUIT, WM_HOTKEY = 0x12, 0x312
MODIFIERS = {"Ctrl": 0x0002, "Alt": 0x0001, "Shift": 0x0004}
DEFAULT_OVERLAY_KEY = "Ctrl+M"
DEFAULT_SWEEP_KEY = "Ctrl+Alt+S"
DEFAULT_LOCATE_KEY = "Ctrl+Alt+F"
FALLBACK_OVERLAY_KEYS = ("Ctrl+M", "Ctrl+Shift+M", "Alt+M", "Ctrl+Alt+M")
# 常见系统级单 Ctrl 组合：改用游戏/本软件前台作用域监听，避免劫持其他软件的保存/查找等快捷键。
SYSTEM_SCOPED_COMBOS = frozenset({
    "Ctrl+S", "Ctrl+F", "Ctrl+C", "Ctrl+V", "Ctrl+X", "Ctrl+Z",
    "Ctrl+Y", "Ctrl+A", "Ctrl+W", "Ctrl+N", "Ctrl+O", "Ctrl+P",
    "Ctrl+R", "Ctrl+T",
})
_MOD_VK = {"Ctrl": 0x11, "Alt": 0x12, "Shift": 0x10}
_WIN_VKS = (0x5B, 0x5C)


def parse_hotkey(value):
    """Normalize a combo for storage and display, including legacy letters."""
    if not isinstance(value, str) or not value.isascii():
        return None
    *modifiers, key = (part.strip().upper() for part in value.split("+"))
    if not modifiers and re.fullmatch("[A-Z]", key):
        modifiers = ["CTRL", "ALT"]
    if (len(set(modifiers)) != len(modifiers)
            or set(modifiers) - {"CTRL", "ALT", "SHIFT"}
            or not {"CTRL", "ALT"}.intersection(modifiers)
            or not re.fullmatch(r"[A-Z0-9]|F(?:[1-9]|1[0-2])", key)):
        return None
    return "+".join([mod for mod in MODIFIERS if mod.upper() in modifiers] + [key])


def parse_ctrl_alt_hotkey(value):
    """将输入标准化为固定 Ctrl+Alt+<键> 全局热键（支持直接给单键、Ctrl+Alt+键或旧版单 Ctrl/Alt 迁移）。"""
    if not isinstance(value, str) or not value.isascii():
        return None
    *modifiers, key = (part.strip().upper() for part in value.split("+"))
    if not re.fullmatch(r"[A-Z0-9]|F(?:[1-9]|1[0-2])", key):
        return None
    if len(set(modifiers)) != len(modifiers):
        return None
    if modifiers and (set(modifiers) - {"CTRL", "ALT"}):
        return None
    return f"Ctrl+Alt+{key}"


def hotkey_hint(settings):
    parts = [f"{settings['hotkey']} 展开/小窗"]
    if settings.get("sweep_hotkey"):
        parts.append(f"{settings['sweep_hotkey']} 扫图")
    if settings.get("auto_switch_hotkey"):
        parts.append(f"{settings['auto_switch_hotkey']} 切人")
    if settings.get("auto_sprint_hotkey"):
        parts.append(f"{settings['auto_sprint_hotkey']} 冲刺")
    return " · ".join(parts)


def uses_foreground_scope(combo):
    """常见单 Ctrl 系统组合返回 True（仅在游戏/本软件前台触发，不注册系统级 RegisterHotKey）。"""
    normalized = parse_hotkey(combo)
    return bool(normalized and normalized in SYSTEM_SCOPED_COMBOS)


def combo_vk_spec(combo):
    """将标准化热键转为 (frozenset(modifiers), virtual_key)；非法组合返回 None。"""
    normalized = parse_hotkey(combo)
    if normalized is None:
        return None
    *mods, key = normalized.split("+")
    vk = ord(key) if len(key) == 1 else 0x6F + int(key[1:])
    return frozenset(mods), vk


def _default_key_down(vk):
    if sys.platform != "win32" or not hasattr(capture, "_key_state"):
        return False
    return bool(capture._key_state(vk) & 0x8000)


class ForegroundHotkeyWatcher:
    """只读前台作用域快捷键监听器：仅在游戏或本软件处于前台时触发上升沿，不劫持其他软件热键。"""

    def __init__(self, key_reader=None):
        self.key_reader = key_reader or _default_key_down
        self._specs = {}
        self._combos = {}
        self._prev_down = {}

    def set(self, name, combo):
        spec = combo_vk_spec(combo) if combo else None
        if spec is None:
            self._specs.pop(name, None)
            self._combos.pop(name, None)
            self._prev_down.pop(name, None)
            return False
        self._specs[name] = spec
        self._combos[name] = parse_hotkey(combo)
        self._prev_down.setdefault(name, False)
        return True

    def combo_for(self, name):
        return self._combos.get(name, "")

    def clear(self):
        self._specs.clear()
        self._combos.clear()
        self._prev_down.clear()

    def poll(self, *, allowed):
        if not self._specs:
            return ()
        win_down = any(bool(self.key_reader(vk)) for vk in _WIN_VKS)
        cur_mods = frozenset(name for name, vk in _MOD_VK.items() if self.key_reader(vk))
        triggered = []
        for name, (want_mods, vk) in list(self._specs.items()):
            active_now = (not win_down) and (cur_mods == want_mods) and bool(self.key_reader(vk))
            prev = self._prev_down.get(name, False)
            self._prev_down[name] = active_now
            if allowed and active_now and not prev:
                triggered.append(name)
        return tuple(triggered)


def _event_key_token(keycode, keysym=None):
    if 0x30 <= keycode <= 0x39 or 0x41 <= keycode <= 0x5A:
        return chr(keycode)
    if 0x70 <= keycode <= 0x7B:
        return f"F{keycode - 0x6F}"
    if isinstance(keysym, str) and keysym.isascii() and re.fullmatch(r"[A-Za-z0-9]|F(?:[1-9]|1[0-2])", keysym):
        return keysym.upper()
    return None


def event_ctrl_alt_hotkey(keycode, keysym=None):
    """按键录入时固定生成 Ctrl+Alt+<键>（直接按目标键或 Ctrl+Alt+目标键均可）。"""
    key = _event_key_token(keycode, keysym=keysym)
    return f"Ctrl+Alt+{key}" if key else None


def event_hotkey(keycode, state, keysym=None):
    """Tk on Windows supplies a virtual-key code, even for shifted digits.
    Alt is 0x20000; 0x8 is NumLock on Windows and must not count as Alt.
    Fallback to keysym when Windows IME sends VK_PROCESSKEY (229)."""
    key = _event_key_token(keycode, keysym=keysym)
    if key is None:
        return None
    mods = [name for name, mask in (("Ctrl", 0x4), ("Alt", 0x20000), ("Shift", 0x1))
            if state & mask]
    return parse_hotkey("+".join([*mods, key])) if mods else None


class GlobalHotkey:
    def __init__(self, binding_id=1):
        self.binding_id = binding_id
        self.events = SimpleQueue()
        self.binding = None
        self.last_error = 0

    def start(self, combo):
        combo = parse_hotkey(combo)
        if combo is None:
            return False
        if self.binding and self.binding.combo == combo:
            return True
        replacement = _Binding(combo, self.events, self.binding_id)
        replacement.start()
        replacement.ready.wait()
        if not replacement.registered:
            self.last_error = replacement.last_error
            logging.warning("全局热键注册失败: id=%d combo=%s err=%s",
                            self.binding_id, combo, self.last_error)
            replacement.join()
            return False
        self.stop()
        self.last_error = 0
        self.binding = replacement
        return True

    def stop(self):
        if self.binding:
            self.binding.close()
            self.binding = None


class _Binding(Thread):
    def __init__(self, combo, events, binding_id):
        super().__init__(daemon=True, name="悬浮窗快捷键")
        self.binding_id = binding_id
        self.combo = combo
        self.events = events
        self.ready = Event()
        self.registered = False
        self.last_error = 0
        self.thread_id = None

    def run(self):
        try:
            bind, user = capture.bind, capture.user
            peek = bind(user, "PeekMessageW", w.BOOL, c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT)
            receive = bind(user, "GetMessageW", w.BOOL, c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
            register = bind(user, "RegisterHotKey", w.BOOL, w.HWND, c.c_int, w.UINT, w.UINT)
            unregister = bind(user, "UnregisterHotKey", w.BOOL, w.HWND, c.c_int)
            msg = w.MSG()
            peek(c.byref(msg), None, 0, 0, 0)
            self.thread_id = capture.thread_id()
            *mods, key = self.combo.split("+")
            flags = 0x4000 | sum(MODIFIERS[mod] for mod in mods)  # MOD_NOREPEAT
            virtual_key = ord(key) if len(key) == 1 else 0x6F + int(key[1:])
            self.registered = bool(register(None, self.binding_id, flags, virtual_key))
            if not self.registered:
                self.last_error = c.get_last_error()
        finally:
            self.ready.set()
        if self.registered:
            try:
                while receive(c.byref(msg), None, 0, 0) > 0:
                    if msg.message == WM_HOTKEY and msg.wParam == self.binding_id:
                        self.events.put("toggle")
            finally:
                unregister(None, self.binding_id)

    def close(self):
        if self.is_alive():
            self.ready.wait(2)  # 线程刚起还没拿到 thread_id 时，等它注册完再发退出消息
        if self.is_alive() and self.thread_id:
            post = capture.bind(capture.user, "PostThreadMessageW", w.BOOL,
                                w.DWORD, w.UINT, w.WPARAM, w.LPARAM)
            post(self.thread_id, WM_QUIT, 0, 0)
        if self.ident is not None:
            self.join(2)  # 守护线程：万一消息丢了也不让关闭/改快捷键卡死
