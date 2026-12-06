"""抓捕结算画面识别：严格结算门控 + WinRT 中文 OCR + 严约束三星彩色天赋检测 + 暂存择优状态机。"""
from dataclasses import dataclass
import logging
import re
import sys
from threading import Lock
from time import monotonic

PREFIX_PATTERN = re.compile(r"(异色|星彩)([\u4e00-\u9fff]{1,10})?")
# 强结算锚点：仅在捕捉结算底部栏出现的专属文案
STRONG_CATCH_KEYWORDS = (
    "点击空白", "空白区域", "一键放生", "查看详情",
    "选择小屋", "送入小屋", "放入小屋", "前往小屋", "放入家园",
)
# 弱结算锚点：在其他管理页也可能出现，必须与绿色战力胶囊同时命中且无黑名单冲突
WEAK_CATCH_KEYWORDS = ("放生", "小屋", "家园")
CATCH_KEYWORDS = STRONG_CATCH_KEYWORDS + WEAK_CATCH_KEYWORDS
NON_CATCH_BOT_KEYWORDS = (
    "奇波小屋", "奇波喂食", "奇波详情", "整理", "总评", "拖拽", "喂食",
    "星识", "战斗信息", "基础信息", "潜能", "资质", "属性", "技能",
    "出战", "上阵", "编队", "培养", "升级", "图鉴", "亲密", "好感",
    "加载中", "载入中", "小贴士", "正在传送",
)
NON_CATCH_HEADER_KEYWORDS = (
    "奇波小屋", "奇波喂食", "奇波详情", "奇波图鉴", "奇波背包",
    "图鉴", "背包", "队伍", "编队", "小屋", "喂食", "详情",
)


@dataclass(frozen=True)
class OcrBox:
    """WinRT OCR 识别出的单行/单词文本及其在原图中的精确像素边界框。"""
    text: str
    x: float
    y: float
    w: float
    h: float
    words: tuple = ()

    @property
    def x2(self):
        return self.x + self.w

    @property
    def y2(self):
        return self.y + self.h

    @property
    def cx(self):
        return self.x + self.w * 0.5

    @property
    def cy(self):
        return self.y + self.h * 0.5


@dataclass(frozen=True)
class CatchFrame:
    is_catch_screen: bool
    is_special: bool = False
    prefix: str = ""
    name: str = ""
    shiny: bool = False
    strong_anchor: bool = False
    frame_diff: float | None = None
    sharpness: float = 0.0
    reject_reason: str = ""


