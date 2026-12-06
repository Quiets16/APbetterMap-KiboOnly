"""地图底图、点位图标和标尺的共用渲染逻辑。"""
from functools import lru_cache
import math

from PIL import Image, ImageDraw, ImageFilter

from .mapdata import RESOURCES, ROOT, SIZE
from .poi import CATEGORIES, FALLBACK, ICONS
from .theme import C

BACKGROUND = "#161D28"
SPECIAL_KIBO_BASE_SIZE = 26
# Fit world X/Z against map lng/(8192-lat), excluding spawners.
# RMS residuals: 1.06e-5 m for xysg and 1.23e-5 m for fls.
METERS_PER_PIXEL = {"xysg": 2100 / SIZE, "fls": 2500 / SIZE}
_EDGE_KERNEL = None
_SWEEP_LUTS = {}


def _sweep_luts(theme_name, highlight_mask):
    key = (theme_name, bool(highlight_mask))
    cached = _SWEEP_LUTS.get(key)
    if cached is not None:
        return cached
    import numpy as np
    if highlight_mask:
        if theme_name == "light":
            fill_bgr, edge_bgr = (215, 38, 198), (185, 22, 168)
            fill_alpha, edge_alpha = 0.32, 0.88
        else:
            fill_bgr, edge_bgr = (245, 72, 224), (255, 138, 250)
            fill_alpha, edge_alpha = 0.34, 0.90
    elif theme_name == "light":
        fill_bgr, edge_bgr = (120, 168, 24), (96, 138, 16)
        fill_alpha, edge_alpha = 0.22, 0.75
    else:
        fill_bgr, edge_bgr = (164, 216, 63), (195, 240, 101)
        fill_alpha, edge_alpha = 0.24, 0.72
    ramp = np.arange(256, dtype=np.float32)

    def _make_lut(color, alpha):
        lut = np.empty((256, 1, 3), dtype=np.uint8)
        inv = 1.0 - alpha
        for ch, col in enumerate(color):
            lut[:, 0, ch] = (ramp * inv + col * alpha).astype(np.uint8)
        return lut

    pair = (_make_lut(fill_bgr, fill_alpha), _make_lut(edge_bgr, edge_alpha))
    _SWEEP_LUTS[key] = pair
    return pair


def composite_sweep_bgr(scaled_bgr, sweep_mask, map_left, map_top, map_right, map_bottom,
                        theme_name="dark", uncovered=(), *, highlight_mask=False):
    """把扫图 100 米覆盖掩膜（以及全图缩放下未覆盖的奇波/首领提示点）合成为底图 BGR。"""
    global _EDGE_KERNEL
    import cv2
    import numpy as np
    if _EDGE_KERNEL is None:
        _EDGE_KERNEL = np.ones((3, 3), np.uint8)
    out_h, out_w = scaled_bgr.shape[:2]
    span_x = map_right - map_left
    span_y = map_bottom - map_top
    if out_w <= 0 or out_h <= 0 or span_x <= 0 or span_y <= 0:
        return scaled_bgr

    if sweep_mask is not None and sweep_mask.size:
        mh, mw = sweep_mask.shape[:2]
        mask_scale = SIZE / mh
        mx1 = max(0, math.floor(map_left / mask_scale) - 1)
        my1 = max(0, math.floor(map_top / mask_scale) - 1)
        mx2 = min(mw, math.ceil(map_right / mask_scale) + 1)
        my2 = min(mh, math.ceil(map_bottom / mask_scale) + 1)
        if mx2 > mx1 and my2 > my1:
            bx, by, bw, bh = cv2.boundingRect(sweep_mask[my1:my2, mx1:mx2])
            if bw > 0 and bh > 0:
                scale_x = out_w / span_x
                scale_y = out_h / span_y
                vx1 = max(0, math.floor(((mx1 + bx) * mask_scale - map_left) * scale_x) - 3)
                vy1 = max(0, math.floor(((my1 + by) * mask_scale - map_top) * scale_y) - 3)
                vx2 = min(out_w, math.ceil(((mx1 + bx + bw) * mask_scale - map_left) * scale_x) + 3)
                vy2 = min(out_h, math.ceil(((my1 + by + bh) * mask_scale - map_top) * scale_y) + 3)
                roi_w, roi_h = vx2 - vx1, vy2 - vy1
                if roi_w > 0 and roi_h > 0:
                    sx = span_x / (out_w * mask_scale)
                    sy = span_y / (out_h * mask_scale)
                    matrix = np.array([
                        [sx, 0.0, map_left / mask_scale + sx * vx1],
                        [0.0, sy, map_top / mask_scale + sy * vy1],
                    ], dtype=np.float32)
                    warped = cv2.warpAffine(
                        sweep_mask, matrix, (roi_w, roi_h),
                        flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                        borderMode=cv2.BORDER_CONSTANT, borderValue=0,
                    )
                    _, binary = cv2.threshold(warped, 127, 255, cv2.THRESH_BINARY)
                    if cv2.countNonZero(binary):
                        edge = cv2.morphologyEx(binary, cv2.MORPH_GRADIENT, _EDGE_KERNEL)
                        interior = cv2.subtract(binary, edge)
                        fill_lut, edge_lut = _sweep_luts(theme_name, highlight_mask)
                        roi = scaled_bgr[vy1:vy2, vx1:vx2]
                        if cv2.countNonZero(interior):
                            cv2.copyTo(cv2.LUT(roi, fill_lut), interior, roi)
                        if cv2.countNonZero(edge):
                            cv2.copyTo(cv2.LUT(roi, edge_lut), edge, roi)

    if uncovered:
        border = (255, 255, 255) if theme_name == "light" else (24, 29, 40)
        scale_x = out_w / span_x
        scale_y = out_h / span_y
        for p in uncovered:
            if not (map_left - 8 <= p.x <= map_right + 8 and map_top - 8 <= p.y <= map_bottom + 8):
                continue
            cx = round((p.x - map_left) * scale_x)
            cy = round((p.y - map_top) * scale_y)
            color = (48, 59, 255) if p.category == "地区首领" else (168, 92, 255)
            cv2.circle(scaled_bgr, (cx, cy), 4, border, -1, cv2.LINE_AA)
            cv2.circle(scaled_bgr, (cx, cy), 3, color, -1, cv2.LINE_AA)

    return scaled_bgr


