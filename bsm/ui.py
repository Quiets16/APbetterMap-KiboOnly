"""主窗口外壳、顶栏/状态栏与主事件轮询。"""
from collections import deque
import logging
import math
from threading import Thread
from time import perf_counter
import tkinter as tk
from tkinter import font as tkfont, messagebox, ttk

from PIL import ImageTk

from .autoswitch import AutoSprint, AutoSwitcher, DismountKeyWatcher, is_process_admin
from .canvas_view import CanvasViewMixin
from .capture import (ancestor, foreground, iconic, is_game_window, is_window,
                      is_window_foreground, monitor_from_window, mouse_down,
                      set_foreground, set_window_pos, show_window, show_window_async,
                      suppress_startup_activation)
from .catch_gallery import CatchGalleryMixin
from .config import DEFAULTS as CONFIG_DEFAULTS, save, valid_geometry
from .feedback_dialog import FeedbackMixin
from .help_dialog import HelpDialogMixin
from .kibo_catch import CatchMonitor
from .lan_panel import LanPanelMixin
from .mapdata import FOG_STATE, REGIONS, ROOT, SIZE, clear_tiles
from .minimap_kibo import MinimapKiboTracker
from .mount import MountState
from .overlay import FloatingController
from .render import (METERS_PER_PIXEL, SPECIAL_KIBO_BASE_SIZE, camera_icon, compact_window_icon,
                     follow_icon, help_icon, hud_minus_icon, hud_plus_icon,
                     last_located_marker, menu_icon, phone_icon, pin, special_kibo_pin, sweep_icon, theme_icon)
from .route_panel import RoutePanelMixin
from .settings_panel import SettingsPanelMixin
from .store import SIDEBAR_WIDTH_DEFAULT, SIDEBAR_WIDTH_MAX, SIDEBAR_WIDTH_MIN, UserStore
from .sweep import SWEEP_RADIUS_METERS, SweepTracker, save_catch_image
from .sweep_panel import SweepPanelMixin
from .teleport_panel import TeleportMixin
from .theme import (C, DWMWCP_DEFAULT, DWMWCP_DONOTROUND, apply_theme, apply_window_chrome,
                    dark_title, recolor, set_noactivate, set_palette)
from .update_dialog import UpdateMixin
from .version import VERSION
from . import widgets
from .widgets import DarkList, Pill, PivotBar, Row, StatusChip, rounded
from .window_chrome import WindowChromeMixin, geometry_on_screen

TABS = (("sweep", "扫图"), ("routes", "路线"), ("settings", "设置"))


