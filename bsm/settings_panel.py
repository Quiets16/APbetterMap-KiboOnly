"""设置侧栏页面、悬浮小窗参数同步与全局快捷键绑定。"""
import ctypes as c
from ctypes import wintypes as w
import logging
import os
from queue import Empty
from pathlib import PureWindowsPath
import sys
from time import perf_counter
import tkinter as tk
from tkinter import ttk

from PIL import ImageTk

from . import capture
from .capture import (GameWindowPreference, ancestor, cloud_page, foreground, game_title_keyword,
                      iconic, is_game_name, is_window_foreground, list_candidate_windows,
                      web_browser, window_info)
from .hotkey import (
    event_ctrl_alt_hotkey,
    event_hotkey,
    hotkey_hint,
    parse_ctrl_alt_hotkey,
    uses_foreground_scope,
)
from .mapdata import FOG_STATE
from .overlay import HANDLE_WIDTH, WARNING
from .render import search_icon
from .store import overlay_defaults
from .theme import C, apply_window_chrome, dark_title, recolor
from . import widgets
from .widgets import DarkList, Pill, Row, ScrollFrame, ToggleSwitch

HOTKEY_SPECS = (
    ("hotkey", "展开 / 小窗", True),
    ("sweep_hotkey", "开关扫图", False),
    ("locate_hotkey", "定位 / 跟随", False),
    ("auto_switch_hotkey", "自动切人", False),
    ("auto_sprint_hotkey", "自动冲刺", False),
)