def _hex_to_bgr(hex_color):
    value = str(hex_color or "").lstrip("#")
    if len(value) != 6:
        return (91, 100, 255)
    return int(value[4:6], 16), int(value[2:4], 16), int(value[0:2], 16)


def composite_routes_bgr(scaled_bgr, routes, map_left, map_top, map_right, map_bottom,
                         theme_name="dark", highlight_id=None):
    """在视口底图 BGR 上叠加矢量扫图路线（深色描边、方向箭头、起点编号与终点环）。"""
    if not routes:
        return scaled_bgr
    import cv2
    import numpy as np
    out_h, out_w = scaled_bgr.shape[:2]
    span_x = map_right - map_left
    span_y = map_bottom - map_top
    if out_w <= 0 or out_h <= 0 or span_x <= 0 or span_y <= 0:
        return scaled_bgr

    scale_x = out_w / span_x
    scale_y = out_h / span_y
    zoom = 0.5 * (scale_x + scale_y)
    pad = 32.0 / max(zoom, 0.05)
    outline_bgr = (43, 37, 28)
    halo_bgr = (255, 255, 255) if theme_name == "light" else (160, 224, 245)
    arrow_fill = (250, 255, 255)
    badge_text_bgr = (24, 29, 40)

    ordered = sorted(
        routes,
        key=lambda seg: (seg.id == highlight_id, not getattr(seg, "optional", False)),
    )
    for seg in ordered:
        pts_raw = seg.points
        if len(pts_raw) < 2:
            continue
        xs = [pt[0] for pt in pts_raw]
        ys = [pt[1] for pt in pts_raw]
        if (max(xs) < map_left - pad or min(xs) > map_right + pad
                or max(ys) < map_top - pad or min(ys) > map_bottom + pad):
            continue

        pts_f = [((px - map_left) * scale_x, (py - map_top) * scale_y) for px, py in pts_raw]
        pts = np.array([[round(x), round(y)] for x, y in pts_f], dtype=np.int32)
        color_bgr = _hex_to_bgr(seg.color)
        is_hl = seg.id == highlight_id

        core_w = max(2, min(5, round(2.2 + zoom * 2.5)))
        outline_w = core_w + 4
        if is_hl:
            cv2.polylines(scaled_bgr, [pts], False, halo_bgr, outline_w + 4, cv2.LINE_AA)
            core_w += 1
            outline_w += 1
        cv2.polylines(scaled_bgr, [pts], False, outline_bgr, outline_w, cv2.LINE_AA)
        cv2.polylines(scaled_bgr, [pts], False, color_bgr, core_w, cv2.LINE_AA)

        ah_len = max(5.5, min(9.5, 5.0 + zoom * 4.0))
        ah_w = ah_len * 0.72
        for i in range(len(pts_f) - 1):
            ax, ay = pts_f[i]
            bx, by = pts_f[i + 1]
            seg_len = math.hypot(bx - ax, by - ay)
            if seg_len < 24.0:
                continue
            ux, uy = (bx - ax) / seg_len, (by - ay) / seg_len
            nx, ny = -uy, ux
            n_arrows = max(1, int(seg_len // 115))
            for k in range(1, n_arrows + 1):
                t = k / (n_arrows + 1)
                cx = ax + (bx - ax) * t
                cy = ay + (by - ay) * t
                if not (-20 <= cx <= out_w + 20 and -20 <= cy <= out_h + 20):
                    continue
                tip = (round(cx + ux * ah_len), round(cy + uy * ah_len))
                lpt = (round(cx - ux * (ah_len * 0.65) + nx * ah_w),
                       round(cy - uy * (ah_len * 0.65) + ny * ah_w))
                rpt = (round(cx - ux * (ah_len * 0.65) - nx * ah_w),
                       round(cy - uy * (ah_len * 0.65) - ny * ah_w))
                tri = np.array([tip, lpt, rpt], dtype=np.int32)
                cv2.fillConvexPoly(scaled_bgr, tri, arrow_fill, cv2.LINE_AA)
                cv2.polylines(scaled_bgr, [tri], True, outline_bgr, 1, cv2.LINE_AA)

        ex, ey = int(pts[-1][0]), int(pts[-1][1])
        if -20 <= ex <= out_w + 20 and -20 <= ey <= out_h + 20:
            er = max(4, min(7, round(4.0 + zoom * 3.0)))
            cv2.circle(scaled_bgr, (ex, ey), er, outline_bgr, 4, cv2.LINE_AA)
            cv2.circle(scaled_bgr, (ex, ey), er, color_bgr, 2, cv2.LINE_AA)

        sx, sy = int(pts[0][0]), int(pts[0][1])
        if -24 <= sx <= out_w + 24 and -24 <= sy <= out_h + 24:
            sr = max(6, min(11, round(5.5 + zoom * 5.0))) + (1 if is_hl else 0)
            if is_hl:
                cv2.circle(scaled_bgr, (sx, sy), sr + 4, halo_bgr, -1, cv2.LINE_AA)
            cv2.circle(scaled_bgr, (sx, sy), sr + 2, outline_bgr, -1, cv2.LINE_AA)
            cv2.circle(scaled_bgr, (sx, sy), sr, color_bgr, -1, cv2.LINE_AA)
            badge = getattr(seg, "badge", "")
            if badge and sr >= 6:
                font_scale = max(0.32, min(0.48, sr * 0.044)) * (0.85 if len(badge) > 1 else 1.0)
                thickness = 2 if sr >= 10 else 1
                (tw, th), _ = cv2.getTextSize(badge, cv2.FONT_HERSHEY_SIMPLEX, font_scale, thickness)
                cv2.putText(
                    scaled_bgr, badge,
                    (sx - tw // 2, sy + (th + 1) // 2),
                    cv2.FONT_HERSHEY_SIMPLEX, font_scale, badge_text_bgr, thickness, cv2.LINE_AA,
                )

    return scaled_bgr


def viewport_image(data, center, zoom, width, height, sweep_mask=None, theme_name="dark", uncovered=(),
                   routes=(), highlight_route_id=None, sweep_highlight=False):
    import cv2
    if zoom <= .125:
        factor = 8
    elif zoom >= .75 and hasattr(data, "original_crop"):
        factor = 1
    elif 4 in data.display:
        factor = 4
    else:
        factor = 2
    z = zoom*factor
    limit = SIZE//factor
    left = center[0]/factor-width/(2*z)
    top = center[1]/factor-height/(2*z)
    x1, y1 = max(0, math.floor(left)), max(0, math.floor(top))
    x2, y2 = min(limit, math.ceil(left+width/z)), min(limit, math.ceil(top+height/z))
    if x2 <= x1 or y2 <= y1:
        return None
    crop = (data.original_crop(x1, y1, x2, y2) if factor == 1
            else data.display[factor][y1:y2, x1:x2])
    size = max(1, round((x2-x1)*z)), max(1, round((y2-y1)*z))
    scaled = cv2.resize(crop, size, interpolation=cv2.INTER_AREA if z < 1 else cv2.INTER_LINEAR)
    if sweep_mask is not None or uncovered:
        composite_sweep_bgr(scaled, sweep_mask, x1 * factor, y1 * factor, x2 * factor, y2 * factor,
                            theme_name, uncovered, highlight_mask=sweep_highlight)
    if routes:
        composite_routes_bgr(scaled, routes, x1 * factor, y1 * factor, x2 * factor, y2 * factor,
                             theme_name, highlight_id=highlight_route_id)
    return Image.fromarray(cv2.cvtColor(scaled, cv2.COLOR_BGR2RGB)), round((x1-left)*z), round((y1-top)*z)


def screen_point(x, y, center, zoom, width, height):
    return width/2+(x-center[0])*zoom, height/2+(y-center[1])*zoom


@lru_cache(maxsize=32)
def pin(category):
    icon, color = CATEGORIES.get(category, FALLBACK)
    disk = Image.new("RGBA", (42, 42))
    draw = ImageDraw.Draw(disk)
    draw.ellipse((1, 1, 40, 40), fill=color, outline="#F5F4EB", width=3)
    path = ICONS / f"{icon}.png"
    try:
        with Image.open(path) as source:
            glyph = source.convert("RGBA")
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        glyph = None
    if glyph is not None and (bounds := glyph.getbbox()):
        glyph = glyph.crop(bounds)
        glyph.thumbnail((22, 22), Image.Resampling.LANCZOS)  # 保持比例，避免蛋形等图标被拉满整个圆
        gw, gh = glyph.size
        left, top = 21 - gw // 2, 21 - gh // 2
        disk.paste("#FFFFFF", (left, top, left + gw, top + gh), glyph.getchannel("A"))
    elif icon == "boss":
        draw.polygon([(21, 7), (34, 21), (21, 35), (8, 21)], fill="#FFFFFF")
        draw.ellipse((18, 17, 24, 25), fill=color)
    elif icon == "teleport-star":
        draw.polygon(
            [(21, 7), (25, 17), (35, 21), (25, 25), (21, 35), (17, 25), (7, 21), (17, 17)],
            fill="#FFFFFF",
        )
        draw.polygon([(21, 16), (25, 21), (21, 26), (17, 21)], fill=color)
    else:
        draw.line((13, 21, 29, 21), fill="white", width=3)
        draw.line((21, 13, 21, 29), fill="white", width=3)
    return disk.resize((21, 21), Image.Resampling.LANCZOS)


def special_kibo_icon_path():
    """定位特殊奇波透明主体图标 assets/special_kibo.png。"""
    for base in (RESOURCES, ROOT):
        cand = base / "assets" / "special_kibo.png"
        if cand.is_file():
            return cand
    return None


@lru_cache(maxsize=16)
def special_kibo_pin(size=SPECIAL_KIBO_BASE_SIZE):
    """渲染与传送点同等突出大小的特殊奇波抠图大标点（含柔和投影增强浅色底图对比度）。"""
    out_px = max(16, int(round(size)))
    work = max(64, out_px * 2)
    pad = max(2, round(work * 0.06))
    inner = work - 2 * pad
    path = special_kibo_icon_path()
    source = None
    if path is not None:
        try:
            with Image.open(path) as raw:
                source = raw.convert("RGBA")
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            source = None
    if source is not None:
        fg = source.resize((inner, inner), Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (work, work), (0, 0, 0, 0))
        shadow_alpha = fg.getchannel("A").point(lambda a: int(a * 0.45))
        shadow = Image.new("RGBA", (work, work), (0, 0, 0, 0))
        shadow.paste((15, 20, 30, 255), (pad, pad + max(1, work // 32)), shadow_alpha)
        shadow = shadow.filter(ImageFilter.GaussianBlur(max(1.2, work * 0.028)))
        canvas.alpha_composite(shadow)
        canvas.alpha_composite(fg, (pad, pad))
        return canvas.resize((out_px, out_px), Image.Resampling.LANCZOS)
    # 资源缺失时的醒目兜底标点
    fallback = Image.new("RGBA", (work, work), (0, 0, 0, 0))
    draw = ImageDraw.Draw(fallback)
    c = work / 2.0
    r_out = work * 0.42
    r_in = work * 0.18
    pts = []
    for i in range(8):
        ang = -math.pi / 2 + i * math.pi / 4
        rad = r_out if i % 2 == 0 else r_in
        pts.append((c + rad * math.cos(ang), c + rad * math.sin(ang)))
    draw.polygon(pts, fill="#A58BFF", outline="#FFFFFF", width=max(2, round(work * 0.04)))
    return fallback.resize((out_px, out_px), Image.Resampling.LANCZOS)


def scale_length(zoom):
    target = 100/zoom
    power = 10**math.floor(math.log10(target))
    if power > target:  # 浮点误差：如 1000.0000000000001 的 log10 恰好进位
        power /= 10
    return int(max((value for value in (1, 2, 5) if value*power <= target), default=1)*power)


def scale_metrics(region, zoom):
    """计算当前区域与缩放倍率对应的比例尺标签与像素长度。"""
    ratio = METERS_PER_PIXEL.get(region, 1)
    length = scale_length(zoom / ratio)
    line = round(length * zoom / ratio)
    label = f"{length} " + ("米" if region in METERS_PER_PIXEL else "地图像素")
    return label, line


@lru_cache(maxsize=1)
def _player_base():
    """玩家箭头底图（朝北），4 倍超采样后缩小，带柔和阴影与光圈。"""
    k, size = 4, 64
    big = size * k
    image = Image.new("RGBA", (big, big))
    halo = Image.new("RGBA", (big, big))
    ImageDraw.Draw(halo).ellipse((big*.16, big*.16, big*.84, big*.84), fill=(235, 197, 122, 70))
    image.alpha_composite(halo.filter(ImageFilter.GaussianBlur(6*k)))
    c = big / 2
    arrow = [(c, c-17*k), (c+11*k, c+12*k), (c, c+6*k), (c-11*k, c+12*k)]
    shadow = Image.new("RGBA", (big, big))
    ImageDraw.Draw(shadow).polygon([(x+1.5*k, y+2.5*k) for x, y in arrow], fill=(0, 0, 0, 150))
    image.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(2*k)))
    draw = ImageDraw.Draw(image)
    draw.polygon(arrow, fill="#F2C46D", outline="#FFF6E0", width=int(2.2*k))
    draw.polygon([(c, c-17*k+5*k), (c, c+6*k-2*k), (c-11*k+5*k, c+12*k-5*k)], fill="#D9A447")
    return image.resize((size, size), Image.Resampling.LANCZOS)


@lru_cache(maxsize=72)
def player_marker(heading_step):
    """heading_step = 朝向/5° 取整；None 表示没有朝向，画圆点。"""
    if heading_step is None:
        k, size = 4, 64
        big = size * k
        image = Image.new("RGBA", (big, big))
        halo = Image.new("RGBA", (big, big))
        ImageDraw.Draw(halo).ellipse((big*.2, big*.2, big*.8, big*.8), fill=(235, 197, 122, 80))
        image.alpha_composite(halo.filter(ImageFilter.GaussianBlur(5*k)))
        c = big / 2
        ImageDraw.Draw(image).ellipse((c-8*k, c-8*k, c+8*k, c+8*k), fill="#F2C46D",
                                      outline="#FFF6E0", width=int(2.5*k))
        return image.resize((size, size), Image.Resampling.LANCZOS)
    return _player_base().rotate(-heading_step*5, resample=Image.Resampling.BICUBIC)


@lru_cache(maxsize=16)
def last_located_marker(size=48):
    """定位丢失后保留在地图上的最后一次定位黄点（高对比描边与柔和暖黄光晕，全图缩放也醒目）。"""
    out_px = max(24, int(round(size)))
    k = 4
    big = out_px * k
    c = big / 2.0
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))

    halo = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    halo_r = big * 0.34
    ImageDraw.Draw(halo).ellipse((c - halo_r, c - halo_r, c + halo_r, c + halo_r), fill=(250, 204, 21, 78))
    image.alpha_composite(halo.filter(ImageFilter.GaussianBlur(big * 0.075)))

    shadow = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    sh_r = big * 0.175
    sh_dy = big * 0.025
    ImageDraw.Draw(shadow).ellipse((c - sh_r, c - sh_r + sh_dy, c + sh_r, c + sh_r + sh_dy),
                                   fill=(15, 20, 30, 155))
    image.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(big * 0.032)))

    draw = ImageDraw.Draw(image)
    outer_r = big * 0.175
    draw.ellipse((c - outer_r, c - outer_r, c + outer_r, c + outer_r), fill="#3B2B08")
    core_r = big * 0.155
    outline_w = max(2, round(big * 0.036))
    draw.ellipse((c - core_r, c - core_r, c + core_r, c + core_r),
                 fill="#FACC15", outline="#FFFBEB", width=outline_w)
    return image.resize((out_px, out_px), Image.Resampling.LANCZOS)


