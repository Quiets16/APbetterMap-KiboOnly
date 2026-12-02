"""Developer helpers for fetching raw map tiles and POI data."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from time import monotonic
from urllib.error import HTTPError
from urllib.request import urlopen
from xml.etree import ElementTree

from PIL import Image

from bsm.mapdata import NATIVE, REGIONS, ROOT, TILE_REGIONS
from bsm.poi import FILES, decode_text, point_entries, valid_point

TILE_BASE = "https://wiki-dev-patch-oss.oss-cn-hangzhou.aliyuncs.com/res/ap/map"
POI_BASE = "https://promilia.wiki/interactive-map"
ICONS = ("kibo", "egg", "teleport-star")  # 只保留扫图与传送点用到的图标（首领用 boss.svg）
CELLS = sorted(((x, y) for y in range(-16, 16) for x in range(-16, 16)),
               key=lambda cell: (cell[0] + .5)**2 + (cell[1] + .5)**2)
REQUEST_GAP = .25
_request_lock = Lock()
_last_request = -float("inf")


def _tiles(root, region):
    for x, y in CELLS:
        yield (root / "tiles" / region / f"{x}_{y}.png",
               f"{TILE_BASE}/{region}/1.0/G/7/tile-{x}_{y}.png")


def _pois(root):
    for name, *_ in NATIVE.values():
        yield root / "native" / name, f"{POI_BASE}/native/{name}"
    for name in FILES.values():
        yield root / "poi" / name, f"{POI_BASE}/data/cn-3217420/{name}"
    for name in (*(f"{icon}.png" for icon in ICONS), "boss.svg"):
        yield root / "poi" / "icons" / name, f"{POI_BASE}/assets/game-map-icons/pins/{name}"


def _marker(path):
    return path.with_suffix(path.suffix + ".404")


def _valid(path, data):
    try:
        if path.suffix == ".404":
            return not data
        if path.suffix == ".js":
            points = point_entries(decode_text(data.decode("utf-8")))
            return all(isinstance(p, dict) and (p.get("markerType") == "spawner"
                       or valid_point(p)) for p in points)
        if path.suffix == ".svg":
            return ElementTree.fromstring(data).tag == "{http://www.w3.org/2000/svg}svg"
        with Image.open(BytesIO(data)) as image:
            if path.suffix == ".webp":
                size = next((size for name, size, _ in NATIVE.values() if path.name == name), 0)
                correct = image.format == "WEBP" and image.size == (size, size)
            elif path.parent.name == "icons":
                correct = image.format == "PNG" and max(image.size) == 81
            else:
                correct = image.format == "PNG" and image.size == (256, 256)
            if correct:
                image.load()
            return correct
    except (OSError, ValueError, SyntaxError, EOFError, ElementTree.ParseError,
            Image.DecompressionBombError, OverflowError):
        return False


def _present(path):
    try:
        return _valid(path, path.read_bytes())
    except OSError:
        return False


def _request_slot(stop_event):
    global _last_request
    with _request_lock:
        delay = max(0, _last_request + REQUEST_GAP - monotonic())
        if stop_event.wait(delay):
            return False
        _last_request = monotonic()
        return True


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    output = NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", suffix=".part",
                                delete=False)
    temporary = Path(output.name)
    try:
        with output:
            output.write(data)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _fetch(path, url, tile, stop_event):
    for attempt in range(3):
        if not _request_slot(stop_event):
            return 0
        try:
            with urlopen(url, timeout=20 if tile else 30) as response:
                data = response.read()
            if not stop_event.is_set() and not _valid(path, data):
                raise OSError(f"下载的地图素材无效：{path.name}")
        except (OSError, HTTPException) as error:
            if tile and isinstance(error, HTTPError) and error.code == 404:
                error.close()
                if not stop_event.is_set():
                    _write(_marker(path), b"")
                    if path.is_file() and not _present(path):
                        path.unlink(missing_ok=True)
                return 0
            if isinstance(error, HTTPError):
                error.close()
            if stop_event.is_set():
                return 0
            if attempt == 2:
                raise
        else:
            if not stop_event.is_set():
                _write(path, data)
                return 1
            return 0
    return 0


def download_all(progress, stop_event, *, root=ROOT / "maps", regions=TILE_REGIONS,
                 include_poi=True, tile_finished=None, tile_error=None):
    """Download missing map tiles and POI assets into root, returning written file count."""
    groups = {
        region: [(path, url) for path, url in _tiles(root, region)
                 if not _present(path) and (path.is_file() or not _present(_marker(path)))]
        for region in regions
    }
    pois = [(path, url) for path, url in _pois(root) if not _present(path)] if include_poi else []
    total = sum(map(len, groups.values())) + len(pois)
    done = new_files = 0
    lock = Lock()
    progress(done, total, "正在准备下载")

    def report(label):
        nonlocal done
        with lock:
            if not stop_event.is_set():
                done += 1
                progress(done, total, label)

    for region, jobs in groups.items():
        if stop_event.is_set():
            break
        remaining = iter(jobs)

        def fetch_tiles():
            count = 0
            while not stop_event.is_set():
                with lock:
                    job = next(remaining, None)
                if job is None:
                    break
                path, url = job
                try:
                    count += _fetch(path, url, True, stop_event)
                except Exception as error:
                    if tile_error is None:
                        stop_event.set()
                        raise
                    tile_error(region, path.stem, error)
                report(f"底图 · {REGIONS.get(region, region)}")
            return count

        count = 0
        if jobs:
            with ThreadPoolExecutor(max_workers=4) as pool:
                workers = [pool.submit(fetch_tiles) for _ in range(min(4, len(jobs)))]
                count = sum(worker.result() for worker in workers)
        new_files += count
        if tile_finished:
            tile_finished(region, count)

    for path, url in pois:
        if stop_event.is_set():
            break
        new_files += _fetch(path, url, False, stop_event)
        report("点位 · 星原档案室")
    return new_files
