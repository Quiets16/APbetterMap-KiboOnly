"""骑乘状态与坐骑冲刺冷却识别：融合右侧文字 OCR 优先、竖排飞行键帽、横排键帽自校准与云玩识别。"""
from dataclasses import dataclass, field

cv2 = None
np = None


def _ensure_cv():
    global cv2, np
    if cv2 is None or np is None:
        import cv2 as _cv2
        import numpy as _np
        cv2, np = _cv2, _np

KIND_PRIORITY = {"mounted": 3, "on_foot": 2, "uncertain": 1, "no_hud": 0}

# 右侧文字提示带（步行「开启骑乘轮盘 长按」、骑乘「退出骑乘」、底部技能栏 Space）；
# 位置按画面高度从右边缘量取，原生适配 720p–4K 及 16:10 / 21:9 带鱼屏。
MOUNT_TEXT_LEFT = 0.45
MOUNT_TEXT_BANDS = ((0.53, 0.64), (0.60, 0.71), (0.66, 0.77), (0.93, 0.995))
_MENU_EXIT_WORDS = (
    "退出游戏", "退出登录", "退出登陆", "退出账号", "退出副本",
    "退出房间", "退出编辑", "退出家园", "退出拍照",
)

# 键帽行自校准参数（覆盖 2 按钮飞行 HUD、3 按钮地面坐骑 HUD 与 4 按钮步行 HUD）。
KEYCAP_BAND_Y = (0.946, 0.996)
KEYCAP_BAND_DX_MAX = 0.41
KEYCAP_MIN_W = 0.004
KEYCAP_WIDE_MIN_W = 0.017
KEYCAP_WIDE_MAX_W = 0.062
KEYCAP_SLOT_MAX_W = 0.060
KEYCAP_EDGE_MIN_DX = 0.035
KEYCAP_BANNER_W = 0.085
KEYCAP_ROW_DY = 0.014
PAIR_GAP_RANGE = (0.035, 0.130)
PAIR_DISC_OFFSETS = (0.036, 0.041, 0.047, 0.053, 0.060)
PAIR_DISC_RADII = (0.028, 0.032, 0.036)
PAIR_GLYPH_MIN = 0.06
PAIR_GLYPH_V = 165.0

# 手机版界面（如 TapTap 云玩）：右下角大按钮在战斗界面一直存在；走路时左侧有两颗圆形技能按钮，
# 骑乘（地面或飞行）时这两颗技能按钮消失（比例按游戏画面高度，x 从画面右边算）。
MOBILE_MAIN_BUTTON = (0.3543, 0.7308, 0.0888)
MOBILE_SKILL_BUTTONS = ((0.5325, 0.6598, 0.0533), (0.5266, 0.8121, 0.0503))
MOBILE_HUD_MIN = 8.0
MOBILE_WALK_MIN = 12.0
MOBILE_RIDE_MAX = 6.0


@dataclass(frozen=True)
class MountState:
    mounted: bool = False
    dash_ready: bool = False


@dataclass(frozen=True)
class MountObservation:
    state: MountState = field(default_factory=MountState)
    kind: str = "no_hud"  # mounted | on_foot | uncertain | no_hud
    reason: str = ""
    layout: str = "height"  # height | base16x9 | keycap_pair | keycap_triple | mobile
    metrics: dict = field(default_factory=dict)


def mount_roi(width, height):
    """返回右下角技能栏、右侧竖排飞行键帽与右侧文字提示带所在的局部抓屏区域 (x, y, w, h)。"""
    if width < 320 or height < 200:
        return None
    x1 = max(0, int(width - MOUNT_TEXT_LEFT * height) - 10)
    y1 = max(0, int(MOUNT_TEXT_BANDS[0][0] * height) - 10)
    return x1, y1, width - x1, height - y1


def mount_text_scale(height):
    """把文字缩放到接近 1080p–1600p 的字号：低分辨率放大（最多 3 倍），4K 缩小。"""
    if height < 1080:
        return min(3.0, 2160.0 / float(height))
    if height > 1600:
        return 1440.0 / float(height)
    return 1.0


def mount_text_bands(frame_bgr, full_w, full_h, ox=0, oy=0, preferred_band=None):
    """从右下角 ROI 或完整客户区画面切出各条右侧文字带（已按分辨率缩放），热条带优先。"""
    _ensure_cv()
    ch, cw = frame_bgr.shape[:2]
    x1 = max(0, int(round(full_w - MOUNT_TEXT_LEFT * full_h)) - ox)
    x2 = min(cw, full_w - ox)
    if x2 - x1 < 24:
        return
    order = list(range(len(MOUNT_TEXT_BANDS)))
    if isinstance(preferred_band, int) and 0 <= preferred_band < len(MOUNT_TEXT_BANDS):
        order.remove(preferred_band)
        order.insert(0, preferred_band)
    scale = mount_text_scale(full_h)
    for idx in order:
        a, b = MOUNT_TEXT_BANDS[idx]
        y1 = int(round(a * full_h)) - oy
        y2 = int(round(b * full_h)) - oy
        if y2 <= 0 or y1 >= ch:
            continue
        y1_c = max(0, y1)
        y2_c = min(ch, y2)
        if (y2_c - y1_c) < max(8, int(round((b - a) * full_h * 0.55))):
            continue
        band = frame_bgr[y1_c:y2_c, x1:x2]
        if band.size == 0:
            continue
        if scale != 1.0:
            band = cv2.resize(
                band, None, fx=scale, fy=scale,
                interpolation=cv2.INTER_CUBIC if scale > 1.0 else cv2.INTER_AREA,
            )
        yield idx, band


