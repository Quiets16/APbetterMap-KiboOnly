"""特殊奇波结算截图图库弹窗与原图缓存预览。"""
import logging
import os
import tkinter as tk

from PIL import Image, ImageTk

from .capture import ancestor
from .mapdata import REGIONS, ROOT
from .theme import C, apply_window_chrome, dark_title, recolor
from . import widgets
from .widgets import DarkList, Pill, Row


class CatchGalleryMixin:
    """特殊奇波截图列表、原图缓存缩放预览与地图定位跳转。"""

    def _collect_catch_gallery_items(self):
        items = []
        seen_paths = set()
        root_dir = self._root_dir()
        for entry in reversed(self.sweep.catches):
            rel = entry.get("image", "")
            abs_path = (root_dir / rel).resolve() if rel else None
            if abs_path is not None:
                seen_paths.add(abs_path)
            tag = entry.get("name") or entry.get("prefix") or "闪光奇波"
            if entry.get("shiny") and "闪" not in tag:
                tag = f"{tag} · 闪光"
            reg_name = REGIONS.get(entry.get("region", ""), entry.get("region", ""))
            has_file = abs_path is not None and abs_path.is_file()
            items.append({
                "title": f"{entry.get('time', '')} {tag}{' [图]' if has_file else ' [无图]'}".strip(),
                "detail": f"{self.sweep.day} {entry.get('time', '')} · {reg_name} · {tag}",
                "path": abs_path if has_file else None,
                "region": entry.get("region"),
                "x": entry.get("x"),
                "y": entry.get("y"),
            })
        catches_dir = root_dir / "data" / "catches"
        if catches_dir.is_dir():
            files = sorted(
                (p for p in catches_dir.rglob("*.jpg") if p.is_file()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for path in files:
                resolved = path.resolve()
                if resolved in seen_paths:
                    continue
                items.append({
                    "title": f"{path.parent.name} {path.stem}",
                    "detail": f"{path.parent.name} · {path.name}",
                    "path": resolved,
                    "region": None,
                    "x": None,
                    "y": None,
                })
        return items

    def _root_dir(self):
        return ROOT

    def open_catch_folder(self):
        catches_dir = self._root_dir() / "data" / "catches"
        try:
            catches_dir.mkdir(parents=True, exist_ok=True)
            if hasattr(os, "startfile"):
                os.startfile(str(catches_dir))
        except OSError:
            logging.warning("打开特殊奇波截图目录失败: %s", catches_dir, exc_info=True)
            self.status.set(f"截图目录：{catches_dir}")

    def _close_catch_gallery(self):
        self._gallery_source = None
        self._gallery_photo = None
        if self.catch_gallery is not None and self.catch_gallery.winfo_exists():
            self.catch_gallery.destroy()
        self.catch_gallery = None

    def _recolor_catch_gallery(self, _mapping=None):
        win = getattr(self, "catch_gallery", None)
        if win is not None and win.winfo_exists():
            try:
                hwnd = ancestor(win.winfo_id(), 2) or win.winfo_id()
                dark_title(hwnd, C.name == "dark")
                apply_window_chrome(hwnd, C.name == "dark", caption_hex=C.PANEL)
            except Exception:  # noqa: BLE001 — 标题栏改色失败不影响窗口使用
                pass

    def open_catch_gallery(self):
        if self.catch_gallery is not None and self.catch_gallery.winfo_exists():
            self.refresh_catch_gallery()
            self.catch_gallery.deiconify()
            self.catch_gallery.lift()
            return
        win = tk.Toplevel(self.root)
        win.title("特殊奇波截图记录")
        win.geometry(f"{round(920 * widgets.SCALE)}x{round(580 * widgets.SCALE)}")
        win.minsize(round(640 * widgets.SCALE), round(420 * widgets.SCALE))
        win.configure(bg=C.PANEL)
        try:
            win.update_idletasks()
            hwnd = ancestor(win.winfo_id(), 2) or win.winfo_id()
            dark_title(hwnd, C.name == "dark")
            apply_window_chrome(hwnd, C.name == "dark", caption_hex=C.PANEL)
        except Exception:  # noqa: BLE001
            pass
        self.catch_gallery = win

        body = tk.Frame(win, bg=C.PANEL)
        body.pack(fill="both", expand=True, padx=10, pady=10)

        left = tk.Frame(body, bg=C.FIELD, width=round(270 * widgets.SCALE),
                        highlightthickness=1, highlightbackground=C.BORDER)
        left.pack(side="left", fill="y", padx=(0, 8))
        left.pack_propagate(False)
        tk.Label(left, text="捕捉记录（含历史截图）", bg=C.FIELD, fg=C.TEXT, anchor="w",
                 font=("Microsoft YaHei UI", 9, "bold")).pack(fill="x", padx=10, pady=(8, 4))
        list_wrap = tk.Frame(left, bg=C.FIELD)
        list_wrap.pack(fill="both", expand=True, padx=4, pady=(0, 6))
        self.gallery_list = DarkList(list_wrap, self._on_gallery_select, lambda _cat: None)
        self.gallery_list.canvas.bind("<Double-Button-1>", lambda _: self._open_selected_catch_file())
        self.gallery_list.canvas.bind("<Up>", lambda _: self._step_gallery(-1))
        self.gallery_list.canvas.bind("<Down>", lambda _: self._step_gallery(1))

        right = tk.Frame(body, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER)
        right.pack(side="right", fill="both", expand=True)
        self.gallery_info = tk.StringVar(value="暂无截图记录")
        tk.Label(right, textvariable=self.gallery_info, bg=C.FIELD, fg=C.TEXT, anchor="w",
                 font=("Microsoft YaHei UI", 9)).pack(fill="x", padx=10, pady=(8, 4))
        self.gallery_preview = tk.Label(right, bg=C.CANVAS, fg=C.MUTED, text="暂无截图",
                                        font=("Microsoft YaHei UI", 10))
        self.gallery_preview.pack(fill="both", expand=True, padx=10, pady=4)
        self.gallery_preview.bind("<Configure>", lambda _: self._show_gallery_selection())

        btn_bar = tk.Frame(right, bg=C.FIELD)
        btn_bar.pack(fill="x", padx=10, pady=(4, 8))
        Pill(btn_bar, self._jump_to_gallery_catch, "定位到地图", compact=True, background=C.FIELD).pack(
            side="left", padx=(0, 6))
        Pill(btn_bar, self._open_selected_catch_file, "打开原图", compact=True, background=C.FIELD).pack(
            side="left", padx=(0, 6))
        Pill(btn_bar, self.open_catch_folder, "打开文件夹", compact=True, background=C.FIELD).pack(side="left")

        win.protocol("WM_DELETE_WINDOW", self._close_catch_gallery)
        self.refresh_catch_gallery()

    def _on_gallery_select(self, _index):
        self._show_gallery_selection()

    def _step_gallery(self, delta):
        res = self.gallery_list.step(delta)
        self._show_gallery_selection()
        return res

    def refresh_catch_gallery(self):
        if self.catch_gallery is None or not self.catch_gallery.winfo_exists():
            return
        self._gallery_items = self._collect_catch_gallery_items()
        rows = [Row(label=item["title"]) for item in self._gallery_items]
        selected = 0 if rows else None
        self.gallery_list.set_rows(rows, selected=selected)
        self._show_gallery_selection()

    def _selected_gallery_item(self):
        if self.catch_gallery is None or not self.catch_gallery.winfo_exists():
            return None
        idx = self.gallery_list.selected
        if idx is None:
            return None
        return self._gallery_items[idx] if 0 <= idx < len(self._gallery_items) else None

    def _load_gallery_image(self, path):
        try:
            mtime = path.stat().st_mtime_ns
        except OSError:
            logging.warning("读取特殊奇波截图文件信息失败: %s", path, exc_info=True)
            return None
        cached = getattr(self, "_gallery_source", None)
        if cached is not None and cached[0] == path and cached[1] == mtime:
            return cached[2]
        import cv2
        from .imageio import imread_any
        bgr = imread_any(path)
        if bgr is None or bgr.size == 0:
            self._gallery_source = None
            return None
        img = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        self._gallery_source = (path, mtime, img)
        return img

    def _show_gallery_selection(self):
        item = self._selected_gallery_item()
        if item is None:
            self._gallery_source = None
            self._gallery_photo = None
            self.gallery_info.set("暂无特殊奇波截图记录")
            self.gallery_preview.configure(image="", text="触发特殊奇波抓捕结算后会自动保存截图到这里")
            return
        self.gallery_info.set(item["detail"])
        path = item["path"]
        if path is None or not path.is_file():
            self._gallery_source = None
            self._gallery_photo = None
            self.gallery_preview.configure(image="", text="该记录未关联截图文件（手动添加或文件已移除）")
            return
        img = self._load_gallery_image(path)
        if img is None:
            self._gallery_photo = None
            self.gallery_preview.configure(image="", text=f"无法读取截图：{path.name}")
            return
        pw = max(320, self.gallery_preview.winfo_width() - 8)
        ph = max(200, self.gallery_preview.winfo_height() - 8)
        iw, ih = img.size
        scale = min(pw / iw, ph / ih, 1.0)
        dw, dh = max(1, round(iw * scale)), max(1, round(ih * scale))
        if dw != iw or dh != ih:
            img = img.resize((dw, dh), Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(img)
        self._gallery_photo = photo
        self.gallery_preview.configure(image=photo, text="")

    def _jump_to_gallery_catch(self):
        item = self._selected_gallery_item()
        if not item or not item.get("region") or item.get("x") is None or item.get("y") is None:
            return
        self.follow = False
        self.update_follow()
        self.set_region(item["region"])
        self.center = (float(item["x"]), float(item["y"]))
        self.request_draw()

    def _open_selected_catch_file(self):
        item = self._selected_gallery_item()
        if item and item["path"] is not None and item["path"].is_file() and hasattr(os, "startfile"):
            try:
                os.startfile(str(item["path"]))
            except OSError:
                logging.warning("调用系统查看器打开截图失败: %s", item["path"], exc_info=True)