class WinOcr:
    """进程内 Windows WinRT 简体中文 OCR 封装（线程安全，失败时安全退回空字符串）。"""

    def __init__(self):
        self._lock = Lock()
        self._engine = None
        self._loop = None
        self._max_dim = 0
        self._failed = False
        self._recognize_failures = 0
        self._retry_at = 0.0
        self.notice = None

    def _ensure_engine(self):
        if self._failed and monotonic() < self._retry_at:
            return None
        if self._engine is not None:
            return self._engine
        if sys.platform != "win32":
            self.disable("当前系统不支持 Windows OCR")
            return None
        try:
            from winrt.windows.globalization import Language
            from winrt.windows.media.ocr import OcrEngine

            engine = OcrEngine.try_create_from_language(Language("zh-Hans-CN"))
            if engine is None:
                engine = OcrEngine.try_create_from_user_profile_languages()
            if engine is None:
                self.disable("缺少中文 OCR 语言包")
                return None
            import asyncio
            self._engine = engine
            self._max_dim = int(getattr(OcrEngine, "max_image_dimension", 0) or 0)
            if self._loop is None or self._loop.is_closed():
                self._loop = asyncio.new_event_loop()
            self._failed = False
            self._recognize_failures = 0
            self.notice = None
            return engine
        except Exception:  # noqa: BLE001
            logging.warning("初始化 Windows OCR 失败", exc_info=True)
            self.disable("无法启动中文 OCR")
            return None

    def initialize(self):
        with self._lock:
            self._ensure_engine()

    def disable(self, reason="识别连续失败，稍后重试"):
        notice = f"文字识别不可用：{reason}"
        if notice != self.notice:
            logging.warning("%s，自动抓捕识别暂停并将在 30 秒后重试", notice)
        self.notice = notice
        self._failed = True
        self._engine = None
        self._retry_at = monotonic() + 30.0

    @property
    def unavailable(self):
        return self._failed

    def recognize(self, bgr):
        if bgr is None or bgr.size == 0:
            return ""
        with self._lock:
            engine = self._ensure_engine()
            if engine is None:
                return ""
            try:
                import cv2
                from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
                from winrt.windows.security.cryptography import CryptographicBuffer

                h, w = bgr.shape[:2]
                if h < 120:
                    scale = 2 if h >= 60 else 3
                    bgr = cv2.resize(bgr, (w * scale, h * scale), interpolation=cv2.INTER_CUBIC)
                    h, w = bgr.shape[:2]
                if self._max_dim > 0 and max(h, w) > self._max_dim:
                    shrink = self._max_dim / max(h, w)
                    nw, nh = max(1, int(w * shrink)), max(1, int(h * shrink))
                    bgr = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_AREA)
                    h, w = bgr.shape[:2]
                bgra = cv2.cvtColor(bgr, cv2.COLOR_BGR2BGRA)
                buf = CryptographicBuffer.create_from_byte_array(bgra.tobytes())
                with SoftwareBitmap.create_copy_from_buffer(
                    buf, BitmapPixelFormat.BGRA8, w, h, BitmapAlphaMode.PREMULTIPLIED
                ) as bmp:
                    result = self._loop.run_until_complete(engine.recognize_async(bmp))
                self._recognize_failures = 0
                return " ".join(line.text.replace(" ", "") for line in result.lines)
            except Exception:  # noqa: BLE001
                if self._recognize_failures == 0:
                    logging.warning("Windows OCR 识别失败", exc_info=True)
                self._recognize_failures += 1
                if self._recognize_failures >= 5:
                    self.disable()
                return ""


    def recognize_boxes(self, bgr, *, scale=None):
        """执行 WinRT OCR 并返回原图坐标系下的 OcrBox 列表（含行框与词框）。"""
        if bgr is None or getattr(bgr, "size", 0) == 0:
            return []
        with self._lock:
            engine = self._ensure_engine()
            if engine is None:
                return []
            try:
                import cv2
                from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
                from winrt.windows.security.cryptography import CryptographicBuffer

                img = bgr
                if img.ndim == 2:
                    img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
                orig_h, orig_w = img.shape[:2]
                if orig_h <= 0 or orig_w <= 0:
                    return []
                if scale is None:
                    factor = 3.0 if orig_h < 60 else (2.0 if orig_h < 120 else 1.0)
                else:
                    factor = max(1.0, float(scale))
                w = max(1, int(round(orig_w * factor)))
                h = max(1, int(round(orig_h * factor)))
                if self._max_dim > 0 and max(h, w) > self._max_dim:
                    shrink = self._max_dim / max(h, w)
                    w = max(1, int(w * shrink))
                    h = max(1, int(h * shrink))
                if (w, h) != (orig_w, orig_h):
                    interp = cv2.INTER_CUBIC if w >= orig_w else cv2.INTER_AREA
                    img = cv2.resize(img, (w, h), interpolation=interp)
                sx = w / float(orig_w)
                sy = h / float(orig_h)
                bgra = cv2.cvtColor(img, cv2.COLOR_BGR2BGRA)
                buf = CryptographicBuffer.create_from_byte_array(bgra.tobytes())
                with SoftwareBitmap.create_copy_from_buffer(
                    buf, BitmapPixelFormat.BGRA8, w, h, BitmapAlphaMode.PREMULTIPLIED
                ) as bmp:
                    result = self._loop.run_until_complete(engine.recognize_async(bmp))
                self._recognize_failures = 0
                boxes = []
                for line in result.lines:
                    word_boxes = []
                    xs, ys, x2s, y2s = [], [], [], []
                    for wd in line.words:
                        rect = wd.bounding_rect
                        wx = float(rect.x) / sx
                        wy = float(rect.y) / sy
                        ww = float(rect.width) / sx
                        wh = float(rect.height) / sy
                        xs.append(wx)
                        ys.append(wy)
                        x2s.append(wx + ww)
                        y2s.append(wy + wh)
                        word_boxes.append(OcrBox(wd.text.strip(), wx, wy, ww, wh))
                    if not xs:
                        continue
                    x1, y1, x2, y2 = min(xs), min(ys), max(x2s), max(y2s)
                    boxes.append(OcrBox(
                        line.text.replace(" ", ""),
                        x1, y1, max(0.0, x2 - x1), max(0.0, y2 - y1),
                        words=tuple(word_boxes),
                    ))
                return boxes
            except Exception:  # noqa: BLE001
                if self._recognize_failures == 0:
                    logging.warning("Windows OCR 框识别失败", exc_info=True)
                self._recognize_failures += 1
                if self._recognize_failures >= 5:
                    self.disable()
                return []


