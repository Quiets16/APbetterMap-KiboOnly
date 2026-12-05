"""设置和北京时间日志。"""
from datetime import datetime, timedelta, timezone
import json
import logging
import math
from logging.handlers import RotatingFileHandler
import os
import platform
import re
import sys
import threading
from threading import Lock
import time

from . import fsutil
from .mapdata import REGIONS, ROOT

DEFAULTS = {"geometry": "980x760+80+60", "zoom": 1.0, "hz": 5, "region": "auto", "last_region": "xysg"}
PATH = ROOT / "config.json"
_SAVE_LOCK = Lock()
_HOOKS_INSTALLED = False
_ORIG_SYS_EXCEPTHOOK = None
_ORIG_THREAD_EXCEPTHOOK = None
_CORRUPT_LOGGED = set()


def read_settings(path=None, *, strict=False):
    """读不到/坏文件返回 {}；strict=True 时文件存在却暂时读不了（被杀毒软件/OneDrive 锁住）会抛 OSError，
    让调用方别拿空设置覆盖掉原文件。"""
    try:
        raw = json.loads((PATH if path is None else path).read_text(encoding="utf-8-sig"))
        return raw if isinstance(raw, dict) else {}
    except FileNotFoundError:
        return {}
    except OSError:
        if strict:
            raise
        return {}
    except (ValueError, RecursionError) as error:
        target = str(PATH if path is None else path)
        if target not in _CORRUPT_LOGGED:
            _CORRUPT_LOGGED.add(target)
            logging.warning("配置文件解析失败，已回退默认值: %s (%s)", target, error)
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


def _read_existing(retries=4, sleep=time.sleep):
    """读现有设置；文件在却被短暂锁住时退避重试，仍失败就抛 OSError——调用方放弃这次写入，
    绝不能拿空设置覆盖（会丢掉小地图校准等）。"""
    for attempt in range(retries):
        try:
            return read_settings(strict=True)
        except OSError:
            if attempt == retries - 1:
                raise
            sleep(.05 * 2**attempt)


def save(settings):
    with _SAVE_LOCK:
        stored = sanitize_settings(_read_existing())["calibration"]
        calibration = {**settings.get("calibration", {}), **stored}
        _write({**settings, "calibration": calibration})


def save_calibration(size, circle):
    with _SAVE_LOCK:
        settings = _read_existing()  # 读失败就放弃这次保存，不能用空设置覆盖
        if not isinstance(settings.get("calibration"), dict):
            settings["calibration"] = {}
        settings["calibration"][size] = list(circle)
        _write(settings)


def _write(settings):
    temporary = PATH.with_name(f"config.{os.getpid()}.tmp")
    try:
        temporary.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        fsutil.replace(temporary, PATH)
    finally:
        fsutil.discard(temporary)


class BeijingFormatter(logging.Formatter):
    def formatTime(self, record, datefmt=None):
        return datetime.fromtimestamp(record.created, timezone(timedelta(hours=8))).isoformat(
            sep=" ", timespec="milliseconds")


def setup_logging(console=False):
    directory = ROOT / "logs"
    directory.mkdir(exist_ok=True)
    handlers = [RotatingFileHandler(directory / "bsm.log", maxBytes=512_000, backupCount=3,
                                    encoding="utf-8")]
    if console:
        handlers.append(logging.StreamHandler())
    for handler in handlers:
        handler.setFormatter(BeijingFormatter("%(asctime)s %(levelname)s %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=handlers)


def install_exception_hooks():
    """挂载主线程与后台子线程未捕获异常钩子，避免任何未处理崩溃漏写日志。"""
    global _HOOKS_INSTALLED, _ORIG_SYS_EXCEPTHOOK, _ORIG_THREAD_EXCEPTHOOK
    if _HOOKS_INSTALLED:
        return
    _HOOKS_INSTALLED = True
    _ORIG_SYS_EXCEPTHOOK = sys.excepthook
    _ORIG_THREAD_EXCEPTHOOK = getattr(threading, "excepthook", None)

    def _sys_hook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            if _ORIG_SYS_EXCEPTHOOK is not None:
                _ORIG_SYS_EXCEPTHOOK(exc_type, exc_value, exc_tb)
            return
        logging.error("未捕获的主线程异常", exc_info=(exc_type, exc_value, exc_tb))
        if _ORIG_SYS_EXCEPTHOOK is not None:
            _ORIG_SYS_EXCEPTHOOK(exc_type, exc_value, exc_tb)

    def _thread_hook(args):
        if issubclass(args.exc_type, SystemExit):
            return
        tname = getattr(args.thread, "name", "unknown")
        logging.error(
            "后台线程 [%s] 未捕获异常", tname,
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )
        if _ORIG_THREAD_EXCEPTHOOK is not None:
            _ORIG_THREAD_EXCEPTHOOK(args)

    sys.excepthook = _sys_hook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _thread_hook


def log_environment_summary(version, settings=None, *, is_admin=False, target_window=None,
                            screen_size=None, dpi_scale=None):
    """启动时输出单行脱敏运行环境摘要，便于离线日志排障。"""
    mode = "frozen" if getattr(sys, "frozen", False) else "source"
    os_ver = f"{platform.system()} {platform.release()} ({platform.version()})"
    py_ver = platform.python_version()
    hz = settings.get("hz", "-") if isinstance(settings, dict) else "-"
    tw_mode = "manual" if isinstance(target_window, dict) else "auto"
    screen = str(screen_size) if screen_size else "-"
    dpi = f"{float(dpi_scale):.2f}" if isinstance(dpi_scale, (int, float)) else "-"
    logging.info(
        "启动环境: version=%s mode=%s admin=%s os=%s python=%s screen=%s dpi_scale=%s hz=%s target=%s",
        version, mode, bool(is_admin), os_ver, py_ver, screen, dpi, hz, tw_mode,
    )
