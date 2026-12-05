"""零运维问题反馈与脱敏诊断包导出弹窗（支持多图/文件附件与 GitHub / B站 / 邮箱多渠道）。"""
import logging
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser

from .capture import ancestor
from .feedback import (
    AUTHOR_BILIBILI_URL,
    AUTHOR_EMAIL,
    FEEDBACK_CATEGORIES,
    FeedbackError,
    build_diagnostic_bundle,
    collect_environment_snapshot,
    extract_error_excerpt,
    format_summary_text,
    read_recent_sanitized_logs,
    reveal_in_explorer,
)
from .theme import C, apply_window_chrome, dark_title
from . import widgets
from .widgets import DarkList, FluentScrollbar, Pill, Row, ToggleSwitch


def _format_size(num_bytes):
    val = max(0, int(num_bytes or 0))
    if val >= 1024 * 1024:
        return f"{val / (1024 * 1024):.1f} MB"
    if val >= 1024:
        return f"{val / 1024:.0f} KB"
    return f"{val} B"


class FeedbackMixin:
    """问题反馈弹窗：填写描述、附带脱敏日志与多张截图，一键打包并联动 GitHub Issue / B站 / 邮箱。"""

    def _collect_feedback_app_state(self):
        cfg = self.overlay.settings if hasattr(self, "overlay") else {}
        return {
            "is_admin": bool(getattr(self, "is_admin", False)),
            "region": getattr(self, "region", ""),
            "mode": getattr(self, "mode", ""),
            "theme": C.name,
            "dpi_scale": round(float(widgets.SCALE), 2),
            "sweep_enabled": bool(getattr(self.sweep, "enabled", False)),
            "catch_screenshot": bool(getattr(self.sweep, "catch_screenshot", False)),
            "auto_switch": bool(getattr(self.sweep, "auto_switch", False)),
            "auto_sprint": bool(getattr(self.sweep, "auto_sprint", False)),
            "target_window_mode": "manual" if self.store.data.get("target_window") else "auto",
            "hotkeys": {
                k: cfg.get(k, "")
                for k in ("hotkey", "sweep_hotkey", "locate_hotkey",
                          "auto_switch_hotkey", "auto_sprint_hotkey")
            },
            "last_status": self.status.get() if hasattr(self, "status") else "",
        }

    def _close_feedback_dialog(self):
        win = getattr(self, "feedback_dialog", None)
        if win is not None and win.winfo_exists():
            win.destroy()
        self.feedback_dialog = None
        self._fb_attachments = []
        self._fb_att_list = None

    def _recolor_feedback_dialog(self, _mapping=None):
        win = getattr(self, "feedback_dialog", None)
        if win is not None and win.winfo_exists():
            try:
                hwnd = ancestor(win.winfo_id(), 2) or win.winfo_id()
                dark_title(hwnd, C.name == "dark")
                apply_window_chrome(hwnd, C.name == "dark", caption_hex=C.PANEL)
            except Exception:  # noqa: BLE001
                pass

    def open_feedback_dialog(self, *, preset_category=None):
        existing = getattr(self, "feedback_dialog", None)
        if existing is not None and existing.winfo_exists():
            if preset_category in FEEDBACK_CATEGORIES and hasattr(self, "_fb_category_var"):
                self._fb_category_var.set(preset_category)
            existing.deiconify()
            existing.lift()
            existing.focus_force()
            return

        win = self.feedback_dialog = tk.Toplevel(self.root)
        win.title("问题反馈与诊断日志导出")
        win.configure(bg=C.PANEL)
        win.transient(self.root)
        sw = max(640, self.root.winfo_screenwidth())
        sh = max(520, self.root.winfo_screenheight())
        dw = min(round(600 * widgets.SCALE), sw - 60)
        dh = min(round(600 * widgets.SCALE), sh - 80)
        win.geometry(f"{dw}x{dh}")
        win.minsize(min(round(500 * widgets.SCALE), dw), min(round(480 * widgets.SCALE), dh))
        if self.overlay.settings.get("expanded_topmost", True):
            win.wm_attributes("-topmost", True)
        win.protocol("WM_DELETE_WINDOW", self._close_feedback_dialog)
        win.bind("<Escape>", lambda _: self._close_feedback_dialog())
        try:
            win.update_idletasks()
            hwnd = ancestor(win.winfo_id(), 2) or win.winfo_id()
            dark_title(hwnd, C.name == "dark")
            apply_window_chrome(hwnd, C.name == "dark", caption_hex=C.PANEL)
        except Exception:  # noqa: BLE001
            pass

        self._fb_attachments = []
        self._fb_include_logs = True

        body = tk.Frame(win, bg=C.PANEL, padx=14, pady=12)
        body.pack(fill="both", expand=True)

        # 底部提交区与反馈渠道优先用 side="bottom" 固定锚定，确保任意 DPI/缩放下提交按钮始终完整可见
        footer = tk.Frame(body, bg=C.PANEL)
        footer.pack(side="bottom", fill="x", pady=(6, 0))
        tk.Frame(footer, height=1, bg=C.BORDER).pack(fill="x", pady=(0, 8))

        self._fb_status_var = tk.StringVar(value="点击提交后会打包 logs/report-*.zip 并自动选中文件，拖入 Issue 或发送给作者即可")
        tk.Label(footer, textvariable=self._fb_status_var, bg=C.PANEL, fg=C.MUTED,
                 anchor="w", justify="left", font=("Microsoft YaHei UI", 8),
                 wraplength=max(320, dw - 36)).pack(fill="x", pady=(0, 6))

        act_row = tk.Frame(footer, bg=C.PANEL)
        act_row.pack(fill="x", pady=(0, 8))
        self._fb_submit_btn = Pill(
            act_row, lambda: self._submit_feedback(open_github=True),
            "提交反馈（打包并前往 GitHub ↗）", kind="primary", compact=True,
        )
        self._fb_submit_btn.pack(side="left")
        self._fb_export_btn = Pill(
            act_row, lambda: self._submit_feedback(open_github=False),
            "仅导出诊断包", compact=True,
        )
        self._fb_export_btn.pack(side="left", padx=(6, 0))
        self._fb_close_btn = Pill(act_row, self._close_feedback_dialog, "关闭", compact=True)
        self._fb_close_btn.pack(side="right")

        contact_bar = tk.Frame(footer, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER, padx=10, pady=6)
        contact_bar.pack(fill="x")
        tk.Label(contact_bar, text="其他反馈渠道：", bg=C.FIELD, fg=C.MUTED,
                 font=("Microsoft YaHei UI", 8)).pack(side="left")
        bili_lbl = tk.Label(
            contact_bar, text="B 站作者主页 ↗", bg=C.FIELD, fg=C.ACCENT_TEXT,
            cursor="hand2", font=("Microsoft YaHei UI", 8, "underline"),
        )
        bili_lbl.pack(side="left", padx=(2, 10))
        bili_lbl.bind("<Button-1>", lambda _: webbrowser.open(AUTHOR_BILIBILI_URL))

        tk.Label(contact_bar, text=f"邮箱：{AUTHOR_EMAIL}", bg=C.FIELD, fg=C.TEXT,
                 font=("Microsoft YaHei UI", 8)).pack(side="left")
        Pill(contact_bar, self._copy_feedback_email, "复制邮箱",
             compact=True, background=C.FIELD).pack(side="right")

        # 1. 问题分类
        cat_row = tk.Frame(body, bg=C.PANEL)
        cat_row.pack(fill="x", pady=(0, 8))
        tk.Label(cat_row, text="问题分类：", bg=C.PANEL, fg=C.TEXT,
                 font=("Microsoft YaHei UI", 9, "bold")).pack(side="left")
        default_cat = preset_category if preset_category in FEEDBACK_CATEGORIES else FEEDBACK_CATEGORIES[0]
        self._fb_category_var = tk.StringVar(value=default_cat)
        cat_box = ttk.Combobox(
            cat_row, textvariable=self._fb_category_var,
            values=FEEDBACK_CATEGORIES, state="readonly", width=22,
        )
        cat_box.pack(side="left", padx=(4, 0))

        # 2. 问题描述
        tk.Label(body, text="问题描述（复现步骤、所在地图或异常表现）：", bg=C.PANEL, fg=C.TEXT,
                 anchor="w", font=("Microsoft YaHei UI", 9)).pack(fill="x", pady=(0, 4))
        desc_wrap = tk.Frame(body, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER)
        desc_wrap.pack(fill="x", pady=(0, 8))
        self._fb_desc_text = tk.Text(
            desc_wrap, bg=C.FIELD, fg=C.TEXT, insertbackground=C.TEXT,
            relief="flat", borderwidth=0, highlightthickness=0,
            height=4, wrap="word", padx=8, pady=6, font=("Microsoft YaHei UI", 9),
        )
        self._fb_desc_text.pack(fill="both", expand=True)

        # 3. 脱敏日志选项与预览
        log_row = tk.Frame(body, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER, padx=8, pady=5)
        log_row.pack(fill="x", pady=(0, 8))
        self._fb_logs_toggle = ToggleSwitch(
            log_row, self._toggle_fb_include_logs,
            "附带脱敏运行日志与环境信息（自动隐藏用户名、Token 与内网 IP）",
            background=C.FIELD, compact=True,
        )
        self._fb_logs_toggle.set_state(True)
        self._fb_logs_toggle.pack(side="left", fill="x", expand=True)
        Pill(log_row, self._preview_feedback_summary, "预览摘要",
             compact=True, background=C.FIELD).pack(side="right", padx=(6, 0))

        # 4. 截图/文件附件区（自适应填充剩余中部空间，不挤压底部提交栏）
        att_card = tk.Frame(body, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER, padx=8, pady=6)
        att_card.pack(fill="both", expand=True)
        att_head = tk.Frame(att_card, bg=C.FIELD)
        att_head.pack(fill="x", pady=(0, 4))
        self._fb_att_summary = tk.StringVar(value="附带截图 / 文件（可选，单文件 ≤ 10MB，总计 ≤ 30MB）")
        tk.Label(att_head, textvariable=self._fb_att_summary, bg=C.FIELD, fg=C.TEXT,
                 anchor="w", font=("Microsoft YaHei UI", 8, "bold")).pack(side="left")

        att_btns = tk.Frame(att_card, bg=C.FIELD)
        att_btns.pack(fill="x", pady=(0, 4))
        Pill(att_btns, self._add_feedback_files, "添加截图/文件…",
             compact=True, background=C.FIELD).pack(side="left")
        Pill(att_btns, self._add_feedback_catch_shots, "从奇波截图添加…",
             compact=True, background=C.FIELD).pack(side="left", padx=(6, 0))
        Pill(att_btns, self._remove_selected_feedback_file, "移除选中",
             compact=True, background=C.FIELD).pack(side="right")
        Pill(att_btns, self._clear_feedback_files, "清空",
             compact=True, background=C.FIELD).pack(side="right", padx=(0, 6))

        list_wrap = tk.Frame(att_card, bg=C.PANEL, highlightthickness=1, highlightbackground=C.BORDER)
        list_wrap.pack(fill="both", expand=True)
        self._fb_att_list = DarkList(list_wrap, lambda _i: None, lambda _c: None)
        self._fb_att_list.canvas.configure(height=round(96 * widgets.SCALE))
        self._refresh_feedback_attachments()

    def _toggle_fb_include_logs(self):
        self._fb_include_logs = not getattr(self, "_fb_include_logs", True)
        if hasattr(self, "_fb_logs_toggle"):
            self._fb_logs_toggle.set_state(self._fb_include_logs)

    def _refresh_feedback_attachments(self):
        if self._fb_att_list is None:
            return
        rows = []
        total = 0
        kept = []
        for path in self._fb_attachments:
            if path.is_file():
                sz = path.stat().st_size
                total += sz
                kept.append(path)
                rows.append(Row(label=path.name, suffix=_format_size(sz)))
        self._fb_attachments = kept
        self._fb_att_list.set_rows(rows, selected=0 if rows else None)
        if rows:
            self._fb_att_summary.set(f"已选附件：{len(rows)} 个（共 {_format_size(total)}）")
        else:
            self._fb_att_summary.set("附带截图 / 文件（可选，单文件 ≤ 10MB，总计 ≤ 30MB）")

    def _append_feedback_paths(self, paths):
        existing = {p.resolve() for p in self._fb_attachments}
        for raw in paths or ():
            if not raw:
                continue
            p = Path(raw)
            try:
                res = p.resolve()
            except OSError:
                continue
            if res.is_file() and res not in existing:
                self._fb_attachments.append(res)
                existing.add(res)
        self._refresh_feedback_attachments()

    def _add_feedback_files(self):
        chosen = filedialog.askopenfilenames(
            parent=self.feedback_dialog or self.root,
            title="选择要附带的截图或文件",
            filetypes=(
                ("图片与日志文件", "*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.log;*.txt;*.json;*.zip"),
                ("所有文件", "*.*"),
            ),
        )
        self._append_feedback_paths(chosen)

    def _add_feedback_catch_shots(self):
        catches_dir = self._root_dir() / "data" / "catches"
        initial = str(catches_dir) if catches_dir.is_dir() else str(self._root_dir())
        chosen = filedialog.askopenfilenames(
            parent=self.feedback_dialog or self.root,
            title="选择奇波结算截图",
            initialdir=initial,
            filetypes=(("图片文件", "*.jpg;*.jpeg;*.png;*.webp"), ("所有文件", "*.*")),
        )
        self._append_feedback_paths(chosen)

    def _remove_selected_feedback_file(self):
        if self._fb_att_list is None:
            return
        idx = self._fb_att_list.selected
        if idx is not None and 0 <= idx < len(self._fb_attachments):
            self._fb_attachments.pop(idx)
            self._refresh_feedback_attachments()

    def _clear_feedback_files(self):
        self._fb_attachments = []
        self._refresh_feedback_attachments()

    def _copy_feedback_email(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(AUTHOR_EMAIL)
        if hasattr(self, "_fb_status_var"):
            self._fb_status_var.set(f"已复制反馈邮箱：{AUTHOR_EMAIL}")
        self.status.set(f"已复制反馈邮箱：{AUTHOR_EMAIL}")

    def _preview_feedback_summary(self):
        category = self._fb_category_var.get()
        desc = self._fb_desc_text.get("1.0", "end").strip()
        env_info = collect_environment_snapshot(self._collect_feedback_app_state())
        excerpt = ""
        if self._fb_include_logs:
            excerpt = extract_error_excerpt(read_recent_sanitized_logs(self._root_dir()))
        preview_txt = format_summary_text(category, desc, env_info, error_excerpt=excerpt)

        parent = self.feedback_dialog or self.root
        pop = tk.Toplevel(parent)
        pop.title("脱敏诊断摘要预览")
        pop.configure(bg=C.PANEL)
        pop.transient(parent)
        pop.geometry(f"{round(540 * widgets.SCALE)}x{round(400 * widgets.SCALE)}")
        try:
            pop.update_idletasks()
            hwnd = ancestor(pop.winfo_id(), 2) or pop.winfo_id()
            dark_title(hwnd, C.name == "dark")
            apply_window_chrome(hwnd, C.name == "dark", caption_hex=C.PANEL)
        except Exception:  # noqa: BLE001
            pass
        wrap = tk.Frame(pop, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER)
        wrap.pack(fill="both", expand=True, padx=12, pady=12)
        txt = tk.Text(
            wrap, bg=C.FIELD, fg=C.TEXT, relief="flat", borderwidth=0,
            highlightthickness=0, wrap="word", padx=8, pady=6,
            font=("Microsoft YaHei UI", 9),
        )
        sb = FluentScrollbar(wrap, txt.yview, background=C.FIELD)
        txt.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        txt.pack(side="left", fill="both", expand=True)
        txt.insert("1.0", preview_txt)
        txt.configure(state="disabled")
        pop.bind("<Escape>", lambda _: pop.destroy())

    def _submit_feedback(self, *, open_github=True):
        category = self._fb_category_var.get()
        desc = self._fb_desc_text.get("1.0", "end").strip()
        try:
            bundle = build_diagnostic_bundle(
                self._root_dir(),
                category=category,
                description=desc,
                include_logs=bool(self._fb_include_logs),
                attachments=self._fb_attachments,
                app_state=self._collect_feedback_app_state(),
            )
        except (FeedbackError, OSError) as error:
            logging.warning("生成诊断反馈包失败: %s", error, exc_info=True)
            messagebox.showerror(
                "生成失败", f"无法生成诊断反馈包：{error}",
                parent=self.feedback_dialog or self.root,
            )
            return

        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(bundle.summary_text)
        except tk.TclError:
            pass
        reveal_in_explorer(bundle.zip_path)
        if open_github:
            webbrowser.open(bundle.issue_url)
            msg = f"已生成 {bundle.zip_path.name}（{_format_size(bundle.total_bytes)}）并打开 GitHub Issue，拖入该文件即可提交"
        else:
            msg = f"已生成 {bundle.zip_path.name}（{_format_size(bundle.total_bytes)}），已复制摘要并选中文件，可直接发 B 站或邮箱"
        self._fb_status_var.set(msg)
        self.status.set(msg)