_DEFAULT_OCR = WinOcr()


def default_ocr(bgr):
    return _DEFAULT_OCR.recognize(bgr)


def default_ocr_boxes(bgr, *, scale=None):
    return _DEFAULT_OCR.recognize_boxes(bgr, scale=scale)


def default_ocr_notice():
    return _DEFAULT_OCR.notice


def default_ocr_available():
    """返回进程内默认 WinRT OCR 当前是否可用（不主动触发重初始化，供骑乘识别零阻塞判断）。"""
    return not _DEFAULT_OCR.unavailable


def ensure_default_ocr():
    _DEFAULT_OCR.initialize()
    return _DEFAULT_OCR.notice


def _catch_stat_fingerprint(frame_bgr):
    """提取结算页中央属性数值栏与左上角等级名称区的高通文本指纹，用于跨中断防重截。"""
    if frame_bgr is None or getattr(frame_bgr, "size", 0) == 0:
        return None
    h, w = frame_bgr.shape[:2]
    if h < 120 or w < 200:
        return None
    import cv2
    import numpy as np
    gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
    cx = w * 0.5
    sx1 = max(0, int(round(cx - 0.22 * h)))
    sx2 = min(w, int(round(cx + 0.22 * h)))
    sy1 = max(0, int(round(0.64 * h)))
    sy2 = min(h, int(round(0.77 * h)))
    if sy2 - sy1 < 16 or sx2 - sx1 < 32:
        return None
    stat_crop = cv2.resize(gray[sy1:sy2, sx1:sx2], (160, 48), interpolation=cv2.INTER_AREA)
    hp_stat = stat_crop.astype(np.float32) - cv2.GaussianBlur(stat_crop, (0, 0), 3.0).astype(np.float32)
    tx1 = max(0, int(round(0.02 * h)))
    tx2 = min(w, int(round(0.45 * h)))
    ty1 = max(0, int(round(0.06 * h)))
    ty2 = min(h, int(round(0.15 * h)))
    if ty2 - ty1 >= 10 and tx2 - tx1 >= 24:
        tl_crop = cv2.resize(gray[ty1:ty2, tx1:tx2], (120, 24), interpolation=cv2.INTER_AREA)
        hp_tl = tl_crop.astype(np.float32) - cv2.GaussianBlur(tl_crop, (0, 0), 2.5).astype(np.float32)
        vec = np.concatenate([hp_stat.ravel(), hp_tl.ravel()])
    else:
        vec = hp_stat.ravel()
    norm = float(np.linalg.norm(vec))
    if norm < 20.0:
        return None
    return vec / norm


def _fingerprint_similarity(fp_a, fp_b):
    if fp_a is None or fp_b is None or fp_a.shape != fp_b.shape:
        return 0.0
    import numpy as np
    return float(np.dot(fp_a, fp_b))


