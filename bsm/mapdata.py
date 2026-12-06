"""地图坐标与缓存（运行时统一读取 .zip 瓦片包，首次自动生成本地缓存）。"""
from collections import OrderedDict
from functools import lru_cache
import json
import logging
import os
from pathlib import Path
import sys
from threading import Lock
import time
from zipfile import BadZipFile, ZipFile
import zlib

# 可写数据目录：源码运行时是项目根目录；打包成 exe 后是 exe 所在目录（设置、缓存、用户数据都放这里）。
ROOT = (Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parents[1])
# 只读资源目录（图标等）：打包后在 PyInstaller 的解包目录里。
RESOURCES = Path(getattr(sys, "_MEIPASS", ROOT))
REGIONS = {"xysg": "新芽山谷", "fls": "弗利斯城邦"}
SIZE = 8192
FOG_STATE = "未探索区域"


def read_image(path, mode=None):
    from .imageio import imread_any
    return imread_any(path) if mode is None else imread_any(path, mode)


def atomic_write(path, content):
    from .imageio import atomic_write as _atomic_write
    return _atomic_write(path, content)


def imwrite_any(path, image, params=()):
    from .imageio import imwrite_any as _imwrite_any
    return _imwrite_any(path, image, params)


# 瓦片区域（z7，8192² 画布，打包为 maps/tiles/<region>.zip）。
TILE_REGIONS = ("xysg", "fls")
# 缓存保留 1/2 和 1/8 缩小版；全分辨率直接读瓦片包。
LEVELS = (2, 8)
MAX_RESIDENT_D2 = 1
_D2_LOCK = Lock()
_D2_RESIDENT = OrderedDict()
_PACK_LOCK = Lock()
_PACK_CACHE = {}


def tile_pixel(x, y, px=0, py=0):
    return ((x + 16) * 256 + px, (y + 16) * 256 + py)


def _decode_tile_bytes(data, source):
    if not data:
        raise OSError(f"无法解码地图瓦片或尺寸不符：{source}")
    import cv2
    import numpy as np
    encoded = np.frombuffer(data, np.uint8)
    image = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
    if image is None or image.shape != (256, 256, 3) or image.dtype != np.uint8:
        raise OSError(f"无法解码地图瓦片或尺寸不符：{source}")
    return image


def _get_pack_archive_locked(pack_path):
    """在持有 _PACK_LOCK 时获取并校验已打开的瓦片 ZipFile。"""
    key = Path(pack_path)
    try:
        st = key.stat()
    except OSError as error:
        raise OSError(f"无法读取瓦片包：{key}") from error
    stamp = (st.st_size, st.st_mtime_ns)
    entry = _PACK_CACHE.get(key)
    if entry is not None:
        cached_stamp, archive, names = entry
        if cached_stamp == stamp and getattr(archive, "fp", None) is not None:
            return archive, names
        try:
            archive.close()
        except OSError:
            pass
        _PACK_CACHE.pop(key, None)
    try:
        archive = ZipFile(key, "r")
        names = frozenset(archive.namelist())
    except (OSError, BadZipFile) as error:
        raise OSError(f"无法读取瓦片包：{key}") from error
    _PACK_CACHE[key] = (stamp, archive, names)
    return archive, names


def read_packed_tile(pack_path, x, y):
    try:
        return _read_packed_tile(Path(pack_path), int(x), int(y))
    except OSError:
        return None


@lru_cache(maxsize=64)
def _read_packed_tile(pack_path, x, y):
    member = None
    data = None
    with _PACK_LOCK:
        archive, names = _get_pack_archive_locked(pack_path)
        for ext in (".webp", ".png"):
            candidate = f"{x}_{y}{ext}"
            if candidate in names:
                member = candidate
                try:
                    data = archive.read(candidate)
                except (OSError, BadZipFile, KeyError, ValueError, zlib.error) as error:
                    raise OSError(f"无法读取瓦片包成员：{pack_path}!{candidate}") from error
                break
    if member is None:
        raise OSError(f"瓦片包中缺少瓦片：{pack_path}!{x}_{y}")
    return _decode_tile_bytes(data, f"{pack_path}!{member}")