@lru_cache(maxsize=16)
def location_pin_icon(size=20, color="#E8ECF3"):
    """绘制顶栏「回到当前位置」单色简图定位图标。"""
    k = 8
    h = max(12, int(size)) * k
    w = round(h * 0.78)
    image = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    cx = w / 2.0
    stroke = max(1.4, size * 0.085) * k
    pad = max(1.2, size * 0.06) * k + stroke * 0.5
    r = w / 2.0 - pad
    cy = pad + r
    tip_y = h - pad
    dy = tip_y - cy

    sin_a = min(0.98, r / dy)
    a_start = math.asin(sin_a)
    total = math.pi + 2 * a_start
    pts = [(cx, tip_y)]
    for i in range(73):
        ang = a_start - total * (i / 72)
        pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    pts.append(pts[0])

    draw = ImageDraw.Draw(image)
    draw.line(pts, fill=color, width=round(stroke), joint="curve")
    tip_r = stroke * 0.45
    draw.ellipse((cx - tip_r, tip_y - tip_r, cx + tip_r, tip_y + tip_r), fill=color)
    hr = r * 0.42
    draw.ellipse((cx - hr, cy - hr, cx + hr, cy + hr), outline=color, width=round(stroke))
    return image.resize((round(size * 0.78), int(size)), Image.Resampling.LANCZOS)


