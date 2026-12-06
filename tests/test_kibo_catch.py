import unittest

import cv2
import numpy as np

from bsm.kibo_catch import (
    CatchFrame,
    CatchMonitor,
    _enhance_dark_text,
    _enhance_white_text,
    analyze_catch_frame,
    compute_frame_quality,
    detect_rainbow_talent,
    is_bottom_white_panel,
    is_whiteout_transition,
)


def _make_catch_canvas(w=1280, h=720, rainbow=False, gold_only=False, bg=(170, 140, 150)):
    img = np.full((h, w, 3), bg, dtype=np.uint8)
    # Bright pale bottom panel.
    img[int(h * 0.66):, :] = (232, 222, 228)
    # Centered green power pill.
    cv2.rectangle(
        img,
        (int(w * 0.43), int(h * 0.55)),
        (int(w * 0.57), int(h * 0.61)),
        (115, 190, 95),
        -1,
    )
    if rainbow or gold_only:
        cx = int(w / 2 + 0.24 * h)
        cy = int(0.28 * h)
        r = int(0.026 * h)
        cv2.circle(img, (cx, cy), r + 3, (255, 255, 255), -1)
        if rainbow:
            colors = [
                (90, 110, 255),   # coral/red
                (100, 210, 255),  # orange/yellow
                (255, 210, 90),   # cyan/sky
                (245, 140, 165),  # blue/lavender
                (200, 120, 255),  # pink/magenta
            ]
            for idx, col in enumerate(colors):
                start_ang = idx * 72
                cv2.ellipse(img, (cx, cy), (r, r), 0, start_ang, start_ang + 70, col, 4)
        else:
            cv2.circle(img, (cx, cy), r, (100, 210, 245), 4)
    return img