def mount_from_text(text):
    """按 OCR 文字判断：退出骑乘 / Space -> 骑乘；开启骑乘轮盘 -> 步行；都没有 -> None。
    低分辨率下「骑」常被认错，允许关键片段匹配同时排除菜单「退出游戏」等非骑乘文案。"""
    cleaned = "".join(str(text or "").split())
    if not cleaned:
        return None
    for menu_word in _MENU_EXIT_WORDS:
        cleaned = cleaned.replace(menu_word, "")
    if (
        "退出骑" in cleaned
        or "出骑" in cleaned
        or "退出乘" in cleaned
        or "退出" in cleaned
        or "space" in cleaned.casefold()
    ):
        return MountState(True, False)
    if (
        "轮盘" in cleaned
        or "乘轮" in cleaned
        or "开启骑" in cleaned
        or "开启乘" in cleaned
        or "开启轮" in cleaned
        or "启骑" in cleaned
        or "启乘" in cleaned
    ):
        return MountState(False, False)
    return None


def detect_flight_keycaps(frame_bgr, w, h, ox=0, oy=0, scale=None):
    """识别纯飞行坐骑右侧竖排 HUD 的白底键帽列（Space / Ctrl 与下方四枚单字母键帽）。"""
    _ensure_cv()
    ch, cw = frame_bgr.shape[:2]
    u = float(h) if scale is None else float(scale)
    y1_raw = int(round(h - 0.30 * u)) - oy
    x1_raw = int(round(w - 0.23 * u)) - ox
    # 若输入仅为底栏窄裁剪，未覆盖到右侧竖排飞行提示区，直接跳过。
    if y1_raw < -int(round(0.03 * u)) or x1_raw < -int(round(0.03 * u)):
        return False
    y1, x1 = max(0, y1_raw), max(0, x1_raw)
    y2, x2 = min(ch, h - oy), min(cw, w - ox)
    if y2 - y1 < int(round(0.18 * u)) or x2 - x1 < int(round(0.08 * u)):
        return False
    band = frame_bgr[y1:y2, x1:x2]
    low = band.min(axis=2)
    high = band.max(axis=2)
    mask = ((low >= 205) & (high - low <= 35)).astype(np.uint8)
    _, _, boxes, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    caps = sorted(
        (int(by), int(bx + bw), int(bw), int(bh))
        for bx, by, bw, bh, area in boxes[1:]
        if 0.012 <= bh / u <= 0.034
        and 0.013 <= bw / u <= 0.087
        and area >= 0.48 * bw * bh
    )
    for i in range(len(caps) - 5):
        rows = caps[i:i + 6]
        top_y, right, space_w, key_h = rows[0]
        ctrl_w = rows[1][2]
        if not (1.2 * ctrl_w <= space_w <= 1.8 * ctrl_w and 1.7 * key_h <= ctrl_w <= 2.8 * key_h):
            continue
        step = rows[1][0] - top_y
        if (
            0.022 <= step / u <= 0.052
            and all(abs(row[1] - right) <= 0.006 * u and abs(row[3] - key_h) <= 0.006 * u for row in rows[1:])
            and all(abs(row[0] - top_y - j * step) <= 0.009 * u for j, row in enumerate(rows[2:], 2))
            and all(0.72 <= row[2] / key_h <= 1.34 for row in rows[2:])
        ):
            return True
    return False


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
    y1 = max(0, int(round(full_h - 0.044 * u)) - oy)
    y2 = min(ch, int(round(full_h - 0.008 * u)) - oy)
    x1 = max(0, cx - int(round(0.036 * u)))
    x2 = min(cw, cx + int(round(0.036 * u)))
    if y2 <= y1 or x2 <= x1:
        return 0.0, 0.0, 0.0
    strip = frame_bgr[y1:y2, x1:x2]
    ds = 1080.0 / u if u > 1200.0 else 1.0
    if ds < 1.0:
        strip = cv2.resize(
            strip,
            (max(4, int(round(strip.shape[1] * ds))), max(4, int(round(strip.shape[0] * ds)))),
            interpolation=cv2.INTER_AREA,
        )
    u_s = u * ds
    sh, sw = strip.shape[:2]
    gray = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(strip, cv2.COLOR_BGR2HSV)
    v, s = hsv[:, :, 2], hsv[:, :, 1]

    sigma = max(1.5, u_s * 0.0045)
    bg = cv2.GaussianBlur(gray, (0, 0), sigma)
    diff = cv2.subtract(gray, bg)

    # 浅色天空/云层背景上，白色按键文字常靠微弱暗描边/阴影区分，叠加局部暗邻域对比。
    k_sz = max(3, int(round(u_s * 0.004)) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_sz, k_sz))
    edge_diff = cv2.subtract(gray, cv2.erode(gray, kernel))

    mask_std = (diff > 20) & (v > 138) & (s < 100)
    mask_shadow = (edge_diff > 26) & (v > 185) & (s < 80) & (diff > 6)
    mask = mask_std | mask_shadow

    min_col_px = 2 if sh >= 12 else 1
    cols = np.where(mask.sum(axis=0) >= min_col_px)[0]
    if cols.size < 2:
        return 0.0, 0.0, 0.0
    max_gap = max(2, int(round(0.006 * u_s)))
    span_px, active_cols = _dominant_span(cols, max_gap)
    if active_cols < 2 or span_px < 2:
        return 0.0, 0.0, 0.0
    span = span_px / u_s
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
    ds = 1080.0 / u if u > 1200.0 else 1.0
    if ds < 1.0:
        patch = cv2.resize(
            patch,
            (max(6, int(round(patch.shape[1] * ds))), max(6, int(round(patch.shape[0] * ds)))),
            interpolation=cv2.INTER_AREA,
        )
    u_s = u * ds
    ph, pw = patch.shape[:2]
    yy, xx = np.ogrid[:ph, :pw]
    dist = np.sqrt((xx - (cx - x1) * ds) ** 2 + (yy - (cy - y1) * ds) ** 2) / u_s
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
    r_px = max(1.0, 0.025 * u_s)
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