@lru_cache(maxsize=64)
def phone_icon(size=18, color="#F2F2F2"):
    """重新绘制 Win11 Fluent 极简智能手机图标（均衡比例、利落圆角与听筒/底条）。"""
    s = max(12, int(size))
    k = 8
    h = s * k
    w = max(8, round(s * 0.66)) * k
    image = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    stroke = max(2, round(max(1.3, s * 0.088) * k))
    pad_x = stroke * 0.75
    pad_y = stroke * 0.65
    rad = round(w * 0.22)
    # 圆润机身外框
    draw.rounded_rectangle((pad_x, pad_y, w - pad_x, h - pad_y), radius=rad,
                           outline=color, width=stroke)
    cx = w / 2.0
    # 顶部细听筒/灵动条
    top_y = pad_y + h * 0.145
    ear_hw = w * 0.13
    ear_w = max(2, round(stroke * 0.8))
    _draw_round_segment(draw, (cx - ear_hw, top_y), (cx + ear_hw, top_y), ear_w, color)
    # 底部手势横条
    bot_y = h - pad_y - h * 0.13
    bar_hw = w * 0.17
    _draw_round_segment(draw, (cx - bar_hw, bot_y), (cx + bar_hw, bot_y), ear_w, color)
    return image.resize((max(8, round(s * 0.66)), s), Image.Resampling.LANCZOS)


