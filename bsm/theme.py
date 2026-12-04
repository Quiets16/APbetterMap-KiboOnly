"""界面配色与 Windows 原生窗体外观：Win11 Fluent 深色 / 浅色两套调色板，支持跟随系统与运行时热切换。

各模块用 `C.PANEL` 这种方式取色（不要 `from .theme import PANEL`，那样切换后拿不到新颜色）。
切换时 `recolor()` 会把已创建的 Tk 控件和画布元素按“旧颜色 -> 新颜色”原地改色。
"""
import ctypes as c
from ctypes import wintypes as w
import sys
from types import SimpleNamespace
from tkinter import ttk

from . import capture

PALETTES = {
    "dark": {
        "PANEL": "#202020", "TEXT": "#F2F2F2", "MUTED": "#A6A6A6", "ACCENT": "#60CDFF",
        "FIELD": "#2B2B2B", "FIELD_ALT": "#252525", "BORDER": "#383838", "BORDER_STRONG": "#4A4A4A",
        "STATUS": "#1C1C1C", "CANVAS": "#181818",
        "HOVER": "#343434", "SELECTED": "#313A44", "SEGMENT_ON": "#2F3B47", "ACCENT_TEXT": "#76D4FF",
        "ON": "#5CC7FA", "OFF": "#4E4E4E", "KNOB": "#0A1923", "KNOB_OFF": "#D6D6D6",
        "ON_FILL": "#1E4D6B", "ON_HOVER": "#265E82", "ON_TEXT": "#F5FAFF",
        "PRIMARY_HOVER": "#7CD8FF", "PRIMARY_TEXT": "#091922",
        "DANGER": "#442726", "DANGER_HOVER": "#592F2D", "DANGER_TEXT": "#FF99A4",
        "SUCCESS": "#6CCB5F", "WARNING": "#F7B955", "OFF_DOT": "#8B8B8B",
        "THUMB": "#545454", "THUMB_ACTIVE": "#7E7E7E", "HINT": "#7A7A7A", "OK_RING": "#264726",
        "SCALE_BG": (32, 32, 32, 224), "SCALE_TEXT": "#F3F3F3",
        "GROUPS": {"传送": "#60CDFF", "收集": "#F7B955", "玩法": "#C1A7F8", "生物": "#F0A0C8",
                   "首领": "#FF8F86", "任务": "#D5BB9C"},
    },
    "light": {
        "PANEL": "#F3F3F3", "TEXT": "#1A1A1A", "MUTED": "#5F5F5F", "ACCENT": "#0067C0",
        "FIELD": "#FFFFFF", "FIELD_ALT": "#F9F9F9", "BORDER": "#DFDFDF", "BORDER_STRONG": "#C7C7C7",
        "STATUS": "#ECECEC", "CANVAS": "#E6E6E6",
        "HOVER": "#EAEAEA", "SELECTED": "#E4F0FA", "SEGMENT_ON": "#FCFCFC", "ACCENT_TEXT": "#005A9E",
        "ON": "#0066BE", "OFF": "#8E8E8E", "KNOB": "#FCFDFF", "KNOB_OFF": "#5A5A5A",
        "ON_FILL": "#0065BC", "ON_HOVER": "#1472C2", "ON_TEXT": "#FDFEFF",
        "PRIMARY_HOVER": "#1874C5", "PRIMARY_TEXT": "#FEFEFE",
        "DANGER": "#FDE7E9", "DANGER_HOVER": "#F9D1D5", "DANGER_TEXT": "#C42B1C",
        "SUCCESS": "#0F7B0F", "WARNING": "#9D5D00", "OFF_DOT": "#7A7A7A",
        "THUMB": "#BEBEBE", "THUMB_ACTIVE": "#8C8C8C", "HINT": "#8A8A8A", "OK_RING": "#C5E7C5",
        "SCALE_BG": (255, 255, 255, 232), "SCALE_TEXT": "#1A1A1A",
        "GROUPS": {"传送": "#0067C0", "收集": "#9D5D00", "玩法": "#6C4BC2", "生物": "#B23F78",
                   "首领": "#C42B1C", "任务": "#8A6A45"},
    },
}

C = SimpleNamespace(name="dark", **PALETTES["dark"])

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_CAPTION_COLOR = 35
DWMWCP_DEFAULT = 0
DWMWCP_DONOTROUND = 1
DWMWCP_ROUND = 2
DWMWCP_ROUNDSMALL = 3


def detect_windows_theme():
    """读取 Windows 系统应用深/浅模式（AppsUseLightTheme）；异常或非 Windows 回退深色。"""
    if sys.platform != "win32":
        return "dark"
    try:
        import winreg
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return "light" if int(value) == 1 else "dark"
    except (OSError, ValueError, TypeError, ImportError):
        return "dark"


def resolve_palette(name):
    """把 'system' / 'dark' / 'light' 解析为实际调色板名。"""
    if name == "system":
        return detect_windows_theme()
    return name if name in PALETTES else "dark"


