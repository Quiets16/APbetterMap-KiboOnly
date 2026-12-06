"""生成轻量化发行版地图资源：WebP 瓦片包（ZIP_STORED）+ 精简扫图 POI（默认不随包附带 maps/cache，首次运行约 1 秒自动生成）。"""
import argparse
import os
from pathlib import Path
import shutil
import sys
from zipfile import ZIP_STORED, ZipFile

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bsm import mapdata, poi


def _scan_loose_tiles(src_maps: Path, region: str):
    """扫描源码目录 maps/tiles/<region>/ 下的散装 256x256 PNG/WebP 瓦片。"""
    directory = src_maps / "tiles" / region
    if not directory.is_dir():
        return []
    by_coord = {}
    with os.scandir(directory) as entries:
        for entry in sorted(entries, key=lambda e: e.name):
            if not entry.is_file():
                continue
            path = directory / entry.name
            ext = path.suffix.lower()
            if ext not in (".png", ".webp"):
                continue
            try:
                x, y = map(int, path.stem.split("_"))
            except ValueError:
                continue
            if -16 <= x < 16 and -16 <= y < 16:
                if (x, y) not in by_coord or ext == ".png":
                    by_coord[(x, y)] = (x, y, path)
    return [by_coord[k] for k in sorted(by_coord)]


def pack_release_maps(src_maps: Path, dst_maps: Path, *, webp_quality: int = 85, with_cache: bool = False):
    src_maps = src_maps.resolve()
    dst_maps = dst_maps.resolve()
    if src_maps == dst_maps:
        raise ValueError("目标目录不能与源码 maps 目录相同，以免覆盖原始无损素材")

    for sub in ("tiles", "cache", "poi"):
        target = dst_maps / sub
        if target.exists():
            shutil.rmtree(target)
    dst_maps.mkdir(parents=True, exist_ok=True)

    # 1. 将各区域散装瓦片编码为 WebP 并打成无压缩 ZIP 包（O(1) 随机读取）；若源目录已是 .zip 则直接复制
    tiles_dst = dst_maps / "tiles"
    tiles_dst.mkdir(parents=True, exist_ok=True)
    for region in mapdata.REGIONS:
        entries = _scan_loose_tiles(src_maps, region)
        pack_path = tiles_dst / f"{region}.zip"
        if entries:
            with ZipFile(pack_path, "w", compression=ZIP_STORED) as zf:
                for x, y, path in entries:
                    img = mapdata.read_image(path)
                    if img is None or img.shape[:2] != (256, 256):
                        continue
                    ok, encoded = cv2.imencode(".webp", img, [int(cv2.IMWRITE_WEBP_QUALITY), webp_quality])
                    if not ok:
                        raise OSError(f"WebP 编码失败：{path}")
                    zf.writestr(f"{x}_{y}.webp", encoded.tobytes())
            print(f"瓦片打包完成：{pack_path.name} ({len(entries)} 块, {pack_path.stat().st_size / 1048576:.2f} MB)")
        elif (src_maps / "tiles" / f"{region}.zip").is_file():
            shutil.copy2(src_maps / "tiles" / f"{region}.zip", pack_path)
            print(f"瓦片包复用完成：{pack_path.name} ({pack_path.stat().st_size / 1048576:.2f} MB)")

    # 2. 仅在显式要求时生成预建缓存（默认不随发行包分发 maps/cache，节省 ~8.7 MB，首次运行后台约 1 秒自动生成）
    if with_cache:
        built = mapdata.build_maps(dst_maps, status=print)
        print(f"缓存生成完成：{', '.join(built)}")

    # 3. 输出精简扫图 POI JSON（仅保留奇波/首领/奇波蛋/传送点），并复制图标
    poi_dst = dst_maps / "poi"
    poi_dst.mkdir(parents=True, exist_ok=True)
    old_poi_root = poi.ROOT
    try:
        poi.ROOT = src_maps.parent
        for region in mapdata.REGIONS:
            if not poi.has_poi_file(region, src_maps.parent):
                continue
            index = poi.POIIndex.load(region)
            slim_text = poi.dump_slim_points(index.points)
            out_file = poi_dst / poi.SLIM_FILES[region]
            out_file.write_text(slim_text, encoding="utf-8")
            print(f"POI 精简完成：{out_file.name} ({len(index.points)} 点, {out_file.stat().st_size / 1024:.1f} KB)")
    finally:
        poi.ROOT = old_poi_root

    icons_src = src_maps / "poi" / "icons"
    if icons_src.is_dir():
        shutil.copytree(icons_src, poi_dst / "icons")


def main():
    parser = argparse.ArgumentParser(description="生成轻量化发行版地图目录")
    parser.add_argument(
        "--src",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "maps",
        help="原始地图目录（默认 sweep-edition/maps）",
    )
    parser.add_argument(
        "--dst",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "APbetterMap-KiboOnly" / "maps",
        help="输出目标目录（默认 APbetterMap-KiboOnly/maps）",
    )
    parser.add_argument("--quality", type=int, default=85, help="WebP 质量（默认 85）")
    parser.add_argument("--with-cache", action="store_true", help="同时生成 maps/cache（默认不打包缓存以减小发布体积）")
    args = parser.parse_args()
    cv2.setNumThreads(2)
    pack_release_maps(args.src, args.dst, webp_quality=args.quality, with_cache=args.with_cache)


if __name__ == "__main__":
    main()