@lru_cache(maxsize=16)
def camera_icon(size=15, color="#E8ECF3"):
    """绘制扫图页「查看截图」单色极简相机图标（避免 Windows Tk 渲染 emoji 触发字体回退卡顿）。"""
    k = 6
    h = max(12, int(size)) * k
    w = round(h * 1.25)
    image = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    stroke = max(1.3, size * 0.10) * k
    sw = max(2, round(stroke))
    pad = stroke * 0.8
    body_top = pad + h * 0.18
    body_bot = h - pad
    draw.rounded_rectangle((pad, body_top, w - pad, body_bot), radius=round(h * 0.16),
                           outline=color, width=sw)
    # 顶部取景器凸起
    bump = [
        (w * 0.30, body_top),
        (w * 0.38, pad + h * 0.04),
        (w * 0.62, pad + h * 0.04),
        (w * 0.70, body_top),
    ]
    draw.line(bump, fill=color, width=sw, joint="curve")
    # 镜头圆环
    cx = w / 2.0
    cy = (body_top + body_bot) / 2.0
    r = (body_bot - body_top) * 0.27
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=color, width=sw)
    return image.resize((round(size * 1.25), int(size)), Image.Resampling.LANCZOS)


def _draw_round_segment(draw, p1, p2, width, color):
    draw.line((p1, p2), fill=color, width=width)
    r = width / 2.0
    for x, y in (p1, p2):
        draw.ellipse((x - r, y - r, x + r, y + r), fill=color)


