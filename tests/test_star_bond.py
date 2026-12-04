import unittest

import cv2
import numpy as np

from bsm.star_bond import (
    StarBondMonitor,
    StarBondObservation,
    inspect_star_bond_button,
    inspect_star_bond_cards,
    inspect_star_bond_state,
    star_bond_br_roi,
    star_bond_left_roi,
)
from tests.test_mount import (
    _make_flying_mount_canvas,
    _make_mobile_cloud_canvas,
    _make_mounted_canvas,
    _make_two_button_flying_canvas,
    _make_unmounted_canvas,
    _make_upstream_four_button_foot_canvas,
    _make_upstream_three_button_ground_canvas,
)


def _draw_star_bond_button(img, *, scale=None, alpha=0.82):
    """按游戏实测比例绘制右下角星结双同心圆靶心键（中心倾斜白卡 + 暗圆底 + 内外双环）。"""
    h, w = img.shape[:2]
    u = float(h) if scale is None else float(scale)
    cx = int(round(w - 0.155 * u))
    cy = int(round(h - 0.084 * u))
    r_inner = max(8, int(round(0.039 * u)))
    r_outer = max(18, int(round(0.083 * u)))

    # 暗底内盘
    overlay = img.copy()
    cv2.circle(overlay, (cx, cy), r_inner, (22, 22, 24), -1)
    cv2.addWeighted(overlay, alpha, img, 1.0 - alpha, 0, dst=img)

    # 内外双同心亮环（微淡金色/白色）
    thick = max(1, int(round(0.0025 * u)))
    cv2.circle(img, (cx, cy), r_inner, (218, 224, 206), thick, cv2.LINE_AA)
    cv2.circle(img, (cx, cy), r_outer, (205, 212, 192), thick, cv2.LINE_AA)

    # 中心倾斜白卡图标
    cw = max(4, int(round(0.011 * u)))
    ch = max(6, int(round(0.016 * u)))
    pts = np.array([
        [cx - cw, cy - ch],
        [cx + cw, cy - ch - 2],
        [cx + cw + 2, cy + ch],
        [cx - cw + 2, cy + ch + 2],
    ], dtype=np.int32)
    cv2.fillConvexPoly(img, pts, (248, 248, 248))


