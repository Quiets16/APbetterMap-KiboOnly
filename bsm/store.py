"""本地用户数据：原子保存、自动备份、损坏恢复、字段校验。"""
from datetime import datetime, timedelta, timezone
import json
import logging
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile

from . import fsutil
from .hotkey import (
    DEFAULT_LOCATE_KEY,
    DEFAULT_OVERLAY_KEY,
    DEFAULT_SWEEP_KEY,
    parse_ctrl_alt_hotkey,
    parse_hotkey,
)
from .mapdata import ROOT, SIZE
from .routes import clean_route_state, route_defaults

BEIJING = timezone(timedelta(hours=8))
_DAY_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}")
_SWEEP_MAX_POINTS = 20000


def _stamp():
    return datetime.now(BEIJING).strftime("%Y%m%d-%H%M%S")


def overlay_defaults():
    return {
        "x": 1.0, "y": 0.0, "w": 600, "h": 600,
        "desktop_x": None, "desktop_y": None,
        "opacity": .85, "zoom": .5,
        "exclude_capture": True, "hotkey_footer": True,
        "expanded_topmost": True,
        "teleport_auto_compact": True,
        "hotkey": DEFAULT_OVERLAY_KEY,
        "sweep_hotkey": DEFAULT_SWEEP_KEY,
        "locate_hotkey": DEFAULT_LOCATE_KEY,
        "auto_switch_hotkey": "",
        "auto_sprint_hotkey": "",
    }


def sweep_defaults():
    return {
        "enabled": False,
        "visible": True,
        "highlight_mask": False,
        "keep_swept_pins": False,
        "catch_screenshot": True,
        "auto_switch": False,
        "switch_interval": 2.8,
        "switch_keys": ["1", "2", "3"],
        "pause_switch_on_hold": True,
        "pause_switch_keys": ["space", "ctrl"],
        "auto_sprint": False,
        "day": "",
        "strokes": {},
        "catches": [],
        "special_spots": [],
    }


SIDEBAR_WIDTH_DEFAULT = 324
SIDEBAR_WIDTH_MIN = 260
SIDEBAR_WIDTH_MAX = 480


def defaults():
    return {"collapsed": False, "theme": "system", "sidebar_width": SIDEBAR_WIDTH_DEFAULT,
            "lan": {"enabled": False, "port": 8765}, "overlay": overlay_defaults(),
            # 每张地图分别记住缩放：{"main": {区域: 缩放}, "overlay": {区域: 缩放}}
            "zooms": {"main": {}, "overlay": {}},
            "sweep": sweep_defaults(),
            "routes": route_defaults(),
            "target_window": None,
            "update": {"ignored_version": ""}}


def _number(value):
    return ((type(value) is float and math.isfinite(value))
            or (type(value) is int and value.bit_length() <= 1023))