class KiboCatchTests(unittest.TestCase):
    def test_rejects_dark_whiteout_teleport_and_detail_screens(self):
        dark = np.full((720, 1280, 3), 30, dtype=np.uint8)
        self.assertFalse(analyze_catch_frame(dark, ocr_fn=lambda _: "异色小夜蝠").is_catch_screen)

        # 传送白屏过场：纯白/高亮过曝，即便中央带绿像素+右侧彩色块也必须拦截
        whiteout = _make_catch_canvas(rainbow=True, bg=(248, 248, 250))
        self.assertTrue(is_whiteout_transition(whiteout))
        res_tp = analyze_catch_frame(whiteout, ocr_fn=lambda _: "")
        self.assertFalse(res_tp.is_catch_screen)
        self.assertEqual(res_tp.reject_reason, "whiteout_transition")

        # 底部近乎纯白空屏在面板预检直接拦截
        pure_white_panel = np.full((180, 760, 3), 252, dtype=np.uint8)
        self.assertFalse(is_bottom_white_panel(pure_white_panel))

        # 无结算文字时仅靠绿色胶囊+闪光不再放行（彻底阻断过场动画/场景误触发）
        no_text_rainbow = _make_catch_canvas(rainbow=True)
        res_no_text = analyze_catch_frame(no_text_rainbow, ocr_fn=lambda _: "")
        self.assertFalse(res_no_text.is_catch_screen)
        self.assertEqual(res_no_text.reject_reason, "no_catch_anchor")

        # 奇波小屋 / 奇波详情页（底部或页眉黑名单）必须拦截
        kibo_house_rainbow = _make_catch_canvas(rainbow=True)
        self.assertFalse(analyze_catch_frame(
            kibo_house_rainbow,
            ocr_fn=lambda crop: "放生 整理 总评" if crop.shape[1] > 600 else "60 星彩森彩灵蝶",
        ).is_catch_screen)
        self.assertFalse(analyze_catch_frame(
            kibo_house_rainbow,
            ocr_fn=lambda crop: "奇波小屋 放生" if crop.shape[1] > 600 else "",
        ).is_catch_screen)
        res_detail_bot = analyze_catch_frame(
            kibo_house_rainbow,
            ocr_fn=lambda crop: "放生 资质 属性 技能" if crop.shape[1] > 600 else "60 异色小夜蝠",
        )
        self.assertFalse(res_detail_bot.is_catch_screen)
        self.assertEqual(res_detail_bot.reject_reason, "bot_blacklist")

        def detail_header_ocr(crop):
            if crop.shape[1] > 600:
                return "点击空白区域关闭 查看详情"
            if crop.shape[0] <= 70:  # 页眉 ROI (0..9%)
                return "奇波详情"
            return "60 星彩小夜蝠"

        res_detail_hdr = analyze_catch_frame(kibo_house_rainbow, ocr_fn=detail_header_ocr)
        self.assertFalse(res_detail_hdr.is_catch_screen)
        self.assertEqual(res_detail_hdr.reject_reason, "header_blacklist")

    def test_detects_normal_variant_star_and_view_detail_button_not_blacklisted(self):
        def fake_ocr(tl_text, bot_text="一键放生 查看详情 选择小屋"):
            def _ocr(crop):
                if crop.shape[1] > 600:
                    return bot_text
                if crop.shape[0] <= 70:
                    return ""
                return tl_text
            return _ocr

        normal_img = _make_catch_canvas(gold_only=True)
        res_norm = analyze_catch_frame(normal_img, ocr_fn=fake_ocr("60 小夜蝠"))
        self.assertTrue(res_norm.is_catch_screen)
        self.assertTrue(res_norm.strong_anchor)
        self.assertFalse(res_norm.is_special)

        variant_img = _make_catch_canvas(gold_only=True)
        res_var = analyze_catch_frame(variant_img, ocr_fn=fake_ocr("61 异色小夜蝠"))
        self.assertTrue(res_var.is_catch_screen)
        self.assertTrue(res_var.is_special)
        self.assertEqual(res_var.prefix, "异色")
        self.assertEqual(res_var.name, "异色小夜蝠")
        self.assertFalse(res_var.shiny)

        star_img = _make_catch_canvas(rainbow=True)
        res_star = analyze_catch_frame(star_img, ocr_fn=fake_ocr("61 星彩小夜蝠"))
        self.assertTrue(res_star.is_catch_screen)
        self.assertTrue(res_star.is_special)
        self.assertEqual(res_star.prefix, "星彩")
        self.assertTrue(res_star.shiny)

        rainbow_only = _make_catch_canvas(rainbow=True)
        self.assertTrue(detect_rainbow_talent(rainbow_only))
        self.assertFalse(detect_rainbow_talent(_make_catch_canvas(gold_only=True)))

        # 宽大横条彩虹背景特效（非圆形徽章）不应被连通块兜底误判为闪光
        wide_fx = _make_catch_canvas(gold_only=False)
        h, w = wide_fx.shape[:2]
        x1 = int(w / 2 + 0.12 * h)
        y1 = int(0.22 * h)
        stripe_w = int(0.32 * h)
        stripe_h = int(0.06 * h)
        for idx, col in enumerate(((80, 90, 250), (80, 220, 250), (250, 210, 80), (240, 110, 240))):
            sx = x1 + idx * (stripe_w // 4)
            cv2.rectangle(wide_fx, (sx, y1), (sx + stripe_w // 4, y1 + stripe_h), col, -1)
        self.assertFalse(detect_rainbow_talent(wide_fx))

    def test_catch_monitor_waits_for_stable_best_frame_and_upgrades(self):
        monitor = CatchMonitor(cooldown_seconds=5.0, stable_diff_threshold=3.0, settle_frames=2, max_buffer_seconds=0.9)
        shot_blur = np.full((40, 60, 3), 10, dtype=np.uint8)
        shot_mid = np.full((40, 60, 3), 20, dtype=np.uint8)
        shot_crisp = np.full((40, 60, 3), 30, dtype=np.uint8)
        shot_shiny = np.full((40, 60, 3), 40, dtype=np.uint8)

        # 动画淡入第 1 帧（frame_diff=None）：暂存不立刻落盘
        f1 = CatchFrame(True, True, prefix="异色", name="异色", shiny=False, strong_anchor=True, frame_diff=None, sharpness=8.0)
        self.assertIsNone(monitor.evaluate(f1, now=10.0, shot=shot_blur))

        # 动画未稳第 2 帧（frame_diff=9.5 > 3.0）：继续暂存并刷新更完整名称
        f2 = CatchFrame(True, True, prefix="异色", name="异色小夜蝠", shiny=False, strong_anchor=True, frame_diff=9.5, sharpness=14.0)
        self.assertIsNone(monitor.evaluate(f2, now=10.15, shot=shot_mid))

        # 静止第 1 帧（frame_diff=1.8）：streak=1，继续等待第 2 帧确认静止
        f3 = CatchFrame(True, True, prefix="异色", name="异色小夜蝠", shiny=False, strong_anchor=True, frame_diff=1.8, sharpness=22.0)
        self.assertIsNone(monitor.evaluate(f3, now=10.30, shot=shot_mid))

        # 静止第 2 帧（frame_diff=0.8，锐度最高）：落盘最佳清晰帧 shot_crisp！
        f4 = CatchFrame(True, True, prefix="异色", name="异色小夜蝠", shiny=False, strong_anchor=True, frame_diff=0.8, sharpness=26.0)
        action = monitor.evaluate(f4, now=10.45, shot=shot_crisp)
        self.assertIsNotNone(action)
        self.assertEqual(action[0], "new")
        self.assertEqual(action[1], f4)
        self.assertIs(action[2], shot_crisp)
        self.assertEqual(monitor.last_commit_reason, "settled")
        monitor.bind_id("c1")

        # 相同静止帧不再重复触发
        self.assertIsNone(monitor.evaluate(f4, now=10.60, shot=shot_crisp))

        # 后续延迟显露三星彩色天赋 -> 升级 c1 并替换截图
        f5 = CatchFrame(True, True, prefix="异色", name="异色小夜蝠", shiny=True, strong_anchor=True, frame_diff=0.7, sharpness=26.0)
        up = monitor.evaluate(f5, now=10.75, shot=shot_shiny)
        self.assertEqual(up, ("upgrade", "c1", f5, shot_shiny))

    def test_catch_monitor_flushes_best_buffered_frame_on_fast_skip_exit(self):
        monitor = CatchMonitor(cooldown_seconds=5.0, stable_diff_threshold=3.0, settle_frames=2, max_buffer_seconds=0.9)
        shot_fast = np.full((40, 60, 3), 55, dtype=np.uint8)

        # 玩家在首帧命中强锚点后秒点跳过，界面直接退出 -> flush_on_exit 立即保底提交
        f1 = CatchFrame(True, True, prefix="星彩", name="星彩咩咩", shiny=True, strong_anchor=True, frame_diff=None, sharpness=15.0)
        self.assertIsNone(monitor.evaluate(f1, now=20.0, shot=shot_fast))
        flushed = monitor.flush_on_exit(now=20.15)
        self.assertIsNotNone(flushed)
        self.assertEqual(flushed[0], "new")
        self.assertEqual(flushed[1], f1)
        self.assertIs(flushed[2], shot_fast)
        self.assertEqual(monitor.last_commit_reason, "early_exit")

        # 再次调用 flush_on_exit 不应重复产出
        self.assertIsNone(monitor.flush_on_exit(now=20.30))

        # 仅单帧弱锚点（无强锚点）早退时不误触发，防止瞬间闪屏误报
        f_weak = CatchFrame(True, True, prefix="异色", name="异色怪", shiny=False, strong_anchor=False, frame_diff=None)
        self.assertIsNone(monitor.evaluate(f_weak, now=30.0, shot=shot_fast))
        self.assertIsNone(monitor.flush_on_exit(now=30.15))

    def test_catch_monitor_blocks_duplicate_after_pause_and_fingerprint_across_reset(self):
        def _make_numbered_catch(title_text, stat_rows, bg_shift=0):
            img = _make_catch_canvas(w=1280, h=720, rainbow=False, gold_only=True,
                                     bg=(170 + bg_shift, 140, 150))
            cv2.putText(img, title_text, (45, 78), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (250, 250, 250), 2)
            cv2.rectangle(img, (480, 462), (800, 550), (242, 242, 245), -1)
            for idx, text in enumerate(stat_rows):
                cv2.putText(img, text, (495, 488 + idx * 24), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (55, 65, 80), 2)
            return img

        mon = CatchMonitor(cooldown_seconds=5.0, stable_diff_threshold=3.2, settle_frames=2)
        shot_a1 = _make_numbered_catch("66 YISE-A", ("HP 6947  ATK 418", "DEF 238  BRK 288", "CR 16.8  EX 138"), 0)
        shot_a2 = _make_numbered_catch("66 YISE-A", ("HP 6947  ATK 418", "DEF 238  BRK 288", "CR 16.8  EX 138"), 4)
        shot_b = _make_numbered_catch("42 XING-B", ("HP 3576  ATK 159", "DEF 204  BRK 160", "CR 14.9  EX 54"), 0)

        fa = CatchFrame(True, True, prefix="异色", name="异色布鲁达", shiny=False, strong_anchor=True,
                        frame_diff=1.1, sharpness=16.0)
        self.assertIsNone(mon.evaluate(fa, now=10.0, shot=shot_a1))
        act1 = mon.evaluate(fa, now=10.15, shot=shot_a1)
        self.assertIsNotNone(act1)
        self.assertEqual(act1[0], "new")
        mon.bind_id("cid_1")

        # 场景 1：结算页停留超过 5 秒冷却期间切窗/查看详情触发 flush_pending，切回同一结算页不得再截第二张
        self.assertIsNone(mon.flush_pending(now=12.0))
        self.assertIsNone(mon.evaluate(fa, now=17.5, shot=shot_a2))
        self.assertIsNone(mon.evaluate(fa, now=17.65, shot=shot_a2))
        # 但若延迟识别出三星闪光，仍应原地 upgrade 同一条记录 cid_1
        fa_shiny = CatchFrame(True, True, prefix="异色", name="异色布鲁达", shiny=True, strong_anchor=True,
                              frame_diff=0.6, sharpness=17.0)
        up = mon.evaluate(fa_shiny, now=17.8, shot=shot_a2)
        self.assertIsNotNone(up)
        self.assertEqual(up[:2], ("upgrade", "cid_1"))

        # 场景 2：即使意外触发了硬 reset (flush_on_exit)，45s 内同一只奇波的相同属性指纹仍应被拦截
        self.assertIsNone(mon.flush_on_exit(now=18.0))
        self.assertIsNone(mon.evaluate(fa, now=24.0, shot=shot_a2))
        self.assertIsNone(mon.evaluate(fa, now=24.15, shot=shot_a2))
        self.assertIsNone(mon.flush_on_exit(now=24.3))

        # 场景 3：真正抓到另一只不同奇波（属性/名称不同），正常记录新条目
        fb = CatchFrame(True, True, prefix="星彩", name="星彩雷灵苞", shiny=False, strong_anchor=True,
                        frame_diff=1.0, sharpness=17.0)
        self.assertIsNone(mon.evaluate(fb, now=30.0, shot=shot_b))
        act_b = mon.evaluate(fb, now=30.15, shot=shot_b)
        self.assertIsNotNone(act_b)
        self.assertEqual(act_b[0], "new")
        self.assertEqual(act_b[1].name, "星彩雷灵苞")

    def test_frame_quality_metrics_and_text_enhancers(self):
        img1 = _make_catch_canvas(w=1280, h=720, rainbow=True, bg=(185, 130, 160))
        img2 = img1.copy()
        img3 = _make_catch_canvas(w=1280, h=720, rainbow=True, bg=(120, 120, 120))
        t1, d1, s1 = compute_frame_quality(img1, None)
        self.assertIsNotNone(t1)
        self.assertIsNone(d1)
        self.assertGreater(s1, 0.0)
        t2, d2, _ = compute_frame_quality(img2, t1)
        self.assertAlmostEqual(d2, 0.0, places=3)
        _, d3, _ = compute_frame_quality(img3, t2)
        self.assertGreater(d3, 10.0)

        for w, h in ((1280, 720), (1920, 1080), (2560, 1440)):
            purple_rainbow = _make_catch_canvas(w=w, h=h, rainbow=True, bg=(185, 130, 160))
            self.assertTrue(detect_rainbow_talent(purple_rainbow), msg=f"failed rainbow at {w}x{h}")
            purple_gold = _make_catch_canvas(w=w, h=h, gold_only=True, bg=(185, 130, 160))
            self.assertFalse(detect_rainbow_talent(purple_gold), msg=f"failed gold at {w}x{h}")

        tl_crop = np.full((48, 320, 3), (130, 185, 150), dtype=np.uint8)
        cv2.putText(tl_crop, "51/60", (12, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (250, 250, 250), 2)
        enh_tl = _enhance_white_text(tl_crop)
        self.assertEqual(enh_tl.ndim, 3)
        self.assertGreater(enh_tl.shape[0], tl_crop.shape[0])
        self.assertLess(int(enh_tl.min()), 10)
        self.assertGreater(int(enh_tl.max()), 245)

        bot_crop = np.full((120, 600, 3), (232, 222, 228), dtype=np.uint8)
        cv2.putText(bot_crop, "CLOSE", (200, 70), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (70, 70, 70), 2)
        enh_bot = _enhance_dark_text(bot_crop)
        self.assertEqual(enh_bot.shape[:2], (240, 1200))


if __name__ == "__main__":
    unittest.main()
