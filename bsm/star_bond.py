"""星结界面视觉识别：融合「无小地图门控 + 右下角双同心圆星结键 + 左侧 1/2/3... 星结卡纵列」。"""
from dataclasses import dataclass, field

cv2 = None
np = None


def _ensure_cv():
    global cv2, np
    if cv2 is None or np is None:
        import cv2 as _cv2
        import numpy as _np
        cv2, np = _cv2, _np


@dataclass(frozen=True)
class StarBondObservation:
    active: bool = False
    button_hit: bool = False
    cards_hit: bool = False
    reason: str = "no_match"
    layout: str = "height"
    metrics: dict = field(default_factory=dict)


def _layout_scale(full_w, full_h, layout):
    if layout == "base16x9":
        return min(float(full_h), float(full_w) * 9.0 / 16.0)
    return float(full_h)


def star_bond_br_roi(width, height):
    """返回右下角星结双同心圆按钮所在的局部抓屏区域 (x, y, w, h)。"""
    if width < 320 or height < 200:
        return None
    x1 = max(0, int(width - 0.30 * height) - 10)
    y1 = max(0, int(0.76 * height) - 10)
    rw = width - x1
    rh = height - y1
    if rw < 48 or rh < 48:
        return None
    return x1, y1, rw, rh


def star_bond_left_roi(width, height):
    """返回左侧 1/2/3... 星结卡纵列所在的局部抓屏区域 (x, y, w, h)。"""
    if width < 320 or height < 200:
        return None
    x2 = min(width, int(0.18 * height) + 10)
    y1 = max(0, int(0.16 * height))
    y2 = min(height, int(0.84 * height))
    if x2 < 24 or y2 - y1 < 80:
        return None
    return 0, y1, x2, y2 - y1


def _ring_stats(rad_g, dist_u, bin_idx, r_center, half_band, *, min_edge=24.0):
    """沿圆环分 24 个扇区统计径向梯度均值与有效圆周覆盖率（向量化实现）。"""
    mask = (dist_u >= r_center - half_band) & (dist_u <= r_center + half_band)
    if not mask.any():
        return 0.0, 0.0, 0
    vals = rad_g[mask]
    bins = bin_idx[mask]
    mean_g = float(vals.mean())
    counts = np.bincount(bins, minlength=24)
    present_mask = counts > 0
    present = int(present_mask.sum())
    if present == 0:
        return 0.0, 0.0, 0
    max_per_bin = np.zeros(24, dtype=np.float32)
    np.maximum.at(max_per_bin, bins, vals)
    hi_counts = np.bincount(bins[vals >= min_edge * 0.65], minlength=24)
    strong = int(((max_per_bin >= min_edge) & (hi_counts * 4 >= counts) & present_mask).sum())
    cov = float(strong) / float(present)
    return mean_g, cov, present