def _draw_star_bond_cards(img, count=5, selected=1, *, scale=None):
    """绘制左侧 1/2/3... 星结卡纵列（左暗圆标白字 + 右竖向卡牌 + 选中卡高亮白框）。"""
    h, w = img.shape[:2]
    u = float(h) if scale is None else float(scale)
    bx = int(round(0.036 * u))
    cx = int(round(0.106 * u))
    y_slots = (0.273, 0.391, 0.508, 0.602, 0.695)[:count]
    r_badge = max(5, int(round(0.012 * u)))
    card_hw = max(10, int(round(0.025 * u)))
    card_hh = max(16, int(round(0.040 * u)))
    font_s = max(0.32, u / 1600.0 * 0.95)
    t_px = max(1, int(round(u / 700.0)))

    for idx, y_frac in enumerate(y_slots):
        cy = int(round(y_frac * h))
        # 左侧圆形序号标
        cv2.circle(img, (bx, cy), r_badge, (72, 78, 70), -1)
        cv2.putText(img, str(idx + 1), (bx - max(2, int(0.004 * u)), cy + max(2, int(0.005 * u))),
                    cv2.FONT_HERSHEY_SIMPLEX, font_s, (240, 240, 240), t_px, cv2.LINE_AA)
        # 右侧卡牌外框 + 暗卡心 + 底部数量白字
        is_sel = idx == selected
        hw = int(round(card_hw * (1.14 if is_sel else 1.0)))
        hh = int(round(card_hh * (1.14 if is_sel else 1.0)))
        cv2.rectangle(img, (cx - hw, cy - hh), (cx + hw, cy + hh), (38, 44, 48), -1)
        cv2.ellipse(img, (cx, cy), (max(3, hw // 2), max(5, hh // 2)), 0, 0, 360, (195, 205, 210), max(1, t_px))
        cv2.ellipse(img, (cx, cy), (max(2, hw // 3), max(3, hh // 3)), 0, 0, 360, (24, 24, 26), -1)
        border_col = (245, 245, 232) if is_sel else (188, 195, 198)
        border_th = max(2, int(round(0.004 * u))) if is_sel else max(1, int(round(0.002 * u)))
        cv2.rectangle(img, (cx - hw, cy - hh), (cx + hw, cy + hh), border_col, border_th)


def _make_star_bond_canvas(w=1920, h=1080, *, cards=5, selected=1, bg=(62, 108, 70),
                           scale=None, include_button=True, include_cards=True):
    img = np.full((h, w, 3), bg, dtype=np.uint8)
    if include_button:
        _draw_star_bond_button(img, scale=scale)
    if include_cards and cards > 0:
        _draw_star_bond_cards(img, count=cards, selected=selected, scale=scale)
    return img


class StarBondTests(unittest.TestCase):
    def test_detects_star_bond_across_resolutions_backgrounds_and_card_counts(self):
        for w, h in ((1280, 720), (1920, 1080), (2560, 1440), (2560, 1600)):
            for bg in ((55, 95, 65), (215, 225, 235), (28, 36, 32)):
                for cards in (5, 3, 2, 1):
                    canvas = _make_star_bond_canvas(w, h, cards=cards, selected=0, bg=bg)
                    obs = inspect_star_bond_state(canvas, minimap_visible=False)
                    self.assertTrue(obs.active, f"failed {w}x{h} bg={bg} cards={cards}: {obs}")
                    self.assertTrue(obs.button_hit)
                    self.assertTrue(obs.cards_hit)

                    # ROI 局部裁剪路径必须与整帧一致
                    bx, by, bw, bh = star_bond_br_roi(w, h)
                    hit, strong, lay, _ = inspect_star_bond_button(canvas[by:by + bh, bx:bx + bw], (w, h))
                    self.assertTrue(hit, f"br roi failed {w}x{h} bg={bg}")
                    lx, ly, lw, lh = star_bond_left_roi(w, h)
                    cnt, glow, _, _ = inspect_star_bond_cards(
                        canvas[ly:ly + lh, lx:lx + lw], (w, h), roi_origin=(lx, ly), preferred_layout=lay
                    )
                    self.assertTrue(cnt >= 2 or (cnt == 1 and glow and strong))

    def test_adapts_base16x9_ui_scale_on_16x10_screen(self):
        w, h = 2560, 1600
        base = min(h, w * 9.0 / 16.0)
        canvas = _make_star_bond_canvas(w, h, cards=4, selected=1, bg=(75, 110, 80), scale=base)
        obs = inspect_star_bond_state(canvas, minimap_visible=False)
        self.assertTrue(obs.active, str(obs))
        self.assertIn(obs.layout, ("height", "base16x9"))

    def test_requires_all_three_conditions_minimap_button_and_cards(self):
        full = _make_star_bond_canvas(1920, 1080, cards=5)
        # 1) 小地图可见时直接跳过并判 False
        obs_mm = inspect_star_bond_state(full, minimap_visible=True)
        self.assertFalse(obs_mm.active)
        self.assertEqual(obs_mm.reason, "minimap_visible")

        # 2) 只有左侧卡牌、没有右下角星结键 -> False
        cards_only = _make_star_bond_canvas(1920, 1080, cards=5, include_button=False, include_cards=True)
        obs_no_btn = inspect_star_bond_state(cards_only, minimap_visible=False)
        self.assertFalse(obs_no_btn.active)
        self.assertEqual(obs_no_btn.reason, "no_button")

        # 3) 只有右下角星结键、没有左侧 1/2/3 卡列 -> False
        btn_only = _make_star_bond_canvas(1920, 1080, cards=0, include_button=True, include_cards=False)
        obs_no_cards = inspect_star_bond_state(btn_only, minimap_visible=False)
        self.assertFalse(obs_no_cards.active)
        self.assertTrue(obs_no_cards.button_hit)
        self.assertEqual(obs_no_cards.reason, "no_cards")

    def test_rejects_normal_mount_foot_mobile_and_blank_frames(self):
        negatives = [
            ("mounted_1080", _make_mounted_canvas(1920, 1080, True)),
            ("mounted_sky", _make_mounted_canvas(1920, 1080, True, bg=(235, 225, 215), alpha=0.58, shadow=True)),
            ("flying_4slot", _make_flying_mount_canvas(2560, 1440, True)),
            ("flying_2btn", _make_two_button_flying_canvas(2560, 1440, True)),
            ("ground_3btn", _make_upstream_three_button_ground_canvas(2560, 1440, True)),
            ("foot_4btn", _make_upstream_four_button_foot_canvas(2560, 1440)),
            ("unmounted", _make_unmounted_canvas(1920, 1080)),
            ("mobile", _make_mobile_cloud_canvas(1920, 1080, True)),
            ("black", np.zeros((1080, 1920, 3), dtype=np.uint8)),
            ("white", np.full((1080, 1920, 3), 240, dtype=np.uint8)),
        ]
        for name, frame in negatives:
            obs = inspect_star_bond_state(frame, minimap_visible=False)
            self.assertFalse(obs.active, f"false positive on {name}: {obs}")

    def test_star_bond_monitor_asymmetric_hysteresis(self):
        mon = StarBondMonitor(release_frames=2)
        hit = StarBondObservation(active=True, button_hit=True, cards_hit=True, reason="star_bond_full")
        miss = StarBondObservation(active=False, reason="no_button")

        # 进入 0 帧延迟立即激活
        self.assertTrue(mon.update(hit, minimap_visible=False))
        self.assertTrue(mon.active)
        # 小地图仍不可见时单帧特效遮挡不闪退
        self.assertTrue(mon.update(miss, minimap_visible=False))
        # 连续 2 帧未命中才解除
        self.assertFalse(mon.update(miss, minimap_visible=False))
        # 再次进入后，只要小地图恢复可见，立即 0 延迟解除
        self.assertTrue(mon.update(hit, minimap_visible=False))
        self.assertFalse(mon.update(hit, minimap_visible=True))
        self.assertFalse(mon.active)


if __name__ == "__main__":
    unittest.main()
