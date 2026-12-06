"""GitHub Releases 更新检查、发布包校验下载与安全一键解压覆盖。"""
from dataclasses import dataclass
import logging
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import zipfile

from . import fsutil
from .net import DownloadCancelled, NetworkError, http_download_file, http_get_json
from .version import VERSION

REPO_SLUG = "Quiets16/APbetterMap-KiboOnly"
GITHUB_RELEASE_API = f"https://api.github.com/repos/{REPO_SLUG}/releases/latest"
GITHUB_RELEASES_URL = f"https://github.com/{REPO_SLUG}/releases"
CLOUD_DRIVE_URL = "https://yun.139.com/shareweb/#/w/i/2yA8S68giTw2r"
DEFAULT_EXE_NAME = "APbetterMap-KiboOnly.exe"
PROTECTED_TOP_ENTRIES = ("data", "config.json", "logs", "updates")

_VERSION_NUMS = re.compile(r"\d+")


class UpdateError(RuntimeError):
    """更新检查、校验或覆盖流程错误。"""


@dataclass(frozen=True)
class ReleaseInfo:
    tag: str
    version: str
    name: str
    body: str
    html_url: str
    asset_name: str = ""
    download_url: str = ""
    asset_size: int = 0
    published_at: str = ""


def parse_version(text):
    """将版本号（如 v1.3 / 1.2.1 / v1.4.0-rc1）解析为可比较的整数元组。"""
    raw = str(text or "").strip().lstrip("vV")
    nums = [int(part) for part in _VERSION_NUMS.findall(raw.split("-", 1)[0])]
    return tuple(nums) if nums else (0,)


def is_newer_version(remote_tag, local_version=VERSION):
    """语义化比较远程版本是否高于本地版本（自动对齐长度，例如 1.3 == 1.3.0，1.3.1 > 1.3）。"""
    r = list(parse_version(remote_tag))
    l = list(parse_version(local_version))
    width = max(len(r), len(l))
    r.extend([0] * (width - len(r)))
    l.extend([0] * (width - len(l)))
    return tuple(r) > tuple(l)


def parse_release_payload(payload):
    """将 GitHub Releases API JSON 解析为 ReleaseInfo。"""
    if not isinstance(payload, dict):
        raise UpdateError("更新信息格式无效")
    tag = str(payload.get("tag_name") or "").strip()
    if not tag:
        raise UpdateError("未在发布信息中找到版本号")
    name = str(payload.get("name") or tag).strip()
    body = str(payload.get("body") or "").strip()
    html_url = str(payload.get("html_url") or GITHUB_RELEASES_URL).strip()
    published_at = str(payload.get("published_at") or "").strip()
    assets = payload.get("assets") if isinstance(payload.get("assets"), list) else []

    picked = None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        aname = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if not aname.lower().endswith(".zip") or not url:
            continue
        if "win64" in aname.lower():
            picked = asset
            break
        if picked is None:
            picked = asset

    return ReleaseInfo(
        tag=tag,
        version=tag.lstrip("vV"),
        name=name,
        body=body,
        html_url=html_url,
        asset_name=str(picked.get("name") or "") if picked else "",
        download_url=str(picked.get("browser_download_url") or "") if picked else "",
        asset_size=int(picked.get("size") or 0) if picked else 0,
        published_at=published_at,
    )


def check_latest_release(*, fetcher=None, timeout=10.0):
    """查询 GitHub 最新 Release；网络/解析失败抛出 NetworkError/UpdateError。"""
    headers = {"Accept": "application/vnd.github+json"}
    if fetcher is not None:
        payload = fetcher(GITHUB_RELEASE_API, headers=headers, timeout=timeout)
    else:
        payload = http_get_json(GITHUB_RELEASE_API, headers=headers, timeout=timeout)
    release = parse_release_payload(payload)
    logging.info("检查更新成功: current=%s latest=%s asset=%s",
                 VERSION, release.tag, release.asset_name or "-")
    return release


def _clean_zip_entry(name):
    """校验 ZIP 成员路径，阻止绝对路径、盘符和 .. 路径穿越。"""
    norm = str(name or "").replace("\\", "/")
    if not norm or norm.startswith("/") or ":" in norm.split("/", 1)[0]:
        raise UpdateError(f"更新包包含非法路径: {name}")
    parts = PurePosixPath(norm).parts
    if any(part in ("..", "") for part in parts):
        raise UpdateError(f"更新包存在路径穿越风险: {name}")
    return parts


