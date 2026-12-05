"""展开态窗口位置校验与默认尺寸自适应（窗口标题栏与八方向缩放由 Windows 原生框体承接）。"""
import ctypes
from ctypes import wintypes as w
import logging
import re
import sys

from . import capture, widgets

_SWP_SHOWWINDOW = 0x0040
_SWP_FRAMECHANGED = 0x0020
_HWND_TOPMOST = -1
_HWND_NOTOPMOST = -2


def _parse_geometry(geometry):
    match = re.fullmatch(r"(\d+)x(\d+)([+-]-?\d+)([+-]-?\d+)", str(geometry).strip())
    if not match:
        return None
    width, height = int(match[1]), int(match[2])
    x = int(match[3].replace("+-", "-").lstrip("+"))
    y = int(match[4].replace("+-", "-").lstrip("+"))
    return width, height, x, y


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
    """展开态原生窗口居中定位与内容自适应尺寸计算。"""

    def _ideal_expanded_size(self):
        self.root.update_idletasks()
        scale = widgets.SCALE
        bar_h = max((widget.winfo_reqheight() for widget in self._toolbar_widgets), default=28) + round(14 * scale)
        chrome_h = (max(self.topbar.winfo_reqheight(), bar_h)
                    + self.top_sep.winfo_reqheight()
                    + max(self.status_bar.winfo_reqheight(), round(32 * scale))
                    + max(self.tab_bar.winfo_reqheight(), round(32 * scale))
                    + round(28 * scale))
        settings_h = self.settings_body.winfo_reqheight() + round(10 * scale)
        sweep_min_h = sum(
            child.winfo_reqheight()
            for child in self.sweep_tab.winfo_children()
            if child is not getattr(self, "sweep_list", None)
        ) + round(widgets.ROW_HEIGHT * 5.2) + round(44 * scale)
        need_h = chrome_h + max(settings_h, sweep_min_h)
        sidebar_px = round(getattr(self, "sidebar_width", 324) * scale)
        need_w = max(round(980 * min(scale, 1.25)), sidebar_px + max(round(620 * scale), round(need_h * 0.78)))
        return need_w, need_h

    def _compute_centered_geometry(self, min_w=None, min_h=None):
        need_w, need_h = self._ideal_expanded_size()
        if min_w is not None:
            need_w = max(need_w, int(min_w))
        if min_h is not None:
            need_h = max(need_h, int(min_h))
        bounds = self.overlay.screen_bounds(work_area=True) if hasattr(self, "overlay") else None
        if bounds is not None:
            wx, wy, ww, wh = bounds
        else:
            wx, wy = 0, 0
            ww = max(640, self.root.winfo_screenwidth())
            wh = max(480, self.root.winfo_screenheight() - 48)
        frame_w = round(16 * widgets.SCALE)
        frame_h = round(42 * widgets.SCALE)  # 为 Windows 原生标题栏与底边留白
        max_w = max(640, ww - frame_w - 24)
        max_h = max(480, wh - frame_h - 24)
        width = min(max_w, max(960, need_w))
        height = min(max_h, max(720, need_h))
        x = wx + max(0, (ww - (width + frame_w)) // 2)
        y = wy + max(0, (wh - (height + frame_h)) // 2)
        return f"{width}x{height}+{x}+{y}", (width, height)

    def _fit_default_geometry(self):
        geom, _ = self._compute_centered_geometry()
        self.expanded_geometry = geom
        self.root.geometry(self.expanded_geometry)

    def _center_expanded_geometry(self):
        """展开主窗时置于屏幕中央，并保证窗口大小能完整展示侧栏全部信息。"""
        geom, _ = self._compute_centered_geometry()
        self.expanded_geometry = geom
        return geom

    def _apply_centered_expanded_geometry(self):
        """将展开主窗应用到工作区正中（规避 Win32 原地改样式后 Tkinter 忽略 +x+y 坐标的已知问题）。"""
        geom = self._center_expanded_geometry()
        self.root.geometry(geom)
        parsed = _parse_geometry(geom)
        if parsed is None or sys.platform != "win32":
            return
        hwnd = getattr(getattr(self, "overlay", None), "hwnd", None)
        if not hwnd:
            return
        width, height, x, y = parsed
        try:
            self.root.update_idletasks()
            style = capture.get_window_long(hwnd, -16)
            ex_style = capture.get_window_long(hwnd, -20)
            rect = w.RECT(0, 0, width, height)
            ctypes.windll.user32.AdjustWindowRectEx(ctypes.byref(rect), style, False, ex_style)
            outer_w = max(width, rect.right - rect.left)
            outer_h = max(height, rect.bottom - rect.top)
            bounds = self.overlay.screen_bounds(work_area=True)
            if bounds is not None:
                wx, wy, ww, wh = bounds
                outer_x = wx + max(0, (ww - outer_w) // 2)
                outer_y = wy + max(0, (wh - outer_h) // 2)
            else:
                outer_x, outer_y = x, y
            want_top = bool(self.overlay.settings.get("expanded_topmost", True))
            insert_after = _HWND_TOPMOST if want_top else _HWND_NOTOPMOST
            capture.set_window_pos(
                hwnd, insert_after, outer_x, outer_y, outer_w, outer_h,
                _SWP_FRAMECHANGED | _SWP_SHOWWINDOW,
            )
            self.expanded_geometry = f"{width}x{height}+{outer_x}+{outer_y}"
        except (OSError, AttributeError, ValueError):
            logging.warning("应用展开主窗居中几何布局失败", exc_info=True)