def _score_button_center(v, s, gx, gy, cx, cy, u):
    """评估候选中心 (cx, cy) 是否具备星结键「中心白卡 + 暗底护城河 + 内环 + 静默带 + 同心大外环」。"""
    ph, pw = v.shape[:2]
    # 仅在候选中心周围 ±0.115u 的局部窗口内计算极坐标，避免对整个 ROI 重复做三角运算
    win_r = int(round(0.115 * u)) + 2
    px1 = max(0, int(round(cx)) - win_r)
    px2 = min(pw, int(round(cx)) + win_r + 1)
    py1 = max(0, int(round(cy)) - win_r)
    py2 = min(ph, int(round(cy)) + win_r + 1)
    if px2 - px1 < 16 or py2 - py1 < 16:
        return None
    lv = v[py1:py2, px1:px2]
    ls = s[py1:py2, px1:px2]
    lgx = gx[py1:py2, px1:px2]
    lgy = gy[py1:py2, px1:px2]
    lcx = float(cx) - px1
    lcy = float(cy) - py1
    yy, xx = np.ogrid[:lv.shape[0], :lv.shape[1]]
    dx = xx - lcx
    dy = yy - lcy
    dist_px = np.sqrt(dx * dx + dy * dy)
    dist_u = dist_px / u

    core = dist_u <= 0.022
    moat = (dist_u >= 0.024) & (dist_u <= 0.033)
    if int(core.sum()) < 16 or int(moat.sum()) < 16:
        return None

    core_v = lv[core]
    core_s = ls[core]
    core_p95 = float(np.percentile(core_v, 95))
    core_white = float(((core_v > 175.0) & (core_s < 85.0)).mean())
    moat_med = float(np.median(lv[moat]))
    if core_p95 < 180.0 or core_white < 0.10:
        return None
    if moat_med > 145.0 or (core_p95 - moat_med) < 55.0:
        return None

    inv_r = 1.0 / np.maximum(1.0, dist_px)
    rad_g = np.abs(lgx * (dx * inv_r) + lgy * (dy * inv_r))
    theta = np.arctan2(dy, dx)
    bin_idx = np.clip(np.floor((theta + np.pi) * (24.0 / (2.0 * np.pi))).astype(np.int32), 0, 23)

    moat_g = float(rad_g[moat].mean())

    # 搜索最清晰的内圆环半径 r1
    best_inner = None
    for r1 in (0.036, 0.039, 0.042, 0.045):
        g1, cov1, bins1 = _ring_stats(rad_g, dist_u, bin_idx, r1, 0.0045, min_edge=26.0)
        if bins1 < 18:
            continue
        score1 = g1 * (0.4 + cov1)
        if best_inner is None or score1 > best_inner[0]:
            best_inner = (score1, r1, g1, cov1, bins1)
    if best_inner is None:
        return None
    _, r1, inner_g, inner_cov, _ = best_inner
    if inner_cov < 0.65 or inner_g < 32.0 or moat_g > inner_g * 0.72:
        return None

    # 内外环之间存在明显的径向梯度静默过渡带
    gap = (dist_u >= r1 * 1.28) & (dist_u <= r1 * 1.78)
    if int(gap.sum()) < 24:
        return None
    gap_g = float(rad_g[gap].mean())

    # 搜索同心外圆环 r2 ≈ 2.00..2.32 * r1（只统计落在画面内的有效圆弧）
    best_outer = None
    for mult in (2.00, 2.10, 2.20, 2.30):
        r2 = r1 * mult
        g2, cov2, bins2 = _ring_stats(rad_g, dist_u, bin_idx, r2, 0.0055, min_edge=22.0)
        if bins2 < 12:
            continue
        score2 = g2 * (0.4 + cov2)
        if best_outer is None or score2 > best_outer[0]:
            best_outer = (score2, r2, g2, cov2, bins2)
    if best_outer is None:
        return None
    _, r2, outer_g, outer_cov, outer_bins = best_outer

    ratio_in = inner_g / max(1.0, gap_g)
    ratio_out = outer_g / max(1.0, gap_g)
    matched = bool(
        outer_cov >= 0.55
        and outer_g >= 28.0
        and ratio_in >= 1.55
        and ratio_out >= 1.45
    )
    strong = bool(
        matched
        and inner_cov >= 0.75
        and outer_cov >= 0.65
        and inner_g >= 50.0
        and outer_g >= 34.0
        and ratio_out >= 1.80
    )
    confidence = (inner_cov + outer_cov) * 50.0 + min(inner_g, 120.0) * 0.4 + min(outer_g, 120.0) * 0.4
    return {
        "matched": matched,
        "strong": strong,
        "confidence": round(confidence, 1),
        "r1": round(r1, 3),
        "r2": round(r2, 3),
        "inner_g": round(inner_g, 1),
        "inner_cov": round(inner_cov, 2),
        "gap_g": round(gap_g, 1),
        "outer_g": round(outer_g, 1),
        "outer_cov": round(outer_cov, 2),
        "outer_bins": int(outer_bins),
        "core_p95": round(core_p95, 1),
        "moat_med": round(moat_med, 1),
    }


