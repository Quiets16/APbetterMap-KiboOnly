"""Unified floating overlay Win32 controller, HUD positioning math, and mini handle."""
from collections import deque
import ctypes as c
from ctypes import wintypes as w
import logging
import sys
from time import perf_counter
import tkinter as tk

from PIL import ImageTk

from . import capture, widgets
from .hotkey import hotkey_hint
from .render import hud_check_icon, hud_expand_icon, hud_minus_icon, hud_move_icon, hud_plus_icon
from .theme import C, DWMWCP_DEFAULT, DWMWCP_DONOTROUND, DWMWCP_ROUNDSMALL, apply_window_chrome

TRANSPARENT, TOPMOST, TOOLWINDOW, LAYERED, NOACTIVATE = 0x20, 0x8, 0x80, 0x80000, 0x08000000
APPWINDOW = 0x00040000
WS_CHROME = 0x00CF0000  # WS_CAPTION | WS_SYSMENU | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX
WS_POPUP = 0x80000000
NO_ACTIVATE_POS = 0x0010 | 0x0200  # SWP_NOACTIVATE | SWP_NOOWNERZORDER
SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_FRAMECHANGED = 0x0001, 0x0002, 0x0004, 0x0020
SWP_SHOWWINDOW = 0x0040
GW_HWNDPREV = 3
HWND_TOPMOST, HWND_NOTOPMOST = -1, -2
HANDLE_ACTIONS = ("zoom_out", "zoom_in", "edit", "expand")
HANDLE_WIDTH = 112
HANDLE_HEIGHT = 26
WARNING = "悬浮窗挡住了游戏小地图，请挪开或开启「对截屏隐身」"
WAKE_MESSAGE_NAME = "APbetterMap-KiboOnly.WakeMainWindow"
WAKE_MESSAGE = (capture.register_window_message(WAKE_MESSAGE_NAME)
                if sys.platform == "win32" and hasattr(capture, "register_window_message") else 0)


def needs_topmost_raise(hud_hwnd, handle_hwnd, game_hwnd, *, get_style, get_window_fn, max_steps=64):
    """检查紧凑小窗或工具条是否失去置顶/被游戏遮挡/样式异常而需要重新置顶。"""
    if not hud_hwnd or get_style is None or get_window_fn is None:
        return False
    hud_style = get_style(hud_hwnd, -20)
    if not (hud_style & TOPMOST):
        return True
    if handle_hwnd:
        h_style = get_style(handle_hwnd, -20)
        if not (h_style & TOPMOST) or (h_style & TRANSPARENT) or not (h_style & NOACTIVATE):
            return True

    seen_handle = False
    cur = hud_hwnd
    visited = {cur}
    for _ in range(max_steps):
        cur = get_window_fn(cur, GW_HWNDPREV)
        if not cur or cur in visited:
            break
        visited.add(cur)
        if game_hwnd and cur == game_hwnd:
            return True
        if handle_hwnd and cur == handle_hwnd:
            seen_handle = True

    if handle_hwnd:
        if not seen_handle:
            return True
        cur = handle_hwnd
        visited = {cur}
        for _ in range(max_steps):
            cur = get_window_fn(cur, GW_HWNDPREV)
            if not cur or cur in visited:
                break
            visited.add(cur)
            if cur == hud_hwnd or (game_hwnd and cur == game_hwnd):
                return True
    return False


def compact_style(style, editing):
    required = (style | TOPMOST | LAYERED | NOACTIVATE | APPWINDOW) & ~TOOLWINDOW
    return required & ~TRANSPARENT if editing else required | TRANSPARENT


def expanded_style(style, topmost=True):
    required = (style | LAYERED | APPWINDOW) & ~(TRANSPARENT | NOACTIVATE | TOOLWINDOW)
    return required | TOPMOST if topmost else required & ~TOPMOST


def compact_window_style(style):
    """剥离系统原生标题栏与粗边框，原地切换为无边框穿透悬浮窗口（不销毁重建 HWND）。"""
    return c.c_long(((style & 0xFFFFFFFF) & ~WS_CHROME) | WS_POPUP).value


def expanded_window_style(style):
    """恢复 Windows 原生标题栏、系统菜单、最大/最小化按钮与标准可调边框。"""
    return c.c_long(((style & 0xFFFFFFFF) & ~WS_POPUP) | WS_CHROME).value


