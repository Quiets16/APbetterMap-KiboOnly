import unittest

from bsm.hotkey import (
    DEFAULT_LOCATE_KEY,
    DEFAULT_OVERLAY_KEY,
    DEFAULT_SWEEP_KEY,
    event_ctrl_alt_hotkey,
    event_hotkey,
    hotkey_hint,
    parse_ctrl_alt_hotkey,
    parse_hotkey,
)


class HotkeyScopeTests(unittest.TestCase):
    def test_defaults_and_ctrl_alt_normalization(self):
        self.assertEqual(DEFAULT_OVERLAY_KEY, "Ctrl+M")
        self.assertEqual(DEFAULT_SWEEP_KEY, "Ctrl+Alt+S")
        self.assertEqual(DEFAULT_LOCATE_KEY, "Ctrl+Alt+F")

        self.assertEqual(parse_ctrl_alt_hotkey("s"), "Ctrl+Alt+S")
        self.assertEqual(parse_ctrl_alt_hotkey("Ctrl+S"), "Ctrl+Alt+S")
        self.assertEqual(parse_ctrl_alt_hotkey("alt+f"), "Ctrl+Alt+F")
        self.assertEqual(parse_ctrl_alt_hotkey(" ctrl + alt + f5 "), "Ctrl+Alt+F5")
        for bad in (None, "", "MM", "Shift+S", "Ctrl+Shift+S", "Ctrl+F13", "Win+Ctrl+6", "ß"):
            self.assertIsNone(parse_ctrl_alt_hotkey(bad))

        self.assertEqual(event_ctrl_alt_hotkey(ord("Q")), "Ctrl+Alt+Q")
        self.assertEqual(event_ctrl_alt_hotkey(0x74), "Ctrl+Alt+F5")
        self.assertEqual(event_ctrl_alt_hotkey(229, keysym="s"), "Ctrl+Alt+S")
        self.assertIsNone(event_ctrl_alt_hotkey(0x20, keysym="space"))

        self.assertEqual(parse_hotkey("Ctrl+M"), "Ctrl+M")
        self.assertEqual(event_hotkey(ord("M"), 0x4), "Ctrl+M")

    def test_hotkey_hint_includes_sweep_key(self):
        self.assertEqual(hotkey_hint({"hotkey": "Ctrl+M", "sweep_hotkey": "Ctrl+Alt+S"}),
                         "Ctrl+M 展开/小窗 · Ctrl+Alt+S 扫图")
        self.assertEqual(hotkey_hint({"hotkey": "Ctrl+M", "sweep_hotkey": ""}),
                         "Ctrl+M 展开/小窗")


if __name__ == "__main__":
    unittest.main()
