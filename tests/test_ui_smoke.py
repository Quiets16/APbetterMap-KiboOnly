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
        stack.enter_context(patch("bsm.theme.detect_windows_theme", return_value="dark"))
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
        self.assertFalse(w.root.overrideredirect())
        self.assertFalse(hasattr(w, "min_button"))
        self.assertFalse(hasattr(w, "close_button"))
        self.assertTrue(self.pills(top, "扫图"))
        self.assertIsNotNone(w.compact_button.icon_image)
        self.assertIs(w.lan_button.master, w.tools)
        self.assertIsNotNone(w.lan_button.icon_image)
        self.assertFalse(hasattr(w, "recenter_button"))
        self.assertIsNotNone(w.follow_button.icon_image)
        self.assertIsNotNone(w.help_button.icon_image)
        self.assertIsNotNone(w.theme_button.icon_image)
        self.assertIs(w.chip.master, w.status_row)
        self.assertTrue(hasattr(w, "check_update_button"))
        self.assertTrue(hasattr(w, "feedback_button"))
        self.assertFalse(self.pills(w.settings_tab, "📱 开启手机同步"))
        self.assertFalse(self.pills(w.settings_tab, "☀ 切换到浅色"))

        # 默认展开窗口高度应能容纳全部设置项，不出现裁剪
        needed_h = (max(w.topbar.winfo_reqheight(), 38) + w.top_sep.winfo_reqheight()
                    + w.status_bar.winfo_reqheight() + w.tab_bar.winfo_reqheight()
                    + w.settings_body.winfo_reqheight() + 12)
        default_h = int(re.match(r"\d+x(\d+)", w.expanded_geometry).group(1))
        self.assertGreaterEqual(default_h, needed_h)

        # 侧栏分割线可拖动调宽并按上下限钳位持久化
        w.root.geometry("1020x760+100+100")
        w.root.update_idletasks()
        w._start_sidebar_resize(SimpleNamespace(x_root=324))
        w._drag_sidebar_resize(SimpleNamespace(x_root=404))
        w._end_sidebar_resize(None)
        self.assertGreaterEqual(w.sidebar_width, 324)
        self.assertEqual(w.store.data["sidebar_width"], w.sidebar_width)
        w._apply_sidebar_width(9999)
        self.assertLessEqual(w.sidebar_width, 480)
        w._apply_sidebar_width(50)
        self.assertEqual(w.sidebar_width, 260)

        toolbar = (w.sidebar_button, w.sweep_button, w.follow_button,
                   w.zoom_in_button.master, w.tools, w.win_controls)
        for width in (320, 1176):
            self.root.geometry(f"{width}x650-30+80")
            self.root.update_idletasks()
            self.dispatch(top, "<Configure>", width=width)
            rows = {str(widget.pack_info()["in"]) for widget in toolbar}
            self.assertEqual(len(rows) == 1, width == 1176,
                             [(str(widget), widget.winfo_reqwidth()) for widget in toolbar])

        # 自动跨区域识别（无需手动下拉/按钮切换）
        self.emit(("frame", (w.generation, Fix("fls", 4000, 4000, 1.7, .8, .2), "已定位", 4, 5, 0)))
        self.assertEqual(w.region, "fls")
        self.press(w.sidebar_button)
        self.assertFalse(w.sidebar.winfo_manager())
        self.press(w.sidebar_button)
        self.assertEqual(w.sidebar.winfo_manager(), "pack")
        # 合并后的定位/跟随智能合一状态机：居中跟随时点一次解除跟随，再点回到定位并恢复跟随
        self.press(w.follow_button)
        self.assertFalse(w.follow)
        self.assertEqual(w.follow_button.label, "定位")
        self.press(w.follow_button)
        self.assertTrue(w.follow)
        self.assertEqual(w.follow_button.label, "跟随中")
        # 定位丢失时保留最后定位坐标，不绘灰化角色标记；切区或拖走后点击合并按钮直接切回并居中
        self.emit(("frame", (w.generation, None, "小地图不可见", 4, 5, None)))
        self.assertEqual(w.canvas.itemcget(w.player, "state"), "hidden")
        w.set_region("xysg")
        w.center = (1000.0, 1000.0)
        self.press(w.follow_button)
        self.assertEqual(w.region, "fls")
        self.assertAlmostEqual(w.center[0], 4000.0, delta=2.0)
        self.assertAlmostEqual(w.center[1], 4000.0, delta=2.0)
        self.assertTrue(w.follow)
        self.assertLess(w.sweep_button.winfo_x(), w.follow_button.winfo_x())
        zoom = w.view_zoom()
        self.press(w.zoom_in_button)
        self.assertGreater(w.view_zoom(), zoom)
        self.press(w.zoom_out_button)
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

        self.assertFalse(w.sweep.keep_swept_pins)
        self.press(w.keep_swept_pins_btn)
        self.assertTrue(w.sweep.keep_swept_pins)
        self.press(w.keep_swept_pins_btn)
        self.assertFalse(w.sweep.keep_swept_pins)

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

        # 自定义自动切人/自动冲刺快捷键（默认未设置，直接按单键或 Ctrl+Alt 均自动固定为 Ctrl+Alt+<键>）
        sw_btn = w.hotkey_control("auto_switch_hotkey")[0][0]
        sp_btn = w.hotkey_control("auto_sprint_hotkey")[0][0]
        self.assertEqual((sw_btn.label, sp_btn.label), ("未设置", "未设置"))
        self.press(sw_btn)
        self.key("a", ord("A"), 0)
        self.assertEqual((sw_btn.label, cfg["auto_switch_hotkey"], w.switch_hotkey.combo), ("Ctrl+Alt+A",) * 3)
        # 冲突提示：自动冲刺不能绑与自动切人相同的键
        self.press(sp_btn)
        self.key("a", ord("A"), 0x20004)
        self.assertEqual(w.overlay_key_notice.get(), "快捷键被占用")
        # 为自动冲刺绑定可用快捷键（按单键 B 也自动存为 Ctrl+Alt+B）
        self.press(sp_btn)
        self.key("b", ord("B"), 0)
        self.assertEqual((sp_btn.label, cfg["auto_sprint_hotkey"], w.sprint_hotkey.combo), ("Ctrl+Alt+B",) * 3)
        # 按 Delete 清空
        self.press(sp_btn)
        self.key("Delete")
        self.assertEqual((sp_btn.label, cfg["auto_sprint_hotkey"], w.sprint_hotkey.combo), ("未设置", "", None))

        self.press(w.theme_button)
        self.assertEqual(C.name, "light")
        self.assertIsNotNone(w.theme_button.icon_image)
        self.assertIn("深色", w.theme_button.tip)
        self.assertEqual(w.settings_body.cget("bg"), C.PANEL)
        self.press(w.theme_button)
        self.assertEqual(C.name, "dark")
        self.assertIsNotNone(w.theme_button.icon_image)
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
        # 默认关闭「保留已扫过区域奇波标记」：已覆盖的 POINT 与 KIBO_POINT 自动隐藏
        self.assertFalse(w.sweep.keep_swept_pins)
        self.assertEqual(w.visible_pins(REGION, (FIX.x, FIX.y), 1.0, 800, 800), [])
        # 开启「保留已扫过区域奇波标记」后重新显示
        w.toggle_keep_swept_pins()
        self.assertTrue(w.sweep.keep_swept_pins)
        self.assertEqual({p.id for p in w.visible_pins(REGION, (FIX.x, FIX.y), 1.0, 800, 800)},
                         {"smoke", "k1"})
        # 关闭后传送点仍始终可见
        tp_point = Point("tp1", "测试传送点", "传送设施", FIX.x, FIX.y)
        self.emit(("pois", {REGION: POIIndex([POINT, KIBO_POINT, tp_point])}))
        w.toggle_keep_swept_pins()
        self.assertFalse(w.sweep.keep_swept_pins)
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

        # 结算页连发两帧静止或提前退出（秒点跳过）均能保底落盘
        self.emit(("catch_frame", (CatchFrame(True, True, prefix="星彩", name="星彩幼崽", shiny=True,
                                              strong_anchor=True, frame_diff=1.0), None)))
        self.emit(("catch_clear", None))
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
        self.assertEqual(w.root.title(), f"蓝原更好的地图 · 一网打尽 v{help_dialog.VERSION}")
        self.assertEqual(help_dialog.VERSION, "1.4.1")
        # 扫图已扫过范围高亮显示开关（默认关闭，扫图栏与设置页双向同步）
        self.assertFalse(w.sweep.highlight_mask)
        self.press(w.sweep_highlight_pill)
        self.assertTrue(w.sweep.highlight_mask)
        self.assertTrue(w.sweep_highlight_pill.on)
        self.assertTrue(w.sweep_highlight_mask_btn.on)
        self.press(w.sweep_highlight_mask_btn)
        self.assertFalse(w.sweep.highlight_mask)
        self.assertFalse(w.sweep_highlight_pill.on)
        self.assertFalse(w.sweep_highlight_mask_btn.on)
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

        # 最小化及热键唤醒恢复（展开态采用 Windows 原生最小化按钮）
        w.minimize_window()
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

    def test_v121_pause_switch_ui_t_dismount_undo_clear_hud_reasons_and_multi_qr(self):
        w = self.win
        # 1) Hold-key pause toggle syncs with autoswitch.hold_keys
        self.assertTrue(w.sweep.pause_switch_on_hold)
        self.assertEqual(w.autoswitch.hold_keys, (0x20, 0x11))
        self.press(w.pause_switch_btn)
        self.assertFalse(w.sweep.pause_switch_on_hold)
        self.assertEqual(w.autoswitch.hold_keys, ())
        self.press(w.pause_switch_btn)
        self.assertTrue(w.sweep.pause_switch_on_hold)
        self.assertEqual(w.autoswitch.hold_keys, (0x20, 0x11))

        # 2) Clear region + undo clear button
        self.locate()
        w.sweep.set_enabled(True)
        w.sweep.record(REGION, FIX.x, FIX.y, scan_triggered=True)
        with patch.object(ui.messagebox, "askyesno", return_value=True):
            self.press(w.sweep_clear_btn)
        self.assertFalse(w.sweep.strokes.get(REGION))
        self.assertTrue(w.sweep.can_undo_clear(REGION))
        self.press(w.sweep_undo_clear_btn)
        self.assertTrue(w.sweep.strokes.get(REGION))

        # 3) Pressing T immediately clears mount_state and blocks stale queued mounted event
        from time import perf_counter
        w.mount_state = MountState(True, True)
        w.overlay_snapshot = (4242, (0, 0, 1920, 1080), None)
        w.dismount_watcher.key_reader = lambda vk: vk == 0x54
        with patch("bsm.sweep_panel.is_window_foreground", return_value=True):
            w.poll_sweep(perf_counter())
        self.assertEqual(w.mount_state, MountState(False, False))
        self.assertTrue(self.worker._dismount_event.is_set())
        # Queued mounted event arriving inside guard window is dropped
        w.dismount_watcher.key_reader = lambda vk: False
        self.emit(("mount_state", MountState(True, True)))
        self.assertEqual(w.mount_state, MountState(False, False))

        # 4) Teleport > 250m breaks trail; HUD shows specific unlocated reason
        self.emit(("frame", (w.generation, Fix(REGION, FIX.x + 20, FIX.y, 1.7, .8, .2), "已定位", 4, 5, 90)))
        self.assertGreaterEqual(len(w.trail), 2)
        self.emit(("frame", (w.generation, Fix(REGION, FIX.x + 3000, FIX.y, 1.7, .8, .2), "已定位", 4, 5, 90)))
        self.assertEqual(len(w.trail), 1)
        self.emit(("frame", (w.generation, None, "未找到游戏", 4, 5, None)))
        self.assertEqual(w._hud_loc_text(), "未找到游戏")
        self.emit(("status", "正在校准小地图"))
        self.assertEqual(w._hud_loc_text(), "正在校准小地图")

        # 5) Multi-URL LAN panel switches QR cleanly
        urls = ("http://192.168.1.10:8765/?k=abcdefghijkl", "http://10.0.0.2:8765/?k=abcdefghijkl")
        w.show_lan_links(urls)
        self.assertEqual(w.lan_qr_url, urls[0])
        self.assertEqual(len(w._lan_qr_buttons), 2)
        w.select_lan_qr(urls[1])
        self.assertEqual(w.lan_qr_url, urls[1])
        self.assertTrue(w._lan_qr_buttons[urls[1]].on)
        self.assertFalse(w._lan_qr_buttons[urls[0]].on)

    def test_win11_fluent_hud_mount_bottom_chip_picker_tooltip_and_gallery_recolor(self):
        w = self.win
        self.load_point()
        self.locate()

        # 1) 小窗上方信息：无背景框，扫图未开启时显示「扫图未开启」且不显示骑乘；开启扫图后实时显示骑乘与冲刺状态
        w.sweep.set_enabled(False)
        w.mount_state = MountState(True, True)
        # 移动并锁定悬浮小窗后，展开再切回小窗仍保留上次移动后的位置与尺寸
        w.overlay.settings["x"], w.overlay.settings["y"] = 0.25, 0.4
        w.overlay.settings["desktop_x"], w.overlay.settings["desktop_y"] = 200, 150
        w.overlay.settings["w"], w.overlay.settings["h"] = 420, 420
        with patch.object(overlay.capture, "window_client", return_value=None):
            w.enter_compact(editing=True)
            w.on_handle_action("edit")  # 锁定小窗位置
            self.assertFalse(w.overlay.editing)
            w.enter_expanded()
            w.enter_compact()
        self.assertEqual((w.overlay.settings["x"], w.overlay.settings["y"]), (0.25, 0.4))
        self.assertEqual((w.overlay.settings["desktop_x"], w.overlay.settings["desktop_y"]), (200, 150))
        self.assertEqual((w.overlay.settings["w"], w.overlay.settings["h"]), (420, 420))
        self.assertEqual(w.overlay.rect[:2], (200, 150))
        w._draw_hud_chrome(420, 420, 1.0)
        self.assertEqual(w.canvas.itemcget(w.hud_status_bg, "state"), "hidden")
        self.assertEqual(w.canvas.itemcget(w.hud_keys_bg, "state"), "hidden")
        self.assertEqual(w.canvas.itemcget(w.hud_hint_bg, "state"), "hidden")
        off_txt = w.canvas.itemcget(w.hud_status, "text")
        self.assertIn("扫图未开启", off_txt)
        self.assertNotIn("骑乘", off_txt)
        self.assertNotIn("步行", off_txt)

        w.sweep.set_enabled(True)
        w.mount_state = MountState(True, True)
        w.hud_chrome_key = None
        w._draw_hud_chrome(480, 420, 2.0)
        on_ready_txt = w.canvas.itemcget(w.hud_status, "text")
        self.assertIn("扫图中", on_ready_txt)
        self.assertIn("骑乘·冲刺就绪", on_ready_txt)

        w.mount_state = MountState(True, False)
        w.hud_chrome_key = None
        w._draw_hud_chrome(480, 420, 2.5)
        self.assertIn("骑乘·冷却", w.canvas.itemcget(w.hud_status, "text"))

        w.mount_state = MountState(False, False)
        w.hud_chrome_key = None
        w._draw_hud_chrome(480, 420, 3.0)
        self.assertIn("未骑乘", w.canvas.itemcget(w.hud_status, "text"))

        # 窄小窗自动精简骑乘文案避免折行遮挡地图
        w.mount_state = MountState(True, True)
        w.hud_chrome_key = None
        w._draw_hud_chrome(240, 240, 3.5)
        narrow_txt = w.canvas.itemcget(w.hud_status, "text")
        self.assertIn("骑乘", narrow_txt)
        self.assertNotIn("冲刺就绪", narrow_txt)
        w.enter_expanded()

        # 2) 底部状态栏左侧「未找到游戏」芯片点击弹出选窗 + 搜索过滤 + [推荐]/[当前] 标注
        self.emit(("frame", (w.generation, None, "未找到游戏", 4, 5, None)))
        self.assertIn("选择窗口", w.chip._display_text())
        sample_windows = [
            (1001, "蓝色星原 - 网易云游戏 - Chrome", "chrome.exe", 1920, 1080),
            (1002, "记事本", "notepad.exe", 900, 700),
        ]
        with patch("bsm.settings_panel.list_candidate_windows", return_value=sample_windows):
            self.press(w.chip)
            self.assertIsNotNone(w.target_picker)
            self.assertEqual(len(w._target_picker_items), 2)
            self.assertIn("[推荐]", w._target_picker_list.rows[0].label)
            w._target_picker_query.set("note")
            self.assertEqual(len(w._target_picker_items), 1)
            self.assertEqual(w._target_picker_items[0][0], 1002)
            w._target_picker_query.set("")
            w._confirm_target_picker(0)
        self.assertEqual(w.target_window_hwnd, 1001)
        self.assertEqual(w.chip.manual_tag, "手动")
        w.reset_target_window()
        self.assertEqual(w.chip.manual_tag, "")

        # 3) 底部控件 Tooltip 自动向上翻折不被窗口底边裁切
        tx, ty = widgets.tooltip_coords(10, 725, 140, 26, 180, 28, 1020, 760)
        self.assertLess(ty, 725)
        self.assertGreaterEqual(tx, 4)

        # 4) 扫图覆盖进度条 + 截图图库主题热切换
        self.locate()
        w.sweep.record(REGION, FIX.x, FIX.y, scan_triggered=True)
        w.on_sweep_changed(force_list=True)
        self.assertGreater(w.sweep_boss_bar.ratio, 0.0)
        w.open_catch_gallery()
        self.assertIsNotNone(w.catch_gallery)
        self.press(w.theme_button)
        self.assertEqual(w.catch_gallery.cget("bg"), C.PANEL)
        self.press(w.theme_button)
        w._close_catch_gallery()

        # 5) 手机端同步状态包含扫图与骑乘字段，网页端包含 Fluent 配色与「扫图未开启」
        self.press(w.lan_button)
        self.press(w.lan_toggle_button)
        self.emit()
        w.lan_published = 0
        w.mount_state = MountState(True, True)
        w.poll_lan(100.0)
        published = w.lan.publish_state.call_args.args[0]
        self.assertTrue(published["sweep_enabled"])
        self.assertTrue(published["mounted"])
        self.assertTrue(published["dash_ready"])
        html = (Path(__file__).resolve().parents[1] / "bsm/web/index.html").read_text(encoding="utf-8")
        self.assertIn("扫图未开启", html)
        self.assertIn("#0067c0", html)
        self.assertIn("#60cdff", html)

        # 6) 三横线纯图标菜单键 + 收起侧栏时地图自动铺满窗口 + 快捷键录入状态保护
        self.assertEqual(w.sidebar_button.label, "")
        self.assertIsNotNone(w.sidebar_button.icon_image)
        w.fix = None
        w.preview_zoom = None
        with patch.object(w.canvas, "winfo_width", return_value=1000), \
             patch.object(w.canvas, "winfo_height", return_value=600):
            self.assertFalse(w.store.data["collapsed"])
            self.assertAlmostEqual(w.view_zoom(), 600 / mapdata.SIZE)
            w.toggle_sidebar()
            self.assertTrue(w.store.data["collapsed"])
            self.assertAlmostEqual(w.view_zoom(), 1000 / mapdata.SIZE)
            w.toggle_sidebar()
            self.assertFalse(w.store.data["collapsed"])

        # 快捷键录入时按钮切换为「请按键…」且屏蔽 Alt 系统菜单与 S/F 本地热键
        hk_btn = w.hotkey_control("hotkey")[0][0]
        prev_hk = hk_btn.label
        w.begin_hotkey_capture("hotkey", hk_btn)
        self.assertTrue(w.overlay.capturing_hotkey)
        self.assertEqual(hk_btn.label, "请按键…")
        before_sweep = w.sweep.enabled
        w.sweep_key(SimpleNamespace(widget=w.root, state=0))
        self.assertEqual(w.sweep.enabled, before_sweep)
        w.cancel_hotkey_capture()
        self.assertFalse(w.overlay.capturing_hotkey)
        self.assertEqual(hk_btn.label, prev_hk)

        # 7) 自动冲刺右侧不再展示冗余的「未开启」标签；拖拽地图时未覆盖列表不随视图中心变化，按最近定位或区域固定中心排序
        self.assertFalse(hasattr(w, "mount_state_lbl"))
        w.show_tab("sweep")
        w.pois[REGION] = POIIndex([
            Point("far_edge", "远点", "地区首领", 100, 100),
            Point("near_center", "中点", "可捕捉奇波", 4120, 4090),
            Point("near_last", "近点", "可捕捉奇波", 6200, 6200),
        ])
        w.fix = None
        w.last_located_fix = None
        w.center = (6210, 6210)
        w.refresh_sweep_list(force=True)
        self.assertEqual([p.id for p in w.sweep_list.points], ["near_center", "near_last", "far_edge"])
        w.press(SimpleNamespace(x=200, y=200))
        with patch.object(w, "set_list") as set_list_mock:
            w.drag(SimpleNamespace(x=230, y=220))
            w.refresh_sweep_list(force=False)
            set_list_mock.assert_not_called()
        w.release(SimpleNamespace(x=230, y=220))
        # 松手且视图中心拖到其它区域附近，未覆盖列表顺序与距离依然锚定区域中心
        self.assertEqual([p.id for p in w.sweep_list.points], ["near_center", "near_last", "far_edge"])
        # 有同区域最近定位时优先按 last_located_fix 排序；跨区域则回退区域固定中心
        w.last_located_fix = (REGION, 6190.0, 6190.0)
        w.center = (120.0, 120.0)
        w.refresh_sweep_list(force=True)
        self.assertEqual([p.id for p in w.sweep_list.points], ["near_last", "near_center", "far_edge"])
        w.last_located_fix = ("xysg", 6190.0, 6190.0)
        w.refresh_sweep_list(force=True)
        self.assertEqual([p.id for p in w.sweep_list.points], ["near_center", "near_last", "far_edge"])

        # 8) 星结界面事件立即更新小窗提示并阻止自动切人/自动冲刺（即使当前处于骑乘态）
        w.sweep.set_enabled(True)
        w.sweep.set_auto_switch(True)
        w.sweep.set_auto_sprint(True)
        w.mount_state = MountState(True, True)
        self.emit(("star_bond_state", True))
        self.assertTrue(w.star_bond_active)
        self.assertIn("星结", w.sweep_radius_var.get())
        with patch.object(overlay.capture, "window_client", return_value=None):
            w.enter_compact()
        w.hud_chrome_key = None
        w._draw_hud_chrome(480, 320, 4.0)
        self.assertIn("星结", w.canvas.itemcget(w.hud_status, "text"))
        w.enter_expanded()
        self.emit(("star_bond_state", False))
        self.assertFalse(w.star_bond_active)

        # 9) 拖拽与缩放不允许越过当前地图图层边界（含普通全图与局部有效图层边界）
        w.set_region(REGION, remember_zoom=False)
        w.fix = None
        w.preview_zoom = 0.5
        w.root.update_idletasks()
        cw = w.canvas.winfo_width()
        ch = w.canvas.winfo_height()
        half_w = cw / (2.0 * 0.5)
        half_h = ch / (2.0 * 0.5)
        w.center = (1000.0, 1000.0)
        w.press(SimpleNamespace(x=200, y=200))
        w.drag(SimpleNamespace(x=9000, y=9000))
        self.assertAlmostEqual(w.center[0], half_w, places=4)
        self.assertAlmostEqual(w.center[1], half_h, places=4)
        # 抵边后往回拖应立即跟随，不存在空行程死区
        w.drag(SimpleNamespace(x=8980, y=8990))
        self.assertGreater(w.center[0], half_w)
        self.assertGreater(w.center[1], half_h)
        w.drag(SimpleNamespace(x=-9000, y=-9000))
        self.assertAlmostEqual(w.center[0], mapdata.SIZE - half_w, places=4)
        self.assertAlmostEqual(w.center[1], mapdata.SIZE - half_h, places=4)
        w.release(SimpleNamespace(x=-9000, y=-9000))
        # 靠边缩小时自动回拉，确保视口边缘不露空白
        w.adjust_zoom(-4)
        z_after = w.view_zoom()
        self.assertGreaterEqual(w.center[0] - cw / (2.0 * z_after), -1e-6)
        self.assertLessEqual(w.center[0] + cw / (2.0 * z_after), mapdata.SIZE + 1e-6)
        # 局部有效图层边界（模拟有效区域 [3072, 5120]）同样被准确钳位到真实图层边缘
        with patch.object(w, "_layer_bounds", return_value=(3072.0, 3072.0, 5120.0, 5120.0)):
            w.preview_zoom = 1.0
            w.press(SimpleNamespace(x=200, y=200))
            w.drag(SimpleNamespace(x=5000, y=5000))
            self.assertAlmostEqual(w.center[0], 3072.0 + cw / 2.0, places=4)
            self.assertAlmostEqual(w.center[1], 3072.0 + ch / 2.0, places=4)
            w.drag(SimpleNamespace(x=-5000, y=-5000))
            self.assertAlmostEqual(w.center[0], 5120.0 - cw / 2.0, places=4)
            self.assertAlmostEqual(w.center[1], 5120.0 - ch / 2.0, places=4)
            w.release(SimpleNamespace(x=-5000, y=-5000))

    def test_update_reminder_and_feedback_dialog_smoke(self):
        from bsm.updater import ReleaseInfo
        w = self.win
        release = ReleaseInfo(
            tag="v9.9", version="9.9", name="v9.9 测试版",
            body="- 测试更新日志条目", html_url="https://github.com/Quiets16/APbetterMap-KiboOnly/releases/tag/v9.9",
            asset_name="APbetterMap-KiboOnly-v9.9-win64.zip",
            download_url="https://example.com/v9.9.zip", asset_size=12_345_678,
        )
        w._update_events.put(("check_ok", False, release))
        w.poll_update_events()
        self.assertEqual(w.update_badge_btn.winfo_manager(), "pack")
        self.assertIn("v9.9", w.update_badge_btn.label)

        # 未先在画布 press 时直接 release（例如点击更新弹窗后松手落在主画布上）不得报 AttributeError
        w.release(SimpleNamespace(x=10, y=10))

        w.open_update_dialog()
        self.assertIsNotNone(w.update_dialog)
        self.assertTrue(w.update_dialog.winfo_exists())
        w.update_dialog.update_idletasks()
        self.assertEqual(w._upd_primary_btn.winfo_manager(), "pack")
        self.assertGreater(w._upd_primary_btn.winfo_reqheight(), 10)
        self.assertEqual(w._upd_primary_btn.master.master.pack_info()["side"], "bottom")

        # 突发大量 dl_progress 事件与 dl_ok 一起到达时，单次 poll 应合并进度且不得饥饿终态事件
        with TemporaryDirectory() as dl_tmp:
            done_zip = Path(dl_tmp) / "APbetterMap-KiboOnly-v9.9-win64.zip"
            done_zip.write_bytes(b"PK")
            w._update_downloading = True
            w._update_dl_seq = 7
            for step in range(1, 201):
                w._update_events.put(("dl_progress", step * 1000, 200_000, 1_500_000.0, 7))
            w._update_events.put(("dl_ok", done_zip, 7))
            w.poll_update_events()
            self.assertFalse(w._update_downloading)
            self.assertEqual(w._downloaded_zip, done_zip)
            self.assertIn("下载完成", w._upd_dl_status.get())
            w._downloaded_zip = None

        w._ignore_current_release()
        self.assertEqual(w.store.data["update"]["ignored_version"], "v9.9")
        self.assertFalse(w.update_badge_btn.winfo_manager())

        # 打开问题反馈弹窗，附带测试文件并仅生成脱敏诊断包
        with TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            sample_img = tmp_root / "shot.jpg"
            sample_img.write_bytes(b"\xff\xd8\xff\xe0TEST")
            w.open_feedback_dialog(preset_category="自动截图误判或漏截")
            self.assertIsNotNone(w.feedback_dialog)
            self.assertTrue(w.feedback_dialog.winfo_exists())
            w.feedback_dialog.update_idletasks()
            self.assertEqual(w._fb_submit_btn.winfo_manager(), "pack")
            self.assertEqual(w._fb_export_btn.winfo_manager(), "pack")
            self.assertGreater(w._fb_submit_btn.winfo_reqheight(), 10)
            self.assertEqual(w._fb_submit_btn.master.master.pack_info()["side"], "bottom")
            w._append_feedback_paths([sample_img])
            self.assertEqual(len(w._fb_attachments), 1)
            w._fb_desc_text.insert("1.0", "测试问题描述")
            with (patch.object(w, "_root_dir", return_value=tmp_root),
                  patch("bsm.feedback_dialog.reveal_in_explorer", return_value=True) as reveal_mock):
                w._submit_feedback(open_github=False)
            reveal_mock.assert_called_once()
            reports = list((tmp_root / "logs").glob("report-*.zip"))
            self.assertEqual(len(reports), 1)
            w._close_feedback_dialog()
            self.assertIsNone(w.feedback_dialog)

    def test_sweep_kibo_search_and_map_teleport_popover_double_click(self):
        from time import perf_counter
        from bsm.auto_teleport import TeleportResult
        w = self.win
        self.assertEqual(tuple(k for k, _ in ui.TABS), ("sweep", "routes", "settings"))
        self.locate()
        w.show_tab("sweep")

        p_cov = Point("k_cov", "浮蝶", "可捕捉奇波", FIX.x + 10, FIX.y)
        p_open = Point("k_open", "小暮鸮、夜猫鸮", "可捕捉奇波", FIX.x + 1200, FIX.y + 400)
        p_open2 = Point("k_open2", "夜猫鸮", "可捕捉奇波", FIX.x + 2200, FIX.y + 900)
        p_tp = Point("tp_fls", "缤纷巡游团·简易节点", "传送设施", FIX.x + 300, FIX.y + 120)
        p_xysg = Point("k_xysg", "叶冠驼", "可捕捉奇波", 3200.0, 4200.0)
        self.emit(("pois", {
            REGION: POIIndex([p_cov, p_open, p_open2, p_tp]),
            "xysg": POIIndex([p_xysg]),
        }))
        w.sweep.set_enabled(True)
        w.sweep.record(REGION, FIX.x, FIX.y, scan_triggered=True)
        w.on_sweep_changed(force_list=True)

        # 1) 搜索已覆盖的「浮蝶」：默认含已扫关闭时隐藏并提示，开启含已扫后显示并强制显出地图点位
        w.sweep_search_var.set("浮蝶")
        w.root.update_idletasks()
        self.assertEqual(w.sweep_list.points, [])
        self.assertIn("含已扫", w.sweep_list_title_var.get())
        self.assertEqual(w.sweep_search_clear_btn.winfo_manager(), "pack")
        self.assertFalse(w.sweep_search_placeholder.winfo_manager())

        w.toggle_sweep_show_covered()
        self.assertTrue(w.sweep_show_covered)
        self.assertEqual([p.id for p in w.sweep_list.points], ["k_cov"])
        self.assertIn("已扫", w.sweep_list.rows[0].suffix)
        vis_ids = {p.id for p in w.visible_pins(REGION, (FIX.x, FIX.y), 1.0, 800, 800)}
        self.assertIn("k_cov", vis_ids)

        # 2) 搜索「夜猫鸮」命中 2 处，显示「全览」按钮；输入聚焦时 S / F 不误触快捷键
        w.sweep_search_var.set("夜猫鸮")
        w.root.update_idletasks()
        self.assertEqual(len(w.sweep_list.points), 2)
        self.assertEqual(w.sweep_fit_matches_btn.winfo_manager(), "pack")
        w.fit_sweep_search_matches()
        self.assertFalse(w.follow)
        before_sweep = w.sweep.enabled
        before_follow = w.follow
        w.sweep_key(SimpleNamespace(widget=w.sweep_search_entry, state=0))
        w.follow_key(SimpleNamespace(widget=w.sweep_search_entry, state=0))
        self.assertEqual(w.sweep.enabled, before_sweep)
        self.assertEqual(w.follow, before_follow)

        # 3) 跨区搜索「叶冠驼」并点击一键切换至新芽山谷并放大居中定位
        w.sweep_search_var.set("叶冠驼")
        w.root.update_idletasks()
        self.assertEqual([p.id for p in w.sweep_list.points], ["k_xysg"])
        self.assertIn("新芽", w.sweep_list.rows[0].suffix)
        w.jump_sweep_list_item(0)
        self.assertEqual(w.region, "xysg")
        self.assertEqual(w.selected, p_xysg)
        self.assertGreaterEqual(w.view_zoom(), 0.65)
        self.assertEqual(w.sweep_search_var.get(), "叶冠驼")
        w.clear_sweep_search()
        self.assertEqual(w.sweep_search_var.get(), "")
        self.assertTrue(w.sweep_search_placeholder.winfo_manager())

        # 4) 切回 REGION 测试右下角地图切换条 + 单击传送点弹出浮卡（含 Esc 取消提示、主题换色）与双击触发
        self.assertEqual(w.map_region_bar.winfo_manager(), "place")
        w.set_region(REGION)
        w.draw()
        w.root.update_idletasks()
        with patch.object(w, "hit", return_value=p_tp):
            w.press(SimpleNamespace(x=200, y=200))
            w.release(SimpleNamespace(x=200, y=200))
        self.assertEqual(w.selected, p_tp)
        self.assertIsNotNone(w.teleport_popover)
        self.assertEqual(w.teleport_popover.winfo_manager(), "place")
        self.assertIn("Esc", w._tp_meta_var.get())
        w.toggle_theme()
        self.assertEqual(w.teleport_popover.cget("bg"), C.PANEL)
        w.toggle_theme()
        w._escape_pressed(None)
        self.assertFalse(w.teleport_popover.winfo_manager())

        # 双击传送点触发自动传送：执行期间不弹提示条、置于后台并暂停切人/冲刺，完成后按开关自动收起为小窗
        class FakeRunner:
            def run(self):
                return TeleportResult(True, "succeeded", f"已发起传送：{p_tp.name}")

        import numpy as np
        w.overlay_snapshot = (4321, (0, 0, 1280, 720), None)
        w.overlay.settings["teleport_auto_compact"] = True
        w.maps[REGION] = SimpleNamespace(
            display={
                4: np.zeros((2048, 2048, 3), dtype=np.uint8),
                8: np.zeros((1024, 1024, 3), dtype=np.uint8),
            },
        )
        w.sweep.set_auto_switch(True)
        w.sweep.set_auto_sprint(True)
        w.mount_state = MountState(True, True)
        w.autoswitch.sender = Mock(return_value=True)
        w.autosprint.sender = Mock(return_value=True)
        started_targets = []
        scheduled = []

        def fake_start_thread(target, name):
            started_targets.append((target, name))

        def fake_after(ms, fn):
            scheduled.append(fn)
            return "after_tp_1"

        with (patch.object(w, "hit", return_value=p_tp),
              patch.object(w, "check_admin_mismatch", return_value=False),
              patch.object(w, "_build_teleport_runner", return_value=FakeRunner()),
              patch.object(w, "_start_thread", side_effect=fake_start_thread),
              patch.object(w.root, "after", side_effect=fake_after)):
            w.double_click(SimpleNamespace(x=200, y=200))
            # 紧随双击的 release 不得重新弹出浮卡
            w.release(SimpleNamespace(x=200, y=200))
            self.assertTrue(w.is_teleporting())
            self.assertEqual(w.mode, "expanded")
            self.assertFalse(w.teleport_popover.winfo_manager())
            self.assertIsNone(w.teleport_banner)
            self.assertEqual(len(scheduled), 1)
            scheduled[0]()
        self.assertEqual(len(started_targets), 1)
        with patch("bsm.sweep_panel.is_window_foreground", return_value=True):
            w.poll_sweep(perf_counter() + 10.0)
        w.autoswitch.sender.assert_not_called()
        w.autosprint.sender.assert_not_called()

        # 运行后台任务并消费完成事件：开启 teleport_auto_compact 时完成后自动收起为小窗并隐藏右下角切图条
        started_targets[0][0]()
        with patch.object(overlay.capture, "window_client", return_value=None):
            w.poll_teleport_events()
        self.assertFalse(w.is_teleporting())
        self.assertEqual(w.mode, "compact")
        self.assertFalse(w.map_region_bar.winfo_manager())
        self.assertIn("已发起传送", w.status.get())
        w.enter_expanded()
        self.assertEqual(w.map_region_bar.winfo_manager(), "place")


