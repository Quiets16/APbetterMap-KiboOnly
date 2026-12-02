"""设置和北京时间日志。"""
from datetime import datetime, timedelta, timezone
import json
import logging
import math
from logging.handlers import RotatingFileHandler
import os
import re
from threading import Lock

from .mapdata import REGIONS, ROOT

DEFAULTS = {"geometry": "980x760+80+60", "zoom": 1.0, "hz": 5, "region": "auto", "last_region": "xysg"}
PATH = ROOT / "config.json"
_SAVE_LOCK = Lock()


def read_settings(path=None):
    try:
        raw = json.loads((PATH if path is None else path).read_text(encoding="utf-8-sig"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def valid_geometry(value):
    return isinstance(value, str) and bool(re.fullmatch(
        r"\d{1,8}x\d{1,8}[+-]-?\d{1,8}[+-]-?\d{1,8}", value.strip()))


def sanitize_settings(raw):
    settings = {**DEFAULTS, **raw}
    for key in ("last_region", "region"):
        value = settings[key]
        if not isinstance(value, str) or (value not in REGIONS and (key, value) != ("region", "auto")):
            settings[key] = DEFAULTS[key]
    if not isinstance(settings["geometry"], str):
        settings["geometry"] = DEFAULTS["geometry"]
    for key in ("zoom", "hz"):
        try:
            value = float(settings[key])
            settings[key] = value if math.isfinite(value) else DEFAULTS[key]
        except (ValueError, TypeError, OverflowError):
            settings[key] = DEFAULTS[key]
    if not isinstance(settings.get("calibration"), dict):
        settings["calibration"] = {}
    return settings


def load():
    return sanitize_settings(read_settings())


def save(settings):
    with _SAVE_LOCK:
        calibration = {**settings.get("calibration", {}), **load()["calibration"]}
        _write({**settings, "calibration": calibration})


def save_calibration(size, circle):
    with _SAVE_LOCK:
        settings = read_settings()
        if not isinstance(settings.get("calibration"), dict):
            settings["calibration"] = {}
        settings["calibration"][size] = list(circle)
        _write(settings)


def _write(settings):
    temporary = PATH.with_name(f"config.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(PATH)


class BeijingFormatter(logging.Formatter):
    def formatTime(self, record, datefmt=None):
        return datetime.fromtimestamp(record.created, timezone(timedelta(hours=8))).isoformat(
            sep=" ", timespec="milliseconds")


def setup_logging(console=False):
    directory = ROOT / "logs"
    directory.mkdir(exist_ok=True)
    handlers = [RotatingFileHandler(directory / "bsm.log", maxBytes=256_000, backupCount=2,
                                    encoding="utf-8")]
    if console:
        handlers.append(logging.StreamHandler())
    for handler in handlers:
        handler.setFormatter(BeijingFormatter("%(asctime)s %(levelname)s %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=handlers)
