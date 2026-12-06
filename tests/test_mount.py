import unittest

import cv2
import numpy as np

from bsm.mount import (MOBILE_MAIN_BUTTON, MOBILE_SKILL_BUTTONS, MOUNT_TEXT_BANDS, MountMonitor,
                       MountObservation, MountState, detect_flight_keycaps, detect_mount_state,
                       inspect_mobile_mount_state, inspect_mount_state, mount_from_text, mount_roi,
                       mount_text_bands, mount_text_scale)


def _draw_circle_slot(img, dx_h, cy_h, *, dark_bg=40, ring_v=None, icon=None,
                      scale=None, alpha=1.0):
    h, w = img.shape[:2]
    u = float(h) if scale is None else float(scale)
    cx = int(round(w - dx_h * u))
    cy = int(round(h - (1.0 - cy_h) * u))
    r_disc = max(7, int(round(0.029 * u)))
    r_in = max(6, int(round(0.023 * u)))
    if alpha >= 0.999:
        cv2.circle(img, (cx, cy), r_disc, (dark_bg, dark_bg, dark_bg), -1)
    else:
        overlay = img.copy()
        cv2.circle(overlay, (cx, cy), r_disc, (dark_bg, dark_bg, dark_bg), -1)
        cv2.addWeighted(overlay, alpha, img, 1.0 - alpha, 0, dst=img)
    if ring_v is not None:
        cv2.circle(img, (cx, cy), int(round(0.031 * u)), (ring_v, ring_v, ring_v), max(2, int(round(0.004 * u))))
    if icon == "wing":
        cv2.ellipse(img, (cx, cy), (int(r_in * 0.78), int(r_in * 0.35)), -20, 0, 360, (245, 245, 245), -1)
    elif icon == "digit":
        dw = max(2, int(round(r_in * 0.28)))
        cv2.rectangle(img, (cx - dw, cy - int(r_in * 0.48)), (cx + dw, cy + int(r_in * 0.48)), (225, 225, 225), -1)
    elif icon == "bright":
        cv2.circle(img, (cx, cy), int(r_in * 0.65), (235, 235, 235), -1)


def _draw_keycap(img, dx_h, label="Shift", *, scale=None, shadow=False):
    h, w = img.shape[:2]
    u = float(h) if scale is None else float(scale)
    cx = int(round(w - dx_h * u))
    y = int(round(h - 0.025 * u))
    font_scale = max(0.35, u / 1440.0 * 0.85)
    origin = (cx - int(0.022 * u), y)
    if shadow:
        cv2.putText(img, label, origin, cv2.FONT_HERSHEY_SIMPLEX, font_scale, (150, 150, 150), 4)
    cv2.putText(img, label, origin, cv2.FONT_HERSHEY_SIMPLEX, font_scale, (250, 250, 250), 2)


def _make_mounted_canvas(w=1280, h=720, dash_ready=True, bg=(85, 115, 70),
                         alpha=1.0, shadow=False, scale=None):
    img = np.full((h, w, 3), bg, dtype=np.uint8)
    _draw_circle_slot(img, 0.068, 0.922, dark_bg=45, ring_v=None, icon="bright", scale=scale, alpha=alpha)
    _draw_circle_slot(img, 0.152, 0.925, dark_bg=38, ring_v=None,
                      icon="wing" if dash_ready else "digit", scale=scale, alpha=alpha)
    _draw_circle_slot(img, 0.225, 0.925, dark_bg=45, ring_v=None, icon=None, scale=scale, alpha=alpha)
    _draw_keycap(img, 0.152, "Shift", scale=scale, shadow=shadow)
    _draw_keycap(img, 0.225, "Space", scale=scale, shadow=shadow)
    return img


def _make_flying_mount_canvas(w=2560, h=1440, dash_ready=True, bg=(235, 225, 215),
                              shift_at=0.152, space_at=0.225, ctrl_at=0.308, hide_shift_keycap=False):
    img = np.full((h, w, 3), bg, dtype=np.uint8)
    _draw_circle_slot(img, 0.068, 0.922, dark_bg=35, ring_v=None, icon="bright", alpha=0.6)
    _draw_circle_slot(img, 0.152, 0.925, dark_bg=32, ring_v=None,
                      icon="wing" if (dash_ready and shift_at == 0.152) else "digit", alpha=0.6)
    _draw_circle_slot(img, 0.225, 0.925, dark_bg=35, ring_v=None,
                      icon="wing" if (dash_ready and shift_at == 0.225) else "bright", alpha=0.6)
    _draw_circle_slot(img, 0.308, 0.926, dark_bg=35, ring_v=None, icon="digit", alpha=0.6)
    if not hide_shift_keycap:
        _draw_keycap(img, shift_at, "Shift", shadow=True)
    _draw_keycap(img, space_at, "Space", shadow=True)
    _draw_keycap(img, ctrl_at, "Ctrl", shadow=True)
    return img


