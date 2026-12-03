import ctypes as c
import sys
import unittest
from unittest.mock import patch

from bsm import autoswitch
from bsm.autoswitch import (INPUT, KEY_SCANCODES, KEY_VK, AutoSprint, AutoSwitcher,
                            is_elevated_mismatch, is_process_admin, restart_as_admin)


class AutoSwitchTests(unittest.TestCase):
    def test_input_struct_size_on_windows(self):
        if sys.platform == "win32":
            expected = 40 if c.sizeof(c.c_void_p) == 8 else 28
            self.assertEqual(c.sizeof(INPUT), expected)

    def test_cycles_keys_on_interval_and_respects_guards(self):
        sent = []
        keys_down = set()
        switcher = AutoSwitcher(
            keys=["1", "2", "3"],
            interval=2.8,
            sender=lambda k: sent.append(k) or True,
            key_reader=lambda vk: vk in keys_down,
        )

        # Inactive, out-of-game, unlocated, or unmounted does nothing.
        self.assertEqual(switcher.step(1.0, active=False, game_foreground=True, located=True, mounted=True), (False, False))
        self.assertEqual(switcher.last_block_reason, "inactive")
        self.assertEqual(switcher.step(2.0, active=True, game_foreground=False, located=True, mounted=True), (False, False))
        self.assertEqual(switcher.last_block_reason, "not_foreground")
        self.assertEqual(switcher.step(3.0, active=True, game_foreground=True, located=False, mounted=True), (False, False))
        self.assertEqual(switcher.last_block_reason, "not_located")
        self.assertEqual(switcher.step(4.0, active=True, game_foreground=True, located=True, mounted=False), (False, False))
        self.assertEqual(switcher.last_block_reason, "not_mounted")
        self.assertEqual(sent, [])

        # Arms while mounted, then dismounting resets timer.
        self.assertEqual(switcher.step(5.0, active=True, game_foreground=True, located=True, mounted=True), (False, False))
        self.assertEqual(switcher.step(6.0, active=True, game_foreground=True, located=True, mounted=False), (False, False))
        self.assertEqual(switcher.next_press, 0.0)

        # First eligible tick arms timer at now + 2.8s.
        self.assertEqual(switcher.step(10.0, active=True, game_foreground=True, located=True), (False, False))
        self.assertEqual(switcher.step(12.7, active=True, game_foreground=True, located=True), (False, False))

        # Fires '1', then '2' (even while holding Shift), then '3' (even while holding Ctrl), then '1'.
        self.assertEqual(switcher.step(12.8, active=True, game_foreground=True, located=True), (True, False))
        keys_down.add(0x10)  # Shift does NOT block auto-switch
        self.assertEqual(switcher.step(15.6, active=True, game_foreground=True, located=True), (True, False))
        keys_down.clear()
        keys_down.add(0x11)  # Ctrl (flying descend) does NOT block auto-switch
        self.assertEqual(switcher.step(18.4, active=True, game_foreground=True, located=True), (True, False))
        keys_down.clear()
        self.assertEqual(switcher.step(21.2, active=True, game_foreground=True, located=True), (True, False))
        self.assertEqual(sent, ["1", "2", "3", "1"])

        # Alt / Win held blocks sending.
        for vk in (0x12, 0x5B, 0x5C):
            keys_down.add(vk)
            self.assertEqual(switcher.step(24.0, active=True, game_foreground=True, located=True), (False, False))
            self.assertEqual(switcher.last_block_reason, "modifier")
            keys_down.clear()

        # Pause suppresses sending until expiry.
        switcher.pause_for(3.0, now=24.0)
        self.assertEqual(switcher.step(26.9, active=True, game_foreground=True, located=True), (False, False))
        self.assertEqual(switcher.last_block_reason, "paused")
        self.assertEqual(switcher.step(27.0, active=True, game_foreground=True, located=True), (True, False))

    def test_manual_key_edge_syncs_index_and_resets_auto_timer(self):
        sent = []
        keys_down = set()
        switcher = AutoSwitcher(
            keys=["1", "2", "3"],
            interval=2.8,
            sender=lambda k: sent.append(k) or True,
            key_reader=lambda vk: vk in keys_down,
        )
        switcher.step(10.0, active=True, game_foreground=True, located=True)  # next_press = 12.8

        # Player presses '2' manually at t=11.5s -> next auto key advances to '3' (not repeating '2').
        keys_down.add(KEY_VK["2"])
        self.assertEqual(switcher.step(11.5, active=True, game_foreground=True, located=True), (False, True))
        # Holding '2' on next tick does not re-trigger.
        self.assertEqual(switcher.step(11.6, active=True, game_foreground=True, located=True), (False, False))
        keys_down.clear()

        # Auto timer was pushed out to 11.5 + 2.8 = 14.3s, and fires '3'.
        self.assertEqual(switcher.step(12.9, active=True, game_foreground=True, located=True), (False, False))
        self.assertEqual(switcher.step(14.3, active=True, game_foreground=True, located=True), (True, False))
        self.assertEqual(sent, ["3"])

        # Within 0.25s self-press guard, our own '3' is ignored, but manual '1' is still detected and advances to '2'.
        keys_down.add(KEY_VK["3"])
        self.assertEqual(switcher.step(14.35, active=True, game_foreground=True, located=True), (False, False))
        keys_down.clear()
        keys_down.add(KEY_VK["1"])
        self.assertEqual(switcher.step(14.40, active=True, game_foreground=True, located=True), (False, True))
        keys_down.clear()
        self.assertEqual(switcher.step(17.20, active=True, game_foreground=True, located=True), (True, False))
        self.assertEqual(sent, ["3", "2"])

    def test_transient_foreground_loss_preserves_timer_until_grace_expires(self):
        sent = []
        switcher = AutoSwitcher(
            keys=["1", "2", "3"],
            interval=2.8,
            sender=lambda k: sent.append(k) or True,
            key_reader=lambda vk: False,
            fg_reset_grace=1.5,
        )
        switcher.step(10.0, active=True, game_foreground=True, mounted=True)  # next_press = 12.8
        # Short 0.5s foreground blip preserves next_press and fires promptly once foreground returns.
        switcher.step(12.6, active=True, game_foreground=False, mounted=True)
        switcher.step(13.0, active=True, game_foreground=False, mounted=True)
        self.assertGreater(switcher.next_press, 0.0)
        self.assertEqual(switcher.step(13.1, active=True, game_foreground=True, mounted=True), (True, False))
        self.assertEqual(sent, ["1"])

        # Prolonged foreground loss (>= 1.5s) resets next_press to 0.0.
        switcher.step(14.0, active=True, game_foreground=False, mounted=True)
        switcher.step(15.6, active=True, game_foreground=False, mounted=True)
        self.assertEqual(switcher.next_press, 0.0)

    def test_auto_sprint_fires_only_when_mounted_and_dash_ready(self):
        self.assertEqual(KEY_SCANCODES["shift"], 0x2A)
        self.assertNotIn("shift", KEY_VK)

        sprints = []
        keys_down = set()
        sprint = AutoSprint(
            min_interval=1.2,
            sender=lambda: sprints.append("shift") or True,
            key_reader=lambda vk: vk in keys_down,
        )

        # Guards: inactive, unmounted, or dash on cooldown never fire.
        self.assertFalse(sprint.step(1.0, active=False, game_foreground=True, located=True, mounted=True, dash_ready=True))
        self.assertFalse(sprint.step(1.2, active=True, game_foreground=True, located=True, mounted=False, dash_ready=True))
        self.assertFalse(sprint.step(1.4, active=True, game_foreground=True, located=True, mounted=True, dash_ready=False))
        self.assertEqual(sprints, [])

        # Shift / Alt / Win block sprint; Ctrl does NOT block sprint.
        for vk in (0x10, 0x12, 0x5B):
            keys_down.add(vk)
            self.assertFalse(sprint.step(2.0, active=True, game_foreground=True, located=True, mounted=True, dash_ready=True))
            self.assertEqual(sprint.last_block_reason, "modifier")
            keys_down.clear()

        keys_down.add(0x11)  # Ctrl held while flying descend still allows auto sprint
        self.assertTrue(sprint.step(2.2, active=True, game_foreground=True, located=True, mounted=True, dash_ready=True))
        keys_down.clear()

        # Respects min_interval.
        self.assertFalse(sprint.step(2.8, active=True, game_foreground=True, located=True, mounted=True, dash_ready=True))
        self.assertTrue(sprint.step(3.5, active=True, game_foreground=True, located=True, mounted=True, dash_ready=True))
        self.assertEqual(sprints, ["shift", "shift"])

    def test_admin_detection_and_restart_as_admin(self):
        with patch.object(autoswitch, "_process_elevated", return_value=True):
            self.assertTrue(is_process_admin())
            self.assertFalse(is_elevated_mismatch(12345))

        with patch.object(autoswitch, "_process_elevated", return_value=False):
            self.assertFalse(is_process_admin())

        if sys.platform == "win32":
            with patch("ctypes.windll.shell32.ShellExecuteW", return_value=42) as shell_exec:
                self.assertTrue(restart_as_admin())
            args = shell_exec.call_args.args
            self.assertEqual(args[1], "runas")
            self.assertIn("--wait-single", args[3])

            with patch("ctypes.windll.shell32.ShellExecuteW", return_value=5):
                self.assertFalse(restart_as_admin())


if __name__ == "__main__":
    unittest.main()
