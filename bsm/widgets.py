"""Windows 11 Fluent 风格基础控件库与侧栏列表组件。"""
from dataclasses import dataclass
import tkinter as tk
from tkinter import font, ttk
from weakref import WeakKeyDictionary

from PIL import Image, ImageDraw, ImageTk

from .theme import C

ROW_HEIGHT = 32
SCALE = 1.0  # 界面缩放比例（Windows 显示缩放 150% 时约为 1.5），由 set_scale() 在建界面前设置
_FONT_CACHE = WeakKeyDictionary()
_SHAPE_CACHE = WeakKeyDictionary()
PROMPT_WINDOW_STATES = frozenset({"未找到游戏", "已选窗口已关闭", "目标窗口不可见"})


def _shared_font(widget, spec=None):
    spec = FONT if spec is None else spec
    root = widget.winfo_toplevel()
    cache = _FONT_CACHE.get(root)
    if cache is None:
        cache = {}
        _FONT_CACHE[root] = cache
    cached = cache.get(spec)
    if cached is None:
        cached = font.Font(root, font=spec)
        cache[spec] = cached
    return cached


def set_scale(value):
    """按系统缩放放大控件的像素尺寸；字体本身已由 Tk 按 DPI 缩放。"""
    global SCALE, ROW_HEIGHT
    SCALE = max(1.0, min(float(value), 3.0))
    ROW_HEIGHT = round(32 * SCALE)


def px(value):
    return value * SCALE


FONT = ("Microsoft YaHei UI", 9)


@dataclass(frozen=True)
class Row:
    label: str
    category: str = ""
    suffix: str = ""
    toggle: bool | None = None
    color: str | None = None  # None = 跟随主题文字色


def row_color(row):
    """行文字颜色：None 跟随主题文字色。"""
    return C.TEXT if row.color is None else row.color


