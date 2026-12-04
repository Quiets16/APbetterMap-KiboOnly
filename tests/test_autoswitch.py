import ctypes as c
import sys
import unittest
from unittest.mock import patch

from bsm import autoswitch
from bsm.autoswitch import (DEFAULT_HOLD_KEYS, DISMOUNT_KEY_VK, INPUT, KEY_SCANCODES, KEY_VK,
                            AutoSprint, AutoSwitcher, DismountKeyWatcher,
                            is_elevated_mismatch, is_process_admin, resolve_hold_keys,
                            restart_as_admin)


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

        # Fires '1', then '2' (even while holding Shift); Ctrl blocks by default (hold_key),
        # and fires '3' once released after hold_resume_delay (0.35s).
        self.assertEqual(switcher.step(12.8, active=True, game_foreground=True, located=True), (True, False))
        keys_down.add(0x10)  # Shift does NOT block auto-switch
        self.assertEqual(switcher.step(15.6, active=True, game_foreground=True, located=True), (True, False))
        keys_down.clear()
        keys_down.add(0x11)  # Ctrl blocks by default in v1.2.1
        self.assertEqual(switcher.step(18.4, active=True, game_foreground=True, located=True), (False, False))
        self.assertEqual(switcher.last_block_reason, "hold_key")
        keys_down.clear()
        self.assertEqual(switcher.step(18.75, active=True, game_foreground=True, located=True), (True, False))
        self.assertEqual(switcher.step(21.55, active=True, game_foreground=True, located=True), (True, False))
        self.assertEqual(sent, ["1", "2", "3", "1"])

        # Alt / Win held blocks sending.
        for vk in (0x12, 0x5B, 0x5C):
            keys_down.add(vk)
            self.assertEqual(switcher.step(24.35, active=True, game_foreground=True, located=True), (False, False))
            self.assertEqual(switcher.last_block_reason, "modifier")
            keys_down.clear()

        # Pause suppresses sending until expiry.
        switcher.pause_for(3.0, now=24.35)
        self.assertEqual(switcher.step(27.25, active=True, game_foreground=True, located=True), (False, False))
        self.assertEqual(switcher.last_block_reason, "paused")
        self.assertEqual(switcher.step(27.35, active=True, game_foreground=True, located=True), (True, False))

    def test_resolve_hold_keys_accepts_names_ints_and_deduplicates(self):
        self.assertEqual(DEFAULT_HOLD_KEYS, ("space", "ctrl"))
        self.assertEqual(resolve_hold_keys(None), (0x20, 0x11))
        self.assertEqual(resolve_hold_keys([" Space ", "CTRL", "space", "invalid", True, 0x09, "tab"]), (0x20, 0x11, 0x09))
        self.assertEqual(resolve_hold_keys("shift"), (0x10,))
        self.assertEqual(resolve_hold_keys([]), ())

    def test_hold_keeps_counting_and_switches_after_delay_when_due(self):
        sent = []
        keys_down = set()
        switcher = AutoSwitcher(
            keys=["1", "2", "3"],
            interval=2.8,
            sender=lambda k: sent.append(k) or True,
            key_reader=lambda vk: vk in keys_down,
        )

        # Scenario 1: Holding Space right as mount starts arms next_press=12.8s instead of 0.0 -> 10.95s bug.
        keys_down.add(0x20)
        self.assertEqual(switcher.step(10.0, active=True, game_foreground=True, mounted=True), (False, False))
        self.assertEqual(switcher.last_block_reason, "hold_key")
        self.assertAlmostEqual(switcher.next_press, 12.8)
        self.assertEqual(switcher.step(10.6, active=True, game_foreground=True, mounted=True), (False, False))
        keys_down.clear()
        self.assertEqual(switcher.step(10.95, active=True, game_foreground=True, mounted=True), (False, False))
        self.assertEqual(switcher.step(12.79, active=True, game_foreground=True, mounted=True), (False, False))
        self.assertEqual(switcher.step(12.80, active=True, game_foreground=True, mounted=True), (True, False))
        self.assertEqual(sent, ["1"])

        # Scenario 2: Mid-cycle short jump (13.3 -> 14.3) counts toward 2.8s interval and fires on time at 15.6s.
        keys_down.add(0x20)
        self.assertEqual(switcher.step(13.3, active=True, game_foreground=True, mounted=True), (False, False))
        self.assertEqual(switcher.step(14.3, active=True, game_foreground=True, mounted=True), (False, False))
        keys_down.clear()
        self.assertAlmostEqual(switcher.next_press, 15.6)
        self.assertEqual(switcher.step(15.59, active=True, game_foreground=True, mounted=True), (False, False))
        self.assertEqual(switcher.step(15.60, active=True, game_foreground=True, mounted=True), (True, False))
        self.assertEqual(sent, ["1", "2"])

        # Scenario 3: Release close to deadline (18.2s) pushes next_press to 18.55s; switches right at 18.55s.
        keys_down.add(0x20)
        self.assertEqual(switcher.step(17.1, active=True, game_foreground=True, mounted=True), (False, False))
        self.assertEqual(switcher.step(18.2, active=True, game_foreground=True, mounted=True), (False, False))
        keys_down.clear()
        self.assertAlmostEqual(switcher.next_press, 18.55)
        self.assertEqual(switcher.step(18.40, active=True, game_foreground=True, mounted=True), (False, False))
        self.assertEqual(switcher.step(18.54, active=True, game_foreground=True, mounted=True), (False, False))
        self.assertEqual(switcher.step(18.55, active=True, game_foreground=True, mounted=True), (True, False))
        self.assertEqual(sent, ["1", "2", "3"])

        # Scenario 4: Long hold (> full 2.8s interval, 19.0 -> 24.0s) switches right after 0.35s delay (24.35s).
        keys_down.add(0x11)
        for t in (19.0, 21.5, 24.0):
            self.assertEqual(switcher.step(t, active=True, game_foreground=True, mounted=True), (False, False))
        keys_down.clear()
        self.assertAlmostEqual(switcher.next_press, 24.35)
        self.assertEqual(switcher.step(24.34, active=True, game_foreground=True, mounted=True), (False, False))
        self.assertEqual(switcher.step(24.35, active=True, game_foreground=True, mounted=True), (True, False))
        self.assertEqual(sent, ["1", "2", "3", "1"])

        # Manual key press while holding Space still updates cycle index & resets timer.
        keys_down.update((0x20, KEY_VK["2"]))
        self.assertEqual(switcher.step(25.0, active=True, game_foreground=True, mounted=True), (False, True))
        keys_down.clear()
        self.assertEqual(switcher.step(27.8, active=True, game_foreground=True, mounted=True), (True, False))
        self.assertEqual(sent, ["1", "2", "3", "1", "3"])

        # Disabling hold keys via configure(hold_keys=()) allows switching while holding Space/Ctrl.
        switcher.configure(hold_keys=())
        keys_down.update((0x20, 0x11))
        self.assertEqual(switcher.step(30.6, active=True, game_foreground=True, mounted=True), (True, False))
        self.assertEqual(sent[-1], "1")

    def test_dismount_key_watcher_rising_edge_and_modifiers(self):
        keys_down = set()
        watcher = DismountKeyWatcher(key_reader=lambda vk: vk in keys_down)

        # Not foreground or not mounted resets state and does not trigger.
        keys_down.add(DISMOUNT_KEY_VK)
        self.assertFalse(watcher.poll(game_foreground=False, mounted=True))
        self.assertFalse(watcher.poll(game_foreground=True, mounted=False))
        keys_down.clear()

        # Rising edge fires once; holding does not re-fire; release + re-press fires again.
        self.assertFalse(watcher.poll(game_foreground=True, mounted=True))
        keys_down.add(DISMOUNT_KEY_VK)
        self.assertTrue(watcher.poll(game_foreground=True, mounted=True))
        self.assertFalse(watcher.poll(game_foreground=True, mounted=True))
        keys_down.clear()
        self.assertFalse(watcher.poll(game_foreground=True, mounted=True))
        keys_down.add(DISMOUNT_KEY_VK)
        self.assertTrue(watcher.poll(game_foreground=True, mounted=True))
        keys_down.clear()
        self.assertFalse(watcher.poll(game_foreground=True, mounted=True))

        # Modifier combos (Ctrl/Alt/Win + T) do not trigger dismount, while Shift + T (sprinting) does.
        for mod in (0x11, 0x12, 0x5B, 0x5C):
            keys_down.update((mod, DISMOUNT_KEY_VK))
            self.assertFalse(watcher.poll(game_foreground=True, mounted=True))
            keys_down.clear()
            self.assertFalse(watcher.poll(game_foreground=True, mounted=True))
        keys_down.update((0x10, DISMOUNT_KEY_VK))
        self.assertTrue(watcher.poll(game_foreground=True, mounted=True))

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

    def test_star_bond_blocks_switch_and_sprint_and_ignores_card_selection_keys(self):
        sent = []
        sprints = []
        keys_down = set()
        switcher = AutoSwitcher(
            keys=["1", "2", "3"],
            interval=2.8,
            sender=lambda k: sent.append(k) or True,
            key_reader=lambda vk: vk in keys_down,
        )
        sprint = AutoSprint(
            min_interval=1.2,
            sender=lambda: sprints.append("shift") or True,
            key_reader=lambda vk: vk in keys_down,
        )

        # 正常骑乘先进入计时状态
        self.assertEqual(switcher.step(10.0, active=True, game_foreground=True, mounted=True), (False, False))
        self.assertGreater(switcher.next_press, 10.0)

        # 进入星结界面后即使到达切人时间点也绝对禁止切人与冲刺，并重置 next_press
        self.assertEqual(
            switcher.step(15.0, active=True, game_foreground=True, mounted=True, star_bond=True),
            (False, False),
        )
        self.assertEqual(switcher.last_block_reason, "star_bond")
        self.assertEqual(switcher.next_press, 0.0)
        self.assertFalse(
            sprint.step(15.0, active=True, game_foreground=True, mounted=True, dash_ready=True, star_bond=True)
        )
        self.assertEqual(sprint.last_block_reason, "star_bond")

        # 星结界面内玩家手动按 2 切星结卡，不应计为手动切人，也不递增角色下标
        prev_index = switcher.index
        keys_down.add(KEY_VK["2"])
        self.assertEqual(
            switcher.step(16.0, active=True, game_foreground=True, mounted=True, star_bond=True),
            (False, False),
        )
        self.assertEqual(switcher.index, prev_index)
        # 退出星结时仍按住 2 键也不会触发假上升沿，并需等满完整一轮间隔才切人
        self.assertEqual(
            switcher.step(16.5, active=True, game_foreground=True, mounted=True, star_bond=False),
            (False, False),
        )
        keys_down.clear()
        self.assertEqual(sent, [])
        self.assertEqual(sprints, [])
        # 退出后满 2.8s 正常恢复切人与冲刺
        self.assertEqual(
            switcher.step(19.3, active=True, game_foreground=True, mounted=True, star_bond=False),
            (True, False),
        )
        self.assertTrue(
            sprint.step(19.3, active=True, game_foreground=True, mounted=True, dash_ready=True, star_bond=False)
        )
        self.assertEqual(sent, ["1"])
        self.assertEqual(sprints, ["shift"])


if __name__ == "__main__":
    unittest.main()
