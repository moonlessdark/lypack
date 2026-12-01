"""界面主题。

优先使用 **ttkbootstrap**（扁平化 ttk 主题，纯色绘制、重绘快）：

    pip install ttkbootstrap

选它的原因是性能：sv-ttk 这类 “PNG 贴图” 主题每个控件重绘都要做 alpha 合成，
实测本机 20 个按钮切页 200 ms、抽屉 36 ms/帧；ttkbootstrap 的 litera 主题是
纯色绘制，同样的页面约 35 ms、抽屉 6 ms/帧。若未安装或初始化失败，则回退到
clam + 同一套手工配色，功能完全不受影响。
"""

from __future__ import annotations

import os
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

try:  # 可选依赖：界面美化包
    import ttkbootstrap  # type: ignore
    HAS_TTKBOOTSTRAP = True
except Exception:  # pragma: no cover - 未安装时走回退主题
    ttkbootstrap = None  # type: ignore[assignment]
    HAS_TTKBOOTSTRAP = False

FONT_FAMILY = "Microsoft YaHei UI"
MONO_FAMILY = "Consolas"

# 布局按 96 DPI 的像素写死（设计稿尺寸），渲染时统一乘以系统缩放比例。
# 字号用 point 定义，Tk 会自己按 DPI 放大；但 width / height / padx / pady /
# 画布坐标这些是纯像素，不会自动缩放，必须走 Theme.px() 才不会在 150% 缩放下错位。
DESIGN_DPI = 96.0

# 界面主题：bootstrap = ttkbootstrap（推荐）、clam = 原生回退主题。
# 临时对比时设置环境变量 LYPACK_THEME=clam 即可，不用改代码。
THEME_ENV = "LYPACK_THEME"
BOOTSTRAP_THEME = "litera"


def use_bootstrap() -> bool:
    mode = (os.environ.get(THEME_ENV) or "bootstrap").strip().lower()
    return mode != "clam"


def ui_scale(root: tk.Misc) -> float:
    """当前显示器的缩放比例（96 DPI = 1.0，150% 缩放 = 1.5）。"""
    try:
        return max(0.5, root.winfo_fpixels("1i") / DESIGN_DPI)
    except tk.TclError:  # 窗口尚未创建完成时按 100% 处理
        return 1.0


# 调色板（页面底色 / 白色卡片 / 蓝色强调色），两个主题底座共用
COLORS = {
    "bg": "#FAFAFA",
    "surface": "#FFFFFF",
    "surface_alt": "#F5F6F8",
    "sidebar": "#1F2A30",
    "sidebar_alt": "#26343C",
    "border": "#E3E4E8",
    "ink": "#1C1C1C",
    "ink_soft": "#3B3B3B",
    "muted": "#6B6B6B",
    "accent": "#005FB8",
    "accent_dark": "#004C93",
    "accent_soft": "#E8F1FB",
    "gold": "#B8892B",
    "danger": "#C42B1C",
    "danger_soft": "#FDE7E9",
    "white": "#FFFFFF",
    "row_alt": "#F7F8FA",
    "select": "#E5F0FA",
}

# 圆角按钮配色（由 widgets.RoundButton 在 Canvas 上绘制，ttk 元素做不了圆角）。
# 默认按钮用浅灰底 + 描边，和白卡片 (#FFFFFF) / 页面底色 (#FAFAFA) 拉开对比；
# 空字符串表示“透明”，直接透出父容器底色。
BUTTON_PALETTE = {
    "default": {"fill": "#ECEEF2", "border": "#D2D6DD", "text": "#1C1C1C",
                "hover": "#E3E7EC", "press": "#D7DCE4"},
    "primary": {"fill": "#005FB8", "border": "#005FB8", "text": "#FFFFFF",
                "hover": "#0F6FC4", "press": "#004C93"},
    "soft": {"fill": "#F2F4F7", "border": "#DDE1E7", "text": "#3B3B3B",
             "hover": "#E9EDF2", "press": "#DEE4EB"},
    "ghost": {"fill": "", "border": "", "text": "#6B6B6B",
              "hover": "#EDF0F4", "press": "#E3E7ED"},
    "danger": {"fill": "#C42B1C", "border": "#C42B1C", "text": "#FFFFFF",
               "hover": "#D43726", "press": "#A9231A"},
}
BUTTON_DISABLED = {"fill": "#F3F4F6", "border": "#E3E5E9", "text": "#A9ACB1",
                   "hover": "#F3F4F6", "press": "#F3F4F6"}