class SettingsPanelMixin:
    """设置页构建、悬浮小窗配置调节、全局热键录入与轮询处理。"""

    def _build_settings_tab(self):
        self.settings_scroll = ScrollFrame(self.settings_tab, background=C.PANEL)
        self.settings_scroll.pack(fill="both", expand=True)
        self.settings_canvas = self.settings_scroll.canvas
        body = self.settings_body = self.settings_scroll.body

        def section(title):
            box = tk.Frame(body, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER, padx=10, pady=7)
            box.pack(fill="x", pady=(0, 6))
            tk.Label(box, text=title, bg=C.FIELD, fg=C.TEXT, anchor="w",
                     font=("Microsoft YaHei UI", 9, "bold")).pack(fill="x", pady=(0, 4))
            return box

        def text_lbl(parent, text=None, variable=None, muted=False):
            lbl = tk.Label(parent, text=text, textvariable=variable, bg=C.FIELD,
                           fg=C.MUTED if muted else C.TEXT, anchor="w", justify="left",
                           font=("Microsoft YaHei UI", 8 if muted else 9),
                           wraplength=round(284 * widgets.SCALE))
            self._sidebar_wrap_labels.append(lbl)
            return lbl

        hud_box = section("悬浮小窗")
        self.hotkey_capture = self.hotkey_capture_button = None
        self.overlay_opacity = tk.StringVar()
        self.overlay_zoom_text = tk.StringVar()
        self.overlay_notice = tk.StringVar()
        self.overlay_banner = ttk.Label(self.root, textvariable=self.overlay_notice, style="Status.TLabel",
                                        wraplength=310, justify="left")

        r1 = tk.Frame(hud_box, bg=C.FIELD)
        r1.pack(fill="x", pady=2)
        self.overlay_edit = Pill(r1, self.start_hud_edit, "调整小窗位置", kind="primary",
                                 compact=True, background=C.FIELD)
        self.overlay_edit.pack(side="left")
        Pill(r1, self.reset_overlay, "恢复默认设置", compact=True, background=C.FIELD).pack(
            side="left", padx=(6, 0))

        r2 = tk.Frame(hud_box, bg=C.FIELD)
        r2.pack(fill="x", pady=(4, 3))
        tk.Label(r2, textvariable=self.overlay_zoom_text, bg=C.FIELD, fg=C.TEXT,
                 font=("Microsoft YaHei UI", 9)).pack(side="left")
        for text, mult in (("−", 1 / 1.25), ("+", 1.25)):
            Pill(r2, lambda m=mult: self.zoom_overlay(m), text, compact=True,
                 background=C.FIELD).pack(side="left", padx=(4, 0))
        tk.Label(r2, textvariable=self.overlay_opacity, bg=C.FIELD, fg=C.TEXT,
                 font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(10, 0))
        for text, delta in (("−", -.05), ("+", .05)):
            Pill(r2, lambda d=delta: self.change_overlay_opacity(d), text, compact=True,
                 background=C.FIELD).pack(side="left", padx=(4, 0))

        self.overlay_exclude_button = ToggleSwitch(hud_box, self.toggle_overlay_exclusion, "对截屏隐身",
                                                   background=C.FIELD)
        self.overlay_exclude_button.pack(fill="x", pady=(2, 1))
        self.hotkey_footer_button = ToggleSwitch(hud_box, self.toggle_hotkey_footer, "小窗显示快捷键提示",
                                                 background=C.FIELD)
        self.hotkey_footer_button.pack(fill="x", pady=1)
        self.topmost_button = ToggleSwitch(hud_box, self.toggle_topmost, "展开时窗口置顶",
                                           background=C.FIELD)
        self.topmost_button.pack(fill="x", pady=(1, 0))

        sweep_box = section("扫图显示")
        self.keep_swept_pins_btn = ToggleSwitch(sweep_box, self.toggle_keep_swept_pins,
                                                "保留已扫过区域奇波标记", background=C.FIELD)
        self.keep_swept_pins_btn.pack(fill="x")
        self.sweep_highlight_mask_btn = ToggleSwitch(sweep_box, self.toggle_sweep_highlight_mask,
                                                     "已扫过范围高亮显示", background=C.FIELD)
        self.sweep_highlight_mask_btn.tip = "开启后已扫过区域改为醒目的品红紫高亮色显示，默认关闭"
        self.sweep_highlight_mask_btn.pack(fill="x", pady=(2, 0))

        target_box = section("目标窗口（云玩/串流适配）")
        self.target_window_hwnd = None
        self.target_window_text = tk.StringVar(value="当前：自动识别游戏窗口")
        self.target_picker = None
        self._target_picker_all_items = []
        self._target_picker_items = []
        self._target_picker_list = None
        self._target_picker_hint = None
        self._target_picker_query = None
        self._target_picker_search_photo = None
        text_lbl(target_box, variable=self.target_window_text).pack(anchor="w", pady=(0, 4))
        t_row = tk.Frame(target_box, bg=C.FIELD)
        t_row.pack(fill="x", pady=(0, 4))
        self.target_pick_button = Pill(t_row, self.open_target_window_picker, "选择窗口…",
                                       kind="primary", compact=True, background=C.FIELD)
        self.target_pick_button.pack(side="left")
        self.target_auto_button = Pill(t_row, self.reset_target_window, "恢复自动",
                                       compact=True, background=C.FIELD)
        self.target_auto_button.pack(side="left", padx=(6, 0))
        text_lbl(target_box, "自动识别国服/TapTap/渠道服及云游戏；点击底部状态栏左侧也可随时选窗",
                 muted=True).pack(anchor="w")

        key_box = section("快捷键")
        text_lbl(key_box, "点按钮后按新键，Esc 取消，Delete 清空", muted=True).pack(
            anchor="w", pady=(0, 4))
        for key, label, _required in HOTKEY_SPECS:
            k_row = tk.Frame(key_box, bg=C.FIELD)
            k_row.pack(fill="x", pady=2)
            tk.Label(k_row, text=label, bg=C.FIELD, fg=C.TEXT,
                     font=("Microsoft YaHei UI", 9)).pack(side="left")
            self.add_hotkey_button(k_row, key, background=C.FIELD).pack(side="right")
        text_lbl(key_box, "扫图/定位/切人/冲刺按单键即存为 Ctrl+Alt+<键>（全局可用）", muted=True).pack(
            anchor="w", pady=(3, 0))
        text_lbl(key_box, variable=self.overlay_key_notice, muted=True).pack(anchor="w")

        app_box = section("版本与反馈")
        text_lbl(app_box, variable=self._update_status_text).pack(anchor="w", pady=(0, 4))
        app_row = tk.Frame(app_box, bg=C.FIELD)
        app_row.pack(fill="x", pady=(0, 4))
        self.check_update_button = Pill(
            app_row, lambda: self.check_for_updates(manual=True), "检查更新",
            kind="primary", compact=True, background=C.FIELD,
        )
        self.check_update_button.pack(side="left")
        self.feedback_button = Pill(
            app_row, self.open_feedback_dialog, "问题反馈 / 导出日志",
            compact=True, background=C.FIELD,
        )
        self.feedback_button.pack(side="left", padx=(6, 0))
        text_lbl(app_box, "启动自动检查新版本并支持一键解压覆盖；反馈可打包脱敏日志与截图",
                 muted=True).pack(anchor="w")

        self.settings_scroll.bind_wheel_children()
        self.sync_overlay_controls()

    def sync_overlay_controls(self):
        cfg = self.overlay.settings
        self.overlay_edit.update_label("锁定小窗" if self.overlay.editing else "调整小窗位置")
        self.overlay_exclude_button.set_state(cfg["exclude_capture"])
        self.hotkey_footer_button.set_state(cfg["hotkey_footer"])
        self.topmost_button.set_state(cfg.get("expanded_topmost", True))
        self.overlay_opacity.set(f"透明度 {cfg['opacity']:.0%}")
        self.overlay_zoom_text.set(f"缩放 {cfg['zoom']:.2f}")

    def overlay_changed(self):
        self.schedule_save()
        cfg = self.overlay.settings
        state = (self.mode, self.overlay.editing, cfg["opacity"], cfg["zoom"],
                 cfg["exclude_capture"], cfg["hotkey_footer"], cfg.get("expanded_topmost", True))
        if state != getattr(self, "overlay_controls_state", None):
            self.overlay_controls_state = state
            self.sync_overlay_controls()

    def zoom_overlay(self, multiplier):
        cfg = self.overlay.settings
        cfg["zoom"] = min(5, max(.08, cfg["zoom"] * multiplier))
        self.overlay_changed()
        if self.mode == "compact":
            self.request_draw()

    def change_overlay_opacity(self, delta):
        cfg = self.overlay.settings
        cfg["opacity"] = round(min(1, max(.3, cfg["opacity"] + delta)), 2)
        if self.overlay.editing:
            self.overlay.last_input = perf_counter()
        self.overlay.apply_opacity()
        self.overlay_changed()

    def toggle_overlay_exclusion(self):
        cfg = self.overlay.settings
        cfg["exclude_capture"] = not cfg["exclude_capture"]
        self.overlay.apply_affinity()
        self.overlay_changed()

    def reset_overlay(self):
        defaults = overlay_defaults()
        reset_keys = (
            "x", "y", "w", "h", "desktop_x", "desktop_y",
            "opacity", "zoom", "exclude_capture", "hotkey_footer", "expanded_topmost",
        )
        self.overlay.settings.update({key: defaults[key] for key in reset_keys})
        self.store.data["zooms"]["overlay"].clear()
        self.overlay.drag = None
        self.overlay.apply_opacity()
        self.overlay.apply_affinity()
        if self.mode == "compact":
            self.overlay.rect = None
            self.overlay.sync_compact_geometry(perf_counter(), self.overlay_snapshot)
            self.hud_chrome_key = None
            self.request_draw()
        else:
            self.root.wm_attributes("-topmost", self.overlay.settings["expanded_topmost"])
            self.overlay.apply_window_mode("expanded", editing=False)
        self.overlay_changed()

    def toggle_hotkey_footer(self):
        cfg = self.overlay.settings
        cfg["hotkey_footer"] = not cfg["hotkey_footer"]
        self.overlay_changed()
        if self.mode == "compact":
            self.hud_chrome_key = None
            self.request_draw()

    def toggle_topmost(self):
        cfg = self.overlay.settings
        enabled_top = not cfg.get("expanded_topmost", True)
        cfg["expanded_topmost"] = enabled_top
        if self.mode == "expanded":
            self.root.wm_attributes("-topmost", enabled_top)
            self.overlay.apply_window_mode("expanded", editing=False)
        self.overlay_changed()

    @staticmethod
    def _format_target_window(title, exe_name, width, height):
        prefix = f"[{exe_name}] " if exe_name else ""
        return f"{prefix}{title} ({width}×{height})"

    @staticmethod
    def _is_recommended_target(title, exe_name):
        stem = PureWindowsPath(exe_name).stem if exe_name else ""
        if stem and is_game_name(stem):
            return True
        if web_browser(stem):
            return bool(cloud_page(title))
        return bool(game_title_keyword(title))

    def _close_target_picker(self):
        win = getattr(self, "target_picker", None)
        if win is not None and win.winfo_exists():
            win.destroy()
        self.target_picker = None
        self._target_picker_all_items = []
        self._target_picker_items = []
        self._target_picker_list = None
        self._target_picker_hint = None
        self._target_picker_query = None
        self._target_picker_search_photo = None

    def _recolor_target_picker(self, _mapping=None):
        win = getattr(self, "target_picker", None)
        if win is not None and win.winfo_exists():
            if hasattr(self, "_target_picker_search_lbl") and self._target_picker_search_lbl.winfo_exists():
                self._target_picker_search_photo = ImageTk.PhotoImage(
                    search_icon(round(14 * widgets.SCALE), C.MUTED), master=win
                )
                self._target_picker_search_lbl.configure(image=self._target_picker_search_photo)
            if self._target_picker_list is not None:
                self._apply_target_picker_filter()
            try:
                hwnd = ancestor(win.winfo_id(), 2) or win.winfo_id()
                dark_title(hwnd, C.name == "dark")
                apply_window_chrome(hwnd, C.name == "dark", caption_hex=C.PANEL)
            except Exception:  # noqa: BLE001 — 标题栏改色失败不影响窗口使用
                pass

    def _sync_chip_target_binding(self, manual_label=""):
        chip = getattr(self, "chip", None)
        if chip is None or not hasattr(chip, "set_manual"):
            return
        if manual_label:
            chip.set_manual("手动", f"当前目标窗口：{manual_label}")
        else:
            chip.set_manual("", "")

    def _restore_target_window_preference(self):
        saved = self.store.data.get("target_window")
        if not isinstance(saved, dict):
            self._sync_chip_target_binding("")
            return
        exe_stem = str(saved.get("exe_stem") or "").strip()
        cls = str(saved.get("class") or "").strip()
        title = str(saved.get("title") or "").strip()
        if not exe_stem or not cls:
            self._sync_chip_target_binding("")
            return
        pref = GameWindowPreference({"exe_stem": exe_stem, "class": cls, "title": title})
        label = f"[{exe_stem}.exe] {title}" if title else f"[{exe_stem}.exe]"
        self.target_window_text.set(f"当前：[记住] {label}")
        self._sync_chip_target_binding(label)
        if hasattr(self.worker, "set_preferred_window"):
            self.worker.set_preferred_window(pref)

    def select_target_window(self, hwnd, label):
        self.target_window_hwnd = int(hwnd)
        self.target_window_text.set(f"当前：[手动] {label}")
        self._sync_chip_target_binding(label)
        info = window_info(self.target_window_hwnd)
        if info is not None and info[0] and info[1] and hasattr(self.worker, "set_preferred_window"):
            stem, cls, title = info
            saved = {"exe_stem": stem, "class": cls, "title": title}
            self.store.data["target_window"] = saved
            self.schedule_save()
            pref = GameWindowPreference(saved)
            pref.picked_hwnd = self.target_window_hwnd
            self.worker.set_preferred_window(pref)
        elif hasattr(self.worker, "set_target_window"):
            self.worker.set_target_window(self.target_window_hwnd)
        self.fix = None
        self.heading = None
        self.star_bond_active = False
        self.trail.clear()
        self.hud_chrome_key = None
        self.request_draw()
        logging.info("已手动绑定目标窗口: %s", label)
        self.status.set(f"已绑定目标窗口：{label}")

    def reset_target_window(self):
        self.target_window_hwnd = None
        self.target_window_text.set("当前：自动识别游戏窗口")
        self._sync_chip_target_binding("")
        if self.store.data.get("target_window") is not None:
            self.store.data["target_window"] = None
            self.schedule_save()
        if hasattr(self.worker, "set_preferred_window"):
            self.worker.set_preferred_window(None)
        elif hasattr(self.worker, "set_target_window"):
            self.worker.set_target_window(None)
        self.fix = None
        self.heading = None
        self.star_bond_active = False
        self.trail.clear()
        self.hud_chrome_key = None
        self.request_draw()
        logging.info("已恢复自动识别游戏窗口")
        self.status.set("已恢复自动识别游戏窗口")

    def _apply_target_picker_filter(self):
        if self._target_picker_list is None:
            return
        query = (self._target_picker_query.get().strip().casefold()
                 if self._target_picker_query is not None else "")
        all_items = getattr(self, "_target_picker_all_items", [])
        if query:
            items = [item for item in all_items
                     if query in item[1].casefold() or query in item[2].casefold()]
        else:
            items = list(all_items)
        self._target_picker_items = items
        saved = self.store.data.get("target_window")
        saved_stem = str(saved.get("exe_stem") or "").casefold() if isinstance(saved, dict) else ""
        saved_title = str(saved.get("title") or "").strip() if isinstance(saved, dict) else ""
        rows = []
        selected = None
        for idx, (hwnd, title, exe_name, width, height) in enumerate(items):
            stem = PureWindowsPath(exe_name).stem.casefold() if exe_name else ""
            is_cur = (self.target_window_hwnd == hwnd
                      or (self.target_window_hwnd is None and saved_stem
                          and stem == saved_stem and (not saved_title or title == saved_title)))
            is_rec = self._is_recommended_target(title, exe_name)
            tags = []
            if is_cur:
                tags.append("[当前]")
                selected = idx
            if is_rec:
                tags.append("[推荐]")
            prefix = f"{' '.join(tags)} " if tags else ""
            exe_part = f"[{exe_name}] " if exe_name else ""
            color = C.ACCENT_TEXT if (is_cur or is_rec) else None
            rows.append(Row(label=f"{prefix}{exe_part}{title}", suffix=f"{width}×{height}", color=color))
        self._target_picker_list.set_rows(rows, selected=selected)
        if self._target_picker_hint is not None:
            if not all_items:
                self._target_picker_hint.set("未发现可选窗口（请确保游戏或云玩窗口未最小化且尺寸 ≥ 640×360）")
            elif query and not items:
                self._target_picker_hint.set(f"未找到包含「{self._target_picker_query.get().strip()}」的窗口（共 {len(all_items)} 个可选窗口）")
            elif query:
                self._target_picker_hint.set(f"匹配 {len(items)} / {len(all_items)} 个窗口，双击或点击「绑定所选窗口」确认")
            else:
                self._target_picker_hint.set(f"共发现 {len(items)} 个可选窗口（疑似游戏/云玩已置顶），双击或按回车绑定")

    def _refresh_target_picker(self):
        if self._target_picker_list is None:
            return
        self._target_picker_all_items = list(list_candidate_windows())
        self._apply_target_picker_filter()

    def _confirm_target_picker(self, index=None):
        if not self._target_picker_items:
            return
        if index is None and self._target_picker_list is not None:
            index = self._target_picker_list.selected
        if index is None or not (0 <= index < len(self._target_picker_items)):
            return
        hwnd, title, exe_name, width, height = self._target_picker_items[index]
        label = self._format_target_window(title, exe_name, width, height)
        self.select_target_window(hwnd, label)
        self._close_target_picker()

    def open_target_window_picker(self):
        existing = getattr(self, "target_picker", None)
        if existing is not None and existing.winfo_exists():
            self._refresh_target_picker()
            existing.lift()
            existing.focus_force()
            return
        win = self.target_picker = tk.Toplevel(self.root)
        win.title("选择目标窗口（云玩/串流适配）")
        win.configure(bg=C.PANEL)
        win.transient(self.root)
        win.geometry(f"{round(560 * widgets.SCALE)}x{round(400 * widgets.SCALE)}")
        win.minsize(round(420 * widgets.SCALE), round(300 * widgets.SCALE))
        if self.overlay.settings.get("expanded_topmost", True):
            win.wm_attributes("-topmost", True)
        win.protocol("WM_DELETE_WINDOW", self._close_target_picker)
        win.bind("<Escape>", lambda _: self._close_target_picker())
        try:
            win.update_idletasks()
            hwnd = ancestor(win.winfo_id(), 2) or win.winfo_id()
            dark_title(hwnd, C.name == "dark")
            apply_window_chrome(hwnd, C.name == "dark", caption_hex=C.PANEL)
        except Exception:  # noqa: BLE001
            pass

        body = tk.Frame(win, bg=C.PANEL, padx=12, pady=10)
        body.pack(fill="both", expand=True)

        search_row = tk.Frame(body, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER)
        search_row.pack(fill="x", pady=(0, 8))
        self._target_picker_search_photo = ImageTk.PhotoImage(
            search_icon(round(14 * widgets.SCALE), C.MUTED), master=win
        )
        self._target_picker_search_lbl = tk.Label(search_row, image=self._target_picker_search_photo,
                                                  bg=C.FIELD, padx=6)
        self._target_picker_search_lbl.pack(side="left")
        self._target_picker_query = tk.StringVar()
        entry_wrap = tk.Frame(search_row, bg=C.FIELD)
        entry_wrap.pack(side="left", fill="x", expand=True)
        self._target_picker_entry = tk.Entry(
            entry_wrap, textvariable=self._target_picker_query, bg=C.FIELD, fg=C.TEXT,
            insertbackground=C.TEXT, relief="flat", borderwidth=0, highlightthickness=0,
            font=("Microsoft YaHei UI", 9),
        )
        self._target_picker_entry.pack(fill="both", expand=True, pady=5)
        placeholder = tk.Label(entry_wrap, text="搜索窗口标题或进程名（如 chrome / 蓝色星原）…",
                               bg=C.FIELD, fg=C.HINT, font=("Microsoft YaHei UI", 9), anchor="w")
        placeholder.bind("<Button-1>", lambda _: self._target_picker_entry.focus_set())

        def _sync_placeholder(*_):
            if self._target_picker_query.get():
                placeholder.place_forget()
            else:
                placeholder.place(relx=0, rely=0.5, anchor="w")

        self._target_picker_query.trace_add("write", lambda *_: (_sync_placeholder(), self._apply_target_picker_filter()))
        _sync_placeholder()
        clear_btn = Pill(search_row, lambda: self._target_picker_query.set(""), "清空",
                         compact=True, background=C.FIELD, subtle=True)
        clear_btn.pack(side="right", padx=2, pady=1)

        self._target_picker_hint = tk.StringVar()
        tk.Label(body, textvariable=self._target_picker_hint, bg=C.PANEL, fg=C.MUTED,
                 anchor="w", justify="left", font=("Microsoft YaHei UI", 9),
                 wraplength=round(520 * widgets.SCALE)).pack(fill="x", pady=(0, 6))

        list_wrap = tk.Frame(body, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER)
        list_wrap.pack(fill="both", expand=True)
        self._target_picker_list = DarkList(list_wrap, lambda _idx: None, lambda _cat: None)
        self._target_picker_list.canvas.bind("<Double-Button-1>", lambda _: self._confirm_target_picker())
        self._target_picker_list.canvas.bind("<Return>", lambda _: self._confirm_target_picker())

        footer = tk.Frame(body, bg=C.PANEL)
        footer.pack(fill="x", pady=(10, 0))
        Pill(footer, self._refresh_target_picker, "刷新列表", compact=True).pack(side="left")
        Pill(footer, lambda: (self.reset_target_window(), self._close_target_picker()),
             "恢复自动", compact=True).pack(side="left", padx=(6, 0))
        Pill(footer, self._close_target_picker, "取消", compact=True).pack(side="right")
        Pill(footer, self._confirm_target_picker, "绑定所选窗口", kind="primary",
             compact=True).pack(side="right", padx=(0, 6))

        self._refresh_target_picker()

    def hotkey_control(self, key="hotkey"):
        controls = self.__dict__.setdefault("hotkey_controls", {})
        if key not in controls:
            bindings = {
                "hotkey": self.hotkey,
                "sweep_hotkey": getattr(self, "sweep_hotkey", None),
                "locate_hotkey": getattr(self, "locate_hotkey", None),
                "auto_switch_hotkey": getattr(self, "switch_hotkey", None),
                "auto_sprint_hotkey": getattr(self, "sprint_hotkey", None),
            }
            controls[key] = [], self.overlay_key_notice, bindings.get(key)
        return controls[key]

    def _sync_foreground_hotkeys(self):
        watcher = getattr(self, "fg_hotkey_watcher", None)
        if watcher is None:
            return
        cfg = self.overlay.settings
        for key, _label, required in HOTKEY_SPECS:
            if required:
                continue
            combo = cfg.get(key, "")
            if combo and uses_foreground_scope(combo):
                watcher.set(key, combo)
            else:
                watcher.set(key, "")

    def _is_own_window_foreground(self):
        if sys.platform != "win32":
            try:
                return bool(self.root.focus_displayof())
            except tk.TclError:
                return False
        fg = foreground()
        if not fg:
            return False
        if self.overlay.hwnd and fg == self.overlay.hwnd:
            return True
        if hasattr(capture, "window_pid"):
            try:
                pid = w.DWORD()
                capture.window_pid(fg, c.byref(pid))
                return pid.value == os.getpid()
            except OSError:
                return False
        return False

    def _focus_is_text_input(self):
        try:
            focused = self.root.focus_get()
        except (tk.TclError, KeyError):
            return False
        return isinstance(focused, (tk.Entry, ttk.Entry, ttk.Combobox, tk.Text))

    def add_hotkey_button(self, parent, key="hotkey", background=None):
        tag = "HotkeyCapture"
        if not getattr(self, "hotkey_tag_bound", False):
            self.root.bind_class(tag, "<KeyPress>", self.capture_hotkey_event)
            self.root.bind_class(tag, "<Alt-KeyPress>", self.capture_hotkey_event)
            self.hotkey_tag_bound = True
        kwargs = {"background": background} if background else {}
        label = self.overlay.settings.get(key) or "未设置"
        button = Pill(parent, lambda: self.begin_hotkey_capture(key, button),
                      label, compact=True, **kwargs)
        button.bindtags((tag, *button.bindtags()))
        button.bind("<FocusOut>", lambda _: self.cancel_hotkey_capture(key)
                    if self.hotkey_capture_button is button else None, add="+")
        self.hotkey_control(key)[0].append(button)
        return button

    def _restore_hotkey_button_label(self, key):
        buttons, _, _ = self.hotkey_control(key)
        label = self.overlay.settings.get(key) or "未设置"
        for btn in buttons:
            btn.update_label(label, False)

    def begin_hotkey_capture(self, key, button=None):
        self.cancel_hotkey_capture()
        self.hotkey_capture = key
        self.overlay.capturing_hotkey = True
        buttons, notice, _ = self.hotkey_control(key)
        if key == "hotkey":
            notice.set("请按下新的快捷键（须含 Ctrl 或 Alt，Esc 取消）")
        else:
            notice.set("请直接按下目标键（自动保存为 Ctrl+Alt+<键>，Esc 取消，Delete 清空）")
        self.hotkey_capture_button = button or buttons[0]
        self.hotkey_capture_button.update_label("请按键…", True)
        self.hotkey_capture_button.focus_set()

    def cancel_hotkey_capture(self, key=None):
        active = self.hotkey_capture
        if active and (key is None or active == key):
            self.hotkey_capture = None
            self.hotkey_capture_button = None
            self.overlay.capturing_hotkey = False
            self._restore_hotkey_button_label(active)
            self.hotkey_control(active)[1].set("")

    def capture_hotkey_event(self, event):
        if self.hotkey_capture is None:
            return
        if event.keysym == "Escape":
            self.cancel_hotkey_capture()
        elif event.keysym in ("BackSpace", "Delete"):
            self.apply_hotkey_combo(self.hotkey_capture, "")
        elif event.keysym not in ("Control_L", "Control_R", "Alt_L", "Alt_R", "Shift_L", "Shift_R",
                                  "Super_L", "Super_R", "Win_L", "Win_R", "Meta_L", "Meta_R"):
            state = int(getattr(event, "state", 0))
            # 真实按键事件补采 Win32 实时修饰键状态，防止原生窗口下 Alt/Ctrl 状态位丢失
            if sys.platform == "win32" and getattr(event, "serial", 0) and hasattr(capture, "_key_state"):
                if capture._key_state(0x11) & 0x8000:
                    state |= 0x4
                if capture._key_state(0x12) & 0x8000:
                    state |= 0x20000
                if capture._key_state(0x10) & 0x8000:
                    state |= 0x1
            if self.hotkey_capture == "hotkey":
                combo = event_hotkey(event.keycode, state, keysym=getattr(event, "keysym", None))
            else:
                combo = event_ctrl_alt_hotkey(event.keycode, keysym=getattr(event, "keysym", None))
            self.apply_hotkey_combo(self.hotkey_capture, combo)
        return "break"

    def apply_hotkey_combo(self, key, combo):
        cfg = self.overlay.settings
        buttons, notice, binding = self.hotkey_control(key)
        watcher = getattr(self, "fg_hotkey_watcher", None)
        prev_btn = getattr(self, "hotkey_capture_button", None)
        if combo == "":
            self.hotkey_capture = None
            self.hotkey_capture_button = None
            self.overlay.capturing_hotkey = False
            if key == "hotkey":
                if prev_btn is not None:
                    prev_btn.update_label(cfg.get(key) or "未设置")
                notice.set("展开/小窗快捷键不可清空")
                return
            if binding is not None:
                binding.stop()
            if watcher is not None:
                watcher.set(key, "")
            label = "未设置"
            logging.info("已清空快捷键: key=%s", key)
        elif combo is None:
            if key == "hotkey":
                notice.set("请使用 Ctrl 或 Alt 搭配字母、数字或 F1–F12")
            else:
                notice.set("请直接按下字母、数字或 F1–F12（将自动绑定为 Ctrl+Alt+<键>）")
            return
        else:
            if key != "hotkey":
                normalized = parse_ctrl_alt_hotkey(combo)
                if normalized is None:
                    notice.set("请直接按下字母、数字或 F1–F12（将自动绑定为 Ctrl+Alt+<键>）")
                    return
                combo = normalized
            self.hotkey_capture = None
            self.hotkey_capture_button = None
            self.overlay.capturing_hotkey = False
            conflict = any(other != key and cfg.get(other) == combo for other, _, _ in HOTKEY_SPECS)
            fg_scoped = (key != "hotkey") and uses_foreground_scope(combo)
            if conflict:
                if prev_btn is not None:
                    prev_btn.update_label(cfg.get(key) or "未设置")
                notice.set("快捷键被占用")
                logging.warning("快捷键冲突未生效: key=%s combo=%s", key, combo)
                return
            if fg_scoped:
                if binding is not None:
                    binding.stop()
                if watcher is not None:
                    watcher.set(key, combo)
                logging.info("快捷键已绑定（前台作用域）: key=%s combo=%s", key, combo)
            else:
                if binding is not None and not binding.start(combo):
                    if prev_btn is not None:
                        prev_btn.update_label(cfg.get(key) or "未设置")
                    notice.set("快捷键被占用")
                    return
                if watcher is not None:
                    watcher.set(key, "")
                logging.info("快捷键已绑定（全局热键）: key=%s combo=%s", key, combo)
            label = combo
        cfg[key] = combo
        for button in buttons:
            button.update_label(label)
        notice.set("")
        if hasattr(self, "_refresh_hotkey_tips"):
            self._refresh_hotkey_tips()
        hint = getattr(self, "sweep_switch_hint", None)
        if hint is not None:
            hint.set(self._sweep_hint_text())
        self.hud_chrome_key = None
        self.overlay_changed()

    def _dispatch_hotkey_action(self, key, now):
        if key == "hotkey":
            if self.overlay.minimized:
                self.enter_expanded()
            elif self.mode == "compact" and self.overlay.editing:
                self.overlay.set_editing(False, now)
                self.hud_chrome_key = None
                self.request_draw()
            elif self.mode == "compact":
                self.enter_expanded()
            else:
                self.enter_compact()
        elif key == "sweep_hotkey":
            self.toggle_sweep()
            self.status.set("已开启今日扫图" if self.sweep.enabled else "已暂停扫图")
        elif key == "locate_hotkey":
            self.toggle_follow()
        elif key == "auto_switch_hotkey":
            self.toggle_auto_switch()
            if not self.sweep.auto_switch or self.is_admin:
                self.status.set("已开启自动切人" if self.sweep.auto_switch else "已暂停自动切人")
        elif key == "auto_sprint_hotkey":
            self.toggle_auto_sprint()
            if not self.sweep.auto_sprint or self.is_admin:
                self.status.set("已开启自动冲刺" if self.sweep.auto_sprint else "已暂停自动冲刺")

    def poll_overlay(self, now):
        for key, binding in (
            ("hotkey", self.hotkey),
            ("sweep_hotkey", getattr(self, "sweep_hotkey", None)),
            ("locate_hotkey", getattr(self, "locate_hotkey", None)),
            ("auto_switch_hotkey", self.switch_hotkey),
            ("auto_sprint_hotkey", self.sprint_hotkey),
        ):
            while binding is not None:
                try:
                    binding.events.get_nowait()
                except Empty:
                    break
                if self.hotkey_capture:
                    self.apply_hotkey_combo(self.hotkey_capture, self.overlay.settings.get(key, ""))
                else:
                    self._dispatch_hotkey_action(key, now)

        watcher = getattr(self, "fg_hotkey_watcher", None)
        if watcher is not None:
            game_hwnd = self.overlay_snapshot[0]
            own_fg = self._is_own_window_foreground()
            game_fg = bool(game_hwnd and is_window_foreground(game_hwnd))
            fg_allowed = (
                self.hotkey_capture is None
                and (game_fg or (own_fg and not self._focus_is_text_input()))
            )
            for key in watcher.poll(allowed=fg_allowed):
                self._dispatch_hotkey_action(key, now)

        if self.overlay.hwnd:
            is_min = bool(iconic(self.overlay.hwnd))
            if is_min and not self.overlay.minimized:
                self.overlay.minimized = True
            elif not is_min and self.overlay.minimized:
                self.overlay.minimized = False
                self.overlay.apply_window_mode(self.mode, self.overlay.editing)

        if self.overlay.consume_wake():
            self.wake_main_window()

        self.overlay.poll_handle_actions()

        if self.mode == "compact" and not self.overlay.minimized:
            self.overlay.sync_compact_geometry(now, self.overlay_snapshot)
            visible_to_cap = not self.overlay.settings["exclude_capture"] or self.overlay.affinity_error
            self.worker.overlay_rect = self.overlay.rect if visible_to_cap else None
            handle_w = (self.overlay.handle.rect[2] if self.overlay.handle.rect
                        else round(HANDLE_WIDTH * widgets.SCALE))
            loc_text = self._hud_loc_text()
            mstate = getattr(self, "mount_state", None)
            star_bond = bool(getattr(self, "star_bond_active", False)) if self.sweep.enabled else False
            mount_key = (bool(mstate.mounted), bool(mstate.dash_ready), star_bond) if (self.sweep.enabled and mstate) else None
            chrome_key = (self.canvas.winfo_width(), self.canvas.winfo_height(),
                          self.region, loc_text, self.overlay.editing, self.overlay.overlap,
                          self.sweep.enabled, mount_key, C.name, self.overlay.settings["hotkey"],
                          self.overlay.settings.get("sweep_hotkey", ""),
                          self.overlay.shortcut_reminder(now), handle_w,
                          self.has_admin_auto_warning())
            if chrome_key != self.hud_chrome_key:
                self.request_draw()
        else:
            self.worker.overlay_rect = None

        if self.startup_hotkey_pending:
            self.startup_hotkey_pending = False
            self.startup_hotkey_hint.set(hotkey_hint(self.overlay.settings))
            self.hotkey_hint_timer = self.root.after(5000, lambda: self.startup_hotkey_hint.set(""))

        notices = []
        if self.mode == "expanded":
            if self.overlay.overlap:
                notices.append(WARNING)
            if self.overlay.affinity_error and self.overlay.settings["exclude_capture"]:
                notices.append("无法开启对截屏隐身")
            if self.overlay.handle.failed:
                notices.append("无法创建迷你展开按钮")
            if "快捷键被占用" in self.overlay_key_notice.get():
                notices.append("快捷键被占用")
            if self.has_admin_auto_warning():
                notices.append("如需使用自动按键，请以管理员身份运行（点击「一键重启」）")
            if getattr(self, "ocr_notice", None) and self.sweep.catch_screenshot:
                notices.append(self.ocr_notice)
        notice = " · ".join(notices)
        if notice != self.overlay_notice.get():
            self.overlay_notice.set(notice)
            if notice and self.mode == "expanded":
                self.overlay_banner.pack(side="bottom", fill="x", before=self.body)
            else:
                self.overlay_banner.pack_forget()