# ---------------------------------------------------------------- 键帽行自校准路径（Layout B）
def _label_rows(frame_bgr, w, h, ox, oy, u):
    """在右下角键帽带提取亮字键帽连通块并按行分组。"""
    ch, cw = frame_bgr.shape[:2]
    y1 = max(0, int(round(h - (1.0 - KEYCAP_BAND_Y[0]) * u)) - oy)
    y2 = min(ch, int(round(h - (1.0 - KEYCAP_BAND_Y[1]) * u)) - oy)
    x1 = max(0, int(round(w - KEYCAP_BAND_DX_MAX * u)) - ox)
    x2 = min(cw, w - ox)
    if y2 - y1 < 6 or x2 - x1 < 32:
        return []
    strip = frame_bgr[y1:y2, x1:x2]
    ds = 1080.0 / u if u > 1200.0 else 1.0
    if ds < 1.0:
        strip = cv2.resize(
            strip,
            (max(32, int(round(strip.shape[1] * ds))), max(6, int(round(strip.shape[0] * ds)))),
            interpolation=cv2.INTER_AREA,
        )
    u_s = u * ds
    gray = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(strip, cv2.COLOR_BGR2HSV)
    v, s = hsv[:, :, 2], hsv[:, :, 1]

    sigma = max(1.5, u_s * 0.005)
    bg = cv2.GaussianBlur(gray, (0, 0), sigma)
    diff = cv2.subtract(gray, bg)
    r = max(2, int(round(u_s * 0.003)))
    darker = cv2.erode(gray, np.ones((2 * r + 1, 2 * r + 1), np.uint8))
    edge_diff = cv2.subtract(gray, darker)

    # 兼顾深底亮字与亮天空暗描边白字；高饱和背景像素被 s 阈值排除。
    text_mask = (
        ((edge_diff > 45) & (v > 180) & (s < 75))
        | ((diff > 24) & (v > 185) & (s < 85))
    ).astype(np.uint8) * 255
    if not np.any(text_mask):
        return []

    kw = max(5, int(round(0.0085 * u_s)) | 1)
    kh = max(3, int(round(0.003 * u_s)) | 1)
    closed = cv2.morphologyEx(text_mask, cv2.MORPH_CLOSE, np.ones((kh, kw), np.uint8))
    count, _, stats, _ = cv2.connectedComponentsWithStats(closed, 8)
    min_area = max(28, int(4.5e-5 * u_s * u_s))
    blobs = []
    for i in range(1, count):
        bx, by, bw, bh, area = stats[i]
        if area < min_area or bw < KEYCAP_MIN_W * u_s:
            continue
        if bh < 0.005 * u_s or bh > 0.032 * u_s:
            continue
        # 计算闭合框内原始亮字列的精确跨度，避免闭运算核过宽把单字拉成宽字。
        sub_raw = text_mask[by:by + bh, bx:bx + bw]
        cols = np.flatnonzero(sub_raw.any(axis=0))
        if cols.size < 2:
            continue
        exact_x1 = bx + int(cols[0])
        exact_w = int(cols[-1] - cols[0] + 1)
        w_u = exact_w / u_s
        if w_u < KEYCAP_MIN_W:
            continue
        cx = ox + x1 + (exact_x1 + exact_w / 2.0) / ds
        cy = oy + y1 + (by + bh / 2.0) / ds
        blobs.append({
            "dx_h": (w - cx) / u,
            "cy_h": 1.0 - (h - cy) / u,
            "w_h": w_u,
            "h_h": bh / u_s,
            "fill": float(cols.size) / float(max(1, exact_w)),
        })
    rows = []
    for blob in sorted(blobs, key=lambda b: b["cy_h"]):
        for row in rows:
            if abs(row[0]["cy_h"] - blob["cy_h"]) <= KEYCAP_ROW_DY:
                row.append(blob)
                break
        else:
            rows.append([blob])
    for row in rows:
        row.sort(key=lambda b: -b["dx_h"])
    return rows


def _disc_metrics_hsv(v, s, cx_local, cy_local, r):
    """在已转换好的 HSV (v, s) 子图上测量单个候选圆形按钮特征。"""
    empty = {
        "inner_med": 0.0, "inner_p95": 0.0, "outer_bg": 0.0,
        "disc_contrast": 0.0, "glyph_frac": 0.0, "glyph_span": 0.0,
        "rim_p95": 0.0, "ring_bright_excess": 0.0, "color_frac": 0.0,
    }
    ph, pw = v.shape[:2]
    r_pad = int(round(r * 1.32))
    y1, y2 = max(0, cy_local - r_pad), min(ph, cy_local + r_pad + 1)
    x1, x2 = max(0, cx_local - r_pad), min(pw, cx_local + r_pad + 1)
    if y2 - y1 < 6 or x2 - x1 < 6:
        return empty
    sv = v[y1:y2, x1:x2]
    ss = s[y1:y2, x1:x2]
    yy, xx = np.ogrid[:sv.shape[0], :sv.shape[1]]
    dist = np.sqrt((xx - (cx_local - x1)) ** 2 + (yy - (cy_local - y1)) ** 2) / max(1.0, float(r))

    inner = dist <= 0.65
    if not inner.any():
        return empty
    rim = (dist >= 0.88) & (dist <= 1.08)
    outer = (dist >= 1.12) & (dist <= 1.32)

    vals = sv[inner]
    med = float(np.median(vals))
    p95 = float(np.percentile(vals, 95))
    outer_bg = float(np.median(sv[outer])) if outer.any() else med
    outer_s = float(np.median(ss[outer])) if outer.any() else 0.0
    rim_p95 = float(np.percentile(sv[rim], 95)) if rim.any() else 0.0
    ring_bright_excess = (
        float(((sv[rim] > 180) & (sv[rim] > outer_bg + 28.0)).mean())
        if rim.any() else 0.0
    )

    bright_thr = max(148.0, med + 40.0)
    glyph_mask = inner & (sv > bright_thr) & (ss < 85)
    glyph_frac = float(glyph_mask.sum()) / max(1, int(inner.sum()))
    _, xs = np.where(glyph_mask)
    glyph_span = float(xs.max() - xs.min() + 1) / max(1.0, 2.0 * r * 0.65) if xs.size >= 2 else 0.0
    sat_thr = max(80.0, outer_s + 18.0)
    color_frac = float(((ss > sat_thr) & (sv > 95))[inner].mean())

    return {
        "inner_med": med,
        "inner_p95": p95,
        "outer_bg": outer_bg,
        "disc_contrast": outer_bg - med,
        "glyph_frac": glyph_frac,
        "glyph_span": glyph_span,
        "rim_p95": rim_p95,
        "ring_bright_excess": ring_bright_excess,
        "color_frac": color_frac,
    }