def relative_to_screen(position, client):
    x, y, width, height = client
    return x + round(position[0] * width), y + round(position[1] * height)


def screen_to_relative(position, client):
    x, y, width, height = client
    return (position[0] - x) / width, (position[1] - y) / height


def monitor_work_area(hwnd):
    if sys.platform != "win32" or not hwnd or not hasattr(capture, "monitor_from_window"):
        return None
    try:
        if hasattr(capture, "is_window") and not capture.is_window(hwnd):
            return None
        monitor = capture.monitor_from_window(hwnd, 2)
        if monitor:
            info = capture.MONITORINFO(cbSize=c.sizeof(capture.MONITORINFO))
            if capture.get_monitor_info(monitor, c.byref(info)):
                work = info.rcWork
                if work.right > work.left and work.bottom > work.top:
                    return work.left, work.top, work.right - work.left, work.bottom - work.top
    except (OSError, AttributeError):
        pass
    return None


def clamp_rect(rect, client, work_area=None):
    x, y, width, height = rect
    left, top, cw, ch = client
    if work_area:
        wx, wy, ww, wh = work_area
        right, bottom = min(left + cw, wx + ww), min(top + ch, wy + wh)
        left, top = max(left, wx), max(top, wy)
        cw, ch = right - left, bottom - top
        if min(cw, ch) <= 0:
            return None
    width = min(cw, 600, max(160, width))
    height = min(ch, 600, max(160, height))
    return (max(left, min(x, left + cw - width)), max(top, min(y, top + ch - height)),
            width, height)


def intersect_bounds(a, b):
    """Return the intersection of (x, y, w, h) rectangles `a` and `b`, or `b` if disjoint."""
    x1 = max(a[0], b[0])
    y1 = max(a[1], b[1])
    x2 = min(a[0] + a[2], b[0] + b[2])
    y2 = min(a[1] + a[3], b[1] + b[3])
    return (x1, y1, x2 - x1, y2 - y1) if x2 > x1 and y2 > y1 else b


def resize_rect_edges(rect, edges, dx, dy, min_size=(160, 160), max_size=(600, 600), bounds=None):
    """Resize a (x, y, w, h) rectangle from any combination of (left, right, top, bottom) edges."""
    rx, ry, rw, rh = rect
    left, right, top, bottom = edges
    minw, minh = min_size
    maxw, maxh = max_size
    if right:
        limit = min(maxw, bounds[0] + bounds[2] - rx) if bounds else maxw
        nw = max(minw, min(limit, rw + dx))
        nx = rx
    elif left:
        right_edge = rx + rw
        limit = min(maxw, right_edge - bounds[0]) if bounds else maxw
        nw = max(minw, min(limit, rw - dx))
        nx = right_edge - nw
    else:
        nx, nw = rx, rw

    if bottom:
        limit = min(maxh, bounds[1] + bounds[3] - ry) if bounds else maxh
        nh = max(minh, min(limit, rh + dy))
        ny = ry
    elif top:
        bottom_edge = ry + rh
        limit = min(maxh, bottom_edge - bounds[1]) if bounds else maxh
        nh = max(minh, min(limit, rh - dy))
        ny = bottom_edge - nh
    else:
        ny, nh = ry, rh
    return clamp_rect((nx, ny, nw, nh), bounds) if bounds else (nx, ny, nw, nh)


def intersects_roi(rect, roi, margin=12):
    if not roi:
        return False
    x, y, width, height = rect
    left, top, rw, rh = roi
    return (x < left + rw + margin and left - margin < x + width
            and y < top + rh + margin and top - margin < y + height)


def handle_rect(hud_rect, width=HANDLE_WIDTH, height=HANDLE_HEIGHT, margin=4):
    """Anchor the mini 4-button HUD toolbar at the top-right corner of the compact HUD."""
    hx, hy, hw, _ = hud_rect
    return hx + max(0, hw - width - margin), hy + margin, width, height


