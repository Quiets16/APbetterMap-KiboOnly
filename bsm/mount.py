"""骑乘状态与坐骑冲刺冷却识别：基于右下角技能栏相对对比度与按键胶囊特征。"""
from dataclasses import dataclass, field

import cv2
import numpy as np

KIND_PRIORITY = {"mounted": 3, "on_foot": 2, "uncertain": 1, "no_hud": 0}


@dataclass(frozen=True)
class MountState:
    mounted: bool = False
    dash_ready: bool = False


@dataclass(frozen=True)
class MountObservation:
    state: MountState = field(default_factory=MountState)
    kind: str = "no_hud"  # mounted | on_foot | uncertain | no_hud
    reason: str = ""
    layout: str = "height"  # height | base16x9
    metrics: dict = field(default_factory=dict)


def mount_roi(width, height):
    """返回右下角技能栏与按键胶囊所在的局部抓屏区域 (x, y, w, h)。"""
    if width < 320 or height < 200:
        return None
    x1 = max(0, int(width - 0.38 * height) - 10)
    y1 = max(0, int(0.86 * height) - 10)
    return x1, y1, width - x1, height - y1


def _layout_scale(full_w, full_h, layout):
    if layout == "base16x9":
        return min(float(full_h), float(full_w) * 9.0 / 16.0)
    return float(full_h)


def _dominant_span(cols, max_gap):
    """取水平方向最宽的连续文字像素簇，防止边缘孤立亮噪点拉大宽度。"""
    if cols.size < 2:
        return 0, int(cols.size)
    best_span = 0
    best_count = 0
    start = int(cols[0])
    prev = start
    count = 1
    for raw in cols[1:]:
        col = int(raw)
        if col - prev <= max_gap:
            count += 1
        else:
            span = prev - start + 1
            if span > best_span or (span == best_span and count > best_count):
                best_span, best_count = span, count
            start = col
            count = 1
        prev = col
    span = prev - start + 1
    if span > best_span or (span == best_span and count > best_count):
        best_span, best_count = span, count
    return best_span, best_count


def _keycap_metrics(frame_bgr, dx_h, full_w, full_h, ox, oy, scale=None):
    """测量右下角技能槽正下方按键胶囊（Space / Shift / Ctrl / E）的文字跨度与填充密度。"""
    ch, cw = frame_bgr.shape[:2]
    u = float(full_h) if scale is None else float(scale)
    cx = int(round(full_w - dx_h * u)) - ox
    y1 = max(0, int(round(full_h - 0.040 * u)) - oy)
    y2 = min(ch, int(round(full_h - 0.012 * u)) - oy)
    x1 = max(0, cx - int(round(0.036 * u)))
    x2 = min(cw, cx + int(round(0.036 * u)))
    if y2 <= y1 or x2 <= x1:
        return 0.0, 0.0, 0.0
    strip = frame_bgr[y1:y2, x1:x2]
    sh, sw = strip.shape[:2]
    gray = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(strip, cv2.COLOR_BGR2HSV)
    v, s = hsv[:, :, 2], hsv[:, :, 1]

    sigma = max(1.5, u * 0.0045)
    bg = cv2.GaussianBlur(gray, (0, 0), sigma)
    diff = cv2.subtract(gray, bg)

    # 浅色天空/云层背景上，白色按键文字常靠微弱暗描边/阴影区分，叠加局部暗邻域对比。
    k_sz = max(3, int(round(u * 0.004)) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_sz, k_sz))
    edge_diff = cv2.subtract(gray, cv2.erode(gray, kernel))

    mask_std = (diff > 20) & (v > 138) & (s < 100)
    mask_shadow = (edge_diff > 26) & (v > 185) & (s < 80) & (diff > 6)
    mask = mask_std | mask_shadow

    min_col_px = 2 if sh >= 12 else 1
    cols = np.where(mask.sum(axis=0) >= min_col_px)[0]
    if cols.size < 2:
        return 0.0, 0.0, 0.0
    max_gap = max(2, int(round(0.006 * u)))
    span_px, active_cols = _dominant_span(cols, max_gap)
    if active_cols < 2 or span_px < 2:
        return 0.0, 0.0, 0.0
    span = span_px / u
    density = float(active_cols) / float(span_px)
    cols_frac = float(active_cols) / float(max(1, sw))
    return span, density, cols_frac


