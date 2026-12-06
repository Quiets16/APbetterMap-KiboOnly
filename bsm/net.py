"""Windows 原生 WinHTTP HTTPS 客户端（零外部 SSL 依赖，自动适配系统代理，支持分段断点续传）。"""
from concurrent.futures import ThreadPoolExecutor, as_completed
import ctypes as c
from ctypes import wintypes as w
from dataclasses import dataclass
import json
import logging
from pathlib import Path
import re
import sys
from threading import Event, Lock, Thread
import time
from urllib.parse import urlsplit

from . import fsutil
from .version import VERSION

USER_AGENT = f"APbetterMap-KiboOnly/{VERSION}"

WINHTTP_ACCESS_TYPE_DEFAULT_PROXY = 0
WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY = 4
WINHTTP_FLAG_SECURE = 0x00800000
WINHTTP_OPTION_URL = 34
WINHTTP_OPTION_REDIRECT_POLICY = 88
WINHTTP_OPTION_REDIRECT_POLICY_ALWAYS = 2
WINHTTP_OPTION_ENABLE_HTTP_PROTOCOL = 133
WINHTTP_PROTOCOL_FLAG_HTTP2 = 0x1
WINHTTP_ADDREQ_FLAG_ADD = 0x20000000
WINHTTP_ADDREQ_FLAG_REPLACE = 0x80000000
WINHTTP_QUERY_CONTENT_LENGTH = 5
WINHTTP_QUERY_STATUS_CODE = 19
WINHTTP_QUERY_RAW_HEADERS_CRLF = 22
WINHTTP_QUERY_FLAG_NUMBER = 0x20000000

_ERROR_INSUFFICIENT_BUFFER = 122
_RETRYABLE_WINHTTP_ERRORS = frozenset({
    12002,  # ERROR_WINHTTP_TIMEOUT
    12007,  # ERROR_WINHTTP_NAME_NOT_RESOLVED
    12029,  # ERROR_WINHTTP_CANNOT_CONNECT
    12030,  # ERROR_WINHTTP_CONNECTION_ERROR
    12031,  # ERROR_WINHTTP_CONNECTION_RESET
    12032,  # ERROR_WINHTTP_RESEND_REQUEST
    12152,  # ERROR_WINHTTP_INVALID_SERVER_RESPONSE
    12175,  # ERROR_WINHTTP_SECURE_FAILURE (transient TLS reset)
})
_RETRYABLE_HTTP_STATUS = frozenset({408, 429, 500, 502, 503, 504})

_CHUNK_SIZE = 65536
_DEFAULT_SEGMENT_BYTES = 4 * 1024 * 1024
_DEFAULT_WORKERS = 4
_DEFAULT_MAX_RETRIES = 6
_STALL_MIN_BPS = 4096
_STALL_WINDOW_SEC = 12.0

_CONTENT_RANGE_RE = re.compile(r"(?i)^bytes\s+(?:(\d+)-(\d+)|\*)/(?:(\d+)|\*)$")


class NetworkError(OSError):
    """网络请求或下载失败异常。"""

    def __init__(self, message, *, code=None, status=None, retryable=False):
        super().__init__(message)
        self.code = code
        self.status = status
        self.retryable = bool(retryable)


class DownloadCancelled(NetworkError):
    """用户主动取消下载。"""


class _FallbackToSingleStream(Exception):
    """分段下载期间检测到服务端不再支持 Range 或文件变更，回退单流重试。"""


@dataclass(frozen=True)
class _ResponseMeta:
    status: int
    content_length: int | None
    content_range: tuple[int | None, int | None, int | None] | None
    accept_ranges: str
    etag: str
    final_url: str


_WINHTTP = None