def _make_unmounted_canvas(w=1280, h=720, bg=(95, 130, 80)):
    img = np.full((h, w, 3), bg, dtype=np.uint8)
    _draw_circle_slot(img, 0.068, 0.922, dark_bg=110, ring_v=230, icon="bright")
    _draw_circle_slot(img, 0.152, 0.925, dark_bg=115, ring_v=210, icon="bright")
    _draw_circle_slot(img, 0.225, 0.925, dark_bg=120, ring_v=210, icon="bright")
    _draw_circle_slot(img, 0.308, 0.926, dark_bg=125, ring_v=None, icon="bright")
    _draw_keycap(img, 0.068, "R")
    _draw_keycap(img, 0.152, "E")
    _draw_keycap(img, 0.225, "Q")
    _draw_keycap(img, 0.308, "Shift")
    return img


def _make_two_button_flying_canvas(w=2560, h=1440, dash_ready=True, dim_cooldown=False,
                                   bg=(85, 115, 70)):
    img = np.full((h, w, 3), bg, dtype=np.uint8)
    _draw_circle_slot(img, 0.160, 0.922, dark_bg=45, ring_v=None, icon="bright", alpha=0.8)
    if dash_ready:
        _draw_circle_slot(img, 0.082, 0.922, dark_bg=40, ring_v=None, icon="wing", alpha=0.8)
    elif dim_cooldown:
        # Issue #1 translucent dim cooldown: lighter translucent disc + dim glyph
        _draw_circle_slot(img, 0.082, 0.922, dark_bg=120, ring_v=None, icon=None, alpha=0.65)
        cx = int(round(w - 0.082 * h))
        cy = int(round(h - (1.0 - 0.922) * h))
        cv2.ellipse(img, (cx, cy), (max(5, int(0.017 * h)), max(3, int(0.008 * h))), -20, 0, 360,
                    (138, 138, 138), -1)
    else:
        _draw_circle_slot(img, 0.082, 0.922, dark_bg=40, ring_v=None, icon="digit", alpha=0.8)
    _draw_keycap(img, 0.160, "Space")
    _draw_keycap(img, 0.082, "Shift")
    return img


def _make_upstream_three_button_ground_canvas(w=2560, h=1440, dash_ready=True, bg=(90, 120, 80)):
    img = np.full((h, w, 3), bg, dtype=np.uint8)
    _draw_circle_slot(img, 0.250, 0.925, dark_bg=45, ring_v=None, icon="bright")
    _draw_circle_slot(img, 0.171, 0.925, dark_bg=38, ring_v=None, icon="wing" if dash_ready else "digit")
    _draw_circle_slot(img, 0.075, 0.922, dark_bg=45, ring_v=None, icon="bright")
    _draw_keycap(img, 0.250, "Space")
    _draw_keycap(img, 0.171, "Shift")
    _draw_keycap(img, 0.075, "E")
    return img


def _make_upstream_four_button_foot_canvas(w=2560, h=1440, bg=(90, 120, 80)):
    img = np.full((h, w, 3), bg, dtype=np.uint8)
    for dx, key in ((0.342, "Shift"), (0.256, "Q"), (0.165, "E"), (0.074, "R")):
        _draw_circle_slot(img, dx, 0.925, dark_bg=115, ring_v=215, icon="bright")
        _draw_keycap(img, dx, key)
    return img


def _make_mobile_cloud_canvas(w=1920, h=1080, mounted=True, show_hud=True):
    img = np.full((h, w, 3), (70, 95, 65), dtype=np.uint8)
    if not show_hud:
        return img
    mx = int(round(w - MOBILE_MAIN_BUTTON[0] * h))
    my = int(round(MOBILE_MAIN_BUTTON[1] * h))
    mr = int(round(MOBILE_MAIN_BUTTON[2] * h))
    cv2.circle(img, (mx, my), mr, (240, 240, 240), 2)
    if not mounted:
        for dx, cy, r in MOBILE_SKILL_BUTTONS:
            sx = int(round(w - dx * h))
            sy = int(round(cy * h))
            sr = int(round(r * h))
            cv2.circle(img, (sx, sy), sr, (240, 240, 240), 1)
    return img