@lru_cache(maxsize=64)
def hud_minus_icon(size=14, color="#F3F3F3"):
    """Fluent 线性缩小减号图标。"""
    s = max(10, int(size))
    k = 8
    n = s * k
    image = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    w = max(2, round(max(1.4, s * 0.115) * k))
    pad = n * 0.20
    mid = n / 2.0
    _draw_round_segment(draw, (pad, mid), (n - pad, mid), w, color)
    return image.resize((s, s), Image.Resampling.LANCZOS)


@lru_cache(maxsize=64)
def hud_plus_icon(size=14, color="#F3F3F3"):
    """Fluent 线性放大加号图标。"""
    s = max(10, int(size))
    k = 8
    n = s * k
    image = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    w = max(2, round(max(1.4, s * 0.115) * k))
    pad = n * 0.20
    mid = n / 2.0
    _draw_round_segment(draw, (pad, mid), (n - pad, mid), w, color)
    _draw_round_segment(draw, (mid, pad), (mid, n - pad), w, color)
    return image.resize((s, s), Image.Resampling.LANCZOS)


@lru_cache(maxsize=64)
def hud_move_icon(size=14, color="#F3F3F3"):
    """重绘高分屏四向移动十字箭头图标（替代字体回退的 ✥）。"""
    s = max(10, int(size))
    k = 8
    n = s * k
    image = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    mid = n / 2.0
    w = max(2, round(max(1.3, s * 0.105) * k))
    tip = n * 0.08
    head_len = n * 0.21
    head_half = n * 0.155
    shaft_start = tip + head_len * 0.65
    # 中心正交十字主干
    draw.line(((shaft_start, mid), (n - shaft_start, mid)), fill=color, width=w)
    draw.line(((mid, shaft_start), (mid, n - shaft_start)), fill=color, width=w)
    # 上/下/左/右四个锐利对称实心箭头
    draw.polygon([(mid, tip), (mid - head_half, tip + head_len), (mid + head_half, tip + head_len)], fill=color)
    draw.polygon([(mid, n - tip), (mid - head_half, n - tip - head_len), (mid + head_half, n - tip - head_len)], fill=color)
    draw.polygon([(tip, mid), (tip + head_len, mid - head_half), (tip + head_len, mid + head_half)], fill=color)
    draw.polygon([(n - tip, mid), (n - tip - head_len, mid - head_half), (n - tip - head_len, mid + head_half)], fill=color)
    return image.resize((s, s), Image.Resampling.LANCZOS)


