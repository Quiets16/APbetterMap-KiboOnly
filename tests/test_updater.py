from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from threading import Event, Lock, Thread
import time
import unittest
import zipfile

from bsm import net, updater


def _make_release_zip(path, *, nested=True, include_exe=True, evil_entry=None,
                      exe_name=updater.DEFAULT_EXE_NAME, extra_files=None):
    prefix = "APbetterMap-KiboOnly/" if nested else ""
    entries = {}
    if include_exe:
        entries[exe_name] = b"MZ-fake-exe"
    entries["_internal/core.pyd"] = b"pyd-bytes"
    entries["maps/poi/xysg.json"] = b'{"v":1,"points":[]}'
    if extra_files:
        entries.update(extra_files)
    with zipfile.ZipFile(path, "w") as zf:
        for rel, content in entries.items():
            zf.writestr(f"{prefix}{rel}", content)
        if evil_entry:
            zf.writestr(evil_entry, b"evil")


class _FaultyRangeServer:
    """本地测试 HTTP 服务器，支持 Range/206、200 忽略 Range 及按请求注入超时/断流/503 故障。"""

    def __init__(self, payload: bytes, *, support_range=True, etag='"test-etag-1"', fault_hook=None):
        self.payload = payload
        self.support_range = support_range
        self.etag = etag
        self.fault_hook = fault_hook
        self.lock = Lock()
        self.requests = []
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, _fmt, *_args):
                pass

            def do_GET(self):
                range_hdr = self.headers.get("Range")
                with parent.lock:
                    req_idx = len(parent.requests)
                    parent.requests.append((self.path, range_hdr, self.headers.get("If-Range")))

                action = parent.fault_hook(req_idx, range_hdr) if parent.fault_hook else None
                if action == "503":
                    body = b"service unavailable"
                    self.send_response(503)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if isinstance(action, tuple) and action[0] == "sleep":
                    time.sleep(action[1])
                    return

                if isinstance(action, tuple) and action[0] == "wait_event":
                    action[1].wait(timeout=10.0)
                    return

                total = len(parent.payload)
                if parent.support_range and range_hdr:
                    m = re.match(r"bytes=(\d+)-(\d*)", range_hdr.strip())
                    if not m:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{total}")
                        self.send_header("Content-Length", "0")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        return
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else total - 1
                    if start >= total or end < start:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{total}")
                        self.send_header("Content-Length", "0")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        return
                    end = min(end, total - 1)
                    body = parent.payload[start:end + 1]
                    self.send_response(206)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("ETag", parent.etag)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                else:
                    body = parent.payload
                    self.send_response(200)
                    if parent.support_range:
                        self.send_header("Accept-Ranges", "bytes")
                    self.send_header("ETag", parent.etag)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.end_headers()

                if action == "truncate_half":
                    cut = max(1, len(body) // 2)
                    self.wfile.write(body[:cut])
                    self.wfile.flush()
                    self.close_connection = True
                    return

                self.wfile.write(body)
                self.wfile.flush()

        class QuietServer(ThreadingHTTPServer):
            def handle_error(self, _request, _client_address):
                pass

        self._httpd = QuietServer(("127.0.0.1", 0), Handler)
        self._thread = Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def url(self):
        host, port = self._httpd.server_address
        return f"http://{host}:{port}/release.zip"

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_exc):
        self._httpd.shutdown()
        self._httpd.server_close()