def _clean_sweep(raw):
    result = sweep_defaults()
    if not isinstance(raw, dict):
        return result
    for key in ("enabled", "visible", "highlight_mask", "keep_swept_pins", "catch_screenshot", "auto_switch",
                "auto_sprint", "pause_switch_on_hold"):
        if isinstance(raw.get(key), bool):
            result[key] = raw[key]
    interval = raw.get("switch_interval")
    if _number(interval):
        result["switch_interval"] = round(min(15.0, max(1.0, float(interval))), 1)
    hold_keys = raw.get("pause_switch_keys")
    if isinstance(hold_keys, list):
        kept_hold = []
        for k in hold_keys:
            if isinstance(k, str) and k in ("space", "ctrl", "shift", "alt", "tab") and k not in kept_hold:
                kept_hold.append(k)
        result["pause_switch_keys"] = kept_hold
    keys = raw.get("switch_keys")
    if isinstance(keys, list):
        kept_keys = []
        for k in keys:
            if isinstance(k, str) and k in ("1", "2", "3", "4") and k not in kept_keys:
                kept_keys.append(k)
        if kept_keys:
            result["switch_keys"] = kept_keys
    day = raw.get("day")
    if isinstance(day, str) and (_DAY_PATTERN.fullmatch(day) or day == ""):
        result["day"] = day
    strokes = raw.get("strokes")
    if isinstance(strokes, dict):
        cleaned = {}
        for region, reg_strokes in strokes.items():
            if not isinstance(region, str) or not isinstance(reg_strokes, list):
                continue
            kept_strokes = []
            total = 0
            for stroke in reg_strokes:
                if not isinstance(stroke, list):
                    continue
                kept_pts = []
                for pt in stroke:
                    if total >= _SWEEP_MAX_POINTS:
                        break
                    if (isinstance(pt, (list, tuple)) and len(pt) in (2, 3)
                            and _number(pt[0]) and _number(pt[1])):
                        px = round(min(float(SIZE), max(0.0, float(pt[0]))), 1)
                        py = round(min(float(SIZE), max(0.0, float(pt[1]))), 1)
                        if len(pt) == 3 and _number(pt[2]):
                            r_m = round(min(200.0, max(5.0, float(pt[2]))), 1)
                            kept_pts.append([px, py] if abs(r_m - 100.0) < 0.05 else [px, py, r_m])
                        else:
                            kept_pts.append([px, py])
                        total += 1
                if kept_pts:
                    kept_strokes.append(kept_pts)
                if total >= _SWEEP_MAX_POINTS:
                    break
            if kept_strokes:
                cleaned[region] = kept_strokes
        result["strokes"] = cleaned
    catches = raw.get("catches")
    if isinstance(catches, list):
        kept_catches = []
        for entry in catches[:200]:
            if not isinstance(entry, dict):
                continue
            cid = entry.get("id")
            ctime = entry.get("time")
            region = entry.get("region")
            x, y = entry.get("x"), entry.get("y")
            name = entry.get("name", "")
            prefix = entry.get("prefix", "")
            shiny = entry.get("shiny", False)
            source = entry.get("source", "auto")
            raw_image = entry.get("image", "")
            image = ""
            if isinstance(raw_image, str) and raw_image:
                p = PurePosixPath(raw_image.replace("\\", "/"))
                if not p.is_absolute() and ".." not in p.parts:
                    image = p.as_posix()[:200]
            if (isinstance(cid, str) and cid and isinstance(ctime, str)
                    and isinstance(region, str) and _number(x) and _number(y)
                    and isinstance(name, str) and prefix in ("", "异色", "星彩")
                    and isinstance(shiny, bool) and source in ("auto", "manual")):
                kept_catches.append({
                    "id": cid[:32],
                    "time": ctime[:16],
                    "region": region,
                    "x": round(min(float(SIZE), max(0.0, float(x))), 1),
                    "y": round(min(float(SIZE), max(0.0, float(y))), 1),
                    "name": name[:40],
                    "prefix": prefix,
                    "shiny": shiny,
                    "source": source,
                    "image": image,
                })
        result["catches"] = kept_catches
    special_spots = raw.get("special_spots")
    if isinstance(special_spots, list):
        kept_spots = []
        for entry in special_spots[:200]:
            if not isinstance(entry, dict):
                continue
            sid = entry.get("id")
            stime = entry.get("time")
            region = entry.get("region")
            x, y = entry.get("x"), entry.get("y")
            estimated = entry.get("estimated", False)
            if (isinstance(sid, str) and sid and isinstance(stime, str)
                    and isinstance(region, str) and _number(x) and _number(y)
                    and isinstance(estimated, bool)):
                kept_spots.append({
                    "id": sid[:32],
                    "time": stime[:16],
                    "region": region,
                    "x": round(min(float(SIZE), max(0.0, float(x))), 1),
                    "y": round(min(float(SIZE), max(0.0, float(y))), 1),
                    "estimated": estimated,
                })
        result["special_spots"] = kept_spots
    return result


