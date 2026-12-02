"""设置侧栏页面、悬浮小窗参数同步与全局快捷键绑定。"""
from queue import Empty
from time import perf_counter
import tkinter as tk
from tkinter import ttk

from .capture import iconic
from .hotkey import event_hotkey, hotkey_hint
from .overlay import HANDLE_WIDTH, WARNING
from .store import overlay_defaults
from .theme import C
from . import widgets
from .widgets import Pill

HOTKEY_SPECS = (
    ("hotkey", "展开 / 小窗", True),
    ("auto_switch_hotkey", "自动切人", False),
    ("auto_sprint_hotkey", "自动冲刺", False),
)


class SettingsPanelMixin:
    """设置页构建、悬浮小窗配置调节、全局热键录入与轮询处理。"""

    def _build_settings_tab(self):
        scanvas = self.settings_canvas = tk.Canvas(self.settings_tab, bg=C.PANEL, highlightthickness=0)
        scanvas.pack(fill="both", expand=True)
        body = self.settings_body = tk.Frame(scanvas, bg=C.PANEL)
        win_id = scanvas.create_window(0, 0, anchor="nw", window=body)
        body.bind("<Configure>", lambda _: scanvas.configure(scrollregion=scanvas.bbox("all")))
        scanvas.bind("<Configure>", lambda e: scanvas.itemconfigure(win_id, width=e.width))

        def on_wheel(event):
            if scanvas.winfo_viewable() and scanvas.yview() != (0.0, 1.0):
                scanvas.yview_scroll(-int(event.delta / 120) * 2, "units")
                return "break"

        for widget in (scanvas, body):
            widget.bind("<MouseWheel>", on_wheel)

        def section(title):
            box = tk.Frame(body, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER, padx=8, pady=5)
            box.pack(fill="x", pady=(0, 5))
            tk.Label(box, text=title, bg=C.FIELD, fg=C.TEXT, anchor="w",
                     font=("Microsoft YaHei UI", 9, "bold")).pack(fill="x", pady=(0, 3))
            return box

        def text_lbl(parent, text=None, variable=None, muted=False):
            return tk.Label(parent, text=text, textvariable=variable, bg=C.FIELD,
                            fg=C.MUTED if muted else C.TEXT, anchor="w", justify="left",
                            font=("Microsoft YaHei UI", 8 if muted else 9),
                            wraplength=round(290 * widgets.SCALE))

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
        Pill(r1, self.reset_overlay, "恢复默认位置", compact=True, background=C.FIELD).pack(
            side="left", padx=(6, 0))

        r2 = tk.Frame(hud_box, bg=C.FIELD)
        r2.pack(fill="x", pady=3)
        text_lbl(r2, variable=self.overlay_zoom_text).pack(side="left")
        for text, mult in (("−", 1 / 1.25), ("+", 1.25)):
            Pill(r2, lambda m=mult: self.zoom_overlay(m), text, compact=True,
                 background=C.FIELD).pack(side="left", padx=(4, 0))
        text_lbl(r2, variable=self.overlay_opacity).pack(side="left", padx=(10, 0))
        for text, delta in (("−", -.05), ("+", .05)):
            Pill(r2, lambda d=delta: self.change_overlay_opacity(d), text, compact=True,
                 background=C.FIELD).pack(side="left", padx=(4, 0))

        self.overlay_exclude_button = Pill(hud_box, self.toggle_overlay_exclusion, "○ 对截屏隐身",
                                           compact=True, background=C.FIELD)
        self.overlay_exclude_button.pack(anchor="w", pady=(3, 2))
        self.hotkey_footer_button = Pill(hud_box, self.toggle_hotkey_footer, "○ 小窗显示快捷键提示",
                                         compact=True, background=C.FIELD)
        self.hotkey_footer_button.pack(anchor="w", pady=2)
        self.topmost_button = Pill(hud_box, self.toggle_topmost, "● 展开时窗口置顶",
                                   compact=True, background=C.FIELD)
        self.topmost_button.pack(anchor="w", pady=(2, 0))

        sweep_box = section("扫图显示")
        self.keep_swept_pins_btn = Pill(sweep_box, self.toggle_keep_swept_pins,
                                        "● 保留已扫过区域奇波标记", compact=True, background=C.FIELD)
        self.keep_swept_pins_btn.pack(anchor="w")

        key_box = section("快捷键")
        text_lbl(key_box, "点按钮后按下新组合（须含 Ctrl 或 Alt），Esc 取消，Delete 清空", muted=True).pack(
            anchor="w", pady=(0, 4))
        for key, label, _required in HOTKEY_SPECS:
            k_row = tk.Frame(key_box, bg=C.FIELD)
            k_row.pack(fill="x", pady=2)
            text_lbl(k_row, label).pack(side="left")
            self.add_hotkey_button(k_row, key, background=C.FIELD).pack(side="right")
        text_lbl(key_box, variable=self.overlay_key_notice, muted=True).pack(anchor="w")

        self.sync_overlay_controls()

    def sync_overlay_controls(self):
        cfg = self.overlay.settings
        self.overlay_edit.update_label("锁定小窗" if self.overlay.editing else "调整小窗位置")
        self.overlay_exclude_button.update_label(
            ("● " if cfg["exclude_capture"] else "○ ") + "对截屏隐身", cfg["exclude_capture"])
        footer = cfg["hotkey_footer"]
        self.hotkey_footer_button.update_label(
            ("● " if footer else "○ ") + "小窗显示快捷键提示", footer)
        topmost = cfg.get("expanded_topmost", True)
        self.topmost_button.update_label(
            ("● " if topmost else "○ ") + "展开时窗口置顶", topmost)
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
        self.overlay.settings.update({key: defaults[key] for key in ("x", "y", "w", "h", "desktop_x", "desktop_y")})
        self.overlay.drag = None
        if self.mode == "compact":
            self.overlay.rect = None
            self.overlay.sync_compact_geometry(perf_counter(), self.overlay_snapshot)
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

    def hotkey_control(self, key="hotkey"):
        controls = self.__dict__.setdefault("hotkey_controls", {})
        if key not in controls:
            bindings = {
                "hotkey": self.hotkey,
                "auto_switch_hotkey": getattr(self, "switch_hotkey", None),
                "auto_sprint_hotkey": getattr(self, "sprint_hotkey", None),
            }
            controls[key] = [], self.overlay_key_notice, bindings.get(key)
        return controls[key]

    def add_hotkey_button(self, parent, key="hotkey", background=None):
        tag = "HotkeyCapture"
        if not getattr(self, "hotkey_tag_bound", False):
            self.root.bind_class(tag, "<KeyPress>", self.capture_hotkey_event)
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

    def begin_hotkey_capture(self, key, button=None):
        self.cancel_hotkey_capture()
        self.hotkey_capture = key
        buttons, notice, _ = self.hotkey_control(key)
        notice.set("请按下新的快捷键…")
        self.hotkey_capture_button = button or buttons[0]
        self.hotkey_capture_button.focus_set()

    def cancel_hotkey_capture(self, key=None):
        active = self.hotkey_capture
        if active and (key is None or active == key):
            self.hotkey_capture = None
            self.hotkey_capture_button = None
            self.hotkey_control(active)[1].set("")

    def capture_hotkey_event(self, event):
        if self.hotkey_capture is None:
            return
        if event.keysym == "Escape":
            self.cancel_hotkey_capture()
        elif event.keysym in ("BackSpace", "Delete"):
            self.apply_hotkey_combo(self.hotkey_capture, "")
        elif event.keysym not in ("Control_L", "Control_R", "Alt_L", "Alt_R", "Shift_L", "Shift_R"):
            self.apply_hotkey_combo(self.hotkey_capture, event_hotkey(event.keycode, event.state))
        return "break"

    def apply_hotkey_combo(self, key, combo):
        cfg = self.overlay.settings
        buttons, notice, binding = self.hotkey_control(key)
        if combo == "":
            self.hotkey_capture = None
            self.hotkey_capture_button = None
            if key == "hotkey":
                notice.set("展开/小窗快捷键不可清空")
                return
            if binding is not None:
                binding.stop()
            label = "未设置"
        elif combo is None:
            notice.set("请使用 Ctrl 或 Alt 搭配字母、数字或 F1–F12")
            return
        else:
            self.hotkey_capture = None
            self.hotkey_capture_button = None
            conflict = any(other != key and cfg.get(other) == combo for other, _, _ in HOTKEY_SPECS)
            if conflict or (binding is not None and not binding.start(combo)):
                notice.set("快捷键被占用")
                return
            label = combo
        cfg[key] = combo
        for button in buttons:
            button.update_label(label)
        notice.set("")
        hint = getattr(self, "sweep_switch_hint", None)
        if hint is not None:
            hint.set(self._sweep_hint_text())
        self.overlay_changed()

    def poll_overlay(self, now):
        for key, binding in (
            ("hotkey", self.hotkey),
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
                elif key == "hotkey":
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
                elif key == "auto_switch_hotkey":
                    self.toggle_auto_switch()
                    if not self.sweep.auto_switch or self.is_admin:
                        self.status.set("已开启自动切人" if self.sweep.auto_switch else "已暂停自动切人")
                elif key == "auto_sprint_hotkey":
                    self.toggle_auto_sprint()
                    if not self.sweep.auto_sprint or self.is_admin:
                        self.status.set("已开启自动冲刺" if self.sweep.auto_sprint else "已暂停自动冲刺")

        if self.overlay.minimized and self.overlay.hwnd and not iconic(self.overlay.hwnd):
            self.overlay.minimized = False
            self.overlay.apply_window_mode(self.mode, self.overlay.editing)

        self.overlay.poll_handle_actions()

        if self.mode == "compact" and not self.overlay.minimized:
            self.overlay.sync_compact_geometry(now, self.overlay_snapshot)
            handle_w = (self.overlay.handle.rect[2] if self.overlay.handle.rect
                        else round(HANDLE_WIDTH * widgets.SCALE))
            chrome_key = (self.region, self.fix is None, self.overlay.editing, self.overlay.overlap,
                          self.sweep.enabled, C.name, self.overlay.settings["hotkey"],
                          self.overlay.shortcut_reminder(now), handle_w,
                          self.has_admin_auto_warning())
            if chrome_key != self.hud_chrome_key:
                self.request_draw()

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
        notice = " · ".join(notices)
        if notice != self.overlay_notice.get():
            self.overlay_notice.set(notice)
            if notice and self.mode == "expanded":
                self.overlay_banner.pack(side="bottom", fill="x", before=self.body)
            else:
                self.overlay_banner.pack_forget()