class UpdaterTests(unittest.TestCase):
    def test_version_comparison(self):
        self.assertEqual(updater.parse_version("v1.3"), (1, 3))
        self.assertEqual(updater.parse_version("1.2.1"), (1, 2, 1))
        self.assertFalse(updater.is_newer_version("v1.3", "1.3"))
        self.assertFalse(updater.is_newer_version("v1.3.0", "1.3"))
        self.assertFalse(updater.is_newer_version("v1.2.9", "1.3"))
        self.assertTrue(updater.is_newer_version("v1.3.1", "1.3"))
        self.assertTrue(updater.is_newer_version("v1.4", "1.3.9"))

    def test_parse_release_payload_picks_win64_zip(self):
        payload = {
            "tag_name": "v1.4",
            "name": "v1.4 优化版",
            "body": "- 合并定位与跟随\n- 自动截图优化",
            "html_url": "https://github.com/Quiets16/APbetterMap-KiboOnly/releases/tag/v1.4",
            "assets": [
                {"name": "checksums.txt", "browser_download_url": "https://example.com/c.txt", "size": 100},
                {"name": "source.zip", "browser_download_url": "https://example.com/src.zip", "size": 200},
                {
                    "name": "APbetterMap-KiboOnly-v1.4-win64.zip",
                    "browser_download_url": "https://example.com/app-v1.4-win64.zip",
                    "size": 82_000_000,
                },
            ],
        }
        info = updater.check_latest_release(fetcher=lambda _u, **_kw: payload)
        self.assertEqual(info.tag, "v1.4")
        self.assertEqual(info.asset_name, "APbetterMap-KiboOnly-v1.4-win64.zip")
        self.assertEqual(info.download_url, "https://example.com/app-v1.4-win64.zip")
        self.assertEqual(info.asset_size, 82_000_000)

    def test_validate_and_extract_zip_handles_nested_prefix_and_blocks_zipslip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nested_zip = root / "nested.zip"
            _make_release_zip(nested_zip, nested=True)
            self.assertEqual(updater.validate_update_zip(nested_zip, verify_crc=True), "APbetterMap-KiboOnly")
            staging = updater.extract_update_staging(nested_zip, root / "staging")
            self.assertTrue((staging / "APbetterMap-KiboOnly.exe").is_file())
            self.assertTrue((staging / "_internal" / "core.pyd").is_file())
            self.assertTrue((staging / "maps" / "poi" / "xysg.json").is_file())

            flat_zip = root / "flat.zip"
            _make_release_zip(flat_zip, nested=False)
            self.assertEqual(updater.validate_update_zip(flat_zip), "")

            missing_exe = root / "no_exe.zip"
            _make_release_zip(missing_exe, nested=True, include_exe=False)
            with self.assertRaises(updater.UpdateError):
                updater.validate_update_zip(missing_exe)

            evil_zip = root / "evil.zip"
            _make_release_zip(evil_zip, nested=True, evil_entry="../escape.txt")
            with self.assertRaises(updater.UpdateError):
                updater.validate_update_zip(evil_zip)

    def test_download_release_zip_and_source_mode_protection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel = updater.ReleaseInfo(
                tag="v1.4", version="1.4", name="v1.4", body="",
                html_url="https://example.com",
                asset_name="APbetterMap-KiboOnly-v1.4-win64.zip",
                download_url="https://example.com/app.zip",
                asset_size=1024,
            )

            def fake_downloader(_url, dest, progress_cb=None, cancel_event=None):
                _make_release_zip(dest, nested=True)
                if progress_cb:
                    progress_cb(1024, 1024)

            saved = updater.download_release_zip(rel, root / "updates", downloader=fake_downloader)
            self.assertTrue(saved.is_file())
            self.assertEqual(saved.name, "APbetterMap-KiboOnly-v1.4-win64.zip")

            # 非打包态（源码模式）必须拒绝启动自覆盖更新
            with self.assertRaises(updater.UpdateError):
                updater.launch_overwrite_updater(saved, root, frozen=False)

            script = updater.build_overwrite_script(root / "updates" / "staging", root, 12345)
            self.assertIn("$targetPid = 12345", script)
            for protected in ("data", "config.json", "logs", "updates"):
                self.assertIn(f"'{protected}'", script)
            self.assertIn("_internal.old", script)
            self.assertIn("--wait-single", script)
            self.assertIn("Copy-FileWithRetry", script)

    @unittest.skipUnless(sys.platform == "win32", "WinHTTP tests require Windows")
    def test_winhttp_segmented_download_recovers_from_timeout_503_and_truncation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_zip = root / "source.zip"
            # 生成约 1.1 MB 的真实压缩包（不可压缩伪随机字节），切分为多个 256 KB 分片
            blob = bytes((i * 131 + 17) & 0xFF for i in range(1_100_000))
            _make_release_zip(src_zip, nested=True, extra_files={"_internal/big.bin": blob})
            payload = src_zip.read_bytes()
            self.assertGreater(len(payload), 700_000)

            seen_faults = set()

            def fault_hook(_idx, range_hdr):
                if not range_hdr or range_hdr == "bytes=0-0":
                    return None
                if range_hdr.startswith("bytes=262144-") and "trunc" not in seen_faults:
                    seen_faults.add("trunc")
                    return "truncate_half"
                if range_hdr.startswith("bytes=524288-") and "503" not in seen_faults:
                    seen_faults.add("503")
                    return "503"
                if range_hdr.startswith("bytes=786432-") and "timeout" not in seen_faults:
                    seen_faults.add("timeout")
                    return ("sleep", 2.2)
                return None

            statuses = []
            progress = []
            with _FaultyRangeServer(payload, support_range=True, fault_hook=fault_hook) as srv:
                out_path = root / "updates" / "pkg.zip.part"
                got = net.http_download_file(
                    srv.url,
                    out_path,
                    timeout=1.2,
                    workers=3,
                    chunk_size=256 * 1024,
                    max_retries=5,
                    progress_cb=lambda d, t: progress.append((d, t)),
                    status_cb=statuses.append,
                )
            self.assertEqual(got, len(payload))
            self.assertEqual(out_path.read_bytes(), payload)
            self.assertFalse(out_path.with_name(out_path.name + ".meta").exists())
            self.assertEqual(seen_faults, {"trunc", "503", "timeout"})
            self.assertTrue(statuses, "应产生自动重试提示")
            self.assertEqual(progress[-1], (len(payload), len(payload)))
            self.assertEqual(updater.validate_update_zip(out_path, verify_crc=True), "APbetterMap-KiboOnly")

    @unittest.skipUnless(sys.platform == "win32", "WinHTTP tests require Windows")
    def test_winhttp_single_stream_resume_and_no_range_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = bytes((i * 73 + 5) & 0xFF for i in range(420_000))

            # 1) 单流模式支持 Range：首次中途断流，自动从断点续传
            dropped = [False]

            def drop_once(_idx, range_hdr):
                if range_hdr == "bytes=0-0":
                    return None
                if not dropped[0]:
                    dropped[0] = True
                    return "truncate_half"
                return None

            with _FaultyRangeServer(payload, support_range=True, fault_hook=drop_once) as srv:
                dest1 = root / "single.part"
                got1 = net.http_download_file(srv.url, dest1, workers=1, timeout=5.0, max_retries=4)
                range_headers = [r[1] for r in srv.requests]
            self.assertEqual(got1, len(payload))
            self.assertEqual(dest1.read_bytes(), payload)
            self.assertTrue(any(h and h.startswith("bytes=210000-") for h in range_headers), range_headers)

            # 2) 服务端忽略 Range 返回 200：直接落盘完成
            with _FaultyRangeServer(payload, support_range=False) as srv:
                dest2 = root / "norange.part"
                got2 = net.http_download_file(srv.url, dest2, workers=4, timeout=5.0)
            self.assertEqual(got2, len(payload))
            self.assertEqual(dest2.read_bytes(), payload)

    @unittest.skipUnless(sys.platform == "win32", "WinHTTP tests require Windows")
    def test_winhttp_cancel_is_prompt_and_resumes_across_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = bytes((i * 29 + 11) & 0xFF for i in range(820_000))
            chunk_size = 256 * 1024
            block_ev = Event()
            cancel_ev = Event()
            hit_chunk1 = Event()

            def block_second_chunk(_idx, range_hdr):
                if range_hdr and range_hdr.startswith(f"bytes={chunk_size}-") and not cancel_ev.is_set():
                    hit_chunk1.set()
                    return ("wait_event", block_ev)
                return None

            with _FaultyRangeServer(payload, support_range=True, fault_hook=block_second_chunk) as srv:
                dest = root / "updates" / "resume.zip.part"

                def _trigger_cancel():
                    if hit_chunk1.wait(timeout=5.0):
                        time.sleep(0.15)
                        cancel_ev.set()

                Thread(target=_trigger_cancel, daemon=True).start()
                t0 = time.monotonic()
                try:
                    with self.assertRaises(net.DownloadCancelled):
                        net.http_download_file(
                            srv.url, dest, workers=2, chunk_size=chunk_size, timeout=8.0,
                            cancel_event=cancel_ev,
                        )
                finally:
                    block_ev.set()
                elapsed = time.monotonic() - t0
                self.assertLess(elapsed, 3.0, "取消下载应立即中断阻塞请求")
                self.assertTrue(dest.is_file())
                self.assertTrue(dest.with_name(dest.name + ".meta").is_file())

                # 再次调用应复用已完成分片而不重下分片 #0
                srv.requests.clear()
                got = net.http_download_file(srv.url, dest, workers=2, chunk_size=chunk_size, timeout=5.0)
                second_ranges = [r[1] for r in srv.requests]

            self.assertEqual(got, len(payload))
            self.assertEqual(dest.read_bytes(), payload)
            self.assertNotIn(f"bytes=0-{chunk_size - 1}", second_ranges)

    @unittest.skipUnless(sys.platform == "win32", "PowerShell overwrite test requires Windows")
    def test_overwrite_script_runs_with_create_no_window_and_merges_maps_without_nesting(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_root = root / "app"
            (app_root / "_internal").mkdir(parents=True)
            (app_root / "_internal" / "old.pyd").write_bytes(b"old-pyd")
            (app_root / "maps" / "poi").mkdir(parents=True)
            (app_root / "maps" / "cache").mkdir(parents=True)
            (app_root / "maps" / "poi" / "xysg.json").write_text('{"v":1}', encoding="utf-8")
            (app_root / "maps" / "cache" / "local.bin").write_bytes(b"keep-cache")
            (app_root / "data").mkdir(parents=True)
            (app_root / "data" / "user.json").write_text('{"keep":true}', encoding="utf-8")
            (app_root / "config.json").write_text('{"zoom":1}', encoding="utf-8")
            (app_root / "logs").mkdir(parents=True)
            (app_root / "logs" / "bsm.log").write_text("old-log", encoding="utf-8")

            marker = app_root / "restarted.flag"
            exe_name = "restart_probe.cmd"
            (app_root / exe_name).write_text("@echo old\r\n", encoding="ascii")

            upd_zip = app_root / "updates" / "v2.zip"
            upd_zip.parent.mkdir(parents=True)
            _make_release_zip(
                upd_zip,
                nested=True,
                exe_name=exe_name,
                extra_files={
                    exe_name: f'@echo restarted > "{marker}"\r\n'.encode("ascii"),
                    "_internal/new.pyd": b"new-pyd",
                    "maps/poi/xysg.json": b'{"v":2}',
                    "maps/poi/new_region.json": b'{"v":2}',
                    "data/user.json": b'{"should_not_overwrite":true}',
                    "config.json": b'{"should_not_overwrite":true}',
                },
            )

            script = updater.launch_overwrite_updater(
                upd_zip, app_root, current_pid=999999, exe_name=exe_name, frozen=True,
            )
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline and not marker.is_file():
                time.sleep(0.15)

            self.assertTrue(marker.is_file(), "更新脚本必须实际执行并重启目标程序（不可被 DETACHED_PROCESS 静默吞掉）")
            self.assertTrue((app_root / "_internal" / "new.pyd").is_file())
            self.assertFalse((app_root / "_internal" / "old.pyd").exists())
            self.assertEqual((app_root / "maps" / "poi" / "xysg.json").read_text(encoding="utf-8"), '{"v":2}')
            self.assertTrue((app_root / "maps" / "poi" / "new_region.json").is_file())
            self.assertFalse((app_root / "maps" / "maps").exists(), "maps 目录不得被嵌套复制为 maps/maps")
            self.assertEqual((app_root / "maps" / "cache" / "local.bin").read_bytes(), b"keep-cache")
            self.assertEqual((app_root / "data" / "user.json").read_text(encoding="utf-8"), '{"keep":true}')
            self.assertEqual((app_root / "config.json").read_text(encoding="utf-8"), '{"zoom":1}')
            self.assertEqual((app_root / "logs" / "bsm.log").read_text(encoding="utf-8"), "old-log")
            self.assertTrue((app_root / "updates" / "apply_update.log").is_file())
            # 给脚本尾行自删留一点时间
            time.sleep(0.3)
            self.assertFalse(script.exists())

    @unittest.skipUnless(sys.platform == "win32", "WinHTTP tests require Windows")
    def test_download_release_zip_reuses_verified_zip_and_cleans_corrupt_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_zip = root / "valid.zip"
            _make_release_zip(src_zip, nested=True)
            valid_bytes = src_zip.read_bytes()

            with _FaultyRangeServer(valid_bytes, support_range=True) as srv:
                rel = updater.ReleaseInfo(
                    tag="v1.9", version="1.9", name="v1.9", body="",
                    html_url="https://example.com",
                    asset_name="APbetterMap-KiboOnly-v1.9-win64.zip",
                    download_url=srv.url,
                    asset_size=len(valid_bytes),
                )
                updates_dir = root / "updates"
                first = updater.download_release_zip(rel, updates_dir)
                self.assertEqual(first.read_bytes(), valid_bytes)
                self.assertTrue(srv.requests)

                # 二次调用直接复用已校验的本地压缩包，不再发起网络请求
                srv.requests.clear()
                second = updater.download_release_zip(rel, updates_dir)
                self.assertEqual(second, first)
                self.assertEqual(srv.requests, [])

            # 校验损坏压缩包（破坏 ZIP 内字节触发 CRC 失败）应报错并清理 .part
            bad_bytes = bytearray(valid_bytes)
            bad_bytes[35] ^= 0xFF
            with _FaultyRangeServer(bytes(bad_bytes), support_range=True) as bad_srv:
                bad_rel = updater.ReleaseInfo(
                    tag="v2.0", version="2.0", name="v2.0", body="",
                    html_url="https://example.com",
                    asset_name="APbetterMap-KiboOnly-v2.0-win64.zip",
                    download_url=bad_srv.url,
                    asset_size=len(bad_bytes),
                )
                with self.assertRaises(updater.UpdateError):
                    updater.download_release_zip(bad_rel, root / "updates_bad")
                self.assertFalse((root / "updates_bad" / "APbetterMap-KiboOnly-v2.0-win64.zip.part").exists())
                self.assertFalse((root / "updates_bad" / "APbetterMap-KiboOnly-v2.0-win64.zip.part.meta").exists())


class UpdateAutoPopupTests(unittest.TestCase):
    def setUp(self):
        import queue
        import tkinter as tk
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        import bsm.ui as ui
        from bsm.store import UserStore

        try:
            self.root = tk.Tk()
            self.root.withdraw()
        except tk.TclError as err:
            self.skipTest(f"Tk unavailable: {err}")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self._cleanup_tk)

        class _Worker:
            def __init__(self):
                self.events = queue.SimpleQueue()
                self.stop = Event()

            def drain(self):
                return iter(())

        class _NoHotkey:
            events = queue.SimpleQueue()

            def start(self, _):
                pass

        store_path = Path(self.tmp.name) / "user.json"
        with patch.object(ui, "UserStore", lambda: UserStore(store_path)):
            self.win = ui.MapWindow(
                self.root,
                {"region": "auto", "zoom": 1.0, "geometry": "980x760+0+0", "hz": 5},
                _Worker(),
                lambda *a, **k: Mock(),
                _NoHotkey(),
            )
        self.SimpleNamespace = SimpleNamespace

    def _cleanup_tk(self):
        import tkinter as tk
        try:
            self.win.worker.stop.set()
            self.win.cancel_timers(self.SimpleNamespace(widget=self.root))
            self.win._close_update_dialog()
        except Exception:
            pass
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    @staticmethod
    def _release(tag="v9.9"):
        return updater.ReleaseInfo(
            tag=tag, version=tag.lstrip("v"), name=f"{tag} 测试版",
            body="- 新功能测试", html_url="https://example.com/release",
            asset_name=f"APbetterMap-KiboOnly-{tag}-win64.zip",
            download_url=f"https://example.com/{tag}.zip", asset_size=10_000_000,
        )

    def test_auto_check_opens_popup_once_and_respects_ignored_version(self):
        w = self.win
        rel = self._release("v9.9")

        # 1) 启动自动检查发现新版本：展开态下直接弹窗并展示状态栏提示
        w._update_events.put(("check_ok", False, rel))
        w.poll_update_events()
        self.assertIsNotNone(w.update_dialog)
        self.assertTrue(w.update_dialog.winfo_exists())
        self.assertEqual(w.update_badge_btn.winfo_manager(), "pack")

        # 2) 用户关闭弹窗后，当次会话再次自动检查到同一版本不重复打扰
        w._close_update_dialog()
        self.assertIsNone(w.update_dialog)
        w._update_events.put(("check_ok", False, rel))
        w.poll_update_events()
        self.assertIsNone(w.update_dialog)

        # 3) 忽略该版本后，即使重置会话标记自动检查也不再弹窗或展示角标，但手动检查仍可弹出
        w._ignore_current_release()
        w._auto_prompted_version = None
        w._update_events.put(("check_ok", False, rel))
        w.poll_update_events()
        self.assertIsNone(w.update_dialog)
        self.assertFalse(w.update_badge_btn.winfo_manager())

        w._update_events.put(("check_ok", True, rel))
        w.poll_update_events()
        self.assertIsNotNone(w.update_dialog)
        self.assertTrue(w.update_dialog.winfo_exists())
        w._close_update_dialog()

        # 4) 当前已是最新版时不弹窗
        same = self._release(f"v{updater.VERSION}")
        w._update_events.put(("check_ok", False, same))
        w.poll_update_events()
        self.assertIsNone(w.update_dialog)

    def test_auto_check_defers_popup_in_compact_mode_until_expanded(self):
        from unittest.mock import patch
        from bsm import overlay

        w = self.win
        rel = self._release("v9.9")
        with patch.object(overlay.capture, "window_client", return_value=None):
            w.enter_compact()
        self.assertEqual(w.mode, "compact")

        w._update_events.put(("check_ok", False, rel))
        w.poll_update_events()
        self.assertIsNone(w.update_dialog)
        self.assertEqual(w._pending_update_popup, "v9.9")

        # 切回展开主窗口时自动弹出更新提示框
        w.enter_expanded()
        self.assertIsNotNone(w.update_dialog)
        self.assertTrue(w.update_dialog.winfo_exists())
        self.assertIsNone(w._pending_update_popup)


if __name__ == "__main__":
    unittest.main()
