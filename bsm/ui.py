"""主窗口外壳、顶栏/状态栏与主事件轮询。"""
from collections import deque
import logging
import math
from threading import Thread
from time import perf_counter
import tkinter as tk
from tkinter import font as tkfont, messagebox, ttk

from PIL import ImageTk

from .autoswitch import AutoSprint, AutoSwitcher, is_process_admin
from .canvas_view import CanvasViewMixin
from .capture import (ancestor, foreground, is_window, mouse_down, set_foreground,
                      show_window, suppress_startup_activation)
from .catch_gallery import CatchGalleryMixin
from .config import DEFAULTS as CONFIG_DEFAULTS, save, valid_geometry
from .help_dialog import HelpDialogMixin
from .kibo_catch import CatchMonitor
from .lan_panel import LanPanelMixin
from .locator import FOG_STATE
from .mapdata import clear_tiles, REGIONS, ROOT, SIZE
from .minimap_kibo import MinimapKiboTracker
from .mount import MountState
from .overlay import FloatingController
from .render import SPECIAL_KIBO_BASE_SIZE, location_pin_icon, phone_icon, pin, special_kibo_pin
from .route_panel import RoutePanelMixin
from .settings_panel import SettingsPanelMixin
from .store import UserStore
from .sweep import SWEEP_RADIUS_METERS, SweepTracker, save_catch_image
from .sweep_panel import SweepPanelMixin
from .theme import C, apply_theme, dark_title, recolor, set_noactivate, set_palette
from . import widgets
from .widgets import DarkList, Pill, Row, Segmented, StatusChip, rounded
from .window_chrome import WindowChromeMixin, geometry_on_screen

TABS = (("sweep", "扫图"), ("routes", "路线"), ("settings", "设置"))