def _disc_metrics(frame_bgr, dx_h, cy_h, r_h, w, h, ox, oy, u):
    """测量自校准圆形按钮：内盘亮度、外环亮度、外围背景对比及盘心字形宽跨度。"""
    ch, cw = frame_bgr.shape[:2]
    cx = int(round(w - dx_h * u)) - ox
    cy = int(round(h - (1.0 - cy_h) * u)) - oy
    r = max(6, int(round(r_h * u)))
    r_pad = int(round(r * 1.32))
    y1, y2 = max(0, cy - r_pad), min(ch, cy + r_pad + 1)
    x1, x2 = max(0, cx - r_pad), min(cw, cx + r_pad + 1)
    if y2 - y1 < 6 or x2 - x1 < 6:
        return {
            "inner_med": 0.0, "inner_p95": 0.0, "outer_bg": 0.0,
            "disc_contrast": 0.0, "glyph_frac": 0.0, "glyph_span": 0.0,
            "rim_p95": 0.0, "ring_bright_excess": 0.0, "color_frac": 0.0,
        }
    hsv = cv2.cvtColor(frame_bgr[y1:y2, x1:x2], cv2.COLOR_BGR2HSV)
    return _disc_metrics_hsv(hsv[:, :, 2], hsv[:, :, 1], cx - x1, cy - y1, r)