def _slot_metrics(frame_bgr, dx_h, cy_h, full_w, full_h, ox, oy, scale=None):
    """提取右下角单个圆形技能槽的相对背景对比度、外框高亮脊与内部图标分布特征。"""
    ch, cw = frame_bgr.shape[:2]
    u = float(full_h) if scale is None else float(scale)
    cx = int(round(full_w - dx_h * u)) - ox
    cy = int(round(full_h - (1.0 - cy_h) * u)) - oy
    r_out = max(10, int(round(0.045 * u)))
    y1, y2 = max(0, cy - r_out), min(ch, cy + r_out + 1)
    x1, x2 = max(0, cx - r_out), min(cw, cx + r_out + 1)
    if y2 <= y1 or x2 <= x1:
        return {
            "med_v": 255.0, "bg_v": 255.0, "disc_contrast": 0.0,
            "p90_v": 0.0, "p95_v": 0.0, "icon_contrast": 0.0,
            "w150": 0.0, "w_span": 0.0,
            "big_ring_hi": 0.0, "ring_bright_excess": 0.0,
            "sm_ring_v": 255.0, "sm_ring_excess": 0.0,
            "color_frac": 0.0,
        }
    patch = frame_bgr[y1:y2, x1:x2]
    ph, pw = patch.shape[:2]
    yy, xx = np.ogrid[:ph, :pw]
    dist = np.sqrt((xx - (cx - x1)) ** 2 + (yy - (cy - y1)) ** 2) / u
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    v, s = hsv[:, :, 2], hsv[:, :, 1]

    in_c = dist <= 0.022
    sm_ring = (dist >= 0.023) & (dist <= 0.030)
    big_ring = (dist >= 0.028) & (dist <= 0.036)
    outer_bg = (dist >= 0.037) & (dist <= 0.045)

    med_v = float(np.median(v[in_c])) if in_c.any() else 255.0
    bg_v = float(np.median(v[outer_bg])) if outer_bg.any() else med_v
    bg_s = float(np.median(s[outer_bg])) if outer_bg.any() else 0.0
    disc_contrast = bg_v - med_v
    p90_v = float(np.percentile(v[in_c], 90)) if in_c.any() else 0.0
    p95_v = float(np.percentile(v[in_c], 95)) if in_c.any() else 0.0
    icon_contrast = p95_v - med_v

    bright_thr = max(148.0, med_v + 42.0)
    bright = in_c & (v > bright_thr) & (s < 85)
    w150 = float(bright.sum()) / max(1, int(in_c.sum()))
    _, xs = np.where(bright)
    r_px = max(1.0, 0.025 * u)
    w_span = (xs.max() - xs.min() + 1) / (2 * r_px) if xs.size >= 2 else 0.0

    big_ring_hi = float((v[big_ring] > 180).mean()) if big_ring.any() else 0.0
    ring_bright_excess = (
        float(((v[big_ring] > 175) & (v[big_ring] > bg_v + 24.0)).mean())
        if big_ring.any() else 0.0
    )
    sm_ring_v = float(v[sm_ring].mean()) if sm_ring.any() else 255.0
    sm_ring_excess = (
        float(((v[sm_ring] > 165) & (v[sm_ring] > bg_v + 24.0)).mean())
        if sm_ring.any() else 0.0
    )
    # 相对背景饱和度过滤：半透明暗圆盘盖在高饱和草地/水面时不会比背景更鲜艳，而彩色技能图标会明显高于背景饱和度。
    sat_thr = max(80.0, bg_s + 18.0)
    color_frac = float(((s > sat_thr) & (v > 95))[in_c].mean()) if in_c.any() else 0.0
    return {
        "med_v": med_v,
        "bg_v": bg_v,
        "disc_contrast": disc_contrast,
        "p90_v": p90_v,
        "p95_v": p95_v,
        "icon_contrast": icon_contrast,
        "w150": w150,
        "w_span": w_span,
        "big_ring_hi": big_ring_hi,
        "ring_bright_excess": ring_bright_excess,
        "sm_ring_v": sm_ring_v,
        "sm_ring_excess": sm_ring_excess,
        "color_frac": color_frac,
    }


def _is_dark_disc(slot):
    """半透明暗圆盘判别：兼顾暗背景绝对亮度与亮天空/水面上的相对压暗对比。"""
    dark_enough = slot["med_v"] <= 95.0 or (slot["med_v"] <= 145.0 and slot["disc_contrast"] >= 24.0)
    has_structure = (
        slot["disc_contrast"] >= 16.0
        or (slot["med_v"] <= 95.0 and slot["icon_contrast"] >= 24.0 and slot["p95_v"] >= 95.0)
    )
    return bool(
        dark_enough
        and has_structure
        and slot["ring_bright_excess"] < 0.22
        and slot["color_frac"] < 0.35
    )


def _is_foot_ring(slot):
    """步行角色技能槽通常带明显亮于局部背景的外圈高亮环，避免把亮背景误当外框。"""
    return bool(
        slot["ring_bright_excess"] >= 0.22
        or (slot["sm_ring_excess"] >= 0.28 and slot["med_v"] > 95.0)
    )


