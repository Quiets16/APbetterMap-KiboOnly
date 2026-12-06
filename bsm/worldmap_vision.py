"""游戏内 M 冒险地图与世界地图视觉识别引擎（基于实机截图标定，零内存读写）。"""
from dataclasses import dataclass
import math
import re
from weakref import WeakKeyDictionary

from .kibo_catch import OcrBox, default_ocr_boxes

REGION_KEYWORDS = {
    "xysg": ("新芽山谷", "新芽", "新山谷", "芽山谷", "山谷"),
    "fls": ("弗利斯城邦", "弗利斯", "利斯城邦", "城邦"),
    "xll": ("夏露露村", "夏露露", "露露村"),
}
REGION_DISPLAY = {
    "xysg": "新芽山谷",
    "fls": "弗利斯城邦",
    "xll": "夏露露村",
}
BLOCKED_TELEPORT_KEYWORDS = ("未解锁", "尚未解锁", "无法传送", "不可传送", "战斗中", "当前无法")
CONFIRM_BUTTON_KEYWORDS = ("传送",)
TRACK_BUTTON_KEYWORDS = ("追踪",)
CANCEL_TRACK_KEYWORDS = ("取消追踪",)
_NON_CJK_RE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]+")
_PYRAMID_CACHE = WeakKeyDictionary()


@dataclass(frozen=True)
class WorldMapProfile:
    """经实机截图（16:9 / 16:10，含 2560x1600 高分屏）标定的相对 ROI 与匹配门限。"""
    tl_roi: tuple = (0.00, 0.00, 0.18, 0.095)
    tc_roi: tuple = (0.36, 0.00, 0.64, 0.095)
    br_roi: tuple = (0.85, 0.88, 1.00, 1.00)
    panel_header_roi: tuple = (0.74, 0.01, 0.99, 0.14)
    panel_body_roi: tuple = (0.74, 0.13, 0.99, 0.88)
    panel_button_roi: tuple = (0.75, 0.87, 0.99, 0.98)
    worldmap_roi: tuple = (0.20, 0.25, 0.80, 0.80)
    worldmap_btn_fallback: tuple = (0.938, 0.960)
    crop_center: tuple = (0.44, 0.48)
    crop_size: tuple = (0.42, 0.50)
    safe_rect: tuple = (0.14, 0.12, 0.72, 0.86)
    clickable_rect: tuple = (0.06, 0.08, 0.90, 0.89)
    clickable_scale_norm_min: float = 0.00038
    overview_scale_norm_max: float = 0.00028
    scale_norm_min: float = 0.00015
    scale_norm_max: float = 0.00125
    scale_steps: int = 24
    min_match_score: float = 0.50
    min_coverage_ratio: float = 0.72


DEFAULT_PROFILE = WorldMapProfile()


@dataclass(frozen=True)
class MapScreenState:
    """单帧地图界面状态识别结果。"""
    kind: str  # "adventure_map" | "world_map" | "other"
    region: str | None = None
    worldmap_btn: tuple | None = None
    raw_tl: str = ""
    raw_tc: str = ""


@dataclass(frozen=True)
class WorldMapPose:
    """游戏内冒险地图视口到 8192x8192 本地底图坐标的仿射映射。"""
    region: str
    center_x: float
    center_y: float
    px_per_map: float
    scale_norm: float
    score: float
    second_score: float = 0.0

    def map_to_client(self, mx, my, width, height):
        sx = width * 0.5 + (float(mx) - self.center_x) * self.px_per_map
        sy = height * 0.5 + (float(my) - self.center_y) * self.px_per_map
        return sx, sy

    def client_to_map(self, sx, sy, width, height):
        mx = self.center_x + (float(sx) - width * 0.5) / self.px_per_map
        my = self.center_y + (float(sy) - height * 0.5) / self.px_per_map
        return mx, my


@dataclass(frozen=True)
class TeleportPanelState:
    """点击传送/首领节点后右侧详情栏 / 重叠弹窗识别结果。"""
    status: str  # "ready" | "already_tracked" | "disambiguate" | "blocked" | "wrong_node" | "none"
    confirm_xy: tuple | None = None
    choice_xy: tuple | None = None
    header_text: str = ""
    button_text: str = ""
    reason: str = ""


