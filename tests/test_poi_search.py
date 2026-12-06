import unittest

from bsm.poi import POIIndex, Point, filter_target_points, is_map_action_point, is_teleport_point, keep_point, point_map_action
from bsm.sweep import SweepTracker


class PoiSearchFilterTests(unittest.TestCase):
    def setUp(self):
        self.xysg = POIIndex([
            Point("k_near", "浮蝶", "可捕捉奇波", 1100.0, 1000.0),
            Point("k_mix", "小暮鸮、夜猫鸮", "可捕捉奇波", 2000.0, 1000.0),
            Point("k_exact", "夜猫鸮", "可捕捉奇波", 2600.0, 1000.0),
            Point("k_cov", "浮蝶", "可捕捉奇波", 1020.0, 1000.0),
            Point("b1", "森彩灵蝶", "地区首领", 3000.0, 1000.0),
            Point("tp1", "雾叶密林·星脉节点", "传送设施", 2500.0, 4100.0),
            Point("egg1", "普通的恩赞奇波蛋", "奇波蛋", 1500.0, 1500.0),
        ])
        self.fls = POIIndex([
            Point("f_bobo", "啵啵丁", "可捕捉奇波", 3200.0, 2200.0),
            Point("f_owl", "夜猫鸮", "可捕捉奇波", 3400.0, 2400.0),
            Point("f_boss", "蓝羽西格尼", "地区首领", 4000.0, 3000.0),
        ])
        self.pois = {"xysg": self.xysg, "fls": self.fls}
        self.sweep = SweepTracker(enabled=True, day="2026-12-06")
        # 覆盖 (1000, 1000) 附近 100m，使 k_cov (1020, 1000) 与 k_near (1100, 1000) 被覆盖
        self.sweep.record("xysg", 1000.0, 1000.0, mono=1.0)

    def test_is_teleport_point_classifies_categories(self):
        self.assertTrue(is_teleport_point(Point("t1", "测试节点", "传送设施", 0, 0)))
        self.assertTrue(is_teleport_point(Point("t2", "夏露露村", "星脉节点", 0, 0)))
        self.assertTrue(is_teleport_point(Point("t3", "夏露露村", "传送点", 0, 0)))
        # 6 只可传送地区首领归为 teleport，其余地区首领归为 track
        for boss_name in ("怯影之翼", "森彩灵蝶", "铁鬃霸主", "巨刺凶鸟", "角斗蜥", "炎鬃霸主"):
            boss = Point(f"b_{boss_name}", boss_name, "地区首领", 0, 0)
            self.assertEqual(point_map_action(boss), "teleport")
            self.assertTrue(is_teleport_point(boss))
            self.assertTrue(is_map_action_point(boss))
        other_boss = Point("b_other", "钻山蜥", "地区首领", 0, 0)
        self.assertEqual(point_map_action(other_boss), "track")
        self.assertFalse(is_teleport_point(other_boss))
        self.assertTrue(is_map_action_point(other_boss))
        # 不存在的「新芽山谷」传送点被过滤
        self.assertFalse(keep_point("新芽山谷", "传送设施"))
        self.assertFalse(keep_point("传送点", "传送点"))
        self.assertTrue(keep_point("雾叶密林·星脉节点", "传送设施"))
        self.assertFalse(is_teleport_point(Point("k1", "浮蝶", "可捕捉奇波", 0, 0)))
        self.assertFalse(is_map_action_point(Point("k1", "浮蝶", "可捕捉奇波", 0, 0)))
        self.assertFalse(is_teleport_point(None))

    def test_empty_query_respects_current_region_and_show_covered(self):
        items, hidden, cur_matches = filter_target_points(
            self.pois, "xysg", self.sweep, "", show_covered=False, origin=(1000.0, 1000.0),
        )
        # 空词仅列出当前区未覆盖奇波与首领（不含传送点、奇波蛋与跨区点）
        self.assertEqual([p.id for _, p, _ in items], ["k_mix", "k_exact", "b1"])
        self.assertEqual(hidden, 2)
        self.assertEqual([p.id for p in cur_matches], ["k_mix", "k_exact", "b1"])

        all_items, hidden_all, _ = filter_target_points(
            self.pois, "xysg", self.sweep, "", show_covered=True, origin=(1000.0, 1000.0),
        )
        self.assertEqual(hidden_all, 0)
        # 未覆盖排在前，已覆盖排在后并标记 covered=True
        self.assertEqual([p.id for _, p, cov in all_items if not cov], ["k_mix", "k_exact", "b1"])
        self.assertEqual([p.id for _, p, cov in all_items if cov], ["k_cov", "k_near"])

    def test_search_matches_cross_region_species_and_hidden_covered_count(self):
        # 在 xysg 搜索 fls 独占奇波「啵啵丁」应跨区找到
        items, hidden, cur = filter_target_points(
            self.pois, "xysg", self.sweep, "啵啵丁", show_covered=False, origin=(1000.0, 1000.0),
        )
        self.assertEqual(items, [("fls", self.fls.points[0], False)])
        self.assertEqual(cur, ())
        self.assertEqual(hidden, 0)

        # 搜索「夜猫鸮」：当前区优先于跨区，且物种精确匹配排前
        items_owl, _, cur_owl = filter_target_points(
            self.pois, "xysg", self.sweep, "夜猫鸮", show_covered=False, origin=(1000.0, 1000.0),
        )
        self.assertEqual([(reg, p.id) for reg, p, _ in items_owl], [
            ("xysg", "k_mix"), ("xysg", "k_exact"), ("fls", "f_owl"),
        ])
        self.assertEqual([p.id for p in cur_owl], ["k_mix", "k_exact"])

        # 全部已覆盖的「浮蝶」在 show_covered=False 时返回空列表但准确汇报 hidden_covered=2
        items_fd, hidden_fd, _ = filter_target_points(
            self.pois, "xysg", self.sweep, "浮蝶", show_covered=False, origin=(1000.0, 1000.0),
        )
        self.assertEqual(items_fd, [])
        self.assertEqual(hidden_fd, 2)

        # 开启 show_covered 后立刻可见
        items_fd_all, hidden_fd_all, cur_fd = filter_target_points(
            self.pois, "xysg", self.sweep, "浮蝶", show_covered=True, origin=(1000.0, 1000.0),
        )
        self.assertEqual(hidden_fd_all, 0)
        self.assertEqual([p.id for _, p, _ in items_fd_all], ["k_cov", "k_near"])
        self.assertEqual([p.id for p in cur_fd], ["k_cov", "k_near"])

        # 多关键词 AND（区域 + 首领）
        items_multi, _, _ = filter_target_points(
            self.pois, "xysg", self.sweep, "弗利斯 首领", show_covered=False,
        )
        self.assertEqual([(r, p.id) for r, p, _ in items_multi], [("fls", "f_boss")])

    def test_visible_force_show_bypasses_sweep_mask_and_low_zoom(self):
        mask = self.sweep.mask("xysg")
        # 默认不传 force_show：已扫奇波隐藏、低缩放只留地标（首领/传送）
        default_vis = self.xysg.visible((2000.0, 2000.0), 0.15, 800, 800, sweep_mask=mask)
        default_ids = {p.id for p in default_vis}
        self.assertNotIn("k_cov", default_ids)
        self.assertNotIn("k_mix", default_ids)
        self.assertIn("b1", default_ids)

        # 传入 force_show：已扫的 k_cov 与低缩放下的 k_mix 均强制可见
        forced_vis = self.xysg.visible(
            (2000.0, 2000.0), 0.15, 800, 800,
            sweep_mask=mask, force_show={"k_cov", "k_mix"},
        )
        forced_ids = {p.id for p in forced_vis}
        self.assertIn("k_cov", forced_ids)
        self.assertIn("k_mix", forced_ids)


if __name__ == "__main__":
    unittest.main()
