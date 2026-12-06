"""更新提醒与内置下载/一键解压覆盖弹窗。"""
import logging
import os
from queue import Empty, SimpleQueue
import sys
from threading import Event, Lock, Thread
from time import monotonic
import tkinter as tk
from tkinter import messagebox
import webbrowser

from .capture import ancestor
from .net import DownloadCancelled, NetworkError
from .theme import C, apply_window_chrome, dark_title
from .updater import (
    CLOUD_DRIVE_URL,
    GITHUB_RELEASES_URL,
    UpdateError,
    check_latest_release,
    download_release_zip,
    is_newer_version,
    launch_overwrite_updater,
    release_zip_filename,
)
from .version import VERSION
from . import widgets
from .widgets import FluentProgressBar, FluentScrollbar, Pill


def _format_bytes(size):
    val = max(0, int(size or 0))
    if val >= 1024 * 1024:
        return f"{val / (1024 * 1024):.1f} MB"
    if val >= 1024:
        return f"{val / 1024:.0f} KB"
    return f"{val} B"


def _format_speed(bps):
    val = float(bps or 0.0)
    if val <= 0:
        return ""
    if val >= 1024 * 1024:
        return f"{val / (1024 * 1024):.1f} MB/s"
    if val >= 1024:
        return f"{val / 1024:.0f} KB/s"
    return f"{val:.0f} B/s"