def validate_update_zip(zip_path, exe_name=DEFAULT_EXE_NAME, *, verify_crc=False):
    """校验下载的更新压缩包完整性与目录布局，返回需要剥离的单层顶层目录前缀（如 'APbetterMap-KiboOnly' 或 ''）。"""
    path = Path(zip_path)
    if not path.is_file():
        raise UpdateError(f"更新压缩包不存在: {path}")
    try:
        with zipfile.ZipFile(path, "r") as zf:
            infos = zf.infolist()
            if not infos:
                raise UpdateError("更新压缩包为空")
            file_parts = []
            for info in infos:
                parts = _clean_zip_entry(info.filename)
                if not info.is_dir():
                    file_parts.append(parts)
            if not file_parts:
                raise UpdateError("更新压缩包中没有有效文件")
            if verify_crc:
                bad = zf.testzip()
                if bad is not None:
                    raise UpdateError(f"更新压缩包内容损坏 ({bad})，请重新下载")
    except zipfile.BadZipFile as error:
        raise UpdateError("更新压缩包已损坏，请重新下载") from error

    exe_lower = exe_name.lower()
    if any(len(parts) == 1 and parts[0].lower() == exe_lower for parts in file_parts):
        return ""
    top_dirs = {parts[0] for parts in file_parts}
    if len(top_dirs) == 1:
        prefix = next(iter(top_dirs))
        if any(len(parts) == 2 and parts[1].lower() == exe_lower for parts in file_parts):
            return prefix
    raise UpdateError(f"更新压缩包内未找到主程序 {exe_name}")


def release_zip_filename(release):
    """生成发布压缩包在本地 updates/ 目录下的安全文件名。"""
    safe_name = re.sub(r'[\\/:*?"<>|\s]+', "_", release.asset_name or f"APbetterMap-KiboOnly-{release.tag}.zip")
    if not safe_name.lower().endswith(".zip"):
        safe_name += ".zip"
    return safe_name


def _cleanup_stale_partials(target_dir, keep_part_name):
    keep_meta = f"{keep_part_name}.meta"
    try:
        for entry in Path(target_dir).iterdir():
            name = entry.name
            if not entry.is_file():
                continue
            if name.endswith(".tmp") or (
                (name.endswith(".part") or name.endswith(".part.meta"))
                and name not in (keep_part_name, keep_meta)
            ):
                fsutil.discard(entry)
    except OSError:
        pass


def download_release_zip(
    release,
    target_dir,
    *,
    progress_cb=None,
    cancel_event=None,
    downloader=None,
    status_cb=None,
):
    """下载并校验发布压缩包，支持跨重试断点续传与已校验本地包复用，返回最终保存路径。"""
    if not release.download_url:
        raise UpdateError("该版本未提供可直接下载的压缩包，请前往发布页手动下载")
    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_name = release_zip_filename(release)
    final_path = target_dir / safe_name
    part_path = target_dir / f"{safe_name}.part"
    meta_path = target_dir / f"{safe_name}.part.meta"
    _cleanup_stale_partials(target_dir, part_path.name)

    if downloader is None and final_path.is_file():
        try:
            existing_size = final_path.stat().st_size
            size_ok = (not release.asset_size) or (existing_size == int(release.asset_size))
            if size_ok:
                if status_cb is not None:
                    status_cb("检测到本地已下载更新包，正在校验…")
                validate_update_zip(final_path, verify_crc=True)
                if progress_cb is not None:
                    progress_cb(existing_size, existing_size)
                logging.info("复用已校验的本地更新包: %s (%d bytes)", final_path, existing_size)
                return final_path
        except (UpdateError, OSError):
            fsutil.discard(final_path)

    logging.info("开始下载更新包: %s -> %s", release.download_url, final_path)
    try:
        if downloader is not None:
            downloader(
                release.download_url, part_path,
                progress_cb=progress_cb, cancel_event=cancel_event,
            )
        else:
            http_download_file(
                release.download_url,
                part_path,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
                expected_size=release.asset_size or None,
                status_cb=status_cb,
            )
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelled("用户取消下载")
        if downloader is None and release.asset_size and part_path.is_file():
            got_size = part_path.stat().st_size
            if got_size != int(release.asset_size):
                raise UpdateError(f"更新压缩包大小不完整 ({got_size}/{release.asset_size})，请重新下载")
        if status_cb is not None:
            status_cb("下载完成，正在校验压缩包完整性…")
        validate_update_zip(part_path, verify_crc=True)
        fsutil.replace(part_path, final_path)
        fsutil.discard(meta_path)
        logging.info("更新包下载并校验完成: %s (%d bytes)", final_path, final_path.stat().st_size)
        return final_path
    except UpdateError:
        fsutil.discard(part_path)
        fsutil.discard(meta_path)
        raise
    except Exception:
        # 仅在存在有效断点元数据时保留 .part 以供下次续传，否则清理空/残留临时文件
        keep_partial = (
            downloader is None
            and meta_path.is_file()
            and part_path.is_file()
            and part_path.stat().st_size > 0
        )
        if not keep_partial:
            fsutil.discard(part_path)
            fsutil.discard(meta_path)
        raise


