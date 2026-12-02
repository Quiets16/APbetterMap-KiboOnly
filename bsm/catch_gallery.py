"""特殊奇波结算截图图库弹窗与原图缓存预览。"""
import os
import tkinter as tk

import cv2
from PIL import Image, ImageTk

from .imageio import imread_any
from .mapdata import REGIONS, ROOT
from .theme import C
from .widgets import Pill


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
            self.status.set(f"截图目录：{catches_dir}")

    def _close_catch_gallery(self):
        self._gallery_source = None
        self._gallery_photo = None
        if self.catch_gallery is not None and self.catch_gallery.winfo_exists():
            self.catch_gallery.destroy()

    def open_catch_gallery(self):
        if self.catch_gallery is not None and self.catch_gallery.winfo_exists():
            self.refresh_catch_gallery()
            self.catch_gallery.deiconify()
            self.catch_gallery.lift()
            return
        win = tk.Toplevel(self.root)
        win.title("特殊奇波截图记录")
        win.geometry("920x580")
        win.minsize(640, 420)
        win.configure(bg=C.PANEL)
        self.catch_gallery = win

        body = tk.Frame(win, bg=C.PANEL)
        body.pack(fill="both", expand=True, padx=10, pady=10)

        left = tk.Frame(body, bg=C.FIELD, width=250, highlightthickness=1, highlightbackground=C.BORDER)
        left.pack(side="left", fill="y", padx=(0, 8))
        left.pack_propagate(False)
        tk.Label(left, text="捕捉记录（含历史截图）", bg=C.FIELD, fg=C.TEXT, anchor="w",
                 font=("Microsoft YaHei UI", 9, "bold")).pack(fill="x", padx=8, pady=(8, 4))
        self.gallery_list = tk.Listbox(
            left, bg=C.FIELD, fg=C.TEXT, selectbackground=C.SELECTED, selectforeground=C.TEXT,
            borderwidth=0, highlightthickness=0, activestyle="none", font=("Microsoft YaHei UI", 9),
        )
        self.gallery_list.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        self.gallery_list.bind("<<ListboxSelect>>", lambda _: self._show_gallery_selection())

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

    def refresh_catch_gallery(self):
        if self.catch_gallery is None or not self.catch_gallery.winfo_exists():
            return
        self._gallery_items = self._collect_catch_gallery_items()
        self.gallery_list.delete(0, tk.END)
        for item in self._gallery_items:
            self.gallery_list.insert(tk.END, item["title"])
        if self._gallery_items:
            self.gallery_list.selection_clear(0, tk.END)
            self.gallery_list.selection_set(0)
            self.gallery_list.activate(0)
        self._show_gallery_selection()

    def _selected_gallery_item(self):
        if self.catch_gallery is None or not self.catch_gallery.winfo_exists():
            return None
        sel = self.gallery_list.curselection()
        if not sel:
            return None
        idx = sel[0]
        return self._gallery_items[idx] if 0 <= idx < len(self._gallery_items) else None

    def _load_gallery_image(self, path):
        try:
            mtime = path.stat().st_mtime_ns
        except OSError:
            return None
        cached = getattr(self, "_gallery_source", None)
        if cached is not None and cached[0] == path and cached[1] == mtime:
            return cached[2]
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
                pass