def _evaluate_button_layout(frame_bgr, w, h, ox, oy, layout):
    u = _layout_scale(w, h, layout)
    ch, cw = frame_bgr.shape[:2]
    hsv = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2HSV)
    v = hsv[:, :, 2].astype(np.float32)
    s = hsv[:, :, 1].astype(np.float32)
    gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)

    # 限定候选搜索窗：dx_u ∈ [0.095, 0.225], cy_u ∈ [0.84, 0.96]
    sx1 = max(0, int(round(w - 0.225 * u)) - ox)
    sx2 = min(cw, int(round(w - 0.095 * u)) - ox)
    sy1 = max(0, int(round(h - 0.160 * u)) - oy)
    sy2 = min(ch, int(round(h - 0.040 * u)) - oy)
    if sx2 - sx1 < 12 or sy2 - sy1 < 12:
        return None

    sub_v = v[sy1:sy2, sx1:sx2]
    sub_s = s[sy1:sy2, sx1:sx2]
    sub_gray = gray[sy1:sy2, sx1:sx2]
    blur = cv2.GaussianBlur(sub_gray, (0, 0), max(2.0, 0.012 * u))
    white_mask = (
        ((sub_v > 185.0) & (sub_s < 75.0))
        | (((sub_gray - blur) > 32.0) & (sub_v > 165.0) & (sub_s < 85.0))
    ).astype(np.uint8)

    # 轻度闭运算把中间镂空的白卡片合并成一个整体中心
    k_sz = max(3, int(round(0.006 * u)) | 1)
    closed = cv2.morphologyEx(white_mask, cv2.MORPH_CLOSE, np.ones((k_sz, k_sz), np.uint8))
    count, _, stats, cents = cv2.connectedComponentsWithStats(closed, 8)
    nom_x = (w - 0.155 * u) - ox
    nom_y = (h - 0.084 * u) - oy
    candidates = []
    min_area = max(16, int(0.00010 * u * u))
    for i in range(1, count):
        _, _, bw, bh, area = stats[i]
        if area < min_area:
            continue
        if max(bw, bh) < 0.012 * u or max(bw, bh) > 0.062 * u:
            continue
        if min(bw, bh) < 0.006 * u:
            continue
        cx = sx1 + float(cents[i][0])
        cy = sy1 + float(cents[i][1])
        dist_nom = ((cx - nom_x) ** 2 + (cy - nom_y) ** 2) ** 0.5 / u
        candidates.append((dist_nom, cx, cy))
    candidates.sort(key=lambda item: item[0])
    probes = [(cx, cy) for _, cx, cy in candidates[:4]]
    if sx1 <= nom_x < sx2 and sy1 <= nom_y < sy2:
        probes.append((nom_x, nom_y))

    best = None
    for cx, cy in probes:
        res = _score_button_center(v, s, gx, gy, cx, cy, u)
        if res is None:
            continue
        res["dx_u"] = round((w - (ox + cx)) / u, 3)
        res["cy_u"] = round(1.0 - (h - (oy + cy)) / u, 3)
        if best is None or (res["matched"], res["confidence"]) > (best["matched"], best["confidence"]):
            best = res
    return best


def _normalize_roi(frame_bgr, w, h, ox, oy, target_h=720.0):
    """高分屏 ROI 等比缩至 ~720p 高度，既保证 2K/4K 实时 <5ms，又让细线 Sobel 响应跨分辨率一致。"""
    if h <= target_h * 1.15:
        return frame_bgr, int(w), int(h), int(ox), int(oy)
    ratio = target_h / float(h)
    ch, cw = frame_bgr.shape[:2]
    nw = max(16, int(round(cw * ratio)))
    nh = max(16, int(round(ch * ratio)))
    small = cv2.resize(frame_bgr, (nw, nh), interpolation=cv2.INTER_AREA)
    sw = max(nw, int(round(w * ratio)))
    sh = max(nh, int(round(h * ratio)))
    sox = max(0, int(round(ox * ratio)))
    soy = max(0, int(round(oy * ratio)))
    return small, sw, sh, sox, soy


def inspect_star_bond_button(frame_bgr, client_size=None, preferred_layout=None):
    """检测右下角星结键双同心圆靶心，返回 (hit, strong, layout, metrics)。"""
    if frame_bgr is None or frame_bgr.size == 0:
        return False, False, "height", {}
    _ensure_cv()
    ch, cw = frame_bgr.shape[:2]
    if client_size is None:
        w, h, ox, oy = cw, ch, 0, 0
    else:
        w, h = client_size
        ox, oy = w - cw, h - ch
    if w < 320 or h < 200:
        return False, False, "height", {}

    frame_bgr, sw, sh, sox, soy = _normalize_roi(frame_bgr, w, h, ox, oy)
    primary = preferred_layout if preferred_layout in ("height", "base16x9") else "height"
    layouts = [primary]
    if abs(float(w) / float(h) - 16.0 / 9.0) > 0.04:
        layouts.append("base16x9" if primary == "height" else "height")

    best_hit = None
    best_miss = None
    for lay in layouts:
        res = _evaluate_button_layout(frame_bgr, sw, sh, sox, soy, lay)
        if res is None:
            continue
        if res["matched"]:
            if best_hit is None or res["confidence"] > best_hit[1]["confidence"]:
                best_hit = (lay, res)
            if res["strong"]:
                break
        elif best_miss is None or res["confidence"] > best_miss[1]["confidence"]:
            best_miss = (lay, res)

    if best_hit is not None:
        lay, res = best_hit
        return True, bool(res["strong"]), lay, res
    if best_miss is not None:
        lay, res = best_miss
        return False, False, lay, res
    return False, False, primary, {}