class HudHandle:
    """Non-click-through mini bar docked to the compact HUD for zoom, move, and expand."""

    def __init__(self, master):
        self.master = master
        self.window = self.canvas = self.hwnd = None
        self.shown = self.editing = self.failed = False
        self.hover = None
        self.rect = self.opacity = self.affinity = None
        self.affinity_error = False
        self.get_style = self.set_style = self.position = self.set_affinity = self.cursor = None
        self.mouse_handler = None
        self._subclassed = []
        self._remove_subclass = None
        self.pending_actions = deque()
        self._icon_cache = {}
        self._painted_icons = []

    def create(self):
        window = self.window = tk.Toplevel(self.master, takefocus=False)
        window.withdraw()
        window.overrideredirect(True)
        window.title("蓝原更好的地图 · 一网打尽 · 小窗工具条")
        window.wm_attributes("-toolwindow", True, "-topmost", True, "-alpha", .88)
        canvas = self.canvas = tk.Canvas(window, bg=C.PANEL, highlightthickness=1,
                                         highlightbackground=C.BORDER, takefocus=False,
                                         cursor="hand2", width=HANDLE_WIDTH, height=HANDLE_HEIGHT)
        canvas.pack(fill="both", expand=True)
        canvas.bind("<Configure>", lambda _: self.paint())
        canvas.bind("<Motion>", self._on_motion)
        canvas.bind("<Leave>", lambda _: self._set_hover(None))

        version = tk.TkVersion
        library = c.CDLL(f"tk{str(version).replace('.', '')}t.dll")
        bind = capture.bind
        ptr = c.c_void_p
        main_window = bind(library, "Tk_MainWindow", ptr, ptr)
        find = bind(library, "Tk_NameToWindow", ptr, ptr, c.c_char_p, ptr)
        prepare = bind(library, "Tk_MapWindow", None, ptr)
        interp = window.tk.interpaddr()
        token = find(interp, str(window).encode("utf-8"), main_window(interp))
        if not token:
            raise RuntimeError("无法初始化迷你展开按钮")
        prepare(token)
        hwnd = int(window.wm_frame(), 0)
        if hwnd == window.winfo_id() or capture.visible(hwnd):
            raise RuntimeError("无法创建隐藏的迷你展开按钮")
        self.get_style = capture.get_window_long
        self.set_style = capture.set_window_long
        self.position = capture.set_window_pos
        self.set_affinity = capture.set_display_affinity
        self.cursor = capture.cursor_pos
        self.hwnd = hwnd
        # Never apply WS_EX_TRANSPARENT on the handle so mouse clicks always work.
        style = self.get_style(hwnd, -20)
        wanted = (style | TOPMOST | TOOLWINDOW | LAYERED | NOACTIVATE) & ~TRANSPARENT
        self.set_style(hwnd, -20, wanted)
        apply_window_chrome(hwnd, C.name == "dark", corner=DWMWCP_ROUNDSMALL)
        self._install_mouse_handler(window.winfo_id(), canvas.winfo_id())
        self.paint()

    def _install_mouse_handler(self, *children):
        self._remove_subclass = capture.remove_subclass

        def handler(hwnd, message, wp, lp, _id, _ref):
            # Never invoke Tkinter/Tcl methods inside a Win32 subclass callback while Tcl_DoOneEvent
            # may hold no Python thread state; enqueue pure-Python actions for the poll loop instead.
            if message == 0x21:  # WM_MOUSEACTIVATE
                return 3  # MA_NOACTIVATE
            if message in (0x201, 0x203):  # WM_LBUTTONDOWN / WM_LBUTTONDBLCLK
                idx = None
                count = len(HANDLE_ACTIONS)
                if self.rect and self.cursor:
                    point = w.POINT()
                    if self.cursor(c.byref(point)):
                        rx, ry, rw, rh = self.rect
                        if rx <= point.x < rx + rw and ry <= point.y < ry + rh:
                            idx = int((point.x - rx) * count // max(1, rw))
                if idx is None:
                    lx = c.c_short(lp & 0xFFFF).value
                    w_ref = self.rect[2] if self.rect else HANDLE_WIDTH
                    idx = int(lx * count // max(1, w_ref))
                idx = max(0, min(count - 1, idx))
                self.pending_actions.append(HANDLE_ACTIONS[idx])
                return 0
            if message in (0x202, 0x204, 0x205, 0x207):  # WM_LBUTTONUP / WM_RBUTTON* / WM_MBUTTONDOWN
                return 0
            return capture.def_subclass(hwnd, message, wp, lp)

        self.mouse_handler, self._subclassed = capture.install_subclass(handler, 2, self.hwnd, *children)

    def drain_actions(self):
        actions = []
        while self.pending_actions:
            actions.append(self.pending_actions.popleft())
        return tuple(actions)

    def _on_motion(self, event):
        if self.canvas is None:
            return
        w_cur = max(1, self.canvas.winfo_width())
        idx = max(0, min(len(HANDLE_ACTIONS) - 1, int(event.x * len(HANDLE_ACTIONS) // w_cur)))
        self._set_hover(idx)

    def _set_hover(self, hovered):
        if hovered != self.hover:
            self.hover = hovered
            self.paint()

    def _icon_photo(self, action, size, color):
        key = (action, size, color)
        photo = self._icon_cache.get(key)
        if photo is None:
            factory = {
                "zoom_out": hud_minus_icon,
                "zoom_in": hud_plus_icon,
                "move": hud_move_icon,
                "check": hud_check_icon,
                "expand": hud_expand_icon,
            }[action]
            photo = ImageTk.PhotoImage(factory(size, color), master=self.canvas)
            if len(self._icon_cache) > 64:
                self._icon_cache.clear()
            self._icon_cache[key] = photo
        return photo

    def paint(self):
        if self.canvas is None:
            return
        c_widget = self.canvas
        w_cur = c_widget.winfo_width()
        h_cur = c_widget.winfo_height()
        width = w_cur if w_cur > 1 else (self.rect[2] if self.rect else HANDLE_WIDTH)
        height = h_cur if h_cur > 1 else (self.rect[3] if self.rect else HANDLE_HEIGHT)
        c_widget.configure(bg=C.PANEL, highlightbackground=C.ACCENT if self.editing else C.BORDER)
        c_widget.delete("all")
        self._painted_icons.clear()
        icons = ("zoom_out", "zoom_in", "check" if self.editing else "move", "expand")
        count = len(icons)
        cell_w = width / count
        icon_px = max(11, min(round(13 * widgets.SCALE), height - 8))
        pad_x = max(2, round(2 * widgets.SCALE))
        pad_y = max(2, round(2 * widgets.SCALE))
        rad = max(3, round(4 * widgets.SCALE))
        for i, icon_name in enumerate(icons):
            x1 = round(i * cell_w)
            x2 = round((i + 1) * cell_w)
            is_edit_on = self.editing and i == 2
            is_hover = self.hover == i
            if is_edit_on:
                fill = C.PRIMARY_HOVER if is_hover else C.ACCENT
                fg = C.PRIMARY_TEXT
            elif is_hover:
                fill = C.HOVER
                fg = C.ACCENT_TEXT
            else:
                fill = None
                fg = C.TEXT
            if fill is not None:
                cell_photo = widgets.rounded_box_photo(
                    c_widget, max(4, x2 - x1 - pad_x * 2), max(4, height - pad_y * 2),
                    rad, fill, "", C.PANEL,
                )
                self._painted_icons.append(cell_photo)
                c_widget.create_image(x1 + pad_x, pad_y, anchor="nw", image=cell_photo)
            if i > 0 and not is_edit_on and not (self.editing and i == 3):
                c_widget.create_line(x1, pad_y + 2, x1, max(pad_y + 3, height - pad_y - 2), fill=C.BORDER)
            photo = self._icon_photo(icon_name, icon_px, fg)
            self._painted_icons.append(photo)
            c_widget.create_image((x1 + x2) / 2, height / 2, image=photo)

    def ensure_topmost(self, force=False):
        if not self.shown or not self.hwnd or not self.position:
            return
        if self.get_style and self.set_style:
            style = self.get_style(self.hwnd, -20)
            wanted = (style | TOPMOST | TOOLWINDOW | LAYERED | NOACTIVATE) & ~TRANSPARENT
            if style != wanted:
                self.set_style(self.hwnd, -20, wanted)
        self.position(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                      SWP_NOMOVE | SWP_NOSIZE | NO_ACTIVATE_POS | SWP_SHOWWINDOW)

    def show_at(self, hud_rect, editing, opacity, exclude_capture, force_top=False):
        if self.failed:
            return
        if not self.hwnd:
            try:
                self.create()
            except (OSError, AttributeError, RuntimeError, tk.TclError):
                logging.exception("初始化迷你展开按钮失败")
                self.failed = True
                if self.window is not None:
                    self.window.destroy()
                self.hwnd = self.window = self.canvas = None
                return
        scale = widgets.SCALE
        w_px = min(max(80, hud_rect[2] - 8), round(HANDLE_WIDTH * scale))
        h_px = round(HANDLE_HEIGHT * scale)
        rect = handle_rect(hud_rect, width=w_px, height=h_px)
        size_changed = self.rect is None or rect[2:] != self.rect[2:]
        editing_changed = self.editing != editing
        if editing_changed:
            self.editing = editing
        alpha = max(.65, min(1.0, float(opacity) + 0.08))
        if self.opacity != alpha:
            self.window.wm_attributes("-alpha", alpha)
            self.opacity = alpha
        if self.affinity != exclude_capture and self.set_affinity:
            self.affinity = exclude_capture
            ok = bool(self.set_affinity(self.hwnd, 0x11 if exclude_capture else 0))
            self.affinity_error = not ok
            if not ok:
                logging.warning("小窗工具条设置对截屏隐身失败 (want=%s, err=%s)", exclude_capture, c.get_last_error())
        if rect != self.rect or not self.shown or force_top:
            if (force_top or not self.shown) and self.get_style and self.set_style:
                style = self.get_style(self.hwnd, -20)
                wanted = (style | TOPMOST | TOOLWINDOW | LAYERED | NOACTIVATE) & ~TRANSPARENT
                if style != wanted:
                    self.set_style(self.hwnd, -20, wanted)
            if size_changed:
                self.window.geometry(f"{rect[2]}x{rect[3]}")
            if not self.position(self.hwnd, HWND_TOPMOST, *rect, NO_ACTIVATE_POS | SWP_SHOWWINDOW):
                return
            if not self.shown:
                self.position(self.hwnd, HWND_TOPMOST, *rect, NO_ACTIVATE_POS)
            self.rect = rect
            self.shown = True
        if size_changed or editing_changed:
            self.paint()

    def hide(self):
        self.pending_actions.clear()
        if self.shown and self.hwnd:
            capture.show_window(self.hwnd, 0)
        self.shown = False
        self.hover = None
        self.rect = None

    def destroy(self):
        self.hide()
        if self._remove_subclass and self.mouse_handler:
            for hwnd in self._subclassed:
                try:
                    self._remove_subclass(hwnd, self.mouse_handler, 2)
                except OSError:
                    pass
        self._subclassed.clear()
        self._icon_cache.clear()
        self._painted_icons.clear()
        if self.window is not None:
            try:
                self.window.destroy()
            except tk.TclError:
                pass
        self.window = self.canvas = self.hwnd = None


class FloatingController:
    """Manages Win32 styles, click-through state, HUD positioning, and mini handle."""

    def __init__(self, master, settings, changed, on_handle_action):
        self.master = master
        self.settings = settings
        self.changed = changed
        self.on_handle_action = on_handle_action
        self.handle = HudHandle(master)
        self.mode = "expanded"
        self.editing = False
        self.hwnd = None
        self.rect = None
        self.client = None
        self.drag = None
        self.drag_cursor = None
        self.wheel_delta = 0
        self.last_input = 0
        self.overlap = False
        self.affinity = None
        self.affinity_error = False
        self.opacity = None
        self.hotkey_hint_until = 0
        self.shown_game = None
        self.minimized = False
        self._last_foreground = None
        self._wake_pending = False
        self.capturing_hotkey = False
        self.get_style = self.set_style = self.position = self.set_affinity = self.cursor = None
        self.mouse_handler = None

    def attach(self, hwnd, *children):
        if not hwnd or self.hwnd == hwnd:
            return
        self.hwnd = hwnd
        self.get_style = capture.get_window_long
        self.set_style = capture.set_window_long
        self.position = capture.set_window_pos
        self.set_affinity = capture.set_display_affinity
        self.cursor = capture.cursor_pos
        style = self.get_style(hwnd, -16)
        if not style & 0x00020000:  # WS_MINIMIZEBOX：无边框窗口也能正常最小化到任务栏
            self.set_style(hwnd, -16, style | 0x00020000)
        if WAKE_MESSAGE and hasattr(capture, "allow_window_message"):
            capture.allow_window_message(hwnd, WAKE_MESSAGE)
        targets = tuple(dict.fromkeys(t for t in (hwnd, *children) if t))
        self._install_mouse_handler(*targets)

    def consume_wake(self):
        if self._wake_pending:
            self._wake_pending = False
            return True
        return False

    def _install_mouse_handler(self, *targets):
        def handler(hwnd, message, wp, lp, _id, _ref):
            if WAKE_MESSAGE and message == WAKE_MESSAGE:
                self._wake_pending = True
                return 0
            if self.capturing_hotkey:
                # 原生标题栏下按 Alt 录入快捷键时屏蔽系统菜单激活，避免焦点被抢导致录入取消
                if message == 0x0112 and (wp & 0xFFF0) == 0xF100:  # WM_SYSCOMMAND / SC_KEYMENU
                    return 0
                if message == 0x0105 and wp == 0x12:  # WM_SYSKEYUP / VK_MENU
                    return 0
            if self.mode == "compact":
                if message == 0x21:  # WM_MOUSEACTIVATE
                    return 3  # MA_NOACTIVATE
                if message in (0x201, 0x203):  # WM_LBUTTONDOWN / WM_LBUTTONDBLCLK
                    if self.editing and self.rect and self.cursor:
                        point = w.POINT()
                        if self.cursor(c.byref(point)):
                            x, y, width, height = self.rect
                            edges = (
                                point.x < x + 16,
                                point.x >= x + width - 16,
                                point.y < y + 16,
                                point.y >= y + height - 16,
                            )
                            self.drag = (point.x, point.y, x, y, width, height, edges)
                            self.drag_cursor = (point.x, point.y)
                            self.last_input = perf_counter()
                    return 0
                if message == 0x20A:  # WM_MOUSEWHEEL
                    if self.editing:
                        self.wheel_delta += c.c_short(wp >> 16).value
                        self.last_input = perf_counter()
                    return 0
                if message in (0x204, 0x206, 0x207, 0x209, 0x20B, 0x20D):
                    return 1 if message in (0x20B, 0x20D) else 0
            return capture.def_subclass(hwnd, message, wp, lp)

        self.mouse_handler, _ = capture.install_subclass(handler, 1, *targets)

    def apply_window_mode(self, mode, editing=False):
        self.mode = mode
        self.editing = editing and mode == "compact"
        if not self.editing:
            self.drag = None
            self.wheel_delta = 0
        self.apply_opacity()
        self.apply_affinity()
        want_topmost = True if mode == "compact" else bool(self.settings.get("expanded_topmost", True))
        if self.master is not None:
            try:
                self.master.wm_attributes("-topmost", want_topmost)
            except tk.TclError:
                pass
        if self.hwnd and self.get_style and self.set_style and self.position:
            cur_win = self.get_style(self.hwnd, -16)
            wanted_win = compact_window_style(cur_win) if mode == "compact" else expanded_window_style(cur_win)
            if cur_win != wanted_win:
                self.set_style(self.hwnd, -16, wanted_win)
            current = self.get_style(self.hwnd, -20)
            if mode == "compact":
                wanted = compact_style(current, self.editing)
                insert_after = HWND_TOPMOST
            else:
                wanted = expanded_style(current, want_topmost)
                insert_after = HWND_TOPMOST if want_topmost else HWND_NOTOPMOST
            if current != wanted:
                self.set_style(self.hwnd, -20, wanted)
            apply_window_chrome(
                self.hwnd, C.name == "dark",
                caption_hex=C.PANEL,
                corner=DWMWCP_DONOTROUND if mode == "compact" else DWMWCP_DEFAULT,
            )
            self.position(self.hwnd, insert_after, 0, 0, 0, 0,
                          SWP_NOMOVE | SWP_NOSIZE | SWP_FRAMECHANGED | NO_ACTIVATE_POS)
        if mode == "compact":
            if self.handle.shown and self.handle.hwnd:
                self.handle.ensure_topmost(force=True)
        else:
            self.overlap = False
            self.rect = None
            self.handle.hide()

    def ensure_topmost(self, game_hwnd=None, force=False):
        if self.mode != "compact" or self.minimized or not self.hwnd or not self.position:
            return False
        handle_hwnd = self.handle.hwnd if (self.handle.shown and self.handle.hwnd) else None
        if not force:
            get_win = getattr(capture, "get_window", None)
            if not needs_topmost_raise(
                self.hwnd, handle_hwnd, game_hwnd,
                get_style=self.get_style, get_window_fn=get_win,
            ):
                return False
        if self.get_style and self.set_style:
            cur = self.get_style(self.hwnd, -20)
            wanted = compact_style(cur, self.editing)
            if cur != wanted:
                self.set_style(self.hwnd, -20, wanted)
        self.position(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                      SWP_NOMOVE | SWP_NOSIZE | NO_ACTIVATE_POS)
        if self.handle.shown and self.handle.hwnd:
            self.handle.ensure_topmost(force=True)
        return True

    def apply_opacity(self):
        target = self.settings["opacity"] if self.mode == "compact" else 1.0
        if self.opacity != target and self.master is not None:
            try:
                self.master.wm_attributes("-alpha", target)
            except tk.TclError:
                pass
            self.opacity = target

    def apply_affinity(self):
        want = bool(self.settings.get("exclude_capture", True))
        if self.hwnd and self.set_affinity and self.affinity != want:
            self.affinity = want
            ok = bool(self.set_affinity(self.hwnd, 0x11 if want else 0))
            self.affinity_error = not ok
            if not ok:
                logging.warning("主窗口设置对截屏隐身失败 (want=%s, err=%s)", want, c.get_last_error())

    def poll_handle_actions(self):
        for action in self.handle.drain_actions():
            if self.on_handle_action is not None:
                self.on_handle_action(action)

    def set_editing(self, editing, now):
        self.last_input = now
        self.apply_window_mode("compact", editing=editing)
        if self.rect:
            self.handle.show_at(self.rect, self.editing, self.settings["opacity"],
                                self.settings.get("exclude_capture", True), force_top=True)
        self.changed()

    def screen_bounds(self, point=None, rect=None, work_area=False):
        """Return the (x, y, w, h) bounds of the monitor containing `point`/`rect` (never outside screen)."""
        if sys.platform == "win32":
            try:
                if point is not None:
                    px, py = int(point[0]), int(point[1])
                    probe = w.RECT(px, py, px + 1, py + 1)
                elif rect is not None:
                    rx, ry, rw, rh = (int(v) for v in rect)
                    probe = w.RECT(rx, ry, rx + max(1, rw), ry + max(1, rh))
                else:
                    probe = w.RECT(0, 0, 1, 1)
                hmon = capture.monitor_from_rect(c.byref(probe), 2)  # MONITOR_DEFAULTTONEAREST
                info = capture.MONITORINFO(cbSize=c.sizeof(capture.MONITORINFO))
                if hmon and capture.get_monitor_info(hmon, c.byref(info)):
                    box = info.rcWork if work_area else info.rcMonitor
                    if box.right > box.left and box.bottom > box.top:
                        return box.left, box.top, box.right - box.left, box.bottom - box.top
                    mon = info.rcMonitor
                    if mon.right > mon.left and mon.bottom > mon.top:
                        return mon.left, mon.top, mon.right - mon.left, mon.bottom - mon.top
            except (OSError, AttributeError):
                pass
        if self.master is not None:
            try:
                return 0, 0, max(1, self.master.winfo_screenwidth()), max(1, self.master.winfo_screenheight())
            except tk.TclError:
                pass
        if sys.platform == "win32":
            return 0, 0, max(1, capture.user.GetSystemMetrics(0)), max(1, capture.user.GetSystemMetrics(1))
        return 0, 0, 1920, 1080

    def compute_compact_rect(self, snapshot):
        hwnd, previous_client, roi = snapshot
        cfg = self.settings
        client = capture.window_client(hwnd) if hwnd else None
        self.client = client
        w_val = min(600, max(160, cfg["w"] or 600))
        h_val = min(600, max(160, cfg["h"] or 600))
        if client:
            screen = self.screen_bounds(rect=client)
            work = monitor_work_area(hwnd)
            if work and client == screen:
                work = None  # 全屏游戏覆盖整屏时允许贴底边放置
            raw = (*relative_to_screen((cfg["x"], cfg["y"]), screen), w_val, h_val)
            rect = clamp_rect(raw, screen, work) or clamp_rect(raw, screen)
            if roi and previous_client and previous_client[2:] == client[2:]:
                roi = (roi[0] + client[0] - previous_client[0],
                       roi[1] + client[1] - previous_client[1], *roi[2:])
            else:
                roi = None
            self.overlap = intersects_roi(rect, roi) and (not cfg["exclude_capture"] or self.affinity_error)
            return rect
        self.overlap = False
        dx, dy = cfg.get("desktop_x"), cfg.get("desktop_y")
        probe_rect = None
        if dx is not None and dy is not None:
            probe_rect = (int(dx), int(dy), w_val, h_val)
        elif self.master is not None:
            try:
                if self.master.winfo_width() > 1:
                    probe_rect = (self.master.winfo_rootx(), self.master.winfo_rooty(),
                                  self.master.winfo_width(), self.master.winfo_height())
            except tk.TclError:
                pass
        bounds = self.screen_bounds(rect=probe_rect, work_area=True)
        if dx is None:
            dx = bounds[0] + max(0, bounds[2] - w_val)
        if dy is None:
            dy = bounds[1]
        return clamp_rect((int(dx), int(dy), w_val, h_val), bounds)

    def sync_compact_geometry(self, now, snapshot):
        if self.mode != "compact":
            return
        hwnd = snapshot[0]
        if hwnd != self.shown_game:
            self.shown_game = hwnd
            if hwnd:
                self.hotkey_hint_until = now + 5
        fg_changed = False
        if sys.platform == "win32" and hasattr(capture, "foreground"):
            fg = capture.foreground()
            fg_changed = fg != self._last_foreground
            self._last_foreground = fg
        timed_out = False
        if self.editing and now - self.last_input >= 60:
            self.set_editing(False, now)
            timed_out = True
        self.edit_input(now)
        self.apply_opacity()
        self.apply_affinity()
        rect = self.compute_compact_rect(snapshot)
        moved = rect != self.rect
        if moved:
            self.rect = rect
            if self.hwnd and self.position:
                insert_after = HWND_TOPMOST
                self.position(self.hwnd, insert_after, *rect, NO_ACTIVATE_POS)
            elif self.master is not None:
                self.master.geometry(f"{rect[2]}x{rect[3]}+{rect[0]}+{rect[1]}")
        self.handle.show_at(rect, self.editing, self.settings["opacity"],
                            self.settings.get("exclude_capture", True),
                            force_top=(moved or timed_out or fg_changed))
        if not moved:
            self.ensure_topmost(hwnd, force=fg_changed)

    def edit_input(self, now):
        steps = int(self.wheel_delta / 120)
        if steps:
            self.wheel_delta -= steps * 120
            self.settings["opacity"] = round(min(1, max(.3, self.settings["opacity"] + steps * .05)), 2)
            self.last_input = now
            self.changed()
        if not self.drag or not self.cursor:
            return
        if not capture._key_state(1) & 0x8000:
            self.drag = None
            return
        point = w.POINT()
        if not self.cursor(c.byref(point)):
            return
        if self.drag_cursor != (point.x, point.y):
            self.drag_cursor = (point.x, point.y)
            self.last_input = now
        x0, y0, rx0, ry0, width, height, edges = self.drag
        dx, dy = point.x - x0, point.y - y0
        bounds = self.screen_bounds(point=(point.x, point.y), work_area=not self.client)
        if any(edges):
            rect = resize_rect_edges((rx0, ry0, width, height), edges, dx, dy, bounds=bounds)
        else:
            rect = clamp_rect((rx0 + dx, ry0 + dy, width, height), bounds)
        if rect != self.rect:
            if self.client:
                self.settings["x"], self.settings["y"] = screen_to_relative(rect[:2], bounds)
            else:
                self.settings["desktop_x"], self.settings["desktop_y"] = int(rect[0]), int(rect[1])
            self.settings["w"], self.settings["h"] = (max(160, int(size)) for size in rect[2:])
            self.changed()

    def shortcut_reminder(self, now):
        if self.mode == "compact" and (now < self.hotkey_hint_until or self.settings.get("hotkey_footer", True)):
            return hotkey_hint(self.settings), now < self.hotkey_hint_until
        return "", False

    def minimize(self):
        self.handle.hide()
        self.minimized = True
        if self.hwnd:
            capture.show_window_async(self.hwnd, 6)  # SW_MINIMIZE（异步，避免重入 Tk 闪退）

    def restore(self):
        self.minimized = False
        if self.hwnd:
            capture.show_window_async(self.hwnd, 9)  # SW_RESTORE