class MapWindow(
    WindowChromeMixin,
    UpdateMixin,
    FeedbackMixin,
    CatchGalleryMixin,
    LanPanelMixin,
    HelpDialogMixin,
    RoutePanelMixin,
    SweepPanelMixin,
    TeleportMixin,
    SettingsPanelMixin,
    CanvasViewMixin,
):
    def __init__(self, root, settings, worker, lan_factory, hotkey, switch_hotkey=None, sprint_hotkey=None,
                 sweep_hotkey=None, locate_hotkey=None):
        self.root, self.settings, self.worker = root, settings, worker
        self.store = UserStore()
        self.sweep_draw_key = None
        self.hotkey = hotkey
        self.switch_hotkey = switch_hotkey
        self.sprint_hotkey = sprint_hotkey
        self.sweep_hotkey = sweep_hotkey
        self.locate_hotkey = locate_hotkey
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
        self.dragged = False
        self._was_zoomed = False
        self._pre_collapse_zoom = None
        self._pre_collapse_preview_zoom = None
        self._suppress_resize_draw = False
        self._pin_pan_cache = None
        self._follow_btn_key = None
        self._sidebar_drag = None
        self._sidebar_edge_hover = False
        self._sidebar_wrap_labels = []
        self.follow = True
        self.zoom = min(5, max(.08, float(settings["zoom"])))
        self.map_cache = None
        self.map_photo = None
        self.pin_images = {}
        self.pin_items = {}
        self.marker_view = None
        self.draw_pending = False
        self.draw_deferred = False
        self.draw_timer = None
        self.save_pending = None
        self.dirty_layers = True
        self.current_tab = None
        self.lan_factory = lan_factory
        self.lan = self.lan_start = self.lan_stopping = None
        self.lan_panel = None
        self.lan_qr_url = None
        self._lan_qr_buttons = {}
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
        self.autoswitch = AutoSwitcher(
            self.sweep.switch_keys,
            self.sweep.switch_interval,
            hold_keys=self.sweep.switch_hold_keys(),
        )
        self.autosprint = AutoSprint()
        self.dismount_watcher = DismountKeyWatcher()
        self._dismount_guard_until = 0.0
        self.mount_state = MountState()
        self.star_bond_active = False
        self.ocr_notice = None
        self.catch_monitor = CatchMonitor()
        self.minimap_kibo_tracker = MinimapKiboTracker()
        for c in self.sweep.catches:
            self.minimap_kibo_tracker.mark_caught(c.get("region"), c.get("x", 0), c.get("y", 0),
                                                  self.sweep.special_spots)
        self.last_located_fix = None
        self.special_spot_items = {}
        self._special_kibo_photo = None
        self._last_player_photo = None
        self.catch_gallery = None
        self._gallery_source = None
        self._gallery_photo = None
        self._gallery_items = []
        self.help_dialog = None
        self._help_source = None
        self._help_photo = None
        self._help_wrap_labels = []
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
        self.hud_status_extras = []
        self._init_update_state()
        self._init_teleport_state()
        self.feedback_dialog = None
        self._fb_attachments = []
        self._sync_worker_sweep_flag()

        set_palette(self.store.data.get("theme", "system"))
        self.zoom = self.store.data["zooms"]["main"].get(self.region, self.zoom)
        overlay_zoom = self.store.data["zooms"]["overlay"].get(self.region)
        if overlay_zoom:
            self.overlay.settings["zoom"] = overlay_zoom
        widgets.set_scale(float(root.tk.call("tk", "scaling")) / (96 / 72))  # 高分屏按系统缩放放大
        apply_theme(root)
        root.title(f"蓝原更好的地图 · 一网打尽 v{VERSION}")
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
        root.minsize(480, 360)
        root.wm_attributes("-topmost", self.overlay.settings.get("expanded_topmost", True))

        top = self.topbar = ttk.Frame(root, padding=(10, 6, 10, 6))
        top.pack(fill="x")
        icon_px = round(16 * widgets.SCALE)
        self.sidebar_photo = ImageTk.PhotoImage(menu_icon(icon_px, C.TEXT), master=self.root)
        self.sidebar_button = Pill(top, self.toggle_sidebar, "", compact=True,
                                   icon_image=self.sidebar_photo, subtle=True)
        self.sidebar_button.tip = "展开侧栏" if self.store.data["collapsed"] else "收起侧栏"
        self.sweep_photo = ImageTk.PhotoImage(
            sweep_icon(icon_px, C.ON_TEXT if self.sweep.enabled else C.TEXT), master=self.root
        )
        self.sweep_button = Pill(top, self.toggle_sweep, "扫图", compact=True,
                                 icon_image=self.sweep_photo)
        self.follow_photo = ImageTk.PhotoImage(
            follow_icon(icon_px, C.ON_TEXT if self.follow else C.TEXT, active=self.follow), master=self.root
        )
        self.follow_button = Pill(top, self.toggle_follow, "跟随中", compact=True,
                                  icon_image=self.follow_photo)
        actions = ttk.Frame(top)
        self.zoom_out_photo = ImageTk.PhotoImage(hud_minus_icon(round(14 * widgets.SCALE), C.TEXT), master=self.root)
        self.zoom_in_photo = ImageTk.PhotoImage(hud_plus_icon(round(14 * widgets.SCALE), C.TEXT), master=self.root)
        self.zoom_out_button = Pill(actions, lambda: self.adjust_zoom(-2), "", compact=True,
                                    icon_image=self.zoom_out_photo, subtle=True)
        self.zoom_out_button.tip = "缩小地图"
        self.zoom_out_button.pack(side="left", padx=(4, 1))
        self.zoom_in_button = Pill(actions, lambda: self.adjust_zoom(2), "", compact=True,
                                   icon_image=self.zoom_in_photo, subtle=True)
        self.zoom_in_button.tip = "放大地图"
        self.zoom_in_button.pack(side="left", padx=1)
        self.update_sweep_button()
        self.update_follow()
        self._refresh_hotkey_tips()
        self.tools = ttk.Frame(top)
        self.lan_photo = ImageTk.PhotoImage(
            phone_icon(round(17 * widgets.SCALE), C.TEXT), master=self.root
        )
        self.lan_clients = 0
        self.lan_button = Pill(self.tools, self.toggle_lan_panel, "", compact=True,
                               icon_image=self.lan_photo, subtle=True)
        self.lan_button.tip = "手机局域网查看与控制"
        self.lan_button.pack(side="left", padx=(2, 0))
        self.theme_photo = ImageTk.PhotoImage(
            theme_icon(icon_px, C.TEXT, dark=C.name == "dark"), master=self.root
        )
        self.theme_button = Pill(self.tools, self.toggle_theme, "", compact=True,
                                 icon_image=self.theme_photo, subtle=True)
        self.theme_button.pack(side="left", padx=(2, 0))
        self.update_theme_button()
        self.help_photo = ImageTk.PhotoImage(help_icon(icon_px, C.TEXT), master=self.root)
        self.help_button = Pill(self.tools, self.open_help_dialog, "", compact=True,
                                icon_image=self.help_photo, subtle=True)
        self.help_button.tip = "使用说明与刷新机制"
        self.help_button.pack(side="left", padx=(2, 0))
        self.win_controls = ttk.Frame(top)
        self.compact_photo = ImageTk.PhotoImage(compact_window_icon(icon_px, C.TEXT), master=self.root)
        self.compact_button = Pill(self.win_controls, self.enter_compact, "", compact=True,
                                   icon_image=self.compact_photo, subtle=True)
        self.compact_button.tip = f"收起为穿透小窗 ({self.overlay.settings['hotkey']})"
        self.compact_button.pack(side="left")

        fixed = self._toolbar_widgets = (self.sidebar_button, self.sweep_button, self.follow_button,
                                         actions, self.tools, self.win_controls)
        toolbar_layout = None

        def arrange_toolbar(event):
            nonlocal toolbar_layout
            row = used = 0
            layout = []
            for widget in fixed:
                width = widget.winfo_reqwidth()
                if used and used + width > event.width - 20:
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
            right_set = {self.win_controls, self.tools}
            for i in range(row + 1):
                row_items = [widget for widget, r_idx in zip(fixed, layout) if r_idx == i]
                left_items = [w for w in row_items if w not in right_set]
                right_items = [w for w in row_items if w in right_set]
                for widget in left_items:
                    pad = (6, 0) if widget in (self.sweep_button, self.follow_button) else 0
                    widget.pack(in_=toolbar_rows[i], side="left", padx=pad)
                    widget.tk.call("raise", widget._w, toolbar_rows[i]._w)
                for widget in reversed(right_items):
                    pad = (6, 0) if widget is self.win_controls else 0
                    widget.pack(in_=toolbar_rows[i], side="right", padx=pad)
                    widget.tk.call("raise", widget._w, toolbar_rows[i]._w)

        toolbar_rows = [ttk.Frame(top) for _ in fixed]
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
        status_row = self.status_row = tk.Frame(status_bar, bg=C.STATUS)
        status_row.pack(fill="x", padx=6, pady=3)
        self.chip = StatusChip(status_row, command=self.open_target_window_picker, background=C.STATUS)
        self.chip.pack(side="left", padx=(0, 6))
        tk.Frame(status_row, width=1, height=round(14 * widgets.SCALE), bg=C.BORDER).pack(
            side="left", padx=(0, 8), pady=4)
        ttk.Label(status_row, textvariable=display, style="Status.TLabel").pack(side="left")
        self.sweep_status = tk.StringVar()
        ttk.Label(status_row, textvariable=self.sweep_status, style="Status.TLabel").pack(
            side="left", padx=(4, 0))
        self.status_note_lbl = ttk.Label(status_row, text="点位源自游戏配置", style="Status.TLabel")
        self.status_note_lbl.pack(side="right", padx=(8, 4))
        self.update_badge_btn = Pill(
            status_row, self.open_update_dialog, "", kind="primary",
            compact=True, background=C.STATUS,
        )
        self.update_badge_btn.tip = "点击查看新版本更新日志并下载"

        def _toggle_status_note(event):
            if event.width < round(620 * widgets.SCALE):
                if self.status_note_lbl.winfo_manager():
                    self.status_note_lbl.pack_forget()
            elif not self.status_note_lbl.winfo_manager():
                self.status_note_lbl.pack(side="right", padx=(8, 4))

        status_row.bind("<Configure>", _toggle_status_note)

        body = self.body = ttk.Frame(root)
        body.pack(fill="both", expand=True)
        self.sidebar_width = int(self.store.data.get("sidebar_width", SIDEBAR_WIDTH_DEFAULT))
        self.sidebar = ttk.Frame(body, width=round(self.sidebar_width * widgets.SCALE), padding=(10, 8, 10, 8))
        self.sidebar.pack_propagate(False)
        self.overlay_key_notice = tk.StringVar()
        self.build_sidebar()
        self._restore_target_window_preference()
        self.canvas = tk.Canvas(body, background=C.CANVAS, highlightthickness=0)
        self.canvas.pack(side="right", fill="both", expand=True)
        self._build_map_region_bar()
        self.build_lan_panel()
        self.sidebar_edge = tk.Canvas(
            body, width=max(5, round(5 * widgets.SCALE)), bg=C.PANEL,
            highlightthickness=0, cursor="sb_h_double_arrow",
        )
        self.sidebar_edge.bind("<Configure>", lambda _: self._paint_sidebar_edge())
        self.sidebar_edge.bind("<Enter>", lambda _: self._set_sidebar_edge_hover(True))
        self.sidebar_edge.bind("<Leave>", lambda _: self._set_sidebar_edge_hover(False))
        self.sidebar_edge.bind("<ButtonPress-1>", self._start_sidebar_resize)
        self.sidebar_edge.bind("<B1-Motion>", self._drag_sidebar_resize)
        self.sidebar_edge.bind("<ButtonRelease-1>", self._end_sidebar_resize)
        self.layout_sidebar()
        self.refresh_pois()

        c = self.canvas
        self.map_item = c.create_image(0, 0, anchor="nw")
        self.trail_items = []
        self.ring = c.create_oval(0, 0, 0, 0, outline=C.ACCENT, width=2, state="hidden")
        self.last_player = c.create_image(0, 0, state="hidden")
        self.player = c.create_image(0, 0, state="hidden")
        self.player_photos = {}
        self.scale_font = tkfont.Font(c, family="Microsoft YaHei UI", size=10)
        self.scale_bg = rounded(c, 0, 0, 40, 35, 6, fill=C.FIELD, outline=C.BORDER,
                                state="hidden", tags=("scale",))
        self.scale_text = c.create_text(0, 0, anchor="nw", font=self.scale_font,
                                        fill=C.TEXT, state="hidden", tags=("scale",))
        self.scale_line = c.create_line(0, 0, 0, 0, fill=C.TEXT, width=2,
                                        state="hidden", tags=("scale",))
        self.scale_key = None
        self.tooltip_box = rounded(c, 0, 0, 20, 20, 6, fill=C.FIELD, outline=C.BORDER_STRONG, state="hidden")
        self.tooltip = c.create_text(0, 0, fill=C.TEXT, anchor="nw", state="hidden",
                                     font=("Microsoft YaHei UI", 10))
        # 紧凑小窗模式下的画布 HUD 覆层元素（直接绘在主画布顶层）
        self.hud_border = c.create_rectangle(0, 0, 0, 0, width=2, state="hidden")
        self.hud_status_font = tkfont.Font(c, family="Microsoft YaHei UI", size=9)
        self.hud_status_bg = rounded(c, 0, 0, 40, 24, 5, fill=C.PANEL, outline=C.BORDER, state="hidden")
        self.hud_status = c.create_text(0, 0, anchor="nw", font=self.hud_status_font, state="hidden")
        self.hud_hint_bg = rounded(c, 0, 0, 40, 24, 5, fill=C.PANEL, outline=C.BORDER, state="hidden")
        self.hud_hint = c.create_text(0, 0, anchor="sw", justify="left",
                                      font=("Microsoft YaHei UI", 9), state="hidden")
        self.hud_keys_bg = rounded(c, 0, 0, 40, 22, 5, fill=C.PANEL, outline=C.BORDER, state="hidden")
        self.hud_keys_font = tkfont.Font(c, family="Microsoft YaHei UI", size=8)
        self.hud_keys = c.create_text(0, 0, anchor="sw", font=self.hud_keys_font, state="hidden")
        self.hud_grip = c.create_line(0, 0, 0, 0, width=2, state="hidden")

        c.bind("<Configure>", self.resize_canvas)
        c.bind("<MouseWheel>", self.wheel)
        c.bind("<ButtonPress-1>", self.press)
        c.bind("<ButtonRelease-1>", self.release)
        c.bind("<Double-Button-1>", self.double_click)
        c.bind("<Button-3>", self.right_click)
        c.bind("<B1-Motion>", self.drag)
        c.bind("<Motion>", self.hover)
        c.bind("<Leave>", lambda _: self.hide_tooltip())
        root.bind("<KeyPress-f>", self.follow_key)
        root.bind("<KeyPress-F>", self.follow_key)
        root.bind("<KeyPress-s>", self.sweep_key)
        root.bind("<KeyPress-S>", self.sweep_key)
        root.bind("<Escape>", self._escape_pressed, add="+")
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.report_callback_exception = self.callback_error
        root.bind("<Destroy>", self.cancel_timers, add="+")
        self._fit_default_geometry()
        self.poll_timer = root.after(40, self.poll)
        if self.lan_settings().get("enabled"):
            self.start_lan()

    def _root_dir(self):
        return ROOT

    def _start_thread(self, target, name):
        Thread(target=target, name=name, daemon=True).start()

    def _build_map_region_bar(self):
        bar = self.map_region_bar = tk.Frame(
            self.canvas, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER,
            padx=4, pady=3,
        )
        self.map_region_btns = {}
        for idx, (reg, label) in enumerate((("xysg", "新芽山谷"), ("fls", "弗利斯"))):
            btn = Pill(
                bar, lambda r=reg: self.switch_map_region(r), label,
                compact=True, background=C.FIELD,
            )
            btn.pack(side="left", padx=(0 if idx == 0 else 4, 0))
            self.map_region_btns[reg] = btn
        self.route_region_btns = self.map_region_btns
        self.update_region_switcher()
        self._layout_map_region_bar()

    def _layout_map_region_bar(self):
        bar = getattr(self, "map_region_bar", None)
        if bar is None or not bar.winfo_exists():
            return
        if self.mode == "expanded":
            bar.place(in_=self.canvas, relx=1.0, rely=1.0, x=-10, y=-10, anchor="se")
            bar.lift()
        else:
            bar.place_forget()

    def update_region_switcher(self):
        btns = getattr(self, "map_region_btns", None)
        if not btns:
            return
        for reg, btn in btns.items():
            label = "新芽山谷" if reg == "xysg" else "弗利斯"
            btn.update_label(label, self.region == reg)

    def switch_map_region(self, region):
        if region not in REGIONS or self.region == region:
            return
        self.follow = False
        self.update_follow()
        self.set_region(region)
        if self.fix is None:
            from .routes import active_segments
            if self.current_tab == "routes" and active_segments(self.region, self.route_state()):
                self.fit_active_route()
            else:
                self.preview_zoom = None
                min_x, min_y, max_x, max_y = self._layer_bounds()
                self.center = (0.5 * (min_x + max_x), 0.5 * (min_y + max_y))
                self.request_draw()

    def build_sidebar(self):
        self.tab_bar = PivotBar(self.sidebar, TABS, self.show_tab, "sweep")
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

    def last_located_image(self):
        if self._last_player_photo is None:
            size = round(48 * max(1.0, widgets.SCALE))
            self._last_player_photo = ImageTk.PhotoImage(last_located_marker(size), master=self.root)
        return self._last_player_photo

    def make_list(self, parent):
        listing = DarkList(parent, lambda i: self.jump(listing.points[i]), self.pin_image)
        return listing

    def set_list(self, listing, points, labels, suffixes=None, colors=None):
        selected = next((i for i, point in enumerate(points) if point == self.selected), None)
        listing.points = points
        suffixes = suffixes if suffixes is not None else ("",) * len(points)
        colors = colors if colors is not None else (None,) * len(points)
        listing.set_rows((Row(label, point.category, suffix, color=color)
                          for point, label, suffix, color in zip(points, labels, suffixes, colors)), selected)

    def _paint_sidebar_edge(self):
        edge = getattr(self, "sidebar_edge", None)
        if edge is None:
            return
        w, h = edge.winfo_width(), edge.winfo_height()
        if w <= 1 or h <= 1:
            return
        edge.configure(bg=C.PANEL)
        edge.delete("all")
        active = self._sidebar_edge_hover or self._sidebar_drag is not None
        cx = w // 2
        edge.create_line(cx, 0, cx, h, fill=C.ACCENT if active else C.BORDER,
                         width=2 if active else 1)

    def _set_sidebar_edge_hover(self, hovered):
        if hovered != self._sidebar_edge_hover:
            self._sidebar_edge_hover = hovered
            self._paint_sidebar_edge()

    def _start_sidebar_resize(self, event):
        if self.mode == "expanded" and not self.store.data["collapsed"]:
            cur_w = self.sidebar.winfo_width()
            if cur_w <= 1:
                cur_w = round(self.sidebar_width * widgets.SCALE)
            self._sidebar_drag = (event.x_root, cur_w)
            self._paint_sidebar_edge()

    def _apply_sidebar_width(self, width_px):
        scale = widgets.SCALE
        body_w = self.body.winfo_width()
        min_px = round(SIDEBAR_WIDTH_MIN * scale)
        max_px = round(SIDEBAR_WIDTH_MAX * scale)
        if body_w > min_px + 260:
            max_px = min(max_px, body_w - 260)
        clamped_px = max(min_px, min(max_px, int(round(width_px))))
        logical = int(round(clamped_px / scale))
        self.sidebar_width = max(SIDEBAR_WIDTH_MIN, min(SIDEBAR_WIDTH_MAX, logical))
        self.sidebar.configure(width=clamped_px)
        self._update_sidebar_wraplengths(clamped_px)

    def _update_sidebar_wraplengths(self, sidebar_px):
        inner = max(180, sidebar_px - round(36 * widgets.SCALE))
        for lbl in getattr(self, "_sidebar_wrap_labels", ()):
            try:
                if lbl.winfo_exists():
                    lbl.configure(wraplength=inner)
            except tk.TclError:
                pass
        if hasattr(self, "admin_status_lbl") and self.admin_status_lbl.winfo_exists():
            extra = 0 if self.is_admin else round(82 * widgets.SCALE)
            self.admin_status_lbl.configure(wraplength=max(120, inner - extra))

    def _drag_sidebar_resize(self, event):
        if self._sidebar_drag is None or self.mode != "expanded":
            return
        x0, w0 = self._sidebar_drag
        self._apply_sidebar_width(w0 + (event.x_root - x0))

    def _end_sidebar_resize(self, _):
        if self._sidebar_drag is not None:
            self._sidebar_drag = None
            self.store.data["sidebar_width"] = self.sidebar_width
            self.schedule_save()
            self._paint_sidebar_edge()

    def layout_sidebar(self):
        if self.mode != "expanded":
            return
        collapsed = self.store.data["collapsed"]
        icon_px = round(16 * widgets.SCALE)
        self.sidebar_photo = ImageTk.PhotoImage(menu_icon(icon_px, C.TEXT), master=self.root)
        self.sidebar_button.icon_image = self.sidebar_photo
        self.sidebar_button.update_label("")
        self.sidebar_button.tip = "展开侧栏" if collapsed else "收起侧栏"
        if collapsed:
            self.sidebar.pack_forget()
            self.sidebar_edge.pack_forget()
        else:
            self.sidebar.pack(side="left", fill="y", before=self.canvas)
            self.sidebar_edge.pack(side="left", fill="y", before=self.canvas)
            self._paint_sidebar_edge()

    def toggle_sidebar(self):
        collapsing = not self.store.data["collapsed"]
        self.store.data["collapsed"] = collapsing
        if self.mode == "expanded":
            self._suppress_resize_draw = True
            try:
                self.layout_sidebar()
                self.root.update_idletasks()
            finally:
                self._suppress_resize_draw = False
            cw = max(1, self.canvas.winfo_width())
            ch = max(1, self.canvas.winfo_height())
            cover_zoom = max(cw, ch) / SIZE
            if collapsing:
                if self.fix is None:
                    if self.preview_zoom is not None and self.preview_zoom < cover_zoom:
                        self._pre_collapse_preview_zoom = self.preview_zoom
                        self.preview_zoom = cover_zoom
                elif self.zoom < cover_zoom:
                    self._pre_collapse_zoom = self.zoom
                    self.zoom = cover_zoom
            else:
                prev_preview = getattr(self, "_pre_collapse_preview_zoom", None)
                if prev_preview is not None and self.fix is None:
                    self.preview_zoom = prev_preview
                self._pre_collapse_preview_zoom = None
                prev = getattr(self, "_pre_collapse_zoom", None)
                if prev is not None and self.fix is not None:
                    self.zoom = prev
                self._pre_collapse_zoom = None
            self.map_cache = None
            self.marker_view = None
            self._pin_pan_cache = None
            self.dirty_layers = True
            if not self.follow or self.fix is None:
                self.center = self.clamped(*self.center)
            if self.draw_pending and getattr(self, "draw_timer", None) is not None:
                try:
                    self.root.after_cancel(self.draw_timer)
                except tk.TclError:
                    pass
                self.draw_timer = None
                self.draw_pending = False
            self.draw()
        else:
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

    def jump(self, point, *, min_zoom=0.4):
        if point is None:
            return
        self.hide_teleport_popover()
        self.follow = False
        self.update_follow()
        if self.fix is None:
            self.preview_zoom = max(min_zoom, self.view_zoom())
        else:
            self.zoom = max(min_zoom, self.zoom)
        self.center = self.clamped(point.x, point.y)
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
        preserve_game = bool(previous and is_game_window(previous))
        if preserve_game:
            with suppress_startup_activation():
                self.root.update_idletasks()
                child = self.root.winfo_id()
                hwnd = ancestor(child, 2) or child
                before_map = hwnd and hwnd != child
                if before_map:
                    previous_style = set_noactivate(hwnd, True)
                    dark_title(hwnd, C.name == "dark")
                    apply_window_chrome(hwnd, C.name == "dark", caption_hex=C.PANEL, corner=DWMWCP_DEFAULT)
                self.root.deiconify()
                self.root.update_idletasks()
                hwnd = ancestor(child, 2) or child
                if not before_map:
                    previous_style = set_noactivate(hwnd, True)
                    dark_title(hwnd, C.name == "dark")
                    apply_window_chrome(hwnd, C.name == "dark", caption_hex=C.PANEL, corner=DWMWCP_DEFAULT)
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
        else:
            # 从资源管理器/桌面主动双击启动时正常激活并置前，避免被原窗口遮挡造成“点击没反应”的错觉。
            self.root.update_idletasks()
            self.root.deiconify()
            self.root.update_idletasks()
            child = self.root.winfo_id()
            hwnd = ancestor(child, 2) or child
            dark_title(hwnd, C.name == "dark")
            apply_window_chrome(hwnd, C.name == "dark", caption_hex=C.PANEL, corner=DWMWCP_DEFAULT)
            self.overlay.attach(hwnd, self.root.winfo_id(), self.body.winfo_id(), self.canvas.winfo_id())
            self.overlay.apply_window_mode("expanded", editing=False)
            show_window(hwnd, 5)  # SW_SHOW
            set_foreground(hwnd)

    def wake_main_window(self):
        """响应重复双击 exe 的唤醒消息：还原最小化/退出小窗穿透态并把主窗拉回可见前台。"""
        if self.mode == "compact":
            self.enter_expanded()
        elif self.overlay.minimized:
            self.overlay.restore()
        hwnd = self.overlay.hwnd
        if hwnd:
            try:
                if not monitor_from_window(hwnd, 0):  # MONITOR_DEFAULTTONULL
                    set_window_pos(hwnd, None, 80, 80, 0, 0, 0x0001 | 0x0004)  # NOSIZE | NOZORDER
            except OSError:
                pass
            show_window_async(hwnd, 9 if iconic(hwnd) else 5)  # SW_RESTORE / SW_SHOW
            set_foreground(hwnd)
        try:
            self.root.lift()
        except tk.TclError:
            pass
        self._flush_pending_update_popup()

    # —— 模式切换：展开态 <-> 紧凑小窗穿透态 ——
    def enter_compact(self, *, editing=False):
        if self.mode == "compact" and self.overlay.editing == editing:
            return
        if self.mode == "expanded":
            try:
                was_zoomed = self.root.state() == "zoomed"
            except tk.TclError:
                was_zoomed = False
            self._was_zoomed = was_zoomed
            if not was_zoomed:
                current_geom = self.root.geometry()
                if valid_geometry(current_geom) and geometry_on_screen(current_geom):
                    self.expanded_geometry = current_geom
            else:
                try:
                    self.root.state("normal")
                except tk.TclError:
                    pass
            self.store.data["zooms"]["main"][self.region] = self.zoom
        self.cancel_hotkey_capture()
        self.hide_lan_panel()
        self.hide_teleport_popover()
        self._hide_teleport_banner()
        self.hide_tooltip()
        self.overlay_banner.pack_forget()
        self.topbar.pack_forget()
        self.top_sep.pack_forget()
        self.sidebar.pack_forget()
        self.sidebar_edge.pack_forget()
        self.status_bar.pack_forget()
        self.mode = "compact"
        self._layout_map_region_bar()
        if self.compact_topmost_timer is not None:
            self.root.after_cancel(self.compact_topmost_timer)
            self.compact_topmost_timer = None
        self.overlay.minimized = False
        self.overlay.last_input = perf_counter()
        self.overlay.rect = None
        try:
            self.root.minsize(1, 1)
        except tk.TclError:
            pass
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
            if self.overlay.hwnd:
                set_foreground(self.overlay.hwnd)
            try:
                self.root.lift()
            except tk.TclError:
                pass
        if self.mode == "expanded":
            if tab:
                self.show_tab(tab)
            self._flush_pending_update_popup()
            return
        self.mode = "expanded"
        try:
            self.root.minsize(480, 360)
        except tk.TclError:
            pass
        self.overlay.apply_window_mode("expanded", editing=False)
        self.topbar.pack(fill="x", before=self.body)
        self.top_sep.pack(fill="x", before=self.body)
        self.status_bar.pack(side="bottom", fill="x", before=self.body)
        self.layout_sidebar()
        self._layout_map_region_bar()
        try:
            self._apply_centered_expanded_geometry()
            if self._was_zoomed:
                self._was_zoomed = False
                self.root.state("zoomed")
        except tk.TclError:
            pass
        if self.overlay.hwnd:
            set_foreground(self.overlay.hwnd)
        if tab:
            self.show_tab(tab)
        self.sync_overlay_controls()
        self.map_cache = None
        self.marker_view = None
        self._pin_pan_cache = None
        self.dirty_layers = True
        self.hud_chrome_key = None
        self.request_draw()
        self._flush_pending_update_popup()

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
            card.place(relx=1, rely=1, x=-12, y=-54, anchor="se")
        else:
            card.place(relx=.5, rely=.5, anchor="center")
        card.lift()

    def callback_error(self, error_type, error, traceback):
        logging.error("界面错误", exc_info=(error_type, error, traceback))
        self.status.set("界面错误，请查看日志")

    def set_region(self, region, *, remember_zoom=True, preserve_search=False):
        if self.region != region:
            if remember_zoom:
                self.swap_region_zoom(self.region, region)
            self.region = region
            self.hide_teleport_popover()
            min_x, min_y, max_x, max_y = self._layer_bounds()
            self.center = (0.5 * (min_x + max_x), 0.5 * (min_y + max_y))
            self.trail.clear()
            self.select_point(None)
            self.selected_route_segment = None
            self.route_version += 1
            self.refresh_pois()
            self.update_region_switcher()
            self.lan_sweep_dirty = True
            self.refresh_sweep_ui(force_list=True)
            self.refresh_routes_ui()

    REGION_ZOOM_FACTOR = {}
    LOCATE_MIN_ZOOM = 0.75

    def _locate_zoom(self, region=None):
        """点击「定位」时采用的最低放大倍率。"""
        reg = self.region if region is None else region
        return min(5.0, self.LOCATE_MIN_ZOOM * self.REGION_ZOOM_FACTOR.get(reg, 1.0))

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

    def _locate_target(self):
        """返回可用的定位回中目标 (region, x, y, is_live)，定位丢失时回退到会话内最后一次有效坐标。"""
        if self.fix is not None:
            return self.fix.region, float(self.fix.x), float(self.fix.y), True
        last = getattr(self, "last_located_fix", None)
        if last is not None:
            return last[0], float(last[1]), float(last[2]), False
        return None

    def recenter(self):
        target = self._locate_target()
        self.follow = True
        if target is not None:
            region, tx, ty, is_live = target
            if region != self.region and region in REGIONS:
                self.set_region(region)
            locate_z = self._locate_zoom(region)
            if is_live:
                self.zoom = max(self.zoom, locate_z)
                self.preview_zoom = None
                target_z = self.zoom
            else:
                target_z = max(self._expanded_view_zoom(), locate_z)
                self.preview_zoom = target_z
                self.zoom = max(self.zoom, target_z)
            self.center = self.clamped(tx, ty, zoom=target_z)
        else:
            self.preview_zoom = None
            min_x, min_y, max_x, max_y = self._layer_bounds()
            self.center = (0.5 * (min_x + max_x), 0.5 * (min_y + max_y))
        self.update_follow()
        self.dirty_layers = True
        self.request_draw()

    def _refresh_hotkey_tips(self):
        cfg = self.overlay.settings
        if hasattr(self, "sweep_button"):
            sw_key = cfg.get("sweep_hotkey") or "S"
            self.sweep_button.tip = f"开启或暂停今日奇波扫图（{sw_key}）"
        if hasattr(self, "follow_button"):
            loc_key = cfg.get("locate_hotkey") or "F"
            self.follow_button.tip = f"放大定位并跟随当前/最后一次位置（{loc_key}）"
        if hasattr(self, "compact_button"):
            self.compact_button.tip = f"收起为穿透小窗 ({cfg['hotkey']})"

    def _refresh_topbar_icons(self):
        icon_px = round(16 * widgets.SCALE)
        if hasattr(self, "sidebar_button"):
            self.sidebar_photo = ImageTk.PhotoImage(menu_icon(icon_px, C.TEXT), master=self.root)
            self.sidebar_button.icon_image = self.sidebar_photo
            self.sidebar_button.paint()
        if hasattr(self, "sweep_button"):
            self.update_sweep_button()
        if hasattr(self, "follow_button"):
            self.update_follow()
        if hasattr(self, "zoom_out_button"):
            self.zoom_out_photo = ImageTk.PhotoImage(hud_minus_icon(round(14 * widgets.SCALE), C.TEXT), master=self.root)
            self.zoom_out_button.icon_image = self.zoom_out_photo
            self.zoom_out_button.paint()
        if hasattr(self, "zoom_in_button"):
            self.zoom_in_photo = ImageTk.PhotoImage(hud_plus_icon(round(14 * widgets.SCALE), C.TEXT), master=self.root)
            self.zoom_in_button.icon_image = self.zoom_in_photo
            self.zoom_in_button.paint()
        if hasattr(self, "lan_button"):
            self.update_lan_button(getattr(self, "lan_clients", 0), refresh_icon=True)
        if hasattr(self, "theme_button"):
            self.update_theme_button()
        if hasattr(self, "help_button"):
            self.help_photo = ImageTk.PhotoImage(help_icon(icon_px, C.TEXT), master=self.root)
            self.help_button.icon_image = self.help_photo
            self.help_button.paint()
        if hasattr(self, "compact_button"):
            self.compact_photo = ImageTk.PhotoImage(compact_window_icon(icon_px, C.TEXT), master=self.root)
            self.compact_button.icon_image = self.compact_photo
            self.compact_button.paint()
        if hasattr(self, "catch_gallery_btn"):
            self.camera_photo = ImageTk.PhotoImage(
                camera_icon(round(14 * widgets.SCALE), C.TEXT), master=self.root
            )
            self.catch_gallery_btn.icon_image = self.camera_photo
            self.catch_gallery_btn.paint()

    def update_theme_button(self):
        if hasattr(self, "theme_button"):
            icon_px = round(16 * widgets.SCALE)
            self.theme_photo = ImageTk.PhotoImage(
                theme_icon(icon_px, C.TEXT, dark=C.name == "dark"), master=self.root
            )
            self.theme_button.icon_image = self.theme_photo
            self.theme_button.update_label("")
            self.theme_button.tip = "切换到浅色外观" if C.name == "dark" else "切换到深色外观"

    def toggle_theme(self):
        """深色 / 浅色切换：调色板换掉后，把已有控件原地改色，不重建界面。"""
        mapping = set_palette("light" if C.name == "dark" else "dark")
        apply_theme(self.root)
        recolor(self.root, mapping)
        self._paint_sidebar_edge()
        self.overlay.handle.paint()
        try:
            hwnd = ancestor(self.root.winfo_id(), 2)
            dark_title(hwnd, C.name == "dark")
            apply_window_chrome(
                hwnd, C.name == "dark", caption_hex=C.PANEL,
                corner=DWMWCP_DONOTROUND if self.mode == "compact" else DWMWCP_DEFAULT,
            )
        except Exception:  # noqa: BLE001 — 标题栏改色失败不影响使用
            logging.exception("标题栏改色失败")
        self.update_theme_button()
        self._refresh_topbar_icons()
        self._recolor_help_dialog(mapping)
        self._recolor_target_picker(mapping)
        self._recolor_catch_gallery(mapping)
        self._recolor_update_dialog(mapping)
        self._recolor_feedback_dialog(mapping)
        self.store.data["theme"] = C.name
        self.schedule_save()
        self.scale_key = None
        self.map_cache = None
        self.marker_view = None
        self.hud_chrome_key = None
        self.request_draw()

    def toggle_follow(self):
        """智能合一的定位/跟随控制：未跟随时放大回中并开启跟随；已在跟随时若视角偏离、跨区或缩放过小先飞回并放大，否则解除跟随。"""
        if not self.follow:
            self.recenter()
            return
        target = self._locate_target()
        if target is not None:
            region, tx, ty, _is_live = target
            cx, cy = self.center
            cur_z = self._expanded_view_zoom()
            clx, cly = self.clamped(tx, ty, zoom=cur_z)
            dist_px = min(math.hypot(cx - tx, cy - ty), math.hypot(cx - clx, cy - cly)) * cur_z
            if region != self.region or dist_px > 6.0 or cur_z < self._locate_zoom(region) - 1e-6:
                self.recenter()
                return
        self.follow = False
        self.update_follow()

    def update_follow(self):
        icon_px = round(16 * widgets.SCALE)
        key = (bool(self.follow), C.name, icon_px)
        if getattr(self, "_follow_btn_key", None) == key:
            return
        self._follow_btn_key = key
        color = C.ON_TEXT if self.follow else C.TEXT
        self.follow_photo = ImageTk.PhotoImage(
            follow_icon(icon_px, color, active=self.follow), master=self.root
        )
        self.follow_button.icon_image = self.follow_photo
        self.follow_button.update_label("跟随中" if self.follow else "定位", self.follow)

    def follow_key(self, event):
        if (self.hotkey_capture is None
                and not isinstance(event.widget, (tk.Entry, ttk.Entry, ttk.Combobox, tk.Text))
                and not event.state & (0x4 | 0x20000)):
            self.toggle_follow()

    def _escape_pressed(self, _):
        if self.hotkey_capture is None:
            self.hide_lan_panel()
            self.hide_teleport_popover()
            if self.is_teleporting():
                self.cancel_auto_teleport("检测到按下 Esc，已中止自动传送")

    def _next_poll_ms(self, animating):
        if animating or self.drag_origin is not None or self.is_teleporting():
            return 40
        if getattr(self, "_update_downloading", False):
            return 60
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

    def _apply_catch_action(self, action):
        if not action:
            return
        kind = action[0]
        commit_reason = getattr(self.catch_monitor, "last_commit_reason", "")
        if kind == "new":
            cf = action[1]
            catch_bgr = action[2] if len(action) > 2 else None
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
            diff_str = f"{cf.frame_diff:.2f}" if getattr(cf, "frame_diff", None) is not None else "-"
            logging.info(
                "已自动记录特殊奇波：%s (%s %.0f,%.0f, commit=%s, strong=%s, diff=%s, sharp=%.1f)",
                label, reg, cx, cy, commit_reason or "-", getattr(cf, "strong_anchor", False),
                diff_str, float(getattr(cf, "sharpness", 0.0) or 0.0),
            )
            self.status.set(f"已自动记录特殊奇波：{label}")
        elif kind == "upgrade":
            cid, cf = action[1], action[2]
            catch_bgr = action[3] if len(action) > 3 else None
            existing = next((c for c in self.sweep.catches if c.get("id") == cid), None)
            rel = existing.get("image", "") if existing else ""
            image_updated = False
            if catch_bgr is not None and existing is not None:
                try:
                    label = cf.name or cf.prefix or existing.get("name") or "闪光奇波"
                    new_rel = save_catch_image(
                        catch_bgr, self.sweep.day, cid, existing.get("region", self.region),
                        label, existing_rel=rel,
                    )
                    if new_rel:
                        rel = new_rel
                        image_updated = True
                except OSError:
                    logging.warning("更新特殊奇波截图失败", exc_info=True)
            meta_updated = self.sweep.update_catch(
                cid, name=cf.name, prefix=cf.prefix, shiny=cf.shiny, image=rel or None
            )
            if meta_updated or image_updated:
                logging.info(
                    "已更新特殊奇波记录：%s (shiny=%s, reason=%s)",
                    cf.name or cf.prefix or "闪光奇波", cf.shiny, commit_reason or "upgrade",
                )
                self.on_sweep_changed()
                if self.catch_gallery is not None and self.catch_gallery.winfo_exists():
                    self.refresh_catch_gallery()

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
                    if self.fix is None and isinstance(payload, str) and payload.startswith("正在校准"):
                        self.chip.update_state(payload, "wait")
                        self.hud_chrome_key = None
                        self.request_draw()
                elif event == "ocr_capability":
                    self.ocr_notice = payload
                    if payload:
                        self.status.set(payload)
                elif event == "catch_frame":
                    if not self.sweep.catch_screenshot:
                        self.catch_monitor.reset()
                        continue
                    cf_payload, catch_bgr = payload if isinstance(payload, tuple) else (payload, None)
                    now_event = perf_counter()
                    self.autoswitch.pause_for(2.5, now_event)
                    self.autosprint.pause_for(2.5, now_event)
                    action = self.catch_monitor.evaluate(cf_payload, now_event, shot=catch_bgr)
                    self._apply_catch_action(action)
                elif event == "catch_pause":
                    if self.sweep.catch_screenshot:
                        self._apply_catch_action(self.catch_monitor.flush_pending(perf_counter()))
                    else:
                        self.catch_monitor.reset()
                elif event == "catch_clear":
                    if self.sweep.catch_screenshot:
                        self._apply_catch_action(self.catch_monitor.flush_on_exit(perf_counter()))
                    else:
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
                elif event == "star_bond_state":
                    active_sb = bool(payload) and bool(self.sweep.enabled)
                    if active_sb != self.star_bond_active:
                        self.star_bond_active = active_sb
                        self.update_mount_label()
                        self.hud_chrome_key = None
                        if self.mode == "compact":
                            self.request_draw()
                elif event == "mount_state":
                    if payload.mounted and perf_counter() < self._dismount_guard_until:
                        continue
                    prev_mounted = self.mount_state.mounted
                    self.mount_state = payload
                    self.update_mount_label()
                    self.hud_chrome_key = None
                    if self.mode == "compact":
                        self.request_draw()
                    if (payload.mounted and not prev_mounted and self.sweep.enabled
                            and self.fix is not None and self.chip.text in ("已定位", "跟踪中(弱)")):
                        game_hwnd = self.overlay_snapshot[0]
                        if not game_hwnd or is_window_foreground(game_hwnd):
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
                            if self.sweep.catch_screenshot:
                                self._apply_catch_action(self.catch_monitor.flush_on_exit(perf_counter()))
                            else:
                                self.catch_monitor.reset()
                            if (previous is not None and previous.region == fix.region
                                    and math.hypot(fix.x - previous.x, fix.y - previous.y)
                                    * METERS_PER_PIXEL.get(fix.region, 1.0) > 250.0):
                                self.trail.clear()
                            if not self.trail or self.trail[-1] != (fix.x, fix.y):
                                self.trail.append((fix.x, fix.y))
                                self.request_draw()
                            game_hwnd = self.overlay_snapshot[0]
                            if not game_hwnd or is_window_foreground(game_hwnd):
                                if self.sweep.record(fix.region, fix.x, fix.y, radius_m=self.current_sweep_radius()):
                                    self.on_sweep_changed()
                    elif self.fix:
                        self.preview_zoom = self.zoom
                        self.trail.clear()
                    self.fix, self.heading = fix, heading
                    if fix and self.follow:
                        self.preview_zoom = None
                    level = "ok" if state == "已定位" else (
                        "wait" if state == FOG_STATE or state.startswith(("跟踪中", "搜索中", "正在校准")) else "off")
                    self.chip.update_state(state, level)
                    score = f"匹配 {fix.score:.2f}  ·  " if fix else ""
                    self.status.set(f"{REGIONS.get(self.region, '')}  ·  {score}{fps:.1f} 帧/秒")
            now = perf_counter()
            self.poll_sweep(now)
            self.poll_overlay(now)
            self.poll_lan(now)
            self.poll_update_events()
            self.poll_teleport_events()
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
                     "compact_topmost_timer", "update_check_timer", "_teleport_launch_timer"):
            timer = getattr(self, name, None)
            if timer is not None:
                self.root.after_cancel(timer)
                setattr(self, name, None)

    def close(self):
        self.cancel_auto_teleport()
        self.hide_teleport_popover()
        self._close_target_picker()
        self._close_update_dialog()
        self._close_feedback_dialog()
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
            try:
                not_zoomed = self.root.state() != "zoomed"
            except tk.TclError:
                not_zoomed = True
            if not_zoomed:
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