def _check_paired_card(v, s, sobel_x, bx, cy, u):
    """校验左侧数字圆标 (bx, cy) 正右侧是否存在竖向星结卡牌矩形。"""
    ch, cw = v.shape[:2]
    y1 = max(0, int(round(cy - 0.044 * u)))
    y2 = min(ch, int(round(cy + 0.044 * u)))
    x1 = max(0, int(round(bx + 0.026 * u)))
    x2 = min(cw, int(round(bx + 0.125 * u)))
    if y2 - y1 < 12 or x2 - x1 < 16:
        return False, False, 0.0

    # 1) 卡牌左右直边：沿垂直方向求 |Sobel_x| 列均值，须找到间距约 0.036u..0.075u 的双直边峰
    col_gx = sobel_x[y1:y2, x1:x2].mean(axis=0)
    span_w = col_gx.size
    min_gap = max(6, int(round(0.034 * u)))
    max_gap = min(span_w - 1, int(round(0.078 * u)))
    if min_gap >= max_gap:
        return False, False, 0.0

    best_pair = None
    for lx in range(0, span_w - min_gap):
        lg = float(col_gx[lx])
        if lg < 52.0:
            continue
        rx_end = min(span_w, lx + max_gap + 1)
        seg = col_gx[lx + min_gap:rx_end]
        if seg.size == 0:
            continue
        rel = int(np.argmax(seg))
        rg = float(seg[rel])
        if rg < 52.0:
            continue
        score = min(lg, rg) + 0.25 * (lg + rg)
        if best_pair is None or score > best_pair[0]:
            best_pair = (score, x1 + lx, x1 + lx + min_gap + rel, lg, rg)
    if best_pair is None:
        return False, False, 0.0

    _, card_x1, card_x2, lg, rg = best_pair
    card_v = v[y1:y2, card_x1:card_x2]
    card_s = s[y1:y2, card_x1:card_x2]
    if card_v.size < 40:
        return False, False, 0.0

    # 2) 卡牌内部结构：暗卡心（奇波剪影）与亮边框/底部数字的高对比度
    card_p95 = float(np.percentile(card_v, 95))
    card_p20 = float(np.percentile(card_v, 20))
    if card_p95 < 145.0 or (card_p95 - card_p20) < 75.0:
        return False, False, 0.0

    # 3) 判断该卡是否为高亮选中卡（白/淡金发光边框环绕；选中卡略高于普通卡，纵向放宽至 ±0.056u 检测上下发光边）
    gy1 = max(0, int(round(cy - 0.056 * u)))
    gy2 = min(ch, int(round(cy + 0.056 * u)))
    gx1 = max(0, card_x1 - 2)
    gx2 = min(cw, card_x2 + 2)
    g_v = v[gy1:gy2, gx1:gx2]
    g_s = s[gy1:gy2, gx1:gx2]
    hi_mask = (g_v > 195.0) & (g_s < 95.0)
    top_hi = float(hi_mask[:max(4, int(round(0.016 * u))), :].any(axis=0).mean()) if g_v.shape[0] >= 8 else 0.0
    bot_hi = float(hi_mask[-max(4, int(round(0.016 * u))):, :].any(axis=0).mean()) if g_v.shape[0] >= 8 else 0.0
    left_hi = float(hi_mask[:, :max(3, int(round(0.009 * u)))].any(axis=1).mean()) if g_v.shape[1] >= 8 else 0.0
    right_hi = float(hi_mask[:, -max(3, int(round(0.009 * u))):].any(axis=1).mean()) if g_v.shape[1] >= 8 else 0.0
    glow_sides = sum(frac >= 0.45 for frac in (top_hi, bot_hi, left_hi, right_hi))
    glow_avg = 0.25 * (top_hi + bot_hi + left_hi + right_hi)
    selected_glow = bool(glow_sides >= 3 or (glow_avg >= 0.35 and max(lg, rg) >= 160.0))
    return True, selected_glow, round(min(lg, rg), 1)


