import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from bsm import config
from bsm.store import UserStore, overlay_defaults, sanitize


class StoreTests(unittest.TestCase):
    def test_overlay_settings(self):
        self.assertEqual(sanitize({})["overlay"], overlay_defaults())
        self.assertEqual(overlay_defaults()["hotkey"], "Ctrl+M")
        self.assertEqual(overlay_defaults()["sweep_hotkey"], "Ctrl+Alt+S")
        self.assertEqual(overlay_defaults()["locate_hotkey"], "Ctrl+Alt+F")
        self.assertEqual(overlay_defaults()["auto_switch_hotkey"], "")
        self.assertEqual(overlay_defaults()["auto_sprint_hotkey"], "")
        self.assertEqual(sanitize({})["update"], {"ignored_version": ""})
        self.assertEqual((overlay_defaults()["x"], overlay_defaults()["y"],
                          overlay_defaults()["w"], overlay_defaults()["h"]), (1.0, 0.0, 600, 600))
        self.assertTrue(sanitize({})["overlay"]["expanded_topmost"])
        self.assertTrue(sanitize({})["overlay"]["exclude_capture"])
        self.assertTrue(sanitize({})["overlay"]["hotkey_footer"])
        self.assertTrue(sanitize({})["routes"]["visible"])
        self.assertTrue(sanitize({})["routes"]["show_optional"])
        self.assertTrue(sanitize({})["sweep"]["visible"])
        self.assertTrue(sanitize({})["sweep"]["catch_screenshot"])
        self.assertFalse(sanitize({})["sweep"]["auto_switch"])
        self.assertFalse(sanitize({})["sweep"]["auto_sprint"])
        result = sanitize({"overlay": {
            "expanded_topmost": False, "exclude_capture": "yes", "x": -1, "y": float("nan"),
            "w": 90, "h": 800, "desktop_x": 120, "desktop_y": 240,
            "opacity": 2, "zoom": False, "hotkey": " q ",
            "auto_switch_hotkey": "ctrl+1", "auto_sprint_hotkey": "ctrl+alt+q"}})
        self.assertEqual(result["overlay"], {
            "exclude_capture": True, "x": 0.0, "y": 0.0,
            "w": 160, "h": 600, "desktop_x": 120, "desktop_y": 240,
            "opacity": 1.0, "zoom": .5, "hotkey_footer": True,
            "expanded_topmost": False, "teleport_auto_compact": True, "hotkey": "Ctrl+Alt+Q",
            "sweep_hotkey": "Ctrl+Alt+S", "locate_hotkey": "Ctrl+Alt+F",
            "auto_switch_hotkey": "Ctrl+Alt+1", "auto_sprint_hotkey": ""})
        self.assertEqual(sanitize({"overlay": {"hotkey": "ß", "opacity": .1, "w": False}})["overlay"],
                         {**overlay_defaults(), "opacity": .3})
        # 旧版 user.json 中的 Ctrl+S / Ctrl+F 自动迁移升级为 Ctrl+Alt+S / Ctrl+Alt+F
        migrated = sanitize({"overlay": {"hotkey": "Ctrl+M", "sweep_hotkey": "Ctrl+S", "locate_hotkey": "Ctrl+F"}})
        self.assertEqual(migrated["overlay"]["hotkey"], "Ctrl+M")
        self.assertEqual(migrated["overlay"]["sweep_hotkey"], "Ctrl+Alt+S")
        self.assertEqual(migrated["overlay"]["locate_hotkey"], "Ctrl+Alt+F")
        # 显式清空 sweep_hotkey / locate_hotkey 应保留空字符串，不回弹为默认值
        cleared = sanitize({"overlay": {"sweep_hotkey": "", "locate_hotkey": ""},
                            "update": {"ignored_version": " v1.4 "}})
        self.assertEqual(cleared["overlay"]["sweep_hotkey"], "")
        self.assertEqual(cleared["overlay"]["locate_hotkey"], "")
        self.assertEqual(cleared["update"]["ignored_version"], "v1.4")
        # 显式自定义的 auto_switch_hotkey 若与缺失项的默认 sweep_hotkey 撞键，应保留用户显式配置
        explicit = sanitize({"overlay": {"auto_switch_hotkey": "Ctrl+Alt+S"}})["overlay"]
        self.assertEqual(explicit["auto_switch_hotkey"], "Ctrl+Alt+S")
        self.assertEqual(explicit["sweep_hotkey"], "")

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "user.json"

    def tearDown(self):
        self.dir.cleanup()

    def test_save_keeps_previous_good_copy_as_backup(self):
        store = UserStore(self.path)
        store.data["theme"] = "light"
        store.save()
        store.data["collapsed"] = True
        store.save()
        backup = json.loads(self.path.with_name("user.json.bak").read_text(encoding="utf-8"))
        self.assertEqual(backup["theme"], "light")
        self.assertFalse(backup["collapsed"])
        reloaded = UserStore(self.path)
        self.assertEqual((reloaded.data["theme"], reloaded.data["collapsed"]), ("light", True))

    def test_corrupt_file_recovers_from_backup_and_keeps_broken_copy(self):
        store = UserStore(self.path)
        store.data["theme"] = "light"
        store.save()
        store.save()  # 第二次保存时上一份完好的存档成为备份
        self.path.write_text('{"theme": "light"', encoding="utf-8")  # 截断的 JSON
        recovered = UserStore(self.path)
        self.assertEqual(recovered.data["theme"], "light")
        self.assertIn("已从备份恢复", recovered.notice)
        self.assertTrue(any(p.name.startswith("user.json.broken-") for p in self.path.parent.iterdir()))

    def test_corrupt_file_without_backup_starts_fresh_with_notice(self):
        self.path.write_text("not json", encoding="utf-8")
        store = UserStore(self.path)
        self.assertEqual(store.data["theme"], "system")
        self.assertIn("没有可用备份", store.notice)

    def test_invalid_fields_are_dropped_individually(self):
        data = sanitize({"filters": {"宝箱": False}, "theme": "pink",
                         "collapsed": "yes", "sidebar_width": 9999,
                         "lan": {"enabled": True, "port": 80}})
        self.assertEqual(data["theme"], "system")
        self.assertEqual(data["sidebar_width"], 480)
        self.assertEqual(sanitize({"sidebar_width": 120})["sidebar_width"], 260)
        self.assertEqual(sanitize({"theme": "dark"})["theme"], "dark")
        self.assertEqual(sanitize({"theme": "light"})["theme"], "light")
        self.assertFalse(data["collapsed"])
        self.assertEqual(data["lan"], {"enabled": True, "port": 8765})
        self.assertNotIn("filters", data)
        self.assertNotIn("done", data)
        self.assertNotIn("markers", data)
        self.assertNotIn("drawings", data)
        self.assertNotIn("main_topmost", data)

    def test_v121_pause_switch_keys_and_target_window_sanitization(self):
        default = sanitize({})
        self.assertTrue(default["sweep"]["pause_switch_on_hold"])
        self.assertEqual(default["sweep"]["pause_switch_keys"], ["space", "ctrl"])
        self.assertIsNone(default["target_window"])

        cleaned = sanitize({
            "sweep": {
                "pause_switch_on_hold": False,
                "pause_switch_keys": ["space", "shift", "space", "invalid", 123, "tab"],
            },
            "target_window": {"exe_stem": " chrome ", "class": "Chrome_WidgetWin_1", "title": "云·蓝色星原"},
        })
        self.assertFalse(cleaned["sweep"]["pause_switch_on_hold"])
        self.assertEqual(cleaned["sweep"]["pause_switch_keys"], ["space", "shift", "tab"])
        self.assertEqual(cleaned["target_window"], {
            "exe_stem": "chrome", "class": "Chrome_WidgetWin_1", "title": "云·蓝色星原",
        })

        # Empty hold-key list is preserved explicitly; incomplete target_window is dropped.
        cleaned_empty = sanitize({
            "sweep": {"pause_switch_keys": []},
            "target_window": {"exe_stem": "", "class": "Chrome_WidgetWin_1"},
        })
        self.assertEqual(cleaned_empty["sweep"]["pause_switch_keys"], [])
        self.assertIsNone(cleaned_empty["target_window"])


class ConfigRegionTests(unittest.TestCase):
    def test_saved_region_and_retired_xll_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            with mock.patch.object(config, "PATH", path):
                config.save({**config.load(), "region": "fls", "last_region": "fls"})
                self.assertEqual(config.load()["region"], "fls")
                self.assertEqual(config.load()["last_region"], "fls")
                # 旧配置若保存了已移除的 xll，安全回落到 auto / xysg
                path.write_text(json.dumps({"region": "xll", "last_region": "xll"}), encoding="utf-8")
                loaded = config.load()
                self.assertEqual(loaded["region"], "auto")
                self.assertEqual(loaded["last_region"], "xysg")


if __name__ == "__main__":
    unittest.main()
