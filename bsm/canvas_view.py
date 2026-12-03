"""地图画布视口绘制、原生比例尺、点位/轨迹渲染与鼠标拖拽缩放。"""
import math
from time import perf_counter

from PIL import ImageTk

from .locator import FOG_STATE
from .mapdata import REGIONS, SIZE
from .overlay import HANDLE_WIDTH, WARNING
from .render import player_marker, scale_metrics, screen_point, viewport_image
from .routes import active_segments
from .theme import C
from . import widgets
from .widgets import rounded_coords

TRAIL_COLORS = ("#5B4A35", "#7D6440", "#A2814B", "#C9A15A", "#EBC57A")


class CanvasViewMixin:
    """主地图画布视口、缩放/拖拽/悬停交互、比例尺、HUD 覆层与点位轨迹渲染。"""

    def view_zoom(self):
        if self.mode == "compact":
            return self.overlay.settings["zoom"]
        if self.preview_zoom is not None:
            return self.preview_zoom
        if self.fix is None:
            return max(1, min(self.canvas.winfo_width(), self.canvas.winfo_height())) / SIZE
        return self.zoom

    def view_center(self):
        if self.mode == "compact":
            if self.fix is not None:
                return self.fix.x, self.fix.y
            if self.last_located_fix is not None and self.last_located_fix[0] == self.region:
                return self.last_located_fix[1], self.last_located_fix[2]
        return self.center

    @staticmethod
    def clamped(x, y):
        return min(SIZE, max(0, x)), min(SIZE, max(0, y))

    def wheel(self, event):
        if self.mode != "expanded":
            return
        self.adjust_zoom(event.delta / 120, (event.x, event.y))

    def adjust_zoom(self, steps, anchor=None):
        old = self.view_zoom()
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        minimum = min(.08, width / SIZE, height / SIZE)
        zoom = min(5, max(minimum, old * 1.16 ** steps))
        if self.fix is None:
            self.preview_zoom = zoom
        else:
            self.zoom = zoom
        self.follow = False
        self.update_follow()
        ax, ay = anchor if anchor is not None else (width / 2, height / 2)
        x, y = ax - width / 2, ay - height / 2
        scale = 1 / old - 1 / zoom
        self.center = self.clamped(self.center[0] + x * scale, self.center[1] + y * scale)
        self.hide_tooltip()
        self.request_draw()

    def press(self, event):
        if self.mode != "expanded":
            return
        self.hide_lan_panel()
        self.canvas.focus_set()
        self.hide_tooltip()
        self.drag_origin = (event.x, event.y, *self.center, self.view_zoom())
        self.dragged = False

    def drag(self, event):
        if self.mode != "expanded" or self.drag_origin is None:
            return
        x, y, start_x, start_y, zoom = self.drag_origin
        if not self.dragged and math.hypot(event.x - x, event.y - y) < 4:
            return
        self.dragged = True
        self.follow = False
        self.update_follow()
        self.center = self.clamped(start_x - (event.x - x) / zoom, start_y - (event.y - y) / zoom)
        self.hide_tooltip()
        self.request_draw()

    def release(self, event):
        if self.mode != "expanded":
            self.drag_origin = None
            return
        if self.drag_origin is not None and not self.dragged:
            point = self.hit(event)
            if point:
                self.ensure_sidebar()
            self.select_point(point)
        self.drag_origin = None

    def hit(self, event):
        if self.mode != "expanded":
            return None
        items = self.canvas.find_overlapping(event.x, event.y, event.x, event.y)
        return next((self.pin_items[item] for item in reversed(items) if item in self.pin_items), None)

    def hit_special_spot(self, event):
        if self.mode != "expanded":
            return None
        items = self.canvas.find_overlapping(event.x, event.y, event.x, event.y)
        return next((self.special_spot_items[item] for item in reversed(items)
                     if item in self.special_spot_items), None)

    def right_click(self, event):
        if self.mode != "expanded":
            return
        spot = self.hit_special_spot(event)
        if spot is not None:
            self.hide_tooltip()
            self.remove_special_spot(spot["id"])

    def hover(self, event):
        if self.mode != "expanded":
            self.hide_tooltip()
            return
        spot = self.hit_special_spot(event)
        if spot is not None:
            mode_text = "方向推算 ~100m" if spot.get("estimated") else "小地图定位"
            stamp = spot.get("time", "")
            tip = f"特殊奇波{(' · ' + stamp) if stamp else ''}（{mode_text}）· 右键移除"
        else:
            point = self.hit(event)
            if not point:
                self.hide_tooltip()
                return
            tip = point.name
        c = self.canvas
        c.itemconfigure(self.tooltip, text=tip, state="normal")
        c.coords(self.tooltip, event.x + 14, event.y - 26)
        bounds = c.bbox(self.tooltip)
        c.move(self.tooltip, min(0, c.winfo_width() - bounds[2] - 6), max(0, 6 - bounds[1]))
        x1, y1, x2, y2 = c.bbox(self.tooltip)
        c.coords(self.tooltip_box, *rounded_coords(x1 - 7, y1 - 4, x2 + 7, y2 + 4, 7))
        c.itemconfigure(self.tooltip_box, state="normal")
        c.tag_raise(self.tooltip_box)
        c.tag_raise(self.tooltip)

    def hide_tooltip(self):
        self.canvas.itemconfigure(self.tooltip, state="hidden")
        self.canvas.itemconfigure(self.tooltip_box, state="hidden")

    def resize_canvas(self, _):
        self.request_draw()

    def request_draw(self):
        if getattr(self, "draw_deferred", False) and self.overlay.minimized:
            return
        if not self.draw_pending:
            self.draw_pending = True
            self.draw_timer = self.root.after_idle(self.draw)

    def draw_map(self, data, center, width, height, zoom):
        c = self.canvas
        if not data:
            c.itemconfigure(self.map_item, image="")
            self.map_cache = None
            return
        margin = 72
        mask = self.sweep.mask(self.region) if self.sweep.visible else None
        show_uncovered = self.sweep.visible and (self.sweep.enabled or mask is not None) and zoom < .25
        uncovered = tuple(self.get_sweep_stats()["uncovered"]) if show_uncovered else ()
        routes = active_segments(self.region, self.route_state())
        hl_route = self.selected_route_segment if self.mode == "expanded" else None
        key = (data, width, height, zoom, self.region,
               self.sweep.visible, self.sweep.version, C.name, show_uncovered,
               self.route_version, hl_route)
        cached = self.map_cache
        if cached and cached[0] == key:
            dx = (cached[1][0] - center[0]) * zoom
            dy = (cached[1][1] - center[1]) * zoom
            if max(abs(dx), abs(dy)) <= margin - 2:
                c.coords(self.map_item, cached[2] + round(dx), cached[3] + round(dy))
                return
        visible = viewport_image(data, center, zoom, width + margin * 2, height + margin * 2,
                                 sweep_mask=mask, theme_name=C.name, uncovered=uncovered,
                                 routes=routes, highlight_route_id=hl_route)
        if visible:
            image, x, y = visible
            self.map_photo = ImageTk.PhotoImage(image, master=self.root)
            c.itemconfigure(self.map_item, image=self.map_photo)
            c.coords(self.map_item, x - margin, y - margin)
            self.map_cache = key, center, x - margin, y - margin
        else:
            c.itemconfigure(self.map_item, image="")
            self.map_cache = None

    def _draw_scale(self, height, zoom):
        c = self.canvas
        if self.mode != "expanded":
            for item in (self.scale_bg, self.scale_text, self.scale_line):
                c.itemconfigure(item, state="hidden")
            return
        label, line = scale_metrics(self.region, zoom)
        key = (self.region, zoom, C.name, height)
        if self.scale_key != key:
            text_w = max(line, self.scale_font.measure(label))
            w = text_w + 20
            x1, y2 = 10, height - 9
            y1 = y2 - 35
            x2 = x1 + w
            c.coords(self.scale_bg, *rounded_coords(x1, y1, x2, y2, 11))
            c.itemconfigure(self.scale_bg, fill=C.FIELD, outline=C.BORDER, state="normal")
            c.coords(self.scale_text, x1 + 10, y1 + 4)
            c.itemconfigure(self.scale_text, text=label, fill=C.TEXT, state="normal")
            c.coords(self.scale_line, x1 + 10, y1 + 23, x1 + 10, y1 + 27,
                     x1 + 10 + line, y1 + 27, x1 + 10 + line, y1 + 23)
            c.itemconfigure(self.scale_line, fill=C.TEXT, state="normal")
            self.scale_key = key
        c.tag_raise("scale")

    def _draw_hud_chrome(self, width, height, now):
        c = self.canvas
        if self.mode != "compact":
            for item in (self.hud_border, self.hud_status_bg, self.hud_status,
                         self.hud_hint_bg, self.hud_hint, self.hud_keys_bg,
                         self.hud_keys, self.hud_grip):
                c.itemconfigure(item, state="hidden")
            self.hud_chrome_key = None
            return
        reminder = self.overlay.shortcut_reminder(now)
        admin_warn = self.has_admin_auto_warning()
        handle_w = (self.overlay.handle.rect[2] if self.overlay.handle.rect
                    else round(HANDLE_WIDTH * widgets.SCALE))
        loc_text = "已定位" if self.fix is not None else (
            FOG_STATE if getattr(self, "chip", None) is not None and self.chip.text == FOG_STATE else "定位丢失"
        )
        key = (width, height, self.region, loc_text, self.overlay.editing,
               self.overlay.overlap, self.sweep.enabled, C.name,
               self.overlay.settings["hotkey"], reminder, handle_w, admin_warn)
        if key == self.hud_chrome_key:
            for item in (self.hud_border, self.hud_status_bg, self.hud_status,
                         self.hud_hint_bg, self.hud_hint, self.hud_keys_bg,
                         self.hud_keys, self.hud_grip):
                c.tag_raise(item)
            return
        self.hud_chrome_key = key
        c.coords(self.hud_border, 1, 1, width - 1, height - 1)
        c.itemconfigure(self.hud_border, outline=C.ACCENT if self.overlay.editing else C.BORDER,
                        dash=(5, 4) if self.overlay.editing else (), state="normal")
        status_parts = [REGIONS.get(self.region, ""), loc_text]
        if self.sweep.enabled:
            status_parts.append("● 扫图中")
        status_text = " · ".join(filter(None, status_parts))
        c.coords(self.hud_status, 8, 6)
        c.itemconfigure(self.hud_status, text=status_text, fill=C.TEXT,
                        width=max(40, width - handle_w - 16), state="normal")
        hint = ""
        if self.overlay.editing:
            hint = f"拖动调整 · 滚轮调透明度 · 点右上角 ✓ 或按 {self.overlay.settings['hotkey']} 锁定"
        if self.overlay.overlap:
            hint = "\n".join(filter(None, (hint, WARNING)))
        if admin_warn:
            hint = "\n".join(filter(None, (hint, "⚠ 游戏为管理员运行，请用管理员权限重启以启用自动按键")))
        r_text, transient = reminder
        if r_text:
            self.hud_keys_font.configure(size=8)
            measured = self.hud_keys_font.measure(r_text)
            if measured > width - 16:
                pixels = self.hud_keys_font.metrics("ascent") + self.hud_keys_font.metrics("descent")
                size = max(8, int(pixels * (width - 16) / measured) - 2)
                self.hud_keys_font.configure(size=-size)
        c.coords(self.hud_keys, 8, height - 5)
        c.itemconfigure(self.hud_keys, text=r_text, width=max(1, width - 16),
                        fill=C.TEXT if transient else C.MUTED,
                        state="normal" if r_text else "hidden")
        footer_top = c.bbox(self.hud_keys)[1] - 4 if r_text else height
        c.coords(self.hud_hint, 8, min(height - 18, footer_top))
        c.itemconfigure(self.hud_hint, text=hint, width=max(1, width - 16),
                        fill=C.ACCENT_TEXT, state="normal" if hint else "hidden")
        c.coords(self.hud_grip, width - 18, height - 5, width - 5, height - 18,
                 width - 5, height - 5, width - 18, height - 5)
        c.itemconfigure(self.hud_grip, fill=C.ACCENT, state="normal" if self.overlay.editing else "hidden")
        for label, bg in ((self.hud_status, self.hud_status_bg),
                          (self.hud_hint, self.hud_hint_bg),
                          (self.hud_keys, self.hud_keys_bg)):
            if c.itemcget(label, "text"):
                x1, y1, x2, y2 = c.bbox(label)
                c.coords(bg, x1 - 3, y1 - 1, x2 + 3, y2 + 1)
                c.itemconfigure(bg, fill=C.PANEL, state="normal")
            else:
                c.itemconfigure(bg, state="hidden")
        for item in (self.hud_border, self.hud_status_bg, self.hud_status,
                     self.hud_hint_bg, self.hud_hint, self.hud_keys_bg,
                     self.hud_keys, self.hud_grip):
            c.tag_raise(item)

    def draw(self):
        self.draw_pending = False
        self.draw_deferred = self.overlay.minimized
        if self.draw_deferred:
            return
        c = self.canvas
        width, height = c.winfo_width(), c.winfo_height()
        if min(width, height) <= 1:
            return
        zoom = self.view_zoom()
        center = self.view_center()
        view = self.mode, self.region, center, zoom, width, height
        changed_view = view != self.marker_view
        sweep_draw_key = (
            self.sweep.visible, self.sweep.version, C.name,
            self.route_version, self.selected_route_segment if self.mode == "expanded" else None,
        )
        if changed_view or sweep_draw_key != self.sweep_draw_key:
            self.draw_map(self.maps.get(self.region), center, width, height, zoom)
            self.sweep_draw_key = sweep_draw_key

        def screen(x, y):
            return screen_point(x, y, center, zoom, width, height)

        if changed_view or self.dirty_layers:
            self.draw_pins(screen, center, width, height, zoom)
            self.marker_view = view
            self.dirty_layers = False
            self._draw_scale(height, zoom)
            if self.mode == "expanded":
                c.tag_raise(self.tooltip_box)
                c.tag_raise(self.tooltip)
            else:
                self.hide_tooltip()

        self.draw_trail(screen)
        self.draw_special_spots(screen)
        if self.fix and self.fix.region == self.region:
            x, y = screen(self.fix.x, self.fix.y)
            step = None if self.heading is None else round(self.heading / 5) % 72
            if step not in self.player_photos:
                self.player_photos[step] = ImageTk.PhotoImage(player_marker(step), master=self.root)
            c.itemconfigure(self.player, image=self.player_photos[step], state="normal")
            c.coords(self.player, x, y)
            c.tag_raise(self.player)
        else:
            c.itemconfigure(self.player, state="hidden")
        if self.mode == "expanded":
            c.tag_raise("scale")
            c.tag_raise(self.tooltip_box)
            c.tag_raise(self.tooltip)
        self._draw_hud_chrome(width, height, perf_counter())

    def draw_trail(self, screen):
        """轨迹分段画，越旧越暗，像渐隐。"""
        c = self.canvas
        points = [screen(*p) for p in self.trail]
        segments = max(0, len(points) - 1)
        while len(self.trail_items) < segments:
            item = c.create_line(0, 0, 0, 0, width=3, capstyle="round", joinstyle="round")
            c.tag_lower(item, self.ring)
            self.trail_items.append(item)
        for i, item in enumerate(self.trail_items):
            if i < segments:
                shade = TRAIL_COLORS[min(len(TRAIL_COLORS) - 1, (i + 1) * len(TRAIL_COLORS) // max(1, segments))]
                c.coords(item, *points[i], *points[i + 1])
                c.itemconfigure(item, fill=shade, state="normal")
            else:
                c.itemconfigure(item, state="hidden")

    def draw_special_spots(self, screen):
        """在地图上以传送点同等大图标常驻突出显示小地图发现的特殊奇波坐标。"""
        c = self.canvas
        entries = [entry for entry in self.sweep.special_spots
                   if entry.get("region") == self.region]
        existing = {spot["id"]: item for item, spot in self.special_spot_items.items()}
        self.special_spot_items = {}
        photo = self.special_kibo_image() if entries else None
        for entry in entries:
            sid = entry["id"]
            item = existing.pop(sid, None)
            x, y = screen(entry["x"], entry["y"])
            if item is None:
                item = c.create_image(x, y, image=photo, tags=("special_spot",))
            else:
                c.coords(item, x, y)
                if c.itemcget(item, "image") != str(photo):
                    c.itemconfigure(item, image=photo)
            c.tag_raise(item)
            self.special_spot_items[item] = entry
        for item in existing.values():
            c.delete(item)

    def visible_pins(self, region, center, zoom, width, height, selected=None):
        index = self.pois.get(region)
        if not index:
            return []
        mask = None if self.sweep.keep_swept_pins else self.sweep.mask(region)
        return index.visible(center, zoom, width, height, selected=selected, sweep_mask=mask)

    def draw_pins(self, screen, center, width, height, zoom):
        c = self.canvas
        selected = self.selected if self.mode == "expanded" else None
        points = self.visible_pins(self.region, center, zoom, width, height, selected)
        existing = {p.id: item for item, p in self.pin_items.items()}
        self.pin_items = {}
        for p in points:
            photo = self.pin_image(p.category)
            item = existing.pop(p.id, None)
            x, y = screen(p.x, p.y)
            if item is None:
                item = c.create_image(x, y, image=photo, tags=("pin",))
                c.tag_lower(item, self.ring)
            else:
                c.coords(item, x, y)
                if c.itemcget(item, "image") != str(photo):
                    c.itemconfigure(item, image=photo)
            self.pin_items[item] = p
        for item in existing.values():
            c.delete(item)
        if selected in points:
            x, y = screen(selected.x, selected.y)
            c.coords(self.ring, x - 13, y - 13, x + 13, y + 13)
            c.itemconfigure(self.ring, state="normal")
        else:
            c.itemconfigure(self.ring, state="hidden")