def _load_winhttp():
    global _WINHTTP
    if _WINHTTP is not None:
        return _WINHTTP
    if sys.platform != "win32":
        raise NetworkError("当前系统不支持 Windows WinHTTP")
    dll = c.WinDLL("winhttp", use_last_error=True)
    HINTERNET = c.c_void_p

    def _bind(name, restype, *argtypes):
        fn = getattr(dll, name)
        fn.restype = restype
        fn.argtypes = argtypes
        return fn

    _WINHTTP = {
        "open": _bind("WinHttpOpen", HINTERNET, w.LPCWSTR, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD),
        "set_timeouts": _bind("WinHttpSetTimeouts", w.BOOL, HINTERNET, c.c_int, c.c_int, c.c_int, c.c_int),
        "connect": _bind("WinHttpConnect", HINTERNET, HINTERNET, w.LPCWSTR, w.WORD, w.DWORD),
        "open_request": _bind(
            "WinHttpOpenRequest", HINTERNET,
            HINTERNET, w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, c.c_void_p, w.DWORD,
        ),
        "set_option": _bind("WinHttpSetOption", w.BOOL, HINTERNET, w.DWORD, c.c_void_p, w.DWORD),
        "query_option": _bind(
            "WinHttpQueryOption", w.BOOL,
            HINTERNET, w.DWORD, c.c_void_p, c.POINTER(w.DWORD),
        ),
        "add_headers": _bind("WinHttpAddRequestHeaders", w.BOOL, HINTERNET, w.LPCWSTR, w.DWORD, w.DWORD),
        "send": _bind(
            "WinHttpSendRequest", w.BOOL,
            HINTERNET, w.LPCWSTR, w.DWORD, c.c_void_p, w.DWORD, w.DWORD, c.c_size_t,
        ),
        "receive": _bind("WinHttpReceiveResponse", w.BOOL, HINTERNET, c.c_void_p),
        "query_headers": _bind(
            "WinHttpQueryHeaders", w.BOOL,
            HINTERNET, w.DWORD, w.LPCWSTR, c.c_void_p, c.POINTER(w.DWORD), c.POINTER(w.DWORD),
        ),
        "query_avail": _bind("WinHttpQueryDataAvailable", w.BOOL, HINTERNET, c.POINTER(w.DWORD)),
        "read": _bind("WinHttpReadData", w.BOOL, HINTERNET, c.c_void_p, w.DWORD, c.POINTER(w.DWORD)),
        "close": _bind("WinHttpCloseHandle", w.BOOL, HINTERNET),
    }
    return _WINHTTP


def _format_winhttp_error(action, err_code):
    code = int(err_code or 0)
    if code == 12002:
        return f"{action}超时 (err=12002)"
    if code == 12007:
        return f"{action}：域名解析失败 (err=12007)"
    if code == 12029:
        return f"{action}：无法连接服务器 (err=12029)"
    if code in (12030, 12031):
        return f"{action}：连接意外断开 (err={code})"
    if code == 12175:
        return f"{action}：TLS 安全连接失败 (err=12175)"
    return f"{action} (err={code})"


def _parse_http_url(url):
    parts = urlsplit(str(url or "").strip())
    scheme = parts.scheme.lower()
    if scheme not in ("https", "http") or not parts.hostname:
        raise NetworkError(f"不支持的请求地址: {url}")
    port = parts.port or (443 if scheme == "https" else 80)
    object_name = parts.path or "/"
    if parts.query:
        object_name = f"{object_name}?{parts.query}"
    return scheme == "https", parts.hostname, port, object_name


def _parse_content_range(value):
    match = _CONTENT_RANGE_RE.match(str(value or "").strip())
    if not match:
        return None
    start = int(match.group(1)) if match.group(1) is not None else None
    end = int(match.group(2)) if match.group(2) is not None else None
    total = int(match.group(3)) if match.group(3) is not None else None
    return start, end, total


def _is_strong_etag(etag):
    text = str(etag or "").strip()
    return bool(text) and not text.startswith("W/") and not text.startswith("w/")


