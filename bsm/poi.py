"""扫图相关点位（奇波 / 首领 / 奇波蛋 / 传送点）的读取与可见范围索引。"""
import base64
from collections import defaultdict
from dataclasses import dataclass
import gzip
import json
import math
import logging
import re
import zlib

from .mapdata import NATIVE, ROOT, SIZE

FILES = {"xysg": "tc-100000.js", "fls": "tc-101000.js", "xll": "tc-200000.js"}
SLIM_FILES = {region: f"{region}.json" for region in FILES}
ICONS = ROOT / "maps" / "poi" / "icons"

KIBO_CATEGORIES = frozenset({"可捕捉奇波", "奇波候选出生位置"})
BOSS_CATEGORIES = frozenset({"地区首领"})
EGG_CATEGORIES = frozenset({"奇波蛋", "奇波蛋刷新候选"})
TELEPORT_CATEGORIES = frozenset({"传送设施", "传送点", "星脉节点"})
IGNORED_TELEPORT_NAMES = frozenset({"传送点"})
SWEEP_CATEGORIES = KIBO_CATEGORIES | BOSS_CATEGORIES | EGG_CATEGORIES | TELEPORT_CATEGORIES

# 图标、颜色、分类标签
GROUPS = (
    ("boss", "#B3261E", BOSS_CATEGORIES),
    ("teleport-star", "#1D5FA6", TELEPORT_CATEGORIES),
    ("kibo", "#A3366B", KIBO_CATEGORIES),
    ("egg", "#A3366B", EGG_CATEGORIES),
)
CATEGORIES = {label: (icon, color) for icon, color, labels in GROUPS for label in sorted(labels)}
FALLBACK = ("kibo", "#586577")
LANDMARKS = {"boss", "teleport-star"}
CELL = 256


@dataclass(frozen=True)
class Point:
    id: str
    name: str
    category: str
    x: float
    y: float


def decode(path):
    return decode_text(path.read_text(encoding="utf-8"))


def decode_text(text):
    match = re.search(r'"(H4sI[A-Za-z0-9+/=]+)"', text)
    if not match:
        raise ValueError("无法解析点位文件")
    try:
        return json.loads(gzip.decompress(base64.b64decode(match[1])))
    except (EOFError, zlib.error, RecursionError) as error:
        raise ValueError("点位文件解压失败") from error


def point_entries(payload):
    points = payload.get("points") if isinstance(payload, dict) else None
    if not isinstance(points, list):
        raise ValueError("点位文件缺少有效的 points 列表")
    return points


def valid_point(point):
    if not isinstance(point, dict):
        return False
    location = point.get("map")
    return (type(point.get("id")) in (str, int)
            and isinstance(point.get("categoryLabel"), str)
            and (point.get("displayName") is None or isinstance(point["displayName"], str))
            and isinstance(location, dict)
            and all(type(location.get(key)) in (int, float) and abs(location[key]) <= 1e9
                    for key in ("lng", "lat")))


def has_poi_file(region, root=None):
    base = (root or ROOT) / "maps" / "poi"
    return (base / SLIM_FILES[region]).is_file() or (base / FILES[region]).is_file()


