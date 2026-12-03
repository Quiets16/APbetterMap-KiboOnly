"""Exercise the unified floating Tk window without showing it or starting external services."""
from contextlib import ExitStack
from pathlib import Path
from queue import SimpleQueue
import re
from tempfile import TemporaryDirectory
from threading import Lock
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app import LiveWorker
from bsm import config, help_dialog, mapdata, overlay, sweep, ui, widgets
from bsm.kibo_catch import CatchFrame
from bsm.locator import Fix
from bsm.mount import MountState
from bsm.poi import POIIndex, Point
from bsm.store import UserStore, overlay_defaults
from bsm.theme import C, set_palette


CACHE = mapdata.ROOT / "maps" / "cache"
REGION = "fls"
POINT = Point("smoke", "测试首领", "地区首领", 3386, 5590)
KIBO_POINT = Point("k1", "测试奇波", "可捕捉奇波", 3500, 5600)
FIX = Fix(REGION, POINT.x, POINT.y, 1.7, .8, .2)


class FakeHotkey:
    def __init__(self):
        self.events = SimpleQueue()
        self.combo = None

    def start(self, combo):
        if combo == "Ctrl+Alt+X":
            return False
        self.combo = combo
        return True

    def stop(self):
        self.combo = None


class FakeLan:
    def __init__(self, maps_getter):
        self.maps_getter = maps_getter
        self.lock = Lock()
        self.clients = 0
        self.tile_revision = self.icon_revision = 0
        self.sweep_actions = SimpleQueue()
        self.publish_state = Mock()
        self.publish_pois = Mock()
        self.publish_sweep = Mock()
        self.refresh_tiles = Mock()
        self.refresh_icons = Mock()

    def start(self, port):
        self.port = port
        self.stopped = False

    def stop(self, wait=True):
        self.stopped = True

    def urls(self):
        return ("http://127.0.0.1:8765/",)

    def next_sweep_action(self):
        return self.sweep_actions.get_nowait()


class ImmediateThread:
    """Run the job inline while retaining the production Future/queue boundaries."""
    def __init__(self, *, target, **_):
        self.target = target

    def start(self):
        self.target()


class UISmokeTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.temp = Path(stack.enter_context(TemporaryDirectory())).resolve()
        install = self.temp / "installs" / "current"
        install.mkdir(parents=True)
        stack.enter_context(patch.object(config, "PATH", install / "config.json"))
        stack.enter_context(patch.object(ui, "UserStore",
                                         lambda: UserStore(install / "data" / "user.json")))
        stack.enter_context(patch.object(sweep, "ROOT", install))
        stack.enter_context(patch.object(ui, "ROOT", install))
        stack.enter_context(patch.object(ui, "Thread", ImmediateThread))
        stack.enter_context(patch.object(ui, "dark_title"))
        stack.enter_context(patch.object(ui, "ancestor"))
        stack.enter_context(patch.object(help_dialog.webbrowser, "open"))
        stack.enter_context(patch.object(overlay.HudHandle, "show_at"))
        stack.enter_context(patch.object(overlay.HudHandle, "hide"))
        stack.enter_context(patch.object(ui, "is_process_admin", return_value=False))
        stack.callback(set_palette, C.name)
        stack.callback(widgets.set_scale, widgets.SCALE)
        self.root = tk.Tk()
        self.closed = False
        self.root.withdraw()
        self.root.tk.call("tk", "scaling", 96 / 72)
        self.addCleanup(self.destroy)
        self.worker = LiveWorker(5, REGION)
        self.win = ui.MapWindow(self.root, config.load(), self.worker, FakeLan,
                                FakeHotkey(), FakeHotkey(), FakeHotkey())
        self.errors = []
        self.root.report_callback_exception = lambda *error: self.errors.append(error)
        self.addCleanup(self.check_callbacks)
        self.root.update_idletasks()
        self.assertEqual(self.root.state(), "withdrawn")

    def destroy(self):
        if not self.closed:
            self.root.destroy()

    def check_callbacks(self):
        self.assertFalse(self.errors, self.errors)

    @staticmethod
    def pills(parent, label):
        matches = []
        for child in parent.winfo_children():
            if isinstance(child, widgets.Pill) and child.label == label:
                matches.append(child)
            matches.extend(UISmokeTests.pills(child, label))
        return matches

    def click(self, parent, label, index=0):
        controls = self.pills(parent, label)
        self.assertGreater(len(controls), index, label)
        self.press(controls[index])

    def press(self, pill):
        self.dispatch(pill, "<Button-1>", x=5, y=5)
        self.check_callbacks()

    def dispatch(self, widget, sequence, *, x=0, y=0, keysym="??", keycode=0, state=0,
                 tag=None, target=None, width=0):
        script = widget.bind(sequence) if tag is None else widget.bind_class(tag, sequence)
        commands = re.findall(r"\[(\d+[^\s\]]+) ", script)
        self.assertTrue(commands, sequence)
        values = {"%W": str(target or widget), "%x": x, "%y": y, "%K": keysym,
                  "%k": keycode, "%s": state, "%w": width}
        for command in commands:
            result = self.root.tk.call(command, *(values.get(field, "0") for field in widget._subst_format))
            if result == "break":
                return result

    def select(self, segmented, value):
        index = next(i for i, (key, _) in enumerate(segmented.options) if key == value)
        left, right = segmented.slots()[index]
        self.dispatch(segmented, "<Button-1>", x=int((left + right) / 2), y=5)
        self.assertEqual(segmented.value, value)

    def emit(self, *events):
        for event in events:
            self.worker.events.put(event)
        self.root.after_cancel(self.win.poll_timer)
        self.win.poll()
        self.root.update_idletasks()
        self.check_callbacks()

    def key(self, keysym, keycode=0, state=0):
        return self.dispatch(self.win.hotkey_capture_button, "<KeyPress>", keysym=keysym,
                             keycode=keycode, state=state, tag="HotkeyCapture")

    def load_point(self):
        self.emit(("pois", {REGION: POIIndex([POINT, KIBO_POINT])}))

    def locate(self):
        self.emit(("frame", (self.win.generation, FIX, "已定位", 4, 5, 90)))
        self.assertEqual(self.win.fix, FIX)
        self.assertEqual(self.win.region, REGION)

    def test_unified_modes_handle_settings_hotkeys_and_theme(self):
        w = self.win
        self.assertEqual(w.mode, "expanded")
        self.assertEqual(w.current_tab, "sweep")
        self.assertEqual(tuple(k for k, _ in ui.TABS), ("sweep", "routes", "settings"))
        self.assertFalse(hasattr(w, "region_picker"))
        self.assertFalse(hasattr(w, "layers"))
        self.assertFalse(hasattr(w, "detail_card"))
        self.assertFalse(hasattr(w, "center_button"))
        top = w.topbar
        self.assertTrue(self.pills(top, "◎ 扫图"))
        self.assertTrue(self.pills(top, "↗"))
        self.assertIs(w.lan_button.master, w.tools)
        self.assertIsNotNone(w.lan_button.icon_image)
        self.assertIsNotNone(w.recenter_button.icon_image)
        self.assertTrue(self.pills(top, "?"))
        self.assertTrue(self.pills(top, "☀"))
        self.assertFalse(self.pills(w.settings_tab, "📱 开启手机同步"))
        self.assertFalse(self.pills(w.settings_tab, "☀ 切换到浅色"))

        # 默认展开窗口高度应能容纳全部设置项，不出现裁剪
        needed_h = (max(w.topbar.winfo_reqheight(), 38) + w.top_sep.winfo_reqheight()
                    + w.status_bar.winfo_reqheight() + w.tab_bar.winfo_reqheight()
                    + w.settings_body.winfo_reqheight() + 12)
        default_h = int(re.match(r"\d+x(\d+)", w.expanded_geometry).group(1))
        self.assertGreaterEqual(default_h, needed_h)

        # 全方向边缘调整大小（8 个方向与光标映射）
        w.root.geometry("980x760+100+100")
        w.root.update_idletasks()
        bx, by = w.root.winfo_rootx(), w.root.winfo_rooty()
        bw, bh = w.root.winfo_width(), w.root.winfo_height()
        for dx, dy, expected_dirs, expected_cursor in (
            (1, bh // 2, (True, False, False, False), "size_we"),
            (bw - 1, bh // 2, (False, True, False, False), "size_we"),
            (bw // 2, 1, (False, False, True, False), "size_ns"),
            (bw // 2, bh - 1, (False, False, False, True), "size_ns"),
            (1, 1, (True, False, True, False), "size_nw_se"),
            (bw - 1, 1, (False, True, True, False), "size_ne_sw"),
            (1, bh - 1, (True, False, False, True), "size_ne_sw"),
            (bw - 1, bh - 1, (False, True, False, True), "size_nw_se"),
        ):
            dirs = w._edge_dirs(bx + dx, by + dy, w.root)
            self.assertEqual(dirs, expected_dirs)
            self.assertEqual(w._edge_cursor(dirs), expected_cursor)
        self.assertEqual(w._edge_press(SimpleNamespace(x_root=bx + 1, y_root=by + 1, widget=w.root)), "break")
        self.assertEqual(w._edge_drag(SimpleNamespace(x_root=bx - 19, y_root=by - 29, widget=w.root)), "break")
        self.assertEqual(w.expanded_geometry, f"{bw + 20}x{bh + 30}+{w.root.winfo_x() - 20}+{w.root.winfo_y() - 30}")
        self.assertEqual(w._edge_release(SimpleNamespace(x_root=bx + 40, y_root=by + 40, widget=w.root)), "break")
        self.assertIsNone(w._win_resize)

        toolbar = (w.sidebar_button, w.sweep_button, w.follow_button,
                   w.recenter_button.master, w.tools, w.chip, w.win_controls)
        for width in (480, 1176):
            self.root.geometry(f"{width}x650-30+80")
            self.root.update_idletasks()
            self.dispatch(top, "<Configure>", width=width)
            rows = {str(widget.pack_info()["in"]) for widget in toolbar}
            self.assertEqual(len(rows) == 1, width == 1176,
                             [(str(widget), widget.winfo_reqwidth()) for widget in toolbar])

        # 自动跨区域识别（无需手动下拉/按钮切换）
        self.emit(("frame", (w.generation, Fix("xll", 4000, 4000, 1.7, .8, .2), "已定位", 4, 5, 0)))
        self.assertEqual(w.region, "xll")
        self.press(w.sidebar_button)
        self.assertFalse(w.sidebar.winfo_manager())
        self.press(w.sidebar_button)
        self.assertEqual(w.sidebar.winfo_manager(), "pack")
        self.press(w.follow_button)
        self.assertFalse(w.follow)
        self.press(w.recenter_button)
        self.assertTrue(w.follow)
        self.assertLess(w.sweep_button.winfo_x(), w.follow_button.winfo_x())
        zoom = w.view_zoom()
        self.click(top, "+")
        self.assertGreater(w.view_zoom(), zoom)
        self.click(top, "−")
        self.assertAlmostEqual(w.view_zoom(), zoom)

        # 切换到紧凑小窗态，测试右上角工具条的缩放/移动/展开 4 个按键
        self.locate()
        with patch.object(overlay.capture, "window_client", return_value=None):
            self.press(w.compact_button)
            self.assertEqual(w.mode, "compact")
            self.assertFalse(w.topbar.winfo_manager())
            self.assertFalse(w.sidebar.winfo_manager())
            w.overlay.handle.show_at.assert_called()

            zoom_before = w.overlay.settings["zoom"]
            w.overlay.handle.pending_actions.extend(("zoom_in", "zoom_out", "edit"))
            self.emit()
            self.assertAlmostEqual(w.overlay.settings["zoom"], zoom_before)
            self.assertTrue(w.overlay.editing)
            w.overlay.handle.pending_actions.append("edit")
            self.emit()
            self.assertFalse(w.overlay.editing)
            w.overlay.handle.pending_actions.append("expand")
            self.emit()
            self.assertEqual(w.mode, "expanded")
            self.assertEqual(w.topbar.winfo_manager(), "pack")
            w.overlay.handle.hide.assert_called()

            # 热键切换 展开 <-> 小窗
            w.hotkey.events.put("toggle")
            self.emit()
            self.assertEqual(w.mode, "compact")
            w.hotkey.events.put("toggle")
            self.emit()
            self.assertEqual(w.mode, "expanded")

        # 侧栏「设置」页完整操作
        self.select(w.tab_bar, "settings")
        cfg = w.overlay.settings
        self.assertEqual((cfg["x"], cfg["y"], cfg["w"], cfg["h"]), (1.0, 0.0, 600, 600))
        self.assertEqual(cfg["hotkey"], "Ctrl+M")
        self.assertEqual((cfg["auto_switch_hotkey"], cfg["auto_sprint_hotkey"]), ("", ""))
        self.assertEqual(len(self.pills(w.settings_tab, "未设置")), 2)
        with patch.object(overlay.capture, "window_client", return_value=None):
            self.press(w.overlay_edit)
            self.assertEqual((w.mode, w.overlay.editing), ("compact", True))
            self.assertEqual(w.overlay.rect[1:], (0, 600, 600))
            w.on_handle_action("edit")  # 点 ✓ 锁定
            self.assertEqual((w.mode, w.overlay.editing), ("compact", False))
            w.on_handle_action("expand")  # 再点 ⤢ 展开
            self.assertEqual(w.mode, "expanded")

        before_zoom, before_opacity = cfg["zoom"], cfg["opacity"]
        self.click(w.settings_tab, "−")
        self.click(w.settings_tab, "−", 1)
        self.assertLess(cfg["zoom"], before_zoom)
        self.assertLess(cfg["opacity"], before_opacity)
        self.click(w.settings_tab, "+")
        self.click(w.settings_tab, "+", 1)
        self.assertAlmostEqual(cfg["zoom"], before_zoom)
        self.assertEqual(cfg["opacity"], before_opacity)

        for setting, button in (("exclude_capture", w.overlay_exclude_button),
                                ("hotkey_footer", w.hotkey_footer_button),
                                ("expanded_topmost", w.topmost_button)):
            before = cfg[setting]
            self.press(button)
            self.assertNotEqual(cfg[setting], before)

        # 「恢复默认设置」重置全部悬浮小窗设置但保留快捷键
        cfg["x"], cfg["y"], cfg["w"], cfg["h"] = 0.2, 0.3, 320, 320
        cfg["desktop_x"], cfg["desktop_y"] = 120, 140
        cfg["zoom"], cfg["opacity"] = 1.25, 0.55
        w.store.data["zooms"]["overlay"]["xysg"] = 1.25
        self.click(w.settings_tab, "恢复默认设置")
        defaults = overlay_defaults()
        for key in ("x", "y", "w", "h", "desktop_x", "desktop_y",
                    "opacity", "zoom", "exclude_capture", "hotkey_footer", "expanded_topmost"):
            self.assertEqual(cfg[key], defaults[key], key)
        self.assertEqual(w.store.data["zooms"]["overlay"], {})

        # 路线页不再显示多余的「关闭」按钮
        self.select(w.tab_bar, "routes")
        self.assertFalse(self.pills(w.routes_tab, "关闭"))
        self.select(w.tab_bar, "settings")

        self.press(w.keep_swept_pins_btn)
        self.assertFalse(w.sweep.keep_swept_pins)
        self.press(w.keep_swept_pins_btn)
        self.assertTrue(w.sweep.keep_swept_pins)

        btn = w.hotkey_control("hotkey")[0][0]
        self.press(btn)
        self.assertEqual(self.key("k", ord("K"), 0x20004), "break")
        self.assertEqual((btn.label, cfg["hotkey"], w.hotkey.combo), ("Ctrl+Alt+K",) * 3)
        self.press(btn)
        self.key("X", ord("X"), 0x20004)
        self.assertEqual(w.overlay_key_notice.get(), "快捷键被占用")
        # 展开/小窗快捷键不可清空
        self.press(btn)
        self.key("Delete")
        self.assertEqual(w.overlay_key_notice.get(), "展开/小窗快捷键不可清空")
        self.press(btn)
        self.key("Escape")
        self.assertIsNone(w.hotkey_capture)

        # 自定义自动切人/自动冲刺快捷键（默认未设置，可绑定与清空）
        sw_btn = w.hotkey_control("auto_switch_hotkey")[0][0]
        sp_btn = w.hotkey_control("auto_sprint_hotkey")[0][0]
        self.assertEqual((sw_btn.label, sp_btn.label), ("未设置", "未设置"))
        self.press(sw_btn)
        self.key("a", ord("A"), 0x20004)
        self.assertEqual((sw_btn.label, cfg["auto_switch_hotkey"], w.switch_hotkey.combo), ("Ctrl+Alt+A",) * 3)
        # 冲突提示：自动冲刺不能绑与自动切人相同的键
        self.press(sp_btn)
        self.key("a", ord("A"), 0x20004)
        self.assertEqual(w.overlay_key_notice.get(), "快捷键被占用")
        # 为自动冲刺绑定可用快捷键
        self.press(sp_btn)
        self.key("b", ord("B"), 0x20004)
        self.assertEqual((sp_btn.label, cfg["auto_sprint_hotkey"], w.sprint_hotkey.combo), ("Ctrl+Alt+B",) * 3)
        # 按 Delete 清空
        self.press(sp_btn)
        self.key("Delete")
        self.assertEqual((sp_btn.label, cfg["auto_sprint_hotkey"], w.sprint_hotkey.combo), ("未设置", "", None))

        self.press(w.theme_button)
        self.assertEqual(C.name, "light")
        self.assertEqual(w.theme_button.label, "☾")
        self.assertIn("深色", w.theme_button.tip)
        self.assertEqual(w.settings_body.cget("bg"), C.PANEL)
        self.press(w.theme_button)
        self.assertEqual(C.name, "dark")
        self.assertEqual(w.theme_button.label, "☀")
        self.assertIn("浅色", w.theme_button.tip)

        # 顶栏「⤡ 小窗」按钮 tooltip 生命周期
        tip = w.compact_button
        self.dispatch(tip, "<Enter>")
        self.assertIsNotNone(tip.tip_job)
        tip.after_cancel(tip.tip_job)
        tip.show_tip()
        self.assertEqual(tip.tip_label.cget("bg"), C.FIELD)
        w.toggle_theme()
        self.assertEqual(tip.tip_label.cget("bg"), C.FIELD)
        w.toggle_theme()
        self.dispatch(tip, "<Leave>")
        self.assertIsNone(tip.tip_job)

    def test_sidebar_sweep_layers_detail_and_catch_gallery(self):
        w = self.win
        self.load_point()
        self.locate()

        w.select_point(POINT)
        self.assertEqual(w.selected, POINT)
        self.assertFalse(hasattr(w, "done_button"))

        # 验证点位保留奇波扫图与传送点分类，不含宝箱等无关分类
        if (mapdata.ROOT / "maps" / "poi" / "tc-100000.js").is_file():
            loaded = POIIndex.load("xysg")
            self.assertGreater(len(loaded.points), 0)
            self.assertNotIn("宝箱", loaded.categories)
            self.assertIn("传送设施", loaded.categories)

        self.select(w.tab_bar, "sweep")
        w.root.update_idletasks()
        self.assertEqual(w.catch_screenshot_btn.pack_info()["side"], "left")
        self.assertEqual(w.catch_screenshot_btn.pack_info()["padx"], 0)
        self.assertEqual(w.auto_switch_btn.pack_info()["side"], "left")
        self.assertEqual(w.auto_switch_btn.pack_info()["padx"], 0)
        siblings = w.catch_screenshot_btn.master.pack_slaves()
        self.assertLess(siblings.index(w.catch_screenshot_btn), siblings.index(w.catch_gallery_btn))
        self.press(w.sweep_toggle_btn)
        self.assertTrue(w.sweep.enabled)
        self.assertTrue(self.worker.sweep_active.is_set())
        self.emit(("mount_state", MountState(True, True)))
        self.assertEqual(w.mount_state_text.get(), "骑乘·冲刺就绪")
        self.assertEqual({p.id for p in w.visible_pins(REGION, (FIX.x, FIX.y), 1.0, 800, 800)},
                         {"smoke", "k1"})
        # 关闭「保留已扫过区域奇波标记」后，已覆盖的 POINT 与 KIBO_POINT 不再显示在地图标记中
        w.toggle_keep_swept_pins()
        self.assertFalse(w.sweep.keep_swept_pins)
        self.assertEqual(w.visible_pins(REGION, (FIX.x, FIX.y), 1.0, 800, 800), [])
        w.toggle_keep_swept_pins()
        self.assertTrue(w.sweep.keep_swept_pins)
        self.assertEqual({p.id for p in w.visible_pins(REGION, (FIX.x, FIX.y), 1.0, 800, 800)},
                         {"smoke", "k1"})
        # 传送点即使关闭「保留已扫过区域奇波标记」也始终可见
        tp_point = Point("tp1", "测试传送点", "传送设施", FIX.x, FIX.y)
        self.emit(("pois", {REGION: POIIndex([POINT, KIBO_POINT, tp_point])}))
        w.toggle_keep_swept_pins()
        self.assertEqual([p.id for p in w.visible_pins(REGION, (FIX.x, FIX.y), 1.0, 800, 800)], ["tp1"])
        w.toggle_keep_swept_pins()
        self.load_point()
        self.press(w.auto_switch_btn)
        self.assertTrue(w.sweep.auto_switch)
        self.press(w.auto_sprint_btn)
        self.assertTrue(w.sweep.auto_sprint)
        w.switch_hotkey.events.put("toggle")
        w.sprint_hotkey.events.put("toggle")
        self.emit()
        self.assertFalse(w.sweep.auto_switch)
        self.assertFalse(w.sweep.auto_sprint)

        self.emit(("catch_frame", (CatchFrame(True, True, prefix="星彩", name="星彩幼崽", shiny=True), None)))
        self.assertEqual(w.sweep.catch_summary()["total"], 1)
        self.click(w.sweep_tab, "+ 异色")
        self.assertEqual(w.sweep.catch_summary()["total"], 2)
        self.click(w.sweep_tab, "撤销")
        self.assertEqual(w.sweep.catch_summary()["total"], 1)

        self.press(w.catch_gallery_btn)
        self.assertIsNotNone(w.catch_gallery)
        self.assertTrue(w.catch_gallery.winfo_exists())
        w.catch_gallery.destroy()

        with patch.object(ui.messagebox, "askyesno", return_value=True):
            self.press(w.sweep_clear_btn)
        self.assertFalse(w.sweep.strokes.get(REGION))

        # 侧栏「路线」页签：切换预设、开关加餐与显隐、点击分段跳转、区域预览
        self.select(w.tab_bar, "routes")
        self.assertEqual(w.current_tab, "routes")
        self.press(w._route_preset_btns["fls_simple"])
        self.assertEqual(w.route_state()["selected"]["fls"], "fls_simple")
        self.assertEqual(len(w.route_list.rows), 17)
        self.press(w.route_optional_btn)
        self.assertFalse(w.route_state()["show_optional"])
        self.assertEqual(len(w.route_list.rows), 15)
        self.press(w.route_optional_btn)
        self.assertTrue(w.route_state()["show_optional"])
        w.on_route_segment_click(0)
        self.assertEqual(w.selected_route_segment, "fls_simple_1")
        # 直接点击行右侧的开关切换单段路线显隐（不依赖上方「隐藏所选」按钮）
        w.root.update_idletasks()
        toggle_x = max(10, w.route_list.canvas.winfo_width() - 20)
        self.dispatch(w.route_list.canvas, "<Button-1>", x=toggle_x, y=12)
        self.assertIn("fls_simple_1", w.route_state()["hidden"])
        self.dispatch(w.route_list.canvas, "<Button-1>", x=toggle_x, y=12)
        self.assertNotIn("fls_simple_1", w.route_state()["hidden"])
        self.press(w.route_seg_toggle_btn)
        self.assertIn("fls_simple_1", w.route_state()["hidden"])
        self.press(w.route_show_all_btn)
        self.assertNotIn("fls_simple_1", w.route_state()["hidden"])
        self.press(w.route_vis_btn)
        self.assertFalse(w.route_state()["visible"])
        self.press(w.route_vis_btn)
        self.assertTrue(w.route_state()["visible"])
        w.fit_active_route()
        self.press(w.route_region_btns["xysg"])
        self.assertEqual(w.region, "xysg")
        self.press(w._route_preset_btns["xysg_butterfly"])
        self.assertEqual(w.route_state()["selected"]["xysg"], "xysg_butterfly")
        self.press(w.route_region_btns["fls"])
        self.select(w.tab_bar, "sweep")

        c = w.canvas
        item = c.create_rectangle(2, 35, 25, 65, fill=C.ACCENT)
        w.pin_items[item] = POINT
        hover = SimpleNamespace(x=4, y=40)
        w.hover(hover)
        self.assertEqual(c.itemcget(w.tooltip, "state"), "normal")
        w.press(hover)
        self.assertEqual(c.itemcget(w.tooltip, "state"), "hidden")
        w.hover(hover)
        self.dispatch(c, "<Leave>")
        self.assertEqual(c.itemcget(w.tooltip, "state"), "hidden")
        w.release(hover)
        self.assertEqual(w.selected, POINT)

    def test_loading_worker_lan_assets_minimize_and_shutdown(self):
        w = self.win
        self.load_point()
        self.locate()
        self.press(w.lan_button)
        self.assertEqual(w.lan_panel.winfo_manager(), "place")
        self.press(w.lan_toggle_button)
        self.emit()
        server = w.lan
        self.assertTrue(w.store.data["lan"]["enabled"])
        self.assertTrue(w.lan_button.on)
        self.assertEqual(w.lan_button.label, "")
        server.clients = 1
        self.emit()
        self.assertEqual(w.lan_button.label, "1")
        server.publish_state.assert_called()
        server.publish_sweep.assert_called()
        qr = next(child for row in w.lan_links.winfo_children() for child in row.winfo_children()
                  if isinstance(child, tk.Canvas) and not isinstance(child, widgets.Pill))
        for _ in range(2):
            self.press(w.theme_button)
            self.assertEqual(qr.winfo_rgb(qr.cget("bg")), (65535,) * 3)

        # 顶栏「?」使用说明与刷新机制弹窗 + 作者主页与仓库链接跳转
        self.assertEqual(w.root.title(), "蓝原更好的地图 · 一网打尽")
        self.assertEqual(help_dialog.VERSION, "1.1")
        self.press(w.help_button)
        self.assertIsNotNone(w.help_dialog)
        self.assertTrue(w.help_dialog.winfo_exists())
        w._open_guide_author()
        help_dialog.webbrowser.open.assert_called_with("https://space.bilibili.com/108344724")
        w._open_route_source()
        help_dialog.webbrowser.open.assert_called_with("https://www.bilibili.com/video/BV1Db1rzeEpw/")
        w._open_repo_url()
        help_dialog.webbrowser.open.assert_called_with(help_dialog.REPO_URL)
        w._open_upstream_url()
        help_dialog.webbrowser.open.assert_called_with(help_dialog.UPSTREAM_URL)
        w._close_help_dialog()
        self.assertIsNone(w.help_dialog)
        with patch.object(w.root, "clipboard_clear"), patch.object(w.root, "clipboard_append") as clipboard:
            self.click(w.lan_links, "复制")
        clipboard.assert_called_once_with(server.urls()[0])
        server.sweep_actions.put((REGION, "toggle"))
        self.emit()
        self.assertTrue(w.sweep.enabled)
        w.press(SimpleNamespace(x=10, y=10))
        self.assertFalse(w.lan_panel.winfo_manager())

        self.assertFalse(hasattr(w, "catch_screenshot_settings_btn"))
        self.assertFalse(hasattr(w, "settings_assets_btn"))
        self.assertFalse(hasattr(w, "assets_card"))
        self.assertFalse(hasattr(w, "assets_offer"))
        self.press(w.lan_button)
        self.assertEqual(w.lan_panel.winfo_manager(), "place")
        self.press(w.lan_toggle_button)
        self.assertTrue(server.stopped)
        self.assertFalse(w.store.data["lan"]["enabled"])
        self.assertFalse(w.lan_button.on)
        self.assertEqual(w.lan_button.label, "")

        self.emit(("loading", "正在准备地图"))
        self.assertEqual(w.loading_card.winfo_manager(), "place")
        self.assertFalse(w.loading_retry.winfo_manager())
        self.emit(("loading", "地图文件读取失败：测试"))
        self.press(w.loading_retry)
        self.assertTrue(self.worker.map_retry.is_set())
        self.emit(("loading", None))
        self.assertFalse(w.loading_card.winfo_manager())

        # 最小化及热键唤醒恢复
        self.press(w.min_button)
        self.assertTrue(w.overlay.minimized)
        w.hotkey.events.put("toggle")
        self.emit()
        self.assertFalse(w.overlay.minimized)
        self.assertEqual(w.mode, "expanded")

        w.request_draw()
        pending = (w.poll_timer, w.draw_timer, w.save_pending, w.hotkey_hint_timer)
        self.assertTrue(all(pending))
        w.close()
        self.closed = True
        self.assertTrue(self.worker.stop.is_set())
        self.assertTrue(config.PATH.is_file())
        self.assertTrue(set(pending).isdisjoint(self.root.tk.splitlist(self.root.tk.call("after", "info"))))

    @unittest.skipUnless(all(path.is_file() for level in mapdata.LEVELS
                             for path in mapdata.cache_paths(CACHE, REGION, level)),
                         "缺少只读地图缓存")
    def test_read_only_map_and_render(self):
        w = self.win
        data = mapdata.MapData.__new__(mapdata.MapData)
        data.region, data.cache = REGION, CACHE
        data.tiles = self.temp / "no-source-tiles"
        data._load_cache()
        self.locate()
        self.emit(("maps", {REGION: data}))
        self.assertIs(w.maps[REGION], data)
        with patch.object(w.canvas, "winfo_width", return_value=320), \
             patch.object(w.canvas, "winfo_height", return_value=240):
            w.draw()
        self.assertTrue(w.canvas.itemcget(w.map_item, "image"))

    def test_admin_detection_reminder_and_elevated_restart(self):
        w = self.win
        self.assertFalse(w.is_admin)
        self.assertIsNotNone(w.admin_restart_btn)
        self.assertEqual(w.admin_restart_btn.label, "一键重启")
        self.assertEqual(w.admin_status_var.get(), "如需使用，请以管理员身份运行")

        with patch("bsm.sweep_panel.is_elevated_mismatch", return_value=False):
            self.press(w.auto_switch_btn)
        self.assertTrue(w.sweep.auto_switch)
        self.assertEqual(w.admin_status_var.get(), "如需使用，请以管理员身份运行")
        self.assertIn("管理员", w.status.get())

        # 检测到游戏为管理员运行：状态栏/卡片/横幅/小窗同时告警
        w.overlay_snapshot = (99999, (0, 0, 1920, 1080), None)
        w.elevated_warn_checked = 0.0
        with patch("bsm.sweep_panel.is_elevated_mismatch", return_value=True):
            self.emit()
        self.assertTrue(w.elevated_mismatch)
        self.assertTrue(w.has_admin_auto_warning())
        self.assertEqual(w.admin_status_var.get(), "如需使用，请以管理员身份运行")
        self.assertIn("一键重启", w.overlay_notice.get())

        # 切换浅色/深色主题不报错
        self.press(w.theme_button)
        self.press(w.theme_button)

        # 取消 UAC 不关闭窗口并给出提示
        with patch("bsm.sweep_panel.launch_as_admin", return_value=False):
            self.press(w.admin_restart_btn)
        self.assertIn("UAC", w.status.get())

        # 管理员启动时显示正向状态，不显示重启按钮
        root2 = tk.Tk()
        root2.withdraw()
        self.addCleanup(root2.destroy)
        worker2 = LiveWorker(5, REGION)
        with patch.object(ui, "is_process_admin", return_value=True), \
             patch.object(ui, "UserStore", lambda: UserStore(self.temp / "admin_user.json")), \
             patch.object(ui, "dark_title"), patch.object(ui, "ancestor"):
            w2 = ui.MapWindow(root2, config.load(), worker2, FakeLan,
                              FakeHotkey(), FakeHotkey(), FakeHotkey())
            self.addCleanup(w2.cancel_timers, SimpleNamespace(widget=root2))
        self.assertTrue(w2.is_admin)
        self.assertIsNone(w2.admin_restart_btn)
        self.assertIn("已以管理员运行", w2.admin_status_var.get())

    def test_autoswitch_decoupled_from_fix_and_fast_poll_when_minimized(self):
        w = self.win
        sent = []
        w.autoswitch.sender = lambda k: sent.append(k) or True
        w.autoswitch.key_reader = lambda vk: False
        w.autosprint.sender = lambda: sent.append("shift") or True
        w.autosprint.key_reader = lambda vk: False
        w.sweep.set_enabled(True)
        w.sweep.set_auto_switch(True)
        w.sweep.set_auto_sprint(True)
        w.overlay_snapshot = (4242, (0, 0, 1920, 1080), None)
        w.fix = None  # 未定位 / 失跟场景下只要骑乘且游戏前台仍应触发自动切人与冲刺
        w.mount_state = MountState(True, True)
        with patch("bsm.sweep_panel.is_window_foreground", return_value=True):
            w.poll_sweep(10.0)
            w.poll_sweep(12.9)
        self.assertIn("shift", sent)
        self.assertIn("1", sent)
        # 最小化期间开启自动切人/冲刺仍维持 40ms 轮询
        w.overlay.minimized = True
        self.assertEqual(w._next_poll_ms(False), 40)
        w.sweep.set_auto_switch(False)
        w.sweep.set_auto_sprint(False)
        self.assertEqual(w._next_poll_ms(False), 200)