def _evaluate_cards_layout(frame_bgr, w, h, ox, oy, layout):
    u = _layout_scale(w, h, layout)
    ch, cw = frame_bgr.shape[:2]
    hsv = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2HSV)
    v = hsv[:, :, 2].astype(np.float32)
    s = hsv[:, :, 1].astype(np.float32)
    gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
    sobel_x = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))

    # 1) 扫描左侧数字圆标列 x ∈ [0.014u, 0.068u]
    bx1 = max(0, int(round(0.014 * u)) - ox)
    bx2 = min(cw, int(round(0.068 * u)) - ox)
    by1 = max(0, int(round(0.18 * h)) - oy)
    by2 = min(ch, int(round(0.82 * h)) - oy)
    if bx2 - bx1 < 6 or by2 - by1 < 40:
        return 0, False, {}

    strip_g = gray[by1:by2, bx1:bx2]
    strip_v = v[by1:by2, bx1:bx2]
    strip_s = s[by1:by2, bx1:bx2]
    blur = cv2.GaussianBlur(strip_g, (0, 0), max(1.2, 0.004 * u))
    diff = strip_g - blur
    digit_mask = ((diff > 15.0) & (strip_v > 125.0) & (strip_s < 90.0)).astype(np.uint8)
    count, _, stats, cents = cv2.connectedComponentsWithStats(digit_mask, 8)

    br_in = max(2, int(round(0.005 * u)))
    br_out = max(5, int(round(0.012 * u)))
    paired = []
    for i in range(1, count):
        _, _, bw, bh, area = stats[i]
        if area < max(3, int(6e-6 * u * u)):
            continue
        if bh < max(3, 0.0045 * u) or bh > 0.025 * u or bw > 0.022 * u:
            continue
        bx = bx1 + float(cents[i][0])
        cy = by1 + float(cents[i][1])
        # 验证圆标内亮数字与周边暗底对比
        py1, py2 = max(0, int(round(cy)) - br_out), min(ch, int(round(cy)) + br_out + 1)
        px1, px2 = max(0, int(round(bx)) - br_out), min(cw, int(round(bx)) + br_out + 1)
        if py2 - py1 < 5 or px2 - px1 < 5:
            continue
        bp = v[py1:py2, px1:px2]
        yy, xx = np.ogrid[:bp.shape[0], :bp.shape[1]]
        dist = np.sqrt((xx - (bx - px1)) ** 2 + (yy - (cy - py1)) ** 2)
        in_m = dist <= br_in
        ring_m = (dist > br_in) & (dist <= br_out)
        if not in_m.any() or not ring_m.any():
            continue
        c_max = float(bp[in_m].max())
        r_med = float(np.median(bp[ring_m]))
        if c_max < 160.0 or (c_max - r_med) < 42.0:
            continue
        ok, glow, edge_g = _check_paired_card(v, s, sobel_x, bx, cy, u)
        if ok:
            paired.append((bx, cy, glow, edge_g))

    if not paired:
        return 0, False, {"paired_n": 0}

    # 2) 按 x 坐标垂直共线聚簇，并在同一列内按合理垂直间距 [0.070u, 0.148u] 取最长序列
    x_tol = max(3.0, 0.012 * u)
    min_dy = 0.068 * u
    max_dy = 0.155 * u
    best_col = []
    for anchor_x, _, _, _ in paired:
        col = sorted([p for p in paired if abs(p[0] - anchor_x) <= x_tol], key=lambda p: p[1])
        # 去重（同一圆标数字可能拆成两小块）
        dedup = []
        for item in col:
            if not dedup or item[1] - dedup[-1][1] >= 0.030 * u:
                dedup.append(item)
            elif item[2] and not dedup[-1][2]:
                dedup[-1] = item
        # 找满足合法纵向步长的最长递增链
        n = len(dedup)
        dp = [[dedup[idx]] for idx in range(n)]
        for i in range(n):
            for j in range(i):
                dy = dedup[i][1] - dedup[j][1]
                if min_dy <= dy <= max_dy and len(dp[j]) + 1 > len(dp[i]):
                    dp[i] = [*dp[j], dedup[i]]
        cand = max(dp, key=lambda chain: (len(chain), any(c[2] for c in chain)))
        if (len(cand), any(c[2] for c in cand)) > (len(best_col), any(c[2] for c in best_col)):
            best_col = cand

    has_glow = any(item[2] for item in best_col)
    metrics = {
        "paired_n": len(best_col),
        "glow": has_glow,
        "badge_x": round((ox + best_col[0][0]) / u, 3) if best_col else 0.0,
        "ys": [round((oy + item[1]) / h, 3) for item in best_col],
    }
    return len(best_col), has_glow, metrics