class UpdateMixin:
    """软件启动静默查更新、状态栏轻量提示、内置下载与一键解压覆盖更新。"""

    def _init_update_state(self):
        self._update_events = SimpleQueue()
        self._update_checking = False
        self._update_downloading = False
        self._update_dl_seq = 0
        self._update_cancel = Event()
        self._latest_release = None
        self._downloaded_zip = None
        self._auto_prompted_version = None
        self._pending_update_popup = None
        self.update_dialog = None
        self.update_check_timer = None
        self._update_status_text = tk.StringVar(value=f"当前版本 v{VERSION}")

    def schedule_startup_update_check(self, delay_ms=2000):
        if getattr(self, "update_check_timer", None) is not None:
            return
        self.update_check_timer = self.root.after(delay_ms, lambda: self.check_for_updates(manual=False))

    def _ignored_update_version(self):
        upd = self.store.data.get("update")
        return str(upd.get("ignored_version") or "").strip() if isinstance(upd, dict) else ""

    def check_for_updates(self, *, manual=True):
        self.update_check_timer = None
        if getattr(self, "_update_checking", False):
            if manual and self._latest_release is not None:
                self.open_update_dialog()
            return
        self._update_checking = True
        if manual:
            self._update_status_text.set("正在检查新版本…")
            self.status.set("正在检查新版本…")

        def _worker():
            try:
                release = check_latest_release()
                self._update_events.put(("check_ok", manual, release))
            except (NetworkError, UpdateError, OSError) as error:
                logging.warning("检查更新失败 (manual=%s): %s", manual, error)
                self._update_events.put(("check_err", manual, str(error)))
            except Exception as error:  # noqa: BLE001
                logging.exception("检查更新发生未预期异常")
                self._update_events.put(("check_err", manual, str(error)))

        Thread(target=_worker, name="检查更新", daemon=True).start()

    def poll_update_events(self):
        queue = getattr(self, "_update_events", None)
        if queue is None:
            return
        cur_seq = getattr(self, "_update_dl_seq", 0)
        latest_progress = None
        latest_status = None
        for _ in range(512):
            try:
                item = queue.get_nowait()
            except Empty:
                break
            kind = item[0]
            if kind == "check_ok":
                _, manual, release = item
                self._update_checking = False
                self._latest_release = release
                newer = is_newer_version(release.tag, VERSION)
                if newer:
                    self._update_status_text.set(f"发现新版本 {release.tag}（当前 v{VERSION}）")
                    ignored = self._ignored_update_version()
                    if manual or ignored != release.tag:
                        self._show_update_pill(release.tag)
                    if manual:
                        self._pending_update_popup = None
                        self._auto_prompted_version = release.tag
                        self.open_update_dialog()
                    elif ignored != release.tag and getattr(self, "_auto_prompted_version", None) != release.tag:
                        if self.mode == "expanded" and not getattr(self.overlay, "minimized", False):
                            self._pending_update_popup = None
                            self._auto_prompted_version = release.tag
                            self.open_update_dialog()
                        else:
                            self._pending_update_popup = release.tag
                else:
                    self._update_status_text.set(f"已是最新版 v{VERSION}")
                    self._pending_update_popup = None
                    self._hide_update_pill()
                    if manual:
                        self.status.set(f"当前已是最新版本 v{VERSION}")
            elif kind == "check_err":
                _, manual, err_msg = item
                self._update_checking = False
                if manual:
                    self._update_status_text.set("检查更新失败，请稍后重试")
                    self.status.set(f"检查更新失败：{err_msg}")
            elif kind == "dl_progress":
                done = item[1]
                total = item[2]
                speed = item[3] if len(item) > 3 else 0.0
                seq = item[4] if len(item) > 4 else None
                if seq is not None and seq != cur_seq:
                    continue
                latest_progress = (done, total, speed)
                latest_status = None
            elif kind == "dl_status":
                msg = item[1]
                seq = item[2] if len(item) > 2 else None
                if seq is not None and seq != cur_seq:
                    continue
                latest_status = msg
            elif kind == "dl_ok":
                zip_path = item[1]
                seq = item[2] if len(item) > 2 else None
                if seq is not None and seq != cur_seq:
                    continue
                latest_progress = None
                latest_status = None
                self._update_downloading = False
                self._downloaded_zip = zip_path
                self._sync_update_dialog_buttons(f"下载完成：{zip_path.name}，可点击「一键解压并重启更新」")
            elif kind == "dl_cancelled":
                seq = item[1] if len(item) > 1 else None
                if seq is not None and seq != cur_seq:
                    continue
                latest_progress = None
                latest_status = None
                self._update_downloading = False
                self._sync_update_dialog_buttons("已取消下载（已保留断点缓存，下次可继续下载）")
            elif kind == "dl_err":
                err_msg = item[1]
                seq = item[2] if len(item) > 2 else None
                if seq is not None and seq != cur_seq:
                    continue
                latest_progress = None
                latest_status = None
                self._update_downloading = False
                self._sync_update_dialog_buttons(f"下载失败：{err_msg}（可再次点击断点续传，或改用浏览器/云盘下载）")

        if getattr(self, "_update_downloading", False):
            if latest_progress is not None:
                self._update_download_progress_ui(*latest_progress)
            if latest_status is not None:
                win = getattr(self, "update_dialog", None)
                if win is not None and win.winfo_exists():
                    self._upd_dl_status.set(latest_status)
        if getattr(self, "_pending_update_popup", None):
            self._flush_pending_update_popup()

    def _show_update_pill(self, tag):
        pill = getattr(self, "update_badge_btn", None)
        if pill is None:
            return
        pill.update_label(f"发现新版 {tag}", True)
        if not pill.winfo_manager():
            pill.pack(side="right", padx=(6, 4))

    def _hide_update_pill(self):
        pill = getattr(self, "update_badge_btn", None)
        if pill is not None and pill.winfo_manager():
            pill.pack_forget()

    def _close_update_dialog(self):
        if getattr(self, "_update_downloading", False):
            self._update_cancel.set()
        win = getattr(self, "update_dialog", None)
        if win is not None and win.winfo_exists():
            win.destroy()
        self.update_dialog = None

    def _recolor_update_dialog(self, _mapping=None):
        win = getattr(self, "update_dialog", None)
        if win is not None and win.winfo_exists():
            try:
                hwnd = ancestor(win.winfo_id(), 2) or win.winfo_id()
                dark_title(hwnd, C.name == "dark")
                apply_window_chrome(hwnd, C.name == "dark", caption_hex=C.PANEL)
            except Exception:  # noqa: BLE001
                pass

    def _flush_pending_update_popup(self):
        """小窗或最小化期间检测到新版本时暂缓弹出，恢复展开主窗口后自动弹出一次。"""
        tag = getattr(self, "_pending_update_popup", None)
        if not tag or self.mode != "expanded" or getattr(self.overlay, "minimized", False):
            return
        release = getattr(self, "_latest_release", None)
        self._pending_update_popup = None
        if release is None or release.tag != tag:
            return
        if self._ignored_update_version() == tag or getattr(self, "_auto_prompted_version", None) == tag:
            return
        self._auto_prompted_version = tag
        self.open_update_dialog()

    def open_update_dialog(self):
        release = getattr(self, "_latest_release", None)
        if release is None:
            self.check_for_updates(manual=True)
            return
        existing = getattr(self, "update_dialog", None)
        if existing is not None and existing.winfo_exists():
            try:
                if self.root.state() != "withdrawn":
                    existing.deiconify()
                    existing.lift()
                    existing.focus_force()
            except tk.TclError:
                pass
            return

        win = self.update_dialog = tk.Toplevel(self.root)
        win.title(f"发现新版本 {release.tag}")
        win.configure(bg=C.PANEL)
        win.transient(self.root)
        bounds = self.overlay.screen_bounds(work_area=True) if hasattr(self, "overlay") else None
        if bounds is not None:
            wx, wy, sw, sh = bounds
        else:
            wx, wy = 0, 0
            try:
                sw = max(640, self.root.winfo_screenwidth())
                sh = max(520, self.root.winfo_screenheight())
            except tk.TclError:
                sw, sh = 1920, 1080
        dw = min(round(560 * widgets.SCALE), max(360, sw - 60))
        dh = min(round(460 * widgets.SCALE), max(320, sh - 80))
        px = wx + max(0, (sw - dw) // 2)
        py = wy + max(0, (sh - dh) // 2)
        try:
            if self.root.state() not in ("withdrawn", "iconic"):
                self.root.update_idletasks()
                rw, rh = self.root.winfo_width(), self.root.winfo_height()
                if rw > 100 and rh > 100:
                    rx, ry = self.root.winfo_rootx(), self.root.winfo_rooty()
                    px = max(wx + 12, min(wx + sw - dw - 12, rx + (rw - dw) // 2))
                    py = max(wy + 12, min(wy + sh - dh - 24, ry + (rh - dh) // 2))
        except tk.TclError:
            pass
        win.geometry(f"{dw}x{dh}+{px}+{py}")
        win.minsize(min(round(480 * widgets.SCALE), dw), min(round(360 * widgets.SCALE), dh))
        if self.overlay.settings.get("expanded_topmost", True):
            win.wm_attributes("-topmost", True)
        win.protocol("WM_DELETE_WINDOW", self._close_update_dialog)
        win.bind("<Escape>", lambda _: self._close_update_dialog())
        try:
            win.update_idletasks()
            hwnd = ancestor(win.winfo_id(), 2) or win.winfo_id()
            dark_title(hwnd, C.name == "dark")
            apply_window_chrome(hwnd, C.name == "dark", caption_hex=C.PANEL)
        except Exception:  # noqa: BLE001
            pass

        body = tk.Frame(win, bg=C.PANEL, padx=14, pady=12)
        body.pack(fill="both", expand=True)

        head = tk.Frame(body, bg=C.PANEL)
        head.pack(fill="x", pady=(0, 6))
        tk.Label(
            head, text=f"新版本 {release.tag} 可用（当前 v{VERSION}）",
            bg=C.PANEL, fg=C.TEXT, anchor="w", font=("Microsoft YaHei UI", 11, "bold"),
        ).pack(side="left")
        if release.asset_size:
            tk.Label(
                head, text=f"安装包约 {_format_bytes(release.asset_size)}",
                bg=C.PANEL, fg=C.MUTED, font=("Microsoft YaHei UI", 8),
            ).pack(side="right")

        # 底部进度与下载操作区先用 side="bottom" 固定锚定，防止日志区在默认高度下把下载按钮挤出视野
        footer = tk.Frame(body, bg=C.PANEL)
        footer.pack(side="bottom", fill="x", pady=(6, 0))
        self._upd_progress_bar = FluentProgressBar(footer, background=C.PANEL)
        self._upd_progress_bar.pack(fill="x", pady=(0, 4))
        default_hint = "可直接下载并一键解压覆盖（自动保留 data/ 与 config.json），或手动跳转下载"
        try:
            updates_dir = self._root_dir() / "updates"
            safe_name = release_zip_filename(release)
            if (updates_dir / f"{safe_name}.part").is_file() and (updates_dir / f"{safe_name}.part.meta").is_file():
                default_hint = "检测到上次未完成的断点缓存，点击「下载更新」将继续续传"
        except Exception:  # noqa: BLE001
            pass
        self._upd_dl_status = tk.StringVar(value=default_hint)
        tk.Label(
            footer, textvariable=self._upd_dl_status, bg=C.PANEL, fg=C.MUTED,
            anchor="w", justify="left", font=("Microsoft YaHei UI", 8),
            wraplength=max(320, dw - 36),
        ).pack(fill="x", pady=(0, 8))

        btn_row = tk.Frame(footer, bg=C.PANEL)
        btn_row.pack(fill="x")
        self._upd_primary_btn = Pill(
            btn_row, self._on_update_primary_action, "下载更新",
            kind="primary", compact=True,
        )
        self._upd_primary_btn.pack(side="left")
        self._upd_folder_btn = Pill(
            btn_row, self._open_update_folder, "打开目录", compact=True,
        )
        Pill(
            btn_row, lambda: webbrowser.open(release.html_url or GITHUB_RELEASES_URL),
            "GitHub 下载 ↗", compact=True,
        ).pack(side="left", padx=(6, 0))
        Pill(
            btn_row, lambda: webbrowser.open(CLOUD_DRIVE_URL),
            "云盘下载 ↗", compact=True,
        ).pack(side="left", padx=(6, 0))
        Pill(
            btn_row, self._ignore_current_release, "忽略此版本", compact=True,
        ).pack(side="right")

        notes_wrap = tk.Frame(body, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER)
        notes_wrap.pack(fill="both", expand=True, pady=(0, 2))
        notes_text = tk.Text(
            notes_wrap, bg=C.FIELD, fg=C.TEXT, relief="flat", borderwidth=0,
            highlightthickness=0, height=8, wrap="word", padx=10, pady=8,
            font=("Microsoft YaHei UI", 9),
        )
        notes_scroll = FluentScrollbar(notes_wrap, notes_text.yview, background=C.FIELD)
        notes_text.configure(yscrollcommand=notes_scroll.set)
        notes_scroll.pack(side="right", fill="y")
        notes_text.pack(side="left", fill="both", expand=True)
        notes_text.insert("1.0", release.body or "该版本暂无详细更新日志，可前往发布页查看。")
        notes_text.configure(state="disabled")

        self._sync_update_dialog_buttons()

    def _update_download_progress_ui(self, done, total, speed=0.0):
        win = getattr(self, "update_dialog", None)
        if win is None or not win.winfo_exists():
            return
        speed_text = _format_speed(speed)
        speed_suffix = f" · {speed_text}" if speed_text else ""
        if total and total > 0:
            self._upd_progress_bar.set_progress(done, total)
            pct = min(100.0, done * 100.0 / total)
            self._upd_dl_status.set(f"正在下载：{_format_bytes(done)} / {_format_bytes(total)} ({pct:.0f}%){speed_suffix}")
        else:
            self._upd_dl_status.set(f"正在下载：{_format_bytes(done)}{speed_suffix}…")

    def _sync_update_dialog_buttons(self, status_msg=None):
        win = getattr(self, "update_dialog", None)
        if win is None or not win.winfo_exists():
            return
        if status_msg is not None:
            self._upd_dl_status.set(status_msg)
        if getattr(self, "_update_downloading", False):
            self._upd_primary_btn.kind = "danger"
            self._upd_primary_btn.update_label("取消下载", False)
            if self._upd_folder_btn.winfo_manager():
                self._upd_folder_btn.pack_forget()
        elif self._downloaded_zip is not None and self._downloaded_zip.is_file():
            self._upd_primary_btn.kind = "primary"
            self._upd_primary_btn.update_label("一键解压并重启更新", False)
            self._upd_progress_bar.set_progress(1, 1)
            if not self._upd_folder_btn.winfo_manager():
                self._upd_folder_btn.pack(side="left", padx=(6, 0), after=self._upd_primary_btn)
        else:
            self._upd_primary_btn.kind = "primary"
            self._upd_primary_btn.update_label("下载更新", False)
            self._upd_progress_bar.set_progress(0, 1)
            if self._upd_folder_btn.winfo_manager():
                self._upd_folder_btn.pack_forget()

    def _on_update_primary_action(self):
        if getattr(self, "_update_downloading", False):
            self._update_cancel.set()
            self._upd_dl_status.set("正在取消下载…")
            return
        if self._downloaded_zip is not None and self._downloaded_zip.is_file():
            self._apply_downloaded_update()
            return
        self._start_update_download()

    def _start_update_download(self):
        release = getattr(self, "_latest_release", None)
        if release is None or not release.download_url:
            if release is not None:
                webbrowser.open(release.html_url or GITHUB_RELEASES_URL)
            return
        self._update_dl_seq = getattr(self, "_update_dl_seq", 0) + 1
        dl_seq = self._update_dl_seq
        self._update_downloading = True
        cancel_event = Event()
        self._update_cancel = cancel_event
        self._downloaded_zip = None
        self._sync_update_dialog_buttons("正在连接下载服务器…")
        target_dir = self._root_dir() / "updates"

        prog_lock = Lock()
        prog_state = {
            "last_emit": 0.0,
            "win_t": None,
            "win_bytes": 0,
            "speed": 0.0,
        }

        def _on_progress(done, total):
            now = monotonic()
            with prog_lock:
                if prog_state["win_t"] is None:
                    prog_state["win_t"] = now
                    prog_state["win_bytes"] = done
                else:
                    dt = now - prog_state["win_t"]
                    if dt >= 0.4:
                        delta = done - prog_state["win_bytes"]
                        if delta >= 0:
                            inst = delta / dt
                            prev = prog_state["speed"]
                            prog_state["speed"] = inst if prev <= 0 else (prev * 0.55 + inst * 0.45)
                        prog_state["win_t"] = now
                        prog_state["win_bytes"] = done
                is_edge = (done == 0) or (total is not None and total > 0 and done >= total)
                if not is_edge and (now - prog_state["last_emit"]) < 0.08:
                    return
                prog_state["last_emit"] = now
                speed = prog_state["speed"]
            self._update_events.put(("dl_progress", done, total, speed, dl_seq))

        def _on_status(msg):
            self._update_events.put(("dl_status", str(msg), dl_seq))

        def _worker():
            try:
                path = download_release_zip(
                    release, target_dir,
                    progress_cb=_on_progress,
                    cancel_event=cancel_event,
                    status_cb=_on_status,
                )
                self._update_events.put(("dl_ok", path, dl_seq))
            except DownloadCancelled:
                logging.info("用户取消下载更新包")
                self._update_events.put(("dl_cancelled", dl_seq))
            except (NetworkError, UpdateError, OSError) as error:
                logging.warning("下载更新包失败: %s", error)
                self._update_events.put(("dl_err", str(error), dl_seq))
            except Exception as error:  # noqa: BLE001
                logging.exception("下载更新包发生未预期异常")
                self._update_events.put(("dl_err", str(error), dl_seq))

        Thread(target=_worker, name="下载更新", daemon=True).start()

    def _apply_downloaded_update(self):
        zip_path = getattr(self, "_downloaded_zip", None)
        if zip_path is None or not zip_path.is_file():
            self._sync_update_dialog_buttons("未找到已下载的更新包，请重新下载")
            return
        if not getattr(sys, "frozen", False):
            messagebox.showinfo(
                "源码运行模式",
                f"当前为源码运行模式，不支持自动覆盖程序目录。\n\n压缩包已保存至：\n{zip_path}",
                parent=self.update_dialog or self.root,
            )
            self._open_update_folder()
            return
        ok = messagebox.askyesno(
            "确认一键更新",
            "即将退出当前程序并自动解压覆盖为新版本（会保留 data/ 与 config.json），完成后自动重启。\n\n是否立即更新？",
            parent=self.update_dialog or self.root,
        )
        if not ok:
            return
        try:
            launch_overwrite_updater(zip_path, self._root_dir())
        except (UpdateError, OSError) as error:
            logging.warning("启动一键覆盖更新失败: %s", error, exc_info=True)
            messagebox.showerror(
                "更新启动失败",
                f"无法启动自动覆盖更新：{error}\n\n你可以点击「打开目录」手动解压覆盖。",
                parent=self.update_dialog or self.root,
            )
            return
        self.close()

    def _open_update_folder(self):
        folder = self._root_dir() / "updates"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if hasattr(os, "startfile"):
                os.startfile(str(folder))
        except OSError:
            logging.warning("打开更新下载目录失败: %s", folder, exc_info=True)

    def _ignore_current_release(self):
        release = getattr(self, "_latest_release", None)
        if release is not None:
            upd = self.store.data.setdefault("update", {})
            upd["ignored_version"] = release.tag
            self.schedule_save()
            logging.info("用户忽略版本更新提醒: %s", release.tag)
        self._pending_update_popup = None
        self._hide_update_pill()
        self._close_update_dialog()
