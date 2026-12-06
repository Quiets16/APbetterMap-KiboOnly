"""扫图侧栏页面、自动切人/冲刺与特殊奇波统计控制。"""
import logging
import math
from time import perf_counter
import tkinter as tk
from tkinter import ttk

from PIL import ImageTk

from .autoswitch import is_elevated_mismatch, restart_as_admin as launch_as_admin
from .capture import is_window_foreground
from .mapdata import REGIONS, SIZE
from .mount import MountState
from .poi import direction, filter_target_points
from .render import METERS_PER_PIXEL, camera_icon, sweep_icon
from .sweep import SWEEP_FOOT_RADIUS_METERS, SWEEP_RADIUS_METERS, delete_catch_image
from .theme import C
from . import widgets
from .widgets import DarkList, FluentProgressBar, Pill, ToggleSwitch


class SweepPanelMixin:
    """扫图标签页构建、覆盖统计、自动按键调度与未覆盖点位列表交互。"""

    def _build_sweep_tab(self):
        sweep_actions = ttk.Frame(self.sweep_tab)
        sweep_actions.pack(fill="x", pady=(0, 4))
        self.sweep_toggle_btn = Pill(sweep_actions, self.toggle_sweep, "开启扫图", kind="primary")
        self.sweep_toggle_btn.pack(side="left")
        self.sweep_vis_btn = Pill(sweep_actions, self.toggle_sweep_visibility, "覆盖显示", compact=True)
        self.sweep_vis_btn.pack(side="left", padx=4)
        self.sweep_highlight_pill = Pill(sweep_actions, self.toggle_sweep_highlight_mask, "高亮", compact=True)
        self.sweep_highlight_pill.tip = "切换已扫过范围高亮显示（高对比品红紫色）"
        self.sweep_highlight_pill.pack(side="left")
        self.sweep_clear_btn = Pill(sweep_actions, self.confirm_clear_sweep_region, "清空本图", kind="danger", compact=True)
        self.sweep_clear_btn.pack(side="right")
        self.sweep_undo_clear_btn = Pill(sweep_actions, self.undo_clear_sweep_region, "撤销清空", compact=True)
        self.sweep_undo_clear_btn.tip = "恢复刚才清空的本图今日扫图记录"

        # 精简为单行紧凑状态徽章，释放列表空间（完整机制见悬停提示）
        meta_row = tk.Frame(self.sweep_tab, bg=C.PANEL)
        meta_row.pack(fill="x", pady=(0, 4))
        self.sweep_radius_var = tk.StringVar(value="半径 100m/35m")
        radius_lbl = tk.Label(meta_row, textvariable=self.sweep_radius_var, bg=C.FIELD_ALT, fg=C.MUTED,
                              font=("Microsoft YaHei UI", 8), padx=5, pady=1,
                              highlightthickness=1, highlightbackground=C.BORDER)
        radius_lbl.pack(side="left")
        self.sweep_cd_text = tk.StringVar(value="扫图未开启")
        cd_lbl = tk.Label(meta_row, textvariable=self.sweep_cd_text, bg=C.PANEL, fg=C.MUTED,
                          font=("Microsoft YaHei UI", 8))
        cd_lbl.pack(side="left", padx=(6, 0))
        tk.Label(meta_row, text="04:00 刷新", bg=C.PANEL, fg=C.HINT,
                 font=("Microsoft YaHei UI", 8)).pack(side="right")

        auto_card = tk.Frame(self.sweep_tab, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER)
        auto_card.pack(fill="x", pady=(0, 4))
        sweep_switch_row = tk.Frame(auto_card, bg=C.FIELD)
        sweep_switch_row.pack(fill="x", padx=7, pady=(4, 0))
        self.auto_switch_btn = ToggleSwitch(sweep_switch_row, self.toggle_auto_switch, "自动切人",
                                            background=C.FIELD, compact=True)
        self.auto_switch_btn.pack(side="left", fill="x", expand=True)
        Pill(sweep_switch_row, lambda: self.adjust_switch_interval(-0.5), "−",
             compact=True, background=C.FIELD).pack(side="left", padx=(4, 2))
        self.switch_interval_text = tk.StringVar()
        tk.Label(sweep_switch_row, textvariable=self.switch_interval_text, bg=C.FIELD, fg=C.MUTED,
                 font=("Microsoft YaHei UI", 8)).pack(side="left", padx=1)
        Pill(sweep_switch_row, lambda: self.adjust_switch_interval(0.5), "+",
             compact=True, background=C.FIELD).pack(side="left", padx=(2, 0))
        sweep_pause_row = tk.Frame(auto_card, bg=C.FIELD)
        sweep_pause_row.pack(fill="x", padx=7, pady=0)
        self.pause_switch_btn = ToggleSwitch(
            sweep_pause_row, self.toggle_pause_switch, "按住空格/Ctrl 暂停切人",
            background=C.FIELD,
        )
        self.pause_switch_btn.tip = "按住空格/Ctrl 时暂停切人（期间仍正常计时，松开约 0.35 秒后若已满间隔直接切人）"
        self.pause_switch_btn.pack(fill="x")
        sweep_sprint_row = tk.Frame(auto_card, bg=C.FIELD)
        sweep_sprint_row.pack(fill="x", padx=7, pady=(0, 1))
        self.auto_sprint_btn = ToggleSwitch(sweep_sprint_row, self.toggle_auto_sprint, "自动冲刺",
                                            background=C.FIELD)
        self.auto_sprint_btn.pack(fill="x")
        self.mount_state_text = tk.StringVar(value="未开启")
        admin_row = tk.Frame(auto_card, bg=C.FIELD)
        admin_row.pack(fill="x", padx=7, pady=(1, 1))
        self.admin_status_var = tk.StringVar()
        self.admin_status_lbl = tk.Label(
            admin_row, textvariable=self.admin_status_var, bg=C.FIELD, fg=C.ACCENT_TEXT,
            anchor="w", justify="left", font=("Microsoft YaHei UI", 8, "bold"),
            wraplength=round((286 if self.is_admin else 200) * widgets.SCALE),
        )
        self.admin_status_lbl.pack(side="left", fill="x", expand=True, padx=(2, 0))
        self.admin_restart_btn = None
        if not self.is_admin:
            self.admin_restart_btn = Pill(
                admin_row, self.restart_as_admin, "一键重启",
                kind="primary", compact=True, background=C.FIELD,
            )
            self.admin_restart_btn.tip = "以管理员身份重启本程序，避免自动按键被拦截"
            self.admin_restart_btn.pack(side="right", padx=(4, 0))
        self.sweep_switch_hint = tk.StringVar(value=self._sweep_hint_text())
        hint_lbl = tk.Label(auto_card, textvariable=self.sweep_switch_hint, bg=C.FIELD, fg=C.MUTED,
                            anchor="w", justify="left", font=("Microsoft YaHei UI", 8),
                            wraplength=round(288 * widgets.SCALE))
        hint_lbl.pack(fill="x", padx=9, pady=(0, 4))
        self._sidebar_wrap_labels.append(hint_lbl)

        catch_card = tk.Frame(self.sweep_tab, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER)
        catch_card.pack(fill="x", pady=(0, 4))
        self.catch_summary_var = tk.StringVar()
        catch_sum_lbl = tk.Label(catch_card, textvariable=self.catch_summary_var, bg=C.FIELD, fg=C.TEXT,
                                 anchor="w", justify="left", font=("Microsoft YaHei UI", 9),
                                 wraplength=round(288 * widgets.SCALE))
        catch_sum_lbl.pack(fill="x", padx=8, pady=(4, 3))
        self._sidebar_wrap_labels.append(catch_sum_lbl)
        catch_btns = tk.Frame(catch_card, bg=C.FIELD)
        catch_btns.pack(fill="x", padx=6, pady=(0, 3))
        Pill(catch_btns, lambda: self.manual_add_catch(prefix="异色", shiny=False), "+ 异色",
             compact=True, background=C.FIELD).pack(side="left", padx=(0, 3))
        Pill(catch_btns, lambda: self.manual_add_catch(prefix="星彩", shiny=False), "+ 星彩",
             compact=True, background=C.FIELD).pack(side="left", padx=(0, 3))
        Pill(catch_btns, lambda: self.manual_add_catch(prefix="", shiny=True), "+ 闪光",
             compact=True, background=C.FIELD).pack(side="left", padx=(0, 3))
        Pill(catch_btns, self.undo_last_catch, "撤销", compact=True, background=C.FIELD).pack(side="right")
        catch_view_row = tk.Frame(catch_card, bg=C.FIELD)
        catch_view_row.pack(fill="x", padx=7, pady=(0, 4))
        self.catch_screenshot_btn = ToggleSwitch(catch_view_row, self.toggle_catch_screenshot, "自动截图",
                                                 background=C.FIELD, compact=True)
        self.catch_screenshot_btn.pack(side="left")
        self.camera_photo = ImageTk.PhotoImage(
            camera_icon(round(14 * widgets.SCALE), C.TEXT), master=self.root
        )
        self.catch_gallery_btn = Pill(catch_view_row, self.open_catch_gallery, "查看截图",
                                      compact=True, background=C.FIELD, icon_image=self.camera_photo)
        self.catch_gallery_btn.pack(side="left", padx=(6, 0))
        Pill(catch_view_row, self.open_catch_folder, "目录",
             compact=True, background=C.FIELD).pack(side="right")
        self.special_spots_row = tk.Frame(catch_card, bg=C.FIELD)
        self.special_spots_var = tk.StringVar(value="")
        tk.Label(self.special_spots_row, textvariable=self.special_spots_var, bg=C.FIELD, fg=C.MUTED,
                 anchor="w", font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(2, 0))
        Pill(self.special_spots_row, self.clear_region_special_spots, "清空标点",
             compact=True, background=C.FIELD).pack(side="right")

        sweep_card = tk.Frame(self.sweep_tab, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER)
        sweep_card.pack(fill="x", pady=(0, 4))
        self.sweep_summary = tk.StringVar()
        self.sweep_header_var = tk.StringVar()
        self.sweep_kibo_var = tk.StringVar()
        self.sweep_boss_var = tk.StringVar()
        self.sweep_egg_var = tk.StringVar()
        head_row = tk.Frame(sweep_card, bg=C.FIELD)
        head_row.pack(fill="x", padx=8, pady=(4, 3))
        tk.Label(head_row, textvariable=self.sweep_header_var, bg=C.FIELD, fg=C.TEXT, anchor="w",
                 font=("Microsoft YaHei UI", 9, "bold")).pack(side="left")
        tk.Label(head_row, textvariable=self.sweep_egg_var, bg=C.FIELD, fg=C.MUTED, anchor="e",
                 font=("Microsoft YaHei UI", 8)).pack(side="right")

        # 两列并排双进度条（奇波覆盖 | 地区首领），兼顾直观与纵向空间
        bars_grid = tk.Frame(sweep_card, bg=C.FIELD)
        bars_grid.pack(fill="x", padx=8, pady=(0, 5))
        bars_grid.columnconfigure(0, weight=1, uniform="bars")
        bars_grid.columnconfigure(1, weight=1, uniform="bars")

        kibo_col = tk.Frame(bars_grid, bg=C.FIELD)
        kibo_col.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        kibo_row = tk.Frame(kibo_col, bg=C.FIELD)
        kibo_row.pack(fill="x")
        tk.Label(kibo_row, text="奇波", bg=C.FIELD, fg=C.MUTED,
                 font=("Microsoft YaHei UI", 8)).pack(side="left")
        tk.Label(kibo_row, textvariable=self.sweep_kibo_var, bg=C.FIELD, fg=C.TEXT,
                 font=("Microsoft YaHei UI", 8, "bold")).pack(side="right")
        self.sweep_kibo_bar = FluentProgressBar(kibo_col, background=C.FIELD)
        self.sweep_kibo_bar.pack(fill="x", pady=(2, 0))

        boss_col = tk.Frame(bars_grid, bg=C.FIELD)
        boss_col.grid(row=0, column=1, sticky="ew", padx=(6, 0))
        boss_row = tk.Frame(boss_col, bg=C.FIELD)
        boss_row.pack(fill="x")
        tk.Label(boss_row, text="首领", bg=C.FIELD, fg=C.MUTED,
                 font=("Microsoft YaHei UI", 8)).pack(side="left")
        tk.Label(boss_row, textvariable=self.sweep_boss_var, bg=C.FIELD, fg=C.TEXT,
                 font=("Microsoft YaHei UI", 8, "bold")).pack(side="right")
        self.sweep_boss_bar = FluentProgressBar(boss_col, background=C.FIELD)
        self.sweep_boss_bar.pack(fill="x", pady=(2, 0))

        self.sweep_search_var = tk.StringVar()
        self.sweep_show_covered = False
        self._sweep_list_entries = []
        self.sweep_search_matches = ()
        self._sweep_search_match_ids = frozenset()

        search_row = tk.Frame(self.sweep_tab, bg=C.PANEL)
        search_row.pack(fill="x", pady=(0, 3))
        self.sweep_search_box = tk.Frame(
            search_row, bg=C.FIELD_ALT, highlightthickness=1, highlightbackground=C.BORDER,
        )
        self.sweep_search_box.pack(side="left", fill="x", expand=True)
        self.sweep_search_entry = tk.Entry(
            self.sweep_search_box, textvariable=self.sweep_search_var,
            bg=C.FIELD_ALT, fg=C.TEXT, insertbackground=C.TEXT,
            selectbackground=C.ACCENT, selectforeground=C.ON_TEXT,
            relief="flat", bd=0, highlightthickness=0, font=("Microsoft YaHei UI", 9),
        )
        self.sweep_search_entry.pack(side="left", fill="x", expand=True, padx=(6, 2), pady=3)
        self.sweep_search_placeholder = tk.Label(
            self.sweep_search_box, text="搜奇波 / 首领（支持跨图）…",
            bg=C.FIELD_ALT, fg=C.HINT, font=("Microsoft YaHei UI", 8), cursor="xterm",
        )
        self.sweep_search_placeholder.place(in_=self.sweep_search_entry, x=0, rely=0.5, anchor="w")
        self.sweep_search_placeholder.bind("<Button-1>", lambda _: self.sweep_search_entry.focus_set())
        self.sweep_search_clear_btn = tk.Label(
            self.sweep_search_box, text="×", bg=C.FIELD_ALT, fg=C.MUTED,
            font=("Microsoft YaHei UI", 10), padx=5, cursor="hand2",
        )
        self.sweep_search_clear_btn.bind("<Button-1>", lambda _: self.clear_sweep_search())
        self.sweep_show_covered_btn = Pill(
            search_row, self.toggle_sweep_show_covered, "含已扫", compact=True, background=C.PANEL,
        )
        self.sweep_show_covered_btn.tip = "开关是否在列表中同时显示今日已扫过覆盖的奇波与首领"
        self.sweep_show_covered_btn.pack(side="right", padx=(4, 0))

        self.sweep_search_var.trace_add("write", lambda *_: self._on_sweep_search_changed())
        self.sweep_search_entry.bind(
            "<FocusIn>", lambda _: self.sweep_search_box.configure(highlightbackground=C.ACCENT),
        )
        self.sweep_search_entry.bind(
            "<FocusOut>", lambda _: self.sweep_search_box.configure(highlightbackground=C.BORDER),
        )
        self.sweep_search_entry.bind("<Return>", self._commit_sweep_search)
        self.sweep_search_entry.bind("<KP_Enter>", self._commit_sweep_search)
        self.sweep_search_entry.bind("<Escape>", self._escape_sweep_search)
        self.sweep_search_entry.bind("<Down>", self._focus_sweep_list_from_search)

        list_head_row = tk.Frame(self.sweep_tab, bg=C.PANEL)
        list_head_row.pack(fill="x", pady=(0, 3))
        self.sweep_list_title_var = tk.StringVar(value="未覆盖奇波与首领（点击跳转）")
        tk.Label(
            list_head_row, textvariable=self.sweep_list_title_var,
            bg=C.PANEL, fg=C.MUTED, anchor="w", font=("Microsoft YaHei UI", 8),
        ).pack(side="left", fill="x", expand=True)
        self.sweep_fit_matches_btn = Pill(
            list_head_row, self.fit_sweep_search_matches, "全览", compact=True, background=C.PANEL,
        )
        self.sweep_fit_matches_btn.tip = "缩放地图视野以全览当前区域所有匹配的奇波点位"

        self.sweep_list = DarkList(self.sweep_tab, self.jump_sweep_list_item, self.pin_image)

    def sweep_key(self, event):
        if (self.hotkey_capture is None
                and not isinstance(event.widget, (tk.Entry, ttk.Entry, ttk.Combobox, tk.Text))
                and not event.state & (0x4 | 0x20000)):
            self.toggle_sweep()

    def get_sweep_stats(self, region=None):
        target = region or self.region
        index = self.pois.get(target)
        key = (target, index, self.sweep.version)
        cached = self.sweep_stats_cache.get(target)
        if cached is not None and cached[0] == key:
            return cached[1]
        st = self.sweep.stats(target, index.points if index else ())
        self.sweep_stats_cache[target] = (key, st)
        return st

    def update_sweep_button(self):
        icon_px = round(16 * widgets.SCALE)
        color = C.ON_TEXT if self.sweep.enabled else C.TEXT
        self.sweep_photo = ImageTk.PhotoImage(sweep_icon(icon_px, color), master=self.root)
        self.sweep_button.icon_image = self.sweep_photo
        self.sweep_button.update_label("扫图中" if self.sweep.enabled else "扫图", self.sweep.enabled)

    def _sync_worker_sweep_flag(self):
        flag = getattr(self.worker, "sweep_active", None)
        if flag is not None:
            if self.sweep.enabled:
                flag.set()
            else:
                flag.clear()
        catch_flag = getattr(self.worker, "catch_active", None)
        if catch_flag is not None:
            if self.sweep.catch_screenshot:
                catch_flag.set()
            else:
                catch_flag.clear()

    def _admin_status_info(self):
        if self.is_admin:
            return "✓ 已以管理员运行（自动按键可用）", C.SUCCESS
        if self.elevated_mismatch or self.autoswitch.send_failed or self.autosprint.send_failed:
            return "如需使用，请以管理员身份运行", C.DANGER_TEXT
        if self.sweep.auto_switch or self.sweep.auto_sprint:
            return "如需使用，请以管理员身份运行", C.DANGER_TEXT
        return "如需使用，请以管理员身份运行", C.ACCENT_TEXT

    def has_admin_auto_warning(self):
        return bool(
            (self.sweep.auto_switch or self.sweep.auto_sprint)
            and not self.is_admin
            and (self.elevated_mismatch or self.autoswitch.send_failed or self.autosprint.send_failed)
        )

    def check_admin_mismatch(self):
        if self.is_admin:
            self.elevated_mismatch = False
            return False
        game_hwnd = self.overlay_snapshot[0]
        if not game_hwnd:
            return False
        mismatch = is_elevated_mismatch(game_hwnd)
        changed = mismatch != self.elevated_mismatch
        self.elevated_mismatch = mismatch
        return changed

    def restart_as_admin(self):
        if launch_as_admin():
            self.close()
        else:
            self.status.set("未能以管理员身份重启（可能已取消 UAC 授权）")

    def _sweep_hint_text(self):
        parts = ["仅骑乘且游戏前台触发"]
        cfg = self.overlay.settings
        if cfg.get("auto_switch_hotkey"):
            parts.append(f"切人 {cfg['auto_switch_hotkey']}")
        if cfg.get("auto_sprint_hotkey"):
            parts.append(f"冲刺 {cfg['auto_sprint_hotkey']}")
        if getattr(self.sweep, "pause_switch_on_hold", False):
            parts.append("按住空格/Ctrl 暂停")
        return " · ".join(parts)

    def refresh_sweep_ui(self, force_list=False):
        self.update_sweep_button()
        self.sweep_toggle_btn.kind = "normal" if self.sweep.enabled else "primary"
        self.sweep_toggle_btn.update_label("暂停扫图" if self.sweep.enabled else "开启扫图", self.sweep.enabled)
        self.sweep_vis_btn.update_label("覆盖显示" if self.sweep.visible else "覆盖隐藏", self.sweep.visible)
        if hasattr(self, "sweep_highlight_pill"):
            self.sweep_highlight_pill.update_label("高亮", self.sweep.highlight_mask)
        if hasattr(self, "sweep_undo_clear_btn"):
            if self.sweep.can_undo_clear(self.region):
                if not self.sweep_undo_clear_btn.winfo_manager():
                    self.sweep_undo_clear_btn.pack(side="right", padx=(0, 4))
            elif self.sweep_undo_clear_btn.winfo_manager():
                self.sweep_undo_clear_btn.pack_forget()
        self.auto_switch_btn.set_state(self.sweep.auto_switch)
        self.switch_interval_text.set(f"{self.sweep.switch_interval:.1f}s")
        hold_on = getattr(self.sweep, "pause_switch_on_hold", False)
        if hasattr(self, "pause_switch_btn"):
            self.pause_switch_btn.set_state(hold_on)
        self.auto_sprint_btn.set_state(self.sweep.auto_sprint)
        if hasattr(self, "keep_swept_pins_btn"):
            self.keep_swept_pins_btn.set_state(self.sweep.keep_swept_pins)
        if hasattr(self, "sweep_highlight_mask_btn"):
            self.sweep_highlight_mask_btn.set_state(self.sweep.highlight_mask)
        catch_on = self.sweep.catch_screenshot
        if hasattr(self, "catch_screenshot_btn"):
            self.catch_screenshot_btn.set_state(catch_on)
        self.update_sweep_cd_label()
        self.update_mount_label()
        admin_text, admin_fg = self._admin_status_info()
        if hasattr(self, "admin_status_var"):
            self.admin_status_var.set(admin_text)
        if hasattr(self, "admin_status_lbl"):
            self.admin_status_lbl.configure(fg=admin_fg)
        self.sweep_switch_hint.set(self._sweep_hint_text())

        cs = self.sweep.catch_summary()
        self.catch_summary_var.set(
            f"今日特殊奇波：{cs['total']} 只（星彩 {cs['star']} · 异色 {cs['variant']} · 闪光 {cs['shiny']}）"
        )
        if hasattr(self, "catch_gallery_btn"):
            img_count = sum(1 for c in self.sweep.catches if c.get("image"))
            self.catch_gallery_btn.update_label(
                f"查看截图({img_count})" if img_count else "查看截图"
            )
        if hasattr(self, "special_spots_row"):
            reg_spots = sum(1 for s in self.sweep.special_spots if s.get("region") == self.region)
            if reg_spots > 0:
                self.special_spots_var.set(f"本图奇波标点：{reg_spots} 处（右键标点可单删）")
                if not self.special_spots_row.winfo_manager():
                    self.special_spots_row.pack(fill="x", padx=6, pady=(0, 6))
            elif self.special_spots_row.winfo_manager():
                self.special_spots_row.pack_forget()

        st = self.get_sweep_stats()
        kc, kt = st["kibo"]
        bc, bt = st["boss"]
        ec, et = st["egg"]
        pct = lambda c, t: f"{c * 100 / t:.0f}%" if t else "0%"
        self.sweep_header_var.set(f"{REGIONS[self.region]}（{self.sweep.day}）")
        self.sweep_kibo_var.set(f"{kc}/{kt} ({pct(kc, kt)})")
        self.sweep_boss_var.set(f"{bc}/{bt} ({pct(bc, bt)})")
        self.sweep_egg_var.set(f"奇波蛋 {ec}/{et}")
        if hasattr(self, "sweep_kibo_bar"):
            self.sweep_kibo_bar.set_progress(kc, kt)
        if hasattr(self, "sweep_boss_bar"):
            self.sweep_boss_bar.set_progress(bc, bt)
        self.sweep_summary.set(
            f"{REGIONS[self.region]}（{self.sweep.day}）\n"
            f"奇波覆盖：{kc} / {kt} ({pct(kc, kt)})\n"
            f"地区首领：{bc} / {bt} ({pct(bc, bt)})\n"
            f"奇波蛋：{ec} / {et}"
        )
        if self.sweep.enabled or self.sweep.strokes.get(self.region) or cs["total"] > 0:
            parts = [f"· 扫图 奇波 {kc}/{kt} · 首领 {bc}/{bt}"]
            if cs["total"] > 0:
                shiny_note = f"(闪{cs['shiny']})" if cs["shiny"] > 0 else ""
                parts.append(f"特殊 {cs['total']}{shiny_note}")
            if self.sweep.enabled and self.sweep.auto_switch:
                parts.append("自动切人")
            if self.sweep.enabled and self.sweep.auto_sprint:
                parts.append("自动冲刺")
            self.sweep_status.set(" · ".join(parts))
        else:
            self.sweep_status.set("")
        self.refresh_sweep_list(force=force_list)

    def update_mount_label(self):
        if not hasattr(self, "mount_state_text"):
            return
        if not self.sweep.enabled:
            text, fg, rad_txt = "未开启", C.MUTED, "半径 100m/35m"
        elif getattr(self, "star_bond_active", False):
            text, fg, rad_txt = "星结中·暂停切人", C.ACCENT_TEXT, "星结中·暂停切人"
        elif self.mount_state.mounted and self.mount_state.dash_ready:
            text, fg, rad_txt = "骑乘·冲刺就绪", C.ACCENT_TEXT, "骑乘 100m"
        elif self.mount_state.mounted:
            text, fg, rad_txt = "骑乘·冷却中", C.TEXT, "骑乘 100m"
        else:
            text, fg, rad_txt = "未骑乘", C.MUTED, "步行 35m"
        if text != self.mount_state_text.get():
            self.mount_state_text.set(text)
        lbl = getattr(self, "mount_state_lbl", None)
        if lbl is not None and lbl.winfo_exists():
            lbl.configure(fg=fg)
        if hasattr(self, "sweep_radius_var") and rad_txt != self.sweep_radius_var.get():
            self.sweep_radius_var.set(rad_txt)

    def update_sweep_cd_label(self, now=None):
        if not hasattr(self, "sweep_cd_text"):
            return
        if not self.sweep.enabled:
            text = "扫图未开启"
        else:
            rem = self.sweep.scan_remaining(now)
            text = "扫描就绪" if rem is None or rem <= 0.05 else f"冷却 {rem:.1f}s"
        if text != self.sweep_cd_text.get():
            self.sweep_cd_text.set(text)

    def _active_sweep_search(self):
        var = getattr(self, "sweep_search_var", None)
        return var.get().strip() if var is not None else ""

    def _sync_sweep_search_chrome(self):
        var = getattr(self, "sweep_search_var", None)
        has_text = bool(var.get()) if var is not None else False
        ph = getattr(self, "sweep_search_placeholder", None)
        if ph is not None:
            if has_text:
                ph.place_forget()
            elif not ph.winfo_manager():
                ph.place(in_=self.sweep_search_entry, x=0, rely=0.5, anchor="w")
        clear_btn = getattr(self, "sweep_search_clear_btn", None)
        if clear_btn is not None:
            if has_text and not clear_btn.winfo_manager():
                clear_btn.pack(side="right")
            elif not has_text and clear_btn.winfo_manager():
                clear_btn.pack_forget()
        cov_btn = getattr(self, "sweep_show_covered_btn", None)
        if cov_btn is not None:
            cov_btn.update_label("含已扫", bool(getattr(self, "sweep_show_covered", False)))

    def _on_sweep_search_changed(self):
        self._sync_sweep_search_chrome()
        self.sweep_list_view = None
        self.refresh_sweep_list(force=True)
        self.dirty_layers = True
        self.request_draw()

    def toggle_sweep_show_covered(self):
        self.sweep_show_covered = not bool(getattr(self, "sweep_show_covered", False))
        self._sync_sweep_search_chrome()
        self.sweep_list_view = None
        self.refresh_sweep_list(force=True)
        self.dirty_layers = True
        self.request_draw()

    def clear_sweep_search(self, refocus_canvas=False):
        var = getattr(self, "sweep_search_var", None)
        if var is not None and var.get():
            var.set("")
        if refocus_canvas and hasattr(self, "canvas"):
            self.canvas.focus_set()

    def _commit_sweep_search(self, _event=None):
        entries = getattr(self, "_sweep_list_entries", ())
        if entries:
            self.jump_sweep_list_item(0)
        if hasattr(self, "canvas"):
            self.canvas.focus_set()
        return "break"

    def _escape_sweep_search(self, _event=None):
        self.clear_sweep_search(refocus_canvas=True)
        return "break"

    def _focus_sweep_list_from_search(self, _event=None):
        entries = getattr(self, "_sweep_list_entries", ())
        if entries and hasattr(self, "sweep_list"):
            self.sweep_list.canvas.focus_set()
            self.sweep_list.step(1)
        return "break"

    def jump_sweep_list_item(self, index):
        entries = getattr(self, "_sweep_list_entries", ())
        if 0 <= index < len(entries):
            target_region, point, _covered = entries[index]
        elif 0 <= index < len(self.sweep_list.points):
            target_region, point = self.region, self.sweep_list.points[index]
        else:
            return
        if target_region != self.region and target_region in REGIONS:
            self.set_region(target_region, preserve_search=True)
        min_z = max(0.65, self._locate_zoom(target_region) if hasattr(self, "_locate_zoom") else 0.75)
        self.jump(point, min_zoom=min_z)

    def fit_sweep_search_matches(self):
        matches = getattr(self, "sweep_search_matches", ())
        if not matches:
            return
        if len(matches) == 1:
            self.jump(matches[0], min_zoom=max(0.65, self._locate_zoom(self.region)))
            return
        xs = [p.x for p in matches]
        ys = [p.y for p in matches]
        x1, x2 = min(xs), max(xs)
        y1, y2 = min(ys), max(ys)
        self.follow = False
        self.update_follow()
        cw = self.canvas.winfo_width()
        ch = self.canvas.winfo_height()
        if min(cw, ch) <= 10:
            cw, ch = 640, 640
        minimum = min(.08, cw / SIZE, ch / SIZE)
        span_x = max(180.0, x2 - x1)
        span_y = max(180.0, y2 - y1)
        fit_z = min(1.5, max(minimum, 0.80 * min(cw / span_x, ch / span_y)))
        if self.fix is None:
            self.preview_zoom = fit_z
        else:
            self.zoom = fit_z
        self.center = self.clamped((x1 + x2) * 0.5, (y1 + y2) * 0.5, zoom=fit_z)
        self.dirty_layers = True
        self.request_draw()

    def _sweep_list_origin(self):
        """确定未覆盖列表排序与测距原点：当前定位 > 同区域最近定位 > 区域固定中心。"""
        if self.fix is not None and self.fix.region == self.region:
            return (self.fix.x, self.fix.y), "fix"
        last = getattr(self, "last_located_fix", None)
        if last is not None and last[0] == self.region:
            return (last[1], last[2]), "last"
        return (SIZE / 2, SIZE / 2), "default"

    def refresh_sweep_list(self, force=False):
        query = self._active_sweep_search()
        show_covered = bool(getattr(self, "sweep_show_covered", False))
        self._sync_sweep_search_chrome()
        if self.current_tab != "sweep" or self.mode != "expanded":
            if force and query:
                _items, _hidden, cur_matches = filter_target_points(
                    self.pois, self.region, self.sweep, query, show_covered=show_covered,
                )
                self.sweep_search_matches = cur_matches
                self._sweep_search_match_ids = frozenset(p.id for p in cur_matches)
            elif force and not query:
                self.sweep_search_matches = ()
                self._sweep_search_match_ids = frozenset()
            return
        if not force and getattr(self, "drag_origin", None) is not None:
            return
        now = perf_counter()
        if not force and (now - self.last_sweep_list < .5 or not self.sweep_tab.winfo_viewable()):
            return
        self.last_sweep_list = now
        origin, origin_mode = self._sweep_list_origin()
        poi_sig = tuple((r, self.pois.get(r)) for r in sorted(self.pois))
        inputs = (self.region, poi_sig, self.sweep.version, origin_mode, query, show_covered)
        previous = self.sweep_list_view
        if not force and previous and inputs == previous[0] and math.dist(origin, previous[1]) <= 8:
            return
        self.sweep_list_view = (inputs, origin)
        items, hidden_covered, current_matches = filter_target_points(
            self.pois, self.region, self.sweep, query, show_covered=show_covered, origin=origin,
        )
        self._sweep_list_entries = items
        if query:
            self.sweep_search_matches = current_matches
            self._sweep_search_match_ids = frozenset(p.id for p in current_matches)
        else:
            self.sweep_search_matches = ()
            self._sweep_search_match_ids = frozenset()

        title_var = getattr(self, "sweep_list_title_var", None)
        if title_var is not None:
            if not query:
                title_var.set("全部奇波与首领 · 含已扫（点击跳转）" if show_covered else "未覆盖奇波与首领（点击跳转）")
            else:
                cur_n = len(current_matches)
                other_n = len(items) - cur_n
                if items:
                    if other_n > 0:
                        title_var.set(f"找到 {len(items)} 处（本图 {cur_n} · 跨区 {other_n}）")
                    else:
                        title_var.set(f"本图找到 {cur_n} 处（点击定位）")
                elif hidden_covered > 0:
                    title_var.set(f"未覆盖 0 处（另有 {hidden_covered} 处已扫，可开「含已扫」）")
                else:
                    title_var.set("未找到匹配的奇波或首领")
        fit_btn = getattr(self, "sweep_fit_matches_btn", None)
        if fit_btn is not None:
            show_fit = bool(query) and len(current_matches) >= 2
            if show_fit and not fit_btn.winfo_manager():
                fit_btn.pack(side="right", padx=(4, 0))
            elif not show_fit and fit_btn.winfo_manager():
                fit_btn.pack_forget()

        ox, oy = origin
        ratio = METERS_PER_PIXEL.get(self.region)
        points = []
        labels = []
        suffixes = []
        colors = []
        for reg, p, covered in items:
            points.append(p)
            labels.append(p.name)
            if reg == self.region:
                dx, dy = p.x - ox, p.y - oy
                dist = math.hypot(dx, dy)
                dist_text = f"{dist * ratio:.0f} 米" if ratio else f"{dist:.0f}"
                base = f"{dist_text} · {direction(dx, dy)}"
                suffixes.append(f"已扫 · {base}" if covered else base)
            else:
                short_reg = "新芽" if reg == "xysg" else ("弗利斯" if reg == "fls" else REGIONS.get(reg, reg))
                suffixes.append(f"[{short_reg}] 已扫" if covered else f"[{short_reg}]")
            colors.append(C.MUTED if covered else None)
        self.set_list(self.sweep_list, points, labels, suffixes, colors=colors)

    def current_sweep_radius(self):
        return SWEEP_RADIUS_METERS if self.mount_state.mounted else SWEEP_FOOT_RADIUS_METERS

    def toggle_sweep(self):
        self.sweep.set_enabled(not self.sweep.enabled)
        if not self.sweep.enabled:
            self.mount_state = MountState()
            self.star_bond_active = False
        self._sync_worker_sweep_flag()
        if self.sweep.enabled and self.fix and self.fix.region == self.region and self.chip.text == "已定位":
            self.sweep.record(self.fix.region, self.fix.x, self.fix.y, radius_m=self.current_sweep_radius())
        self.on_sweep_changed(force_list=True)

    def toggle_sweep_visibility(self):
        self.sweep.set_visible(not self.sweep.visible)
        self.on_sweep_changed(force_list=False)

    def toggle_keep_swept_pins(self):
        self.sweep.set_keep_swept_pins(not self.sweep.keep_swept_pins)
        self.dirty_layers = True
        self.on_sweep_changed(force_list=False)

    def toggle_sweep_highlight_mask(self):
        enabled = not self.sweep.highlight_mask
        self.sweep.set_highlight_mask(enabled)
        self.status.set("已扫过范围已切换为高亮显示" if enabled else "已扫过范围已恢复默认绿色显示")
        self.on_sweep_changed(force_list=False)

    def toggle_catch_screenshot(self):
        enabled = not self.sweep.catch_screenshot
        self.sweep.set_catch_screenshot(enabled)
        self._sync_worker_sweep_flag()
        self.catch_monitor.reset()
        self.status.set("已开启特殊奇波自动截图" if enabled else "已关闭特殊奇波自动截图")
        self.on_sweep_changed(force_list=False)

    def toggle_auto_switch(self):
        self.sweep.set_auto_switch(not self.sweep.auto_switch)
        self.autoswitch.send_failed = False
        self._send_failed_seen = bool(self.autoswitch.send_failed or self.autosprint.send_failed)
        self.check_admin_mismatch()
        self.on_sweep_changed(force_list=False)
        if self.sweep.auto_switch and not self.is_admin:
            self.status.set(
                "如需使用，请以管理员身份运行（可点击「一键重启」）"
                if self.elevated_mismatch
                else "提醒：如需使用自动按键，请以管理员身份运行（可点击「一键重启」）"
            )

    def toggle_pause_switch(self):
        self.sweep.set_pause_switch_on_hold(not self.sweep.pause_switch_on_hold)
        self.autoswitch.configure(hold_keys=self.sweep.switch_hold_keys())
        self.on_sweep_changed(force_list=False)
        self.status.set(
            "已开启：按住空格/Ctrl 时暂停自动切人（松开约 0.35 秒恢复）"
            if self.sweep.pause_switch_on_hold
            else "已关闭：按住空格/Ctrl 时不暂停自动切人"
        )

    def toggle_auto_sprint(self):
        self.sweep.set_auto_sprint(not self.sweep.auto_sprint)
        self.autosprint.send_failed = False
        self._send_failed_seen = bool(self.autoswitch.send_failed or self.autosprint.send_failed)
        self.check_admin_mismatch()
        self.on_sweep_changed(force_list=False)
        if self.sweep.auto_sprint and not self.is_admin:
            self.status.set(
                "如需使用，请以管理员身份运行（可点击「一键重启」）"
                if self.elevated_mismatch
                else "提醒：如需使用自动按键，请以管理员身份运行（可点击「一键重启」）"
            )

    def adjust_switch_interval(self, delta):
        if self.sweep.set_switch_interval(self.sweep.switch_interval + delta):
            self.autoswitch.configure(interval=self.sweep.switch_interval)
            self.on_sweep_changed(force_list=False)

    def manual_add_catch(self, *, prefix="", shiny=False):
        reg, cx, cy = self.last_located_fix or (self.region, self.center[0], self.center[1])
        self.sweep.add_catch(reg, cx, cy, name=prefix or "闪光奇波", prefix=prefix, shiny=shiny, source="manual")
        tracker = getattr(self, "minimap_kibo_tracker", None)
        if tracker is not None:
            tracker.mark_caught(reg, cx, cy, self.sweep.special_spots)
        self.on_sweep_changed(force_list=False)

    def undo_last_catch(self):
        removed = self.sweep.undo_catch()
        if removed is not None:
            if removed.get("image"):
                delete_catch_image(removed["image"])
            self.on_sweep_changed(force_list=False)
            if self.catch_gallery is not None and self.catch_gallery.winfo_exists():
                self.refresh_catch_gallery()
            self.status.set("已撤销最近一条特殊奇波记录")

    def remove_special_spot(self, spot_id):
        removed = self.sweep.remove_special_spot(spot_id)
        if removed is not None:
            tracker = getattr(self, "minimap_kibo_tracker", None)
            if tracker is not None:
                tracker.mark_spot_removed(spot_id)
            self.on_sweep_changed(force_list=False)
            self.status.set("已移除特殊奇波坐标标点")

    def clear_region_special_spots(self):
        if self.sweep.clear_special_spots(self.region):
            tracker = getattr(self, "minimap_kibo_tracker", None)
            if tracker is not None:
                tracker.reset()
            self.on_sweep_changed(force_list=False)
            self.status.set(f"已清空「{REGIONS.get(self.region, self.region)}」特殊奇波标点")

    def confirm_clear_sweep_region(self):
        from . import ui
        if not self.sweep.strokes.get(self.region):
            self.clear_sweep_region()
            return
        ok = ui.messagebox.askyesno(
            "确认清空",
            f"确定要清空「{REGIONS[self.region]}」今日已记录的扫图覆盖吗？",
            parent=self.root,
        )
        if ok:
            self.clear_sweep_region()

    def clear_sweep_region(self, region=None):
        target = region or self.region
        if self.sweep.clear(target):
            self.on_sweep_changed(force_list=True)
            self.status.set(f"已清空「{REGIONS.get(target, target)}」今日扫图记录，可点击「撤销清空」恢复")
        else:
            self.refresh_sweep_ui(force_list=True)

    def undo_clear_sweep_region(self, region=None):
        target = region or self.region
        if self.sweep.undo_clear(target):
            self.on_sweep_changed(force_list=True)
            self.status.set(f"已恢复「{REGIONS.get(target, target)}」今日扫图记录")

    def on_sweep_changed(self, force_list=False):
        self._sync_worker_sweep_flag()
        self.autoswitch.configure(
            keys=self.sweep.switch_keys,
            interval=self.sweep.switch_interval,
            hold_keys=self.sweep.switch_hold_keys(),
        )
        self.store.data["sweep"] = self.sweep.to_data()
        self.schedule_save()
        self.sweep_stats_cache.clear()
        self.lan_sweep_dirty = True
        if force_list or not self.sweep.keep_swept_pins:
            self.dirty_layers = True
        self.refresh_sweep_ui(force_list=force_list)
        self.hud_chrome_key = None
        self.request_draw()

    def poll_sweep(self, now):
        if now - self.sweep_day_checked >= 2.0:
            self.sweep_day_checked = now
            if self.sweep.ensure_fresh_day():
                self.on_sweep_changed(force_list=True)
        game_hwnd = self.overlay_snapshot[0]
        game_fg = bool(game_hwnd and is_window_foreground(game_hwnd))
        dismount_watcher = getattr(self, "dismount_watcher", None)
        if dismount_watcher is not None and self.sweep.enabled:
            if dismount_watcher.poll(game_foreground=game_fg, mounted=self.mount_state.mounted):
                self.mount_state = MountState(False, False)
                self._dismount_guard_until = now + 0.8
                self.update_mount_label()
                self.hud_chrome_key = None
                if self.mode == "compact":
                    self.request_draw()
                if hasattr(self.worker, "notify_manual_dismount"):
                    self.worker.notify_manual_dismount()
                logging.info("检测到按下 T 键，已立即解除骑乘状态")
        located_now = bool(self.fix is not None and self.chip.text in ("已定位", "跟踪中(弱)"))
        teleporting = bool(hasattr(self, "is_teleporting") and self.is_teleporting())
        switch_active = bool(self.sweep.enabled and self.sweep.auto_switch and not teleporting)
        sprint_active = bool(self.sweep.enabled and self.sweep.auto_sprint and not teleporting)
        star_bond_now = bool(getattr(self, "star_bond_active", False))
        auto_pressed, manual_pressed = self.autoswitch.step(
            now, active=switch_active,
            game_foreground=game_fg, located=True,
            mounted=self.mount_state.mounted,
            star_bond=star_bond_now,
        )
        if auto_pressed:
            self.autosprint.pause_for(0.25, now)
        sprint_pressed = self.autosprint.step(
            now, active=sprint_active,
            game_foreground=game_fg, located=True,
            mounted=self.mount_state.mounted, dash_ready=self.mount_state.dash_ready,
            star_bond=star_bond_now,
        )
        if sprint_pressed:
            self.autoswitch.pause_for(0.25, now)
        if switch_active:
            block_reason = self.autoswitch.last_block_reason
            prev_reason = getattr(self, "_last_switch_block", None)
            if block_reason != prev_reason:
                if block_reason == "star_bond":
                    logging.info("检测到星结界面，已自动暂停切人")
                elif block_reason in ("not_foreground", "modifier", "paused", "send_failed") and self.mount_state.mounted:
                    logging.info("自动切人暂停: reason=%s (mounted=True, game_fg=%s)", block_reason, game_fg)
                elif block_reason is None and prev_reason in ("star_bond", "not_foreground", "modifier", "paused", "send_failed", "not_mounted"):
                    logging.info("自动切人恢复就绪 (interval=%.1fs)", self.autoswitch.interval)
                self._last_switch_block = block_reason
        else:
            self._last_switch_block = None
        if located_now and (auto_pressed or manual_pressed):
            if self.sweep.record(self.fix.region, self.fix.x, self.fix.y, mono=now,
                                 scan_triggered=True, radius_m=self.current_sweep_radius()):
                self.on_sweep_changed()
        send_failed_now = bool(self.autoswitch.send_failed or self.autosprint.send_failed)
        if send_failed_now != self._send_failed_seen:
            self._send_failed_seen = send_failed_now
            self.refresh_sweep_ui()
            self.hud_chrome_key = None
            self.request_draw()
        if not self.is_admin and game_hwnd and now - self.elevated_warn_checked >= 3.0:
            self.elevated_warn_checked = now
            if self.check_admin_mismatch():
                if self.elevated_mismatch and (switch_active or sprint_active):
                    logging.warning("检测到游戏以管理员权限运行而本程序为普通权限，自动按键可能被系统拦截")
                self.refresh_sweep_ui()
                self.hud_chrome_key = None
                self.request_draw()
        if self.current_tab == "sweep" and self.mode == "expanded":
            self.update_sweep_cd_label(now)