def dump_slim_points(points):
    return json.dumps(
        {
            "v": 1,
            "points": [
                [p.id, p.name, p.category, round(p.x, 2), round(p.y, 2)]
                for p in points
            ],
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def keep_point(name, category):
    """判断是否保留该点位：仅保留扫图分类，并剔除名为「传送点」的无效占位点。"""
    if category not in SWEEP_CATEGORIES:
        return False
    if category in TELEPORT_CATEGORIES and str(name or "").strip() in IGNORED_TELEPORT_NAMES:
        return False
    return True


def _load_slim(path):
    payload = json.loads(path.read_text(encoding="utf-8"))
    entries = payload.get("points") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        raise ValueError("精简点位文件缺少有效的 points 列表")
    points = []
    for item in entries:
        if not isinstance(item, list) or len(item) != 5:
            raise ValueError("精简点位条目格式无效")
        pid, name, category, x, y = item
        cat = str(category)
        label = str(name or cat)
        if not keep_point(label, cat):
            continue
        points.append(Point(str(pid), label, cat, float(x), float(y)))
    return points


class POIIndex:
    def __init__(self, points):
        self.points = tuple(points)
        self.grid = defaultdict(list)
        for p in self.points:
            self.grid[math.floor(p.x/CELL), math.floor(p.y/CELL)].append(p)
        self.categories = sorted({p.category for p in self.points})

    @classmethod
    def load(cls, region):
        """优先读取精简 JSON 点位；不存在时回退至原始 tc-*.js 并仅保留扫图分类。"""
        poi_dir = ROOT / "maps" / "poi"
        slim_path = poi_dir / SLIM_FILES[region]
        if slim_path.is_file():
            return cls(_load_slim(slim_path))
        payload = decode(poi_dir / FILES[region])
        # 瓦片区域：8192 画布，y = 8192 - lat；整图区域：先按自身边长翻转，再平移到画布中央。
        _, height, offset = NATIVE.get(region, (None, SIZE, 0))
        points = []
        for p in point_entries(payload):
            if isinstance(p, dict) and p.get("markerType") == "spawner":
                continue
            if not valid_point(p):
                logging.warning("忽略区域 %s 的无效点位", region)
                continue
            category = p["categoryLabel"]
            label = p.get("displayName") or category
            if not keep_point(label, category):
                continue
            points.append(Point(str(p["id"]), label,
                                category, p["map"]["lng"] + offset,
                                height - p["map"]["lat"] + offset))
        return cls(points)

    def visible(self, center, zoom, width, height, selected=None, sweep_mask=None, mask_scale=4):
        x, y = center
        dx, dy = (width/2+12)/zoom, (height/2+12)/zoom
        candidates = []
        for ix in range(math.floor((x-dx)/CELL), math.floor((x+dx)/CELL)+1):
            for iy in range(math.floor((y-dy)/CELL), math.floor((y+dy)/CELL)+1):
                candidates.extend(self.grid.get((ix, iy), ()))
        occupied = set()
        ranked = []
        mh, mw = sweep_mask.shape[:2] if sweep_mask is not None else (0, 0)
        for p in candidates:
            if abs(p.x-x) > dx or abs(p.y-y) > dy:
                continue
            is_teleport = p.category in TELEPORT_CATEGORIES
            if sweep_mask is not None and not is_teleport:
                mx = max(0, min(mw - 1, round(p.x / mask_scale)))
                my = max(0, min(mh - 1, round(p.y / mask_scale)))
                if sweep_mask[my, mx]:
                    continue
            landmark = CATEGORIES.get(p.category, FALLBACK)[0] in LANDMARKS
            if p != selected and zoom < .25 and not landmark:
                continue
            # 排序只看固定优先级，不看离视图中心多远：移动时显示哪些点保持稳定，不会闪。
            ranked.append((p != selected, not landmark, p.category, p.id, p))
        if sweep_mask is not None and selected is not None and selected.category not in TELEPORT_CATEGORIES:
            mx = max(0, min(mw - 1, round(selected.x / mask_scale)))
            my = max(0, min(mh - 1, round(selected.y / mask_scale)))
            if sweep_mask[my, mx]:
                selected = None
        if selected and all(entry[-1] != selected for entry in ranked):
            if abs(selected.x-x) <= dx and abs(selected.y-y) <= dy:
                ranked.append((False, False, "", selected.id, selected))
        result = []
        spacing = 23 if zoom >= .25 else 28
        for *_, p in sorted(ranked, key=lambda entry: entry[:-1]):
            # 防重叠格子按地图绝对坐标划分（不随视图中心平移），同理避免闪烁。
            cell = (math.floor(p.x*zoom/spacing), math.floor(p.y*zoom/spacing))
            if cell not in occupied:
                result.append(p)
                occupied.add(cell)
                if len(result) == 400:
                    break
        return result


def direction(dx, dy):
    if not (dx or dy):
        return "当前位置"
    return ("北", "东北", "东", "东南", "南", "西南", "西", "西北")[
        round(math.atan2(dx, -dy)/(math.pi/4)) % 8]