def _has_icon(slot):
    return bool(slot["p95_v"] >= 95.0 and slot["icon_contrast"] >= 20.0)


def _is_dash_ready(slot):
    return bool(
        slot["p90_v"] >= max(140.0, slot["med_v"] + 38.0)
        and slot["w150"] >= 0.10
        and slot["w_span"] >= 0.42
    )


def _evaluate_layout(frame_bgr, w, h, ox, oy, layout):
    u = _layout_scale(w, h, layout)
    s1 = _slot_metrics(frame_bgr, 0.068, 0.922, w, h, ox, oy, u)
    s2 = _slot_metrics(frame_bgr, 0.152, 0.925, w, h, ox, oy, u)
    s3 = _slot_metrics(frame_bgr, 0.225, 0.925, w, h, ox, oy, u)
    s4 = _slot_metrics(frame_bgr, 0.308, 0.926, w, h, ox, oy, u)
    k2 = _keycap_metrics(frame_bgr, 0.152, w, h, ox, oy, u)
    k3 = _keycap_metrics(frame_bgr, 0.225, w, h, ox, oy, u)
    k4 = _keycap_metrics(frame_bgr, 0.308, w, h, ox, oy, u)

    slots = (s1, s2, s3, s4)
    dark_flags = [_is_dark_disc(s) for s in slots]
    dark_count = sum(dark_flags)
    foot_ring_flags = [_is_foot_ring(s) for s in (s1, s2, s3)]
    foot_ring_count = sum(foot_ring_flags)

    k2_wide = k2[0] >= 0.017 and k2[1] >= 0.42
    k3_wide = k3[0] >= 0.018 and k3[1] >= 0.42
    k4_wide = k4[0] >= 0.017 and k4[1] >= 0.42
    k2_any = k2[0] >= 0.005 and k2[1] >= 0.40
    k3_any = k3[0] >= 0.005 and k3[1] >= 0.40

    s2_dark = dark_flags[1]
    s2_icon = _has_icon(s2)
    no_foot_rings = not foot_ring_flags[0] and not foot_ring_flags[2]
    foot_shift = k4_wide and s4["w150"] >= 0.10

    metrics = {
        "s2_v": round(s2["med_v"], 1),
        "bg_v": round(s2["bg_v"], 1),
        "s2_dc": round(s2["disc_contrast"], 1),
        "s2_rx": round(s2["ring_bright_excess"], 2),
        "dark_n": dark_count,
        "ring_n": foot_ring_count,
        "k2": round(k2[0], 3),
        "k3": round(k3[0], 3),
        "k4": round(k4[0], 3),
    }

    is_on_foot = (
        (foot_ring_count >= 2 and dark_count == 0)
        or (foot_ring_count >= 2 and not (k2_wide and k3_wide))
        or (foot_shift and not k2_wide and not k3_wide and (not s2_dark or (k2_any and k3_any)))
        or (foot_ring_count >= 1 and (k2_any and not k2_wide) and (k3_any and not k3_wide))
    )

    standard_mount = (
        not is_on_foot
        and s2_dark
        and s2_icon
        and k2_wide
        and no_foot_rings
        and (not foot_shift or k3_wide)
    )

    any_dark_icon = any(df and _has_icon(s) for df, s in zip(dark_flags, slots))
    wide_count_234 = int(k2_wide) + int(k3_wide) + int(k4_wide)
    has_wide_in_23 = k2_wide or k3_wide
    # 飞行坐骑/四槽坐骑兼容：无步行外框，且至少 2 个暗圆盘 + s2/s3 存在多字符宽按键（步行 s2=E、s3=Q 不可能触发）。
    alt_mount = (
        not is_on_foot
        and foot_ring_count == 0
        and dark_count >= 2
        and any_dark_icon
        and has_wide_in_23
        and (wide_count_234 >= 2 or dark_count >= 3)
    )

    if standard_mount or alt_mount:
        if s2_dark:
            dash_ready = _is_dash_ready(s2)
        else:
            dash_ready = any(
                df and kw and _is_dash_ready(s)
                for df, kw, s in ((dark_flags[1], k2_wide, s2), (dark_flags[2], k3_wide, s3), (dark_flags[3], k4_wide, s4))
            )
        reason = "standard" if standard_mount else "flying_or_alt"
        return MountObservation(
            state=MountState(mounted=True, dash_ready=bool(dash_ready)),
            kind="mounted",
            reason=reason,
            layout=layout,
            metrics=metrics,
        )

    if is_on_foot:
        return MountObservation(
            state=MountState(False, False),
            kind="on_foot",
            reason="foot_hud",
            layout=layout,
            metrics=metrics,
        )

    if dark_count >= 1 or has_wide_in_23:
        parts = []
        if not s2_dark:
            parts.append("s2_disc")
        if not s2_icon:
            parts.append("s2_icon")
        if not k2_wide:
            parts.append("k2_keycap")
        if not no_foot_rings:
            parts.append("foot_ring")
        return MountObservation(
            state=MountState(False, False),
            kind="uncertain",
            reason="+".join(parts) or "partial",
            layout=layout,
            metrics=metrics,
        )

    return MountObservation(
        state=MountState(False, False),
        kind="no_hud",
        reason="no_hud",
        layout=layout,
        metrics=metrics,
    )