def _is_rainbow_circle(patch_bgr, cx, cy, radius):
    import cv2
    import numpy as np
    ph, pw = patch_bgr.shape[:2]
    yy, xx = np.ogrid[:ph, :pw]
    circle = (xx - cx) ** 2 + (yy - cy) ** 2 <= radius ** 2
    area = int(circle.sum())
    if area < 40:
        return False

    hsv = cv2.cvtColor(patch_bgr, cv2.COLOR_BGR2HSV)
    h_ch, s_ch, v_ch = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    if float(v_ch[circle].mean()) < 165.0:
        return False

    sat = circle & (s_ch > 35) & (v_ch > 140)
    hues = h_ch[sat]
    if hues.size < max(40, area * 0.12):
        return False

    bins = np.bincount(hues // 15, minlength=12)
    active_bins = int((bins >= max(6, area * 0.008)).sum())
    warm_rp = int(((h_ch < 15) | (h_ch >= 150))[sat].sum())
    cool = int(((h_ch >= 75) & (h_ch < 140))[sat].sum())
    if active_bins < 4:
        return False
    min_side = max(16, area * 0.03)
    if warm_rp < min_side or cool < min_side:
        return False
    return min(warm_rp, cool) / max(warm_rp, cool) >= 0.25


def _enhance_white_text(bgr):
    """增强浅色/复杂背景上的白色标题文字对比度，提高 WinRT OCR 对「星彩/异色」前缀的召回。"""
    import cv2
    h, w = bgr.shape[:2]
    scale = 3 if h < 70 else (2 if h < 130 else 1)
    up = cv2.resize(bgr, (w * scale, h * scale), interpolation=cv2.INTER_CUBIC) if scale > 1 else bgr
    gray = cv2.cvtColor(up, cv2.COLOR_BGR2GRAY)
    sigma = max(5.0, up.shape[0] * 0.08)
    bg = cv2.GaussianBlur(gray, (0, 0), sigma)
    diff = cv2.subtract(gray, bg)
    norm = cv2.normalize(diff, None, 0, 255, cv2.NORM_MINMAX)
    _, otsu = cv2.threshold(norm, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return cv2.cvtColor(255 - otsu, cv2.COLOR_GRAY2BGR)


def _enhance_dark_text(bgr):
    """增强底部浅色面板上深色操作提示文字的局部对比度。"""
    import cv2
    h, w = bgr.shape[:2]
    scale = 2 if h < 200 else 1
    up = cv2.resize(bgr, (w * scale, h * scale), interpolation=cv2.INTER_CUBIC) if scale > 1 else bgr
    gray = cv2.cvtColor(up, cv2.COLOR_BGR2GRAY)
    clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(gray)
    return cv2.cvtColor(clahe, cv2.COLOR_GRAY2BGR)


def detect_rainbow_talent(frame_bgr):
    """检测抓捕画面右侧天赋区是否存在三星彩色天赋徽章（闪光）。"""
    if frame_bgr is None or frame_bgr.size == 0:
        return False
    import cv2
    import numpy as np
    h, w = frame_bgr.shape[:2]
    if h < 120 or w < 200:
        return False
    cx = w / 2.0
    rx1 = max(0, int(cx + 0.10 * h))
    rx2 = min(w, int(cx + 0.50 * h))
    ry1 = int(0.18 * h)
    ry2 = min(h, int(0.60 * h))
    if rx2 - rx1 < 24 or ry2 - ry1 < 24:
        return False

    roi = frame_bgr[ry1:ry2, rx1:rx2]
    rh, rw = roi.shape[:2]
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    min_r = max(8, int(0.018 * h))
    max_r = max(min_r + 4, int(0.038 * h))
    circles = cv2.HoughCircles(
        cv2.GaussianBlur(gray, (5, 5), 1.5),
        cv2.HOUGH_GRADIENT,
        1.2,
        max(16, int(0.05 * h)),
        param1=60,
        param2=20,
        minRadius=min_r,
        maxRadius=max_r,
    )
    candidates = []
    if circles is not None:
        for cx_r, cy_r, r in circles[0]:
            px, py = int(round(cx_r)), int(round(cy_r))
            base_r = max(min_r, int(round(r)))
            pad_r = min(max_r, max(min_r, int(round(r * 1.15))))
            candidates.append((px, py, base_r))
            if pad_r != base_r:
                candidates.append((px, py, pad_r))

    for px, py, pr in candidates:
        x1, y1 = max(0, px - pr), max(0, py - pr)
        x2, y2 = min(rw, px + pr + 1), min(rh, py + pr + 1)
        if x2 <= x1 or y2 <= y1:
            continue
        if _is_rainbow_circle(roi[y1:y2, x1:x2], px - x1, py - y1, pr):
            return True

    # 兜底：若 Hough 圆候选未命中，仅接受符合徽章几何尺寸与近圆形比例的高饱和高亮连通块
    hsv_roi = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    blob = ((hsv_roi[:, :, 1] > 45) & (hsv_roi[:, :, 2] > 180)).astype(np.uint8) * 255
    num_labels, _, stats, centroids = cv2.connectedComponentsWithStats(blob)
    fallback_r = max(10, int(0.025 * h))
    min_blob_area = max(20, int(0.0005 * h * h))
    max_blob_area = max(120, int(rh * rw * 0.08))
    for i in range(1, num_labels):
        area = int(stats[i, cv2.CC_STAT_AREA])
        bw = int(stats[i, cv2.CC_STAT_WIDTH])
        bh = int(stats[i, cv2.CC_STAT_HEIGHT])
        if area < min_blob_area or area > max_blob_area or bw <= 0 or bh <= 0:
            continue
        aspect = bw / bh
        if not (0.65 <= aspect <= 1.55):
            continue
        if area / float(bw * bh) < 0.35:
            continue
        px, py = int(round(centroids[i][0])), int(round(centroids[i][1]))
        x1, y1 = max(0, px - fallback_r), max(0, py - fallback_r)
        x2, y2 = min(rw, px + fallback_r + 1), min(rh, py + fallback_r + 1)
        if x2 > x1 and y2 > y1 and _is_rainbow_circle(roi[y1:y2, x1:x2], px - x1, py - y1, fallback_r):
            return True
    return False


def is_bottom_white_panel(panel_bgr):
    """判断底部面板 ROI 是否呈现抓捕结算界面的浅色面板特征，同时排除纯白无纹理的过渡空屏。"""
    if panel_bgr is None or panel_bgr.size == 0:
        return False
    import cv2
    hsv = cv2.cvtColor(panel_bgr, cv2.COLOR_BGR2HSV)
    v_ch, s_ch = hsv[:, :, 2], hsv[:, :, 1]
    if float(v_ch.mean()) < 165.0 or float(s_ch.mean()) > 68.0:
        return False
    pure_white_ratio = float(((v_ch >= 248) & (s_ch <= 10)).mean())
    if pure_white_ratio >= 0.97 and float(v_ch.std()) < 3.5:
        return False
    return True


def is_whiteout_transition(frame_bgr):
    """检测传送过场/白屏过渡动画：画面中上部大面积高亮低饱和白雾直接排除。"""
    if frame_bgr is None or frame_bgr.size == 0:
        return False
    h, w = frame_bgr.shape[:2]
    if h < 120 or w < 200:
        return False
    import cv2
    upper = frame_bgr[int(h * 0.12):int(h * 0.52), int(w * 0.15):int(w * 0.85)]
    if upper.size == 0:
        return False
    hsv = cv2.cvtColor(upper, cv2.COLOR_BGR2HSV)
    v_ch, s_ch = hsv[:, :, 2], hsv[:, :, 1]
    if float(v_ch.mean()) >= 232.0 and float(s_ch.mean()) <= 22.0:
        return True
    white_frac = float(((v_ch >= 242) & (s_ch <= 18)).mean())
    return white_frac >= 0.78


def _has_bottom_white_panel(frame_bgr):
    h, w = frame_bgr.shape[:2]
    panel = frame_bgr[int(h * 0.68):int(h * 0.92), int(w * 0.20):int(w * 0.80)]
    return is_bottom_white_panel(panel)


def _has_green_power_pill(frame_bgr):
    h, w = frame_bgr.shape[:2]
    pill = frame_bgr[int(h * 0.54):int(h * 0.63), int(w * 0.42):int(w * 0.58)]
    if pill.size == 0:
        return False
    import cv2
    hsv = cv2.cvtColor(pill, cv2.COLOR_BGR2HSV)
    green = (hsv[:, :, 0] >= 45) & (hsv[:, :, 0] <= 85) & (hsv[:, :, 1] > 50) & (hsv[:, :, 2] > 90)
    return float(green.mean()) >= 0.06


def compute_frame_quality(frame_bgr, prev_thumb=None):
    """计算 160x90 灰度缩略图、相邻帧平均绝对差（衡量动画稳定度）与关键区域锐度。"""
    if frame_bgr is None or frame_bgr.size == 0:
        return None, None, 0.0
    import cv2
    import numpy as np
    gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
    thumb = cv2.resize(gray, (160, 90), interpolation=cv2.INTER_AREA)
    frame_diff = None
    if prev_thumb is not None and prev_thumb.shape == thumb.shape:
        frame_diff = float(np.abs(thumb.astype(np.float32) - prev_thumb.astype(np.float32)).mean())
    h, w = gray.shape[:2]
    tl = gray[int(h * 0.06):int(h * 0.18), int(w * 0.01):int(w * 0.36)]
    rt = gray[int(h * 0.18):int(h * 0.60), int(w * 0.55):min(w, int(w * 0.95))]
    sharp_vals = []
    for crop in (tl, rt):
        if crop.size >= 64:
            gx = cv2.Sobel(crop, cv2.CV_32F, 1, 0, ksize=3)
            gy = cv2.Sobel(crop, cv2.CV_32F, 0, 1, ksize=3)
            sharp_vals.append(float(cv2.magnitude(gx, gy).mean()))
    sharpness = sum(sharp_vals) / len(sharp_vals) if sharp_vals else 0.0
    return thumb, frame_diff, sharpness


def _bot_has_blacklist(text):
    cleaned = text.replace("查看详情", "")
    return any(keyword in cleaned for keyword in NON_CATCH_BOT_KEYWORDS)


def _header_has_blacklist(text):
    return any(keyword in text for keyword in NON_CATCH_HEADER_KEYWORDS)


def analyze_catch_frame(frame_bgr, ocr_fn=None, *, frame_diff=None, sharpness=0.0):
    """分析游戏客户端画面：严格判断是否处于奇波抓捕结算画面，并提取异色/星彩前缀与三星彩色天赋（闪光）。"""
    if frame_bgr is None or frame_bgr.size == 0:
        return CatchFrame(False, reject_reason="empty_frame")
    h, w = frame_bgr.shape[:2]
    if h < 120 or w < 200 or not _has_bottom_white_panel(frame_bgr):
        return CatchFrame(False, reject_reason="no_bottom_panel")
    if is_whiteout_transition(frame_bgr):
        return CatchFrame(False, reject_reason="whiteout_transition")

    if ocr_fn is None and _DEFAULT_OCR.unavailable:
        _DEFAULT_OCR.initialize()
        if _DEFAULT_OCR.unavailable:
            return CatchFrame(False, reject_reason="ocr_unavailable")
    ocr = ocr_fn or default_ocr
    bot = frame_bgr[int(h * 0.76):int(h * 0.96), int(w * 0.20):int(w * 0.80)]
    bot_text = ocr(bot)
    if ocr_fn is None and _DEFAULT_OCR.unavailable:
        return CatchFrame(False, reject_reason="ocr_unavailable")
    if _bot_has_blacklist(bot_text):
        return CatchFrame(False, reject_reason="bot_blacklist")
    has_strong = any(keyword in bot_text for keyword in STRONG_CATCH_KEYWORDS)
    has_weak = any(keyword in bot_text for keyword in WEAK_CATCH_KEYWORDS)
    if not has_strong and not has_weak and ocr_fn is None:
        bot_text = ocr(_enhance_dark_text(bot))
        if _bot_has_blacklist(bot_text):
            return CatchFrame(False, reject_reason="bot_blacklist")
        has_strong = any(keyword in bot_text for keyword in STRONG_CATCH_KEYWORDS)
        has_weak = any(keyword in bot_text for keyword in WEAK_CATCH_KEYWORDS)
    has_pill = _has_green_power_pill(frame_bgr)
    # 严格锚点门控：绝不允许在无任何结算底栏文案时仅凭绿色像素或特效直接放行
    if not (has_strong or (has_weak and has_pill)):
        return CatchFrame(False, reject_reason="no_catch_anchor")

    hdr = frame_bgr[0:int(h * 0.09), 0:int(w * 0.30)]
    hdr_text = ocr(hdr)
    if _header_has_blacklist(hdr_text):
        return CatchFrame(False, reject_reason="header_blacklist")
    if ocr_fn is None:
        hdr_text_enh = ocr(_enhance_white_text(hdr))
        if _header_has_blacklist(hdr_text_enh):
            return CatchFrame(False, reject_reason="header_blacklist")

    tl = frame_bgr[int(h * 0.06):int(h * 0.16), int(w * 0.01):int(w * 0.36)]
    tl_text = ocr(tl)
    match = PREFIX_PATTERN.search(tl_text)
    if not match and ocr_fn is None:
        tl_text = ocr(_enhance_white_text(tl))
        match = PREFIX_PATTERN.search(tl_text)
    prefix = match.group(1) if match else ""
    name = f"{prefix}{match.group(2) or ''}" if match else ""
    shiny = detect_rainbow_talent(frame_bgr)

    return CatchFrame(
        is_catch_screen=True,
        is_special=bool(prefix or shiny),
        prefix=prefix,
        name=name,
        shiny=shiny,
        strong_anchor=has_strong,
        frame_diff=frame_diff,
        sharpness=sharpness,
    )


class CatchMonitor:
    """抓捕结算界面的高频暂存择优与防重状态机：
    - 动画未稳定期间先暂存综合评分最高的候选帧，等待连续静止帧或停留上限后再落盘；
    - 若玩家秒点跳过导致界面提前消失，立即将暂存期间最清晰完整的帧落盘保底（不漏截）；
    - 已落盘后若继续停留并识别出新属性或更稳静止帧，仅升级覆盖当前记录。"""

    def __init__(self, cooldown_seconds=5.0, *, stable_diff_threshold=3.2,
                 settle_frames=2, max_buffer_seconds=0.9, dedup_window_seconds=45.0,
                 dedup_similarity=0.985):
        self.cooldown_seconds = float(cooldown_seconds)
        self.stable_diff_threshold = float(stable_diff_threshold)
        self.settle_frames = max(1, int(settle_frames))
        self.max_buffer_seconds = max(0.2, float(max_buffer_seconds))
        self.dedup_window_seconds = max(self.cooldown_seconds, float(dedup_window_seconds))
        self.dedup_similarity = float(dedup_similarity)
        self._active = False
        self._absent_count = 0
        self._recorded_special = False
        self._recorded_shiny = False
        self._recorded_prefix = ""
        self._recorded_name = ""
        self._recorded_stable = False
        self._current_id = None
        self._last_record_mono = -1e9
        self._last_committed_id = None
        self._last_committed_prefix = ""
        self._last_committed_name = ""
        self._last_committed_shiny = False
        self._last_committed_stable = False
        self._last_committed_fp = None
        self._first_special_mono = None
        self._special_hits = 0
        self._stable_streak = 0
        self._best_frame = None
        self._best_shot = None
        self._best_score = None
        self.last_commit_reason = ""

    def _clear_buffer(self):
        self._first_special_mono = None
        self._special_hits = 0
        self._stable_streak = 0
        self._best_frame = None
        self._best_shot = None
        self._best_score = None

    def reset(self):
        self._active = False
        self._absent_count = 0
        self._recorded_special = False
        self._recorded_shiny = False
        self._recorded_prefix = ""
        self._recorded_name = ""
        self._recorded_stable = False
        self._current_id = None
        self._clear_buffer()

    def bind_id(self, catch_id):
        self._current_id = catch_id
        self._last_committed_id = catch_id

    def _is_stable(self, frame):
        return frame.frame_diff is not None and frame.frame_diff <= self.stable_diff_threshold

    def _frame_score(self, frame):
        richness = (
            (3 if frame.prefix else 0)
            + (2 if len(frame.name) > len(frame.prefix) else 0)
            + (3 if frame.shiny else 0)
        )
        stable = self._is_stable(frame)
        diff_val = frame.frame_diff if frame.frame_diff is not None else 12.0
        return (
            1 if frame.strong_anchor else 0,
            richness,
            1 if stable else 0,
            round(-diff_val, 2),
            round(float(frame.sharpness or 0.0), 2),
        )

    def _is_duplicate_of_last(self, best, shot, now):
        """兜底跨会话防重：短时间内若属性数值与名称文本指纹高度一致且前缀无冲突，则判定为同一只奇波。"""
        if self._last_committed_fp is None or now - self._last_record_mono > self.dedup_window_seconds:
            return False
        if best.prefix and self._last_committed_prefix and best.prefix != self._last_committed_prefix:
            return False
        fp = _catch_stat_fingerprint(shot)
        if fp is None:
            return False
        return _fingerprint_similarity(fp, self._last_committed_fp) >= self.dedup_similarity

    def _commit_buffered(self, now, reason):
        if self._recorded_special or self._best_frame is None:
            return None
        if now - self._last_record_mono < self.cooldown_seconds:
            return None
        best = self._best_frame
        if not (best.strong_anchor or self._special_hits >= 2):
            return None
        shot = self._best_shot
        if self._is_duplicate_of_last(best, shot, now):
            # 确认仍是同一只奇波结算界面：恢复绑定到原记录，仅在属性/稳定性提升时原地升级，绝不新建第二条。
            self._recorded_special = True
            self._recorded_shiny = self._last_committed_shiny
            self._recorded_prefix = self._last_committed_prefix
            self._recorded_name = self._last_committed_name
            self._recorded_stable = self._last_committed_stable
            self._current_id = self._last_committed_id
            self._clear_buffer()
            return self._try_upgrade(best, shot)
        self._recorded_special = True
        self._recorded_shiny = best.shiny
        self._recorded_prefix = best.prefix
        self._recorded_name = best.name
        self._recorded_stable = self._is_stable(best)
        self._last_record_mono = now
        self._last_committed_prefix = best.prefix
        self._last_committed_name = best.name
        self._last_committed_shiny = best.shiny
        self._last_committed_stable = self._recorded_stable
        self._last_committed_fp = _catch_stat_fingerprint(shot)
        self.last_commit_reason = reason
        self._clear_buffer()
        return ("new", best, shot)

    def _try_upgrade(self, frame, shot):
        attr_improved = (
            (frame.shiny and not self._recorded_shiny)
            or (frame.prefix and frame.prefix != self._recorded_prefix)
            or (len(frame.name) > len(self._recorded_name))
        )
        no_regress = (
            (not self._recorded_shiny or frame.shiny)
            and (not self._recorded_prefix or frame.prefix == self._recorded_prefix)
        )
        stability_improved = (
            not self._recorded_stable
            and self._stable_streak >= self.settle_frames
            and no_regress
            and shot is not None
        )
        if (attr_improved or stability_improved) and self._current_id:
            if frame.shiny:
                self._recorded_shiny = True
                self._last_committed_shiny = True
            if frame.prefix:
                self._recorded_prefix = frame.prefix
                self._last_committed_prefix = frame.prefix
            if len(frame.name) > len(self._recorded_name):
                self._recorded_name = frame.name
                self._last_committed_name = frame.name
            if self._is_stable(frame):
                self._recorded_stable = True
                self._last_committed_stable = True
            new_fp = _catch_stat_fingerprint(shot)
            if new_fp is not None:
                self._last_committed_fp = new_fp
            self.last_commit_reason = "upgrade_attr" if attr_improved else "upgrade_stable"
            return ("upgrade", self._current_id, frame, shot)
        return None

    def flush_pending(self, now):
        """结算页内短暂中断（切窗失焦、点查看详情、偶发 OCR 漏检）：
        若尚未落盘则保底提交最佳候选帧，但保留已记录会话锁与 _current_id，防止切回后重复截第二张。"""
        action = self._commit_buffered(now, reason="early_exit")
        self._clear_buffer()
        self._absent_count = 0
        return action

    def flush_on_exit(self, now):
        """真正退出本次结算会话（小地图恢复/已定位/进入星结/关闭功能）：保底提交并彻底重置会话。"""
        action = self._commit_buffered(now, reason="early_exit")
        self.reset()
        return action

    def evaluate(self, frame, now, shot=None):
        if not frame.is_catch_screen:
            self._absent_count += 1
            if self._absent_count >= 2:
                return self.flush_pending(now)
            return None

        self._absent_count = 0
        if not self._active:
            self.reset()
            self._active = True

        if self._is_stable(frame):
            self._stable_streak += 1
        else:
            self._stable_streak = 0

        if not self._recorded_special:
            if frame.is_special and (now - self._last_record_mono >= self.cooldown_seconds):
                self._special_hits += 1
                if self._first_special_mono is None:
                    self._first_special_mono = now
                score = self._frame_score(frame)
                if self._best_score is None or score >= self._best_score:
                    self._best_frame = frame
                    self._best_shot = shot
                    self._best_score = score
                if self._stable_streak >= self.settle_frames:
                    return self._commit_buffered(now, reason="settled")
                if now - self._first_special_mono >= self.max_buffer_seconds:
                    return self._commit_buffered(now, reason="timeout")
            return None

        return self._try_upgrade(frame, shot)