def _call_ocr_boxes(ocr_boxes_fn, img, *, scale=None):
    fn = default_ocr_boxes if ocr_boxes_fn is None else ocr_boxes_fn
    try:
        return fn(img, scale=scale)
    except TypeError:
        return fn(img)


def _crop_rel(frame_bgr, rel_rect):
    h, w = frame_bgr.shape[:2]
    x1 = max(0, min(w, int(round(w * rel_rect[0]))))
    y1 = max(0, min(h, int(round(h * rel_rect[1]))))
    x2 = max(x1, min(w, int(round(w * rel_rect[2]))))
    y2 = max(y1, min(h, int(round(h * rel_rect[3]))))
    return frame_bgr[y1:y2, x1:x2], x1, y1


def _offset_boxes(boxes, ox, oy):
    return [
        OcrBox(
            b.text, b.x + ox, b.y + oy, b.w, b.h,
            words=tuple(OcrBox(wd.text, wd.x + ox, wd.y + oy, wd.w, wd.h) for wd in b.words),
        )
        for b in boxes
    ]


def _adaptive_roi_scale(crop_h, target_h=180.0, max_scale=3.0):
    """按 ROI 实际像素高度自适应缩放：低分屏放大至 ~180px，2.5K/4K 高分屏保持原生清晰度不超限。"""
    if crop_h <= 0:
        return 1.0
    return max(1.0, min(float(max_scale), float(target_h) / float(crop_h)))


def _ocr_roi_boxes(frame_bgr, rel_rect, ocr_boxes_fn=None, *, scale=None, target_h=180.0, max_scale=3.0):
    crop, ox, oy = _crop_rel(frame_bgr, rel_rect)
    if crop.size == 0 or min(crop.shape[:2]) < 4:
        return []
    eff_scale = _adaptive_roi_scale(crop.shape[0], target_h=target_h, max_scale=max_scale) if scale is None else scale
    return _offset_boxes(_call_ocr_boxes(ocr_boxes_fn, crop, scale=eff_scale), ox, oy)


def _ocr_bright_header_fallback(frame_bgr, rel_rect, ocr_boxes_fn=None):
    """顶部白字叠在亮色背景上导致原图 OCR 漏检时，反色对比度增强复检一次。"""
    crop, ox, oy = _crop_rel(frame_bgr, rel_rect)
    if crop.size == 0 or min(crop.shape[:2]) < 8:
        return []
    import cv2
    import numpy as np
    b, g, r = cv2.split(crop)
    mn = cv2.min(cv2.min(b, g), r).astype(np.float32)
    stretched = np.clip((mn - 135.0) * (255.0 / 110.0), 0.0, 255.0).astype(np.uint8)
    inv = cv2.cvtColor(255 - stretched, cv2.COLOR_GRAY2BGR)
    inv = cv2.copyMakeBorder(inv, 12, 12, 16, 16, cv2.BORDER_CONSTANT, value=(255, 255, 255))
    eff_scale = _adaptive_roi_scale(inv.shape[0], target_h=180.0, max_scale=3.0)
    boxes = _call_ocr_boxes(ocr_boxes_fn, inv, scale=eff_scale)
    return _offset_boxes(boxes, ox - 16, oy - 12)


def _clean_text(text):
    return _NON_CJK_RE.sub("", str(text or "")).casefold()


def parse_region_name(text):
    """从 OCR 文本中容错识别所属区域代号（xysg / fls / xll）。"""
    cleaned = _clean_text(text)
    if not cleaned:
        return None
    for reg, keywords in REGION_KEYWORDS.items():
        for kw in keywords:
            if kw in cleaned:
                return reg
    # 兜底：部分小分辨率下「新芽山谷」可能漏字为「新山」或「芽谷」，做 2 字重叠校验
    for reg, display in REGION_DISPLAY.items():
        chars = set(display)
        if len(chars & set(cleaned)) >= min(2, len(chars)) and len(cleaned) <= len(display) + 4:
            return reg
    return None


