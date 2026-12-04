"""主窗口。"""

from __future__ import annotations

import re
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk

from ..changelog import RELEASES
from ..core.config import Config
from ..version import APP_NAME, APP_VERSION, BUILD_INFO
from .archive_tab import ArchiveTab
from .dialogs import ClearCacheDialog, HelpDialog, MessageDialog
from .swap_tab import SwapTab
from .theme import FONT_FAMILY, Theme, set_windows_dpi_awareness
from .update_dialog import UpdateDialog
from .widgets import GradientBar, RoundButton, StatusBar, rounded_rect

try:  # 可选：拖拽打开 .package（pip install tkinterdnd2）
    from tkinterdnd2 import DND_FILES, TkinterDnD  # type: ignore
    _BaseTk = TkinterDnD.Tk
    _HAS_DND = True
except Exception:  # pragma: no cover
    _BaseTk = tk.Tk
    _HAS_DND = False
    DND_FILES = "DND_Files"


class App(_BaseTk):
    def __init__(self, initial_path: str | None = None) -> None:
        set_windows_dpi_awareness()
        super().__init__()
        self.config_data = Config()
        self.title(f"{APP_NAME}  v{APP_VERSION}")
        # 主题要先建：它提供 px()，后面的尺寸全部按当前 DPI 换算
        self.theme = Theme(self)
        self.minsize(self.theme.px(1040), self.theme.px(720))
        geom = self.config_data.get("window_geometry")
        if geom:
            self._restore_geometry(geom)
        else:
            self._center_window(1180, 760)
        self._build()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        if initial_path:
            self.after(200, lambda: self.archive.load_package(initial_path))
        self._enable_dnd()

    # ------------------------------------------------------------------ UI
    def _build(self) -> None:
        c = self.theme.colors
        px = self.theme.px
        self.configure(bg=c["bg"])

        GradientBar(self, self.theme, height=px(4)).pack(fill="x")

        header = tk.Frame(self, bg=c["surface"], height=px(84))
        header.pack(fill="x")
        header.pack_propagate(False)
        tk.Frame(self, bg=c["border"], height=1).pack(fill="x")

        logo = tk.Canvas(header, width=px(46), height=px(46), bg=c["surface"],
                         highlightthickness=0)
        logo.pack(side="left", padx=(px(20), px(12)), pady=px(19))
        rounded_rect(logo, px(2), px(3), px(45), px(46), px(12),
                     fill="#E4EEF9", outline="")
        rounded_rect(logo, px(1), px(1), px(44), px(44), px(12),
                     fill=c["accent"], outline="")
        logo.create_text(px(23), px(23), text="蓝", fill="white",
                         font=(FONT_FAMILY, 16, "bold"))

        titles = tk.Frame(header, bg=c["surface"])
        titles.pack(side="left", pady=px(18))
        tk.Label(titles, text=APP_NAME, bg=c["surface"], fg=c["ink"],
                 font=self.theme.font_title, anchor="w").pack(anchor="w")
        tk.Label(titles, text="九阴真经资源包解包 / 打包 / 换装工具 (Python重构版)",
                 bg=c["surface"], fg=c["muted"], font=self.theme.font_subtitle,
                 anchor="w").pack(anchor="w", pady=(2, 0))

        right = tk.Frame(header, bg=c["surface"])
        right.pack(side="right", padx=px(20))

        RoundButton(right, self.theme, "清理缓存", variant="ghost",
                    command=self._clear_cache).pack(side="left", padx=(0, px(16)))
        RoundButton(right, self.theme, "更新说明", variant="ghost",
                    command=self._show_changelog).pack(side="left", padx=(0, px(16)))
        RoundButton(right, self.theme, "使用说明", variant="ghost",
                    command=self._show_help).pack(side="left", padx=(0, px(16)))

        meta = tk.Frame(right, bg=c["surface"])
        meta.pack(side="left")
        badge = tk.Canvas(meta, width=px(64), height=px(24), bg=c["surface"],
                          highlightthickness=0)
        badge.pack(anchor="e")
        rounded_rect(badge, 0, 0, px(63), px(23), px(11),
                     fill=c["accent_soft"], outline="")
        badge.create_text(px(32), px(12), text=f"v{APP_VERSION}", fill=c["accent"],
                          font=(FONT_FAMILY, 9, "bold"))
        tk.Label(meta, text=BUILD_INFO, bg=c["surface"], fg=c["muted"],
                 font=(FONT_FAMILY, 8)).pack(anchor="e", pady=(px(3), 0))

        # 内容区（先放底部状态栏，避免被内容区挤压）
        content = tk.Frame(self, bg=c["bg"])
        self.status = StatusBar(self, self.theme)
        self.status.pack(fill="x", side="bottom")
        content.pack(fill="both", expand=True)

        self.notebook = ttk.Notebook(content)
        self.notebook.pack(fill="both", expand=True, padx=px(12), pady=(px(8), 0))

        self.archive = ArchiveTab(self.notebook, self.theme, self.status, self.config_data, self)
        self.notebook.add(self.archive, text="  资源包管理  ")

        self.swap = SwapTab(self.notebook, self.theme, self.status, self.config_data, self)
        self.notebook.add(self.swap, text="  一键换装  ")

        self.about = self._build_about(self.notebook)
        self.notebook.add(self.about, text="  关于  ")

        self._bind_keys()
        self.status.set_message("就绪")

    def _status_placeholder(self) -> StatusBar:
        return self.status

    def _restore_geometry(self, geom: str) -> None:
        """恢复上次的窗口位置。

        config.json 里存的是 **96 DPI 设计尺寸**（宽x高），不是物理像素，
        这样同一个配置在 100% / 150% 缩放的机器上都能还原成同样大的窗口。
        """
        m = re.fullmatch(r"(\d+)x(\d+)([+-]\d+)([+-]\d+)", geom.strip())
        if not m:
            self._center_window(1180, 760)
            return
        w = self.theme.px(int(m.group(1)))
        h = self.theme.px(int(m.group(2)))
        w, h, x, y = self._fit_to_work_area(w, h, int(m.group(3)), int(m.group(4)))
        self.geometry(f"{w}x{h}+{x}+{y}")

    def _fit_to_work_area(self, w: int, h: int, x: int, y: int) -> tuple[int, int, int, int]:
        """把窗口压回所在显示器的工作区。

        旧配置可能来自另一种分辨率 / 缩放，直接套用会把右下角推到屏幕外；
        窗口尺寸按 DPI 放大后更容易触发，所以恢复坐标时必须收敛一次。
        """
        try:
            import ctypes
            from ctypes import wintypes

            class MONITORINFO(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD),
                    ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD),
                ]

            user32 = ctypes.windll.user32
            user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
            user32.MonitorFromPoint.restype = wintypes.HMONITOR
            user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR,
                                               ctypes.POINTER(MONITORINFO)]
            user32.GetMonitorInfoW.restype = wintypes.BOOL

            # MONITOR_DEFAULTTONEAREST = 2：按窗口中心判定落在哪台显示器
            point = wintypes.POINT(x + w // 2, y + h // 2)
            info = MONITORINFO()
            info.cbSize = ctypes.sizeof(MONITORINFO)
            if user32.GetMonitorInfoW(user32.MonitorFromPoint(point, 2),
                                      ctypes.byref(info)):
                work = info.rcWork
                w = min(w, work.right - work.left)
                h = min(h, work.bottom - work.top)
                x = max(work.left, min(x, work.right - w))
                y = max(work.top, min(y, work.bottom - h))
        except Exception:  # 取不到工作区时按原样使用，不影响启动
            pass
        return w, h, x, y

    def _geometry_for_config(self) -> str:
        """把当前物理尺寸折回 96 DPI 设计尺寸后写入配置。"""
        m = re.fullmatch(r"(\d+)x(\d+)([+-]\d+)([+-]\d+)", self.geometry())
        if not m:
            return self.geometry()
        w = round(int(m.group(1)) / self.theme.scale)
        h = round(int(m.group(2)) / self.theme.scale)
        return f"{w}x{h}{m.group(3)}{m.group(4)}"

    def _center_window(self, w: int, h: int) -> None:
        """按 Windows 任务栏工作区居中，避免窗口底部被任务栏遮住。"""
        px = self.theme.px
        w_px, h_px = px(w), px(h)
        try:
            import ctypes
            from ctypes import wintypes

            rect = wintypes.RECT()
            # SPI_GETWORKAREA = 0x0030
            ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
            wa_w = rect.right - rect.left
            wa_h = rect.bottom - rect.top
            if wa_w > 0 and wa_h > 0:
                w_px = min(w_px, max(px(1040), wa_w - px(40)))
                h_px = min(h_px, max(px(720), wa_h - px(40)))
                x = rect.left + max(0, (wa_w - w_px) // 2)
                y = rect.top + max(0, (wa_h - h_px) // 2)
                self.geometry(f"{w_px}x{h_px}+{x}+{y}")
                return
        except Exception:
            pass
        self.geometry(f"{w_px}x{h_px}")

    def _build_about(self, parent) -> tk.Frame:
        c = self.theme.colors
        px = self.theme.px
        frame = tk.Frame(parent, bg=c["bg"])
        outer = tk.Frame(frame, bg=c["bg"])
        outer.pack(fill="both", expand=True, padx=px(14), pady=px(12))

        card = tk.Frame(outer, bg=c["surface"], highlightthickness=1,
                        highlightbackground=c["border"])
        card.pack(fill="both", expand=True)
        pad = tk.Frame(card, bg=c["surface"])
        pad.pack(fill="both", expand=True, padx=px(22), pady=px(18))

        tk.Label(pad, text=APP_NAME, bg=c["surface"], fg=c["ink"],
                 font=("Microsoft YaHei UI", 18, "bold"), anchor="w").pack(fill="x")
        tk.Label(pad, text=f"版本 {APP_VERSION} · {BUILD_INFO}", bg=c["surface"],
                 fg=c["muted"], font=self.theme.font_small, anchor="w").pack(
            fill="x", pady=(px(2), px(12)))

        body = tk.Frame(pad, bg=c["surface"])
        body.pack(fill="both", expand=True)

        text = tk.Text(body, bd=0, highlightthickness=0, bg=c["surface"],
                       fg=c["ink_soft"], font=(FONT_FAMILY, 10),
                       wrap="word", spacing1=px(2), spacing3=px(2))
        scroll = ttk.Scrollbar(body, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)

        text.tag_configure("h", font=(FONT_FAMILY, 11, "bold"), foreground=c["accent"],
                           spacing1=px(10), spacing3=px(4))
        text.tag_configure("body", lmargin1=px(16), lmargin2=px(16), spacing3=px(3))
        text.tag_configure("tribute", lmargin1=px(16), lmargin2=px(16), spacing3=px(3),
                           foreground=c["ink"])
        text.tag_configure("sign", lmargin1=px(16), lmargin2=px(16), spacing1=px(4),
                           foreground=c["accent"], font=(FONT_FAMILY, 10, "bold"))
        sections = [
            ("功能", [
                "打开、浏览、搜索 .package / .patch 资源包",
                "一键解压全部或选中文件，自动生成 .BAK 备份与 配置.LYS",
                "把文件夹重新打包为 PCK0 资源包（自动沿用时间戳与顺序）",
                "直接编辑资源包：替换、添加、删除条目",
                "内置图片预览，支持 DDS（DXT1/3/5）等格式",
                "一键换装：外观修改可随时恢复，不会影响游戏官方文件",
            ]),
            ("换装与恢复", [
                "换装只保存本次外观变化，不会改动游戏官方文件，"
                "也不需要提前备份整包",
                "可在“替换记录”里恢复单件装备，也可一键撤销全部换装",
                "恢复后游戏会回到修改前的原始外观",
                "旧版换装记录仍可恢复；从旧版本升级时，"
                "建议先恢复旧记录再使用新版换装",
            ]),
            ("说明", [
                "资源包格式：PCK0 头 + 条目表 + zlib 数据流",
                "本工具为旧版“蓝羽 Pack TooL v1.8”的 Python / Tkinter 重构版，",
                "在 Windows 10 / 11 64 位系统上运行，无需任何 C++ 组件。",
                "直接编辑或重新打包资源包前请先备份原文件；"
                "使用换装功能则无需担心，官方文件不会被改动。",
            ]),
            ("致敬 · 旧版“蓝羽”", [
                "本工具的前身是 2013 年发布的“蓝羽 Pack TooL v1.8”。",
                "在那个资源包工具还很稀缺的年代，它为无数玩家解包、改包、换装",
                "提供了最直接的帮助；它留下的“配置.LYS + .BAK”工作流，",
                "也被本重构版沿用至今。",
            ]),
            ("声明", [
                "仅供学习与个人娱乐使用，请勿用于商业用途。",
            ]),
        ]
        for title, lines in sections:
            text.insert("end", title + "\n", "h")
            tag_name = "tribute" if title.startswith("致敬") else "body"
            for line in lines:
                text.insert("end", "· " + line + "\n", tag_name)
        text.insert("end", "\n衷心感谢旧版“蓝羽”的作者与维护者，\n", "sign")
        text.insert("end", "以及所有曾经使用、测试和分享过它的朋友。\n", "sign")
        text.insert("end", "旧版虽已停留在过去，但它带来的便利与回忆仍在延续。\n", "tribute")
        text.configure(state="disabled")
        return frame

    def _bind_keys(self) -> None:
        self.bind_all("<Control-o>", lambda e: self.archive.choose_open())
        self.bind_all("<Control-f>", lambda e: self._focus_search())
        self.bind_all("<F1>", lambda e: self._show_help())

    def _focus_search(self) -> None:
        self.notebook.select(self.archive)
        self.archive.search_entry.focus_set()

    def _clear_cache(self) -> None:
        """清理 %LOCALAPPDATA%\\LYPackTool 下的索引 / 目录 / 预览缓存。"""
        from ..core.cache import cache_root, cache_stats, clear_cache
        from ..core.pck import human_size

        from ..core.backupmeta import meta_path

        files, size = cache_stats()
        root = cache_root()
        meta = meta_path()
        if meta.is_file():
            try:
                meta_note = (f"（约 {human_size(meta.stat().st_size)}，"
                             "不会被清理）")
            except OSError:
                meta_note = "（不会被清理）"
        else:
            meta_note = "（尚未生成，不会被清理）"
        meta_text = f"{meta}\n{meta_note}"
        if files <= 0:
            MessageDialog(
                self, self.theme, title="清理缓存",
                subtitle="当前没有缓存文件，无需清理。",
                rows=(("缓存目录", str(root)),
                      ("备份元数据", meta_text))).show()
            return
        dialog = ClearCacheDialog(
            self, self.theme, cache_dir=str(root), meta_text=meta_text,
            files=files, size_text=human_size(size))
        if not dialog.show():
            return
        removed, freed = clear_cache()
        # 内存里的路径索引也一起释放，下次按当前磁盘状态重建。
        try:
            from ..core.respaths import clear_asset_index
            clear_asset_index()
        except Exception:  # noqa: BLE001
            pass
        try:
            if getattr(self.archive, "pkg", None):
                self.archive._preview_cache.clear()
        except Exception:  # noqa: BLE001
            pass
        self.status.set_message(
            f"已清理缓存：{removed} 个文件，释放 {human_size(freed)}")
        MessageDialog(
            self, self.theme, title="清理完成",
            subtitle="缓存已清空，下次打开资源包会自动重建。",
            rows=(("已删除", f"{removed} 个文件"),
                  ("释放空间", human_size(freed)),
                  ("缓存目录", str(root)),
                  ("备份元数据（已保留）", str(meta)))).show()

    def _show_help(self) -> None:
        """打开“使用说明”窗口（同一时间只保留一个）。"""
        existing = getattr(self, "_help_win", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    existing.focus_set()
                    return
            except tk.TclError:
                pass
            self._help_win = None
        win = HelpDialog(self, self.theme)
        self._help_win = win
        win.bind("<Destroy>", self._on_help_destroy, add="+")

    def _on_help_destroy(self, event: tk.Event) -> None:
        if event.widget is getattr(self, "_help_win", None):
            self._help_win = None

    def _show_update(self) -> None:
        """打开“检查更新 / 下载帮助”窗口（同一时间只保留一个）。"""
        existing = getattr(self, "_update_win", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    existing.focus_set()
                    return
            except tk.TclError:
                pass
            self._update_win = None
        self._update_win = UpdateDialog(
            self, self.theme, on_close=self._on_update_closed)

    def _on_update_closed(self) -> None:
        self._update_win = None

    def _show_changelog(self) -> None:
        """打开面向客户的版本更新说明窗口。

        内容只从 ``ly.changelog.RELEASES`` 的 ``notes`` 读取（客户简版）；
        带文件名 / 字段的内部详细日志在仓库 ``CHANGELOG.md``，
        界面里不硬编码版本历史。
        """
        existing = getattr(self, "_changelog_win", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    existing.focus_set()
                    return
            except tk.TclError:
                pass

        c = self.theme.colors
        px = self.theme.px
        win = tk.Toplevel(self)
        self._changelog_win = win
        win.title(f"更新说明 · {APP_NAME}")
        win.configure(bg=c["bg"])
        win.transient(self)
        win.minsize(px(560), px(420))

        self.update_idletasks()
        width, height = px(760), px(600)
        x = self.winfo_rootx() + max(0, (self.winfo_width() - width) // 2)
        y = self.winfo_rooty() + max(0, (self.winfo_height() - height) // 2)
        win.geometry(f"{width}x{height}+{x}+{y}")

        def close() -> None:
            self._changelog_win = None
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", close)
        win.bind("<Escape>", lambda _e: close())

        card = tk.Frame(win, bg=c["surface"], highlightthickness=1,
                        highlightbackground=c["border"])
        card.pack(fill="both", expand=True, padx=px(14), pady=px(14))
        pad = tk.Frame(card, bg=c["surface"])
        pad.pack(fill="both", expand=True, padx=px(22), pady=px(18))

        tk.Label(pad, text="更新说明", bg=c["surface"], fg=c["ink"],
                 font=self.theme.font_title, anchor="w").pack(fill="x")
        tk.Label(pad, text=f"当前版本 v{APP_VERSION} · {BUILD_INFO}",
                 bg=c["surface"], fg=c["muted"], font=self.theme.font_small,
                 anchor="w").pack(fill="x", pady=(px(2), px(10)))

        footer = tk.Frame(pad, bg=c["surface"])
        footer.pack(side="bottom", fill="x", pady=(px(10), 0))
        RoundButton(footer, self.theme, "关闭", variant="primary",
                    command=close).pack(side="right")
        RoundButton(footer, self.theme, "下载最新版", variant="soft",
                    command=self._show_update).pack(side="left")

        body = tk.Frame(pad, bg=c["surface"])
        body.pack(fill="both", expand=True)
        text = tk.Text(body, bd=0, highlightthickness=0, bg=c["surface"],
                       fg=c["ink_soft"], font=(FONT_FAMILY, 10),
                       wrap="word", spacing1=px(2), spacing3=px(2))
        scroll = ttk.Scrollbar(body, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)

        text.tag_configure("ver", font=(FONT_FAMILY, 12, "bold"),
                           foreground=c["accent"], spacing1=px(6), spacing3=px(2))
        text.tag_configure("date", foreground=c["muted"],
                           font=self.theme.font_small)
        text.tag_configure("sec", font=(FONT_FAMILY, 10, "bold"),
                           foreground=c["ink"], spacing1=px(8), spacing3=px(3))
        text.tag_configure("item", lmargin1=px(16), lmargin2=px(16), spacing3=px(3))

        for release in RELEASES:
            text.insert("end", f"v{release.version}", "ver")
            text.insert("end", f"    {release.date}\n", "date")
            for title, items in release.notes:
                text.insert("end", title + "\n", "sec")
                for item in items:
                    text.insert("end", "· " + item + "\n", "item")
            text.insert("end", "\n")
        text.configure(state="disabled")

    def _on_close(self) -> None:
        try:
            self.config_data.set("window_geometry", self._geometry_for_config())
            self.config_data.save()
        except Exception:
            pass
        try:
            if getattr(self.archive, "pkg", None):
                self.archive.pkg.close()
        except Exception:
            pass
        self.destroy()

    # ---------------------------------------------------------------- DnD
    def _enable_dnd(self) -> None:
        if not _HAS_DND:
            return
        try:
            self.drop_target_register(DND_FILES)  # type: ignore[attr-defined]
            self.dnd_bind("<<Drop>>", self._on_drop)  # type: ignore[attr-defined]
        except Exception:
            pass

    def _on_drop(self, event) -> None:
        raw = self.tk.splitlist(event.data)
        if raw:
            path = Path(raw[0])
            if path.suffix.lower() in (".package", ".patch"):
                self.notebook.select(self.archive)
                self.archive.load_package(path)


def main() -> None:
    path = sys.argv[1] if len(sys.argv) > 1 else None
    app = App(path)
    app.mainloop()