@lru_cache(maxsize=64)
def hud_check_icon(size=14, color="#F3F3F3"):
    """Fluent 线性勾选图标（小窗编辑态锁定确认）。"""
    s = max(10, int(size))
    k = 8
    n = s * k
    image = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    w = max(2, round(max(1.5, s * 0.125) * k))
    p1 = (n * 0.17, n * 0.53)
    p2 = (n * 0.41, n * 0.76)
    p3 = (n * 0.84, n * 0.26)
    _draw_round_segment(draw, p1, p2, w, color)
    _draw_round_segment(draw, p2, p3, w, color)
    return image.resize((s, s), Image.Resampling.LANCZOS)


@lru_cache(maxsize=64)
def hud_expand_icon(size=14, color="#F3F3F3"):
    """Fluent 斜向展开双箭头图标（替代 ⤢）。"""
    s = max(10, int(size))
    k = 8
    n = s * k
    image = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    w = max(2, round(max(1.3, s * 0.105) * k))
    pad = n * 0.15
    arm = n * 0.30
    tr = (n - pad, pad)
    bl = (pad, n - pad)
    # 斜向对角主杆
    _draw_round_segment(draw, bl, tr, w, color)
    # 右上拐角折线箭头
    _draw_round_segment(draw, (tr[0] - arm, tr[1]), tr, w, color)
    _draw_round_segment(draw, tr, (tr[0], tr[1] + arm), w, color)
    # 左下拐角折线箭头
    _draw_round_segment(draw, (bl[0] + arm, bl[1]), bl, w, color)
    _draw_round_segment(draw, bl, (bl[0], bl[1] - arm), w, color)
    return image.resize((s, s), Image.Resampling.LANCZOS)


@lru_cache(maxsize=64)
def compact_window_icon(size=16, color="#F3F3F3"):
    """Fluent 画中画/收起为悬浮小窗图标（替代 ↗）。"""
    s = max(12, int(size))
    k = 8
    n = s * k
    image = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    w = max(2, round(max(1.3, s * 0.095) * k))
    pad = n * 0.12
    draw.rounded_rectangle((pad, pad * 1.25, n - pad, n - pad * 1.25),
                           radius=round(n * 0.14), outline=color, width=w)
    # 右上角悬浮小窗实心方块
    draw.rounded_rectangle((n * 0.52, pad * 1.25 + w * 1.5, n - pad - w * 1.5, n * 0.52),
                           radius=round(n * 0.07), fill=color)
    # 左下指向右上的小箭头
    p1 = (n * 0.27, n * 0.72)
    p2 = (n * 0.46, n * 0.53)
    _draw_round_segment(draw, p1, p2, max(2, round(w * 0.85)), color)
    _draw_round_segment(draw, (p2[0] - n * 0.12, p2[1]), p2, max(2, round(w * 0.85)), color)
    _draw_round_segment(draw, p2, (p2[0], p2[1] + n * 0.12), max(2, round(w * 0.85)), color)
    return image.resize((s, s), Image.Resampling.LANCZOS)


@lru_cache(maxsize=64)
def menu_icon(size=16, color="#F2F2F2"):
    """Fluent 三横线菜单图标（侧栏展开/收起按钮）。"""
    s = max(12, int(size))
    k = 8
    n = s * k
    image = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    w = max(2, round(max(1.35, s * 0.095) * k))
    pad = n * 0.15
    for frac in (0.27, 0.50, 0.73):
        y = n * frac
        _draw_round_segment(draw, (pad, y), (n - pad, y), w, color)
    return image.resize((s, s), Image.Resampling.LANCZOS)