def core_node_name(point_name):
    """提取传送点核心地名（如「风障山坞·简易节点」->「风障山坞」）。"""
    raw = str(point_name or "").strip()
    for sep in ("·", "・", ".", "-", "—", " "):
        if sep in raw:
            head = raw.split(sep, 1)[0].strip()
            if len(head) >= 2:
                return head
    return raw


def matches_node_name(ocr_text, target_name):
    """校验右侧详情栏或重叠弹窗文本是否与目标传送点名称一致。"""
    cleaned = _clean_text(ocr_text)
    target_clean = _clean_text(target_name)
    core = _clean_text(core_node_name(target_name))
    if not cleaned or not core:
        return False
    if core in cleaned or (target_clean and target_clean in cleaned):
        return True
    overlap = len(set(core) & set(cleaned))
    if len(core) >= 2 and overlap >= max(2, math.ceil(len(set(core)) * 0.6)):
        return True
    return False


def is_client_minimap_visible(frame_bgr, minimap_roi_rel=None):
    """复用主定位器的圆环脊线判定当前游戏画面左上角小地图是否可见（用于确认处于可操作大世界）。"""
    if frame_bgr is None or getattr(frame_bgr, "size", 0) == 0:
        return False
    h, w = frame_bgr.shape[:2]
    if h < 120 or w < 200:
        return False
    from .calibrate import crop_roi, prior_circle, roi_bounds
    from .locator import minimap_visible
    if minimap_roi_rel is not None and len(minimap_roi_rel) == 4:
        rx, ry, rw, rh = (int(round(v)) for v in minimap_roi_rel)
        if rx >= 0 and ry >= 0 and rx + rw <= w and ry + rh <= h and rw >= 20 and rh >= 20:
            if minimap_visible(frame_bgr[ry:ry + rh, rx:rx + rw]):
                return True
    bounds = roi_bounds(*prior_circle(w, h))
    crop = crop_roi(frame_bgr, bounds)
    return bool(minimap_visible(crop))


def detect_map_screen_state(frame_bgr, ocr_boxes_fn=None, *, maps=None, profile=DEFAULT_PROFILE):
    """加固顶部文字验证：联合左上角标题（冒险地图 / 世界地图）与顶部中央区域名确认当前处于哪种地图。"""
    if frame_bgr is None or getattr(frame_bgr, "size", 0) == 0:
        return MapScreenState("other")
    tl_boxes = _ocr_roi_boxes(frame_bgr, profile.tl_roi, ocr_boxes_fn)
    if not tl_boxes:
        tl_boxes = _ocr_bright_header_fallback(frame_bgr, profile.tl_roi, ocr_boxes_fn)
    raw_tl = " ".join(b.text for b in tl_boxes)
    tl_clean = _clean_text(raw_tl)

    tc_boxes = _ocr_roi_boxes(frame_bgr, profile.tc_roi, ocr_boxes_fn)
    if not tc_boxes:
        tc_boxes = _ocr_bright_header_fallback(frame_bgr, profile.tc_roi, ocr_boxes_fn)
    raw_tc = " ".join(b.text for b in tc_boxes)
    tc_region = parse_region_name(raw_tc)

    # 1) 顶部左侧明确识别为「世界地图」（且顶部中央无冒险地图分区域标题）
    if "世界" in tl_clean and tc_region is None:
        return MapScreenState("world_map", raw_tl=raw_tl, raw_tc=raw_tc)

    # 2) 顶部左侧识别为「冒险地图」，或顶部中央已明确读出区域名（新芽山谷 / 弗利斯城邦 / 夏露露村）
    is_adv_tl = ("冒险" in tl_clean) or ("地图" in tl_clean and "世界" not in tl_clean)
    if is_adv_tl or tc_region is not None:
        br_boxes = _ocr_roi_boxes(frame_bgr, profile.br_roi, ocr_boxes_fn)
        wm_btn = None
        has_confirm = False
        for box in br_boxes:
            c = _clean_text(box.text)
            if "世界" in c or "地图" in c:
                wm_btn = (box.cx, box.cy)
            elif any(kw in c for kw in CONFIRM_BUTTON_KEYWORDS):
                has_confirm = True
        if is_adv_tl or wm_btn is not None or has_confirm:
            return MapScreenState("adventure_map", region=tc_region, worldmap_btn=wm_btn,
                                  raw_tl=raw_tl, raw_tc=raw_tc)
        # 仅顶部中央读出区域名但左上/右下均未命中时，用底图匹配做二次加固验证，避免误把普通画面认成地图
        if maps and not is_dark_frame(frame_bgr, threshold=36.0):
            pose = match_worldmap_viewport(frame_bgr, maps, region_hint=tc_region, profile=profile)
            if pose is not None and pose.score >= 0.72:
                return MapScreenState("adventure_map", region=tc_region or pose.region, worldmap_btn=wm_btn,
                                      raw_tl=raw_tl, raw_tc=raw_tc)

    return MapScreenState("other", raw_tl=raw_tl, raw_tc=raw_tc)