def rounded(canvas, x1, y1, x2, y2, radius, **options):
    r = max(0.0, min(float(radius), (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    return canvas.create_polygon(*rounded_coords(x1, y1, x2, y2, r),
                                 smooth=True, splinesteps=16, **options)


def rounded_coords(x1, y1, x2, y2, r):
    return (x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
            x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1)


def _rgb(color_str, fallback=(32, 32, 32)):
    raw = str(color_str or "").strip().lstrip("#")
    if len(raw) == 6:
        try:
            return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
        except ValueError:
            pass
    return fallback


def _shape_photo(widget, key, builder):
    root = widget.winfo_toplevel()
    cache = _SHAPE_CACHE.get(root)
    if cache is None:
        cache = {}
        _SHAPE_CACHE[root] = cache
    photo = cache.get(key)
    if photo is None:
        if len(cache) > 320:
            cache.clear()
        photo = ImageTk.PhotoImage(builder(), master=root)
        cache[key] = photo
    return photo


def rounded_box_photo(widget, width, height, radius, fill, outline="", bg=None, border_w=1):
    """4x 超采样抗锯齿圆角矩形贴图，彻底消除 Tk GDI 多边形边框的圆角锯齿与割裂。"""
    w = max(4, int(round(width)))
    h = max(4, int(round(height)))
    r = max(0.0, min(float(radius), (w - 2) / 2.0, (h - 2) / 2.0))
    bg_hex = str(bg or fill or C.PANEL).lower()
    fill_hex = str(fill or "").lower()
    out_hex = str(outline or "").lower()
    bw = max(1, int(round(border_w))) if out_hex else 0
    key = ("box", w, h, round(r * 2), fill_hex, out_hex, bg_hex, bw)

    def _build():
        k = 4
        W, H = w * k, h * k
        img = Image.new("RGB", (W, H), _rgb(bg_hex))
        draw = ImageDraw.Draw(img)
        inset = max(1, round(0.5 * k))
        rad = round(r * k)
        fill_rgb = _rgb(fill_hex) if fill_hex else None
        out_rgb = _rgb(out_hex) if out_hex else None
        draw.rounded_rectangle(
            (inset, inset, W - 1 - inset, H - 1 - inset),
            radius=rad, fill=fill_rgb, outline=out_rgb, width=bw * k if out_rgb else 0,
        )
        return img.resize((w, h), Image.Resampling.LANCZOS)

    return _shape_photo(widget, key, _build)


def toggle_pill_photo(widget, width, height, on, hover, bg, track_fill, track_outline, knob_fill):
    """4x 超采样抗锯齿 Win11 ToggleSwitch 滑轨与圆形滑块。"""
    w = max(12, int(round(width)))
    h = max(8, int(round(height)))
    key = ("toggle", w, h, bool(on), bool(hover),
           str(bg).lower(), str(track_fill).lower(), str(track_outline).lower(), str(knob_fill).lower())

    def _build():
        k = 4
        W, H = w * k, h * k
        img = Image.new("RGB", (W, H), _rgb(bg))
        draw = ImageDraw.Draw(img)
        inset = round(0.5 * k)
        rad = (H - 2 * inset) // 2
        out_rgb = _rgb(track_outline) if track_outline else None
        draw.rounded_rectangle(
            (inset, inset, W - 1 - inset, H - 1 - inset),
            radius=rad, fill=_rgb(track_fill), outline=out_rgb,
            width=max(2, round(1.15 * k)) if out_rgb else 0,
        )
        mid_y = H / 2.0
        kr = (H * (0.31 if hover else 0.28))
        kx = (W - H / 2.0) if on else (H / 2.0)
        draw.ellipse((kx - kr, mid_y - kr, kx + kr, mid_y + kr), fill=_rgb(knob_fill))
        return img.resize((w, h), Image.Resampling.LANCZOS)

    return _shape_photo(widget, key, _build)


def status_dot_photo(widget, size, color, ring_color="", bg=None):
    """4x 超采样抗锯齿状态圆点（含可选柔光外环）。"""
    s = max(8, int(round(size)))
    key = ("dot", s, str(color).lower(), str(ring_color).lower(), str(bg or C.STATUS).lower())

    def _build():
        k = 4
        N = s * k
        img = Image.new("RGB", (N, N), _rgb(bg or C.STATUS))
        draw = ImageDraw.Draw(img)
        mid = N / 2.0
        if ring_color:
            rr = N * 0.44
            draw.ellipse((mid - rr, mid - rr, mid + rr, mid + rr),
                         outline=_rgb(ring_color), width=max(2, round(1.6 * k)))
        dr = N * 0.26
        draw.ellipse((mid - dr, mid - dr, mid + dr, mid + dr), fill=_rgb(color))
        return img.resize((s, s), Image.Resampling.LANCZOS)

    return _shape_photo(widget, key, _build)


def tooltip_coords(anchor_x, anchor_y, anchor_w, anchor_h, tip_w, tip_h, win_w, win_h, margin=4):
    """计算悬停提示坐标：下方空间不足时自动翻折到控件正上方，避免被窗口底边裁切。"""
    x = anchor_x + anchor_w // 2 - tip_w // 2
    x = max(margin, min(x, max(margin, win_w - tip_w - margin)))
    below_y = anchor_y + anchor_h + margin
    if win_h <= 1 or below_y + tip_h <= win_h - margin:
        y = below_y
    else:
        y = max(margin, anchor_y - tip_h - margin)
    return int(x), int(y)


class _TooltipMixin:
    """为自绘控件提供不抢焦点的窗内智能悬停提示。"""

    def _init_tooltip(self):
        self.tip = None
        self.tip_label = self.tip_job = None
        self.bind("<Unmap>", lambda _: self.hide_tip(), add="+")
        self.bind("<Destroy>", lambda _: self.hide_tip(), add="+")

    def _schedule_tip(self):
        self.hide_tip()
        if self.tip:
            self.tip_job = self.after(350, self.show_tip)

    def hide_tip(self):
        if self.tip_job is not None:
            try:
                self.after_cancel(self.tip_job)
            except tk.TclError:
                pass
            self.tip_job = None
        if self.tip_label is not None:
            try:
                self.tip_label.destroy()
            except tk.TclError:
                pass
            self.tip_label = None

    def show_tip(self):
        self.tip_job = None
        if not self.tip:
            return
        try:
            top = self.winfo_toplevel()
            label = self.tip_label = tk.Label(
                top, text=self.tip, bg=C.FIELD, fg=C.TEXT, font=FONT,
                padx=8, pady=3, highlightthickness=1, highlightbackground=C.BORDER_STRONG,
            )
            ax = self.winfo_rootx() - top.winfo_rootx()
            ay = self.winfo_rooty() - top.winfo_rooty()
            x, y = tooltip_coords(
                ax, ay, self.winfo_width(), self.winfo_height(),
                label.winfo_reqwidth(), label.winfo_reqheight(),
                top.winfo_width(), top.winfo_height(),
            )
            label.place(x=x, y=y)
            label.lift()
        except tk.TclError:
            self.hide_tip()


class Pill(_TooltipMixin, tk.Canvas):
    """Windows 11 Fluent 风格微圆角按钮（支持 subtle 工具栏纯图标样式）。"""

    def __init__(self, parent, command, text="", compact=False, kind="normal", background=None,
                 icon_image=None, subtle=False):
        super().__init__(parent, background=background or C.PANEL, highlightthickness=0,
                         height=round(px(26)), cursor="hand2", takefocus=True)
        self.command = command
        self.kind = kind
        self.subtle = subtle
        self.font = _shared_font(self)
        self.label, self.on, self.hover = text, False, False
        self.compact = compact
        self.icon_image = icon_image
        self._init_tooltip()
        self.bind("<Configure>", lambda _: self.paint())
        self.bind("<Enter>", lambda _: self.highlight(True))
        self.bind("<Leave>", lambda _: self.highlight(False))
        self.bind("<FocusIn>", lambda _: self.paint())
        self.bind("<FocusOut>", lambda _: self.paint())
        self.bind("<Unmap>", lambda _: self.highlight(False), add="+")
        for event in ("<Button-1>", "<space>", "<Return>"):
            self.bind(event, self.activate)
        self.update_label(text)

    def update_label(self, text, on=False):
        self.label, self.on = text, on
        text_w = self.font.measure(text) if text else 0
        icon_w = (self.icon_image.width() + (round(px(5)) if text else 0)) if self.icon_image is not None else 0
        min_w = round(px(30 if self.icon_image is not None and not text else 28))
        pad = round(px(14 if self.compact else 20))
        self.configure(width=max(min_w, text_w + icon_w + pad))
        self.paint()

    def highlight(self, hovered):
        self.hover = hovered
        self.paint()
        if hovered:
            self._schedule_tip()
        else:
            self.hide_tip()

    def activate(self, _):
        self.hide_tip()
        return self.command()

    def paint(self):
        width = self.winfo_width()
        if width <= 1:
            return
        self.delete("all")
        height = self.winfo_height()
        bg = str(self.cget("background"))
        outline = ""
        if self.on:
            fill, color = (C.ON_HOVER if self.hover else C.ON_FILL), C.ON_TEXT
        elif self.kind == "primary":
            fill, color = (C.PRIMARY_HOVER if self.hover else C.ACCENT), C.PRIMARY_TEXT
        elif self.kind == "danger":
            fill, color = (C.DANGER_HOVER if self.hover else C.DANGER), C.DANGER_TEXT
        elif self.subtle:
            fill = C.HOVER if self.hover else bg
            color = C.TEXT
            outline = C.BORDER if self.hover else ""
        else:
            fill, color = (C.HOVER if self.hover else C.FIELD), C.TEXT
            outline = C.BORDER_STRONG if self.hover else C.BORDER
        if self.focus_get() == self:
            outline = C.ACCENT
        if fill != bg or outline:
            self._bg_photo = rounded_box_photo(self, width, height, px(6), fill, outline, bg)
            self.create_image(0, 0, anchor="nw", image=self._bg_photo)
        if self.icon_image is not None:
            if self.label:
                text_w = self.font.measure(self.label)
                gap = round(px(5))
                total = self.icon_image.width() + gap + text_w
                x0 = (width - total) / 2
                self.create_image(x0 + self.icon_image.width() / 2, height / 2, image=self.icon_image)
                self.create_text(x0 + self.icon_image.width() + gap + text_w / 2, height / 2,
                                 text=self.label, fill=color, font=self.font)
            else:
                self.create_image(width / 2, height / 2, image=self.icon_image)
        else:
            self.create_text(width / 2, height / 2, text=self.label, fill=color, font=self.font)


class ToggleSwitch(_TooltipMixin, tk.Canvas):
    """Windows 11 设置风格左文字 + 右置拨动开关（ToggleSwitch）。"""

    def __init__(self, parent, command, text="", on=False, background=None, compact=False):
        bg = background or C.FIELD
        super().__init__(parent, background=bg, highlightthickness=0,
                         height=round(px(24)), cursor="hand2", takefocus=True)
        self.command = command
        self.label = self._clean_label(text)
        self.on = bool(on)
        self.hover = False
        self.compact = compact
        self.font = _shared_font(self)
        self._init_tooltip()
        self.bind("<Configure>", lambda _: self.paint())
        self.bind("<Enter>", lambda _: self._set_hover(True))
        self.bind("<Leave>", lambda _: self._set_hover(False))
        self.bind("<FocusIn>", lambda _: self.paint())
        self.bind("<FocusOut>", lambda _: self.paint())
        self.bind("<Unmap>", lambda _: self._set_hover(False), add="+")
        for event in ("<Button-1>", "<space>", "<Return>"):
            self.bind(event, self.activate)
        self._resize_natural()

    @staticmethod
    def _clean_label(text):
        raw = str(text or "")
        for prefix in ("● ", "○ "):
            if raw.startswith(prefix):
                return raw[len(prefix):]
        return raw

    def _resize_natural(self):
        text_w = self.font.measure(self.label) if self.label else 0
        track_w = round(px(36))
        gap = round(px(10)) if self.label else 0
        pad = round(px(10 if self.compact else 12))
        self.configure(width=text_w + track_w + gap + pad)

    def _set_hover(self, hovered):
        self.hover = hovered
        self.paint()
        if hovered:
            self._schedule_tip()
        else:
            self.hide_tip()

    def set_state(self, on):
        self.on = bool(on)
        self.paint()

    def update_label(self, text, on=None):
        cleaned = self._clean_label(text)
        changed_text = cleaned != self.label
        self.label = cleaned
        if on is not None:
            self.on = bool(on)
        if changed_text:
            self._resize_natural()
        self.paint()

    def activate(self, _):
        self.hide_tip()
        return self.command()

    def paint(self):
        width = self.winfo_width()
        if width <= 1:
            return
        height = self.winfo_height()
        self.delete("all")
        bg = str(self.cget("background"))
        row_fill = C.HOVER if self.hover else bg
        row_outline = C.ACCENT if self.focus_get() == self else ""
        if self.hover or row_outline:
            self._row_photo = rounded_box_photo(self, width, height, px(5), row_fill, row_outline, bg)
            self.create_image(0, 0, anchor="nw", image=self._row_photo)
        mid = height / 2.0
        track_w = round(px(34))
        track_h = round(px(16))
        right = width - round(px(4))
        left = right - track_w
        if self.label:
            avail = max(16, left - px(10))
            lbl = self.label
            if self.font.measure(lbl) > avail:
                while lbl and self.font.measure(lbl + "…") > avail:
                    lbl = lbl[:-1]
                lbl += "…"
            self.create_text(px(4), mid, text=lbl, fill=C.TEXT, font=self.font, anchor="w")
        if self.on:
            t_fill = C.PRIMARY_HOVER if self.hover else C.ON
            self._toggle_photo = toggle_pill_photo(
                self, track_w, track_h, True, self.hover, row_fill, t_fill, "", C.KNOB
            )
        else:
            t_out = C.TEXT if self.hover else C.OFF
            self._toggle_photo = toggle_pill_photo(
                self, track_w, track_h, False, self.hover, row_fill, C.FIELD_ALT, t_out, C.KNOB_OFF
            )
        self.create_image(left + track_w / 2.0, mid, image=self._toggle_photo)


class FluentProgressBar(tk.Canvas):
    """Windows 11 风格细进度条（默认强调蓝，满 100% 自动转绿色）。"""

    def __init__(self, parent, height=None, background=None):
        h = height or round(px(6))
        super().__init__(parent, background=background or C.FIELD, highlightthickness=0, height=h)
        self.ratio = 0.0
        self.bind("<Configure>", lambda _: self.paint())

    def set_progress(self, done, total):
        ratio = 0.0 if not total else max(0.0, min(1.0, float(done) / float(total)))
        if abs(ratio - self.ratio) > 1e-4:
            self.ratio = ratio
            self.paint()

    def paint(self):
        width = self.winfo_width()
        height = self.winfo_height()
        if width <= 1 or height <= 1:
            return
        self.delete("all")
        bar_h = min(height, max(4.0, px(5)))
        y1 = (height - bar_h) / 2.0
        y2 = y1 + bar_h
        r = bar_h / 2.0
        rounded(self, 0, y1, width, y2, r, fill=C.BORDER, outline="")
        if self.ratio > 0:
            fw = max(bar_h, width * self.ratio)
            fill = C.SUCCESS if self.ratio >= 0.999 else C.ACCENT
            rounded(self, 0, y1, min(width, fw), y2, r, fill=fill, outline="")


class FluentScrollbar(tk.Canvas):
    """Windows 11 细圆角垂直滚动条（未溢出时隐藏，悬停变粗变亮，支持拖拽与轨道翻页）。"""

    def __init__(self, parent, command, background=None):
        super().__init__(parent, background=background or C.PANEL, highlightthickness=0,
                         width=round(px(10)))
        self.command = command
        self.lo, self.hi = 0.0, 1.0
        self.hover = False
        self.drag = None
        self.bind("<Configure>", lambda _: self.paint())
        self.bind("<Enter>", lambda _: self._set_hover(True))
        self.bind("<Leave>", lambda _: self._set_hover(False))
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._motion)
        self.bind("<ButtonRelease-1>", self._release)

    def set(self, lo, hi):
        lo_f, hi_f = max(0.0, float(lo)), min(1.0, float(hi))
        if (lo_f, hi_f) != (self.lo, self.hi):
            self.lo, self.hi = lo_f, hi_f
            self.paint()

    def _set_hover(self, hovered):
        if hovered != self.hover:
            self.hover = hovered
            self.paint()

    def _bounds(self):
        height = self.winfo_height()
        if height <= 4 or (self.lo <= 0.001 and self.hi >= 0.999):
            return None
        span = max(0.01, self.hi - self.lo)
        thumb_h = max(round(px(26)), height * span)
        track = max(1.0, height - thumb_h)
        frac = self.lo / max(1e-6, 1.0 - span)
        top = max(0.0, min(track, track * frac))
        return top, top + thumb_h

    def _press(self, event):
        bounds = self._bounds()
        if bounds is None:
            return
        top, bottom = bounds
        if top <= event.y <= bottom:
            self.drag = (event.y, self.lo, bottom - top)
            self.paint()
        else:
            self.command("scroll", -1 if event.y < top else 1, "pages")

    def _motion(self, event):
        if self.drag is None:
            return
        y0, lo0, thumb_h = self.drag
        height = self.winfo_height()
        track = max(1.0, height - thumb_h)
        span = max(0.01, self.hi - self.lo)
        delta = (event.y - y0) / track * max(1e-6, 1.0 - span)
        target = max(0.0, min(1.0 - span, lo0 + delta))
        self.command("moveto", target)

    def _release(self, _):
        if self.drag is not None:
            self.drag = None
            self.paint()

    def paint(self):
        width, height = self.winfo_width(), self.winfo_height()
        if width <= 1 or height <= 1:
            return
        self.delete("all")
        bounds = self._bounds()
        if bounds is None:
            return
        top, bottom = bounds
        active = self.hover or self.drag is not None
        bar_w = px(6 if active else 3.5)
        x2 = width - px(2)
        rounded(self, x2 - bar_w, top + 2, x2, bottom - 2, bar_w / 2.0,
                fill=C.THUMB_ACTIVE if active else C.THUMB, outline="")


class ScrollFrame(tk.Frame):
    """带 Fluent 细滚动条与全区域滚轮支持的滚动容器。"""

    def __init__(self, parent, background=None):
        bg = background or C.PANEL
        super().__init__(parent, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0)
        self.scrollbar = FluentScrollbar(self, self.canvas.yview, background=bg)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.scrollbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.canvas, bg=bg)
        self._win_id = self.canvas.create_window(0, 0, anchor="nw", window=self.body)
        self.body.bind("<Configure>", self._sync_scrollregion)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self._mouse_inside = False
        self.bind("<Enter>", lambda _: self._set_inside(True))
        self.bind("<Leave>", lambda _: self._set_inside(False))
        self.canvas.bind("<MouseWheel>", self.on_mousewheel)
        self.body.bind("<MouseWheel>", self.on_mousewheel)

    def _sync_scrollregion(self, _=None):
        bbox = self.canvas.bbox("all")
        if bbox is not None:
            self.canvas.configure(scrollregion=bbox)

    def _on_canvas_configure(self, event):
        self.canvas.itemconfigure(self._win_id, width=event.width)
        self._sync_scrollregion()

    def _set_inside(self, inside):
        self._mouse_inside = inside

    def bind_wheel_children(self, widget=None):
        target = self.body if widget is None else widget
        target.bind("<MouseWheel>", self.on_mousewheel, add="+")
        for child in target.winfo_children():
            self.bind_wheel_children(child)

    def on_mousewheel(self, event):
        if self.canvas.winfo_viewable() and self.canvas.yview() != (0.0, 1.0):
            self.canvas.yview_scroll(-int(event.delta / 120) * 2, "units")
            return "break"


class DarkList(ttk.Frame):
    """Fluent 风格自绘列表：Win11 选中左竖指示条、行内拨动开关与细滚动条。"""

    def __init__(self, parent, on_click, image_for, on_toggle=None):
        super().__init__(parent)
        self.pack(fill="both", expand=True)
        self.rows = ()
        self.points = []
        self.selected = self.hover = None
        self.offset = 0
        self.on_click, self.image_for, self.on_toggle = on_click, image_for, on_toggle
        self.canvas = tk.Canvas(self, bg=C.FIELD, highlightthickness=0, takefocus=True)
        self.thumb_hover = False
        self.thumb_drag = None  # (按下时的 y, 按下时的 offset)
        c = self.canvas
        c.pack(fill="both", expand=True)
        c.bind("<Configure>", lambda _: self.paint())
        c.bind("<MouseWheel>", lambda e: self.scroll("scroll", -int(e.delta / 120) * 3, "units"))
        c.bind("<Motion>", self.motion)
        c.bind("<Leave>", lambda _: self.leave())
        c.bind("<Button-1>", self.click)
        c.bind("<B1-Motion>", self.drag_thumb)
        c.bind("<ButtonRelease-1>", self.release_thumb)
        c.bind("<Up>", lambda _: self.step(-1))
        c.bind("<Down>", lambda _: self.step(1))
        c.bind("<Return>", lambda _: self.activate())
        c.bind("<space>", lambda _: self.activate())
        self.font = _shared_font(c)

    def set_rows(self, rows, selected=None):
        rows = tuple(rows)
        if rows != self.rows or selected != self.selected:
            self.rows, self.selected = rows, selected
            self.paint()

    def scroll(self, action, value, units="units"):
        if action == "moveto":
            self.offset = round(float(value) * len(self.rows) * ROW_HEIGHT)
        else:
            self.offset += int(value) * (ROW_HEIGHT if units == "units" else self.canvas.winfo_height())
        self.paint()
        return "break"

    def thumb(self):
        height = self.canvas.winfo_height()
        total = len(self.rows) * ROW_HEIGHT
        if total <= height or height <= 1:
            return None
        size = max(28, height * height / total)
        top = (height - size) * self.offset / max(1, total - height)
        return top, top + size

    def on_bar(self, x):
        return x >= self.canvas.winfo_width() - px(12) and self.thumb() is not None

    def on_toggle_hit(self, row, x):
        if self.on_toggle is None or not (0 <= row < len(self.rows)) or self.rows[row].toggle is None:
            return False
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        scrollable = len(self.rows) * ROW_HEIGHT > height
        right = width - px(15 if scrollable else 9)
        return right - px(32) <= x <= right + px(4)

    def drag_thumb(self, event):
        if self.thumb_drag is None:
            return
        y0, offset0 = self.thumb_drag
        height = self.canvas.winfo_height()
        total = len(self.rows) * ROW_HEIGHT
        bounds = self.thumb()
        if bounds is None:  # 拖动途中列表变短，不再需要滚动条
            self.thumb_drag = None
            return
        top, bottom = bounds
        track = max(1, height - (bottom - top))
        self.offset = round(offset0 + (event.y - y0) * (total - height) / track)
        self.paint()

    def release_thumb(self, _):
        if self.thumb_drag is not None:
            self.thumb_drag = None
            self.paint()

    def motion(self, event):
        over = self.on_bar(event.x)
        if over != self.thumb_hover:
            self.thumb_hover = over
            self.paint()
        if over:
            self.canvas.configure(cursor="")
            self.set_hover(None)
            return
        row = (event.y + self.offset) // ROW_HEIGHT
        valid = row if row < len(self.rows) else None
        self.canvas.configure(cursor="hand2" if valid is not None and self.on_toggle_hit(valid, event.x) else "")
        self.set_hover(valid)

    def leave(self):
        self.canvas.configure(cursor="")
        self.thumb_hover = False
        self.hover = None
        self.paint()

    def set_hover(self, row):
        if row != self.hover:
            self.hover = row
            self.paint()

    def click(self, event):
        self.canvas.focus_set()
        if self.on_bar(event.x):
            top, bottom = self.thumb()
            if top <= event.y <= bottom:
                self.thumb_drag = (event.y, self.offset)
            else:  # 点轨道：翻一页
                self.scroll("scroll", -1 if event.y < top else 1, "pages")
            return
        row = (event.y + self.offset) // ROW_HEIGHT
        if row < len(self.rows):
            if self.on_toggle_hit(row, event.x):
                self.on_toggle(row)
                return
            self.selected = row
            self.paint()
            self.activate()

    def step(self, delta):
        if self.rows:
            current = self.selected if self.selected is not None else (-1 if delta > 0 else len(self.rows))
            self.selected = min(len(self.rows) - 1, max(0, current + delta))
            top = self.selected * ROW_HEIGHT
            self.offset = min(top, max(self.offset, top + ROW_HEIGHT - self.canvas.winfo_height()))
            self.paint()
        return "break"

    def activate(self):
        if self.selected is not None and self.selected < len(self.rows):
            self.on_click(self.selected)
        return "break"

    def paint(self):
        c = self.canvas
        width, height = c.winfo_width(), c.winfo_height()
        total = len(self.rows) * ROW_HEIGHT
        self.offset = min(max(self.offset, 0), max(0, total - height))
        c.delete("all")
        scrollable = total > height
        for i in range(self.offset // ROW_HEIGHT, min(len(self.rows), (self.offset + height) // ROW_HEIGHT + 1)):
            row = self.rows[i]
            y = i * ROW_HEIGHT - self.offset
            if i in (self.hover, self.selected):
                rounded(c, 3, y + 1, width - 3, y + ROW_HEIGHT - 1, px(5),
                        fill=C.SELECTED if i == self.selected else C.HOVER, outline="")
            if i == self.selected:
                bar_h = max(10, ROW_HEIGHT * 0.48)
                by1 = y + (ROW_HEIGHT - bar_h) / 2.0
                rounded(c, 4, by1, 4 + px(3), by1 + bar_h, px(1.5), fill=C.ACCENT, outline="")
            mid = y + ROW_HEIGHT / 2
            left, right = px(11), width - px(15 if scrollable else 9)
            if row.toggle is not None:
                if row.toggle:
                    rounded(c, right - px(28), mid - px(7), right, mid + px(7), px(7),
                            fill=C.ON, outline="")
                    knob = right - px(7)
                    c.create_oval(knob - px(4), mid - px(4), knob + px(4), mid + px(4),
                                  fill=C.KNOB, outline="")
                else:
                    rounded(c, right - px(28), mid - px(7), right, mid + px(7), px(7),
                            fill=C.FIELD_ALT, outline=C.OFF)
                    knob = right - px(21)
                    c.create_oval(knob - px(4), mid - px(4), knob + px(4), mid + px(4),
                                  fill=C.KNOB_OFF, outline="")
                right -= px(36)
            if row.suffix:
                c.create_text(right, mid, text=row.suffix, fill=C.MUTED, font=self.font, anchor="e")
                right -= self.font.measure(row.suffix) + 8
            if row.category:
                img = self.image_for(row.category)
                if img is not None:
                    c.create_image(px(18), mid, image=img)
                    left = px(34)
            label = row.label
            if self.font.measure(label) > right - left:
                while label and self.font.measure(label + "…") > right - left:
                    label = label[:-1]
                label += "…"
            c.create_text(left, mid, text=label, fill=row_color(row), font=self.font, anchor="w")
        bounds = self.thumb()
        if bounds:
            active = self.thumb_hover or self.thumb_drag is not None
            top, bottom = bounds
            w = px(6 if active else 3.5)
            x2 = width - px(3)
            rounded(c, x2 - w, top + 3, x2, bottom - 3, w / 2,
                    fill=C.THUMB_ACTIVE if active else C.THUMB, outline="")


class PivotBar(tk.Canvas):
    """Windows 11 Pivot 页签栏：底部 1px 分割线 + 激活项底部 3px 蓝色指示条。"""

    def __init__(self, parent, options, command, value=None, height=None, background=None):
        height = height or round(px(30))
        super().__init__(parent, background=background or C.PANEL, highlightthickness=0, height=height,
                         cursor="hand2")
        self.options = list(options)
        self.command = command
        self.value = value if value is not None else self.options[0][0]
        self.hover = None
        self.h = height
        self.font = _shared_font(self)
        self.bold = _shared_font(self, (FONT[0], FONT[1], "bold"))
        widths = [self.bold.measure(label) + round(px(28)) for _, label in self.options]
        self.natural = sum(widths) + 4
        self.configure(width=self.natural)
        self.bind("<Configure>", lambda _: self.paint())
        self.bind("<Motion>", self.motion)
        self.bind("<Leave>", lambda _: self.set_hover(None))
        self.bind("<Button-1>", self.click)

    def slots(self):
        width = max(self.winfo_width(), self.natural)
        count = max(1, len(self.options))
        slot_w = width / count
        return [(i * slot_w, (i + 1) * slot_w) for i in range(count)]

    def index_at(self, x):
        return next((i for i, (a, b) in enumerate(self.slots()) if a <= x < b), None)

    def motion(self, event):
        self.set_hover(self.index_at(event.x))

    def set_hover(self, index):
        if index != self.hover:
            self.hover = index
            self.paint()

    def click(self, event):
        index = self.index_at(event.x)
        if index is not None:
            self.set(self.options[index][0])
            self.command(self.value)

    def set(self, value):
        self.value = value
        self.paint()

    def paint(self):
        width = self.winfo_width()
        if width <= 1:
            return
        self.delete("all")
        self.create_line(0, self.h - 1, width, self.h - 1, fill=C.BORDER)
        for i, ((key, label), (a, b)) in enumerate(zip(self.options, self.slots())):
            active = key == self.value
            if i == self.hover and not active:
                rounded(self, a + 3, 2, b - 3, self.h - 4, px(5), fill=C.HOVER, outline="")
            cx = (a + b) / 2.0
            self.create_text(cx, (self.h - 3) / 2.0, text=label,
                             font=self.bold if active else self.font,
                             fill=C.TEXT if active else C.MUTED)
            if active:
                ind_w = max(px(22), min(b - a - px(16), self.bold.measure(label) + px(6)))
                bar_h = px(3)
                rounded(self, cx - ind_w / 2.0, self.h - bar_h - 1,
                        cx + ind_w / 2.0, self.h - 1, bar_h / 2.0, fill=C.ACCENT, outline="")


class Segmented(PivotBar):
    """兼容别名：沿用 Win11 Fluent PivotBar 视觉与接口。"""


class StatusChip(_TooltipMixin, tk.Canvas):
    """底部状态栏左侧的定位/连接状态芯片：全状态可点击自主选择游戏或云玩窗口。"""

    def __init__(self, parent, command=None, background=None):
        bg = background or C.STATUS
        super().__init__(parent, background=bg, highlightthickness=0, height=round(px(26)),
                         width=round(px(140)), cursor="hand2" if command else "", takefocus=bool(command))
        self.command = command
        self.font = _shared_font(self)
        self.small_font = _shared_font(self, (FONT[0], 8))
        self.text, self.level = "等待地图", "off"
        self.hover = False
        self.manual_tag = ""
        self.manual_detail = ""
        self._init_tooltip()
        self._sync_tip()
        self.bind("<Configure>", lambda _: self.paint())
        if command is not None:
            self.bind("<Enter>", lambda _: self._set_hover(True))
            self.bind("<Leave>", lambda _: self._set_hover(False))
            self.bind("<FocusIn>", lambda _: self.paint())
            self.bind("<FocusOut>", lambda _: self.paint())
            self.bind("<Unmap>", lambda _: self._set_hover(False), add="+")
            for event in ("<Button-1>", "<space>", "<Return>"):
                self.bind(event, self.activate)

    @property
    def COLORS(self):
        return {"ok": C.SUCCESS, "wait": C.WARNING, "off": C.OFF_DOT}

    def _is_prompt_state(self):
        return self.command is not None and (self.text in PROMPT_WINDOW_STATES)

    def _display_text(self):
        if self._is_prompt_state():
            return f"{self.text} · 选择窗口"
        if self.manual_tag:
            return f"{self.text} · {self.manual_tag}"
        return self.text

    def _sync_tip(self):
        if self.command is None:
            self.tip = None
            return
        if self.manual_detail:
            self.tip = f"{self.manual_detail}\n点击切换目标窗口或恢复自动识别"
        elif self._is_prompt_state():
            self.tip = "点击自主选择游戏、云玩或串流目标窗口"
        else:
            self.tip = "点击手动选择目标窗口（适配云玩/串流/多开）"

    def _resize(self):
        text = self._display_text()
        extra = px(44 if self.command is not None else 32)
        self.configure(width=max(round(px(96)), self.font.measure(text) + round(extra)))

    def _set_hover(self, hovered):
        if hovered != self.hover:
            self.hover = hovered
            self.paint()
        if hovered:
            self._schedule_tip()
        else:
            self.hide_tip()

    def activate(self, _=None):
        self.hide_tip()
        if self.command is not None:
            return self.command()

    def set_manual(self, tag="", detail=""):
        if (tag, detail) != (self.manual_tag, self.manual_detail):
            self.manual_tag = tag
            self.manual_detail = detail
            self._sync_tip()
            self._resize()
            self.paint()

    def update_state(self, text, level):
        if (text, level) != (self.text, self.level):
            self.text, self.level = text, level
            self._sync_tip()
            self._resize()
            self.paint()

    def paint(self):
        width = self.winfo_width()
        if width <= 1:
            return
        self.delete("all")
        height = self.winfo_height()
        mid = height / 2.0
        bg = str(self.cget("background"))
        prompt = self._is_prompt_state()
        color = self.COLORS.get(self.level, C.OFF_DOT)
        if prompt:
            fill = C.HOVER if self.hover else C.FIELD
            outline = C.ACCENT if (self.hover or self.focus_get() == self) else C.BORDER_STRONG
            fg = C.ACCENT_TEXT if self.hover else C.TEXT
        else:
            fill = C.HOVER if self.hover else bg
            outline = C.ACCENT if self.focus_get() == self else (C.BORDER if self.hover else "")
            fg = C.TEXT
        if fill != bg or outline:
            self._bg_photo = rounded_box_photo(self, width, height, px(6), fill, outline, bg)
            self.create_image(0, 0, anchor="nw", image=self._bg_photo)
        dot_size = round(px(14))
        self._dot_photo = status_dot_photo(
            self, dot_size, color, C.OK_RING if self.level == "ok" else "", fill
        )
        self.create_image(px(13), mid, image=self._dot_photo)
        self.create_text(px(24), mid, text=self._display_text(), fill=fg, font=self.font, anchor="w")
        if self.command is not None:
            # 右侧轻量下拉箭头，提示可点击选择目标窗口
            cx = width - px(10)
            s = px(3)
            self.create_polygon(cx - s, mid - s * 0.45, cx + s, mid - s * 0.45, cx, mid + s * 0.7,
                                fill=C.ACCENT_TEXT if prompt else C.MUTED, outline="")