def sanitize(raw):
    """把任意 JSON 内容整理成合法的用户数据；不合法的单项丢掉，不影响其他项。"""
    data = defaults()
    if not isinstance(raw, dict):
        return data
    if isinstance(raw.get("collapsed"), bool):
        data["collapsed"] = raw["collapsed"]
    if raw.get("theme") in ("system", "dark", "light"):
        data["theme"] = raw["theme"]
    sw = raw.get("sidebar_width")
    if _number(sw):
        data["sidebar_width"] = int(round(min(SIDEBAR_WIDTH_MAX, max(SIDEBAR_WIDTH_MIN, float(sw)))))
    lan = raw.get("lan")
    if isinstance(lan, dict):
        if isinstance(lan.get("enabled"), bool):
            data["lan"]["enabled"] = lan["enabled"]
        port = lan.get("port")
        if isinstance(port, int) and not isinstance(port, bool) and 1024 <= port <= 65535:
            data["lan"]["port"] = port
    overlay = raw.get("overlay")
    if isinstance(overlay, dict):
        target = data["overlay"]
        for key in ("exclude_capture", "hotkey_footer", "expanded_topmost", "teleport_auto_compact"):
            if isinstance(overlay.get(key), bool):
                target[key] = overlay[key]
        for key, low, high in (("x", 0, 1), ("y", 0, 1), ("opacity", .3, 1), ("zoom", .08, 5)):
            value = overlay.get(key)
            if _number(value):
                target[key] = float(min(high, max(low, value)))
        for key in ("w", "h"):
            value = overlay.get(key)
            if type(value) is int and value > 0:
                target[key] = min(600, max(160, value))
        for key in ("desktop_x", "desktop_y"):
            value = overlay.get(key)
            if _number(value):
                target[key] = int(round(min(10000, max(-10000, float(value)))))
        combo = parse_hotkey(overlay.get("hotkey"))
        if combo:
            target["hotkey"] = combo
        used = {target["hotkey"]}
        extra_keys = ("sweep_hotkey", "locate_hotkey", "auto_switch_hotkey", "auto_sprint_hotkey")
        # 优先保留/迁移用户显式配置过的快捷键，再补齐缺失项的默认值，避免新默认键顶掉旧自定义键
        for key in extra_keys:
            if key not in overlay:
                continue
            raw_combo = overlay.get(key)
            if raw_combo == "":
                target[key] = ""
            else:
                raw_parsed = parse_hotkey(raw_combo)
                if raw_parsed and raw_parsed in used:
                    target[key] = ""
                    continue
                combo = parse_ctrl_alt_hotkey(raw_combo)
                if combo and combo not in used:
                    target[key] = combo
                    used.add(combo)
                else:
                    target[key] = ""
        for key in extra_keys:
            if key in overlay:
                continue
            default_combo = target.get(key, "")
            if default_combo and default_combo not in used:
                used.add(default_combo)
            else:
                target[key] = ""
    zooms = raw.get("zooms")
    if isinstance(zooms, dict):
        for view in ("main", "overlay"):
            table = zooms.get(view)
            if isinstance(table, dict):
                data["zooms"][view] = {region: float(min(5, max(.08, value))) for region, value in table.items()
                                       if isinstance(region, str) and _number(value)}
    data["sweep"] = _clean_sweep(raw.get("sweep"))
    data["routes"] = clean_route_state(raw.get("routes"))
    tw = raw.get("target_window")
    if isinstance(tw, dict):
        exe_stem = tw.get("exe_stem")
        cls = tw.get("class")
        title = tw.get("title", "")
        if (isinstance(exe_stem, str) and exe_stem.strip()
                and isinstance(cls, str) and cls.strip()
                and isinstance(title, str)):
            data["target_window"] = {
                "exe_stem": exe_stem.strip()[:120],
                "class": cls.strip()[:120],
                "title": title.strip()[:200],
            }
    upd = raw.get("update")
    if isinstance(upd, dict):
        ignored = upd.get("ignored_version")
        if isinstance(ignored, str):
            data["update"]["ignored_version"] = ignored.strip()[:32]
    return data


def _read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _read_profile(path):
    raw = _read_json(path)
    if not isinstance(raw, dict):
        raise ValueError("存档格式不正确")
    return raw


class UserStore:
    def __init__(self, path=ROOT / "data" / "user.json"):
        self.path = Path(path)
        self.backup = self.path.with_name(self.path.name + ".bak")
        self.notice = ""  # 启动时若发生过恢复，这里给界面一句中文提示
        self.data = defaults()
        broken = None
        try:
            self.data = sanitize(_read_profile(self.path))
            return
        except FileNotFoundError:
            if not self.backup.is_file():
                return
        except (OSError, ValueError, RecursionError) as error:
            logging.warning("用户数据读取失败：%s", error)
            broken = self.path.with_name(f"{self.path.name}.broken-{_stamp()}")
            try:
                os.replace(self.path, broken)
            except OSError:
                broken = self.path
        detail = f"（坏文件：{broken.name}）" if broken else ""
        try:
            self.data = sanitize(_read_profile(self.backup))
        except (OSError, ValueError, RecursionError):
            self.notice = f"没有可用备份，已重新开始{detail}"
        else:
            self.notice = f"存档已从备份恢复{detail}"
            try:
                self._write_primary()
            except (OSError, ValueError):
                logging.exception("恢复的存档写入失败")
                self.notice += "，写回失败"
        logging.warning(self.notice)

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # 先把上一份完好的存档留作备份，再原子替换。
        if self.path.exists():
            # 备份也先写到临时文件再替换：中途断电/被杀不会把上一份好的备份写坏。
            staging = self.backup.with_name(f"{self.backup.name}.{os.getpid()}.tmp")
            try:
                _read_profile(self.path)
                shutil.copyfile(self.path, staging)  # 不复制只读等属性
                fsutil.replace(staging, self.backup)
            except (OSError, ValueError, RecursionError):
                logging.warning("保存用户数据备份失败，将继续写入主存档", exc_info=True)
            finally:
                fsutil.discard(staging)
        self._write_primary()

    def _write_primary(self):
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                             delete=False) as output:
                temporary = Path(output.name)
                json.dump(self.data, output, ensure_ascii=False, indent=2)
                output.flush()
                os.fsync(output.fileno())
            fsutil.replace(temporary, self.path)
        finally:
            if temporary is not None:
                fsutil.discard(temporary)
