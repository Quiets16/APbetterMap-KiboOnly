"""Windows 原生 WinHTTP HTTPS 客户端（零外部 SSL 依赖，自动适配系统代理）。"""
import ctypes as c
from ctypes import wintypes as w
import json
import logging
from pathlib import Path
import sys
from urllib.parse import urlsplit

from .version import VERSION

USER_AGENT = f"APbetterMap-KiboOnly/{VERSION}"

WINHTTP_ACCESS_TYPE_DEFAULT_PROXY = 0
WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY = 4
WINHTTP_FLAG_SECURE = 0x00800000
WINHTTP_OPTION_REDIRECT_POLICY = 88
WINHTTP_OPTION_REDIRECT_POLICY_ALWAYS = 2
WINHTTP_ADDREQ_FLAG_ADD = 0x20000000
WINHTTP_ADDREQ_FLAG_REPLACE = 0x80000000
WINHTTP_QUERY_CONTENT_LENGTH = 5
WINHTTP_QUERY_STATUS_CODE = 19
WINHTTP_QUERY_FLAG_NUMBER = 0x20000000
_CHUNK_SIZE = 65536


class NetworkError(OSError):
    """网络请求或下载失败异常。"""


class DownloadCancelled(NetworkError):
    """用户主动取消下载。"""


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


def _query_status_and_length(api, request):
    status = w.DWORD(0)
    size = w.DWORD(c.sizeof(status))
    if not api["query_headers"](
        request, WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
        None, c.byref(status), c.byref(size), None,
    ):
        raise NetworkError(f"无法读取 HTTP 状态码 (err={c.get_last_error()})")

    content_length = None
    buf = c.create_unicode_buffer(64)
    buf_bytes = w.DWORD(c.sizeof(buf))
    if api["query_headers"](request, WINHTTP_QUERY_CONTENT_LENGTH, None, buf, c.byref(buf_bytes), None):
        raw = buf.value.strip()
        if raw.isdigit():
            content_length = int(raw)
    return int(status.value), content_length


def _winhttp_stream(url, *, headers=None, timeout=15.0, on_chunk, progress_cb=None, cancel_event=None):
    is_https, host, port, object_name = _parse_http_url(url)
    api = _load_winhttp()
    ms = max(1000, int(float(timeout) * 1000))

    session = api["open"](USER_AGENT, WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY, None, None, 0)
    if not session:
        session = api["open"](USER_AGENT, WINHTTP_ACCESS_TYPE_DEFAULT_PROXY, None, None, 0)
    if not session:
        raise NetworkError(f"无法初始化 WinHTTP 会话 (err={c.get_last_error()})")
    connect = request = None
    try:
        api["set_timeouts"](session, ms, ms, ms, ms)
        connect = api["connect"](session, host, port, 0)
        if not connect:
            raise NetworkError(f"无法连接到 {host}:{port} (err={c.get_last_error()})")
        flags = WINHTTP_FLAG_SECURE if is_https else 0
        request = api["open_request"](connect, "GET", object_name, None, None, None, flags)
        if not request:
            raise NetworkError(f"创建 HTTP 请求失败 (err={c.get_last_error()})")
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
            raise NetworkError(f"发送 HTTP 请求失败 (err={c.get_last_error()})")
        if not api["receive"](request, None):
            raise NetworkError(f"接收 HTTP 响应失败 (err={c.get_last_error()})")
        status, total = _query_status_and_length(api, request)
        if status >= 400:
            raise NetworkError(f"服务器返回 HTTP {status}")

        downloaded = 0
        if progress_cb is not None:
            progress_cb(0, total)
        avail = w.DWORD(0)
        read_n = w.DWORD(0)
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelled("用户取消下载")
            if not api["query_avail"](request, c.byref(avail)):
                raise NetworkError(f"查询响应数据失败 (err={c.get_last_error()})")
            if avail.value == 0:
                break
            to_read = min(int(avail.value), _CHUNK_SIZE)
            buf = c.create_string_buffer(to_read)
            if not api["read"](request, buf, to_read, c.byref(read_n)):
                raise NetworkError(f"读取响应数据失败 (err={c.get_last_error()})")
            if read_n.value == 0:
                break
            chunk = buf.raw[:read_n.value]
            on_chunk(chunk)
            downloaded += len(chunk)
            if progress_cb is not None:
                progress_cb(downloaded, total)
        return status, downloaded
    finally:
        for handle in (request, connect, session):
            if handle:
                try:
                    api["close"](handle)
                except OSError:
                    logging.debug("关闭 WinHTTP 句柄失败", exc_info=True)


def http_get_bytes(url, *, headers=None, timeout=10.0, max_bytes=2 * 1024 * 1024):
    """通过 WinHTTP GET 获取小体积响应体（默认限制 2MB）。"""
    chunks = []
    size = 0

    def _collect(chunk):
        nonlocal size
        size += len(chunk)
        if size > max_bytes:
            raise NetworkError("响应体积超出上限")
        chunks.append(chunk)

    status, _ = _winhttp_stream(url, headers=headers, timeout=timeout, on_chunk=_collect)
    return status, b"".join(chunks)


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


def http_download_file(url, dest_path, *, headers=None, progress_cb=None, cancel_event=None, timeout=25.0):
    """流式下载文件到指定路径，支持进度回调与取消。"""
    target = Path(dest_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as output:
        _status, downloaded = _winhttp_stream(
            url,
            headers=headers,
            timeout=timeout,
            on_chunk=output.write,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
        )
    return downloaded
