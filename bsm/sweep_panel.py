"""扫图侧栏页面、自动切人/冲刺与特殊奇波统计控制。"""
import logging
import math
from time import perf_counter
import tkinter as tk
from tkinter import ttk

from .autoswitch import is_elevated_mismatch, restart_as_admin as launch_as_admin
from .capture import is_window_foreground
from .mapdata import REGIONS
from .mount import MountState
from .poi import direction
from .render import METERS_PER_PIXEL
from .sweep import SWEEP_FOOT_RADIUS_METERS, SWEEP_RADIUS_METERS, delete_catch_image
from .theme import C
from . import widgets
from .widgets import Pill


class SweepPanelMixin:
    """扫图标签页构建、覆盖统计、自动按键调度与未覆盖点位列表交互。"""

    def _build_sweep_tab(self):
        sweep_actions = ttk.Frame(self.sweep_tab)
        sweep_actions.pack(fill="x", pady=(0, 2))
        self.sweep_toggle_btn = Pill(sweep_actions, self.toggle_sweep, "开启扫图", kind="primary")
        self.sweep_toggle_btn.pack(side="left")
        self.sweep_vis_btn = Pill(sweep_actions, self.toggle_sweep_visibility, "● 覆盖显示", compact=True)
        self.sweep_vis_btn.pack(side="left", padx=4)
        self.sweep_clear_btn = Pill(sweep_actions, self.confirm_clear_sweep_region, "清空本图", kind="danger", compact=True)
        self.sweep_clear_btn.pack(side="right")

        sweep_scope_row = ttk.Frame(self.sweep_tab)
        sweep_scope_row.pack(fill="x", pady=(0, 2))
        ttk.Label(sweep_scope_row, text="扫描范围：骑乘100米 / 步行35米", style="Muted.TLabel",
                  font=("Microsoft YaHei UI", 8)).pack(side="left")
        ttk.Label(sweep_scope_row, text="每日 04:00 刷新", style="Muted.TLabel",
                  font=("Microsoft YaHei UI", 8)).pack(side="right")

        sweep_mode_row = ttk.Frame(self.sweep_tab)
        sweep_mode_row.pack(fill="x", pady=(0, 2))
        ttk.Label(sweep_mode_row, text="扫描机制：每15秒自动扫描一次", style="Muted.TLabel",
                  font=("Microsoft YaHei UI", 8)).pack(side="left")
        self.sweep_cd_text = tk.StringVar(value="就绪")
        ttk.Label(sweep_mode_row, textvariable=self.sweep_cd_text, style="Muted.TLabel",
                  font=("Microsoft YaHei UI", 8)).pack(side="right")
        ttk.Label(self.sweep_tab, text="按1/2/3切人或上下坐骑可重置冷却并立即扫描", style="Muted.TLabel",
                  font=("Microsoft YaHei UI", 8)).pack(anchor="w", pady=(0, 5))

        auto_card = tk.Frame(self.sweep_tab, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER)
        auto_card.pack(fill="x", pady=(0, 6))
        sweep_switch_row = tk.Frame(auto_card, bg=C.FIELD)
        sweep_switch_row.pack(fill="x", padx=6, pady=(6, 2))
        self.auto_switch_btn = Pill(sweep_switch_row, self.toggle_auto_switch, "○ 自动切人",
                                    compact=True, background=C.FIELD)
        self.auto_switch_btn.pack(side="left")
        Pill(sweep_switch_row, lambda: self.adjust_switch_interval(-0.5), "−",
             compact=True, background=C.FIELD).pack(side="left", padx=(6, 2))
        self.switch_interval_text = tk.StringVar()
        tk.Label(sweep_switch_row, textvariable=self.switch_interval_text, bg=C.FIELD, fg=C.MUTED,
                 font=("Microsoft YaHei UI", 9)).pack(side="left", padx=2)
        Pill(sweep_switch_row, lambda: self.adjust_switch_interval(0.5), "+",
             compact=True, background=C.FIELD).pack(side="left", padx=(2, 0))
        sweep_sprint_row = tk.Frame(auto_card, bg=C.FIELD)
        sweep_sprint_row.pack(fill="x", padx=6, pady=(2, 2))
        self.auto_sprint_btn = Pill(sweep_sprint_row, self.toggle_auto_sprint, "○ 自动冲刺",
                                    compact=True, background=C.FIELD)
        self.auto_sprint_btn.pack(side="left")
        self.mount_state_text = tk.StringVar(value="未开启")
        tk.Label(sweep_sprint_row, textvariable=self.mount_state_text, bg=C.FIELD, fg=C.MUTED,
                 font=("Microsoft YaHei UI", 9)).pack(side="right", padx=2)
        admin_row = tk.Frame(auto_card, bg=C.FIELD)
        admin_row.pack(fill="x", padx=6, pady=(2, 2))
        self.admin_status_var = tk.StringVar()
        self.admin_status_lbl = tk.Label(
            admin_row, textvariable=self.admin_status_var, bg=C.FIELD, fg=C.ACCENT_TEXT,
            anchor="w", justify="left", font=("Microsoft YaHei UI", 8, "bold"),
            wraplength=round((286 if self.is_admin else 206) * widgets.SCALE),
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
        tk.Label(auto_card, textvariable=self.sweep_switch_hint, bg=C.FIELD, fg=C.MUTED, anchor="w",
                 justify="left", font=("Microsoft YaHei UI", 8),
                 wraplength=round(290 * widgets.SCALE)).pack(fill="x", padx=8, pady=(0, 6))

        catch_card = tk.Frame(self.sweep_tab, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER)
        catch_card.pack(fill="x", pady=(0, 6))
        self.catch_summary_var = tk.StringVar()
        tk.Label(catch_card, textvariable=self.catch_summary_var, bg=C.FIELD, fg=C.TEXT, anchor="w",
                 justify="left", font=("Microsoft YaHei UI", 9)).pack(fill="x", padx=8, pady=(6, 4))
        catch_btns = tk.Frame(catch_card, bg=C.FIELD)
        catch_btns.pack(fill="x", padx=6, pady=(0, 4))
        Pill(catch_btns, lambda: self.manual_add_catch(prefix="异色", shiny=False), "+ 异色",
             compact=True, background=C.FIELD).pack(side="left", padx=(0, 3))
        Pill(catch_btns, lambda: self.manual_add_catch(prefix="星彩", shiny=False), "+ 星彩",
             compact=True, background=C.FIELD).pack(side="left", padx=(0, 3))
        Pill(catch_btns, lambda: self.manual_add_catch(prefix="", shiny=True), "+ 闪光",
             compact=True, background=C.FIELD).pack(side="left", padx=(0, 3))
        Pill(catch_btns, self.undo_last_catch, "撤销", compact=True, background=C.FIELD).pack(side="right")
        catch_view_row = tk.Frame(catch_card, bg=C.FIELD)
        catch_view_row.pack(fill="x", padx=6, pady=(0, 6))
        self.catch_screenshot_btn = Pill(catch_view_row, self.toggle_catch_screenshot, "● 自动截图",
                                         compact=True, background=C.FIELD)
        self.catch_screenshot_btn.pack(side="left")
        self.catch_gallery_btn = Pill(catch_view_row, self.open_catch_gallery, "📷 查看截图",
                                      compact=True, background=C.FIELD)
        self.catch_gallery_btn.pack(side="left", padx=(4, 0))
        Pill(catch_view_row, self.open_catch_folder, "截图目录",
             compact=True, background=C.FIELD).pack(side="right")
        self.special_spots_row = tk.Frame(catch_card, bg=C.FIELD)
        self.special_spots_var = tk.StringVar(value="")
        tk.Label(self.special_spots_row, textvariable=self.special_spots_var, bg=C.FIELD, fg=C.MUTED,
                 anchor="w", font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(2, 0))
        Pill(self.special_spots_row, self.clear_region_special_spots, "清空标点",
             compact=True, background=C.FIELD).pack(side="right")

        sweep_card = tk.Frame(self.sweep_tab, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER)
        sweep_card.pack(fill="x", pady=(0, 6))
        self.sweep_summary = tk.StringVar()
        tk.Label(sweep_card, textvariable=self.sweep_summary, bg=C.FIELD, fg=C.TEXT, anchor="w",
                 justify="left", font=("Microsoft YaHei UI", 9)).pack(fill="x", padx=8, pady=6)

        ttk.Label(self.sweep_tab, text="未覆盖奇波与首领（点击跳转）", style="Muted.TLabel").pack(
            anchor="w", pady=(0, 4))
        self.sweep_list = self.make_list(self.sweep_tab)

    def sweep_key(self, event):
        if not isinstance(event.widget, (tk.Entry, ttk.Entry, ttk.Combobox)) and not event.state & 4:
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
        self.sweep_button.update_label("◎ 扫图中" if self.sweep.enabled else "◎ 扫图", self.sweep.enabled)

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
            return "✓ 已以管理员运行（自动按键可用）", C.ON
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
        return " · ".join(parts)

    def refresh_sweep_ui(self, force_list=False):
        self.update_sweep_button()
        self.sweep_toggle_btn.kind = "normal" if self.sweep.enabled else "primary"
        self.sweep_toggle_btn.update_label("暂停扫图" if self.sweep.enabled else "开启扫图", self.sweep.enabled)
        self.sweep_vis_btn.update_label("● 覆盖显示" if self.sweep.visible else "○ 覆盖隐藏", self.sweep.visible)
        self.auto_switch_btn.update_label(
            "● 自动切人" if self.sweep.auto_switch else "○ 自动切人", self.sweep.auto_switch
        )
        self.switch_interval_text.set(f"{self.sweep.switch_interval:.1f}s")
        self.auto_sprint_btn.update_label(
            "● 自动冲刺" if self.sweep.auto_sprint else "○ 自动冲刺", self.sweep.auto_sprint
        )
        if hasattr(self, "keep_swept_pins_btn"):
            keep = self.sweep.keep_swept_pins
            self.keep_swept_pins_btn.update_label(
                ("● " if keep else "○ ") + "保留已扫过区域奇波标记", keep
            )
        catch_on = self.sweep.catch_screenshot
        if hasattr(self, "catch_screenshot_btn"):
            self.catch_screenshot_btn.update_label(
                ("● " if catch_on else "○ ") + "自动截图", catch_on
            )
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
                f"📷 查看截图({img_count})" if img_count else "📷 查看截图"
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
            text = "未开启"
        elif self.mount_state.mounted and self.mount_state.dash_ready:
            text = "骑乘·冲刺就绪"
        elif self.mount_state.mounted:
            text = "骑乘·冷却中"
        else:
            text = "未骑乘"
        if text != self.mount_state_text.get():
            self.mount_state_text.set(text)

    def update_sweep_cd_label(self, now=None):
        if not hasattr(self, "sweep_cd_text"):
            return
        if not self.sweep.enabled:
            text = "未开启"
        else:
            rem = self.sweep.scan_remaining(now)
            text = "就绪" if rem is None or rem <= 0.05 else f"扫描冷却 {rem:.1f}s"
        if text != self.sweep_cd_text.get():
            self.sweep_cd_text.set(text)

    def refresh_sweep_list(self, force=False):
        if self.current_tab != "sweep" or self.mode != "expanded":
            return
        now = perf_counter()
        if not force and (now - self.last_sweep_list < .5 or not self.sweep_tab.winfo_viewable()):
            return
        self.last_sweep_list = now
        located = self.fix is not None and self.fix.region == self.region
        origin = (self.fix.x, self.fix.y) if located else self.center
        inputs = (self.region, self.pois.get(self.region), self.sweep.version, located)
        previous = self.sweep_list_view
        if not force and previous and inputs == previous[0] and math.dist(origin, previous[1]) <= 8:
            return
        self.sweep_list_view = (inputs, origin)
        st = self.get_sweep_stats()
        ox, oy = origin
        points = sorted(st["uncovered"], key=lambda p: (math.hypot(p.x - ox, p.y - oy),
                                                        p.category != "地区首领", p.category, p.id))
        ratio = METERS_PER_PIXEL.get(self.region)
        suffixes = []
        for p in points:
            dx, dy = p.x - ox, p.y - oy
            dist = math.hypot(dx, dy)
            dist_text = f"{dist * ratio:.0f} 米" if ratio else f"{dist:.0f}"
            suffixes.append(f"{dist_text} · {direction(dx, dy)}")
        self.set_list(self.sweep_list, points, (p.name for p in points), suffixes)

    def current_sweep_radius(self):
        return SWEEP_RADIUS_METERS if self.mount_state.mounted else SWEEP_FOOT_RADIUS_METERS

    def toggle_sweep(self):
        self.sweep.set_enabled(not self.sweep.enabled)
        if not self.sweep.enabled:
            self.mount_state = MountState()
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
        else:
            self.refresh_sweep_ui(force_list=True)

    def on_sweep_changed(self, force_list=False):
        self._sync_worker_sweep_flag()
        self.autoswitch.configure(keys=self.sweep.switch_keys, interval=self.sweep.switch_interval)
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
        located_now = bool(self.fix is not None and self.chip.text in ("已定位", "跟踪中(弱)"))
        switch_active = bool(self.sweep.enabled and self.sweep.auto_switch)
        sprint_active = bool(self.sweep.enabled and self.sweep.auto_sprint)
        auto_pressed, manual_pressed = self.autoswitch.step(
            now, active=switch_active,
            game_foreground=game_fg, located=True,
            mounted=self.mount_state.mounted,
        )
        if auto_pressed:
            self.autosprint.pause_for(0.25, now)
        sprint_pressed = self.autosprint.step(
            now, active=sprint_active,
            game_foreground=game_fg, located=True,
            mounted=self.mount_state.mounted, dash_ready=self.mount_state.dash_ready,
        )
        if sprint_pressed:
            self.autoswitch.pause_for(0.25, now)
        if switch_active:
            block_reason = self.autoswitch.last_block_reason
            prev_reason = getattr(self, "_last_switch_block", None)
            if block_reason != prev_reason:
                if block_reason in ("not_foreground", "modifier", "paused", "send_failed") and self.mount_state.mounted:
                    logging.info("自动切人暂停: reason=%s (mounted=True, game_fg=%s)", block_reason, game_fg)
                elif block_reason is None and prev_reason in ("not_foreground", "modifier", "paused", "send_failed", "not_mounted"):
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