def extract_update_staging(zip_path, staging_dir, exe_name=DEFAULT_EXE_NAME):
    """将更新包安全解压至 staging_dir，并自动剥离单层顶层目录使主程序位于 staging_dir 根下。"""
    prefix = validate_update_zip(zip_path, exe_name=exe_name)
    staging = Path(staging_dir)
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True, exist_ok=True)
    resolved_staging = staging.resolve()

    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            parts = _clean_zip_entry(info.filename)
            rel_parts = parts[1:] if (prefix and parts[0] == prefix) else parts
            if not rel_parts or info.is_dir():
                continue
            dest = (resolved_staging.joinpath(*rel_parts)).resolve()
            if resolved_staging not in dest.parents and dest != resolved_staging:
                raise UpdateError(f"更新包解压路径越界: {info.filename}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, dest.open("wb") as dst:
                shutil.copyfileobj(src, dst, length=65536)

    if not (resolved_staging / exe_name).is_file():
        raise UpdateError(f"解压后缺少主程序 {exe_name}")
    return resolved_staging


def _ps_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def build_overwrite_script(staging_dir, app_root, current_pid, exe_name=DEFAULT_EXE_NAME):
    """生成用于等待主进程退出、保留用户数据安全覆盖并重启新版的 PowerShell 5.1 脚本。"""
    protected_list = ", ".join(_ps_quote(name) for name in PROTECTED_TOP_ENTRIES)
    resolved_staging = Path(staging_dir).resolve()
    resolved_root = Path(app_root).resolve()
    log_path = resolved_staging.parent / "apply_update.log"
    return f"""$ErrorActionPreference = 'Stop'
$targetPid = {int(current_pid)}
$staging = {_ps_quote(resolved_staging)}
$appRoot = {_ps_quote(resolved_root)}
$exeName = {_ps_quote(exe_name)}
$logFile = {_ps_quote(log_path)}
$protected = @({protected_list})

function Write-UpdLog([string]$msg) {{
    try {{
        $ts = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss.fff')
        Add-Content -LiteralPath $logFile -Value "[$ts] $msg" -Encoding UTF8
    }} catch {{}}
}}

function Invoke-WithRetry([scriptblock]$action, [int]$maxTries = 15, [int]$delayMs = 300) {{
    for ($try = 0; $try -lt $maxTries; $try++) {{
        try {{
            & $action
            return
        }} catch {{
            if ($try -eq ($maxTries - 1)) {{ throw }}
            Start-Sleep -Milliseconds $delayMs
        }}
    }}
}}

function Copy-FileWithRetry([string]$src, [string]$dst) {{
    $parent = Split-Path -Parent $dst
    if ($parent -and -not (Test-Path -LiteralPath $parent)) {{
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }}
    Invoke-WithRetry {{ Copy-Item -LiteralPath $src -Destination $dst -Force }}
}}

Write-UpdLog "开始执行覆盖更新: pid=$targetPid staging=$staging appRoot=$appRoot"

for ($i = 0; $i -lt 80; $i++) {{
    if (-not (Get-Process -Id $targetPid -ErrorAction SilentlyContinue)) {{ break }}
    Start-Sleep -Milliseconds 250
}}
Start-Sleep -Milliseconds 300

$newInternal = Join-Path $staging '_internal'
$curInternal = Join-Path $appRoot '_internal'
$bakInternal = Join-Path $appRoot '_internal.old'
$swappedInternal = $false

try {{
    if (Test-Path -LiteralPath $newInternal) {{
        if (Test-Path -LiteralPath $bakInternal) {{
            Invoke-WithRetry {{ Remove-Item -LiteralPath $bakInternal -Recurse -Force }}
        }}
        if (Test-Path -LiteralPath $curInternal) {{
            Invoke-WithRetry {{ Move-Item -LiteralPath $curInternal -Destination $bakInternal -Force }}
        }}
        Invoke-WithRetry {{ Move-Item -LiteralPath $newInternal -Destination $curInternal -Force }}
        $swappedInternal = $true
        Write-UpdLog "已原子替换 _internal 目录"
    }}
    Get-ChildItem -LiteralPath $staging -Force | ForEach-Object {{
        if ($_.Name -eq '_internal' -or $protected -contains $_.Name) {{ return }}
        if ($_.PSIsContainer) {{
            $baseDir = $_.FullName
            $destDir = Join-Path $appRoot $_.Name
            if (-not (Test-Path -LiteralPath $destDir)) {{
                New-Item -ItemType Directory -Path $destDir -Force | Out-Null
            }}
            Get-ChildItem -LiteralPath $baseDir -Recurse -File -Force | ForEach-Object {{
                $rel = $_.FullName.Substring($baseDir.Length).TrimStart('\\', '/')
                Copy-FileWithRetry $_.FullName (Join-Path $destDir $rel)
            }}
        }} else {{
            Copy-FileWithRetry $_.FullName (Join-Path $appRoot $_.Name)
        }}
    }}
    if (Test-Path -LiteralPath $bakInternal) {{
        Remove-Item -LiteralPath $bakInternal -Recurse -Force -ErrorAction SilentlyContinue
    }}
    Write-UpdLog "文件覆盖完成"
}} catch {{
    Write-UpdLog "覆盖失败，准备回滚: $($_.Exception.Message)"
    if ($swappedInternal -and (Test-Path -LiteralPath $bakInternal)) {{
        if (Test-Path -LiteralPath $curInternal) {{
            Remove-Item -LiteralPath $curInternal -Recurse -Force -ErrorAction SilentlyContinue
        }}
        Invoke-WithRetry {{ Move-Item -LiteralPath $bakInternal -Destination $curInternal -Force }} 6 300
        Write-UpdLog "已回滚 _internal 目录"
    }}
    exit 1
}}

Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
$exePath = Join-Path $appRoot $exeName
if (Test-Path -LiteralPath $exePath) {{
    Write-UpdLog "重启新版主程序: $exePath"
    Start-Process -FilePath $exePath -ArgumentList '--wait-single' -WorkingDirectory $appRoot
}}
Remove-Item -LiteralPath $MyInvocation.MyCommand.Path -Force -ErrorAction SilentlyContinue
"""


def launch_overwrite_updater(zip_path, app_root, current_pid=None, *,
                             exe_name=DEFAULT_EXE_NAME, frozen=None):
    """解压更新包并启动独立后台替换脚本（仅打包态允许执行，绝不覆盖源码仓库）。"""
    is_frozen = getattr(sys, "frozen", False) if frozen is None else bool(frozen)
    if not is_frozen:
        raise UpdateError("当前为源码运行模式，不支持一键自覆盖更新，请直接手动查看或覆盖发布包。")
    if sys.platform != "win32":
        raise UpdateError("一键解压覆盖更新仅支持 Windows 系统")

    root = Path(app_root).resolve()
    updates_dir = root / "updates"
    staging = extract_update_staging(zip_path, updates_dir / "staging", exe_name=exe_name)
    pid = os.getpid() if current_pid is None else int(current_pid)
    script_path = updates_dir / "apply_update.ps1"
    # Windows PowerShell 5.1 需要 UTF-8 BOM 才能正确解析含中文路径的脚本
    script_path.write_text(
        build_overwrite_script(staging, root, pid, exe_name=exe_name),
        encoding="utf-8-sig",
    )
    # 不可与 DETACHED_PROCESS 同时使用：Windows 11 下 DETACHED_PROCESS 会导致 powershell.exe 静默退出不执行脚本
    flags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    )
    subprocess.Popen(
        [
            "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-WindowStyle", "Hidden", "-File", str(script_path),
        ],
        cwd=str(updates_dir),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )
    logging.info("已启动一键解压覆盖更新脚本: script=%s zip=%s", script_path, zip_path)
    return script_path