def is_dark_frame(frame_bgr, threshold=24.0):
    """检测是否处于按 M 后的黑屏过渡帧。"""
    if frame_bgr is None or getattr(frame_bgr, "size", 0) == 0:
        return True
    h, w = frame_bgr.shape[:2]
    crop = frame_bgr[int(h * 0.25):int(h * 0.75), int(w * 0.25):int(w * 0.75)]
    if crop.size == 0:
        return True
    return float(crop.mean()) < float(threshold)


def frame_settled(prev_bgr, curr_bgr, *, max_diff=2.6):
    """判断两帧中央区域是否已经完成黑屏淡入/缩放/平移过渡。"""
    if prev_bgr is None or curr_bgr is None:
        return False
    if prev_bgr.shape != curr_bgr.shape or is_dark_frame(curr_bgr):
        return False
    import cv2
    import numpy as np
    h, w = curr_bgr.shape[:2]
    y1, y2 = int(h * 0.15), int(h * 0.85)
    x1, x2 = int(w * 0.15), int(w * 0.72)
    a = cv2.resize(cv2.cvtColor(prev_bgr[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY), (160, 90),
                   interpolation=cv2.INTER_AREA).astype(np.float32)
    b = cv2.resize(cv2.cvtColor(curr_bgr[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY), (160, 90),
                   interpolation=cv2.INTER_AREA).astype(np.float32)
    return float(np.mean(np.abs(a - b))) <= float(max_diff)


def _region_pyramid(data):
    cached = _PYRAMID_CACHE.get(data)
    if cached is not None:
        return cached
    import cv2
    import numpy as np
    bgr8, cov8, ox8, oy8 = data.levels[8]
    g8 = cv2.cvtColor(bgr8, cv2.COLOR_BGR2GRAY)
    cov8_bin = (cov8 > 0).astype(np.uint8)
    int8 = cv2.integral(cov8_bin)
    h32, w32 = max(16, g8.shape[0] // 4), max(16, g8.shape[1] // 4)
    g32 = cv2.resize(g8, (w32, h32), interpolation=cv2.INTER_AREA)
    cov32_bin = (cv2.resize(cov8_bin, (w32, h32), interpolation=cv2.INTER_AREA) > 0).astype(np.uint8)
    int32 = cv2.integral(cov32_bin)
    entry = (g32, int32, g8, int8, int(ox8), int(oy8))
    try:
        _PYRAMID_CACHE[data] = entry
    except TypeError:
        pass
    return entry


def _best_covered_peak(res, integral, tw, th, min_coverage_ratio):
    import cv2
    import numpy as np
    rh, rw = res.shape[:2]
    if rh <= 0 or rw <= 0:
        return None
    area = (
        integral[th:th + rh, tw:tw + rw]
        - integral[:rh, tw:tw + rw]
        - integral[th:th + rh, :rw]
        + integral[:rh, :rw]
    )
    valid = area >= (tw * th * float(min_coverage_ratio))
    if not np.any(valid):
        return None
    masked = np.where(valid, res, -2.0)
    _, score, _, loc = cv2.minMaxLoc(masked)
    if not math.isfinite(score) or score <= -1.5:
        return None
    lx, ly = int(loc[0]), int(loc[1])
    # 局部抛物线亚像素微调（仅在峰值严格位于内部且邻域有效时启用）
    fx, fy = float(lx), float(ly)
    if 0 < lx < rw - 1 and valid[ly, lx - 1] and valid[ly, lx + 1]:
        lval, cval, rval = float(res[ly, lx - 1]), float(res[ly, lx]), float(res[ly, lx + 1])
        denom = lval - 2.0 * cval + rval
        if abs(denom) > 1e-6:
            delta = max(-0.5, min(0.5, 0.5 * (lval - rval) / denom))
            fx += delta
    if 0 < ly < rh - 1 and valid[ly - 1, lx] and valid[ly + 1, lx]:
        uval, cval, dval = float(res[ly - 1, lx]), float(res[ly, lx]), float(res[ly + 1, lx])
        denom = uval - 2.0 * cval + dval
        if abs(denom) > 1e-6:
            delta = max(-0.5, min(0.5, 0.5 * (uval - dval) / denom))
            fy += delta
    return float(score), fx, fy


def match_worldmap_viewport(frame_bgr, maps, *, region_hint=None, profile=DEFAULT_PROFILE):
    """用 d32 -> d8 两级 FFT 模板匹配精确计算冒险地图的当前区域、视野中心与缩放倍率。"""
    if frame_bgr is None or getattr(frame_bgr, "size", 0) == 0 or not maps:
        return None
    import cv2
    import numpy as np

    h, w = frame_bgr.shape[:2]
    if h < 120 or w < 200:
        return None
    cx0, cy0 = int(round(w * profile.crop_center[0])), int(round(h * profile.crop_center[1]))
    cw, ch = int(round(w * profile.crop_size[0])), int(round(h * profile.crop_size[1]))
    x1 = max(0, cx0 - cw // 2)
    y1 = max(0, cy0 - ch // 2)
    x2 = min(w, x1 + cw)
    y2 = min(h, y1 + ch)
    cw, ch = x2 - x1, y2 - y1
    if cw < 32 or ch < 32:
        return None
    crop_gray = cv2.cvtColor(frame_bgr[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
    if float(crop_gray.std()) < 6.0:
        return None

    scale_norms = np.geomspace(profile.scale_norm_min, profile.scale_norm_max, profile.scale_steps)
    regions = ([region_hint] if (region_hint in maps) else list(maps.keys()))

    best_per_region = {}
    for reg in regions:
        g32, int32, _g8, _int8, _ox8, _oy8 = _region_pyramid(maps[reg])
        reg_best = None
        for sn in scale_norms:
            r32 = 1.0 / (32.0 * float(h) * float(sn))
            tw, th = max(14, int(round(cw * r32))), max(14, int(round(ch * r32)))
            if tw >= g32.shape[1] - 2 or th >= g32.shape[0] - 2:
                continue
            tpl = cv2.resize(crop_gray, (tw, th), interpolation=cv2.INTER_AREA)
            res = cv2.matchTemplate(g32, tpl, cv2.TM_CCOEFF_NORMED)
            peak = _best_covered_peak(res, int32, tw, th, profile.min_coverage_ratio)
            if peak is not None and (reg_best is None or peak[0] > reg_best[0]):
                reg_best = (peak[0], r32, peak[1], peak[2], tw, th)
        if reg_best is not None:
            best_per_region[reg] = reg_best

    if not best_per_region:
        return None
    ordered = sorted(best_per_region.items(), key=lambda kv: kv[1][0], reverse=True)
    reg, (score32, r32, lx32, ly32, tw32, th32) = ordered[0]
    second_score = float(ordered[1][1][0]) if len(ordered) > 1 else 0.0

    _g32, _int32, g8, int8, ox8, oy8 = _region_pyramid(maps[reg])
    r8_base = r32 * 4.0
    best8 = None
    for mult in (0.94, 0.97, 1.0, 1.03, 1.06):
        r8 = r8_base * mult
        tw, th = max(24, int(round(cw * r8))), max(24, int(round(ch * r8)))
        ec_x = (lx32 + tw32 * 0.5) * 4.0
        ec_y = (ly32 + th32 * 0.5) * 4.0
        pad = 22
        sx1 = max(0, int(ec_x - tw * 0.5) - pad)
        sy1 = max(0, int(ec_y - th * 0.5) - pad)
        sx2 = min(g8.shape[1], int(ec_x + tw * 0.5) + pad)
        sy2 = min(g8.shape[0], int(ec_y + th * 0.5) + pad)
        if sx2 - sx1 <= tw + 2 or sy2 - sy1 <= th + 2:
            continue
        roi8 = g8[sy1:sy2, sx1:sx2]
        interp = cv2.INTER_AREA if r8 < 1.0 else cv2.INTER_LINEAR
        tpl = cv2.resize(crop_gray, (tw, th), interpolation=interp)
        res = cv2.matchTemplate(roi8, tpl, cv2.TM_CCOEFF_NORMED)
        sub_int8 = (
            int8[sy1:sy2 + 1, sx1:sx2 + 1]
            - int8[sy1:sy1 + 1, sx1:sx2 + 1]
            - int8[sy1:sy2 + 1, sx1:sx1 + 1]
            + int8[sy1, sx1]
        )
        peak = _best_covered_peak(res, sub_int8, tw, th, profile.min_coverage_ratio)
        if peak is None:
            continue
        score8, fx, fy = peak
        if best8 is None or score8 > best8[0]:
            px_per_map = (cw / float(tw)) / 8.0
            crop_cx_map = (ox8 + sx1 + fx + tw * 0.5) * 8.0
            crop_cy_map = (oy8 + sy1 + fy + th * 0.5) * 8.0
            scx_map = crop_cx_map + (w * 0.5 - (x1 + cw * 0.5)) / px_per_map
            scy_map = crop_cy_map + (h * 0.5 - (y1 + ch * 0.5)) / px_per_map
            best8 = (score8, px_per_map, scx_map, scy_map)

    if best8 is None:
        return None
    score8, px_per_map, scx_map, scy_map = best8
    if score8 < profile.min_match_score:
        return None
    return WorldMapPose(
        region=reg,
        center_x=float(scx_map),
        center_y=float(scy_map),
        px_per_map=float(px_per_map),
        scale_norm=float(px_per_map / float(h)),
        score=float(score8),
        second_score=float(second_score),
    )


def is_clickable_zoom(scale_norm, profile=DEFAULT_PROFILE):
    """判断当前大地图缩放是否已达到传送点图标显示档位（排除最小缩放隐藏状态）。"""
    return float(scale_norm) >= float(profile.clickable_scale_norm_min)


def is_in_rect(sx, sy, width, height, rel_rect):
    return (
        width * rel_rect[0] <= sx <= width * rel_rect[2]
        and height * rel_rect[1] <= sy <= height * rel_rect[3]
    )


def find_worldmap_region_button(frame_bgr, target_region, ocr_boxes_fn=None, *, profile=DEFAULT_PROFILE):
    """在「世界地图」跨区界面中用双通道 OCR（常规 + 顶帽暗底文本提取）精准定位目标区域坐标。"""
    if frame_bgr is None or getattr(frame_bgr, "size", 0) == 0 or target_region not in REGION_DISPLAY:
        return None
    # Pass 1: 常规中央区域自适应 OCR（兼容测试桩与高对比清晰画面）
    raw_boxes = _ocr_roi_boxes(frame_bgr, profile.worldmap_roi, ocr_boxes_fn, target_h=720.0, max_scale=2.0)
    for box in raw_boxes:
        if parse_region_name(box.text) == target_region:
            return box.cx, box.cy

    # Pass 2: 分辨率无关形态学顶帽（MORPH_TOPHAT）精确剥离暗底横幅上的亮色地名，再做反色拉伸 3x OCR
    import cv2
    import numpy as np
    h, w = frame_bgr.shape[:2]
    crop, ox, oy = _crop_rel(frame_bgr, profile.worldmap_roi)
    if crop.size == 0 or min(crop.shape[:2]) < 16:
        return None
    scale_h = max(0.5, float(h) / 640.0)
    k_th = max(5, int(round(9 * scale_h)) | 1)
    k_bg_w = max(11, int(round(21 * scale_h)) | 1)
    k_bg_h = max(7, int(round(11 * scale_h)) | 1)
    k_dil_w = max(11, int(round(21 * scale_h)) | 1)
    k_dil_h = max(3, int(round(5 * scale_h)) | 1)

    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    tophat = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, cv2.getStructuringElement(cv2.MORPH_RECT, (k_th, k_th)))
    local_bg = cv2.GaussianBlur(gray, (k_bg_w, k_bg_h), 0)
    glyphs = ((tophat > 55) & (local_bg < 108)).astype(np.uint8)
    lines = cv2.dilate(glyphs, np.ones((k_dil_h, k_dil_w), np.uint8))
    num, _labels, stats, _centroids = cv2.connectedComponentsWithStats(lines)
    for i in range(1, num):
        x, y, bw, bh, _area = stats[i]
        if not (0.045 * w <= bw <= 0.24 * w and 0.015 * h <= bh <= 0.085 * h and bw > bh * 1.4):
            continue
        pad = max(4, int(round(6 * scale_h)))
        px1, py1 = max(0, x - pad), max(0, y - pad)
        px2, py2 = min(crop.shape[1], x + bw + pad), min(crop.shape[0], y + bh + pad)
        pill = crop[py1:py2, px1:px2]
        gray_p = cv2.cvtColor(pill, cv2.COLOR_BGR2GRAY).astype(np.float32)
        stretched = np.clip((gray_p - 85.0) * (255.0 / 135.0), 0.0, 255.0).astype(np.uint8)
        inv = cv2.cvtColor(255 - stretched, cv2.COLOR_GRAY2BGR)
        inv = cv2.copyMakeBorder(inv, 16, 16, 20, 20, cv2.BORDER_CONSTANT, value=(255, 255, 255))
        boxes = _call_ocr_boxes(ocr_boxes_fn, inv, scale=_adaptive_roi_scale(inv.shape[0], target_h=160.0, max_scale=3.0))
        for box in boxes:
            if parse_region_name(box.text) == target_region:
                cx = ox + px1 - 20 + box.cx
                cy = oy + py1 - 16 + box.cy
                return float(cx), float(cy)
    return None


def inspect_teleport_panel(frame_bgr, target_name, click_xy=None, ocr_boxes_fn=None, *,
                           action="teleport", profile=DEFAULT_PROFILE):
    """识别点击传送点/首领后的右侧详情栏（节点校验 + 传送/追踪按钮）或重叠图标选择弹窗。"""
    if frame_bgr is None or getattr(frame_bgr, "size", 0) == 0:
        return TeleportPanelState("none")

    header_boxes = _ocr_roi_boxes(frame_bgr, profile.panel_header_roi, ocr_boxes_fn)
    button_boxes = _ocr_roi_boxes(frame_bgr, profile.panel_button_roi, ocr_boxes_fn)
    if not button_boxes:
        button_boxes = _ocr_bright_header_fallback(frame_bgr, profile.panel_button_roi, ocr_boxes_fn)
    header_text = " ".join(b.text for b in header_boxes)
    button_text = " ".join(b.text for b in button_boxes)

    confirm_box = None
    track_box = None
    cancel_track_box = None
    for box in button_boxes:
        cleaned = _clean_text(box.text)
        if any(kw in cleaned for kw in BLOCKED_TELEPORT_KEYWORDS):
            return TeleportPanelState(
                "blocked", header_text=header_text, button_text=button_text,
                reason="该目标尚未解锁或当前无法操作",
            )
        if any(kw in cleaned for kw in CANCEL_TRACK_KEYWORDS):
            cancel_track_box = box
        elif any(kw in cleaned for kw in CONFIRM_BUTTON_KEYWORDS):
            confirm_box = box
        elif any(kw in cleaned for kw in TRACK_BUTTON_KEYWORDS):
            track_box = box

    if action == "track":
        if cancel_track_box is not None:
            if header_text and not matches_node_name(header_text, target_name):
                return TeleportPanelState(
                    "wrong_node", header_text=header_text, button_text=button_text,
                    reason=f"点中目标「{header_text}」与「{target_name}」不符",
                )
            return TeleportPanelState(
                "already_tracked", confirm_xy=(cancel_track_box.cx, cancel_track_box.cy),
                header_text=header_text, button_text=button_text,
                reason=f"「{target_name}」已在追踪中",
            )
        if track_box is not None:
            if header_text and not matches_node_name(header_text, target_name):
                return TeleportPanelState(
                    "wrong_node", confirm_xy=(track_box.cx, track_box.cy),
                    header_text=header_text, button_text=button_text,
                    reason=f"点中目标「{header_text}」与「{target_name}」不符",
                )
            return TeleportPanelState(
                "ready", confirm_xy=(track_box.cx, track_box.cy),
                header_text=header_text, button_text=button_text,
            )
    else:
        if confirm_box is not None:
            if header_text and not matches_node_name(header_text, target_name):
                return TeleportPanelState(
                    "wrong_node", confirm_xy=(confirm_box.cx, confirm_box.cy),
                    header_text=header_text, button_text=button_text,
                    reason=f"点中节点「{header_text}」与目标「{target_name}」不符",
                )
            return TeleportPanelState(
                "ready", confirm_xy=(confirm_box.cx, confirm_box.cy),
                header_text=header_text, button_text=button_text,
            )
        if track_box is not None or cancel_track_box is not None:
            if header_text and not matches_node_name(header_text, target_name):
                return TeleportPanelState(
                    "wrong_node", header_text=header_text, button_text=button_text,
                    reason=f"点中目标「{header_text}」与「{target_name}」不符",
                )
            return TeleportPanelState(
                "blocked", header_text=header_text, button_text=button_text,
                reason=f"「{target_name}」尚未解锁（游戏内显示为「追踪」）",
            )

    # 若未发现底部操作按钮但右侧标题命中目标，再读右侧正文排查未解锁/战斗中提示
    if header_text and matches_node_name(header_text, target_name):
        body_boxes = _ocr_roi_boxes(frame_bgr, profile.panel_body_roi, ocr_boxes_fn, target_h=560.0, max_scale=2.0)
        combined = _clean_text(header_text + " " + button_text + " " + " ".join(b.text for b in body_boxes))
        if any(kw in combined for kw in BLOCKED_TELEPORT_KEYWORDS):
            return TeleportPanelState(
                "blocked", header_text=header_text, button_text=button_text,
                reason="该传送点尚未解锁或当前无法传送",
            )

    # 检查点击位置附近是否弹出了重叠图标多选列表
    if click_xy is not None:
        h, w = frame_bgr.shape[:2]
        cx, cy = float(click_xy[0]), float(click_xy[1])
        local_rel = (
            max(0.02, (cx - w * 0.16) / w),
            max(0.08, (cy - h * 0.18) / h),
            min(0.73, (cx + w * 0.18) / w),
            min(0.88, (cy + h * 0.18) / h),
        )
        if local_rel[2] - local_rel[0] > 0.06 and local_rel[3] - local_rel[1] > 0.06:
            local_boxes = _ocr_roi_boxes(frame_bgr, local_rel, ocr_boxes_fn, target_h=320.0, max_scale=3.0)
            for box in local_boxes:
                if matches_node_name(box.text, target_name):
                    return TeleportPanelState("disambiguate", choice_xy=(box.cx, box.cy), header_text=box.text)
            if action == "teleport":
                for box in local_boxes:
                    cleaned = _clean_text(box.text)
                    if "星脉节点" in cleaned or "简易节点" in cleaned:
                        return TeleportPanelState("disambiguate", choice_xy=(box.cx, box.cy), header_text=box.text)

    return TeleportPanelState("none", header_text=header_text, button_text=button_text)
