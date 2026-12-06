"""使用说明与大世界刷新机制图解弹窗。"""
import os
import tkinter as tk
import webbrowser

from PIL import Image, ImageTk

from .capture import ancestor
from .feedback import AUTHOR_BILIBILI_URL, AUTHOR_EMAIL
from .mapdata import RESOURCES
from .routes import ROUTE_AUTHOR, ROUTE_VIDEO_TITLE, ROUTE_VIDEO_URL
from .theme import C, apply_window_chrome, dark_title, recolor
from .version import VERSION
from . import widgets
from .widgets import FluentScrollbar, Pill

REPO_URL = "https://github.com/Quiets16/APbetterMap-KiboOnly"
UPSTREAM_URL = "https://github.com/KaCarl19/APbetterMap"
GUIDE_AUTHOR = "坐看云起i"
GUIDE_AUTHOR_URL = "https://space.bilibili.com/108344724"
GUIDE_IMAGE_REL = ("assets", "refresh_guide.jpg")

USAGE_SECTIONS = (
    (
        "1. 自动定位与扫图覆盖",
        "游戏在全屏、无边框或窗口模式下均可正常运行，保持左上角小地图可见即可（支持国服/海外服自动识别；点击底部状态栏左侧「未找到游戏 / 选择窗口」或在「设置 → 目标窗口」可搜索并绑定云玩/串流窗口）。地图保留奇波、地区首领、奇波蛋与传送点位。"
        "按 Ctrl+Alt+S（或主窗单键 S / 顶栏「扫图」）开启今日扫图：骑乘状态覆盖半径 100 米、步行状态 35 米；每 15 秒自动触发一次覆盖扫描，"
        "按 1 / 2 / 3 切人或上下坐骑会立即重置冷却并触发扫描；记录每日北京时间 04:00 自动重置。"
        "侧栏「扫图」列表上方内置奇波/首领筛选框与「含已扫」开关：支持跨新芽山谷与弗利斯城邦搜索特定奇波并一键切图定位、地图高亮全部刷新点及一键「全览」。"
        "在地图上单击星脉/简易节点或地区首领可弹出确认浮卡并触发「自动传送」（含怯影之翼、森彩灵蝶、铁鬃霸主、巨刺凶鸟、角斗蜥、炎鬃霸主）或「自动追踪」（其他地区首领），双击可直接触发；执行期间本窗口默认退至后台，完成后按设置自动收起为小窗，过程中按 Esc、右键或手动移动鼠标可随时中止。"
        "定位与跟随已合并为顶栏单个按钮：定位丢失后地图会以黄点保留本次运行最后一次有效位置，拖动/缩放或失跟后按 Ctrl+Alt+F（或点顶栏「定位/跟随」/ 直接点击黄点）即可自动放大并居中定位到当前或最后一次位置（扫图/定位/切人/冲刺统一采用 Ctrl+Alt+<键> 全局热键，非管理员下也可在游戏前台生效，均可在「设置 → 快捷键」点按目标键快速改绑）。",
    ),
    (
        "2. 自动切人与自动冲刺",
        "在侧栏「扫图」卡片内可开启「自动切人」（间隔 1.0–15.0 秒可调，默认 2.8 秒，循环发送 1/2/3）"
        "与「自动冲刺」（检测到坐骑冲刺冷却完毕自动点按 Shift）。二者均仅在游戏前台且处于骑乘状态时触发（不依赖小地图定位），"
        "处于星结界面（无小地图且存在星结按钮与星结卡列）时自动暂停并禁止切人/冲刺；"
        "游戏内按下 T 解除骑乘时会立即停止触发，无需等待读屏刷新；默认开启「按住空格/Ctrl 暂停切人」（按住期间仍正常计时，松开约 0.35 秒后若已满间隔直接切人，可随时关闭），"
        "Alt / Win 始终安全暂停，自动冲刺在按住 Shift / Alt / Win 时暂停；"
        "可在「设置 → 快捷键」自定义全局开关热键（直接按目标键即可绑定为 Ctrl+Alt+<键>）。"
        "卡片内会显示当前管理员状态，若游戏以管理员权限运行，可直接点击「一键重启」以管理员身份重新启动本工具。",
    ),
    (
        "3. 特殊奇波自动定位、截图与记录",
        "定位成功后，程序会自动持续监测小地图中出现的特殊奇波标记（支持多只同时出现）：处于边缘指引时按首次出现方向推算约 100 米坐标，"
        "进入小地图内部后自动校准为精确位置，并在主窗口、悬浮小窗与手机端以传送点同等大图标常驻突出显示（展开态右键标点可单个移除，每日 04:00 自动重置）。"
        "捕捉异色 / 星彩 / 闪光（三星彩色天赋）奇波结算界面时，程序通过严格结算门控（过滤传送白屏过场与奇波详情页）与高频择优捕获自动保存稳定清晰截图至 data/catches/（玩家快速点击跳过也会将最佳暂存帧落盘保底）；"
        "支持「查看截图」图库预览及一键地图定位，也可手动点击「+ 异色」「+ 星彩」「+ 闪光」或「撤销」。",
    ),
    (
        "4. 悬浮小窗与窗口操作",
        "展开态采用 Windows 原生标题栏与边框，支持分屏贴靠与系统缩放，侧栏右边缘支持拖拽调宽并自动记忆；"
        "按 Ctrl+M（可在「设置 → 快捷键」修改）或点击顶栏右上角小窗图标切换至置顶穿透小窗；"
        "小窗顶部浮条实时显示区域、定位与扫图状态（未开启扫图显示「扫图未开启」，开启后同步显示骑乘与冲刺状态）；"
        "小窗右上角矢量按钮依次为缩小、放大、四向移动/调整大小（编辑态滚轮可调透明度，不超出屏幕边界）、展开窗口。",
    ),
    (
        "5. 内置扫图路线指引",
        "侧栏「路线」页签内置新芽山谷（全图扫图 / 极简甜品 / 幻蝶×影蝠定向）与弗利斯城邦（全图扫图 / 极简甜品）路线："
        "地图右下角可随时切换新芽山谷 / 弗利斯快速预览，支持「全览路线」、点选分段跳转起点、点分段右侧开关单独显隐，"
        "以及极简路线中的「可选 Boss 加餐」开关；路线会同步叠加在主窗口、悬浮小窗与手机局域网视图中。",
    ),
    (
        "6. 手机同步与深浅外观",
        "点击顶栏手机图标开启局域网同步，同一 Wi-Fi 下手机扫码即可查看实时位置、扫图进度与当前路线，"
        "并远程控制扫图开关、覆盖显隐与清空；点击「☀ / ☾」实时切换深色与浅色主题。",
    ),
    (
        "7. 更新检查、问题反馈与免责提示",
        f"本工具「蓝原更好的地图 · 一网打尽（APbetterMap-KiboOnly）v{VERSION}」基于开源项目 KaCarl19/APbetterMap 精简重构，"
        "仅保留大世界奇波扫图与特殊奇波刷取功能；如需宝箱、点位收集、自定义标记、画线等完整地图功能，请前往原仓库 KaCarl19/APbetterMap 下载。"
        "程序启动后会自动检查新版本（亦可在「设置 → 版本与反馈」手动检查，支持内置下载与一键解压覆盖）；遇到问题可点击「问题反馈 / 导出日志」一键打包脱敏日志与截图，前往 GitHub Issue、B 站作者主页或邮箱反馈。"
        "本工具仅供个人学习与游戏辅助，禁止商业用途。开启「自动切人 / 自动冲刺」时会通过系统接口发送键盘按键"
        "（不读写内存、不注入进程），相关使用风险由使用者自行承担。",
    ),
)