class MapWindow(
    WindowChromeMixin,
    CatchGalleryMixin,
    LanPanelMixin,
    HelpDialogMixin,
    RoutePanelMixin,
    SweepPanelMixin,
    SettingsPanelMixin,
    CanvasViewMixin,
):
    def __init__(self, root, settings, worker, lan_factory, hotkey, switch_hotkey=None, sprint_hotkey=None):
        self.root, self.settings, self.worker = root, settings, worker
        self.store = UserStore()
        self.sweep_draw_key = None
        self.hotkey = hotkey
        self.switch_hotkey = switch_hotkey
        self.sprint_hotkey = sprint_hotkey
        self.mode = "expanded"
        self.overlay = FloatingController(root, self.store.data["overlay"],
                                          self.overlay_changed, self.on_handle_action)
        self.overlay_snapshot = (None, None, None)
        self.maps = {}
        self.pois = {}
        self.generation = 0
        self.region = settings.get("last_region") if settings.get("last_region") in REGIONS else "xysg"
        self.fix = self.heading = self.selected = None
        self.trail = deque(maxlen=35)
        self.center = (SIZE / 2, SIZE / 2)
        self.drag_origin = self.preview_zoom = None
        self._win_drag = self._win_resize = self._edge_cursor_restore = None
        self.follow = True
        self.zoom = min(5, max(.08, float(settings["zoom"])))
        self.map_cache = None
        self.pin_images = {}
        self.pin_items = {}
        self.marker_view = None
        self.draw_pending = False
        self.save_pending = None
        self.dirty_layers = True
        self.lan_factory = lan_factory
        self.lan = self.lan_start = self.lan_stopping = None
        self.lan_urls = ()
        self.lan_dirty = True
        self.lan_sweep_dirty = True
        self.lan_state = None
        self.lan_published = 0
        self.sweep = SweepTracker.from_data(self.store.data.get("sweep"))
        if self.sweep.to_data() != self.store.data.get("sweep"):
            self.store.data["sweep"] = self.sweep.to_data()
            self.schedule_save()
        self.sweep_day_checked = perf_counter()
        self.sweep_stats_cache = {}
        self.last_sweep_list = 0
        self.sweep_list_view = None
        self.autoswitch = AutoSwitcher(self.sweep.switch_keys, self.sweep.switch_interval)
        self.autosprint = AutoSprint()
        self.mount_state = MountState()
        self.catch_monitor = CatchMonitor()
        self.minimap_kibo_tracker = MinimapKiboTracker()
        for c in self.sweep.catches:
            self.minimap_kibo_tracker.mark_caught(c.get("region"), c.get("x", 0), c.get("y", 0),
                                                  self.sweep.special_spots)
        self.last_located_fix = None
        self.special_spot_items = {}
        self._special_kibo_photo = None
        self.catch_gallery = None
        self._gallery_source = None
        self._gallery_photo = None
        self._gallery_items = []
        self.help_dialog = None
        self._help_source = None
        self._help_photo = None
        self.route_version = 0
        self.selected_route_segment = None
        self.route_draw_key = None
        self._route_segments = []
        self._route_swatches = {}
        self._route_preset_region = None
        self._route_preset_btns = {}
        self.elevated_warn_checked = 0.0
        self.elevated_mismatch = False
        self.is_admin = is_process_admin()
        self._send_failed_seen = False
        self.compact_topmost_timer = None
        self.hud_chrome_key = None
        self._sync_worker_sweep_flag()

        set_palette(self.store.data.get("theme", "dark"))
        self.zoom = self.store.data["zooms"]["main"].get(self.region, self.zoom)
        overlay_zoom = self.store.data["zooms"]["overlay"].get(self.region)
        if overlay_zoom:
            self.overlay.settings["zoom"] = overlay_zoom
        widgets.set_scale(float(root.tk.call("tk", "scaling")) / (96 / 72))  # 高分屏按系统缩放放大
        apply_theme(root)
        root.title("蓝原更好的地图 · 一网打尽")
        root.overrideredirect(True)
        root.configure(highlightthickness=1, highlightbackground=C.BORDER)
        using_default_geom = (settings["geometry"] == CONFIG_DEFAULTS["geometry"]
                              or not valid_geometry(settings["geometry"])
                              or not geometry_on_screen(settings["geometry"]))
        geometry = CONFIG_DEFAULTS["geometry"] if using_default_geom else settings["geometry"]
        self.expanded_geometry = geometry
        try:
            root.geometry(geometry)
        except tk.TclError:
            self.expanded_geometry = CONFIG_DEFAULTS["geometry"]
            root.geometry(self.expanded_geometry)
            using_default_geom = True
        root.minsize(420, 320)
        root.wm_attributes("-topmost", self.overlay.settings.get("expanded_topmost", True))

        top = self.topbar = ttk.Frame(root, padding=(8, 6, 8, 5))
        top.pack(fill="x")
        self.sidebar_button = Pill(top, self.toggle_sidebar, compact=True)
        self.sweep_button = Pill(top, self.toggle_sweep, "◎ 扫图", compact=True)
        self.follow_button = Pill(top, self.toggle_follow)
        actions = ttk.Frame(top)
        self.recenter_photo = ImageTk.PhotoImage(
            location_pin_icon(round(19 * widgets.SCALE), C.TEXT), master=self.root
        )
        self.recenter_button = Pill(actions, self.recenter, "", compact=True, icon_image=self.recenter_photo)
        self.recenter_button.tip = "回到当前位置"
        self.recenter_button.pack(side="left", padx=(4, 4))
        for label, steps in (("−", -2), ("+", 2)):
            Pill(actions, lambda n=steps: self.adjust_zoom(n), label, compact=True).pack(side="left", padx=2)
        self.update_sweep_button()
        self.update_follow()
        self.tools = ttk.Frame(top)
        self.lan_photo = ImageTk.PhotoImage(
            phone_icon(round(18 * widgets.SCALE), C.TEXT), master=self.root
        )
        self.lan_clients = 0
        self.lan_button = Pill(self.tools, self.toggle_lan_panel, "", compact=True, icon_image=self.lan_photo)
        self.lan_button.tip = "手机局域网查看与控制"
        self.lan_button.pack(side="left", padx=(4, 0))
        self.theme_button = Pill(self.tools, self.toggle_theme, compact=True)
        self.theme_button.pack(side="left", padx=(4, 0))
        self.update_theme_button()
        self.help_button = Pill(self.tools, self.open_help_dialog, "?", compact=True)
        self.help_button.tip = "使用说明与刷新机制"
        self.help_button.pack(side="left", padx=(4, 0))
        self.chip = StatusChip(top)
        self.win_controls = ttk.Frame(top)
        self.compact_button = Pill(self.win_controls, self.enter_compact, "↗", compact=True)
        self.compact_button.tip = "收起为穿透小窗"
        self.compact_button.pack(side="left", padx=(0, 4))
        self.min_button = Pill(self.win_controls, self.minimize_window, "—", compact=True)
        self.min_button.tip = "最小化到任务栏"
        self.min_button.pack(side="left", padx=(0, 4))
        self.close_button = Pill(self.win_controls, self.close, "✕", compact=True, kind="danger")
        self.close_button.tip = "退出程序"
        self.close_button.pack(side="left")

        fixed = self._toolbar_widgets = (self.sidebar_button, self.sweep_button, self.follow_button,
                                       actions, self.tools, self.chip, self.win_controls)
        toolbar_layout = None

        def arrange_toolbar(event):
            nonlocal toolbar_layout
            row = used = 0
            layout = []
            for widget in fixed:
                width = widget.winfo_reqwidth()
                if used and used + width > event.width - 16:
                    row, used = row + 1, 0
                layout.append(row)
                used += width
            if layout == toolbar_layout:
                return
            toolbar_layout = layout
            for widget in fixed:
                widget.pack_forget()
            for band in toolbar_rows:
                band.pack_forget()
            for i in range(row + 1):
                toolbar_rows[i].pack(fill="x", pady=(5 if i else 0, 0))
            for widget, i in zip(fixed, layout):
                side = "right" if widget in (self.win_controls, self.chip) else "left"
                pad = (6, 0) if widget in (self.sweep_button, self.follow_button) else (
                    6 if widget is self.win_controls else 0
                )
                widget.pack(in_=toolbar_rows[i], side=side, padx=pad)
                widget.tk.call("raise", widget._w, toolbar_rows[i]._w)

        toolbar_rows = [ttk.Frame(top) for _ in fixed]
        for target in (top, *toolbar_rows):
            target.bind("<ButtonPress-1>", self._start_window_drag)
            target.bind("<B1-Motion>", self._drag_window)
            target.bind("<ButtonRelease-1>", self._end_window_drag)
        top.bind("<Configure>", arrange_toolbar)
        self.top_sep = tk.Frame(root, height=1, bg=C.BORDER)
        self.top_sep.pack(fill="x")

        self.status = tk.StringVar(value="正在检查地图缓存")
        display = tk.StringVar(value=self.status.get())
        self.startup_hotkey_hint = tk.StringVar()
        self.startup_hotkey_pending = True

        def update_status(*_):
            display.set(self.startup_hotkey_hint.get() or self.status.get())

        self.status.trace_add("write", update_status)
        self.startup_hotkey_hint.trace_add("write", update_status)
        status_bar = self.status_bar = tk.Frame(root, bg=C.STATUS)
        status_bar.pack(side="bottom", fill="x")
        tk.Frame(status_bar, height=1, bg=C.BORDER).pack(fill="x")
        ttk.Label(status_bar, textvariable=display, padding=(10, 4), style="Status.TLabel").pack(
            side="left")
        self.sweep_status = tk.StringVar()
        ttk.Label(status_bar, textvariable=self.sweep_status, style="Status.TLabel").pack(side="left")
        self.resize_grip = tk.Label(status_bar, text="◢", bg=C.STATUS, fg=C.MUTED,
                                    cursor="size_nw_se", font=("Microsoft YaHei UI", 9), padx=4)
        self.resize_grip.pack(side="right")
        ttk.Label(status_bar, text="点位来自游戏配置，可能有未开放的", padding=(8, 4),
                  style="Status.TLabel").pack(side="right")

        body = self.body = ttk.Frame(root)
        body.pack(fill="both", expand=True)
        self.sidebar = ttk.Frame(body, width=round(316 * widgets.SCALE), padding=(8, 8, 8, 6))
        self.sidebar.pack_propagate(False)
        self.overlay_key_notice = tk.StringVar()
        self.build_sidebar()
        self.canvas = tk.Canvas(body, background=C.CANVAS, highlightthickness=0)
        self.canvas.pack(side="right", fill="both", expand=True)
        self.build_lan_panel()
        self.sidebar_edge = tk.Frame(body, width=1, bg=C.BORDER)
        self.layout_sidebar()
        self.refresh_pois()

        c = self.canvas
        self.map_item = c.create_image(0, 0, anchor="nw")
        self.trail_items = []
        self.ring = c.create_oval(0, 0, 0, 0, outline=C.ACCENT, width=2, state="hidden")
        self.player = c.create_image(0, 0, state="hidden")
        self.player_photos = {}
        self.scale_font = tkfont.Font(c, family="Microsoft YaHei UI", size=10)
        self.scale_bg = rounded(c, 0, 0, 40, 35, 11, fill=C.FIELD, outline=C.BORDER,
                                state="hidden", tags=("scale",))
        self.scale_text = c.create_text(0, 0, anchor="nw", font=self.scale_font,
                                        fill=C.TEXT, state="hidden", tags=("scale",))
        self.scale_line = c.create_line(0, 0, 0, 0, fill=C.TEXT, width=2,
                                        state="hidden", tags=("scale",))
        self.scale_key = None
        self.tooltip_box = rounded(c, 0, 0, 20, 20, 8, fill=C.FIELD, outline=C.BORDER, state="hidden")
        self.tooltip = c.create_text(0, 0, fill=C.TEXT, anchor="nw", state="hidden",
                                     font=("Microsoft YaHei UI", 10))
        # 紧凑小窗模式下的画布 HUD 覆层元素（直接绘在主画布顶层）
        self.hud_border = c.create_rectangle(0, 0, 0, 0, width=2, state="hidden")
        self.hud_status_bg = c.create_rectangle(0, 0, 0, 0, width=0, state="hidden")
        self.hud_status = c.create_text(0, 0, anchor="nw", font=("Microsoft YaHei UI", 9), state="hidden")
        self.hud_hint_bg = c.create_rectangle(0, 0, 0, 0, width=0, state="hidden")
        self.hud_hint = c.create_text(0, 0, anchor="sw", justify="left",
                                      font=("Microsoft YaHei UI", 9), state="hidden")
        self.hud_keys_bg = c.create_rectangle(0, 0, 0, 0, width=0, state="hidden")
        self.hud_keys_font = tkfont.Font(c, family="Microsoft YaHei UI", size=8)
        self.hud_keys = c.create_text(0, 0, anchor="sw", font=self.hud_keys_font, state="hidden")
        self.hud_grip = c.create_line(0, 0, 0, 0, width=2, state="hidden")

        c.bind("<Configure>", self.resize_canvas)
        c.bind("<MouseWheel>", self.wheel)
        c.bind("<ButtonPress-1>", self.press)
        c.bind("<ButtonRelease-1>", self.release)
        c.bind("<Button-3>", self.right_click)
        c.bind("<B1-Motion>", self.drag)
        c.bind("<Motion>", self.hover)
        c.bind("<Leave>", lambda _: self.hide_tooltip())
        root.bind("<KeyPress-f>", self.follow_key)
        root.bind("<KeyPress-s>", self.sweep_key)
        root.bind("<KeyPress-S>", self.sweep_key)
        root.bind("<Escape>", self._escape_pressed, add="+")
        root.bind("<Leave>", lambda _: self._apply_edge_cursor(None, None) if not self._win_resize else None, add="+")
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.report_callback_exception = self.callback_error
        root.bind("<Destroy>", self.cancel_timers, add="+")
        self._install_edge_resize()
        if using_default_geom:
            self._fit_default_geometry()
        self.poll_timer = root.after(40, self.poll)
        if self.lan_settings().get("enabled"):
            self.start_lan()

    def _root_dir(self):
        return ROOT

    def _start_thread(self, target, name):
        Thread(target=target, name=name, daemon=True).start()

    def build_sidebar(self):
        self.tab_bar = Segmented(self.sidebar, TABS, self.show_tab, "sweep")
        self.tab_bar.pack(fill="x", pady=(0, 8))
        self.pages = ttk.Frame(self.sidebar)
        self.pages.pack(fill="both", expand=True)
        self.sweep_tab = ttk.Frame(self.pages)
        self.routes_tab = ttk.Frame(self.pages)
        self.settings_tab = ttk.Frame(self.pages)
        self.tab_frames = {"sweep": self.sweep_tab, "routes": self.routes_tab, "settings": self.settings_tab}
        self.current_tab = None

        self._build_sweep_tab()
        self.build_routes_tab()
        self._build_settings_tab()
        self.refresh_sweep_ui()
        self.refresh_routes_ui()
        self.show_tab("sweep")

    def show_tab(self, key):
        if key == self.current_tab:
            return
        for frame in self.tab_frames.values():
            frame.pack_forget()
        self.tab_frames[key].pack(fill="both", expand=True)
        self.current_tab = key
        self.tab_bar.set(key)
        if key == "sweep":
            self.refresh_sweep_list(force=True)
        elif key == "routes":
            self.refresh_routes_ui()

    def pin_image(self, category):
        if category not in self.pin_images:
            image = pin(category)
            if widgets.SCALE > 1.05:  # 高分屏下图标同比放大
                size = round(image.width * widgets.SCALE)
                image = image.resize((size, size), resample=3)  # 3 = LANCZOS
            self.pin_images[category] = ImageTk.PhotoImage(image, master=self.root)
        return self.pin_images[category]

    def special_kibo_image(self):
        if self._special_kibo_photo is None:
            size = round(SPECIAL_KIBO_BASE_SIZE * max(1.0, widgets.SCALE))
            self._special_kibo_photo = ImageTk.PhotoImage(special_kibo_pin(size), master=self.root)
        return self._special_kibo_photo

    def make_list(self, parent):
        listing = DarkList(parent, lambda i: self.jump(listing.points[i]), self.pin_image)
        return listing

    def set_list(self, listing, points, labels, suffixes=None):
        selected = next((i for i, point in enumerate(points) if point == self.selected), None)
        listing.points = points
        suffixes = suffixes if suffixes is not None else ("",) * len(points)
        listing.set_rows((Row(label, point.category, suffix)
                          for point, label, suffix in zip(points, labels, suffixes)), selected)

    def layout_sidebar(self):
        if self.mode != "expanded":
            return
        collapsed = self.store.data["collapsed"]
        self.sidebar_button.update_label("▶ 侧栏" if collapsed else "◀ 侧栏")
        if collapsed:
            self.sidebar.pack_forget()
            self.sidebar_edge.pack_forget()
        else:
            self.sidebar.pack(side="left", fill="y", before=self.canvas)
            self.sidebar_edge.pack(side="left", fill="y", before=self.canvas)

    def toggle_sidebar(self):
        self.store.data["collapsed"] = not self.store.data["collapsed"]
        self.layout_sidebar()
        self.schedule_save()

    def schedule_save(self):
        if self.save_pending is None:
            self.save_pending = self.root.after(1200, self.flush_store)

    def flush_store(self):
        self.save_pending = None
        try:
            self.store.save()
        except OSError:
            logging.exception("保存用户数据失败")
            self.status.set("保存用户数据失败")

    def refresh_pois(self):
        self.lan_dirty = True

    def ensure_sidebar(self):
        if self.mode != "expanded":
            return
        if self.store.data["collapsed"]:
            self.toggle_sidebar()

    def jump(self, point):
        if point is None:
            return
        self.center = self.clamped(point.x, point.y)
        self.follow = False
        self.update_follow()
        if self.fix is None:
            self.preview_zoom = max(.4, self.view_zoom())
        else:
            self.zoom = max(.4, self.zoom)
        self.select_point(point)

    def select_point(self, point):
        self.selected = point
        selected = next((i for i, candidate in enumerate(self.sweep_list.points) if candidate == point), None)
        self.sweep_list.set_rows(self.sweep_list.rows, selected)
        self.dirty_layers = True
        self.request_draw()

    def show(self, previous=None):
        previous = previous or foreground()
        if self.store.notice:  # 存档损坏并已恢复：在状态栏提示
            self.status.set(self.store.notice)
        with suppress_startup_activation():
            self.root.update_idletasks()
            child = self.root.winfo_id()
            hwnd = ancestor(child, 2) or child
            before_map = hwnd and hwnd != child
            if before_map:
                previous_style = set_noactivate(hwnd, True)
                dark_title(hwnd, C.name == "dark")
            self.root.deiconify()
            self.root.update_idletasks()
            hwnd = ancestor(child, 2) or child
            if not before_map:
                previous_style = set_noactivate(hwnd, True)
                dark_title(hwnd, C.name == "dark")
            show_window(hwnd, 4)  # SW_SHOWNOACTIVATE
        self.overlay.attach(hwnd, self.root.winfo_id(), self.body.winfo_id(), self.canvas.winfo_id())
        self.overlay.apply_window_mode("expanded", editing=False)
        restored = []

        def restore_style():
            if not restored:
                restored.append(True)
                if self.mode == "expanded":
                    set_noactivate(hwnd, previous_style)

        self.startup_style_timer = self.root.after(1000, restore_style)
        deadline = perf_counter() + 3
        touched = []

        def on_user_input(_):
            if not touched:
                touched.append(True)
                restore_style()
                set_foreground(hwnd)

        for sequence in ("<ButtonPress>", "<KeyPress>"):
            self.root.bind_all(sequence, on_user_input, add="+")

        def guard():
            if touched or self.mode != "expanded":
                return
            if (previous and previous != hwnd and foreground() in (hwnd, None, 0)
                    and not mouse_down() and is_window(previous)):
                set_foreground(previous)
                logging.info("启动时把前台还给原窗口")
            if perf_counter() < deadline:
                self.startup_guard_timer = self.root.after(30, guard)
        guard()

    # —— 模式切换：展开态 <-> 紧凑小窗穿透态 ——
    def enter_compact(self, *, editing=False):
        if self.mode == "compact" and self.overlay.editing == editing:
            return
        if self.mode == "expanded":
            current_geom = self.root.geometry()
            if valid_geometry(current_geom) and geometry_on_screen(current_geom):
                self.expanded_geometry = current_geom
            self.store.data["zooms"]["main"][self.region] = self.zoom
        self.cancel_hotkey_capture()
        self.hide_lan_panel()
        self.hide_tooltip()
        self.overlay_banner.pack_forget()
        self.topbar.pack_forget()
        self.top_sep.pack_forget()
        self.sidebar.pack_forget()
        self.sidebar_edge.pack_forget()
        self.status_bar.pack_forget()
        self.mode = "compact"
        if self.compact_topmost_timer is not None:
            self.root.after_cancel(self.compact_topmost_timer)
            self.compact_topmost_timer = None
        self.overlay.minimized = False
        self.overlay.last_input = perf_counter()
        self.overlay.rect = None
        self.overlay.apply_window_mode("compact", editing=editing)
        self.overlay.sync_compact_geometry(perf_counter(), self.overlay_snapshot)
        self.sync_overlay_controls()
        game_hwnd = self.overlay_snapshot[0]
        if not editing and game_hwnd and is_window(game_hwnd):
            set_foreground(game_hwnd)
        self.overlay.ensure_topmost(game_hwnd, force=True)
        self.compact_topmost_timer = self.root.after(
            150, lambda gh=game_hwnd: self._reassert_compact_topmost(gh)
        )
        self.map_cache = None
        self.marker_view = None
        self.dirty_layers = True
        self.hud_chrome_key = None
        self.request_draw()

    def _reassert_compact_topmost(self, game_hwnd):
        self.compact_topmost_timer = None
        if self.mode == "compact":
            self.overlay.ensure_topmost(game_hwnd, force=True)

    def enter_expanded(self, *, tab=None):
        if self.compact_topmost_timer is not None:
            self.root.after_cancel(self.compact_topmost_timer)
            self.compact_topmost_timer = None
        if self.overlay.minimized:
            self.overlay.restore()
        if self.mode == "expanded":
            if tab:
                self.show_tab(tab)
            return
        self.mode = "expanded"
        self.overlay.apply_window_mode("expanded", editing=False)
        self.topbar.pack(fill="x", before=self.body)
        self.top_sep.pack(fill="x", before=self.body)
        self.status_bar.pack(side="bottom", fill="x", before=self.body)
        self.layout_sidebar()
        try:
            self.root.geometry(self.expanded_geometry)
        except tk.TclError:
            pass
        if self.overlay.hwnd:
            set_foreground(self.overlay.hwnd)
        if tab:
            self.show_tab(tab)
        self.sync_overlay_controls()
        self.map_cache = None
        self.marker_view = None
        self.dirty_layers = True
        self.hud_chrome_key = None
        self.request_draw()

    def on_handle_action(self, action):
        if self.mode != "compact":
            return
        if action == "zoom_out":
            self.zoom_overlay(1 / 1.25)
            if self.overlay.editing:
                self.overlay.last_input = perf_counter()
        elif action == "zoom_in":
            self.zoom_overlay(1.25)
            if self.overlay.editing:
                self.overlay.last_input = perf_counter()
        elif action == "edit":
            self.overlay.set_editing(not self.overlay.editing, perf_counter())
            self.sync_overlay_controls()
            self.hud_chrome_key = None
            self.request_draw()
        elif action == "expand":
            self.enter_expanded()

    def start_hud_edit(self):
        if self.mode == "compact" and self.overlay.editing:
            self.overlay.set_editing(False, perf_counter())
            self.sync_overlay_controls()
        else:
            self.enter_compact(editing=True)

    def minimize_window(self):
        self.overlay.minimize()

    def show_loading(self, text):
        """地图中央的加载卡片：首次打开生成缓存时让人知道软件在干什么。"""
        card = getattr(self, "loading_card", None)
        if text is None:
            if card is not None:
                card.place_forget()
            return
        if card is None:
            card = self.loading_card = tk.Frame(self.canvas, bg=C.PANEL, highlightthickness=1,
                                                highlightbackground=C.BORDER, padx=18, pady=14)
            self.loading_title = tk.Label(card, bg=C.PANEL, fg=C.TEXT,
                                          font=("Microsoft YaHei UI", 13, "bold"))
            self.loading_title.pack(anchor="w")
            self.loading_text = tk.Label(card, bg=C.PANEL, fg=C.MUTED, justify="left",
                                         font=("Microsoft YaHei UI", 10), wraplength=360)
            self.loading_text.pack(anchor="w", pady=(6, 0))
            self.loading_retry = Pill(card, self.worker.map_retry.set, "重试", background=C.PANEL)
        failed = text.startswith("地图文件读取失败")
        self.loading_title.configure(text="地图加载失败" if failed else "正在准备地图…")
        if failed:
            self.loading_retry.pack(anchor="w", pady=(6, 0))
        else:
            self.loading_retry.pack_forget()
        self.loading_text.configure(text=text)
        if self.maps:
            card.place(relx=1, rely=1, x=-12, y=-12, anchor="se")
        else:
            card.place(relx=.5, rely=.5, anchor="center")
        card.lift()

    def callback_error(self, error_type, error, traceback):
        logging.error("界面错误", exc_info=(error_type, error, traceback))
        self.status.set("界面错误，请查看日志")

    def set_region(self, region, *, remember_zoom=True):
        if self.region != region:
            if remember_zoom:
                self.swap_region_zoom(self.region, region)
            self.region = region
            self.center = (SIZE / 2, SIZE / 2)
            self.trail.clear()
            self.select_point(None)
            self.selected_route_segment = None
            self.route_version += 1
            self.refresh_pois()
            self.lan_sweep_dirty = True
            self.refresh_sweep_ui(force_list=True)
            self.refresh_routes_ui()

    REGION_ZOOM_FACTOR = {"xll": 2.0}

    def swap_region_zoom(self, old, new):
        """每张地图分别记住展开态和小窗态的缩放；没调过的区域用按区域调整后的默认值。"""
        zooms = self.store.data["zooms"]
        kind = self.REGION_ZOOM_FACTOR.get

        def pick(table, current):
            if new in table:
                return table[new]
            same = [z for region, z in table.items() if kind(region, 1.0) == kind(new, 1.0)]
            if same:
                return same[-1]
            return min(5, max(.08, current * kind(new, 1.0) / kind(old, 1.0)))

        zooms["main"].pop(old, None)
        zooms["main"][old] = self.zoom
        self.zoom = pick(zooms["main"], self.zoom)
        if self.preview_zoom is not None:
            self.preview_zoom = self.zoom
        overlay = self.overlay.settings
        zooms["overlay"].pop(old, None)
        zooms["overlay"][old] = overlay["zoom"]
        overlay["zoom"] = pick(zooms["overlay"], overlay["zoom"])
        self.schedule_save()
        self.overlay_changed()

    def recenter(self):
        self.follow = True
        if self.fix:
            self.center = self.fix.x, self.fix.y
        else:
            self.preview_zoom = None
            self.center = (SIZE / 2, SIZE / 2)
        self.update_follow()
        self.request_draw()

    def _refresh_topbar_icons(self):
        if hasattr(self, "recenter_button"):
            self.recenter_photo = ImageTk.PhotoImage(
                location_pin_icon(round(19 * widgets.SCALE), C.TEXT), master=self.root
            )
            self.recenter_button.icon_image = self.recenter_photo
            self.recenter_button.paint()
        if hasattr(self, "lan_button"):
            self.update_lan_button(getattr(self, "lan_clients", 0), refresh_icon=True)

    def update_theme_button(self):
        if hasattr(self, "theme_button"):
            self.theme_button.update_label("☀" if C.name == "dark" else "☾")
            self.theme_button.tip = "切换到浅色外观" if C.name == "dark" else "切换到深色外观"

    def toggle_theme(self):
        """深色 / 浅色切换：调色板换掉后，把已有控件原地改色，不重建界面。"""
        mapping = set_palette("light" if C.name == "dark" else "dark")
        apply_theme(self.root)
        recolor(self.root, mapping)
        self.overlay.handle.paint()
        try:
            dark_title(ancestor(self.root.winfo_id(), 2), C.name == "dark")
        except Exception:  # noqa: BLE001 — 标题栏改色失败不影响使用
            logging.exception("标题栏改色失败")
        self.update_theme_button()
        self._refresh_topbar_icons()
        self._recolor_help_dialog(mapping)
        self._recolor_target_picker(mapping)
        self.store.data["theme"] = C.name
        self.schedule_save()
        self.scale_key = None
        self.map_cache = None
        self.marker_view = None
        self.hud_chrome_key = None
        self.request_draw()

    def toggle_follow(self):
        if self.follow:
            self.follow = False
            self.update_follow()
        else:
            self.recenter()

    def update_follow(self):
        self.follow_button.update_label("◉ 跟随中" if self.follow else "○ 跟随", self.follow)

    def follow_key(self, event):
        if not isinstance(event.widget, (tk.Entry, ttk.Entry, ttk.Combobox)) and not event.state & 4:
            self.toggle_follow()

    def _escape_pressed(self, _):
        if self.hotkey_capture is None:
            self.hide_lan_panel()

    def _next_poll_ms(self, animating):
        if animating or self.drag_origin is not None:
            return 40
        if self.lan is not None and self.lan_clients > 0:
            return 40
        if self.overlay_snapshot[0] is None and (self.overlay.minimized or not self.maps):
            return 200
        if self.overlay.minimized:
            if (self.overlay_snapshot[0] is not None and self.sweep.enabled
                    and (self.sweep.auto_switch or self.sweep.auto_sprint)):
                return 40
            return 200
        if self.overlay_snapshot[0] is None and not self.sweep.enabled:
            return 120
        return 40

    def poll(self):
        animating = False
        try:
            for event, payload in self.worker.drain():
                if event == "roi":
                    self.overlay_snapshot = payload
                elif event == "maps":
                    clear_tiles()
                    self.maps = payload
                    if self.lan:
                        self.lan.refresh_tiles()
                    self.marker_view = None
                    self.map_cache = None
                    if self.region not in self.maps and self.maps:
                        self.set_region(next(iter(self.maps)))
                    self.request_draw()
                elif event == "pois":
                    self.pois = payload
                    self.refresh_pois()
                    self.sweep_stats_cache.clear()
                    self.lan_sweep_dirty = True
                    self.refresh_sweep_ui(force_list=True)
                    self.dirty_layers = True
                    self.request_draw()
                elif event == "status":
                    self.status.set(payload)
                elif event == "catch_frame":
                    if not self.sweep.catch_screenshot:
                        self.catch_monitor.reset()
                        continue
                    cf_payload, catch_bgr = payload if isinstance(payload, tuple) else (payload, None)
                    now_event = perf_counter()
                    self.autoswitch.pause_for(2.5, now_event)
                    self.autosprint.pause_for(2.5, now_event)
                    action = self.catch_monitor.evaluate(cf_payload, now_event)
                    if action:
                        if action[0] == "new":
                            cf = action[1]
                            reg, cx, cy = self.last_located_fix or (self.region, self.center[0], self.center[1])
                            entry = self.sweep.add_catch(
                                reg, cx, cy, name=cf.name, prefix=cf.prefix, shiny=cf.shiny, source="auto"
                            )
                            self.minimap_kibo_tracker.mark_caught(reg, cx, cy, self.sweep.special_spots)
                            self.catch_monitor.bind_id(entry["id"])
                            label = cf.name or cf.prefix or "闪光奇波"
                            if catch_bgr is not None:
                                try:
                                    rel = save_catch_image(catch_bgr, self.sweep.day, entry["id"], reg, label)
                                    if rel:
                                        self.sweep.update_catch(entry["id"], image=rel)
                                except OSError:
                                    logging.warning("保存特殊奇波截图失败", exc_info=True)
                            self.on_sweep_changed()
                            if self.catch_gallery is not None and self.catch_gallery.winfo_exists():
                                self.refresh_catch_gallery()
                            if cf.shiny and "闪" not in label:
                                label = f"{label}（闪光）"
                            logging.info("已自动记录特殊奇波：%s (%s %.0f,%.0f)", label, reg, cx, cy)
                            self.status.set(f"已自动记录特殊奇波：{label}")
                        elif action[0] == "upgrade":
                            cid, cf = action[1], action[2]
                            existing = next((c for c in self.sweep.catches if c.get("id") == cid), None)
                            rel = existing.get("image", "") if existing else ""
                            if catch_bgr is not None and existing is not None:
                                try:
                                    label = cf.name or cf.prefix or existing.get("name") or "闪光奇波"
                                    rel = save_catch_image(
                                        catch_bgr, self.sweep.day, cid, existing.get("region", self.region),
                                        label, existing_rel=rel,
                                    )
                                except OSError:
                                    logging.warning("更新特殊奇波截图失败", exc_info=True)
                            if self.sweep.update_catch(cid, name=cf.name, prefix=cf.prefix, shiny=cf.shiny, image=rel or None):
                                logging.info("已更新特殊奇波记录：%s (shiny=%s)", cf.name or cf.prefix, cf.shiny)
                                self.on_sweep_changed()
                                if self.catch_gallery is not None and self.catch_gallery.winfo_exists():
                                    self.refresh_catch_gallery()
                elif event == "catch_clear":
                    self.catch_monitor.reset()
                elif event == "minimap_kibo":
                    fix_ev, hits_ev, ts_ev = payload
                    actions = self.minimap_kibo_tracker.update(
                        fix_ev, hits_ev, ts_ev, existing_spots=self.sweep.special_spots
                    )
                    if actions:
                        added = refined = 0
                        last_est = True
                        for act in actions:
                            if act[0] == "add":
                                _, track_id, reg, sx, sy, est = act
                                entry = self.sweep.add_special_spot(reg, sx, sy, estimated=est)
                                self.minimap_kibo_tracker.bind_spot(track_id, entry["id"], est)
                                added += 1
                                last_est = est
                                logging.info("小地图发现特殊奇波：%s (%.0f,%.0f, estimated=%s)", reg, sx, sy, est)
                            elif act[0] == "refine":
                                _, _track_id, spot_id, sx, sy, est = act
                                if self.sweep.update_special_spot(spot_id, x=sx, y=sy, estimated=est):
                                    refined += 1
                                    logging.info("小地图特殊奇波坐标校准：%s -> (%.0f,%.0f)", spot_id, sx, sy)
                        if added or refined:
                            self.on_sweep_changed(force_list=False)
                        if added:
                            reg_name = REGIONS.get(fix_ev.region, fix_ev.region)
                            mode_note = "方向推算 ~100m" if last_est else "小地图定位"
                            self.status.set(
                                f"发现 {added} 只特殊奇波（{reg_name} · {mode_note}）"
                                if added > 1 else f"发现特殊奇波坐标（{reg_name} · {mode_note}）"
                            )
                elif event == "minimap_kibo_clear":
                    self.minimap_kibo_tracker.pause()
                elif event == "mount_state":
                    prev_mounted = self.mount_state.mounted
                    self.mount_state = payload
                    self.update_mount_label()
                    if (payload.mounted and not prev_mounted and self.sweep.enabled
                            and self.fix is not None and self.chip.text in ("已定位", "跟踪中(弱)")):
                        if self.sweep.record(self.fix.region, self.fix.x, self.fix.y,
                                             scan_triggered=True, radius_m=SWEEP_RADIUS_METERS):
                            self.on_sweep_changed()
                elif event == "loading":
                    self.show_loading(payload)
                elif event == "frame":
                    generation, fix, state, elapsed, fps, heading = payload
                    if generation != self.generation:
                        continue
                    old_position = (self.fix.region, self.fix.x, self.fix.y) if self.fix else None
                    new_position = (fix.region, fix.x, fix.y) if fix else None
                    if old_position != new_position or self.heading != heading:
                        self.request_draw()
                    if fix:
                        previous = self.fix
                        self.set_region(fix.region)
                        if previous is None and self.follow:
                            self.center = (fix.x, fix.y)
                        if previous is None and self.preview_zoom and not self.follow:
                            self.zoom = self.preview_zoom
                            self.preview_zoom = None
                        if state == "已定位":
                            self.last_located_fix = (fix.region, fix.x, fix.y)
                            self.catch_monitor.reset()
                            if not self.trail or self.trail[-1] != (fix.x, fix.y):
                                self.trail.append((fix.x, fix.y))
                                self.request_draw()
                            if self.sweep.record(fix.region, fix.x, fix.y, radius_m=self.current_sweep_radius()):
                                self.on_sweep_changed()
                    elif self.fix:
                        self.preview_zoom = self.zoom
                        self.trail.clear()
                    self.fix, self.heading = fix, heading
                    if fix and self.follow:
                        self.preview_zoom = None
                    level = "ok" if state == "已定位" else (
                        "wait" if state == FOG_STATE or state.startswith(("跟踪中", "搜索中")) else "off")
                    self.chip.update_state(state, level)
                    score = f"匹配 {fix.score:.2f}  ·  " if fix else ""
                    self.status.set(f"{REGIONS.get(self.region, '')}  ·  {score}{fps:.1f} 帧/秒")
            now = perf_counter()
            self.poll_sweep(now)
            self.poll_overlay(now)
            self.poll_lan(now)
            if self.current_tab == "sweep":
                self.refresh_sweep_list()
            if self.mode == "expanded" and self.fix and self.follow:
                dx, dy = self.fix.x - self.center[0], self.fix.y - self.center[1]
                if dx or dy:
                    animating = True
                    if math.hypot(dx, dy) * self.view_zoom() < .8:
                        self.center = self.fix.x, self.fix.y
                    else:
                        self.center = self.center[0] + dx * .33, self.center[1] + dy * .33
                    self.request_draw()
            if getattr(self, "draw_deferred", False) and not self.overlay.minimized:
                self.request_draw()
        finally:
            self.poll_timer = self.root.after(self._next_poll_ms(animating), self.poll)

    def cancel_timers(self, event):
        if event.widget is not self.root:
            return
        for name in ("poll_timer", "draw_timer", "save_pending",
                     "hotkey_hint_timer", "startup_style_timer", "startup_guard_timer",
                     "compact_topmost_timer"):
            timer = getattr(self, name, None)
            if timer is not None:
                self.root.after_cancel(timer)
                setattr(self, name, None)

    def close(self):
        self._close_target_picker()
        self.overlay.handle.destroy()
        if self.lan:
            self.lan.stop(wait=False)
            self.drain_lan_actions(128)
        if self.lan_start is not None:
            def stop_after_start(future):
                if not future.cancelled() and future.exception() is None:
                    future.result()[0].stop(wait=False)
            self.lan_start.add_done_callback(stop_after_start)
        if self.mode == "expanded":
            current_geom = self.root.geometry()
            if valid_geometry(current_geom) and geometry_on_screen(current_geom):
                self.expanded_geometry = current_geom
        self.store.data["zooms"]["main"][self.region] = self.zoom
        self.store.data["zooms"]["overlay"][self.region] = self.overlay.settings["zoom"]
        if self.save_pending is not None:
            self.root.after_cancel(self.save_pending)
        try:
            self.flush_store()
        except OSError:
            logging.exception("保存用户数据失败")
        try:
            save({**self.settings, "geometry": self.expanded_geometry,
                  "zoom": round(self.zoom, 4), "region": "auto", "last_region": self.region})
        except OSError:
            logging.exception("保存设置失败")
        self.worker.stop.set()
        self.root.destroy()
