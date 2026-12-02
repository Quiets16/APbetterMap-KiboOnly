"""无边框展开态窗口位置校验、标题栏拖拽与八方向边缘调尺寸。"""
import ctypes
from ctypes import wintypes as w
import re
import tkinter as tk

from . import capture, widgets
from .overlay import resize_rect_edges


def geometry_on_screen(geometry):
    """上次保存的窗口位置是否还在某块显示器上（副屏拔掉后窗口会开在看不见的地方）。"""
    match = re.fullmatch(r"(\d+)x(\d+)([+-]-?\d+)([+-]-?\d+)", str(geometry).strip())
    if not match:
        return False
    width, height = int(match[1]), int(match[2])
    x = int(match[3].replace("+-", "-").lstrip("+"))
    y = int(match[4].replace("+-", "-").lstrip("+"))
    if match[3].startswith("-") and not match[3].startswith("+"):
        return True  # 从右边缘算起的位置（默认值），交给系统处理
    rect = w.RECT(x + 40, y + 10, x + min(width, 200), y + min(height, 60))
    try:
        return bool(capture.monitor_from_rect(ctypes.byref(rect), 0))  # MONITOR_DEFAULTTONULL
    except (AttributeError, OSError):
        return True


class WindowChromeMixin:
    """展开态无边框窗口的拖动、默认尺寸自适应与八方向调尺寸。"""

    def _fit_default_geometry(self):
        self.root.update_idletasks()
        bar_h = max((widget.winfo_reqheight() for widget in self._toolbar_widgets), default=30) + round(12 * widgets.SCALE)
        need_h = (max(self.topbar.winfo_reqheight(), bar_h)
                  + self.top_sep.winfo_reqheight()
                  + self.status_bar.winfo_reqheight()
                  + self.tab_bar.winfo_reqheight()
                  + self.settings_body.winfo_reqheight()
                  + round(32 * widgets.SCALE))
        need_w = max(980, round(960 * min(widgets.SCALE, 1.3)))
        sw = max(640, self.root.winfo_screenwidth() - 60)
        sh = max(480, self.root.winfo_screenheight() - 60)
        width = min(sw, max(980, need_w))
        height = min(sh, max(760, need_h))
        x = max(0, min(80, sw - width))
        y = max(0, min(60, sh - height))
        self.expanded_geometry = f"{width}x{height}+{x}+{y}"
        self.root.geometry(self.expanded_geometry)

    def _start_window_drag(self, event):
        if self.mode == "expanded":
            self._win_drag = (event.x_root, event.y_root, self.root.winfo_x(), self.root.winfo_y())

    def _drag_window(self, event):
        if not self._win_drag or self.mode != "expanded":
            return
        x0, y0, wx, wy = self._win_drag
        nx, ny = wx + (event.x_root - x0), wy + (event.y_root - y0)
        width, height = self.root.winfo_width(), self.root.winfo_height()
        self.expanded_geometry = f"{width}x{height}+{nx}+{ny}"
        self.root.geometry(f"+{nx}+{ny}")

    def _end_window_drag(self, _):
        self._win_drag = None

    def _install_edge_resize(self):
        tag = "WinEdge"
        self.root.bind_class(tag, "<Motion>", self._edge_motion)
        self.root.bind_class(tag, "<ButtonPress-1>", self._edge_press)
        self.root.bind_class(tag, "<B1-Motion>", self._edge_drag)
        self.root.bind_class(tag, "<ButtonRelease-1>", self._edge_release)

        def attach(widget):
            tags = widget.bindtags()
            if tag not in tags:
                widget.bindtags((tag, *tags))
            for child in widget.winfo_children():
                attach(child)

        attach(self.root)

    def _edge_dirs(self, x_root, y_root, widget=None):
        if self.mode != "expanded":
            return (False, False, False, False)
        if widget is getattr(self, "resize_grip", None):
            return (False, True, False, True)
        ww, wh = self.root.winfo_width(), self.root.winfo_height()
        if ww <= 1 or wh <= 1:
            return (False, False, False, False)
        rx = x_root - self.root.winfo_rootx()
        ry = y_root - self.root.winfo_rooty()
        m = max(5, round(5 * widgets.SCALE))
        tm = max(4, round(4 * widgets.SCALE))
        cm = max(12, round(12 * widgets.SCALE))
        if not (rx < m or rx >= ww - m or ry < tm or ry >= wh - m):
            return (False, False, False, False)
        on_tb = ry < tm or ry >= wh - m
        on_lr = rx < m or rx >= ww - m
        left = rx < (cm if on_tb else m)
        right = (not left) and rx >= ww - (cm if on_tb else m)
        top = ry < (cm if on_lr else tm)
        bottom = (not top) and ry >= wh - (cm if on_lr else m)
        return (left, right, top, bottom)

    @staticmethod
    def _edge_cursor(dirs):
        left, right, top, bottom = dirs
        if (left and top) or (right and bottom):
            return "size_nw_se"
        if (right and top) or (left and bottom):
            return "size_ne_sw"
        if left or right:
            return "size_we"
        if top or bottom:
            return "size_ns"
        return None

    def _apply_edge_cursor(self, widget, cursor):
        saved = self._edge_cursor_restore
        if saved is not None:
            old_w, old_c = saved
            if old_w is widget and cursor is not None:
                try:
                    if widget.cget("cursor") != cursor:
                        widget.configure(cursor=cursor)
                except tk.TclError:
                    pass
                return
            try:
                old_w.configure(cursor=old_c)
            except tk.TclError:
                pass
            self._edge_cursor_restore = None
        if cursor is not None and widget is not None:
            try:
                orig = widget.cget("cursor")
                self._edge_cursor_restore = (widget, orig)
                if orig != cursor:
                    widget.configure(cursor=cursor)
            except tk.TclError:
                self._edge_cursor_restore = None

    def _edge_motion(self, event):
        if self._win_resize is not None:
            return
        dirs = self._edge_dirs(event.x_root, event.y_root, event.widget)
        self._apply_edge_cursor(event.widget, self._edge_cursor(dirs))

    def _edge_press(self, event):
        dirs = self._edge_dirs(event.x_root, event.y_root, event.widget)
        if not any(dirs):
            return
        self._win_drag = None
        self._win_resize = (
            dirs, event.x_root, event.y_root,
            self.root.winfo_x(), self.root.winfo_y(),
            self.root.winfo_width(), self.root.winfo_height(),
        )
        self._apply_edge_cursor(event.widget, self._edge_cursor(dirs))
        return "break"

    def _edge_drag(self, event):
        if not self._win_resize or self.mode != "expanded":
            return
        dirs, x0, y0, wx, wy, ww, wh = self._win_resize
        nx, ny, nw, nh = resize_rect_edges(
            (wx, wy, ww, wh), dirs, event.x_root - x0, event.y_root - y0,
            min_size=self.root.minsize(), max_size=(10000, 10000), bounds=None,
        )
        self.expanded_geometry = f"{nw}x{nh}+{nx}+{ny}"
        self.root.geometry(self.expanded_geometry)
        return "break"

    def _edge_release(self, event):
        if self._win_resize is not None:
            self._win_resize = None
            self._edge_motion(event)
            return "break"