def inspect_star_bond_cards(frame_bgr, client_size=None, roi_origin=None, preferred_layout=None):
    """检测左侧 1/2/3... 星结卡纵列，返回 (paired_count, has_selected_glow, layout, metrics)。"""
    if frame_bgr is None or frame_bgr.size == 0:
        return 0, False, "height", {}
    _ensure_cv()
    ch, cw = frame_bgr.shape[:2]
    if client_size is None:
        w, h = cw, ch
        ox, oy = (0, 0) if roi_origin is None else roi_origin
    else:
        w, h = client_size
        if roi_origin is None:
            roi = star_bond_left_roi(w, h)
            ox, oy = (roi[0], roi[1]) if roi is not None else (0, 0)
        else:
            ox, oy = roi_origin
    if w < 320 or h < 200:
        return 0, False, "height", {}

    frame_bgr, sw, sh, sox, soy = _normalize_roi(frame_bgr, w, h, ox, oy)
    primary = preferred_layout if preferred_layout in ("height", "base16x9") else "height"
    layouts = [primary]
    if abs(float(w) / float(h) - 16.0 / 9.0) > 0.04:
        layouts.append("base16x9" if primary == "height" else "height")

    best = (0, False, primary, {})
    for lay in layouts:
        cnt, glow, metrics = _evaluate_cards_layout(frame_bgr, sw, sh, sox, soy, lay)
        if (cnt, glow) > (best[0], best[1]):
            best = (cnt, glow, lay, metrics)
        if cnt >= 2:
            break
    return best


def inspect_star_bond_state(full_bgr, *, minimap_visible=False, preferred_layout=None):
    """整帧一键检测（供云玩或离线测试调用）：需同时满足无小地图 + 右下角星结键 + 左侧 1/2/3... 卡列。"""
    if minimap_visible:
        return StarBondObservation(active=False, reason="minimap_visible")
    if full_bgr is None or full_bgr.size == 0:
        return StarBondObservation(active=False, reason="empty")
    _ensure_cv()
    h, w = full_bgr.shape[:2]
    br_box = star_bond_br_roi(w, h)
    left_box = star_bond_left_roi(w, h)
    if br_box is None or left_box is None:
        return StarBondObservation(active=False, reason="too_small")

    bx, by, bw, bh = br_box
    br_crop = full_bgr[by:by + bh, bx:bx + bw]
    btn_hit, btn_strong, lay, btn_m = inspect_star_bond_button(
        br_crop, (w, h), preferred_layout=preferred_layout
    )
    if not btn_hit:
        return StarBondObservation(
            active=False, button_hit=False, cards_hit=False,
            reason="no_button", layout=lay, metrics=btn_m,
        )

    lx, ly, lw, lh = left_box
    left_crop = full_bgr[ly:ly + lh, lx:lx + lw]
    card_n, has_glow, card_lay, card_m = inspect_star_bond_cards(
        left_crop, (w, h), roi_origin=(lx, ly), preferred_layout=lay
    )
    cards_hit = bool(card_n >= 2 or (card_n == 1 and has_glow and btn_strong))
    merged = {**btn_m, **card_m}
    if cards_hit:
        reason = "star_bond_full" if card_n >= 2 else "star_bond_single_card"
        return StarBondObservation(
            active=True, button_hit=True, cards_hit=True,
            reason=reason, layout=card_lay, metrics=merged,
        )
    return StarBondObservation(
        active=False, button_hit=True, cards_hit=False,
        reason="no_cards", layout=lay, metrics=merged,
    )


class StarBondMonitor:
    """星结界面非对称迟滞器：进入 0 延迟即刻禁切，小地图恢复即刻解除，小地图仍隐时短暂防特效闪断。"""

    def __init__(self, release_frames=2):
        self.release_frames = max(1, int(release_frames))
        self.active = False
        self.last_observation = StarBondObservation()
        self.preferred_layout = None
        self._miss = 0

    def reset(self):
        self.active = False
        self.last_observation = StarBondObservation()
        self._miss = 0

    def update(self, obs, *, minimap_visible=False):
        if minimap_visible:
            self.active = False
            self._miss = 0
            self.last_observation = StarBondObservation(active=False, reason="minimap_visible")
            return False
        self.last_observation = obs
        if obs.active:
            self._miss = 0
            if obs.layout in ("height", "base16x9"):
                self.preferred_layout = obs.layout
            self.active = True
            return True
        if self.active:
            self._miss += 1
            if self._miss < self.release_frames:
                return True
        self._miss = 0
        self.active = False
        return False