def inspect_mount_state(frame_bgr, client_size=None, preferred_layout=None):
    """返回完整的骑乘观测结果（包含分类、命中坐标系与诊断指标）。"""
    if frame_bgr is None or frame_bgr.size == 0:
        return MountObservation(MountState(False, False), kind="no_hud", reason="empty")
    ch, cw = frame_bgr.shape[:2]
    if client_size is None:
        w, h, ox, oy = cw, ch, 0, 0
    else:
        w, h = client_size
        ox, oy = w - cw, h - ch
    if h < 200 or w < 320:
        return MountObservation(MountState(False, False), kind="no_hud", reason="too_small")

    primary = preferred_layout if preferred_layout in ("height", "base16x9") else "height"
    obs = _evaluate_layout(frame_bgr, w, h, ox, oy, primary)
    if obs.kind in ("mounted", "on_foot"):
        return obs

    # 非 16:9 纵横比（如 2560×1600 16:10 或超宽屏）下，若主坐标系未明确命中，再尝试另一种底右缩放基准。
    if abs(float(w) / float(h) - 16.0 / 9.0) > 0.04:
        alt_layout = "base16x9" if primary == "height" else "height"
        alt = _evaluate_layout(frame_bgr, w, h, ox, oy, alt_layout)
        if KIND_PRIORITY[alt.kind] > KIND_PRIORITY[obs.kind]:
            return alt
    return obs


def detect_mount_state(frame_bgr, client_size=None):
    """检测是否处于坐骑骑乘状态，以及右下角坐骑冲刺（Shift）是否已冷却完毕。"""
    return inspect_mount_state(frame_bgr, client_size).state


class MountMonitor:
    """骑乘状态分级迟滞去抖器：区分明确下马、无界面与亮背景/特效短暂模糊。"""

    def __init__(self, drop_frames=2, *, on_foot_drop_frames=None, no_hud_drop_frames=3, uncertain_drop_frames=6):
        self.drop_frames = max(1, int(drop_frames))
        self.on_foot_drop_frames = max(1, int(self.drop_frames if on_foot_drop_frames is None else on_foot_drop_frames))
        self.no_hud_drop_frames = max(1, int(no_hud_drop_frames))
        self.uncertain_drop_frames = max(1, int(uncertain_drop_frames))
        self.state = MountState()
        self.last_observation = MountObservation()
        self.preferred_layout = None
        self._absent = 0

    def reset(self):
        self.state = MountState()
        self.last_observation = MountObservation()
        self._absent = 0

    def update(self, detected):
        """兼容传入 MountState 或 MountObservation 的更新入口。"""
        if isinstance(detected, MountObservation):
            return self.update_observation(detected)
        if detected.mounted:
            self._absent = 0
            self.state = detected
            self.last_observation = MountObservation(state=detected, kind="mounted", reason="direct")
            return self.state
        if self.state.mounted:
            self._absent += 1
            if self._absent < self.drop_frames:
                self.state = MountState(mounted=True, dash_ready=False)
                return self.state
        self._absent = 0
        self.state = MountState(mounted=False, dash_ready=False)
        self.last_observation = MountObservation(state=self.state, kind="no_hud", reason="direct_drop")
        return self.state

    def update_observation(self, obs):
        self.last_observation = obs
        if obs.kind == "mounted" and obs.state.mounted:
            self._absent = 0
            self.preferred_layout = obs.layout
            self.state = obs.state
            return self.state
        if obs.kind == "on_foot":
            self.preferred_layout = obs.layout
        if self.state.mounted:
            self._absent += 1
            if obs.kind == "on_foot":
                limit = self.on_foot_drop_frames
            elif obs.kind == "uncertain":
                limit = self.uncertain_drop_frames
            else:
                limit = self.no_hud_drop_frames
            if self._absent < limit:
                self.state = MountState(mounted=True, dash_ready=False)
                return self.state
        self._absent = 0
        self.state = MountState(mounted=False, dash_ready=False)
        return self.state
