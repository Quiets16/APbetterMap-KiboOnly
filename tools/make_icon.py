"""从指定图片裁剪主体或基于现有 app.png 生成软件图标 assets/app.ico / app.png。"""
import argparse
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
ICON_SIZES = [(s, s) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)]
OUT_SIZE = 512


def extract_subject(src_path: Path) -> Image.Image:
    """从纯色背景图片中平滑抠出主体并居中铺排到 512×512 透明画布。"""
    with Image.open(src_path) as raw:
        rgba = raw.convert("RGBA")
    arr = np.array(rgba)
    rgb = arr[:, :, :3]
    alpha_in = arr[:, :, 3]

    # 若原图已带有效透明通道且无实心背景，直接按 alpha 裁剪放大
    if int(alpha_in.min()) < 200 and int((alpha_in < 16).sum()) > arr.shape[0] * arr.shape[1] * 0.1:
        ys, xs = np.where(alpha_in > 12)
        if xs.size and ys.size:
            cropped = rgba.crop((int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1))
            return _fit_square(cropped, OUT_SIZE)

    # 1. 使用无振铃的 INTER_LINEAR 放大，避免双三次插值在白边外产生暗环伪影
    scale = 8 if max(rgb.shape[:2]) < 160 else 2
    if scale > 1:
        rgb_up = cv2.resize(rgb, (rgb.shape[1] * scale, rgb.shape[0] * scale), interpolation=cv2.INTER_LINEAR)
    else:
        rgb_up = rgb.copy()

    h, w = rgb_up.shape[:2]
    rgb_f = rgb_up.astype(np.float32)

    # 2. 采样四边中位数作为背景基准色
    border = np.concatenate([rgb_f[0, :], rgb_f[-1, :], rgb_f[:, 0], rgb_f[:, -1]], axis=0)
    bg = np.median(border, axis=0)

    # 3. 识别前景最大连通域并填充内部（防止内部细节产生孔洞）
    dist = np.linalg.norm(rgb_f - bg, axis=2)
    fg_seed = (dist > 28.0).astype(np.uint8)
    n_labels, labels, stats, _ = cv2.connectedComponentsWithStats(fg_seed)
    if n_labels <= 1:
        raise ValueError(f"未能从图片中识别出前景主体：{src_path}")
    main_label = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    fg_mask = (labels == main_label).astype(np.uint8)

    # 仅保留外部背景的补集作为实心前景轮廓（内部白色眼睛完全保留）
    bg_inv = 1 - fg_mask
    _, bg_labels = cv2.connectedComponents(bg_inv)
    ext_labels = {int(bg_labels[0, 0]), int(bg_labels[0, w - 1]), int(bg_labels[h - 1, 0]), int(bg_labels[h - 1, w - 1])}
    solid_fg = (~np.isin(bg_labels, [lbl for lbl in ext_labels if lbl != 0])).astype(np.float32)

    # 4. 稍微收缩 1px 避开原图外围暗色过渡像素，再平滑轮廓并重映射抗锯齿边缘
    trim_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    solid_fg = cv2.erode(solid_fg, trim_k, iterations=1)
    blur_sigma = max(1.0, 0.45 * scale)
    smooth = cv2.GaussianBlur(solid_fg, (0, 0), blur_sigma)
    alpha = np.clip((smooth - 0.42) / (0.68 - 0.42), 0.0, 1.0)
    alpha = cv2.GaussianBlur(alpha, (0, 0), max(0.6, 0.14 * scale))
    alpha[alpha < 0.02] = 0.0

    # 5. 边缘去背景色偏（外圈白边像素直接提纯为纯白，避免任意深浅背景下出现灰线）
    sat = rgb_f.max(axis=2) - rgb_f.min(axis=2)
    edge = (alpha > 0.02) & (alpha < 0.99)
    if np.any(edge):
        denom = np.maximum(alpha[edge], 0.45)[:, None]
        unmixed = (rgb_f[edge] - (1.0 - alpha[edge])[:, None] * bg) / denom
        rgb_f[edge] = np.clip(unmixed, 0.0, 255.0)
    white_rim = (alpha > 0.02) & (alpha < 0.995) & (sat < 45.0)
    if np.any(white_rim):
        rgb_f[white_rim] = 255.0
    rgb_f[alpha <= 0.02] = 255.0

    # 6. 紧致裁剪主体并居中放入 512×512 画布（四周约 6% 留白）
    ys, xs = np.where(alpha > 0.05)
    if not xs.size or not ys.size:
        raise ValueError(f"未能从图片中识别出前景主体：{src_path}")
    x1, x2 = int(xs.min()), int(xs.max()) + 1
    y1, y2 = int(ys.min()), int(ys.max()) + 1
    out_rgba = np.dstack([
        np.clip(np.round(rgb_f[y1:y2, x1:x2]), 0, 255).astype(np.uint8),
        np.clip(np.round(alpha[y1:y2, x1:x2] * 255.0), 0, 255).astype(np.uint8),
    ])
    subject = Image.fromarray(out_rgba, mode="RGBA")
    canvas = _fit_square(subject, OUT_SIZE, pad_ratio=0.06)

    # 7. 仅对 RGB 通道做轻微锐化（保持 alpha 边缘顺滑）
    r, g, b, a = canvas.split()
    sharp_rgb = Image.merge("RGB", (r, g, b)).filter(ImageFilter.UnsharpMask(radius=1.5, percent=55, threshold=3))
    sr, sg, sb = sharp_rgb.split()
    return Image.merge("RGBA", (sr, sg, sb, a))


def _fit_square(subject: Image.Image, size: int, pad_ratio: float = 0.06) -> Image.Image:
    max_span = max(1, round(size * (1.0 - 2.0 * pad_ratio)))
    sw, sh = subject.size
    ratio = min(max_span / sw, max_span / sh)
    nw, nh = max(1, round(sw * ratio)), max(1, round(sh * ratio))
    resized = subject.resize((nw, nh), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    canvas.paste(resized, ((size - nw) // 2, (size - nh) // 2), resized)
    return canvas


def build_from_png(png_path: Path) -> Image.Image:
    with Image.open(png_path) as raw:
        rgba = raw.convert("RGBA")
    return rgba if rgba.size == (OUT_SIZE, OUT_SIZE) else rgba.resize((OUT_SIZE, OUT_SIZE), Image.Resampling.LANCZOS)


def main():
    parser = argparse.ArgumentParser(description="生成软件图标 assets/app.png 与 assets/app.ico")
    parser.add_argument("--src", type=Path, default=None, help="源图片路径（不传则直接从现有 assets/app.png 重建 .ico）")
    args = parser.parse_args()

    ASSETS.mkdir(exist_ok=True)
    png_out = ASSETS / "app.png"
    ico_out = ASSETS / "app.ico"

    if args.src is not None:
        icon = extract_subject(args.src)
        icon.save(png_out)
    else:
        if not png_out.is_file():
            raise FileNotFoundError(f"未找到 {png_out}，请通过 --src <图片路径> 指定源图")
        icon = build_from_png(png_out)

    icon.resize((256, 256), Image.Resampling.LANCZOS).save(ico_out, format="ICO", sizes=ICON_SIZES)
    print("已生成", png_out, "与", ico_out)


if __name__ == "__main__":
    main()
