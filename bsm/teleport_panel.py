"""地图传送点单击浮卡、自动传送后台调度与状态条控制。"""
import logging
from queue import Empty, SimpleQueue
from threading import Event
import tkinter as tk

from .auto_teleport import AutoTeleportRunner, TeleportResult
from .mapdata import REGIONS
from .poi import point_map_action
from .render import screen_point
from .theme import C
from .widgets import Pill


class TeleportMixin:
    """为 MapWindow 提供点击传送点弹出浮卡、双击直传与后台状态条管理。"""

    def _init_teleport_state(self):
        self.teleport_popover = None
        self.teleport_banner = None
        self._tp_popover_target = None
        self._teleport_active = False
        self._teleport_cancel = None
        self._teleport_events = SimpleQueue()
        self._suppress_next_release = False
        self._teleport_restore_topmost = False
        self._teleport_launch_timer = None

    def is_teleporting(self):
        return bool(getattr(self, "_teleport_active", False))

    def _ensure_teleport_popover(self):
        if self.teleport_popover is not None and self.teleport_popover.winfo_exists():
            return self.teleport_popover
        card = self.teleport_popover = tk.Frame(
            self.canvas, bg=C.PANEL, highlightthickness=1, highlightbackground=C.BORDER_STRONG,
            padx=10, pady=8,
        )
        head = tk.Frame(card, bg=C.PANEL)
        head.pack(fill="x")
        self._tp_title_var = tk.StringVar()
        tk.Label(
            head, textvariable=self._tp_title_var, bg=C.PANEL, fg=C.TEXT,
            anchor="w", font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side="left", padx=(0, 12))
        close_lbl = tk.Label(
            head, text="×", bg=C.PANEL, fg=C.MUTED,
            font=("Microsoft YaHei UI", 11), cursor="hand2", padx=2,
        )
        close_lbl.pack(side="right")
        close_lbl.bind("<Button-1>", lambda _: self.hide_teleport_popover())

        self._tp_meta_var = tk.StringVar()
        self._tp_meta_lbl = tk.Label(
            card, textvariable=self._tp_meta_var, bg=C.PANEL, fg=C.MUTED,
            anchor="w", justify="left", font=("Microsoft YaHei UI", 8), wraplength=220,
        )
        self._tp_meta_lbl.pack(fill="x", pady=(3, 6))

        btn_row = tk.Frame(card, bg=C.PANEL)
        btn_row.pack(fill="x")
        self.teleport_go_btn = Pill(
            btn_row, self._trigger_popover_teleport, "自动传送",
            kind="primary", compact=True, background=C.PANEL,
        )
        self.teleport_go_btn.pack(side="left")
        self.teleport_admin_btn = Pill(
            btn_row, self.restart_as_admin, "管理员重启",
            compact=True, background=C.PANEL,
        )
        return card

    def show_teleport_popover(self, point):
        action = point_map_action(point)
        if self.mode != "expanded" or action is None:
            self.hide_teleport_popover()
            return
        card = self._ensure_teleport_popover()
        self._tp_popover_target = (self.region, point)
        self._tp_title_var.set(point.name)
        is_track = (action == "track")
        verb = "自动追踪" if is_track else "自动传送"
        self.teleport_go_btn.update_label(verb)

        reg_name = REGIONS.get(self.region, self.region)
        game_hwnd = self.overlay_snapshot[0]
        self.check_admin_mismatch()
        need_admin = bool(game_hwnd and not self.is_admin and self.elevated_mismatch)
        cancel_hint = "执行中按 Esc / 右键 / 移鼠可随时中止"
        if not game_hwnd:
            meta = f"{reg_name} · 未检测到游戏窗口\n{cancel_hint}"
            meta_fg = C.MUTED
        elif need_admin:
            meta = f"{reg_name} · 游戏为管理员运行，需提权后才可自动点击\n{cancel_hint}"
            meta_fg = C.DANGER_TEXT
        elif self.is_teleporting():
            meta = f"{reg_name} · 正在执行自动操作中…\n{cancel_hint}"
            meta_fg = C.ACCENT_TEXT
        else:
            meta = f"{reg_name} · 点击按钮或双击图标{verb}\n{cancel_hint}"
            meta_fg = C.MUTED
        self._tp_meta_var.set(meta)
        self._tp_meta_lbl.configure(fg=meta_fg)

        if need_admin and not self.teleport_admin_btn.winfo_manager():
            self.teleport_admin_btn.pack(side="left", padx=(6, 0))
        elif not need_admin and self.teleport_admin_btn.winfo_manager():
            self.teleport_admin_btn.pack_forget()

        card.update_idletasks()
        cw = max(1, self.canvas.winfo_width())
        ch = max(1, self.canvas.winfo_height())
        pw = max(180, card.winfo_reqwidth())
        ph = max(84, card.winfo_reqheight())
        sx, sy = screen_point(point.x, point.y, self.view_center(), self.view_zoom(), cw, ch)
        px = int(round(sx - pw * 0.5))
        py = int(round(sy - ph - 20))
        if py < 8:
            py = int(round(sy + 20))
        px = max(8, min(max(8, cw - pw - 8), px))
        py = max(8, min(max(8, ch - ph - 8), py))
        card.place(in_=self.canvas, x=px, y=py, anchor="nw")
        card.lift()

    def hide_teleport_popover(self):
        self._tp_popover_target = None
        card = getattr(self, "teleport_popover", None)
        if card is not None and card.winfo_exists():
            card.place_forget()

    def _trigger_popover_teleport(self):
        target = getattr(self, "_tp_popover_target", None)
        self.hide_teleport_popover()
        if target is None:
            return
        region, point = target
        self.start_auto_teleport(region, point)

    def _ensure_teleport_banner(self):
        if self.teleport_banner is not None and self.teleport_banner.winfo_exists():
            return self.teleport_banner
        bar = self.teleport_banner = tk.Frame(
            self.canvas, bg=C.PANEL, highlightthickness=1, highlightbackground=C.ACCENT,
            padx=10, pady=5,
        )
        self._tp_banner_var = tk.StringVar()
        tk.Label(
            bar, textvariable=self._tp_banner_var, bg=C.PANEL, fg=C.TEXT,
            font=("Microsoft YaHei UI", 9),
        ).pack(side="left", padx=(0, 8))
        Pill(
            bar, self.cancel_auto_teleport, "取消 (Esc)",
            kind="danger", compact=True, background=C.PANEL,
        ).pack(side="right")
        return bar

    def _show_teleport_banner(self, text):
        bar = self._ensure_teleport_banner()
        self._tp_banner_var.set(text)
        if self.mode == "expanded":
            bar.place(in_=self.canvas, relx=0.5, y=10, anchor="n")
            bar.lift()

    def _hide_teleport_banner(self):
        bar = getattr(self, "teleport_banner", None)
        if bar is not None and bar.winfo_exists():
            bar.place_forget()

    def _current_minimap_roi_rel(self):
        snap = getattr(self, "overlay_snapshot", (None, None, None))
        if len(snap) >= 3 and snap[1] and snap[2]:
            cl, ct, _cw, _ch = snap[1]
            rl, rt, rw, rh = snap[2]
            return (rl - cl, rt - ct, rw, rh)
        return None

    def _build_teleport_runner(self, region, point, game_hwnd, cancel_event, *, action="teleport"):
        return AutoTeleportRunner(
            maps=self.maps,
            game_hwnd=game_hwnd,
            target_region=region,
            point=point,
            action=action,
            cancel_event=cancel_event,
            minimap_roi_rel=self._current_minimap_roi_rel(),
            on_progress=None,
        )

    def _restore_teleport_window_topmost(self):
        if getattr(self, "_teleport_restore_topmost", False):
            self._teleport_restore_topmost = False
            if self.mode == "expanded":
                want_top = bool(self.overlay.settings.get("expanded_topmost", True))
                try:
                    self.root.wm_attributes("-topmost", want_top)
                except tk.TclError:
                    pass
                self.overlay.apply_window_mode("expanded", editing=False)

    def start_auto_teleport(self, region, point):
        action = point_map_action(point)
        if action is None or region not in REGIONS:
            return False
        verb = "自动追踪" if action == "track" else "自动传送"
        if self.is_teleporting():
            return False
        game_hwnd = self.overlay_snapshot[0]
        if not game_hwnd:
            self.status.set(f"未找到游戏窗口，无法{verb}")
            return False
        if getattr(self, "star_bond_active", False):
            self.status.set(f"当前处于星结界面，已阻止{verb}")
            return False
        self.check_admin_mismatch()
        if not self.is_admin and self.elevated_mismatch:
            self.status.set(f"游戏以管理员权限运行，请点击「一键重启」提权后再{verb}")
            return False
        if region not in self.maps:
            self.status.set("目标区域底图尚未加载完成，请稍后再试")
            return False

        self.hide_teleport_popover()
        self._hide_teleport_banner()
        cancel = Event()
        self._teleport_cancel = cancel
        self._teleport_active = True
        self._teleport_restore_topmost = False
        self.autoswitch.pause_for(2.0)
        self.autosprint.pause_for(2.0)

        # 传送/追踪执行期间默认将本软件置于后台让出画面（不提前收起小窗、不弹过程提示条）
        delay_ms = 0
        if self.mode == "expanded":
            if self.overlay.settings.get("expanded_topmost", True):
                self._teleport_restore_topmost = True
                try:
                    self.root.wm_attributes("-topmost", False)
                except tk.TclError:
                    pass
            try:
                self.root.lower()
            except tk.TclError:
                pass
            self.root.update_idletasks()
            delay_ms = 120

        try:
            runner = self._build_teleport_runner(region, point, game_hwnd, cancel, action=action)
        except TypeError:
            runner = self._build_teleport_runner(region, point, game_hwnd, cancel)

        def _worker():
            try:
                result = runner.run()
            except Exception as error:  # noqa: BLE001
                logging.exception("自动传送线程异常")
                result = TeleportResult(False, "failed", f"{verb}异常：{error}")
            self._teleport_events.put(("done", result))

        def _launch():
            self._teleport_launch_timer = None
            if not self.is_teleporting() or cancel.is_set():
                return
            self._start_thread(_worker, "自动传送")

        if delay_ms > 0:
            self._teleport_launch_timer = self.root.after(delay_ms, _launch)
        else:
            _launch()
        return True

    def cancel_auto_teleport(self, reason="已取消自动传送"):
        timer = getattr(self, "_teleport_launch_timer", None)
        if timer is not None:
            try:
                self.root.after_cancel(timer)
            except tk.TclError:
                pass
            self._teleport_launch_timer = None
        cancel = getattr(self, "_teleport_cancel", None)
        if cancel is not None and not cancel.is_set():
            cancel.set()
            self.status.set(reason)
        if timer is not None and self.is_teleporting():
            self._teleport_active = False
            self._teleport_cancel = None
            self._hide_teleport_banner()
            self._restore_teleport_window_topmost()

    def poll_teleport_events(self):
        queue = getattr(self, "_teleport_events", None)
        if queue is None:
            return
        while True:
            try:
                kind, payload = queue.get_nowait()
            except Empty:
                break
            if kind == "done":
                self._teleport_active = False
                self._teleport_cancel = None
                self._hide_teleport_banner()
                succeeded = bool(getattr(payload, "ok", False))
                if (succeeded
                        and self.mode == "expanded"
                        and self.overlay.settings.get("teleport_auto_compact", True)):
                    self._teleport_restore_topmost = False
                    self.enter_compact(editing=False)
                else:
                    self._restore_teleport_window_topmost()
                msg = getattr(payload, "message", "") if payload is not None else ""
                if msg:
                    self.status.set(msg)
