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
        self.assertEqual(overlay_defaults()["auto_switch_hotkey"], "")
        self.assertEqual(overlay_defaults()["auto_sprint_hotkey"], "")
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
            "expanded_topmost": False, "hotkey": "Ctrl+Alt+Q",
            "auto_switch_hotkey": "Ctrl+1", "auto_sprint_hotkey": ""})
        self.assertEqual(sanitize({"overlay": {"hotkey": "ß", "opacity": .1, "w": False}})["overlay"],
                         {**overlay_defaults(), "opacity": .3})
        # 原先的 Ctrl+Alt+S 现在允许合法读取或自定义
        self.assertEqual(sanitize({"overlay": {"auto_switch_hotkey": "Ctrl+Alt+S"}})["overlay"]["auto_switch_hotkey"],
                         "Ctrl+Alt+S")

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
        self.assertEqual(store.data["theme"], "dark")
        self.assertIn("没有可用备份", store.notice)

    def test_invalid_fields_are_dropped_individually(self):
        data = sanitize({"filters": {"宝箱": False}, "theme": "pink",
                         "collapsed": "yes", "lan": {"enabled": True, "port": 80}})
        self.assertEqual(data["theme"], "dark")
        self.assertFalse(data["collapsed"])
        self.assertEqual(data["lan"], {"enabled": True, "port": 8765})
        self.assertNotIn("filters", data)
        self.assertNotIn("done", data)
        self.assertNotIn("markers", data)
        self.assertNotIn("drawings", data)
        self.assertNotIn("main_topmost", data)


class ConfigRegionTests(unittest.TestCase):
    def test_saved_village_region_survives_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            with mock.patch.object(config, "PATH", path):
                config.save({**config.load(), "region": "xll"})
                self.assertEqual(config.load()["region"], "xll")
                path.write_text(json.dumps({"region": "nowhere"}), encoding="utf-8")
                self.assertEqual(config.load()["region"], "auto")


if __name__ == "__main__":
    unittest.main()
