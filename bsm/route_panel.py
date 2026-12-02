"""侧栏「路线」页签：内置扫图路线预设切换、显隐控制、分段列表与来源跳转。"""
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageDraw, ImageTk

from .mapdata import REGIONS, SIZE
from .routes import (
    ROUTE_AUTHOR,
    active_preset,
    active_segments,
    preset_bounds,
    presets_for_region,
    route_defaults,
    route_length_meters,
)
from .theme import C
from . import widgets
from .widgets import DarkList, Pill, Row

_PREVIEW_REGIONS = (("xysg", "新芽山谷"), ("fls", "弗利斯"))


class RoutePanelMixin:
    """内置扫图路线侧栏页签与地图视口交互逻辑。"""

    def route_state(self):
        routes = self.store.data.get("routes")
        if not isinstance(routes, dict):
            routes = route_defaults()
            self.store.data["routes"] = routes
        return routes

    def build_routes_tab(self):
        top_row = ttk.Frame(self.routes_tab)
        top_row.pack(fill="x", pady=(0, 6))
        self.route_vis_btn = Pill(top_row, self.toggle_route_visibility, "● 路线显示", compact=True)
        self.route_vis_btn.pack(side="left")

        reg_box = ttk.Frame(top_row)
        reg_box.pack(side="right")
        self.route_region_btns = {}
        for reg, label in _PREVIEW_REGIONS:
            btn = Pill(reg_box, lambda r=reg: self.preview_route_region(r), label, compact=True)
            btn.pack(side="left", padx=(4, 0))
            self.route_region_btns[reg] = btn

        preset_card = tk.Frame(self.routes_tab, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER)
        preset_card.pack(fill="x", pady=(0, 6))
        self.route_region_title = tk.StringVar()
        tk.Label(
            preset_card, textvariable=self.route_region_title, bg=C.FIELD, fg=C.TEXT, anchor="w",
            font=("Microsoft YaHei UI", 9, "bold"),
        ).pack(fill="x", padx=8, pady=(6, 4))

        self.route_preset_frame = tk.Frame(preset_card, bg=C.FIELD)
        self.route_preset_frame.pack(fill="x", padx=6, pady=(0, 4))

        self.route_desc_var = tk.StringVar()
        tk.Label(
            preset_card, textvariable=self.route_desc_var, bg=C.FIELD, fg=C.MUTED, anchor="w",
            justify="left", font=("Microsoft YaHei UI", 8),
            wraplength=round(288 * widgets.SCALE),
        ).pack(fill="x", padx=8, pady=(0, 4))

        self.route_optional_btn = Pill(
            preset_card, self.toggle_route_optional, "● 可选 Boss 加餐",
            compact=True, background=C.FIELD,
        )

        # 来源声明页脚（贴底保留，避免路线列表压掉它）
        credit_card = tk.Frame(self.routes_tab, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER)
        credit_card.pack(side="bottom", fill="x", pady=(6, 0))
        credit_row = tk.Frame(credit_card, bg=C.FIELD)
        credit_row.pack(fill="x", padx=8, pady=5)
        tk.Label(
            credit_row, text=f"路线攻略来源：@{ROUTE_AUTHOR}", bg=C.FIELD, fg=C.MUTED,
            font=("Microsoft YaHei UI", 8),
        ).pack(side="left")
        self.route_source_link = tk.Label(
            credit_row, text="B站一图流视频 ↗", bg=C.FIELD, fg=C.ACCENT_TEXT,
            cursor="hand2", font=("Microsoft YaHei UI", 8, "underline"),
        )
        self.route_source_link.pack(side="right")
        self.route_source_link.bind("<Button-1>", lambda _: self._open_route_source())

        seg_actions = ttk.Frame(self.routes_tab)
        seg_actions.pack(fill="x", pady=(0, 4))
        self.route_fit_btn = Pill(seg_actions, self.fit_active_route, "全览路线", compact=True)
        self.route_fit_btn.pack(side="left")
        self.route_seg_toggle_btn = Pill(
            seg_actions, self.toggle_selected_route_segment, "隐藏所选", compact=True,
        )
        self.route_seg_toggle_btn.pack(side="left", padx=(4, 0))
        self.route_show_all_btn = Pill(
            seg_actions, self.show_all_route_segments, "全部显示", compact=True,
        )
        self.route_show_all_btn.pack(side="right")

        ttk.Label(self.routes_tab, text="路线分段（点击跳转起点 · 点右侧开关显隐）", style="Muted.TLabel").pack(
            anchor="w", pady=(0, 4),
        )
        self.route_list = DarkList(
            self.routes_tab, self.on_route_segment_click, self._route_swatch_image,
            on_toggle=self.on_route_segment_toggle,
        )

    def _route_swatch_image(self, color_hex):
        cached = self._route_swatches.get(color_hex)
        if cached is not None:
            return cached
        size = max(14, round(15 * widgets.SCALE))
        big = size * 2
        img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.ellipse((1, 1, big - 2, big - 2), fill=color_hex or "#FF645B", outline="#1C252B", width=3)
        photo = ImageTk.PhotoImage(
            img.resize((size, size), Image.Resampling.LANCZOS), master=self.root,
        )
        self._route_swatches[color_hex] = photo
        return photo

    def _rebuild_route_preset_buttons(self):
        if self._route_preset_region == self.region:
            return
        self._route_preset_region = self.region
        for child in self.route_preset_frame.winfo_children():
            child.destroy()
        self._route_preset_btns = {}
        presets = presets_for_region(self.region)
        if not presets:
            tk.Label(
                self.route_preset_frame, text="当前区域暂无内置扫图路线", bg=C.FIELD, fg=C.MUTED,
                font=("Microsoft YaHei UI", 8), anchor="w",
            ).pack(anchor="w", padx=2, pady=2)
            return
        options = [(p.id, p.name) for p in presets] + [("", "关闭")]
        for i in range(0, len(options), 2):
            row = tk.Frame(self.route_preset_frame, bg=C.FIELD)
            row.pack(fill="x", pady=2)
            for pid, label in options[i:i + 2]:
                btn = Pill(
                    row, lambda preset_id=pid: self.select_route_preset(preset_id),
                    label, compact=True, background=C.FIELD,
                )
                btn.pack(side="left", padx=(0, 4))
                self._route_preset_btns[pid] = btn

    def refresh_routes_ui(self):
        if not hasattr(self, "route_vis_btn"):
            return
        state = self.route_state()
        visible = bool(state.get("visible", True))
        self.route_vis_btn.update_label("● 路线显示" if visible else "○ 路线隐藏", visible)

        for reg, btn in self.route_region_btns.items():
            label = "新芽山谷" if reg == "xysg" else "弗利斯"
            btn.update_label(label, self.region == reg)

        self.route_region_title.set(f"{REGIONS.get(self.region, self.region)} · 内置路线")
        self._rebuild_route_preset_buttons()

        preset = active_preset(self.region, state)
        active_id = preset.id if preset is not None else ""
        for pid, btn in self._route_preset_btns.items():
            btn.update_label(btn.label, pid == active_id)

        if preset is None:
            if presets_for_region(self.region):
                self.route_desc_var.set("选择上方路线方案即可在地图与悬浮小窗中叠加路线指引。")
            else:
                self.route_desc_var.set("该区域暂无内置路线，可点击右上角切换至「新芽山谷」或「弗利斯」查看。")
            if self.route_optional_btn.winfo_manager():
                self.route_optional_btn.pack_forget()
            self._route_segments = []
            self.selected_route_segment = None
            self.route_seg_toggle_btn.update_label("隐藏所选", False)
            self.route_list.points = []
            self.route_list.set_rows((), None)
            return

        self.route_desc_var.set(f"{preset.subtitle}\n{preset.description}")
        has_optional = any(seg.optional for seg in preset.segments)
        if has_optional:
            show_opt = bool(state.get("show_optional", True))
            self.route_optional_btn.update_label(
                ("● " if show_opt else "○ ") + "可选 Boss 加餐", show_opt,
            )
            if not self.route_optional_btn.winfo_manager():
                self.route_optional_btn.pack(anchor="w", padx=6, pady=(0, 6))
        elif self.route_optional_btn.winfo_manager():
            self.route_optional_btn.pack_forget()

        show_opt = bool(state.get("show_optional", True))
        hidden = set(state.get("hidden") or ())
        segs = [seg for seg in preset.segments if show_opt or not seg.optional]
        self._route_segments = segs
        if self.selected_route_segment not in {seg.id for seg in segs}:
            self.selected_route_segment = None

        rows = []
        selected_idx = None
        for idx, seg in enumerate(segs):
            if seg.id == self.selected_route_segment:
                selected_idx = idx
            if seg.start_label and seg.end_label:
                suffix = f"{seg.start_label}→{seg.end_label}"
            else:
                meters = route_length_meters(seg, self.region)
                suffix = f"{meters:.0f} 米"
            rows.append(Row(seg.name, seg.color, suffix, toggle=(seg.id not in hidden)))
        self.route_list.points = segs
        self.route_list.set_rows(rows, selected_idx)

        if self.selected_route_segment is None:
            self.route_seg_toggle_btn.update_label("隐藏所选", False)
        elif self.selected_route_segment in hidden:
            self.route_seg_toggle_btn.update_label("显示所选", True)
        else:
            self.route_seg_toggle_btn.update_label("隐藏所选", False)

    def preview_route_region(self, region):
        if region not in REGIONS or self.region == region:
            return
        self.follow = False
        self.update_follow()
        self.set_region(region)
        if self.fix is None:
            if active_segments(self.region, self.route_state()):
                self.fit_active_route()
            else:
                self.preview_zoom = None
                self.center = (SIZE / 2, SIZE / 2)
                self.request_draw()

    def select_route_preset(self, preset_id):
        state = self.route_state()
        selected = state.setdefault("selected", {})
        selected[self.region] = preset_id
        if preset_id:
            state["visible"] = True
        self.selected_route_segment = None
        self.on_routes_changed()
        if preset_id and self.fix is None:
            self.fit_active_route()

    def toggle_route_visibility(self):
        state = self.route_state()
        state["visible"] = not bool(state.get("visible", True))
        self.on_routes_changed()

    def toggle_route_optional(self):
        state = self.route_state()
        state["show_optional"] = not bool(state.get("show_optional", True))
        self.on_routes_changed()

    def _toggle_segment_id(self, seg_id):
        state = self.route_state()
        hidden = state.setdefault("hidden", [])
        if seg_id in hidden:
            state["hidden"] = [item for item in hidden if item != seg_id]
        else:
            hidden.append(seg_id)
        self.on_routes_changed()

    def toggle_selected_route_segment(self):
        seg_id = self.selected_route_segment
        if not seg_id:
            return
        self._toggle_segment_id(seg_id)

    def on_route_segment_toggle(self, index):
        if not (0 <= index < len(self._route_segments)):
            return
        self._toggle_segment_id(self._route_segments[index].id)

    def show_all_route_segments(self):
        state = self.route_state()
        preset = active_preset(self.region, state)
        if preset is None:
            return
        preset_ids = {seg.id for seg in preset.segments}
        hidden = state.get("hidden") or []
        if not any(seg_id in preset_ids for seg_id in hidden):
            return
        state["hidden"] = [seg_id for seg_id in hidden if seg_id not in preset_ids]
        self.on_routes_changed()

    def fit_active_route(self):
        state = self.route_state()
        segs = active_segments(self.region, state)
        if not segs:
            preset = active_preset(self.region, state)
            segs = preset.segments if preset is not None else ()
        bounds = preset_bounds(segs)
        if bounds is None:
            return
        x1, y1, x2, y2 = bounds
        self.follow = False
        self.update_follow()
        self.center = self.clamped((x1 + x2) / 2, (y1 + y2) / 2)
        cw = self.canvas.winfo_width()
        ch = self.canvas.winfo_height()
        if min(cw, ch) <= 10:
            cw, ch = 640, 640
        minimum = min(.08, cw / SIZE, ch / SIZE)
        span_x = max(120.0, x2 - x1)
        span_y = max(120.0, y2 - y1)
        fit_z = min(5.0, max(minimum, 0.86 * min(cw / span_x, ch / span_y)))
        if self.fix is None:
            self.preview_zoom = fit_z
        else:
            self.zoom = fit_z
        self.dirty_layers = True
        self.request_draw()

    def on_route_segment_click(self, index):
        if not (0 <= index < len(self._route_segments)):
            return
        seg = self._route_segments[index]
        self.selected_route_segment = seg.id
        self.follow = False
        self.update_follow()
        self.center = self.clamped(*seg.points[0])
        if self.fix is None:
            self.preview_zoom = max(.35, self.view_zoom())
        else:
            self.zoom = max(.35, self.zoom)
        self.refresh_routes_ui()
        self.dirty_layers = True
        self.request_draw()

    def on_routes_changed(self):
        self.route_version += 1
        self.schedule_save()
        self.lan_sweep_dirty = True
        self.refresh_routes_ui()
        self.dirty_layers = True
        self.request_draw()