def clear_tiles():
    _read_packed_tile.cache_clear()
    with _PACK_LOCK:
        for _, archive, _ in _PACK_CACHE.values():
            try:
                archive.close()
            except OSError:
                pass
        _PACK_CACHE.clear()


def _list_pack_entries(archive):
    by_coord = {}
    for member in sorted(archive.namelist()):
        if "/" in member or "\\" in member:
            continue
        stem, ext = os.path.splitext(member)
        ext = ext.lower()
        if ext not in (".webp", ".png"):
            continue
        try:
            x, y = map(int, stem.split("_"))
        except ValueError:
            continue
        if -16 <= x < 16 and -16 <= y < 16:
            if (x, y) not in by_coord or ext == ".webp":
                by_coord[(x, y)] = (x, y, member)
    return [by_coord[k] for k in sorted(by_coord)]


def _pack_signature(pack_path, st):
    """基于包文件名、大小与目录 CRC 生成签名（不依赖解压后会变动的 mtime）。"""
    try:
        with ZipFile(pack_path, "r") as archive:
            manifest = json.dumps(
                [(info.filename, info.file_size, info.CRC) for info in archive.infolist()],
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
    except (OSError, BadZipFile) as error:
        raise OSError(f"无法读取瓦片包：{pack_path}") from error
    return json.dumps([pack_path.name, st.st_size, zlib.crc32(manifest)]).encode("utf-8")


def cache_paths(cache, region, factor):
    stem = f"{region}_z7" + (f"_d{factor}" if factor > 1 else "")
    return cache / f"{stem}.jpg", cache / f"{stem}_mask.png"


LOCKED = object()


def _read_stamp(path, retries=4, sleep=time.sleep):
    """不存在返回 None；被杀毒软件等短暂占用时重试，仍读不了返回 LOCKED。"""
    for attempt in range(retries):
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return None
        except OSError:
            if attempt == retries - 1:
                return LOCKED
            sleep(.05 * 2**attempt)


def build_maps(root=ROOT / "maps", status=None, regions=None):
    regions = tuple(regions or REGIONS)
    cache = root / "cache"
    available = []
    for region in regions:
        pack_path = root / "tiles" / f"{region}.zip"
        stamp = cache / f"{region}.json"
        if not pack_path.is_file():
            continue
        st = pack_path.stat()
        signature = _pack_signature(pack_path, st)
        current = _read_stamp(stamp)
        # 读不了标记文件但缓存图都在：先用现有缓存（下次启动再核对），别重建时又撞上同一个锁。
        if ((current == signature or current is LOCKED)
                and all(p.is_file() for d in LEVELS for p in cache_paths(cache, region, d))):
            if current is LOCKED:
                logging.warning("地图缓存标记暂时读不了，先用现有缓存：%s", region)
            available.append(region)
            continue
        if status:
            status("正在生成地图缓存")
        try:
            cache.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise OSError(f"无法创建地图缓存目录 {cache}（{error}）") from error
        stamp.unlink(missing_ok=True)
        import cv2
        import numpy as np
        canvases = {f: np.zeros((SIZE // f, SIZE // f, 3), np.uint8) for f in LEVELS}
        coverages = {f: np.zeros((SIZE // f, SIZE // f), np.uint8) for f in LEVELS}
        any_valid = False
        complete = True
        try:
            with ZipFile(pack_path, "r") as archive:
                entries = _list_pack_entries(archive)
                tile_count = len(entries)
                for x, y, member in entries:
                    try:
                        raw = archive.read(member)
                        tile = _decode_tile_bytes(raw, f"{pack_path}!{member}")
                    except (OSError, BadZipFile, KeyError, zlib.error):
                        complete = False
                        continue
                    any_valid = True
                    left, top = tile_pixel(x, y)
                    for factor in LEVELS:
                        step = 256 // factor
                        lx, ty = left // factor, top // factor
                        canvases[factor][ty:ty + step, lx:lx + step] = cv2.resize(
                            tile, (step, step), interpolation=cv2.INTER_AREA
                        )
                        coverages[factor][ty:ty + step, lx:lx + step] = 255
        except (OSError, BadZipFile) as error:
            raise OSError(f"无法读取瓦片包：{pack_path}") from error
        if not any_valid:
            raise OSError(f"{REGIONS.get(region, region)}的 {tile_count} 张瓦片均无法解码（{pack_path}）")
        for factor in LEVELS:
            img_path, mask_path = cache_paths(cache, region, factor)
            for array, path, params in (
                (canvases[factor], img_path, [cv2.IMWRITE_JPEG_QUALITY, 90]),
                (coverages[factor], mask_path, [cv2.IMWRITE_PNG_COMPRESSION, 6]),
            ):
                try:
                    imwrite_any(path, array, params)
                except OSError as error:
                    raise OSError(f"无法写入地图缓存 {path}（{error}）") from error
        del canvases, coverages
        if complete:
            atomic_write(stamp, signature)
        available.append(region)
    return available


class _CroppedCanvas:
    """把裁剪后保存的有效区域映射回完整 (SIZE//factor, SIZE//factor, 3) 画布切片。"""

    def __init__(self, owner, factor):
        self.owner = owner
        self.factor = factor
        side = SIZE // factor
        self.shape = (side, side, 3)

    def __getitem__(self, key):
        import numpy as np
        ys, xs = key
        side = self.shape[0]
        y1, y2, _ = ys.indices(side)
        x1, x2, _ = xs.indices(side)
        if y2 <= y1 or x2 <= x1:
            return np.zeros((max(0, y2 - y1), max(0, x2 - x1), 3), np.uint8)
        bgr, _, ox, oy = self.owner._get_level(self.factor)
        bh, bw = bgr.shape[:2]
        if ox <= x1 and x2 <= ox + bw and oy <= y1 and y2 <= oy + bh:
            return bgr[y1 - oy:y2 - oy, x1 - ox:x2 - ox]
        out = np.zeros((y2 - y1, x2 - x1, 3), np.uint8)
        ix1, iy1 = max(x1, ox), max(y1, oy)
        ix2, iy2 = min(x2, ox + bw), min(y2, oy + bh)
        if ix2 > ix1 and iy2 > iy1:
            out[iy1 - y1:iy2 - y1, ix1 - x1:ix2 - x1] = bgr[iy1 - oy:iy2 - oy, ix1 - ox:ix2 - ox]
        return out


class _DisplayProxy:
    def __init__(self, owner):
        self._owner = owner

    def __contains__(self, factor):
        return factor in LEVELS

    def __getitem__(self, factor):
        if factor not in LEVELS:
            raise KeyError(factor)
        return _CroppedCanvas(self._owner, factor)


class _LevelsProxy:
    def __init__(self, owner):
        self._owner = owner

    def __contains__(self, factor):
        return factor in LEVELS

    def __getitem__(self, factor):
        return self._owner._get_level(factor)

    def items(self):
        return [(f, self._owner._get_level(f)) for f in LEVELS]


class MapData:
    def __init__(self, region, cache=ROOT / "maps" / "cache", preload_d2=True):
        self.region = region
        self.cache = cache
        self.tiles = cache.parent / "tiles" / region
        self.tile_pack = cache.parent / "tiles" / f"{region}.zip"
        self._init_proxies()
        self._load_factor(8)
        if preload_d2:
            self.ensure_d2()

    def _init_proxies(self):
        self._levels = {}
        self._grays = {}
        self.display = _DisplayProxy(self)
        self.levels = _LevelsProxy(self)

    def _load_cache(self):
        """兼容离线测试直接实例化后的只读缓存加载（不触发重建）。"""
        self._init_proxies()
        for factor in LEVELS:
            self._levels[factor] = self._read_level_arrays(factor)

    def _read_level_arrays(self, factor):
        import cv2
        import numpy as np
        image, mask = cache_paths(self.cache, self.region, factor)
        size = SIZE // factor
        bgr = read_image(image, cv2.IMREAD_UNCHANGED)
        if bgr is None or bgr.shape != (size, size, 3) or bgr.dtype != np.uint8:
            raise OSError(f"无法解码地图缓存：{image}")
        coverage = read_image(mask, cv2.IMREAD_UNCHANGED)
        if (coverage is None or coverage.shape != (size, size)
                or coverage.dtype != np.uint8):
            raise OSError(f"无法解码地图遮罩缓存：{mask}")
        x, y, w, h = cv2.boundingRect(coverage)
        if w <= 0 or h <= 0:
            return bgr, coverage, 0, 0
        # 复制为紧凑连续数组，立刻释放整张黑底大图
        return bgr[y:y+h, x:x+w].copy(), coverage[y:y+h, x:x+w].copy(), x, y

    def _load_factor(self, factor):
        try:
            level = self._read_level_arrays(factor)
        except OSError:
            (self.cache / f"{self.region}.json").unlink(missing_ok=True)
            build_maps(self.cache.parent, regions=[self.region])
            level = self._read_level_arrays(factor)
        self._levels[factor] = level
        return level

    def ensure_d2(self):
        with _D2_LOCK:
            level = self._levels.get(2)
            if level is not None:
                _D2_RESIDENT[self] = None
                _D2_RESIDENT.move_to_end(self)
                return level
        level = self._load_factor(2)
        with _D2_LOCK:
            self._levels[2] = level
            _D2_RESIDENT[self] = None
            _D2_RESIDENT.move_to_end(self)
            while len(_D2_RESIDENT) > MAX_RESIDENT_D2:
                old, _ = _D2_RESIDENT.popitem(last=False)
                if old is not self:
                    old.evict_d2()
            return level

    def evict_d2(self):
        self._levels.pop(2, None)
        self._grays.pop(2, None)

    @property
    def has_d2(self):
        return 2 in self._levels

    def _get_level(self, factor):
        if factor == 2:
            return self.ensure_d2()
        level = self._levels.get(factor)
        if level is None:
            level = self._load_factor(factor)
        return level

    def get_level_features(self, factor, kind):
        import cv2
        bgr, cov, x, y = self._get_level(factor)
        if kind == "color":
            return bgr, cov, x, y
        if kind == "gray":
            gray = self._grays.get(factor)
            if gray is None:
                gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
                if factor in self._levels:
                    self._grays[factor] = gray
            return gray, cov, x, y
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        grad = cv2.magnitude(cv2.Sobel(gray, cv2.CV_32F, 1, 0),
                             cv2.Sobel(gray, cv2.CV_32F, 0, 1))
        return grad, cov, x, y

    def read_raw_tile(self, tx, ty):
        pack = getattr(self, "tile_pack", None)
        if pack is not None and pack.is_file():
            return read_packed_tile(pack, tx, ty)
        return None

    @property
    def image(self):
        """整张全分辨率画布（约 200 MB），只给离线测试和工具用；运行时请用 original_crop 取局部。"""
        return self.original_crop(0, 0, SIZE, SIZE)

    def original_crop(self, left, top, right, bottom):
        import cv2
        import numpy as np
        crop = np.empty((bottom-top, right-left, 3), np.uint8)
        pack = getattr(self, "tile_pack", None)
        has_pack = pack is not None and pack.is_file()
        for ty in range(top//256, (bottom-1)//256+1):
            y = ty*256
            y1, y2 = max(top, y), min(bottom, y+256)
            for tx in range(left//256, (right-1)//256+1):
                x = tx*256
                x1, x2 = max(left, x), min(right, x+256)
                tile = read_packed_tile(pack, tx-16, ty-16) if has_pack else None
                if tile is None:
                    fallback = self.display[2][y//2:y//2+128, x//2:x//2+128]
                    tile = cv2.resize(fallback, (256, 256), interpolation=cv2.INTER_LINEAR)
                crop[y1-top:y2-top, x1-left:x2-left] = tile[y1-y:y2-y, x1-x:x2-x]
        return crop
