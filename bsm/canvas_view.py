"""地图画布视口绘制、原生比例尺、点位/轨迹渲染与鼠标拖拽缩放。"""
import math
from time import perf_counter

from PIL import ImageTk

from .mapdata import REGIONS, SIZE
from .overlay import HANDLE_WIDTH, WARNING
from .poi import is_map_action_point, point_map_action
from .render import player_marker, scale_metrics, screen_point, viewport_image
from .routes import active_segments
from .theme import C
from . import widgets
from .widgets import rounded_coords

TRAIL_COLORS = ("#5B4A35", "#7D6440", "#A2814B", "#C9A15A", "#EBC57A")


class CanvasViewMixin:
    """主地图画布视口、缩放/拖拽/悬停交互、比例尺、HUD 覆层与点位轨迹渲染。"""

    def _expanded_view_zoom(self):
        if self.preview_zoom is not None:
            return self.preview_zoom
        if self.fix is None:
            w = max(1, self.canvas.winfo_width())
            h = max(1, self.canvas.winfo_height())
            span = max(w, h) if self.store.data.get("collapsed") else min(w, h)
            return span / SIZE
        return self.zoom

    def view_zoom(self):
        if self.mode == "compact":
            return self.overlay.settings["zoom"]
        return self._expanded_view_zoom()

    def view_center(self):
        if self.mode == "compact":
            if self.fix is not None:
                return self.fix.x, self.fix.y
            if self.last_located_fix is not None and self.last_located_fix[0] == self.region:
                return self.last_located_fix[1], self.last_located_fix[2]
        return self.center

    def _layer_bounds(self):
        """返回当前区域地图有效图层的世界坐标边界 (left, top, right, bottom)。"""
        data = getattr(self, "maps", {}).get(self.region)
        levels = getattr(data, "_levels", None) if data is not None else None
        level8 = levels.get(8) if isinstance(levels, dict) else None
        if level8 is None and data is not None:
            levels_proxy = getattr(data, "levels", None)
            if levels_proxy is not None and 8 in levels_proxy:
                level8 = levels_proxy[8]
        if level8 is not None and len(level8) >= 4:
            bgr, _, ox, oy = level8[:4]
            bh, bw = bgr.shape[:2]
            if bw > 0 and bh > 0:
                return float(ox * 8), float(oy * 8), float((ox + bw) * 8), float((oy + bh) * 8)
        return 0.0, 0.0, float(SIZE), float(SIZE)

    @staticmethod
    def _clamp_axis(value, low, high, half_span):
        lo = low + half_span
        hi = high - half_span
        if lo <= hi:
            return min(hi, max(lo, value))
        return 0.5 * (low + high)

    def clamped(self, x, y, zoom=None):
        """将视口中心钳位在当前地图有效图层边界内，防止拖出图层空白。"""
        min_x, min_y, max_x, max_y = self._layer_bounds()
        canvas = getattr(self, "canvas", None)
        w = canvas.winfo_width() if canvas is not None else 0
        h = canvas.winfo_height() if canvas is not None else 0
        z = self.view_zoom() if zoom is None else zoom
        if min(w, h) > 1 and z > 0:
            half_w = w / (2.0 * z)
            half_h = h / (2.0 * z)
        else:
            half_w = half_h = 0.0
        return (
            self._clamp_axis(x, min_x, max_x, half_w),
            self._clamp_axis(y, min_y, max_y, half_h),
        )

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
        if hasattr(self, "hide_teleport_popover"):
            self.hide_teleport_popover()
        self.hide_tooltip()
        self.request_draw()

    def press(self, event):
        if self.mode != "expanded":
            return
        self.hide_lan_panel()
        if hasattr(self, "hide_teleport_popover"):
            self.hide_teleport_popover()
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
        first_move = not self.dragged
        self.dragged = True
        if self.follow:
            self.follow = False
            self.update_follow()
        dx_map = (event.x - x) / zoom
        dy_map = (event.y - y) / zoom
        raw_x, raw_y = start_x - dx_map, start_y - dy_map
        cx, cy = self.clamped(raw_x, raw_y, zoom=zoom)
        if cx != raw_x or cy != raw_y:
            if cx != raw_x:
                start_x = cx + dx_map
            if cy != raw_y:
                start_y = cy + dy_map
            self.drag_origin = (x, y, start_x, start_y, zoom)
        self.center = (cx, cy)
        if first_move:
            self.hide_tooltip()
        self.request_draw()

    def _marker_hit(self, event, item, radius=12):
        if item is None or self.mode != "expanded":
            return False
        c = getattr(self, "canvas", None)
        if c is None or c.itemcget(item, "state") != "normal":
            return False
        coords = c.coords(item)
        if len(coords) < 2:
            return False
        hit_r = max(radius, round(radius * widgets.SCALE))
        return math.hypot(event.x - coords[0], event.y - coords[1]) <= hit_r

    def double_click(self, event):
        if self.mode != "expanded":
            return
        point = self.hit(event)
        if not is_map_action_point(point):
            return
        self._suppress_next_release = True
        self.drag_origin = None
        self.dragged = False
        self.hide_tooltip()
        if hasattr(self, "hide_teleport_popover"):
            self.hide_teleport_popover()
        self.select_point(point)
        if hasattr(self, "start_auto_teleport"):
            self.start_auto_teleport(self.region, point)

    def release(self, event):
        if self.mode != "expanded":
            self.drag_origin = None
            self.dragged = False
            return
        if getattr(self, "_suppress_next_release", False):
            self._suppress_next_release = False
            self.drag_origin = None
            self.dragged = False
            return
        was_dragged = bool(getattr(self, "dragged", False))
        if self.drag_origin is not None and not was_dragged:
            point = self.hit(event)
            hit_last = self._marker_hit(event, getattr(self, "last_player", None))
            hit_live = self._marker_hit(event, getattr(self, "player", None), radius=14)
            locate_z = self._locate_zoom() if hasattr(self, "_locate_zoom") else 0.75
            zoomed_out = self.view_zoom() < locate_z - 1e-6
            if (hit_last or hit_live) and (point is None or zoomed_out):
                if hasattr(self, "hide_teleport_popover"):
                    self.hide_teleport_popover()
                self.recenter()
            elif is_map_action_point(point):
                self.select_point(point)
                if hasattr(self, "show_teleport_popover"):
                    self.show_teleport_popover(point)
            else:
                if hasattr(self, "hide_teleport_popover"):
                    self.hide_teleport_popover()
                if point:
                    self.ensure_sidebar()
                self.select_point(point)
        self.drag_origin = None
        self.dragged = False
        if was_dragged and self.current_tab == "sweep":
            self.refresh_sweep_list()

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
            hit_last = self._marker_hit(event, getattr(self, "last_player", None))
            locate_z = self._locate_zoom() if hasattr(self, "_locate_zoom") else 0.75
            zoomed_out = self.view_zoom() < locate_z - 1e-6
            if hit_last and (point is None or zoomed_out):
                tip = "上次定位位置 · 点击放大定位"
            elif point:
                act = point_map_action(point)
                if act == "teleport":
                    tip = f"{point.name} · 单击操作 / 双击自动传送"
                elif act == "track":
                    tip = f"{point.name} · 单击操作 / 双击自动追踪"
                else:
                    tip = point.name
            elif self._marker_hit(event, getattr(self, "player", None), radius=14) and zoomed_out:
                tip = "当前位置 · 点击放大定位"
            else:
                self.hide_tooltip()
                return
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
        if getattr(self, "_suppress_resize_draw", False):
            return
        if self.mode == "expanded" and (not self.follow or self.fix is None):
            self.center = self.clamped(*self.center)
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
        margin = min(240, max(160, width // 4)) if self.mode == "expanded" else 72
        has_mask = bool(self.sweep.visible and self.sweep.strokes.get(self.region))
        show_uncovered = self.sweep.visible and (self.sweep.enabled or has_mask) and zoom < .25
        hl_route = self.selected_route_segment if self.mode == "expanded" else None
        key = (data, width, height, zoom, self.region,
               self.sweep.visible, self.sweep.highlight_mask, self.sweep.version, C.name, show_uncovered,
               self.route_version, hl_route)
        cached = self.map_cache
        if cached and cached[0] == key:
            dx = (cached[1][0] - center[0]) * zoom
            dy = (cached[1][1] - center[1]) * zoom
            if max(abs(dx), abs(dy)) <= margin - 2:
                c.coords(self.map_item, cached[2] + round(dx), cached[3] + round(dy))
                return
        mask = self.sweep.mask(self.region) if self.sweep.visible else None
        uncovered = tuple(self.get_sweep_stats()["uncovered"]) if show_uncovered else ()
        routes = active_segments(self.region, self.route_state())
        visible = viewport_image(data, center, zoom, width + margin * 2, height + margin * 2,
                                 sweep_mask=mask, theme_name=C.name, uncovered=uncovered,
                                 routes=routes, highlight_route_id=hl_route,
                                 sweep_highlight=self.sweep.highlight_mask)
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
            text_h = max(14, self.scale_font.metrics("linespace"))
            pad_x = round(10 * widgets.SCALE)
            pad_y = round(4 * widgets.SCALE)
            tick_h = round(4 * widgets.SCALE)
            w = text_w + pad_x * 2
            box_h = pad_y + text_h + round(4 * widgets.SCALE) + tick_h + pad_y
            x1, y2 = 10, height - 10
            y1 = y2 - box_h
            x2 = x1 + w
            line_y = y2 - pad_y
            c.coords(self.scale_bg, *rounded_coords(x1, y1, x2, y2, 6))
            c.itemconfigure(self.scale_bg, fill=C.FIELD, outline=C.BORDER, state="normal")
            c.coords(self.scale_text, x1 + pad_x, y1 + pad_y)
            c.itemconfigure(self.scale_text, text=label, fill=C.TEXT, state="normal")
            c.coords(self.scale_line, x1 + pad_x, line_y - tick_h, x1 + pad_x, line_y,
                     x1 + pad_x + line, line_y, x1 + pad_x + line, line_y - tick_h)
            c.itemconfigure(self.scale_line, fill=C.TEXT, state="normal")
            self.scale_key = key
        c.tag_raise("scale")

    def _hud_loc_text(self):
        if self.fix is not None:
            return "已定位"
        chip = getattr(self, "chip", None)
        text = chip.text.strip() if chip is not None and isinstance(chip.text, str) else ""
        if not text or text == "已定位":
            return "搜索中"
        return text.split(" · ", 1)[0]

    def _hud_mount_text(self, *, compact=False):
        if not self.sweep.enabled:
            return ""
        if getattr(self, "star_bond_active", False):
            return "星结停切" if compact else "星结中·暂停切人"
        m = getattr(self, "mount_state", None)
        if m is not None and m.mounted:
            if compact:
                return "骑乘"
            return "骑乘·冲刺就绪" if m.dash_ready else "骑乘·冷却"
        return "步行" if compact else "未骑乘"

    def _hud_status_parts(self, max_width=None):
        """按小窗可用宽度自适应组织顶部信息分段，返回 (location_prefix, sweep_label, mount_label)。"""
        region_name = REGIONS.get(self.region, "")
        loc_text = self._hud_loc_text()
        sweep_label = "扫图中" if self.sweep.enabled else "扫图未开启"
        mount_full = self._hud_mount_text(compact=False)
        mount_short = self._hud_mount_text(compact=True)

        candidates = [
            (" · ".join(filter(None, (region_name, loc_text))), sweep_label, mount_full),
        ]
        if mount_short != mount_full:
            candidates.append((" · ".join(filter(None, (region_name, loc_text))), sweep_label, mount_short))
        if region_name:
            candidates.append((loc_text, sweep_label, mount_short))

        font = getattr(self, "hud_status_font", None)
        if max_width is None or font is None:
            return candidates[0]

        dot_reserve = round(14 * widgets.SCALE)
        for prefix, sw, mt in candidates:
            full_str = " · ".join(filter(None, (prefix, sw, mt)))
            if font.measure(full_str) + dot_reserve <= max_width:
                return prefix, sw, mt
        return candidates[-1]

    def _hud_status_text(self, max_width=None):
        prefix, sw, mt = self._hud_status_parts(max_width=max_width)
        sw_txt = f"● {sw}" if self.sweep.enabled else sw
        return " · ".join(filter(None, (prefix, sw_txt, mt)))

    def _clear_hud_status_extras(self):
        c = self.canvas
        for item in getattr(self, "hud_status_extras", ()):
            c.delete(item)
        self.hud_status_extras = []

    def _draw_hud_chrome(self, width, height, now):
        c = self.canvas
        if self.mode != "compact":
            for item in (self.hud_border, self.hud_status_bg, self.hud_status,
                         self.hud_hint_bg, self.hud_hint, self.hud_keys_bg,
                         self.hud_keys, self.hud_grip):
                c.itemconfigure(item, state="hidden")
            self._clear_hud_status_extras()
            self.hud_chrome_key = None
            return
        reminder = self.overlay.shortcut_reminder(now)
        admin_warn = self.has_admin_auto_warning()
        handle_w = (self.overlay.handle.rect[2] if self.overlay.handle.rect
                    else round(HANDLE_WIDTH * widgets.SCALE))
        loc_text = self._hud_loc_text()
        mstate = getattr(self, "mount_state", None)
        star_bond = bool(getattr(self, "star_bond_active", False)) if self.sweep.enabled else False
        mount_key = (bool(mstate.mounted), bool(mstate.dash_ready), star_bond) if (self.sweep.enabled and mstate) else None
        key = (width, height, self.region, loc_text, self.overlay.editing,
               self.overlay.overlap, self.sweep.enabled, mount_key, C.name,
               self.overlay.settings["hotkey"], self.overlay.settings.get("sweep_hotkey", ""),
               self.overlay.settings.get("auto_switch_hotkey", ""),
               self.overlay.settings.get("auto_sprint_hotkey", ""),
               reminder, handle_w, admin_warn)
        if key == self.hud_chrome_key:
            for item in (self.hud_border, self.hud_status_bg,
                         *getattr(self, "hud_status_extras", ()),
                         self.hud_status, self.hud_hint_bg, self.hud_hint,
                         self.hud_keys_bg, self.hud_keys, self.hud_grip):
                c.tag_raise(item)
            return
        self.hud_chrome_key = key
        self._clear_hud_status_extras()
        c.coords(self.hud_border, 1, 1, width - 1, height - 1)
        c.itemconfigure(self.hud_border, outline=C.ACCENT if self.overlay.editing else C.BORDER,
                        dash=(5, 4) if self.overlay.editing else (), state="normal")

        max_status_w = max(56, width - handle_w - 20)
        prefix, sw_label, mt_label = self._hud_status_parts(max_width=max_status_w)
        plain_text = " · ".join(filter(None, (prefix, f"● {sw_label}" if self.sweep.enabled else sw_label, mt_label)))
        font = self.hud_status_font
        dot_r = max(3.0, round(3.2 * widgets.SCALE))
        sx, sy = 8, 6
        text_h = max(14, font.metrics("linespace"))
        sep = " · "
        sep_w = font.measure(sep)

        dot_gap = round(5 * widgets.SCALE)
        single_w = (font.measure(prefix) + (sep_w if prefix else 0)
                    + dot_r * 2 + dot_gap + font.measure(sw_label)
                    + ((sep_w + font.measure(mt_label)) if mt_label else 0))

        # 小窗上方信息无背景框：直接叠加在地图上，配合 1px 暗色描边确保明暗地形下均清晰可读
        c.itemconfigure(self.hud_status_bg, state="hidden")
        shadow_color = "#0B0E14"
        shadow_offsets = ((-1, 0), (1, 0), (0, -1), (0, 1), (1, 1))
        extras = self.hud_status_extras

        def _shadow_text(tx, ty, txt, fg):
            for ox, oy in shadow_offsets:
                extras.append(c.create_text(tx + ox, ty + oy, anchor="w", text=txt,
                                            fill=shadow_color, font=font, tags=("fixed-color",)))
            extras.append(c.create_text(tx, ty, anchor="w", text=txt,
                                        fill=fg, font=font, tags=("fixed-color",)))

        if single_w <= max_status_w:
            c.itemconfigure(self.hud_status, text=plain_text, state="hidden")
            cur_x = sx
            mid_y = sy + text_h / 2.0
            if prefix:
                _shadow_text(cur_x, mid_y, prefix, "#FFFFFF")
                cur_x += font.measure(prefix)
                _shadow_text(cur_x, mid_y, sep, "#DCE3EE")
                cur_x += sep_w
            dot_color = C.SUCCESS if self.sweep.enabled else "#C2CAD6"
            extras.append(c.create_oval(cur_x, mid_y - dot_r, cur_x + dot_r * 2, mid_y + dot_r,
                                        fill=dot_color, outline=shadow_color, width=1.2, tags=("fixed-color",)))
            cur_x += dot_r * 2 + dot_gap
            sw_color = "#FFFFFF" if self.sweep.enabled else "#E6ECF4"
            _shadow_text(cur_x, mid_y, sw_label, sw_color)
            cur_x += font.measure(sw_label)
            if mt_label:
                _shadow_text(cur_x, mid_y, sep, "#DCE3EE")
                cur_x += sep_w
                if star_bond:
                    mt_color = "#FFD466"
                elif mstate and mstate.mounted and mstate.dash_ready:
                    mt_color = "#7CE0FF"
                elif mstate and mstate.mounted:
                    mt_color = "#FFFFFF"
                else:
                    mt_color = "#E0E6F0"
                _shadow_text(cur_x, mid_y, mt_label, mt_color)
        else:
            # 极窄小窗回退至自动换行无背景描边文本
            wrap_w = max(40, max_status_w)
            for ox, oy in shadow_offsets:
                extras.append(c.create_text(sx + ox, sy + oy, anchor="nw", text=plain_text,
                                            fill=shadow_color, font=font, width=wrap_w, tags=("fixed-color",)))
            c.coords(self.hud_status, sx, sy)
            c.itemconfigure(self.hud_status, text=plain_text, fill="#FFFFFF",
                            width=wrap_w, state="normal")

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
        # 小窗底部快捷键提示与编辑提示同样无背景框，采用暗色描边叠印
        c.coords(self.hud_keys, 10, height - 7)
        c.itemconfigure(self.hud_keys, text=r_text, width=max(1, width - 20),
                        fill="#FFFFFF" if transient else "#E8EEF7",
                        state="normal" if r_text else "hidden")
        if r_text:
            for ox, oy in shadow_offsets:
                extras.append(c.create_text(10 + ox, height - 7 + oy, anchor="sw", text=r_text,
                                            width=max(1, width - 20), fill=shadow_color,
                                            font=self.hud_keys_font, tags=("fixed-color",)))
        footer_top = c.bbox(self.hud_keys)[1] - 6 if r_text else height - 4
        hint_y = min(height - 18, footer_top)
        c.coords(self.hud_hint, 10, hint_y)
        c.itemconfigure(self.hud_hint, text=hint, width=max(1, width - 20),
                        fill="#7CE0FF", state="normal" if hint else "hidden")
        if hint:
            hint_font = c.itemcget(self.hud_hint, "font")
            for ox, oy in shadow_offsets:
                extras.append(c.create_text(10 + ox, hint_y + oy, anchor="sw", justify="left",
                                            text=hint, width=max(1, width - 20), fill=shadow_color,
                                            font=hint_font, tags=("fixed-color",)))
        c.coords(self.hud_grip, width - 18, height - 5, width - 5, height - 18,
                 width - 5, height - 5, width - 18, height - 5)
        c.itemconfigure(self.hud_grip, fill=C.ACCENT, state="normal" if self.overlay.editing else "hidden")
        c.itemconfigure(self.hud_hint_bg, state="hidden")
        c.itemconfigure(self.hud_keys_bg, state="hidden")
        for item in (self.hud_border, self.hud_status_bg,
                     *getattr(self, "hud_status_extras", ()),
                     self.hud_status, self.hud_hint_bg, self.hud_hint,
                     self.hud_keys_bg, self.hud_keys, self.hud_grip):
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
            fast_panned = False
            selected = self.selected if self.mode == "expanded" else None
            pin_cache = getattr(self, "_pin_pan_cache", None)
            if (not self.dirty_layers and pin_cache is not None
                    and self.mode == "expanded"):
                cache_key, build_center, pad, last_ox, last_oy = pin_cache
                cur_key = (
                    self.mode, self.region, zoom, width, height, selected,
                    self.sweep.version, self.sweep.keep_swept_pins, C.name,
                    getattr(self, "_sweep_search_match_ids", frozenset()),
                    bool(getattr(self, "sweep_show_covered", False)),
                )
                if cache_key == cur_key and pad > 0:
                    ox = round((build_center[0] - center[0]) * zoom)
                    oy = round((build_center[1] - center[1]) * zoom)
                    if max(abs(ox), abs(oy)) <= pad - 16:
                        dx_step, dy_step = ox - last_ox, oy - last_oy
                        if dx_step or dy_step:
                            c.move("pin", dx_step, dy_step)
                        if selected is not None and c.itemcget(self.ring, "state") == "normal":
                            rx, ry = screen(selected.x, selected.y)
                            c.coords(self.ring, rx - 13, ry - 13, rx + 13, ry + 13)
                        self._pin_pan_cache = (cache_key, build_center, pad, ox, oy)
                        fast_panned = True
            if not fast_panned:
                self.draw_pins(screen, center, width, height, zoom)
                self._draw_scale(height, zoom)
            self.marker_view = view
            self.dirty_layers = False
            if self.mode == "expanded":
                if not fast_panned:
                    c.tag_raise(self.tooltip_box)
                    c.tag_raise(self.tooltip)
            else:
                self.hide_tooltip()

        if self.trail or self.trail_items:
            self.draw_trail(screen)
        if self.sweep.special_spots or self.special_spot_items:
            self.draw_special_spots(screen)
        if self.fix and self.fix.region == self.region:
            x, y = screen(self.fix.x, self.fix.y)
            step = None if self.heading is None else round(self.heading / 5) % 72
            if step not in self.player_photos:
                self.player_photos[step] = ImageTk.PhotoImage(player_marker(step), master=self.root)
            c.itemconfigure(self.player, image=self.player_photos[step], state="normal")
            c.coords(self.player, x, y)
            c.tag_raise(self.player)
            if hasattr(self, "last_player"):
                c.itemconfigure(self.last_player, state="hidden")
        else:
            c.itemconfigure(self.player, state="hidden")
            if hasattr(self, "last_player"):
                last = getattr(self, "last_located_fix", None)
                if last is not None and last[0] == self.region:
                    lx, ly = screen(last[1], last[2])
                    c.itemconfigure(self.last_player, image=self.last_located_image(), state="normal")
                    c.coords(self.last_player, lx, ly)
                    c.tag_raise(self.last_player)
                else:
                    c.itemconfigure(self.last_player, state="hidden")
        if self.mode == "expanded":
            c.tag_raise("scale")
            if c.itemcget(self.tooltip, "state") == "normal":
                c.tag_raise(self.tooltip_box)
                c.tag_raise(self.tooltip)
        if self.mode == "compact" or self.hud_chrome_key is not None:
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
        match_ids = getattr(self, "_sweep_search_match_ids", frozenset()) if region == self.region else frozenset()
        force_ids = None
        if match_ids:
            force_ids = set(match_ids)
            if selected is not None:
                force_ids.add(selected.id)
        elif selected is not None and getattr(self, "sweep_show_covered", False):
            force_ids = {selected.id}
        return index.visible(center, zoom, width, height, selected=selected, sweep_mask=mask, force_show=force_ids)

    def draw_pins(self, screen, center, width, height, zoom):
        c = self.canvas
        selected = self.selected if self.mode == "expanded" else None
        dragging = self.mode == "expanded" and getattr(self, "drag_origin", None) is not None
        pad = min(240, max(160, width // 4)) if dragging else 0
        points = self.visible_pins(self.region, center, zoom, width + pad * 2, height + pad * 2, selected)
        match_ids = getattr(self, "_sweep_search_match_ids", frozenset()) if self.mode == "expanded" else frozenset()
        c.delete("search_halo")
        existing = {p.id: item for item, p in self.pin_items.items()}
        self.pin_items = {}
        for p in points:
            photo = self.pin_image(p.category)
            item = existing.pop(p.id, None)
            x, y = screen(p.x, p.y)
            if item is not None and c.type(item) != "image":
                c.delete(item)
                item = None
            if item is None:
                item = c.create_image(x, y, image=photo, tags=("pin",))
                c.tag_lower(item, self.ring)
            else:
                c.coords(item, x, y)
                if c.itemcget(item, "image") != str(photo):
                    c.itemconfigure(item, image=photo)
            self.pin_items[item] = p
            if p.id in match_ids:
                halo = c.create_oval(
                    x - 15, y - 15, x + 15, y + 15,
                    outline=C.ACCENT, width=2, dash=(4, 2),
                    tags=("pin", "search_halo"),
                )
                c.tag_lower(halo, self.ring)
        for item in existing.values():
            c.delete(item)
        if selected in points:
            x, y = screen(selected.x, selected.y)
            c.coords(self.ring, x - 13, y - 13, x + 13, y + 13)
            c.itemconfigure(self.ring, state="normal")
        else:
            c.itemconfigure(self.ring, state="hidden")
        if pad > 0:
            cache_key = (
                self.mode, self.region, zoom, width, height, selected,
                self.sweep.version, self.sweep.keep_swept_pins, C.name,
                match_ids, bool(getattr(self, "sweep_show_covered", False)),
            )
            self._pin_pan_cache = (cache_key, center, pad, 0, 0)
        else:
            self._pin_pan_cache = None
