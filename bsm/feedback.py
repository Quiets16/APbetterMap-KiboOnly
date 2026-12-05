"""零运维错误日志脱敏、环境快照、附件诊断打包与 GitHub Issue 预填链接构建。"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
from urllib.parse import urlencode
import zipfile

from .version import VERSION

BEIJING = timezone(timedelta(hours=8))
ISSUES_NEW_URL = "https://github.com/Quiets16/APbetterMap-KiboOnly/issues/new"
AUTHOR_BILIBILI_URL = "https://space.bilibili.com/481344154"
AUTHOR_EMAIL = "1612170704@qq.com"

FEEDBACK_CATEGORIES = (
    "自动截图误判或漏截",
    "骑乘与自动按键",
    "闪退或运行报错",
    "功能建议 / 其他",
)

MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
MAX_TOTAL_ATTACHMENT_BYTES = 30 * 1024 * 1024
MAX_LOG_BYTES = 512 * 1024
MAX_ISSUE_URL_CHARS = 3800

_WIN_USER_BSLASH = re.compile(r"([A-Za-z]:\\Users\\)[^\\/\r\n\"'<>]+")
_WIN_USER_FSLASH = re.compile(r"([A-Za-z]:/Users/)[^/\r\n\"'<>]+")
_TOKEN_QUERY = re.compile(r"(?i)([?&]k=)[A-Za-z0-9_-]+")
_TOKEN_JSON = re.compile(r'(?i)("token"\s*:\s*")[^"]+(")')
_PRIVATE_IP = re.compile(
    r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3}"
    r"|169\.254\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b"
)


class FeedbackError(ValueError):
    """诊断打包或附件校验错误。"""


@dataclass(frozen=True)
class DiagnosticBundle:
    zip_path: Path
    summary_text: str
    issue_url: str
    attachment_count: int
    total_bytes: int


def sanitize_log_text(text):
    """脱敏运行日志与路径中的本机用户名、局域网令牌与内网 IP。"""
    if not text:
        return ""
    cleaned = _WIN_USER_BSLASH.sub(r"\1<USER>", str(text))
    cleaned = _WIN_USER_FSLASH.sub(r"\1<USER>", cleaned)
    cleaned = _TOKEN_QUERY.sub(r"\1<REDACTED>", cleaned)
    cleaned = _TOKEN_JSON.sub(r"\1<REDACTED>\2", cleaned)
    cleaned = _PRIVATE_IP.sub("<LAN_IP>", cleaned)
    return cleaned


def read_recent_sanitized_logs(root, max_bytes=MAX_LOG_BYTES):
    """读取最近轮转日志尾部并进行脱敏，不存在时返回空字符串。"""
    logs_dir = Path(root) / "logs"
    parts = []
    remaining = max(4096, int(max_bytes))
    for name in ("bsm.log", "bsm.log.1"):
        path = logs_dir / name
        if not path.is_file() or remaining <= 0:
            continue
        try:
            raw = path.read_bytes()
        except OSError:
            logging.warning("读取日志文件失败: %s", path, exc_info=True)
            continue
        if len(raw) > remaining:
            raw = raw[-remaining:]
        text = raw.decode("utf-8", errors="replace")
        parts.append(f"===== {name} =====\n{text}")
        remaining -= len(raw)
    if not parts:
        return ""
    parts.reverse()
    return sanitize_log_text("\n\n".join(parts))


def extract_error_excerpt(sanitized_log, *, max_lines=25, max_chars=1400):
    """从脱敏日志中提取最近警告/报错/堆栈片段，若无报错则取尾部若干行。"""
    if not sanitized_log:
        return "（暂无运行日志）"
    lines = [line for line in sanitized_log.splitlines() if line.strip()]
    error_indices = [
        idx for idx, line in enumerate(lines)
        if (" ERROR " in line or " WARNING " in line or "Traceback" in line or "Exception" in line)
    ]
    if error_indices:
        picked = []
        seen = set()
        for idx in error_indices[-8:]:
            for j in range(idx, min(len(lines), idx + 6)):
                if j not in seen:
                    seen.add(j)
                    picked.append(lines[j])
        excerpt_lines = picked[-max_lines:]
    else:
        excerpt_lines = lines[-min(12, max_lines):]
    text = "\n".join(excerpt_lines)
    if len(text) > max_chars:
        text = "...\n" + text[-(max_chars - 4):]
    return text


def collect_environment_snapshot(app_state=None):
    """收集脱敏的运行环境与关键开关摘要（不含个人路径、轨迹坐标或访问令牌）。"""
    now_bj = datetime.now(BEIJING).isoformat(sep=" ", timespec="seconds")
    info = {
        "app": "APbetterMap-KiboOnly",
        "version": VERSION,
        "timestamp_bj": now_bj,
        "frozen": bool(getattr(sys, "frozen", False)),
        "os": f"{platform.system()} {platform.release()} ({platform.version()})",
        "python": platform.python_version(),
    }
    if isinstance(app_state, dict):
        safe_keys = (
            "is_admin", "region", "mode", "theme", "dpi_scale",
            "sweep_enabled", "catch_screenshot", "auto_switch", "auto_sprint",
            "target_window_mode", "hotkeys", "last_status",
        )
        for key in safe_keys:
            if key in app_state:
                val = app_state[key]
                if isinstance(val, str):
                    val = sanitize_log_text(val)
                info[key] = val
    return info


def format_summary_text(category, description, env_info, error_excerpt="", bundle_name=""):
    """生成可直接复制到 Issue / 私信 / 邮件的精简脱敏反馈摘要。"""
    desc = (description or "").strip() or "（未填写文字描述）"
    lines = [
        f"【问题分类】{category}",
        f"【软件版本】v{env_info.get('version', VERSION)} ({'exe' if env_info.get('frozen') else 'source'})",
        f"【运行环境】{env_info.get('os', '-')}",
        f"【运行状态】admin={env_info.get('is_admin', '-')} | target={env_info.get('target_window_mode', '-')} | region={env_info.get('region', '-')}",
        "",
        "【问题描述】",
        desc,
    ]
    if bundle_name:
        lines.extend(["", f"【诊断附件】请将已生成的 `{bundle_name}` 拖入此处（已脱敏，含日志与所选截图）"])
    if error_excerpt:
        lines.extend(["", "【最近日志摘要】", "```text", error_excerpt, "```"])
    return "\n".join(lines)


def build_issue_url(category, description, env_info, error_excerpt="", bundle_name=""):
    """构造预填标题与脱敏摘要的 GitHub New Issue 链接，并确保总 URL 不超长。"""
    short_desc = (description or "").strip().splitlines()[0][:40] if (description or "").strip() else ""
    title = f"[{category}] v{env_info.get('version', VERSION)}" + (f" - {short_desc}" if short_desc else "")
    candidates = (
        (description, error_excerpt),
        (description, extract_error_excerpt(error_excerpt, max_lines=8, max_chars=400)),
        ((description or "")[:240], ""),
        ((description or "")[:80], ""),
        ("", ""),
    )
    url = ""
    for desc_part, excerpt_part in candidates:
        body = format_summary_text(
            category, desc_part, env_info, error_excerpt=excerpt_part, bundle_name=bundle_name,
        )
        url = f"{ISSUES_NEW_URL}?{urlencode({'title': title, 'body': body})}"
        if len(url) <= MAX_ISSUE_URL_CHARS:
            return url
    return url[:MAX_ISSUE_URL_CHARS]


def _safe_attachment_name(path, index):
    raw = re.sub(r'[\\/:*?"<>|]+', "_", Path(path).name).strip("._ ")
    if not raw:
        raw = f"file_{index}"
    return f"{index:02d}_{raw[:80]}"


def validate_attachments(attachments):
    """校验待打包的附件路径列表与体积限制，返回 [(Path, size), ...]。"""
    validated = []
    seen = set()
    total = 0
    for item in attachments or ():
        path = Path(item)
        try:
            resolved = path.resolve()
        except OSError as error:
            raise FeedbackError(f"无法访问附件路径：{path}") from error
        if resolved in seen:
            continue
        if not resolved.is_file():
            raise FeedbackError(f"附件不存在或不是文件：{path.name}")
        size = resolved.stat().st_size
        if size > MAX_ATTACHMENT_BYTES:
            raise FeedbackError(f"单个附件超过 10 MB 限制：{path.name}")
        total += size
        if total > MAX_TOTAL_ATTACHMENT_BYTES:
            raise FeedbackError("附件总大小超过 30 MB 限制，请减少附件数量")
        seen.add(resolved)
        validated.append((resolved, size))
    return validated


def build_diagnostic_bundle(root, *, category=FEEDBACK_CATEGORIES[0], description="", include_logs=True,
                            attachments=(), app_state=None):
    """生成脱敏诊断压缩包 logs/report-YYYYMMDD-HHMMSS.zip 及对应摘要与 GitHub Issue 链接。"""
    root_path = Path(root)
    logs_dir = root_path / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    valid_attachments = validate_attachments(attachments)
    env_info = collect_environment_snapshot(app_state)
    sanitized_log = read_recent_sanitized_logs(root_path) if include_logs else ""
    excerpt = extract_error_excerpt(sanitized_log) if include_logs else ""

    stamp = datetime.now(BEIJING).strftime("%Y%m%d-%H%M%S")
    zip_path = logs_dir / f"report-{stamp}.zip"
    counter = 1
    while zip_path.exists():
        zip_path = logs_dir / f"report-{stamp}-{counter}.zip"
        counter += 1

    summary_text = format_summary_text(
        category, description, env_info, error_excerpt=excerpt, bundle_name=zip_path.name,
    )
    issue_url = build_issue_url(
        category, description, env_info, error_excerpt=excerpt, bundle_name=zip_path.name,
    )

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("summary.txt", summary_text.encode("utf-8"))
        zf.writestr("env_info.json", json.dumps(env_info, ensure_ascii=False, indent=2).encode("utf-8"))
        if include_logs and sanitized_log:
            zf.writestr("bsm_sanitized.log", sanitized_log.encode("utf-8"))
        for idx, (att_path, _size) in enumerate(valid_attachments, 1):
            zf.write(att_path, arcname=f"attachments/{_safe_attachment_name(att_path, idx)}")

    total_bytes = zip_path.stat().st_size
    logging.info("已生成脱敏诊断反馈包: %s (logs=%s, attachments=%d, size=%d)",
                 zip_path.name, bool(include_logs), len(valid_attachments), total_bytes)
    return DiagnosticBundle(
        zip_path=zip_path,
        summary_text=summary_text,
        issue_url=issue_url,
        attachment_count=len(valid_attachments),
        total_bytes=total_bytes,
    )


def reveal_in_explorer(path):
    """在 Windows 资源管理器中打开并高亮选中生成的诊断压缩包。"""
    target = Path(path).resolve()
    if sys.platform == "win32":
        try:
            subprocess.Popen(["explorer.exe", f"/select,{target}"])
            return True
        except OSError:
            logging.warning("调用资源管理器定位诊断包失败: %s", target, exc_info=True)
    try:
        if hasattr(os, "startfile"):
            os.startfile(str(target.parent))
            return True
    except OSError:
        logging.warning("打开诊断包目录失败: %s", target.parent, exc_info=True)
    return False