@lru_cache(maxsize=64)
def theme_icon(size=16, color="#F3F3F3", dark=True):
    """Fluent 深浅主题线性图标（深色时画太阳，浅色时画弯月）。"""
    s = max(12, int(size))
    k = 8
    n = s * k
    image = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    w = max(2, round(max(1.3, s * 0.095) * k))
    mid = n / 2.0
    if dark:
        r = n * 0.19
        draw.ellipse((mid - r, mid - r, mid + r, mid + r), outline=color, width=w)
        r_in, r_out = n * 0.31, n * 0.41
        for i in range(8):
            ang = i * math.pi / 4.0
            p1 = (mid + r_in * math.cos(ang), mid + r_in * math.sin(ang))
            p2 = (mid + r_out * math.cos(ang), mid + r_out * math.sin(ang))
            _draw_round_segment(draw, p1, p2, w, color)
    else:
        mask = Image.new("L", (n, n), 0)
        md = ImageDraw.Draw(mask)
        r = n * 0.36
        md.ellipse((mid - r, mid - r, mid + r, mid + r), fill=255)
        cut_x, cut_y, cut_r = mid + n * 0.17, mid - n * 0.14, n * 0.31
        md.ellipse((cut_x - cut_r, cut_y - cut_r, cut_x + cut_r, cut_y + cut_r), fill=0)
        solid = Image.new("RGBA", (n, n), color)
        image.paste(solid, (0, 0), mask)
    return image.resize((s, s), Image.Resampling.LANCZOS)


@lru_cache(maxsize=64)
def help_icon(size=16, color="#F3F3F3"):
    """Fluent 帮助圆环问号图标。"""
    s = max(12, int(size))
    k = 8
    n = s * k
    image = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    w = max(2, round(max(1.3, s * 0.092) * k))
    pad = n * 0.11
    draw.ellipse((pad, pad, n - pad, n - pad), outline=color, width=w)
    # 问号上半圆弧 + 竖颈
    arc_box = (n * 0.36, n * 0.25, n * 0.64, n * 0.51)
    draw.arc(arc_box, start=200, end=30, fill=color, width=w)
    _draw_round_segment(draw, (n * 0.62, n * 0.44), (n * 0.50, n * 0.55), w, color)
    _draw_round_segment(draw, (n * 0.50, n * 0.55), (n * 0.50, n * 0.61), w, color)
    dr = w * 0.65
    draw.ellipse((n * 0.50 - dr, n * 0.72 - dr, n * 0.50 + dr, n * 0.72 + dr), fill=color)
    return image.resize((s, s), Image.Resampling.LANCZOS)


@lru_cache(maxsize=64)
def sweep_icon(size=16, color="#F3F3F3"):
    """Fluent 扫图雷达同心环图标（替代 ◎）。"""
    s = max(12, int(size))
    k = 8
    n = s * k
    image = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    w = max(2, round(max(1.3, s * 0.092) * k))
    mid = n / 2.0
    r1 = n * 0.38
    draw.ellipse((mid - r1, mid - r1, mid + r1, mid + r1), outline=color, width=w)
    r2 = n * 0.21
    draw.arc((mid - r2, mid - r2, mid + r2, mid + r2), start=220, end=50, fill=color, width=w)
    dr = n * 0.075
    draw.ellipse((mid - dr, mid - dr, mid + dr, mid + dr), fill=color)
    return image.resize((s, s), Image.Resampling.LANCZOS)


@lru_cache(maxsize=64)
def follow_icon(size=16, color="#F3F3F3", active=True):
    """Fluent 居中跟随靶心图标（替代 ◉ / ○）。"""
    s = max(12, int(size))
    k = 8
    n = s * k
    image = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    w = max(2, round(max(1.3, s * 0.092) * k))
    mid = n / 2.0
    r = n * 0.26
    draw.ellipse((mid - r, mid - r, mid + r, mid + r), outline=color, width=w)
    t_in, t_out = n * 0.31, n * 0.43
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        _draw_round_segment(draw, (mid + dx * t_in, mid + dy * t_in),
                            (mid + dx * t_out, mid + dy * t_out), w, color)
    if active:
        dr = n * 0.11
        draw.ellipse((mid - dr, mid - dr, mid + dr, mid + dr), fill=color)
    return image.resize((s, s), Image.Resampling.LANCZOS)


@lru_cache(maxsize=64)
def search_icon(size=14, color="#A6A6A6"):
    """Fluent 放大镜搜索线性图标。"""
    s = max(10, int(size))
    k = 8
    n = s * k
    image = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    w = max(2, round(max(1.3, s * 0.10) * k))
    cx, cy, r = n * 0.43, n * 0.43, n * 0.27
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=color, width=w)
    d = r * 0.72
    _draw_round_segment(draw, (cx + d, cy + d), (n * 0.85, n * 0.85), w, color)
    return image.resize((s, s), Image.Resampling.LANCZOS)