class HelpDialogMixin:
    """顶栏「?」使用说明与刷新机制图解弹窗。"""

    def _guide_image_path(self):
        candidates = (
            self._root_dir().joinpath(*GUIDE_IMAGE_REL),
            RESOURCES.joinpath(*GUIDE_IMAGE_REL),
        )
        for path in candidates:
            if path.is_file():
                return path
        return None

    def _close_help_dialog(self):
        self._help_source = None
        self._help_photo = None
        if getattr(self, "help_dialog", None) is not None and self.help_dialog.winfo_exists():
            self.help_dialog.destroy()
        self.help_dialog = None

    def _recolor_help_dialog(self, _mapping=None):
        win = getattr(self, "help_dialog", None)
        if win is not None and win.winfo_exists():
            try:
                hwnd = ancestor(win.winfo_id(), 2) or win.winfo_id()
                dark_title(hwnd, C.name == "dark")
                apply_window_chrome(hwnd, C.name == "dark", caption_hex=C.PANEL)
            except Exception:  # noqa: BLE001 — 标题栏改色失败不影响窗口使用
                pass

    def _open_guide_author(self):
        webbrowser.open(GUIDE_AUTHOR_URL)

    def _open_route_source(self):
        webbrowser.open(ROUTE_VIDEO_URL)

    def _open_repo_url(self):
        webbrowser.open(REPO_URL)

    def _open_upstream_url(self):
        webbrowser.open(UPSTREAM_URL)

    def _open_guide_image_file(self):
        path = self._guide_image_path()
        if path is not None and hasattr(os, "startfile"):
            try:
                os.startfile(str(path))
            except OSError:
                self.status.set(f"图解路径：{path}")

    def _render_guide_image(self):
        win = getattr(self, "help_dialog", None)
        if win is None or not win.winfo_exists() or getattr(self, "help_image_label", None) is None:
            return
        path = self._guide_image_path()
        if path is None:
            self._help_photo = None
            self.help_image_label.configure(image="", text="未找到刷新机制图解（assets/refresh_guide.jpg）")
            return
        img = getattr(self, "_help_source", None)
        if img is None:
            try:
                with Image.open(path) as raw:
                    img = raw.convert("RGB")
                self._help_source = img
            except OSError:
                self._help_photo = None
                self.help_image_label.configure(image="", text=f"无法读取刷新机制图解：{path.name}")
                return
        avail_w = max(480, self.help_canvas.winfo_width() - round(48 * widgets.SCALE))
        iw, ih = img.size
        max_upscale = max(1.0, widgets.SCALE * 0.9)
        scale = min(avail_w / iw, max_upscale)
        dw, dh = max(1, round(iw * scale)), max(1, round(ih * scale))
        if getattr(self, "_help_photo_size", None) == (dw, dh) and self._help_photo is not None:
            return
        resized = img if (dw, dh) == (iw, ih) else img.resize((dw, dh), Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(resized, master=win)
        self._help_photo = photo
        self._help_photo_size = (dw, dh)
        self.help_image_label.configure(image=photo, text="")

    def open_help_dialog(self):
        if getattr(self, "help_dialog", None) is not None and self.help_dialog.winfo_exists():
            self.help_dialog.deiconify()
            self.help_dialog.lift()
            return
        win = tk.Toplevel(self.root)
        win.title(f"蓝原更好的地图 · 一网打尽 v{VERSION} · 使用说明与刷新机制")
        try:
            sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        except tk.TclError:
            sw, sh = 1920, 1080
        win_w = min(max(680, sw - 80), max(1080, round(920 * widgets.SCALE)))
        win_h = min(max(500, sh - 80), max(780, round(680 * widgets.SCALE)))
        win.geometry(f"{win_w}x{win_h}")
        win.minsize(640, 460)
        win.configure(bg=C.PANEL)
        try:
            win.update_idletasks()
            hwnd = ancestor(win.winfo_id(), 2) or win.winfo_id()
            dark_title(hwnd, C.name == "dark")
            apply_window_chrome(hwnd, C.name == "dark", caption_hex=C.PANEL)
        except Exception:  # noqa: BLE001 — 标题栏改色失败不影响使用
            pass
        self.help_dialog = win
        self._help_source = None
        self._help_photo = None
        self._help_photo_size = None

        canvas = self.help_canvas = tk.Canvas(win, bg=C.PANEL, highlightthickness=0)
        scrollbar = FluentScrollbar(win, canvas.yview, background=C.PANEL)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        body = tk.Frame(canvas, bg=C.PANEL)
        body_id = canvas.create_window(0, 0, anchor="nw", window=body)

        def on_body_configure(_):
            canvas.configure(scrollregion=canvas.bbox("all"))

        def on_canvas_configure(event):
            canvas.itemconfigure(body_id, width=event.width)
            wrap = max(360, event.width - round(52 * widgets.SCALE))
            for lbl in self._help_wrap_labels:
                lbl.configure(wraplength=wrap)
            self._render_guide_image()

        def on_mousewheel(event):
            if canvas.yview() != (0.0, 1.0):
                canvas.yview_scroll(-int(event.delta / 120) * 3, "units")
                return "break"

        body.bind("<Configure>", on_body_configure)
        canvas.bind("<Configure>", on_canvas_configure)
        win.bind("<MouseWheel>", on_mousewheel)

        self._help_wrap_labels = []
        pad_x = round(14 * widgets.SCALE)
        pad_y = round(10 * widgets.SCALE)

        # 1. 软件使用说明卡片
        usage_card = tk.Frame(body, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER)
        usage_card.pack(fill="x", padx=pad_x, pady=(pad_y, round(8 * widgets.SCALE)))
        usage_head = tk.Frame(usage_card, bg=C.FIELD)
        usage_head.pack(fill="x", padx=12, pady=(10, 6))
        tk.Label(usage_head, text=f"软件使用说明（v{VERSION}）", bg=C.FIELD, fg=C.TEXT, anchor="w",
                 font=("Microsoft YaHei UI", 11, "bold")).pack(side="left")
        if hasattr(self, "open_feedback_dialog"):
            Pill(usage_head, self.open_feedback_dialog, "问题反馈 / 导出日志",
                 compact=True, background=C.FIELD).pack(side="right")
        if hasattr(self, "check_for_updates"):
            Pill(usage_head, lambda: self.check_for_updates(manual=True), "检查更新",
                 compact=True, background=C.FIELD).pack(side="right", padx=(0, 6))
        repo_row = tk.Frame(usage_card, bg=C.FIELD)
        repo_row.pack(fill="x", padx=12, pady=(0, 4))
        tk.Label(repo_row, text="项目仓库：", bg=C.FIELD, fg=C.MUTED,
                 font=("Microsoft YaHei UI", 8)).pack(side="left")
        self.help_repo_link = tk.Label(
            repo_row, text="Quiets16/APbetterMap-KiboOnly ↗", bg=C.FIELD, fg=C.ACCENT_TEXT,
            cursor="hand2", font=("Microsoft YaHei UI", 8, "underline"),
        )
        self.help_repo_link.pack(side="left")
        self.help_repo_link.bind("<Button-1>", lambda _: self._open_repo_url())
        tk.Label(repo_row, text="  ·  作者 B 站：", bg=C.FIELD, fg=C.MUTED,
                 font=("Microsoft YaHei UI", 8)).pack(side="left")
        self.help_bili_link = tk.Label(
            repo_row, text="作者主页 ↗", bg=C.FIELD, fg=C.ACCENT_TEXT,
            cursor="hand2", font=("Microsoft YaHei UI", 8, "underline"),
        )
        self.help_bili_link.pack(side="left")
        self.help_bili_link.bind("<Button-1>", lambda _: webbrowser.open(AUTHOR_BILIBILI_URL))
        tk.Label(repo_row, text=f"  ·  邮箱：{AUTHOR_EMAIL}  ·  原仓库：", bg=C.FIELD, fg=C.MUTED,
                 font=("Microsoft YaHei UI", 8)).pack(side="left")
        self.help_upstream_link = tk.Label(
            repo_row, text="KaCarl19/APbetterMap ↗", bg=C.FIELD, fg=C.ACCENT_TEXT,
            cursor="hand2", font=("Microsoft YaHei UI", 8, "underline"),
        )
        self.help_upstream_link.pack(side="left")
        self.help_upstream_link.bind("<Button-1>", lambda _: self._open_upstream_url())
        for heading, desc in USAGE_SECTIONS:
            tk.Label(usage_card, text=heading, bg=C.FIELD, fg=C.ACCENT_TEXT, anchor="w",
                     font=("Microsoft YaHei UI", 9, "bold")).pack(fill="x", padx=12, pady=(4, 1))
            desc_lbl = tk.Label(usage_card, text=desc, bg=C.FIELD, fg=C.TEXT, anchor="w",
                                justify="left", font=("Microsoft YaHei UI", 9), wraplength=820)
            desc_lbl.pack(fill="x", padx=12, pady=(0, 4))
            self._help_wrap_labels.append(desc_lbl)
        tk.Frame(usage_card, bg=C.FIELD, height=6).pack()

        # 2. 内置扫图路线来源卡片
        route_card = tk.Frame(body, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER)
        route_card.pack(fill="x", padx=pad_x, pady=(0, round(8 * widgets.SCALE)))
        route_head = tk.Frame(route_card, bg=C.FIELD)
        route_head.pack(fill="x", padx=12, pady=(10, 4))
        tk.Label(route_head, text="内置扫图路线与出处", bg=C.FIELD, fg=C.TEXT, anchor="w",
                 font=("Microsoft YaHei UI", 11, "bold")).pack(side="left")

        route_credit = tk.Frame(route_card, bg=C.FIELD)
        route_credit.pack(fill="x", padx=12, pady=(0, 4))
        tk.Label(route_credit, text=f"攻略作者：@{ROUTE_AUTHOR}  ·  原视频：", bg=C.FIELD, fg=C.MUTED,
                 font=("Microsoft YaHei UI", 9)).pack(side="left")
        self.help_route_link = tk.Label(
            route_credit,
            text=f"{ROUTE_VIDEO_TITLE} ↗",
            bg=C.FIELD,
            fg=C.ACCENT_TEXT,
            cursor="hand2",
            font=("Microsoft YaHei UI", 9, "underline"),
        )
        self.help_route_link.pack(side="left")
        self.help_route_link.bind("<Button-1>", lambda _: self._open_route_source())

        route_note = tk.Label(
            route_card,
            text="内置路线依据上述一图流视频中的扫图路线绘制为纯矢量坐标数据，软件不附带原始攻略图片，仅供个人非商业学习与跑图参考。",
            bg=C.FIELD, fg=C.MUTED, anchor="w", justify="left", font=("Microsoft YaHei UI", 8), wraplength=820,
        )
        route_note.pack(fill="x", padx=12, pady=(0, 10))
        self._help_wrap_labels.append(route_note)

        # 3. 大世界刷新机制图解与出处卡片
        guide_card = tk.Frame(body, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER)
        guide_card.pack(fill="x", padx=pad_x, pady=(0, pad_y))
        head_row = tk.Frame(guide_card, bg=C.FIELD)
        head_row.pack(fill="x", padx=12, pady=(10, 4))
        tk.Label(head_row, text="大世界扫描 / 加载与刷新机制图解", bg=C.FIELD, fg=C.TEXT, anchor="w",
                 font=("Microsoft YaHei UI", 11, "bold")).pack(side="left")
        Pill(head_row, self._open_guide_image_file, "查看原图", compact=True,
             background=C.FIELD).pack(side="right")

        credit_row = tk.Frame(guide_card, bg=C.FIELD)
        credit_row.pack(fill="x", padx=12, pady=(0, 4))
        tk.Label(credit_row, text="原图出处与制图作者：", bg=C.FIELD, fg=C.MUTED,
                 font=("Microsoft YaHei UI", 9)).pack(side="left")
        self.help_author_link = tk.Label(
            credit_row,
            text=f"@{GUIDE_AUTHOR}（点击跳转 B 站作者主页 ↗）",
            bg=C.FIELD,
            fg=C.ACCENT_TEXT,
            cursor="hand2",
            font=("Microsoft YaHei UI", 9, "underline"),
        )
        self.help_author_link.pack(side="left")
        self.help_author_link.bind("<Button-1>", lambda _: self._open_guide_author())

        thanks_lbl = tk.Label(
            guide_card,
            text="图解版本：V2.0（原图注明欢迎自由转载使用） · 特别鸣谢：星原档案室（蓝色星原 Wiki）、御坂1379号（Wiki 作者）",
            bg=C.FIELD, fg=C.MUTED, anchor="w", justify="left", font=("Microsoft YaHei UI", 8), wraplength=820,
        )
        thanks_lbl.pack(fill="x", padx=12, pady=(0, 8))
        self._help_wrap_labels.append(thanks_lbl)

        self.help_image_label = tk.Label(guide_card, bg=C.CANVAS, fg=C.MUTED, text="正在加载刷新机制图解…",
                                         cursor="hand2", font=("Microsoft YaHei UI", 9))
        self.help_image_label.pack(fill="x", padx=12, pady=(0, 12))
        self.help_image_label.bind("<Button-1>", lambda _: self._open_guide_image_file())

        win.protocol("WM_DELETE_WINDOW", self._close_help_dialog)
        win.after_idle(self._render_guide_image)
