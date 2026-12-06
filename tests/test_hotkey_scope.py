import unittest

from bsm.hotkey import (
    DEFAULT_LOCATE_KEY,
    DEFAULT_OVERLAY_KEY,
    DEFAULT_SWEEP_KEY,
    ForegroundHotkeyWatcher,
    combo_vk_spec,
    event_ctrl_alt_hotkey,
    hotkey_hint,
    parse_ctrl_alt_hotkey,
    uses_foreground_scope,
)


class HotkeyScopeTests(unittest.TestCase):
    def test_system_common_combos_and_ctrl_alt_defaults(self):
        self.assertEqual(DEFAULT_OVERLAY_KEY, "Ctrl+M")
        self.assertEqual(DEFAULT_SWEEP_KEY, "Ctrl+Alt+S")
        self.assertEqual(DEFAULT_LOCATE_KEY, "Ctrl+Alt+F")
        self.assertFalse(uses_foreground_scope(DEFAULT_SWEEP_KEY))
        self.assertFalse(uses_foreground_scope(DEFAULT_LOCATE_KEY))
        self.assertTrue(uses_foreground_scope("Ctrl+S"))
        self.assertTrue(uses_foreground_scope("ctrl+f"))
        self.assertFalse(uses_foreground_scope("Ctrl+Alt+S"))
        self.assertFalse(uses_foreground_scope("Ctrl+Shift+S"))
        self.assertFalse(uses_foreground_scope("Alt+F"))
        self.assertFalse(uses_foreground_scope("Ctrl+M"))
        self.assertFalse(uses_foreground_scope(""))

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

        self.assertEqual(combo_vk_spec("Ctrl+S"), (frozenset({"Ctrl"}), ord("S")))
        self.assertEqual(combo_vk_spec("Ctrl+Alt+F5"), (frozenset({"Ctrl", "Alt"}), 0x74))
        self.assertIsNone(combo_vk_spec("Shift+S"))
        self.assertIsNone(combo_vk_spec("???"))

    def test_foreground_watcher_rising_edge_and_strict_modifiers(self):
        down = set()
        watcher = ForegroundHotkeyWatcher(key_reader=lambda vk: vk in down)
        watcher.set("sweep_hotkey", "Ctrl+S")
        watcher.set("locate_hotkey", "Ctrl+F")

        # 仅按 S 不触发
        down.update({ord("S")})
        self.assertEqual(watcher.poll(allowed=True), ())

        # 按住 Ctrl+Shift+S（多余 Shift）不触发 Ctrl+S
        down.update({0x11, 0x10, ord("S")})
        self.assertEqual(watcher.poll(allowed=True), ())

        # 仅 Ctrl+S 且不在前台（allowed=False）时不触发，但更新按下态防切回前台误补发
        down.clear()
        down.update({0x11, ord("S")})
        self.assertEqual(watcher.poll(allowed=False), ())
        self.assertEqual(watcher.poll(allowed=True), ())

        # 松开后在前台重新按下 Ctrl+S -> 触发一次上升沿，按住不连发
        down.clear()
        self.assertEqual(watcher.poll(allowed=True), ())
        down.update({0x11, ord("S")})
        self.assertEqual(watcher.poll(allowed=True), ("sweep_hotkey",))
        self.assertEqual(watcher.poll(allowed=True), ())

        # 切换到 Ctrl+F 同样精准触发
        down.clear()
        watcher.poll(allowed=True)
        down.update({0x11, ord("F")})
        self.assertEqual(watcher.poll(allowed=True), ("locate_hotkey",))

        # 清空绑定后不再触发
        watcher.set("locate_hotkey", "")
        down.clear()
        watcher.poll(allowed=True)
        down.update({0x11, ord("F")})
        self.assertEqual(watcher.poll(allowed=True), ())

    def test_hotkey_hint_includes_sweep_key(self):
        self.assertEqual(hotkey_hint({"hotkey": "Ctrl+M", "sweep_hotkey": "Ctrl+Alt+S"}),
                         "Ctrl+M 展开/小窗 · Ctrl+Alt+S 扫图")
        self.assertEqual(hotkey_hint({"hotkey": "Ctrl+M", "sweep_hotkey": ""}),
                         "Ctrl+M 展开/小窗")


if __name__ == "__main__":
    unittest.main()
