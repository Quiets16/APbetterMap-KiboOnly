"""手机局域网同步面板与状态推送管理。"""
from concurrent.futures import Future
import logging
from queue import Empty
from time import time
import tkinter as tk
from tkinter import ttk
from urllib.parse import urlsplit

from PIL import ImageTk

from .mapdata import REGIONS
from .render import METERS_PER_PIXEL, phone_icon
from .routes import serialize_active_routes
from .sweep import SWEEP_RADIUS_METERS
from .theme import C
from . import widgets
from .widgets import Pill


class LanPanelMixin:
    """手机局域网同步浮层、二维码渲染、状态发布与远程控制轮询。"""

    def build_lan_panel(self):
        panel = self.lan_panel = tk.Frame(self.root, bg=C.FIELD, highlightthickness=1,
                                          highlightbackground=C.BORDER_STRONG, padx=12, pady=10)
        head = tk.Frame(panel, bg=C.FIELD)
        head.pack(fill="x", pady=(0, 6))
        tk.Label(head, text="手机局域网同步", bg=C.FIELD, fg=C.TEXT,
                 font=("Microsoft YaHei UI", 10, "bold")).pack(side="left")
        Pill(head, self.hide_lan_panel, "×", compact=True, background=C.FIELD, subtle=True).pack(side="right")

        action_row = tk.Frame(panel, bg=C.FIELD)
        action_row.pack(fill="x", pady=(0, 2))
        self.lan_toggle_button = Pill(action_row, self.toggle_lan, "开启手机同步",
                                      kind="primary", compact=True, background=C.FIELD)
        self.lan_toggle_button.pack(side="left")
        self.lan_status = tk.StringVar()
        tk.Label(action_row, textvariable=self.lan_status, bg=C.FIELD, fg=C.MUTED,
                 font=("Microsoft YaHei UI", 8)).pack(side="left", padx=(6, 0))
        self.lan_links = tk.Frame(panel, bg=C.FIELD)
        self.lan_links.pack(fill="x", pady=(4, 0))
        tk.Label(panel, text="同一 Wi-Fi 手机扫码查看进度并控制扫图", bg=C.FIELD, fg=C.MUTED,
                 font=("Microsoft YaHei UI", 8), anchor="w", justify="left").pack(anchor="w", pady=(4, 0))

    def toggle_lan_panel(self):
        if self.lan_panel.winfo_manager():
            self.hide_lan_panel()
        else:
            self.show_lan_panel()

    def show_lan_panel(self):
        if self.mode != "expanded":
            return
        self.root.update_idletasks()
        panel_w = max(270, self.lan_panel.winfo_reqwidth())
        bx = self.lan_button.winfo_rootx() - self.root.winfo_rootx()
        by = self.lan_button.winfo_rooty() - self.root.winfo_rooty() + self.lan_button.winfo_height() + 4
        max_x = max(8, self.root.winfo_width() - panel_w - 8)
        self.lan_panel.place(x=max(8, min(bx, max_x)), y=by, width=panel_w)
        self.lan_panel.lift()

    def hide_lan_panel(self):
        panel = getattr(self, "lan_panel", None)
        if panel is not None and panel.winfo_manager():
            panel.place_forget()

    def update_lan_button(self, clients=0, refresh_icon=False):
        if not hasattr(self, "lan_button"):
            return
        self.lan_clients = clients
        if self.lan_start is not None:
            label, on = "…", False
        elif self.lan is not None:
            label, on = (f"{clients}" if clients > 0 else ""), True
        else:
            label, on = "", False
        color = C.ON_TEXT if on else C.TEXT
        if refresh_icon or on != self.lan_button.on or (label, on) != (self.lan_button.label, self.lan_button.on):
            self.lan_photo = ImageTk.PhotoImage(
                phone_icon(round(18 * widgets.SCALE), color), master=self.root
            )
            self.lan_button.icon_image = self.lan_photo
            self.lan_button.update_label(label, on)

    def lan_settings(self):
        value = self.store.data.get("lan")
        return value if isinstance(value, dict) else {}

    def toggle_lan(self):
        if self.lan_start is not None:
            return
        if self.lan:
            self.stop_lan()
        else:
            self.start_lan()

    def stop_lan(self):
        self.lan.stop(wait=False)
        self.drain_lan_actions(128)
        self.lan_stopping, self.lan = self.lan, None
        self.lan_qr_url = None
        self._lan_qr_row = None
        self._lan_qr_buttons = {}
        self._lan_auto_restarts = 0
        self.lan_status.set("")
        for child in self.lan_links.winfo_children():
            child.destroy()
        self.lan_toggle_button.kind = "primary"
        self.lan_toggle_button.update_label("开启手机同步")
        self.update_lan_button()
        self.store.data["lan"]["enabled"] = False
        self.schedule_save()

    def start_lan(self):
        port = self.lan_settings().get("port", 8765)
        if type(port) is not int or not 1 <= port <= 65535:
            port = 8765
        future = self.lan_start = Future()
        stopping, self.lan_stopping = self.lan_stopping, None
        self.lan_toggle_button.update_label("正在开启")
        self.update_lan_button()

        def start():
            server = None
            try:
                if stopping:
                    stopping.stop()
                server = self.lan_factory(lambda: self.maps)
                server.start(port)
                urls = server.urls()
            except Exception as error:
                if server:
                    server.stop(wait=False)
                future.set_exception(error)
            else:
                future.set_result((server, urls))

        self._start_thread(target=start, name="开启手机同步")

    def copy_lan_url(self, url):
        self.root.clipboard_clear()
        self.root.clipboard_append(url)
        self.lan_status.set("已复制链接")

    def show_lan_links(self, urls):
        for child in self.lan_links.winfo_children():
            child.destroy()
        self._lan_qr_row = None
        self._lan_qr_buttons = {}
        urls = tuple(urls)
        active = self.lan_qr_url if getattr(self, "lan_qr_url", None) in urls else (urls[0] if urls else None)
        self.lan_qr_url = active
        multi = len(urls) > 1
        for url in urls:
            row = tk.Frame(self.lan_links, bg=C.FIELD)
            row.pack(fill="x", pady=2)
            variable = tk.StringVar(value=url)
            entry = ttk.Entry(row, textvariable=variable, state="readonly")
            entry.variable = variable
            entry.pack(side="left", fill="x", expand=True)
            if multi:
                entry.bind("<Button-1>", lambda _e, link=url: self.select_lan_qr(link), add="+")
                qr_btn = Pill(row, lambda link=url: self.select_lan_qr(link), "二维码",
                              compact=True, background=C.FIELD)
                qr_btn.update_label("二维码", url == active)
                qr_btn.pack(side="left", padx=(4, 0))
                self._lan_qr_buttons[url] = qr_btn
            Pill(row, lambda link=url: self.copy_lan_url(link), "复制",
                 compact=True, background=C.FIELD).pack(side="left", padx=(4, 0))
        if not urls and self.lan:
            tk.Label(self.lan_links, text="未找到局域网地址", bg=C.FIELD, fg=C.MUTED,
                     font=("Microsoft YaHei UI", 8)).pack(anchor="w")
        if active:
            self.draw_qr(active, multi=multi)
        if self.lan_panel.winfo_manager():
            self.show_lan_panel()

    def select_lan_qr(self, url):
        if url == getattr(self, "lan_qr_url", None):
            return
        self.lan_qr_url = url
        for link, btn in getattr(self, "_lan_qr_buttons", {}).items():
            btn.update_label("二维码", link == url)
        self.draw_qr(url, multi=len(getattr(self, "_lan_qr_buttons", {})) > 1)
        if self.lan_panel.winfo_manager():
            self.show_lan_panel()

    def draw_qr(self, url, *, multi=False):
        """把链接画成二维码（白底黑块，无论深浅主题都便于扫码）。"""
        from .qr import cached_matrix
        try:
            matrix = cached_matrix(url)
        except ValueError:
            return
        old = getattr(self, "_lan_qr_row", None)
        if old is not None and old.winfo_exists():
            old.destroy()
        cell, quiet = 3, 3
        size = (len(matrix) + quiet * 2) * cell
        row = self._lan_qr_row = tk.Frame(self.lan_links, bg=C.FIELD)
        row.pack(fill="x", pady=(4, 0))
        canvas = tk.Canvas(row, width=size, height=size, bg="white", highlightthickness=0)
        canvas.pack(side="left")
        for r, line in enumerate(matrix):
            for c, dark in enumerate(line):
                if dark:
                    x, y = (c + quiet) * cell, (r + quiet) * cell
                    canvas.create_rectangle(x, y, x + cell, y + cell, fill="#000000", width=0)
        host = urlsplit(url).hostname or ""
        caption = (f"当前：{host}\n手机扫一扫打开\n连不上可点其他「二维码」"
                   if multi and host else "手机相机或微信\n扫一扫打开")
        tk.Label(row, text=caption, bg=C.FIELD, fg=C.MUTED,
                 font=("Microsoft YaHei UI", 8), justify="left").pack(side="left", padx=8)

    def poll_lan(self, now):
        if self.lan_start is not None and self.lan_start.done():
            future, self.lan_start = self.lan_start, None
            try:
                self.lan, self.lan_urls = future.result()
            except Exception:
                logging.exception("开启手机同步失败")
                self.lan_toggle_button.kind = "primary"
                self.lan_toggle_button.update_label("开启手机同步")
                self.update_lan_button()
                self.lan_status.set("启动失败")
            else:
                self._lan_auto_restarts = 0
                self.lan_toggle_button.kind = "normal"
                self.lan_toggle_button.update_label("关闭手机同步", True)
                self.update_lan_button()
                self.store.data["lan"] = {"enabled": True, "port": self.lan.port}
                self.schedule_save()
                self.lan_dirty = True
                self.lan_sweep_dirty = True
                self.lan_state = None
                self.lan_published = 0
                self.lan_status.set("已开启")
                self.show_lan_links(self.lan_urls)
        if self.lan is None:
            return
        if getattr(self.lan, "failed", False):
            logging.warning("手机同步监听中断，准备恢复")
            self.lan_stopping, self.lan = self.lan, None
            restarts = getattr(self, "_lan_auto_restarts", 0)
            if restarts < 3:
                self._lan_auto_restarts = restarts + 1
                self.lan_status.set("监听中断，正在重连…")
                self.start_lan()
            else:
                self.lan_toggle_button.kind = "primary"
                self.lan_toggle_button.update_label("开启手机同步")
                self.update_lan_button()
                self.lan_status.set("监听已中断，请重新开启")
            return

        self.drain_lan_actions(32)
        if self.lan_dirty:
            for region in REGIONS:
                index = self.pois.get(region)
                self.lan.publish_pois(region, index.points if index else ())
            self.lan_dirty = False
        if self.lan_sweep_dirty:
            for region in REGIONS:
                st = self.get_sweep_stats(region)
                self.lan.publish_sweep(region, {
                    "enabled": self.sweep.enabled,
                    "visible": self.sweep.visible,
                    "highlight_mask": self.sweep.highlight_mask,
                    "keep_swept_pins": self.sweep.keep_swept_pins,
                    "auto_switch": self.sweep.auto_switch,
                    "switch_interval": self.sweep.switch_interval,
                    "auto_sprint": self.sweep.auto_sprint,
                    "radius_m": SWEEP_RADIUS_METERS,
                    "day": self.sweep.day,
                    "strokes": self.sweep.strokes.get(region, []),
                    "stats": {"kibo": list(st["kibo"]), "boss": list(st["boss"]), "egg": list(st["egg"])},
                    "catches": [c for c in self.sweep.catches if c.get("region") == region],
                    "catch_summary": self.sweep.catch_summary(),
                    "special_spots": [s for s in self.sweep.special_spots if s.get("region") == region],
                    "routes": serialize_active_routes(region, self.route_state()),
                })
            self.lan_sweep_dirty = False
        if now - self.lan_published >= .2:
            fix = self.fix
            last = getattr(self, "last_located_fix", None)
            same_last = last is not None and last[0] == self.region
            mstate = getattr(self, "mount_state", None)
            state = dict(region=self.region, region_name=REGIONS[self.region],
                         x=float(fix.x) if fix else None, y=float(fix.y) if fix else None,
                         last_x=float(last[1]) if same_last else None,
                         last_y=float(last[2]) if same_last else None,
                         heading=float(self.heading) if self.heading is not None else None,
                         score=float(fix.score) if fix else None, state=self.chip.text,
                         fix=fix is not None, trail=[(float(x), float(y)) for x, y in self.trail],
                         m_per_px=METERS_PER_PIXEL[self.region], map_ready=self.region in self.maps,
                         sweep_enabled=bool(self.sweep.enabled),
                         mounted=bool(self.sweep.enabled and mstate and mstate.mounted),
                         dash_ready=bool(self.sweep.enabled and mstate and mstate.dash_ready),
                         tiles=self.lan.tile_revision, icons=self.lan.icon_revision)
            if state != self.lan_state:
                self.lan_state = state
                self.lan.publish_state({**state, "t": time()})
            self.lan_published = now
        with self.lan.lock:
            clients = self.lan.clients
        self.update_lan_button(clients)
        suffix = f"已连接 {clients}" if clients else ("已开启" if self.lan else "")
        if suffix and self.lan_status.get() != "已复制链接" and suffix != self.lan_status.get():
            self.lan_status.set(suffix)

    def drain_lan_actions(self, limit):
        for _ in range(limit):
            try:
                region, action = self.lan.next_sweep_action()
            except Empty:
                break
            if action == "toggle":
                self.toggle_sweep()
            elif action == "visibility":
                self.toggle_sweep_visibility()
            elif action == "clear":
                self.clear_sweep_region(region)
            elif action == "auto_switch":
                self.toggle_auto_switch()
            elif action == "auto_sprint":
                self.toggle_auto_sprint()