def _query_raw_headers(api, request):
    buf_chars = 4096
    for _ in range(2):
        buf = c.create_unicode_buffer(buf_chars)
        buf_bytes = w.DWORD(c.sizeof(buf))
        if api["query_headers"](request, WINHTTP_QUERY_RAW_HEADERS_CRLF, None, buf, c.byref(buf_bytes), None):
            return buf.value
        if c.get_last_error() == _ERROR_INSUFFICIENT_BUFFER and buf_bytes.value > 0:
            buf_chars = max(buf_chars * 2, int(buf_bytes.value // 2) + 64)
            continue
        return ""
    return ""


def _query_final_url(api, request, fallback_url):
    buf_chars = 2048
    for _ in range(2):
        buf = c.create_unicode_buffer(buf_chars)
        buf_bytes = w.DWORD(c.sizeof(buf))
        if api["query_option"](request, WINHTTP_OPTION_URL, buf, c.byref(buf_bytes)):
            return buf.value or fallback_url
        if c.get_last_error() == _ERROR_INSUFFICIENT_BUFFER and buf_bytes.value > 0:
            buf_chars = max(buf_chars * 2, int(buf_bytes.value // 2) + 64)
            continue
        return fallback_url
    return fallback_url


def _query_status_and_length(api, request):
    status = w.DWORD(0)
    size = w.DWORD(c.sizeof(status))
    if not api["query_headers"](
        request, WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
        None, c.byref(status), c.byref(size), None,
    ):
        err = c.get_last_error()
        raise NetworkError(
            _format_winhttp_error("无法读取 HTTP 状态码", err),
            code=err, retryable=err in _RETRYABLE_WINHTTP_ERRORS,
        )

    content_length = None
    buf = c.create_unicode_buffer(64)
    buf_bytes = w.DWORD(c.sizeof(buf))
    if api["query_headers"](request, WINHTTP_QUERY_CONTENT_LENGTH, None, buf, c.byref(buf_bytes), None):
        raw = buf.value.strip()
        if raw.isdigit():
            content_length = int(raw)
    return int(status.value), content_length


def _query_response_meta(api, request, fallback_url):
    status, content_length = _query_status_and_length(api, request)
    raw_headers = _query_raw_headers(api, request)
    content_range = None
    accept_ranges = ""
    etag = ""
    for line in raw_headers.splitlines():
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        k = key.strip().lower()
        v = val.strip()
        if k == "content-range":
            content_range = _parse_content_range(v)
        elif k == "accept-ranges":
            accept_ranges = v.lower()
        elif k == "etag":
            etag = v
        elif k == "content-length" and content_length is None and v.isdigit():
            content_length = int(v)
    final_url = _query_final_url(api, request, fallback_url)
    return _ResponseMeta(
        status=status,
        content_length=content_length,
        content_range=content_range,
        accept_ranges=accept_ranges,
        etag=etag,
        final_url=final_url,
    )


class _CancelRegistry:
    """线程安全跟踪活跃 WinHTTP 请求句柄，用户取消时立即中断阻塞中的网络调用。"""

    def __init__(self, close_fn):
        self._close_fn = close_fn
        self._lock = Lock()
        self._cells = []
        self._cancelled = False

    def register(self, handle):
        cell = [handle]
        should_close = False
        with self._lock:
            if self._cancelled:
                cell[0] = None
                should_close = True
            else:
                self._cells.append(cell)
        if should_close and handle:
            try:
                self._close_fn(handle)
            except OSError:
                pass
        return cell

    def close_one(self, cell):
        if cell is None:
            return
        with self._lock:
            handle = cell[0]
            cell[0] = None
            try:
                self._cells.remove(cell)
            except ValueError:
                pass
        if handle:
            try:
                self._close_fn(handle)
            except OSError:
                logging.debug("关闭 WinHTTP 请求句柄失败", exc_info=True)

    def cancel_all(self):
        with self._lock:
            self._cancelled = True
            handles = []
            for cell in self._cells:
                if cell[0]:
                    handles.append(cell[0])
                    cell[0] = None
            self._cells.clear()
        for handle in handles:
            try:
                self._close_fn(handle)
            except OSError:
                logging.debug("取消中断 WinHTTP 请求句柄失败", exc_info=True)


def _start_cancel_watcher(cancel_event, registry):
    if cancel_event is None or registry is None:
        return None
    done_event = Event()

    def _watch():
        while not done_event.is_set():
            if cancel_event.wait(0.1):
                registry.cancel_all()
                return

    Thread(target=_watch, name="取消下载监听", daemon=True).start()
    return done_event


def _sleep_cancelable(seconds, cancel_event=None):
    if seconds <= 0:
        return
    if cancel_event is not None:
        if cancel_event.wait(seconds):
            raise DownloadCancelled("用户取消下载")
    else:
        time.sleep(seconds)


def _winhttp_stream(
    url,
    *,
    headers=None,
    timeout=15.0,
    on_chunk=None,
    progress_cb=None,
    cancel_event=None,
    cancel_registry=None,
    stall_min_bps=0,
    stall_window=_STALL_WINDOW_SEC,
    read_body=True,
    allow_statuses=None,
    return_meta=False,
    on_headers=None,
):
    is_https, host, port, object_name = _parse_http_url(url)
    api = _load_winhttp()
    recv_ms = max(1000, int(float(timeout) * 1000))
    conn_ms = min(recv_ms, 15000)

    session = api["open"](USER_AGENT, WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY, None, None, 0)
    if not session:
        session = api["open"](USER_AGENT, WINHTTP_ACCESS_TYPE_DEFAULT_PROXY, None, None, 0)
    if not session:
        err = c.get_last_error()
        raise NetworkError(_format_winhttp_error("无法初始化 WinHTTP 会话", err), code=err)

    connect = request = req_cell = None
    try:
        api["set_timeouts"](session, conn_ms, conn_ms, conn_ms, recv_ms)
        if is_https:
            # 尝试启用 HTTP/2（旧版系统不支持时自动忽略并回退 HTTP/1.1）
            h2_flag = w.DWORD(WINHTTP_PROTOCOL_FLAG_HTTP2)
            api["set_option"](session, WINHTTP_OPTION_ENABLE_HTTP_PROTOCOL, c.byref(h2_flag), c.sizeof(h2_flag))
        connect = api["connect"](session, host, port, 0)
        if not connect:
            err = c.get_last_error()
            raise NetworkError(
                _format_winhttp_error(f"无法连接到 {host}:{port}", err),
                code=err, retryable=err in _RETRYABLE_WINHTTP_ERRORS,
            )
        flags = WINHTTP_FLAG_SECURE if is_https else 0
        request = api["open_request"](connect, "GET", object_name, None, None, None, flags)
        if not request:
            err = c.get_last_error()
            raise NetworkError(_format_winhttp_error("创建 HTTP 请求失败", err), code=err)
        if cancel_registry is not None:
            req_cell = cancel_registry.register(request)
        policy = w.DWORD(WINHTTP_OPTION_REDIRECT_POLICY_ALWAYS)
        api["set_option"](request, WINHTTP_OPTION_REDIRECT_POLICY, c.byref(policy), c.sizeof(policy))
        if headers:
            header_lines = "\r\n".join(f"{k}: {v}" for k, v in headers.items()) + "\r\n"
            api["add_headers"](
                request, header_lines, len(header_lines),
                WINHTTP_ADDREQ_FLAG_ADD | WINHTTP_ADDREQ_FLAG_REPLACE,
            )
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelled("已取消请求")
        if not api["send"](request, None, 0, None, 0, 0, 0):
            err = c.get_last_error()
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelled("用户取消下载")
            raise NetworkError(
                _format_winhttp_error("发送 HTTP 请求失败", err),
                code=err, retryable=err in _RETRYABLE_WINHTTP_ERRORS,
            )
        if not api["receive"](request, None):
            err = c.get_last_error()
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelled("用户取消下载")
            raise NetworkError(
                _format_winhttp_error("接收 HTTP 响应失败", err),
                code=err, retryable=err in _RETRYABLE_WINHTTP_ERRORS,
            )
        meta = _query_response_meta(api, request, url)
        if allow_statuses is not None:
            ok_status = meta.status in allow_statuses
        else:
            ok_status = meta.status < 400
        if not ok_status:
            raise NetworkError(
                f"服务器返回 HTTP {meta.status}",
                status=meta.status,
                retryable=meta.status in _RETRYABLE_HTTP_STATUS,
            )

        if on_headers is not None:
            should_read = on_headers(meta)
            if should_read is False:
                read_body = False

        downloaded = 0
        if read_body:
            if progress_cb is not None:
                progress_cb(0, meta.content_length)
            buf = c.create_string_buffer(_CHUNK_SIZE)
            read_n = w.DWORD(0)
            win_start = time.monotonic()
            win_bytes = 0
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelled("用户取消下载")
                if not api["read"](request, buf, _CHUNK_SIZE, c.byref(read_n)):
                    err = c.get_last_error()
                    if cancel_event is not None and cancel_event.is_set():
                        raise DownloadCancelled("用户取消下载")
                    raise NetworkError(
                        _format_winhttp_error("读取响应数据失败", err),
                        code=err, retryable=err in _RETRYABLE_WINHTTP_ERRORS,
                    )
                n = int(read_n.value)
                if n == 0:
                    break
                chunk = buf.raw[:n]
                if on_chunk is not None:
                    on_chunk(chunk)
                downloaded += n
                if progress_cb is not None:
                    progress_cb(downloaded, meta.content_length)
                if stall_min_bps > 0:
                    win_bytes += n
                    now = time.monotonic()
                    elapsed = now - win_start
                    if elapsed >= stall_window:
                        if win_bytes / elapsed < stall_min_bps:
                            raise NetworkError("下载速度持续过低，正在重连", retryable=True)
                        win_start = now
                        win_bytes = 0
            if meta.content_length is not None and downloaded < meta.content_length:
                raise NetworkError(
                    f"下载连接提前中断 ({downloaded}/{meta.content_length} 字节)",
                    retryable=True,
                )

        return (meta, downloaded) if return_meta else (meta.status, downloaded)
    finally:
        if req_cell is not None:
            cancel_registry.close_one(req_cell)
        elif request:
            try:
                api["close"](request)
            except OSError:
                logging.debug("关闭 WinHTTP 请求句柄失败", exc_info=True)
        for handle in (connect, session):
            if handle:
                try:
                    api["close"](handle)
                except OSError:
                    logging.debug("关闭 WinHTTP 句柄失败", exc_info=True)


def http_get_bytes(url, *, headers=None, timeout=10.0, max_bytes=2 * 1024 * 1024, retries=2):
    """通过 WinHTTP GET 获取小体积响应体（默认限制 2MB，瞬时超时自动重试）。"""
    attempts = max(1, int(retries) + 1)
    for attempt in range(attempts):
        chunks = []
        size = 0

        def _collect(chunk):
            nonlocal size
            size += len(chunk)
            if size > max_bytes:
                raise NetworkError("响应体积超出上限")
            chunks.append(chunk)

        try:
            status, _ = _winhttp_stream(url, headers=headers, timeout=timeout, on_chunk=_collect)
            return status, b"".join(chunks)
        except NetworkError as error:
            if not error.retryable or attempt >= attempts - 1:
                raise
            time.sleep(0.5 * (attempt + 1))


def http_get_json(url, *, headers=None, timeout=10.0):
    """通过 WinHTTP GET 获取并解析 JSON 响应。"""
    req_headers = {"Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    _status, body = http_get_bytes(url, headers=req_headers, timeout=timeout)
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise NetworkError(f"响应 JSON 解析失败: {error}") from error


def _meta_path_for(target):
    return target.with_name(f"{target.name}.meta")


def _load_resume_meta(meta_path):
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _save_resume_meta(meta_path, payload):
    try:
        meta_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except OSError:
        logging.debug("写入断点续传状态失败: %s", meta_path, exc_info=True)


def _probe_download(url, *, headers, timeout, cancel_event, cancel_registry, target=None, progress_cb=None):
    """探测目标地址是否支持 Range、最终重定向 URL、总字节数与 ETag；若服务端直接返回 200 则顺带落盘。"""
    req_headers = dict(headers or {})
    req_headers["Range"] = "bytes=0-0"
    stream_fh = [None]
    streamed_200 = [False]

    def _on_headers(meta):
        if meta.status == 200 and target is not None:
            streamed_200[0] = True
            stream_fh[0] = target.open("wb")
            return True
        # 206 仅 1 字节，416 无有效正文，直接结束探测无需多读
        return meta.status == 206

    def _on_chunk(data):
        if stream_fh[0] is not None:
            stream_fh[0].write(data)

    def _probe_progress(done, total):
        if streamed_200[0] and progress_cb is not None:
            progress_cb(done, total)

    try:
        meta, downloaded = _winhttp_stream(
            url,
            headers=req_headers,
            timeout=timeout,
            on_chunk=_on_chunk,
            progress_cb=_probe_progress,
            cancel_event=cancel_event,
            cancel_registry=cancel_registry,
            stall_min_bps=_STALL_MIN_BPS if target is not None else 0,
            allow_statuses=(200, 206, 416),
            return_meta=True,
            on_headers=_on_headers,
        )
    finally:
        if stream_fh[0] is not None:
            try:
                stream_fh[0].close()
            except OSError:
                pass
    return meta, streamed_200[0], downloaded


def _download_segmented(
    *,
    url,
    final_url,
    target,
    total,
    etag,
    headers,
    timeout,
    workers,
    chunk_size,
    max_retries,
    progress_cb,
    status_cb,
    cancel_event,
    cancel_registry,
):
    """多线程固定分片 Range 下载（支持断点续传、单分片超时自愈与重定向令牌过期自动刷新）。"""
    chunks = []
    pos = 0
    while pos < total:
        end = min(total - 1, pos + chunk_size - 1)
        chunks.append((pos, end))
        pos = end + 1

    meta_path = _meta_path_for(target)
    completed = set()
    meta = _load_resume_meta(meta_path)
    can_resume = (
        meta is not None
        and meta.get("mode") == "segmented"
        and meta.get("url") == url
        and meta.get("total") == total
        and meta.get("chunk_size") == chunk_size
        and str(meta.get("etag") or "") == str(etag or "")
        and target.is_file()
        and target.stat().st_size == total
    )
    if can_resume:
        completed = {
            idx for idx in meta.get("done", [])
            if isinstance(idx, int) and 0 <= idx < len(chunks)
        }
    else:
        with target.open("wb") as init_fh:
            init_fh.truncate(total)
        _save_resume_meta(meta_path, {
            "mode": "segmented",
            "url": url,
            "total": total,
            "chunk_size": chunk_size,
            "etag": etag or "",
            "done": [],
        })

    chunk_done = [
        (end - start + 1) if idx in completed else 0
        for idx, (start, end) in enumerate(chunks)
    ]
    if progress_cb is not None:
        progress_cb(sum(chunk_done), total)
    if len(completed) == len(chunks):
        fsutil.discard(meta_path)
        return total

    state_lock = Lock()
    file_lock = Lock()
    refresh_lock = Lock()
    active_url = [final_url]
    url_gen = [0]
    fallback_flag = [False]
    abort_error = [None]
    retry_notices = [0]

    def _notify_progress():
        if progress_cb is not None:
            progress_cb(sum(chunk_done), total)

    def _refresh_final_url(seen_gen):
        with refresh_lock:
            if url_gen[0] != seen_gen:
                return active_url[0]
            refreshed_meta, _, _ = _probe_download(
                url,
                headers=headers,
                timeout=timeout,
                cancel_event=cancel_event,
                cancel_registry=cancel_registry,
                target=None,
                progress_cb=None,
            )
            if refreshed_meta.status == 206 and refreshed_meta.final_url:
                active_url[0] = refreshed_meta.final_url
                url_gen[0] += 1
            return active_url[0]

    pending = [(idx, s, e) for idx, (s, e) in enumerate(chunks) if idx not in completed]

    with target.open("r+b") as fh:
        def _run_chunk(idx, start, end):
            expected = end - start + 1
            attempts = max(1, int(max_retries))
            for attempt in range(1, attempts + 1):
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelled("用户取消下载")
                with state_lock:
                    if abort_error[0] is not None or fallback_flag[0]:
                        return
                    chunk_done[idx] = 0
                    curr_url = active_url[0]
                    curr_gen = url_gen[0]

                req_headers = dict(headers or {})
                req_headers["Range"] = f"bytes={start}-{end}"
                if _is_strong_etag(etag):
                    req_headers["If-Range"] = etag

                buf = bytearray()

                def _on_chunk_bytes(data):
                    buf.extend(data)
                    with state_lock:
                        chunk_done[idx] = min(expected, len(buf))
                        _notify_progress()

                def _on_headers(resp_meta):
                    if resp_meta.status == 200:
                        return False
                    return True

                try:
                    resp_meta, _ = _winhttp_stream(
                        curr_url,
                        headers=req_headers,
                        timeout=timeout,
                        on_chunk=_on_chunk_bytes,
                        cancel_event=cancel_event,
                        cancel_registry=cancel_registry,
                        stall_min_bps=_STALL_MIN_BPS,
                        allow_statuses=(200, 206),
                        return_meta=True,
                        on_headers=_on_headers,
                    )
                    if resp_meta.status == 200:
                        with state_lock:
                            fallback_flag[0] = True
                        raise _FallbackToSingleStream("服务端返回 200，回退单流下载")
                    if resp_meta.content_range is not None and resp_meta.content_range[0] not in (None, start):
                        raise NetworkError(
                            f"分片起始偏移不匹配 ({resp_meta.content_range[0]} != {start})",
                            retryable=True,
                        )
                    if len(buf) != expected:
                        raise NetworkError(
                            f"分片长度不完整 ({len(buf)}/{expected})",
                            retryable=True,
                        )
                    with file_lock:
                        fh.seek(start)
                        fh.write(buf)
                        fh.flush()
                    with state_lock:
                        completed.add(idx)
                        chunk_done[idx] = expected
                        _save_resume_meta(meta_path, {
                            "mode": "segmented",
                            "url": url,
                            "total": total,
                            "chunk_size": chunk_size,
                            "etag": etag or "",
                            "done": sorted(completed),
                        })
                        _notify_progress()
                    return
                except DownloadCancelled:
                    raise
                except _FallbackToSingleStream:
                    raise
                except NetworkError as error:
                    if cancel_event is not None and cancel_event.is_set():
                        raise DownloadCancelled("用户取消下载") from error
                    if error.status in (401, 403) and curr_url != url and attempt < attempts:
                        logging.info("下载直链签名已过期，正在重新获取下载链接…")
                        try:
                            _refresh_final_url(curr_gen)
                        except NetworkError:
                            active_url[0] = url
                        continue
                    if not error.retryable or attempt >= attempts:
                        with state_lock:
                            if abort_error[0] is None:
                                abort_error[0] = error
                        raise
                    with state_lock:
                        chunk_done[idx] = 0
                        retry_notices[0] += 1
                        notice_no = retry_notices[0]
                        _notify_progress()
                    logging.info("下载分片 #%d 失败（%s），第 %d/%d 次重试", idx, error, attempt, attempts - 1)
                    if status_cb is not None:
                        status_cb(f"网络波动，已自动断点续传（第 {notice_no} 次重试）…")
                    delay = min(4.0, 0.6 * attempt) if error.status != 429 else min(6.0, 1.5 * attempt)
                    _sleep_cancelable(delay, cancel_event)

        pool_size = max(1, min(int(workers), len(pending)))
        with ThreadPoolExecutor(max_workers=pool_size, thread_name_prefix="upd-seg") as pool:
            futs = [pool.submit(_run_chunk, idx, s, e) for idx, s, e in pending]
            first_exc = None
            for fut in as_completed(futs):
                try:
                    fut.result()
                except Exception as exc:  # noqa: BLE001
                    if first_exc is None:
                        first_exc = exc
                        if isinstance(exc, DownloadCancelled) and cancel_registry is not None:
                            cancel_registry.cancel_all()
            if first_exc is not None:
                if not completed:
                    fsutil.discard(meta_path)
                    fsutil.discard(target)
                raise first_exc

    fsutil.discard(meta_path)
    return total


def _download_single_stream(
    *,
    url,
    request_url=None,
    target,
    total,
    etag,
    supports_range,
    headers,
    timeout,
    max_retries,
    progress_cb,
    status_cb,
    cancel_event,
    cancel_registry,
):
    """单连接流式下载（支持 Range 断点续传与失败自动重试）。"""
    meta_path = _meta_path_for(target)
    active_url = request_url or url
    offset = 0
    if supports_range and target.is_file():
        meta = _load_resume_meta(meta_path)
        size_now = target.stat().st_size
        if (
            meta is not None
            and meta.get("mode") == "stream"
            and meta.get("url") == url
            and (total is None or meta.get("total") == total)
            and str(meta.get("etag") or "") == str(etag or "")
            and size_now > 0
            and (total is None or size_now <= total)
        ):
            offset = size_now

    if total is not None and offset == total and total > 0:
        if progress_cb is not None:
            progress_cb(total, total)
        fsutil.discard(meta_path)
        return total

    attempts = max(1, int(max_retries))
    for attempt in range(1, attempts + 1):
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelled("用户取消下载")
        req_headers = dict(headers or {})
        resuming = supports_range and offset > 0
        if resuming:
            req_headers["Range"] = f"bytes={offset}-"
            if _is_strong_etag(etag):
                req_headers["If-Range"] = etag

        fh_box = [None]
        written_base = [offset]
        written_now = [0]
        known_total = [total]
        finished_416 = [False]

        def _on_headers(resp_meta):
            nonlocal offset, etag, total
            if resp_meta.status == 416:
                cr_total = resp_meta.content_range[2] if resp_meta.content_range else None
                if cr_total is not None and offset == cr_total:
                    finished_416[0] = True
                    return False
                raise NetworkError("断点偏移已失效，重新从头下载", status=416, retryable=True)
            if resp_meta.status == 206 and resuming:
                cr = resp_meta.content_range
                if cr is not None and cr[0] not in (None, offset):
                    raise NetworkError("服务端返回的分段起始位置不匹配", retryable=True)
                if cr is not None and cr[2] is not None:
                    known_total[0] = cr[2]
                    total = cr[2]
                fh_box[0] = target.open("r+b")
                fh_box[0].seek(offset)
                written_base[0] = offset
            else:
                offset = 0
                written_base[0] = 0
                if resp_meta.content_length is not None:
                    known_total[0] = resp_meta.content_length
                    total = resp_meta.content_length
                if resp_meta.etag:
                    etag = resp_meta.etag
                fh_box[0] = target.open("wb")
            if supports_range:
                _save_resume_meta(meta_path, {
                    "mode": "stream",
                    "url": url,
                    "total": known_total[0],
                    "etag": etag or "",
                })
            return True

        def _on_chunk(chunk):
            fh_box[0].write(chunk)
            written_now[0] += len(chunk)

        def _on_progress(done, _resp_len):
            if progress_cb is not None:
                progress_cb(written_base[0] + done, known_total[0])

        try:
            _winhttp_stream(
                active_url,
                headers=req_headers,
                timeout=timeout,
                on_chunk=_on_chunk,
                progress_cb=_on_progress,
                cancel_event=cancel_event,
                cancel_registry=cancel_registry,
                stall_min_bps=_STALL_MIN_BPS,
                allow_statuses=(200, 206, 416),
                return_meta=True,
                on_headers=_on_headers,
            )
            if finished_416[0]:
                fsutil.discard(meta_path)
                if progress_cb is not None:
                    progress_cb(offset, known_total[0] or offset)
                return offset
            final_size = written_base[0] + written_now[0]
            if known_total[0] is not None and final_size < known_total[0]:
                offset = final_size
                raise NetworkError(
                    f"下载未完成 ({final_size}/{known_total[0]} 字节)",
                    retryable=True,
                )
            fsutil.discard(meta_path)
            return final_size
        except DownloadCancelled:
            raise
        except NetworkError as error:
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelled("用户取消下载") from error
            if error.status in (401, 403) and active_url != url and attempt < attempts:
                active_url = url
                if supports_range:
                    offset = written_base[0] + written_now[0]
                continue
            if error.status == 416:
                offset = 0
                fsutil.discard(meta_path)
            elif supports_range:
                offset = written_base[0] + written_now[0]
            else:
                offset = 0
            if not error.retryable or attempt >= attempts:
                if offset == 0:
                    fsutil.discard(meta_path)
                raise
            logging.info("流式下载中断（%s），已保留 %d 字节，第 %d/%d 次重试", error, offset, attempt, attempts - 1)
            if status_cb is not None:
                if supports_range and offset > 0:
                    status_cb(f"连接中断，正在从已下载位置断点续传（第 {attempt}/{attempts - 1} 次）…")
                else:
                    status_cb(f"连接中断，正在自动重试下载（第 {attempt}/{attempts - 1} 次）…")
            _sleep_cancelable(min(4.0, 0.7 * attempt), cancel_event)
        finally:
            if fh_box[0] is not None:
                try:
                    fh_box[0].flush()
                    fh_box[0].close()
                except OSError:
                    pass
    raise NetworkError("下载重试次数已耗尽")


def http_download_file(
    url,
    dest_path,
    *,
    headers=None,
    progress_cb=None,
    cancel_event=None,
    timeout=20.0,
    expected_size=None,
    status_cb=None,
    max_retries=_DEFAULT_MAX_RETRIES,
    workers=_DEFAULT_WORKERS,
    chunk_size=_DEFAULT_SEGMENT_BYTES,
):
    """流式下载文件到指定路径，支持分段并发、断点续传、超时重试与即时取消。"""
    target = Path(dest_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    api = _load_winhttp()
    registry = _CancelRegistry(api["close"])
    watcher_done = _start_cancel_watcher(cancel_event, registry)

    try:
        probe_meta = None
        streamed_200 = False
        streamed_bytes = 0
        probe_attempts = min(3, max(1, int(max_retries)))
        for attempt in range(1, probe_attempts + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelled("用户取消下载")
            try:
                probe_meta, streamed_200, streamed_bytes = _probe_download(
                    url,
                    headers=headers,
                    timeout=timeout,
                    cancel_event=cancel_event,
                    cancel_registry=registry,
                    target=target,
                    progress_cb=progress_cb,
                )
                break
            except DownloadCancelled:
                raise
            except NetworkError as error:
                if not error.retryable or attempt >= probe_attempts:
                    raise
                if status_cb is not None:
                    status_cb(f"连接服务器超时，正在重试（第 {attempt}/{probe_attempts - 1} 次）…")
                _sleep_cancelable(0.6 * attempt, cancel_event)

        if streamed_200:
            total_expected = probe_meta.content_length if probe_meta.content_length is not None else expected_size
            if total_expected is None or streamed_bytes >= total_expected:
                fsutil.discard(_meta_path_for(target))
                return streamed_bytes
            # 200 直下未完整，进入单流重试兜底
            return _download_single_stream(
                url=url,
                target=target,
                total=total_expected,
                etag=probe_meta.etag,
                supports_range=False,
                headers=headers,
                timeout=timeout,
                max_retries=max_retries,
                progress_cb=progress_cb,
                status_cb=status_cb,
                cancel_event=cancel_event,
                cancel_registry=registry,
            )

        supports_range = probe_meta.status == 206
        total = None
        if supports_range and probe_meta.content_range is not None:
            total = probe_meta.content_range[2]
        if total is None and expected_size and int(expected_size) > 0:
            total = int(expected_size)
        if supports_range and total == 0:
            target.write_bytes(b"")
            fsutil.discard(_meta_path_for(target))
            return 0

        seg_size = max(256 * 1024, int(chunk_size))
        if supports_range and total is not None and int(workers) > 1 and total >= seg_size * 2:
            try:
                return _download_segmented(
                    url=url,
                    final_url=probe_meta.final_url or url,
                    target=target,
                    total=total,
                    etag=probe_meta.etag,
                    headers=headers,
                    timeout=timeout,
                    workers=int(workers),
                    chunk_size=seg_size,
                    max_retries=max_retries,
                    progress_cb=progress_cb,
                    status_cb=status_cb,
                    cancel_event=cancel_event,
                    cancel_registry=registry,
                )
            except _FallbackToSingleStream:
                logging.info("服务端不支持分段 Range，回退至单流下载")
                fsutil.discard(_meta_path_for(target))
                supports_range = False

        return _download_single_stream(
            url=url,
            request_url=probe_meta.final_url if supports_range and probe_meta.final_url else url,
            target=target,
            total=total,
            etag=probe_meta.etag,
            supports_range=supports_range,
            headers=headers,
            timeout=timeout,
            max_retries=max_retries,
            progress_cb=progress_cb,
            status_cb=status_cb,
            cancel_event=cancel_event,
            cancel_registry=registry,
        )
    finally:
        if watcher_done is not None:
            watcher_done.set()