class Theme:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.colors = COLORS
        self.scale = ui_scale(root)
        # 用 Font 对象而不是 (family, size) 元组：可以直接 measure() 量文字宽度，
        # 同时仍能作为 font= 参数传给控件。
        self.font = tkfont.Font(root=root, family=FONT_FAMILY, size=10)
        self.font_small = tkfont.Font(root=root, family=FONT_FAMILY, size=9)
        self.font_bold = tkfont.Font(root=root, family=FONT_FAMILY, size=10,
                                     weight="bold")
        self.font_title = tkfont.Font(root=root, family=FONT_FAMILY, size=16,
                                      weight="bold")
        self.font_subtitle = tkfont.Font(root=root, family=FONT_FAMILY, size=9)
        self.font_mono = tkfont.Font(root=root, family=MONO_FAMILY, size=10)
        self.style = ttk.Style(root)
        self.using_bootstrap = False

        if HAS_TTKBOOTSTRAP and use_bootstrap():
            try:
                self._setup_bootstrap()
                self.using_bootstrap = True
            except (tk.TclError, RuntimeError, TypeError):
                # 美化包加载失败时静默回退，保证界面仍可用
                self._setup_clam()
        else:
            self._setup_clam()

    def px(self, value: float) -> int:
        """把 96 DPI 设计稿上的像素值换算成当前 DPI 的实际像素。"""
        return int(round(value * self.scale))

    # ------------------------------------------------------ ttkbootstrap
    def _setup_bootstrap(self) -> None:
        assert ttkbootstrap is not None
        # 只借它的主题底座（滚动条 / 表格 / 输入框的默认绘制），配色仍由
        # _apply_palette() 统一接管，保证与 clam 回退时的观感一致。
        self.style = ttkbootstrap.Style(theme=BOOTSTRAP_THEME)
        self._apply_palette()

    def _install_fonts(self) -> None:
        """把 Tk 的默认字体统一替换成中文字体。"""
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont",
                     "TkCaptionFont", "TkSmallCaptionFont", "TkIconFont",
                     "TkTooltipFont"):
            try:
                tkfont.nametofont(name).configure(family=FONT_FAMILY)
            except tk.TclError:
                pass

    # ------------------------------------------------------------ 回退
    def _setup_clam(self) -> None:
        """未安装 ttkbootstrap 时的备用主题（同一套手工配色）。"""
        try:
            self.style.theme_use("clam")
        except tk.TclError:
            pass
        self._apply_palette()

    def _apply_palette(self) -> None:
        """手工配色：bootstrap / clam 两个底座共用。"""
        c = self.colors
        s = self.style
        self._install_fonts()

        # 全局默认
        self.root.configure(bg=c["bg"])
        s.configure(".", font=self.font, background=c["bg"], foreground=c["ink"],
                    bordercolor=c["border"], focuscolor=c["accent"],
                    troughcolor=c["surface_alt"], selectbackground=c["select"],
                    selectforeground=c["ink"])

        # Frames
        s.configure("App.TFrame", background=c["bg"])
        s.configure("Card.TFrame", background=c["surface"])
        s.configure("Surface.TFrame", background=c["surface"])
        s.configure("Alt.TFrame", background=c["surface_alt"])
        s.configure("Sidebar.TFrame", background=c["sidebar"])

        # Labels
        s.configure("TLabel", background=c["bg"], foreground=c["ink"])
        s.configure("Card.TLabel", background=c["surface"], foreground=c["ink"])
        s.configure("Alt.TLabel", background=c["surface_alt"], foreground=c["ink"])
        s.configure("Muted.TLabel", background=c["bg"], foreground=c["muted"])
        s.configure("MutedCard.TLabel", background=c["surface"], foreground=c["muted"])
        s.configure("Title.TLabel", background=c["surface"], foreground=c["ink"],
                    font=self.font_title)
        s.configure("Subtitle.TLabel", background=c["surface"], foreground=c["muted"],
                    font=self.font_subtitle)
        s.configure("Section.TLabel", background=c["surface"], foreground=c["ink"],
                    font=self.font_bold)
        s.configure("Status.TLabel", background=c["surface_alt"], foreground=c["muted"],
                    font=self.font_small)
        s.configure("Accent.TLabel", background=c["surface"], foreground=c["accent"],
                    font=self.font_bold)

        # 按钮不再走 ttk：统一用 widgets.RoundButton（Canvas 绘制，支持圆角和
        # 明确的状态色），所以这里不需要 TButton 系列样式。

        # Entries
        s.configure("TEntry", padding=self.px(6), relief="flat",
                    fieldbackground=c["surface"], foreground=c["ink"],
                    bordercolor=c["border"], lightcolor=c["border"],
                    darkcolor=c["border"], insertcolor=c["ink"])
        s.map("TEntry", bordercolor=[("focus", c["accent"])])

        # Combobox
        s.configure("TCombobox", padding=self.px(5), relief="flat",
                    fieldbackground=c["surface"], background=c["surface"],
                    foreground=c["ink"], bordercolor=c["border"],
                    arrowcolor=c["muted"], lightcolor=c["border"],
                    darkcolor=c["border"])
        s.map("TCombobox",
              fieldbackground=[("readonly", c["surface"])],
              bordercolor=[("focus", c["accent"])],
              arrowcolor=[("active", c["accent"])])

        # Notebook
        s.configure("TNotebook", background=c["bg"], borderwidth=0,
                    tabmargins=(0, self.px(6), 0, 0))
        s.configure("TNotebook.Tab", padding=(self.px(20), self.px(10)),
                    background=c["bg"],
                    foreground=c["muted"], font=self.font, borderwidth=0)
        s.map("TNotebook.Tab",
              background=[("selected", c["surface"])],
              foreground=[("selected", c["accent"]), ("active", c["ink"])],
              expand=[("selected", (0, 0, 0, 1))])

        # Treeview
        s.configure("Treeview", background=c["surface"],
                    fieldbackground=c["surface"], foreground=c["ink"],
                    rowheight=self.px(29), borderwidth=0, relief="flat",
                    font=self.font)
        s.map("Treeview",
              background=[("selected", c["select"])],
              foreground=[("selected", c["ink"])])
        s.configure("Treeview.Heading", background=c["surface_alt"],
                    foreground=c["muted"], relief="flat", borderwidth=0,
                    font=self.font_bold, padding=(self.px(8), self.px(7)))
        s.map("Treeview.Heading", background=[("active", c["accent_soft"])],
              foreground=[("active", c["accent"])])

        # Progressbar
        s.configure("Horizontal.TProgressbar", troughcolor=c["surface_alt"],
                    background=c["accent"], bordercolor=c["surface_alt"],
                    lightcolor=c["accent"], darkcolor=c["accent"],
                    thickness=self.px(6))

        # Separator / Scrollbar / PanedWindow
        s.configure("TSeparator", background=c["border"])
        s.configure("TPanedwindow", background=c["bg"])
        s.configure("Sash", sashthickness=self.px(6), background=c["bg"])
        s.configure("Vertical.TScrollbar", background=c["surface_alt"],
                    troughcolor=c["bg"], bordercolor=c["bg"],
                    arrowcolor=c["muted"], relief="flat")
        s.map("Vertical.TScrollbar", background=[("active", c["border"])])
        s.configure("Horizontal.TScrollbar", background=c["surface_alt"],
                    troughcolor=c["bg"], bordercolor=c["bg"],
                    arrowcolor=c["muted"], relief="flat")

        # Checkbutton / Radiobutton
        s.configure("TCheckbutton", background=c["surface"], foreground=c["ink"],
                    focuscolor=c["surface"])
        s.map("TCheckbutton", background=[("active", c["surface"])],
              indicatorcolor=[("selected", c["accent"]),
                              ("!selected", c["surface"])])

    def entry_font(self) -> tuple:
        return self.font


def set_windows_dpi_awareness() -> None:
    """尽量让高分屏显示清晰。"""
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
