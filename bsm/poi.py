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

from .mapdata import REGIONS, ROOT, SIZE

FILES = {"xysg": "tc-100000.js", "fls": "tc-101000.js"}
SLIM_FILES = {region: f"{region}.json" for region in FILES}
ICONS = ROOT / "maps" / "poi" / "icons"

KIBO_CATEGORIES = frozenset({"可捕捉奇波", "奇波候选出生位置"})
BOSS_CATEGORIES = frozenset({"地区首领"})
EGG_CATEGORIES = frozenset({"奇波蛋", "奇波蛋刷新候选"})
TELEPORT_CATEGORIES = frozenset({"传送设施", "传送点", "星脉节点"})
IGNORED_TELEPORT_NAMES = frozenset({"传送点", "新芽山谷"})
TELEPORTABLE_BOSS_NAMES = frozenset({
    "怯影之翼", "森彩灵蝶", "铁鬃霸主", "巨刺凶鸟", "角斗蜥", "炎鬃霸主",
})
SWEEP_CATEGORIES = KIBO_CATEGORIES | BOSS_CATEGORIES | EGG_CATEGORIES | TELEPORT_CATEGORIES
SEARCH_TARGET_CATEGORIES = KIBO_CATEGORIES | BOSS_CATEGORIES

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


def point_map_action(point):
    """返回地图点击该点位支持的游戏内联动动作：'teleport' | 'track' | None。"""
    if point is None:
        return None
    cat = getattr(point, "category", None)
    name = str(getattr(point, "name", "") or "").strip()
    if cat in TELEPORT_CATEGORIES:
        return "teleport"
    if cat in BOSS_CATEGORIES:
        return "teleport" if name in TELEPORTABLE_BOSS_NAMES else "track"
    return None


def is_teleport_point(point):
    """判断点位是否支持直接自动传送（传送节点或指定可传送地区首领）。"""
    return point_map_action(point) == "teleport"


def is_map_action_point(point):
    """判断点位在地图上是否支持自动传送或自动追踪联动。"""
    return point_map_action(point) is not None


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
                                category, p["map"]["lng"],
                                SIZE - p["map"]["lat"]))
        return cls(points)

    def visible(self, center, zoom, width, height, selected=None, sweep_mask=None, mask_scale=4, force_show=None):
        x, y = center
        dx, dy = (width/2+12)/zoom, (height/2+12)/zoom
        forced = set()
        if force_show:
            for item in force_show:
                forced.add(item.id if isinstance(item, Point) else str(item))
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
            is_forced = p.id in forced
            if sweep_mask is not None and not is_teleport and not is_forced:
                mx = max(0, min(mw - 1, round(p.x / mask_scale)))
                my = max(0, min(mh - 1, round(p.y / mask_scale)))
                if sweep_mask[my, mx]:
                    continue
            landmark = CATEGORIES.get(p.category, FALLBACK)[0] in LANDMARKS
            if p != selected and not is_forced and zoom < .25 and not landmark:
                continue
            # 排序只看固定优先级，不看离视图中心多远：移动时显示哪些点保持稳定，不会闪。
            ranked.append((p != selected, not is_forced, not landmark, p.category, p.id, p))
        if (sweep_mask is not None and selected is not None
                and selected.category not in TELEPORT_CATEGORIES
                and selected.id not in forced):
            mx = max(0, min(mw - 1, round(selected.x / mask_scale)))
            my = max(0, min(mh - 1, round(selected.y / mask_scale)))
            if sweep_mask[my, mx]:
                selected = None
        if selected and all(entry[-1] != selected for entry in ranked):
            if abs(selected.x-x) <= dx and abs(selected.y-y) <= dy:
                ranked.append((False, False, False, "", selected.id, selected))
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


def filter_target_points(pois_by_region, current_region, sweep=None, query="", *,
                         show_covered=False, origin=None, mask_scale=4, region_names=None):
    """按关键词与已覆盖开关筛选奇波与首领点位。

    - query 为空时仅列出 current_region；
    - query 非空时支持多词 AND 与「、」混刷拆分，并跨区域搜索（当前区域优先）；
    - 返回 (items, hidden_covered_count, current_region_matches)，
      其中 items 元素为 (region, point, covered)。
    """
    names_map = REGIONS if region_names is None else region_names
    norm_query = str(query or "").strip().casefold()
    tokens = [tok for tok in norm_query.split() if tok]
    if not tokens:
        ordered_regions = [current_region] if current_region in pois_by_region else []
    else:
        ordered_regions = []
        if current_region in pois_by_region:
            ordered_regions.append(current_region)
        for reg in names_map:
            if reg in pois_by_region and reg not in ordered_regions:
                ordered_regions.append(reg)
        for reg in pois_by_region:
            if reg not in ordered_regions:
                ordered_regions.append(reg)

    scored = []
    hidden_covered = 0
    for reg in ordered_regions:
        index = pois_by_region.get(reg)
        if not index:
            continue
        mask = sweep.mask(reg) if sweep is not None else None
        mh, mw = mask.shape[:2] if mask is not None else (0, 0)
        reg_label = str(names_map.get(reg, reg)).casefold()
        is_current = reg == current_region
        for p in index.points:
            if p.category not in SEARCH_TARGET_CATEGORIES:
                continue
            if tokens:
                name_low = p.name.casefold()
                haystack = f"{name_low} {p.category.casefold()} {reg_label} {str(reg).casefold()}"
                if not all(tok in haystack for tok in tokens):
                    continue
                parts = [part.strip() for part in name_low.split("、") if part.strip()]
                if any(part == norm_query for part in parts):
                    match_rank = 0
                elif any(part.startswith(norm_query) for part in parts):
                    match_rank = 1
                elif norm_query in name_low or all(tok in name_low for tok in tokens):
                    match_rank = 2
                else:
                    match_rank = 3
            else:
                match_rank = 0

            if mask is None:
                covered = False
            else:
                mx = max(0, min(mw - 1, round(p.x / mask_scale)))
                my = max(0, min(mh - 1, round(p.y / mask_scale)))
                covered = bool(mask[my, mx])

            if covered and not show_covered:
                hidden_covered += 1
                continue

            dist = (math.hypot(p.x - origin[0], p.y - origin[1])
                    if (is_current and origin is not None) else 0.0)
            if not tokens:
                key = (covered, dist, p.category != "地区首领", p.category, p.id)
            else:
                key = (not is_current, covered, match_rank, dist, p.category != "地区首领", p.name, p.id)
            scored.append((key, reg, p, covered))

    scored.sort(key=lambda entry: entry[0])
    items = [(reg, p, covered) for _, reg, p, covered in scored]
    current_matches = tuple(p for reg, p, _ in items if reg == current_region)
    return items, hidden_covered, current_matches


def direction(dx, dy):
    if not (dx or dy):
        return "当前位置"
    return ("北", "东北", "东", "东南", "南", "西南", "西", "西北")[
        round(math.atan2(dx, -dy)/(math.pi/4)) % 8]