def _find_best_disc(frame_bgr, blob, w, h, ox, oy, u):
    """从键帽文字中心向上搜索最佳圆盘候选（单次 HSV 转换 + 高分辨率下采样加速）。"""
    ch, cw = frame_bgr.shape[:2]
    cx = int(round(w - blob["dx_h"] * u)) - ox
    cy_top = int(round(h - (1.0 - (blob["cy_h"] - max(PAIR_DISC_OFFSETS))) * u)) - oy
    cy_bot = int(round(h - (1.0 - (blob["cy_h"] - min(PAIR_DISC_OFFSETS))) * u)) - oy
    max_pad = int(round(max(6, int(round(max(PAIR_DISC_RADII) * u))) * 1.32)) + 2
    y1, y2 = max(0, cy_top - max_pad), min(ch, cy_bot + max_pad + 1)
    x1, x2 = max(0, cx - max_pad), min(cw, cx + max_pad + 1)
    if y2 - y1 < 6 or x2 - x1 < 6:
        return _disc_metrics(frame_bgr, blob["dx_h"], blob["cy_h"] - PAIR_DISC_OFFSETS[0], PAIR_DISC_RADII[0], w, h, ox, oy, u)
    patch = frame_bgr[y1:y2, x1:x2]
    # 高分辨率下把圆盘候选区缩放到等效 ~720p 采样（半径仍有 ~23px / 1600+ 像素），兼顾精度与速度。
    ds = 720.0 / float(u) if u > 760.0 else 1.0
    if ds < 1.0:
        nw = max(6, int(round(patch.shape[1] * ds)))
        nh = max(6, int(round(patch.shape[0] * ds)))
        patch = cv2.resize(patch, (nw, nh), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    v, s = hsv[:, :, 2], hsv[:, :, 1]
    u_s = u * ds
    cx_local = int(round((cx - x1) * ds))
    best = None
    for dy in PAIR_DISC_OFFSETS:
        cy = int(round(h - (1.0 - (blob["cy_h"] - dy)) * u)) - oy
        cy_local = int(round((cy - y1) * ds))
        for r_h in PAIR_DISC_RADII:
            r = max(6, int(round(r_h * u_s)))
            m = _disc_metrics_hsv(v, s, cx_local, cy_local, r)
            has_struct = (
                m["disc_contrast"] >= 14.0
                or m["rim_p95"] >= m["inner_med"] + 10.0
                or m["inner_p95"] >= m["inner_med"] + 25.0
            )
            gain = (
                (m["inner_p95"] * m["glyph_frac"])
                + (max(0.0, m["disc_contrast"]) * 0.5)
                + (max(0.0, m["rim_p95"] - m["inner_med"]) * 0.4)
                + (10.0 if has_struct else 0.0)
            )
            if best is None or gain > best[0]:
                best = (gain, r_h, dy, m)
    return best[3]


def _disc_present(disc):
    """判断自校准圆盘确实存在（半透明暗圆盘、亮边圆盘或带明显图标对比，排除空白背景与高饱和花屏）。"""
    if disc["color_frac"] >= 0.40:
        return False
    return bool(
        disc["disc_contrast"] >= 14.0
        or disc["rim_p95"] >= disc["inner_med"] + 10.0
        or disc["inner_p95"] >= disc["inner_med"] + 25.0
    )


def _disc_dash_ready(disc):
    """兼容深底暗盘与浅灰半透明大圆盘的坐骑冲刺就绪判定（冷却数字窄跨度与变暗图标均判 False）。"""
    return bool(
        disc["glyph_frac"] >= 0.09
        and disc["glyph_span"] >= 0.40
        and disc["inner_p95"] >= max(PAIR_GLYPH_V, disc["inner_med"] + 40.0)
    )


def _has_dark_disc_pair(*discs):
    """至少一颗按钮呈现真实半透明暗圆盘（相对背景压暗或暗盘内有高对比图标），排除纯地形纹理假阳性。"""
    return any(
        d["disc_contrast"] >= 16.0
        or (d["inner_med"] <= 95.0 and d["inner_p95"] >= d["inner_med"] + 25.0)
        for d in discs
    )


def _is_disc_foot_ring(disc):
    """判断自校准圆盘是否呈现步行亮外框环（真实强压暗坐骑圆盘上的细亮边不被误杀）。"""
    return bool(
        disc["ring_bright_excess"] >= 0.30
        or (disc["ring_bright_excess"] >= 0.25 and disc["disc_contrast"] < 16.0)
    )


def _evaluate_keycap_rows(frame_bgr, w, h, ox, oy, layout):
    """基于右下角键帽文字行的自校准判别：覆盖 2 槽双按钮、3 槽地面坐骑与 4 槽步行 HUD。"""
    u = _layout_scale(w, h, layout)
    rows = _label_rows(frame_bgr, w, h, ox, oy, u)
    if not rows:
        return None

    for row in sorted(rows, key=lambda r: -len(r)):
        if len(row) < 2 or len(row) > 7:
            continue
        # 行内出现超宽文字（如世界地图底部提示条/对话横幅），跳过该行。
        if any(b["w_h"] > KEYCAP_BANNER_W for b in row):
            continue

        # 过滤最右边缘贴边非按钮窄图标（如 NVIDIA GeForce Overlay 麦/录屏浮标 dx≈0.014~0.017），
        # 避免把双按钮飞行坐骑 Space(0.160)/Shift(0.082) 污染成 3 块后同时落空 pair 与 triple。
        core_row = [
            b for b in row
            if not (b["dx_h"] < KEYCAP_EDGE_MIN_DX and b["w_h"] < KEYCAP_WIDE_MIN_W)
        ]
        if len(core_row) < 2 or len(core_row) > 6:
            continue

        wide = [b for b in core_row if KEYCAP_WIDE_MIN_W <= b["w_h"] <= KEYCAP_WIDE_MAX_W and b["fill"] >= 0.35]
        narrow = [b for b in core_row if KEYCAP_MIN_W <= b["w_h"] < KEYCAP_WIDE_MIN_W]
        keycap_summary = "/".join(f"{b['dx_h']:.3f}({b['w_h']:.3f})" for b in core_row)

        # 1) 步行四槽特征：最左侧宽键帽（Shift, dx>=0.27）+ 其右侧至少 2 颗单字窄键帽（Q/E/R），且右侧无双宽键帽组合。
        if wide and len(narrow) >= 2:
            leftmost_wide = wide[0]
            narrow_right = [b for b in narrow if b["dx_h"] < leftmost_wide["dx_h"] - 0.03]
            wide_right = [b for b in wide[1:] if b["dx_h"] < leftmost_wide["dx_h"] - 0.03]
            if leftmost_wide["dx_h"] >= 0.27 and len(narrow_right) >= 2 and not wide_right:
                return MountObservation(
                    state=MountState(False, False),
                    kind="on_foot",
                    reason="keycap_foot_row",
                    layout=layout,
                    metrics={"keycaps": keycap_summary, "wide_n": len(wide), "narrow_n": len(narrow)},
                )

        # 2) 骑乘双按钮 HUD（Issue #1 / 蝴蝶：Space + Shift 两颗大按钮，或仅展示 Space+Shift 的布局）：
        #    核心行内恰好 2 颗宽键帽，间距合理，最右一颗即为 Shift 冲刺按钮。
        if len(core_row) == 2 and len(wide) == 2:
            left_b, right_b = core_row[0], core_row[1]
            gap = left_b["dx_h"] - right_b["dx_h"]
            ratio = max(left_b["w_h"], right_b["w_h"]) / max(1e-6, min(left_b["w_h"], right_b["w_h"]))
            if PAIR_GAP_RANGE[0] <= gap <= PAIR_GAP_RANGE[1] and ratio <= 1.9 and 0.045 <= right_b["dx_h"] <= 0.20:
                left_disc = _find_best_disc(frame_bgr, left_b, w, h, ox, oy, u)
                right_disc = _find_best_disc(frame_bgr, right_b, w, h, ox, oy, u)
                present_n = int(_disc_present(left_disc)) + int(_disc_present(right_disc))
                foot_rings = _is_disc_foot_ring(left_disc) or _is_disc_foot_ring(right_disc)
                if present_n >= 2 and _has_dark_disc_pair(left_disc, right_disc) and not foot_rings:
                    dash_ready = _disc_dash_ready(right_disc)
                    return MountObservation(
                        state=MountState(mounted=True, dash_ready=dash_ready),
                        kind="mounted",
                        reason="keycap_pair",
                        layout=layout,
                        metrics={
                            "keycaps": keycap_summary,
                            "shift_dx": round(right_b["dx_h"], 3),
                            "shift_gf": round(right_disc["glyph_frac"], 2),
                            "shift_sp": round(right_disc["glyph_span"], 2),
                            "shift_p95": round(right_disc["inner_p95"], 1),
                            "shift_med": round(right_disc["inner_med"], 1),
                        },
                    )

        # 3) 骑乘三按钮 HUD（冰龙 / 地面坐骑实测：Space 0.250 / Shift 0.171 / E 0.075）：
        #    核心行内 3 颗键帽且左中为宽键帽（Space + Shift）、最右为单字窄键帽（E）。
        if len(core_row) == 3 and len(wide) == 2 and len(narrow) == 1:
            space_b, shift_b, skill_b = core_row[0], core_row[1], core_row[2]
            if (space_b in wide and shift_b in wide and skill_b in narrow
                    and PAIR_GAP_RANGE[0] <= space_b["dx_h"] - shift_b["dx_h"] <= PAIR_GAP_RANGE[1]
                    and PAIR_GAP_RANGE[0] <= shift_b["dx_h"] - skill_b["dx_h"] <= PAIR_GAP_RANGE[1]
                    and KEYCAP_EDGE_MIN_DX <= skill_b["dx_h"] <= 0.12 and space_b["dx_h"] <= 0.32):
                space_disc = _find_best_disc(frame_bgr, space_b, w, h, ox, oy, u)
                shift_disc = _find_best_disc(frame_bgr, shift_b, w, h, ox, oy, u)
                present_n = int(_disc_present(space_disc)) + int(_disc_present(shift_disc))
                foot_rings = _is_disc_foot_ring(space_disc) or _is_disc_foot_ring(shift_disc)
                if present_n >= 2 and _has_dark_disc_pair(space_disc, shift_disc) and not foot_rings:
                    dash_ready = _disc_dash_ready(shift_disc)
                    return MountObservation(
                        state=MountState(mounted=True, dash_ready=dash_ready),
                        kind="mounted",
                        reason="keycap_triple",
                        layout=layout,
                        metrics={
                            "keycaps": keycap_summary,
                            "shift_dx": round(shift_b["dx_h"], 3),
                            "shift_gf": round(shift_disc["glyph_frac"], 2),
                            "shift_sp": round(shift_disc["glyph_span"], 2),
                            "shift_p95": round(shift_disc["inner_p95"], 1),
                            "shift_med": round(shift_disc["inner_med"], 1),
                        },
                    )

    return None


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

    k2_wide = 0.017 <= k2[0] <= KEYCAP_SLOT_MAX_W and k2[1] >= 0.42
    k3_wide = 0.018 <= k3[0] <= KEYCAP_SLOT_MAX_W and k3[1] >= 0.42
    k4_wide = 0.017 <= k4[0] <= KEYCAP_SLOT_MAX_W and k4[1] >= 0.42
    k2_any = 0.005 <= k2[0] <= KEYCAP_SLOT_MAX_W and k2[1] >= 0.40
    k3_any = 0.005 <= k3[0] <= KEYCAP_SLOT_MAX_W and k3[1] >= 0.40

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

    # 若无步行 Shift 且 s2/s3 区域存在宽键帽/亮反光并伴随真实暗盘（常见于 3 槽 0.171/0.250 错位到固定槽），
    # 不把假外环误判为明确 on_foot（交由 uncertain 6 帧迟滞容错，消除冰龙骑乘 0.5s 闪断）。
    likely_shifted_mount = (
        not foot_shift
        and dark_count >= 1
        and (k2_wide or k3_wide or k2[0] > KEYCAP_SLOT_MAX_W or k3[0] > KEYCAP_SLOT_MAX_W)
        and not (k2_any and not k2_wide)
        and not (k3_any and not k3_wide)
    )
    is_on_foot = (
        (foot_ring_count >= 2 and dark_count == 0)
        or (foot_ring_count >= 2 and not (k2_wide and k3_wide) and not likely_shifted_mount)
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

    # 键帽缺失兜底（如特效/界面缩放暂时遮挡键帽）：3 槽暗圆盘 + 无步行外框 + s2 有图标且无步行 Shift。
    no_keycap_mount = (
        not is_on_foot
        and foot_ring_count == 0
        and not foot_shift
        and s2_dark
        and s2_icon
        and dark_count >= 2
        and dark_flags[0]
        and dark_flags[2]
        and not (k2_any and not k2_wide)
        and not (k3_any and not k3_wide)
    )

    if standard_mount or alt_mount or no_keycap_mount:
        if s2_dark:
            dash_ready = _is_dash_ready(s2)
        else:
            dash_ready = any(
                df and kw and _is_dash_ready(s)
                for df, kw, s in ((dark_flags[1], k2_wide, s2), (dark_flags[2], k3_wide, s3), (dark_flags[3], k4_wide, s4))
            )
        reason = "standard" if standard_mount else ("flying_or_alt" if alt_mount else "disc_fallback")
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


def _select_pc_observation(obs_a, obs_b):
    """结合固定槽位结果（Layout A）与键帽行自校准结果（Layout B）。"""
    if obs_b is not None:
        if obs_b.kind == "on_foot" and obs_b.reason == "keycap_foot_row":
            # 步行四槽（左侧宽键帽 Shift + 右侧至少 2 颗单字键帽 Q/E/R）直接否决固定槽位假阳性。
            return obs_b
        if obs_b.kind == "mounted":
            if obs_b.reason == "keycap_pair":
                shift_dx = obs_b.metrics.get("shift_dx", 0.152)
                # 双按钮右盘在 0.04~0.12 时，固定四槽 s2 会落错到 Space，必须采用自校准结果。
                if shift_dx < 0.125 or obs_a.kind != "mounted":
                    return obs_b
            elif obs_b.reason == "keycap_triple":
                if obs_a.kind != "mounted":
                    return obs_b
                # 上游实测三槽 Shift 在 0.171，比固定 s2=0.152 偏移时优先采用自校准冲刺盘。
                if abs(obs_b.metrics.get("shift_dx", 0.152) - 0.152) > 0.012:
                    return obs_b
        elif obs_b.kind == "on_foot" and obs_a.kind != "mounted":
            return obs_b
    return obs_a


def _extract_core_row(row):
    """剔除最右边缘贴边非按钮窄图标（如 NVIDIA Overlay 浮标 dx<0.035）后返回核心键帽行。"""
    if len(row) < 2 or len(row) > 7:
        return None
    if any(b["w_h"] > KEYCAP_BANNER_W for b in row):
        return None
    core_row = [
        b for b in row
        if not (b["dx_h"] < KEYCAP_EDGE_MIN_DX and b["w_h"] < KEYCAP_WIDE_MIN_W)
    ]
    if len(core_row) < 2 or len(core_row) > 6:
        return None
    return core_row


def _find_shift_blob(frame_bgr, w, h, ox, oy, layout):
    """从键帽行中直接定位坐骑 Shift 冲刺键帽（供文字 OCR 确认骑乘后轻量测冷却用，不重复测 Space 盘）。"""
    u = _layout_scale(w, h, layout)
    rows = _label_rows(frame_bgr, w, h, ox, oy, u)
    for row in sorted(rows, key=lambda r: -len(r)):
        core_row = _extract_core_row(row)
        if not core_row:
            continue
        wide = [b for b in core_row if KEYCAP_WIDE_MIN_W <= b["w_h"] <= KEYCAP_WIDE_MAX_W and b["fill"] >= 0.35]
        narrow = [b for b in core_row if KEYCAP_MIN_W <= b["w_h"] < KEYCAP_WIDE_MIN_W]
        if len(core_row) == 2 and len(wide) == 2:
            left_b, right_b = core_row[0], core_row[1]
            gap = left_b["dx_h"] - right_b["dx_h"]
            ratio = max(left_b["w_h"], right_b["w_h"]) / max(1e-6, min(left_b["w_h"], right_b["w_h"]))
            if PAIR_GAP_RANGE[0] <= gap <= PAIR_GAP_RANGE[1] and ratio <= 1.9 and 0.045 <= right_b["dx_h"] <= 0.20:
                return right_b, u
        if len(core_row) == 3 and len(wide) == 2 and len(narrow) == 1:
            space_b, shift_b, skill_b = core_row[0], core_row[1], core_row[2]
            if (space_b in wide and shift_b in wide and skill_b in narrow
                    and PAIR_GAP_RANGE[0] <= space_b["dx_h"] - shift_b["dx_h"] <= PAIR_GAP_RANGE[1]
                    and PAIR_GAP_RANGE[0] <= shift_b["dx_h"] - skill_b["dx_h"] <= PAIR_GAP_RANGE[1]
                    and KEYCAP_EDGE_MIN_DX <= skill_b["dx_h"] <= 0.12 and space_b["dx_h"] <= 0.32):
                return shift_b, u
    return None, u


def _quick_dash_ready(frame_bgr, w, h, ox, oy, layout):
    """在文字 OCR 已确认骑乘后，仅对 Shift 单盘轻量检测坐骑冲刺是否冷却完毕（~3-4ms）。"""
    shift_b, u = _find_shift_blob(frame_bgr, w, h, ox, oy, layout)
    if shift_b is None and abs(float(w) / float(h) - 16.0 / 9.0) > 0.04:
        alt_layout = "base16x9" if layout == "height" else "height"
        shift_b, u = _find_shift_blob(frame_bgr, w, h, ox, oy, alt_layout)
    if shift_b is not None:
        shift_disc = _find_best_disc(frame_bgr, shift_b, w, h, ox, oy, u)
        if _disc_present(shift_disc) and not _is_disc_foot_ring(shift_disc):
            return _disc_dash_ready(shift_disc)
        return False
    # 兜底：若键帽短时反光遮挡，仅单点采样固定 s2 槽（无底部暗圆盘的纯飞行蝴蝶会直接返回 False）。
    s2 = _slot_metrics(frame_bgr, 0.152, 0.925, w, h, ox, oy, u)
    if _is_dark_disc(s2) and _has_icon(s2):
        k2 = _keycap_metrics(frame_bgr, 0.152, w, h, ox, oy, u)
        if 0.017 <= k2[0] <= KEYCAP_SLOT_MAX_W and k2[1] >= 0.42:
            return _is_dash_ready(s2)
    return False


def _inspect_mount_cv(frame_bgr, w, h, ox, oy, primary):
    """纯 CV 骑乘检测路径：优先结合键帽行自校准、右侧竖排飞行键帽与固定槽兜底。"""
    obs_b = _evaluate_keycap_rows(frame_bgr, w, h, ox, oy, primary)
    if obs_b is not None and obs_b.kind == "on_foot" and obs_b.reason == "keycap_foot_row":
        return obs_b
    obs_a = _evaluate_layout(frame_bgr, w, h, ox, oy, primary)
    primary_sel = _select_pc_observation(obs_a, obs_b)
    if primary_sel.kind != "mounted" and detect_flight_keycaps(frame_bgr, w, h, ox, oy, _layout_scale(w, h, primary)):
        return MountObservation(
            state=MountState(mounted=True, dash_ready=False),
            kind="mounted",
            reason="flight_keycaps",
            layout=primary,
        )

    # 非 16:9 纵横比（如 2560×1600 16:10 或超宽屏）下，仅当主坐标系未检出步行特征且固定槽未命中时，
    # 才尝试另一基准坐标系精确对齐；避免已检出步行键帽行后仍切到错位坐标系翻转成 mounted。
    if (abs(float(w) / float(h) - 16.0 / 9.0) > 0.04
            and primary_sel.kind != "on_foot"
            and obs_a.kind not in ("mounted", "on_foot")):
        alt_layout = "base16x9" if primary == "height" else "height"
        alt_b = _evaluate_keycap_rows(frame_bgr, w, h, ox, oy, alt_layout)
        if alt_b is not None and alt_b.kind == "on_foot" and alt_b.reason == "keycap_foot_row":
            return alt_b
        alt_a = _evaluate_layout(frame_bgr, w, h, ox, oy, alt_layout)
        alt = _select_pc_observation(alt_a, alt_b)
        if alt.kind != "mounted" and detect_flight_keycaps(frame_bgr, w, h, ox, oy, _layout_scale(w, h, alt_layout)):
            return MountObservation(
                state=MountState(mounted=True, dash_ready=False),
                kind="mounted",
                reason="flight_keycaps",
                layout=alt_layout,
            )
        if (alt.kind == "on_foot"
                or alt_a.kind in ("mounted", "on_foot")
                or KIND_PRIORITY[alt.kind] > KIND_PRIORITY[primary_sel.kind]):
            return alt

    return primary_sel


def inspect_mount_state(frame_bgr, client_size=None, preferred_layout=None, *,
                        ocr_fn=None, ocr_available_fn=None, preferred_text_band=None,
                        minimap_visible=None, check_dash=True):
    """返回完整的骑乘观测结果（支持右侧文字 OCR 优先 + 轻量冲刺检测 + 竖排/横排 CV 兜底）。"""
    if frame_bgr is None or frame_bgr.size == 0:
        return MountObservation(MountState(False, False), kind="no_hud", reason="empty")
    _ensure_cv()
    ch, cw = frame_bgr.shape[:2]
    if client_size is None:
        w, h, ox, oy = cw, ch, 0, 0
    else:
        w, h = client_size
        ox, oy = w - cw, h - ch
    if h < 200 or w < 320:
        return MountObservation(MountState(False, False), kind="no_hud", reason="too_small")

    primary = preferred_layout if preferred_layout in ("height", "base16x9") else "height"

    if ocr_fn is not None:
        bands_checked = 0
        ocr_still_ok = True
        for band_idx, band in mount_text_bands(frame_bgr, w, h, ox, oy, preferred_band=preferred_text_band):
            bands_checked += 1
            text = ocr_fn(band)
            if ocr_available_fn is not None and not ocr_available_fn():
                ocr_still_ok = False
                break
            parsed = mount_from_text(text)
            if parsed is not None:
                if parsed.mounted:
                    dash_ready = _quick_dash_ready(frame_bgr, w, h, ox, oy, primary) if check_dash else False
                    return MountObservation(
                        state=MountState(mounted=True, dash_ready=dash_ready),
                        kind="mounted",
                        reason="ocr_mount",
                        layout=primary,
                        metrics={"ocr_band": band_idx, "ocr_text": str(text or "")[:24]},
                    )
                return MountObservation(
                    state=MountState(False, False),
                    kind="on_foot",
                    reason="ocr_foot",
                    layout=primary,
                    metrics={"ocr_band": band_idx, "ocr_text": str(text or "")[:24]},
                )
        # 若 OCR 正常可用、小地图不可见且所有文字带均未读出（大地图/菜单/对话/过场），按 no_hud 安全退场防误按。
        if ocr_still_ok and bands_checked > 0 and minimap_visible is False:
            return MountObservation(
                state=MountState(False, False),
                kind="no_hud",
                reason="ocr_no_hud",
                layout=primary,
            )

    return _inspect_mount_cv(frame_bgr, w, h, ox, oy, primary)


def detect_mount_state(frame_bgr, client_size=None):
    """检测是否处于坐骑骑乘状态，以及右下角坐骑冲刺（Shift）是否已冷却完毕。"""
    return inspect_mount_state(frame_bgr, client_size).state


def _mobile_circles(width, height, specs):
    return np.array([(width - dx * height, cy * height, r * height) for dx, cy, r in specs], np.float32)


def inspect_mobile_mount_state(view_bgr):
    """手机版云玩界面骑乘识别；view_bgr 为已去黑边/标题栏的游戏画面。"""
    if view_bgr is None or view_bgr.size == 0:
        return MountObservation(MountState(False, False), kind="no_hud", reason="mobile_empty", layout="mobile")
    _ensure_cv()
    height, width = view_bgr.shape[:2]
    if height < 300 or width < 500:
        return MountObservation(MountState(False, False), kind="no_hud", reason="mobile_too_small", layout="mobile")
    from .calibrate import _ridge
    gray = cv2.cvtColor(view_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
    main, _ = _ridge(gray, _mobile_circles(width, height, (MOBILE_MAIN_BUTTON,)))
    main_score = float(main[0])
    if main_score < MOBILE_HUD_MIN:
        return MountObservation(
            MountState(False, False), kind="no_hud", reason="mobile_no_hud",
            layout="mobile", metrics={"main": round(main_score, 1)},
        )
    skills, _ = _ridge(gray, _mobile_circles(width, height, MOBILE_SKILL_BUTTONS))
    total = float(skills.sum())
    metrics = {"main": round(main_score, 1), "skills": round(total, 1)}
    if total >= MOBILE_WALK_MIN:
        return MountObservation(
            MountState(False, False), kind="on_foot", reason="mobile_foot",
            layout="mobile", metrics=metrics,
        )
    if total < MOBILE_RIDE_MAX:
        return MountObservation(
            MountState(True, False), kind="mounted", reason="mobile_mount",
            layout="mobile", metrics=metrics,
        )
    return MountObservation(
        MountState(False, False), kind="uncertain", reason="mobile_uncertain",
        layout="mobile", metrics=metrics,
    )


class MountMonitor:
    """骑乘状态分级迟滞去抖器：支持进场连续帧确认，并区分明确下马、无界面与亮背景/特效短暂模糊。"""

    def __init__(self, drop_frames=2, *, enter_frames=2, on_foot_drop_frames=None,
                 no_hud_drop_frames=3, uncertain_drop_frames=6):
        self.drop_frames = max(1, int(drop_frames))
        self.enter_frames = max(1, int(enter_frames))
        self.on_foot_drop_frames = max(1, int(self.drop_frames if on_foot_drop_frames is None else on_foot_drop_frames))
        self.no_hud_drop_frames = max(1, int(no_hud_drop_frames))
        self.uncertain_drop_frames = max(1, int(uncertain_drop_frames))
        self.state = MountState()
        self.last_observation = MountObservation()
        self.preferred_layout = None
        self.preferred_text_band = None
        self._absent = 0
        self._enter_hits = 0

    def reset(self):
        self.state = MountState()
        self.last_observation = MountObservation()
        self._absent = 0
        self._enter_hits = 0

    def update(self, detected):
        """兼容传入 MountState 或 MountObservation 的更新入口。"""
        if isinstance(detected, MountObservation):
            return self.update_observation(detected)
        if detected.mounted:
            self._absent = 0
            if not self.state.mounted:
                self._enter_hits += 1
                if self._enter_hits < self.enter_frames:
                    self.last_observation = MountObservation(state=detected, kind="mounted", reason="direct_pending")
                    return self.state
            else:
                self._enter_hits = self.enter_frames
            self.state = detected
            self.last_observation = MountObservation(state=detected, kind="mounted", reason="direct")
            return self.state
        self._enter_hits = 0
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
        if isinstance(obs.metrics, dict) and "ocr_band" in obs.metrics:
            self.preferred_text_band = obs.metrics["ocr_band"]
        if obs.kind == "mounted" and obs.state.mounted:
            self._absent = 0
            if not self.state.mounted:
                self._enter_hits += 1
                if self._enter_hits < self.enter_frames:
                    return self.state
            else:
                self._enter_hits = self.enter_frames
            if obs.layout in ("height", "base16x9"):
                self.preferred_layout = obs.layout
            self.state = obs.state
            return self.state
        self._enter_hits = 0
        if obs.kind == "on_foot" and obs.layout in ("height", "base16x9"):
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