def set_palette(name):
    """切换当前调色板；返回 {旧颜色(小写): 新颜色}，供 recolor 用。"""
    resolved = resolve_palette(name)
    old = PALETTES[C.name]
    new = PALETTES[resolved]
    mapping = {}
    for key, value in old.items():
        if isinstance(value, str) and isinstance(new[key], str):
            mapping.setdefault(value.lower(), new[key])
    for group, value in old["GROUPS"].items():
        mapping.setdefault(value.lower(), new["GROUPS"][group])
    C.__dict__.update(new)
    C.name = resolved
    return mapping


_OPTIONS = ("background", "foreground", "highlightbackground", "highlightcolor", "insertbackground",
            "selectbackground", "selectforeground", "activebackground", "activeforeground")


def recolor(widget, mapping):
    """递归把控件和画布元素的颜色按 mapping 替换；自绘控件调用 paint() 重画。"""
    for option in _OPTIONS:
        try:
            value = str(widget.cget(option)).lower()
        except Exception:  # noqa: BLE001 — 不是每个控件都有这些选项
            continue
        if value in mapping:
            widget.configure(**{option: mapping[value]})
    if widget.winfo_class() == "Canvas":
        for item in widget.find_all():
            for option in ("fill", "outline"):
                try:
                    value = str(widget.itemcget(item, option)).lower()
                except Exception:  # noqa: BLE001 — 图片元素没有 fill/outline
                    continue
                if value in mapping and "fixed-color" not in widget.gettags(item):
                    widget.itemconfigure(item, **{option: mapping[value]})
    paint = getattr(widget, "paint", None)
    if callable(paint):
        paint()
    for child in widget.winfo_children():
        recolor(child, mapping)


def _hex_to_colorref(color_hex):
    raw = str(color_hex or "").lstrip("#")
    if len(raw) != 6:
        return None
    r, g, b = int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
    return (b << 16) | (g << 8) | r


def dark_title(hwnd, enabled=True):
    if not hwnd or not hasattr(capture, "dwm_set_window_attribute"):
        return
    value = w.BOOL(bool(enabled))
    if capture.dwm_set_window_attribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, c.byref(value), c.sizeof(value)):
        capture.dwm_set_window_attribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE_OLD, c.byref(value), c.sizeof(value))


def apply_window_chrome(hwnd, dark=None, *, caption_hex=None, corner=None):
    """同步 Windows 10/11 原生标题栏深浅模式、Win11 标题栏融色与圆角偏好。"""
    if not hwnd or not hasattr(capture, "dwm_set_window_attribute"):
        return
    is_dark = (C.name == "dark") if dark is None else bool(dark)
    try:
        dark_title(hwnd, is_dark)
        color_ref = _hex_to_colorref(C.PANEL if caption_hex is None else caption_hex)
        if color_ref is not None:
            cap_val = w.DWORD(color_ref)
            capture.dwm_set_window_attribute(hwnd, DWMWA_CAPTION_COLOR, c.byref(cap_val), c.sizeof(cap_val))
        if corner is not None:
            corner_val = w.DWORD(int(corner))
            capture.dwm_set_window_attribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE,
                                             c.byref(corner_val), c.sizeof(corner_val))
    except (OSError, AttributeError, TypeError):
        pass


def set_noactivate(hwnd, enabled):
    style = capture.get_window_long(hwnd, -20)
    flag = 0x08000000
    capture.set_window_long(hwnd, -20, style | flag if enabled else style & ~flag)
    return bool(style & flag)


def apply_theme(root):
    root.configure(background=C.PANEL)
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=C.PANEL, foreground=C.TEXT, fieldbackground=C.FIELD,
                    bordercolor=C.BORDER, lightcolor=C.PANEL, darkcolor=C.PANEL,
                    insertcolor=C.TEXT, font=("Microsoft YaHei UI", 10))
    style.configure("TButton", padding=(9, 4))
    style.configure("TEntry", fieldbackground=C.FIELD, foreground=C.TEXT,
                    bordercolor=C.BORDER, lightcolor=C.BORDER, darkcolor=C.BORDER,
                    insertcolor=C.TEXT, padding=(6, 4))
    style.map("TEntry",
              fieldbackground=[("readonly", C.FIELD_ALT)],
              bordercolor=[("focus", C.ACCENT)])
    style.configure("Muted.TLabel", foreground=C.MUTED)
    style.configure("Card.TFrame", background=C.FIELD, bordercolor=C.BORDER, relief="solid", borderwidth=1)
    style.configure("Title.TLabel", foreground=C.TEXT, font=("Microsoft YaHei UI", 10, "bold"))
    style.configure("Status.TLabel", background=C.STATUS, foreground=C.MUTED, font=("Microsoft YaHei UI", 9))
    style.configure("Card.TLabel", background=C.FIELD)
    style.configure("TProgressbar", background=C.ACCENT, troughcolor=C.FIELD_ALT, bordercolor=C.BORDER,
                    lightcolor=C.ACCENT, darkcolor=C.ACCENT)
    style.map("TButton", background=[("active", C.HOVER)])