class MountTests(unittest.TestCase):
    def test_detects_mounted_ready_cooldown_and_unmounted(self):
        for w, h in ((1024, 640), (1920, 1080), (2560, 1440)):
            for full, expected in (
                (_make_mounted_canvas(w, h, dash_ready=True), MountState(True, True)),
                (_make_mounted_canvas(w, h, dash_ready=False), MountState(True, False)),
                (_make_unmounted_canvas(w, h), MountState(False, False)),
            ):
                self.assertEqual(detect_mount_state(full), expected)
                rx, ry, rw, rh = mount_roi(w, h)
                crop = full[ry:ry + rh, rx:rx + rw]
                self.assertEqual(detect_mount_state(crop, (w, h)), expected)

        self.assertEqual(detect_mount_state(np.zeros((720, 1280, 3), dtype=np.uint8)), MountState(False, False))
        self.assertEqual(detect_mount_state(np.full((720, 1280, 3), 240, dtype=np.uint8)), MountState(False, False))

    def test_detects_mounted_over_bright_sky_and_sunlit_backgrounds(self):
        for bg in ((235, 225, 215), (210, 235, 240), (70, 215, 195)):
            for dash_ready in (True, False):
                full = _make_mounted_canvas(
                    1920, 1080, dash_ready=dash_ready, bg=bg, alpha=0.58, shadow=True
                )
                expected = MountState(True, dash_ready)
                self.assertEqual(detect_mount_state(full), expected, f"bg={bg} dash={dash_ready}")
                rx, ry, rw, rh = mount_roi(1920, 1080)
                crop = full[ry:ry + rh, rx:rx + rw]
                self.assertEqual(detect_mount_state(crop, (1920, 1080)), expected)

    def test_detects_flying_mount_four_slot_layout_and_rejects_noisy_on_foot(self):
        # 4-slot flying mount over bright sky (Shift + Space + Ctrl)
        flying = _make_flying_mount_canvas(2560, 1440, dash_ready=True)
        obs = inspect_mount_state(flying)
        self.assertEqual(obs.kind, "mounted")
        self.assertEqual(obs.state, MountState(True, True))

        # Flying mount where Shift keycap is washed out by glare, but Space + Ctrl + dark discs remain
        glare = _make_flying_mount_canvas(2560, 1440, dash_ready=False, hide_shift_keycap=True)
        obs_glare = inspect_mount_state(glare)
        self.assertEqual(obs_glare.kind, "mounted")
        self.assertTrue(obs_glare.state.mounted)

        # Flying mount with swapped Space(s2) / Shift(s3) / Ctrl(s4)
        swapped = _make_flying_mount_canvas(2560, 1440, dash_ready=True, shift_at=0.225, space_at=0.152)
        self.assertTrue(detect_mount_state(swapped).mounted)

        # On-foot HUD with stray bright pebble near s2("E") must still classify as on_foot
        foot = _make_unmounted_canvas(1920, 1080)
        cx_s2 = int(round(1920 - 0.152 * 1080))
        cv2.circle(foot, (cx_s2 + int(0.025 * 1080), int(0.972 * 1080)), 3, (250, 250, 250), -1)
        obs_foot = inspect_mount_state(foot)
        self.assertEqual(obs_foot.kind, "on_foot")
        self.assertEqual(obs_foot.state, MountState(False, False))

    def test_adapts_base16x9_layout_on_16x10_resolution(self):
        w, h = 2560, 1600
        base = min(h, w * 9.0 / 16.0)  # 1440
        full = _make_mounted_canvas(w, h, dash_ready=True, bg=(200, 220, 180),
                                    alpha=0.65, shadow=True, scale=base)
        obs = inspect_mount_state(full)
        self.assertEqual(obs.kind, "mounted")
        self.assertEqual(obs.layout, "base16x9")
        self.assertEqual(obs.state, MountState(True, True))

        rx, ry, rw, rh = mount_roi(w, h)
        crop = full[ry:ry + rh, rx:rx + rw]
        obs_crop = inspect_mount_state(crop, (w, h))
        self.assertEqual(obs_crop.state, MountState(True, True))
        self.assertEqual(obs_crop.layout, "base16x9")

    def test_mount_monitor_debounce_and_reset(self):
        mon = MountMonitor(drop_frames=2, enter_frames=2)
        # Single stray mounted frame must NOT enter mounted state (anti-false-positive).
        self.assertEqual(mon.update(MountState(True, True)), MountState(False, False))
        # Interrupted by non-mount frame resets enter counter.
        self.assertEqual(mon.update(MountState(False, False)), MountState(False, False))
        self.assertEqual(mon.update(MountState(True, True)), MountState(False, False))
        # Second consecutive mounted frame confirms mounted=True.
        self.assertEqual(mon.update(MountState(True, True)), MountState(True, True))
        # Single non-mount frame holds mounted=True (clears dash_ready for safety).
        self.assertEqual(mon.update(MountState(False, False)), MountState(True, False))
        # Second consecutive non-mount frame drops mounted=False.
        self.assertEqual(mon.update(MountState(False, False)), MountState(False, False))

        mon.update(MountState(True, False))
        mon.update(MountState(True, False))
        self.assertEqual(mon.state, MountState(True, False))
        mon.reset()
        self.assertEqual(mon.state, MountState(False, False))

    def test_mount_monitor_three_tier_hysteresis(self):
        mon = MountMonitor(enter_frames=2, on_foot_drop_frames=2, no_hud_drop_frames=3, uncertain_drop_frames=6)
        mounted_obs = MountObservation(MountState(True, True), kind="mounted", layout="base16x9")
        on_foot_obs = MountObservation(MountState(False, False), kind="on_foot", layout="base16x9")
        no_hud_obs = MountObservation(MountState(False, False), kind="no_hud")
        uncertain_obs = MountObservation(MountState(False, False), kind="uncertain", reason="s2_disc")

        # 0) Single mounted frame stays unmounted and does not pollute preferred_layout.
        self.assertEqual(mon.update_observation(mounted_obs), MountState(False, False))
        self.assertIsNone(mon.preferred_layout)
        # 1) Second consecutive mounted frame enters mounted; on_foot drops fast in 2 frames.
        self.assertEqual(mon.update_observation(mounted_obs), MountState(True, True))
        self.assertEqual(mon.preferred_layout, "base16x9")
        self.assertEqual(mon.update_observation(on_foot_obs), MountState(True, False))
        self.assertEqual(mon.update_observation(on_foot_obs), MountState(False, False))

        # 2) no_hud (menu/catch screen) drops in 3 frames
        self.assertEqual(mon.update_observation(mounted_obs), MountState(False, False))
        self.assertEqual(mon.update_observation(mounted_obs), MountState(True, True))
        self.assertEqual(mon.update_observation(no_hud_obs), MountState(True, False))
        self.assertEqual(mon.update_observation(no_hud_obs), MountState(True, False))
        self.assertEqual(mon.update_observation(no_hud_obs), MountState(False, False))

        # 3) uncertain (glare/VFX) holds for 5 frames and drops on 6th
        self.assertEqual(mon.update_observation(mounted_obs), MountState(False, False))
        self.assertEqual(mon.update_observation(mounted_obs), MountState(True, True))
        for _ in range(5):
            self.assertEqual(mon.update_observation(uncertain_obs), MountState(True, False))
        # Recovery before 6th frame resets absence counter immediately (already mounted).
        self.assertEqual(mon.update_observation(mounted_obs), MountState(True, True))
        for _ in range(5):
            self.assertEqual(mon.update_observation(uncertain_obs), MountState(True, False))
        self.assertEqual(mon.update_observation(uncertain_obs), MountState(False, False))

    def test_detects_issue1_two_button_flying_hud_and_dim_cooldown(self):
        for w, h in ((1280, 720), (1920, 1080), (2560, 1440)):
            for label, canvas, expected in (
                ("ready", _make_two_button_flying_canvas(w, h, dash_ready=True), MountState(True, True)),
                ("digit_cd", _make_two_button_flying_canvas(w, h, dash_ready=False), MountState(True, False)),
                ("dim_cd", _make_two_button_flying_canvas(w, h, dash_ready=False, dim_cooldown=True), MountState(True, False)),
            ):
                with self.subTest(size=(w, h), case=label):
                    obs = inspect_mount_state(canvas)
                    self.assertEqual(obs.kind, "mounted")
                    self.assertEqual(obs.state, expected)
                    rx, ry, rw, rh = mount_roi(w, h)
                    crop = canvas[ry:ry + rh, rx:rx + rw]
                    self.assertEqual(detect_mount_state(crop, (w, h)), expected)

    def test_detects_upstream_three_button_mount_and_four_button_on_foot(self):
        ground_ready = _make_upstream_three_button_ground_canvas(2560, 1440, dash_ready=True)
        obs_ready = inspect_mount_state(ground_ready)
        self.assertEqual(obs_ready.kind, "mounted")
        self.assertEqual(obs_ready.state, MountState(True, True))

        ground_cd = _make_upstream_three_button_ground_canvas(2560, 1440, dash_ready=False)
        obs_cd = inspect_mount_state(ground_cd)
        self.assertEqual(obs_cd.kind, "mounted")
        self.assertEqual(obs_cd.state, MountState(True, False))

        foot = _make_upstream_four_button_foot_canvas(2560, 1440)
        obs_foot = inspect_mount_state(foot)
        self.assertEqual(obs_foot.kind, "on_foot")
        self.assertEqual(obs_foot.state, MountState(False, False))

    def test_rejects_wide_bottom_banner_and_handles_mobile_cloud_hud(self):
        # Wide white subtitle/banner at bottom must not trigger mount detection
        banner = np.full((1080, 1920, 3), (50, 60, 70), dtype=np.uint8)
        cv2.rectangle(banner, (1250, 1042), (1860, 1068), (245, 245, 245), -1)
        self.assertFalse(detect_mount_state(banner).mounted)

        # Mobile cloud UI: main button alone -> mounted; main + 2 skill buttons -> on_foot; none -> no_hud
        mob_mount = _make_mobile_cloud_canvas(1280, 720, mounted=True, show_hud=True)
        self.assertEqual(inspect_mobile_mount_state(mob_mount).kind, "mounted")

        mob_foot = _make_mobile_cloud_canvas(1280, 720, mounted=False, show_hud=True)
        self.assertEqual(inspect_mobile_mount_state(mob_foot).kind, "on_foot")

        mob_none = _make_mobile_cloud_canvas(1280, 720, show_hud=False)
        self.assertEqual(inspect_mobile_mount_state(mob_none).kind, "no_hud")

    def test_keycap_foot_row_vetoes_fixed_slot_and_blocks_16x10_flip(self):
        from bsm.mount import _select_pc_observation
        obs_a = MountObservation(MountState(True, True), kind="mounted", reason="standard", layout="base16x9")
        obs_b = MountObservation(MountState(False, False), kind="on_foot", reason="keycap_foot_row", layout="base16x9")
        selected = _select_pc_observation(obs_a, obs_b)
        self.assertEqual(selected.kind, "on_foot")
        self.assertEqual(selected.reason, "keycap_foot_row")

        # 16:10 (2560x1600) walking HUD aligned to height: even if fixed slots miss on height,
        # keycap_foot_row must lock on_foot and never flip to base16x9 mounted.
        w, h = 2560, 1600
        foot_16x10 = np.full((h, w, 3), (210, 215, 220), dtype=np.uint8)
        for dx, key in ((0.307, "Shift"), (0.230, "Q"), (0.148, "E"), (0.067, "R")):
            _draw_circle_slot(foot_16x10, dx, 0.925, dark_bg=130, ring_v=None, icon="bright")
            _draw_keycap(foot_16x10, dx, key, shadow=True)
        obs = inspect_mount_state(foot_16x10, preferred_layout="height")
        self.assertEqual(obs.kind, "on_foot")
        self.assertFalse(obs.state.mounted)

    def test_rejects_overwide_glare_edge_triple_and_nodisc_pair(self):
        # 1) Over-wide glare bar (>0.055) under s2 must NOT qualify as Shift keycap for standard mount.
        w, h = 1920, 1080
        glare = np.full((h, w, 3), (120, 130, 110), dtype=np.uint8)
        _draw_circle_slot(glare, 0.152, 0.925, dark_bg=40, ring_v=None, icon="wing")
        cx_s2 = int(round(w - 0.152 * h))
        y_k = int(round(h - 0.025 * h))
        cv2.rectangle(glare, (cx_s2 - int(0.034 * h), y_k - 6), (cx_s2 + int(0.034 * h), y_k + 6), (250, 250, 250), -1)
        obs_glare = inspect_mount_state(glare)
        self.assertFalse(obs_glare.state.mounted)

        # 2) Flush right-edge 3-blob row (dx=0.014 NVIDIA overlay icon + Space/Shift two-button mount)
        #    must NOT match keycap_triple, and MUST still recognize the genuine two-button mount as keycap_pair!
        edge_ui = np.full((h, w, 3), (85, 115, 70), dtype=np.uint8)
        _draw_circle_slot(edge_ui, 0.144, 0.925, dark_bg=45, ring_v=None, icon="bright")
        _draw_circle_slot(edge_ui, 0.074, 0.925, dark_bg=40, ring_v=None, icon="wing")
        _draw_keycap(edge_ui, 0.144, "Space")
        _draw_keycap(edge_ui, 0.074, "Shift")
        # Single narrow white glyph at dx=0.014 from right edge
        x_edge = int(round(w - 0.014 * h))
        cv2.rectangle(edge_ui, (x_edge - 4, y_k - 10), (x_edge + 4, y_k + 2), (250, 250, 250), -1)
        obs_edge = inspect_mount_state(edge_ui)
        self.assertNotEqual(obs_edge.reason, "keycap_triple")
        self.assertEqual(obs_edge.reason, "keycap_pair")
        self.assertEqual(obs_edge.state, MountState(True, True))

        # 3) Two wide labels over textured bright terrain with NO genuine dark discs must NOT match keycap_pair.
        nodisc = np.full((h, w, 3), (175, 180, 170), dtype=np.uint8)
        # Mild bright speckle above labels (triggers rim/inner p95 variance without dark discs)
        for dx in (0.147, 0.074):
            cx = int(round(w - dx * h))
            cy = int(round(h - 0.075 * h))
            cv2.circle(nodisc, (cx, cy), 4, (240, 240, 240), -1)
            _draw_keycap(nodisc, dx, "Shift", shadow=True)
        obs_nodisc = inspect_mount_state(nodisc)
        self.assertFalse(obs_nodisc.state.mounted)

    def test_butterfly_two_button_with_right_edge_overlay_icon_16x9_and_4k(self):
        # 复现 v1.3.1 回归：16:9 下蝴蝶双按钮 Space(0.160)/Shift(0.082) + 右下角 0.016 窄白块（NVIDIA 浮标）
        for w, h in ((1920, 1080), (2560, 1440), (3840, 2160)):
            for dash_ready in (True, False):
                with self.subTest(size=(w, h), dash=dash_ready):
                    canvas = _make_two_button_flying_canvas(w, h, dash_ready=dash_ready)
                    y_k = int(round(h - 0.025 * h))
                    x_edge = int(round(w - 0.016 * h))
                    half_w = max(2, int(round(0.0045 * h)))
                    half_h = max(4, int(round(0.008 * h)))
                    cv2.rectangle(canvas, (x_edge - half_w, y_k - half_h), (x_edge + half_w, y_k + half_h),
                                  (250, 250, 250), -1)
                    obs = inspect_mount_state(canvas)
                    self.assertEqual(obs.kind, "mounted")
                    self.assertEqual(obs.reason, "keycap_pair")
                    self.assertEqual(obs.state, MountState(True, dash_ready))

    def test_detects_vertical_flight_keycaps_for_pure_flying_mounts(self):
        for w, h in ((1920, 1080), (2560, 1440), (3840, 2160)):
            with self.subTest(size=(w, h)):
                rx, ry, rw, rh = mount_roi(w, h)
                full = np.full((h, w, 3), (85, 115, 70), dtype=np.uint8)
                right = w - round(0.06 * h)
                base_y = round(0.73 * h)
                step = round(0.035 * h)
                key_h = round(0.020 * h)
                for idx, frac in enumerate((0.061, 0.044, 0.020, 0.020, 0.020, 0.020)):
                    top = base_y + idx * step
                    full[top:top + key_h, right - round(frac * h):right] = 245
                crop = full[ry:ry + rh, rx:rx + rw]
                obs = inspect_mount_state(crop, (w, h))
                self.assertEqual(obs.kind, "mounted")
                self.assertEqual(obs.reason, "flight_keycaps")
                self.assertEqual(obs.state, MountState(True, False))

                # 裁去下方 4 枚单字母键帽后不得误判飞行 HUD
                broken = crop.copy()
                broken[round(0.86 * h) - ry:] = 80
                self.assertFalse(detect_flight_keycaps(broken, w, h, w - rw, h - rh))

    def test_ocr_text_priority_hot_band_menu_guard_and_fallback(self):
        # 1) 文字规则：正常骑乘、低分错字步行、骑乘优先于步行、菜单退出与交互词不误触发
        for txt in ("退出骑乘 T", "出骑乘", "Space Shift", "space"):
            self.assertEqual(mount_from_text(txt), MountState(True, False), txt)
        for txt in ("骑乘 开启骑乘轮盘 长按", "开启乘轮盘长按", "开启轮长按 星结奇波", "廾启骑乘轮盘"):
            self.assertEqual(mount_from_text(txt), MountState(False, False), txt)
        self.assertEqual(mount_from_text("退出骑乘 开启骑乘轮盘"), MountState(True, False))
        for txt in ("", None, "退出游戏", "退出登录", "开启宝箱", "编队 F3 F5"):
            self.assertIsNone(mount_from_text(txt), txt)

        # 2) 分辨率缩放与条带切片覆盖 720p–4K 及带鱼屏
        for w, h in ((1280, 720), (1920, 1080), (2560, 1600), (3440, 1440), (3840, 2160)):
            self.assertTrue(1080.0 <= h * mount_text_scale(h) <= 2160.0, (w, h))
            rx, ry, rw, rh = mount_roi(w, h)
            bands = list(mount_text_bands(np.zeros((rh, rw, 3), np.uint8), w, h, w - rw, h - rh))
            self.assertEqual(len(bands), len(MOUNT_TEXT_BANDS), (w, h))

        # 3) OCR 优先识别骑乘 + 同步检测底部 Shift 冲刺状态 + 热条带记忆短路
        w, h = 2560, 1440
        rx, ry, rw, rh = mount_roi(w, h)
        ground_ready = _make_upstream_three_button_ground_canvas(w, h, dash_ready=True)[ry:ry + rh, rx:rx + rw]
        calls = []

        def ocr_band1(band):
            calls.append(band.shape)
            return "退出骑乘 T" if len(calls) == 2 else ""

        obs1 = inspect_mount_state(ground_ready, (w, h), ocr_fn=ocr_band1, minimap_visible=True)
        self.assertEqual(obs1.kind, "mounted")
        self.assertEqual(obs1.reason, "ocr_mount")
        self.assertEqual(obs1.state, MountState(True, True))
        self.assertEqual(obs1.metrics["ocr_band"], 1)
        self.assertEqual(len(calls), 2)

        mon = MountMonitor(enter_frames=1)
        mon.update_observation(obs1)
        self.assertEqual(mon.preferred_text_band, 1)

        # 下一帧优先扫热条带 1，1 次 OCR 立即短路返回
        calls.clear()
        obs2 = inspect_mount_state(
            ground_ready, (w, h),
            ocr_fn=lambda band: (calls.append(band.shape) or "退出骑乘"),
            preferred_text_band=mon.preferred_text_band,
            minimap_visible=True,
        )
        self.assertEqual(obs2.reason, "ocr_mount")
        self.assertEqual(len(calls), 1)

        # 4) 小地图不可见 + OCR 全无字（打开菜单/大地图/对话）-> 返回 no_hud 安全退场防误按
        obs_menu = inspect_mount_state(
            ground_ready, (w, h),
            ocr_fn=lambda _band: "",
            ocr_available_fn=lambda: True,
            minimap_visible=False,
        )
        self.assertEqual(obs_menu.kind, "no_hud")
        self.assertEqual(obs_menu.reason, "ocr_no_hud")

        # 5) 若 OCR 不可用（ocr_available_fn=False），必须无缝回退 CV 而非误判 ocr_no_hud
        obs_fallback = inspect_mount_state(
            ground_ready, (w, h),
            ocr_fn=lambda _band: "",
            ocr_available_fn=lambda: False,
            minimap_visible=False,
        )
        self.assertEqual(obs_fallback.kind, "mounted")
        self.assertEqual(obs_fallback.reason, "keycap_triple")


if __name__ == "__main__":
    unittest.main()
