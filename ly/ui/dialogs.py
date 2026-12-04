"""美化弹窗：使用说明 / 清理缓存。

以前这两个入口直接调用 ``tkinter.messagebox``，系统原生灰底对话框与
“更新说明”窗口的白卡片风格不统一。这里复用同一套布局：

- 页面底色 + 白色卡片 + 一像素描边；
- 标题 / 副标题 / 内容区 / 底部圆角按钮；
- 较长的说明放进可滚动区域，路径等长文本自动换行。

窗口尺寸继续走 ``Theme.px()``，在 150% 缩放下保持比例。
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Sequence

from ..version import APP_NAME
from .theme import FONT_FAMILY, Theme
from .widgets import RoundButton

# 使用说明正文：按“小节标题 + (标签, 文本) 列表”组织。
# step / sub / para 分别对应步骤、补充说明和普通段落。
_HELP_SECTIONS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    ("资源包管理", (
        ("step", "1. 点击“打开资源包”选择 .package 文件；"),
        ("step", "2. “一键解压”会把内容解到 <文件名>.files 目录，"
                 "并生成 .BAK 与 配置.LYS；"),
        ("step", "3. 修改文件后，用“打包文件夹”选择 <文件名>.files 目录"
                 "重新生成资源包；"),
        ("step", "4. 也可以在列表中右键替换 / 添加 / 删除条目，再“另存为”；"),
        ("step", "5. 工具条上可开关预览面板、调整打包压缩级别"
                 "（1 最快，9 最小）。"),
    )),
    ("一键换装", (
        ("step", "1. 选择游戏 res 目录并“加载数据”；"),
        ("step", "2. 左右两侧分别选择当前装备和想替换成的装备；"),
        ("step", "3. 点击“确认修改”应用换装；换装只保存本次外观变化，"
                 "不会改动游戏官方文件，也无需提前备份整包；"),
        ("step", "4. 已替换的装备会记录在“替换记录”抽屉中，可定位或清空；"),
        ("step", "5. “恢复到最初状态”可以撤销换装：新版记录可一键恢复全部，"
                 "旧版记录仍按服装男 / 服装女 / 武器 / 坐骑归类；"),
        ("step", "6. 恢复前会自动保留一份安全备份，误操作时还能还原；"
                 "恢复成功后对应换装记录会同步删除；"),
        ("step", "7. “替换记录”里的“恢复这一项”只恢复该装备，"
                 "其他装备的外观保持不变。"),
    )),
    ("游戏更新", (
        ("para", "换装不会改动游戏官方文件；游戏更新后，"
                 "已换装的外观可按需重新应用。"),
        ("para", "旧版换装记录在游戏更新后可能显示为“待重新应用”，"
                 "可在替换记录里重新应用。"),
    )),
    ("缓存", (
        ("para", "%LOCALAPPDATA%\\LYPackTool\\cache 保存资源索引、装备目录"
                 "和预览图。"),
        ("para", "页头“清理缓存”可一键删除；不会影响配置、备份、元数据"
                 "或游戏资源。"),
    )),
)


class _CardDialog(tk.Toplevel):
    """白卡片弹窗骨架：标题、副标题、内容区、底部按钮区。"""

    def __init__(self, parent: tk.Misc, theme: Theme) -> None:
        super().__init__(parent)
        self.parent = parent
        self.theme = theme
        self.configure(bg=theme.colors["bg"])
        self.transient(parent.winfo_toplevel())
        self.withdraw()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda _e: self.close())

    def close(self) -> None:
        self.destroy()

    def _shell(self, title: str, subtitle: str, *,
               width: int) -> tuple[tk.Frame, tk.Frame]:
        """搭好卡片并返回 (内容区, 底部按钮区)。"""
        c = self.theme.colors
        px = self.theme.px
        self.title(f"{title} · {APP_NAME}")

        card = tk.Frame(self, bg=c["surface"], highlightthickness=1,
                        highlightbackground=c["border"])
        card.pack(fill="both", expand=True, padx=px(14), pady=px(14))
        pad = tk.Frame(card, bg=c["surface"])
        pad.pack(fill="both", expand=True, padx=px(22), pady=px(18))

        tk.Label(pad, text=title, bg=c["surface"], fg=c["ink"],
                 font=self.theme.font_title, anchor="w").pack(fill="x")
        if subtitle:
            tk.Label(
                pad, text=subtitle, bg=c["surface"], fg=c["muted"],
                font=self.theme.font_small, anchor="w", justify="left",
                wraplength=px(max(240, width - 90))).pack(
                    fill="x", pady=(px(2), px(12)))
        else:
            tk.Frame(pad, bg=c["surface"], height=px(10)).pack(fill="x")

        # 先按 bottom 占住按钮区，再让内容区吸收剩余高度。
        footer = tk.Frame(pad, bg=c["surface"])
        footer.pack(side="bottom", fill="x", pady=(px(12), 0))
        body = tk.Frame(pad, bg=c["surface"])
        body.pack(fill="both", expand=True)
        return body, footer

    def _fit_and_center(self, *, width: int, height: int | None = None,
                        modal: bool = True) -> None:
        px = self.theme.px
        self.update_idletasks()
        w = min(max(px(width), self.winfo_reqwidth()),
                self.winfo_screenwidth() - px(80))
        h = self.winfo_reqheight() if height is None else max(
            px(height), self.winfo_reqheight())
        h = min(h, self.winfo_screenheight() - px(80))

        root = self.parent.winfo_toplevel()
        x = root.winfo_rootx() + max(0, (root.winfo_width() - w) // 2)
        y = root.winfo_rooty() + max(0, (root.winfo_height() - h) // 2)
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.deiconify()
        if modal:
            try:
                self.grab_set()
            except tk.TclError:
                pass
        self.focus_force()


def _info_row(parent: tk.Frame, theme: Theme, label: str, value: str, *,
              wrap: int) -> None:
    """浅灰信息块：小号灰色标签 + 可自动换行的值。"""
    c = theme.colors
    px = theme.px
    box = tk.Frame(parent, bg=c["surface_alt"])
    box.pack(fill="x", pady=(0, px(6)))
    inner = tk.Frame(box, bg=c["surface_alt"])
    inner.pack(fill="x", padx=px(12), pady=px(8))
    tk.Label(inner, text=label, bg=c["surface_alt"], fg=c["muted"],
             font=theme.font_small, anchor="w").pack(fill="x")
    tk.Label(inner, text=value, bg=c["surface_alt"], fg=c["ink_soft"],
             font=theme.font, anchor="w", justify="left",
             wraplength=wrap).pack(fill="x", pady=(px(2), 0))


def _stat_card(parent: tk.Frame, theme: Theme, label: str, value: str, *,
               last: bool = False) -> None:
    """并排的小统计块。"""
    c = theme.colors
    px = theme.px
    box = tk.Frame(parent, bg=c["surface_alt"])
    box.pack(side="left", fill="x", expand=True,
             padx=(0, 0 if last else px(8)))
    inner = tk.Frame(box, bg=c["surface_alt"])
    inner.pack(fill="x", padx=px(12), pady=px(8))
    tk.Label(inner, text=label, bg=c["surface_alt"], fg=c["muted"],
             font=theme.font_small, anchor="w").pack(fill="x")
    tk.Label(inner, text=value, bg=c["surface_alt"], fg=c["ink"],
             font=theme.font_bold, anchor="w").pack(
                 fill="x", pady=(px(1), 0))


class HelpDialog(_CardDialog):
    """“使用说明”窗口：与“更新说明”同样的卡片和滚动阅读区。"""

    def __init__(self, parent: tk.Misc, theme: Theme) -> None:
        super().__init__(parent, theme)
        c = theme.colors
        px = theme.px
        body, footer = self._shell(
            "使用说明",
            "资源包管理、一键换装、游戏更新和缓存，一页就能查完。",
            width=760)

        holder = tk.Frame(body, bg=c["surface"])
        holder.pack(fill="both", expand=True)
        text = tk.Text(holder, height=1, bd=0, highlightthickness=0,
                       bg=c["surface"], fg=c["ink_soft"],
                       font=(FONT_FAMILY, 10), wrap="word",
                       spacing1=px(2), spacing3=px(2))
        scroll = ttk.Scrollbar(holder, orient="vertical",
                               command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)

        text.tag_configure("mark", foreground=c["accent"],
                           font=(FONT_FAMILY, 11, "bold"),
                           spacing1=px(10))
        text.tag_configure("sec", foreground=c["ink"],
                           font=(FONT_FAMILY, 11, "bold"),
                           spacing1=px(10), spacing3=px(4))
        text.tag_configure("step", lmargin1=px(20), lmargin2=px(20),
                           spacing3=px(3))
        text.tag_configure("sub", lmargin1=px(38), lmargin2=px(38),
                           spacing3=px(3), foreground=c["muted"])
        text.tag_configure("para", lmargin1=px(20), lmargin2=px(20),
                           spacing3=px(3))

        for title, lines in _HELP_SECTIONS:
            text.insert("end", "▌ ", "mark")
            text.insert("end", title + "\n", "sec")
            for tag, line in lines:
                text.insert("end", line + "\n", tag)
        text.configure(state="disabled")

        tk.Label(footer, text="提示：按 F1 可随时打开本窗口",
                 bg=c["surface"], fg=c["muted"],
                 font=theme.font_small).pack(side="left")
        RoundButton(footer, theme, "关闭", variant="primary",
                    command=self.close).pack(side="right")

        self.minsize(px(560), px(420))
        self.resizable(True, True)
        self._fit_and_center(width=760, height=620, modal=False)


class MessageDialog(_CardDialog):
    """简单信息窗口：清理结果、没有缓存等。"""

    def __init__(self, parent: tk.Misc, theme: Theme, *, title: str,
                 subtitle: str = "",
                 rows: Sequence[tuple[str, str]] = (),
                 width: int = 560) -> None:
        super().__init__(parent, theme)
        body, footer = self._shell(title, subtitle, width=width)
        wrap = theme.px(max(240, width - 90))
        for label, value in rows:
            _info_row(body, theme, label, value, wrap=wrap)

        RoundButton(footer, theme, "关闭", variant="primary",
                    command=self.close).pack(side="right")
        self.resizable(False, False)
        self._fit_and_center(width=width)

    def show(self) -> None:
        """模态显示，关闭后返回。"""
        self.wait_window()


class ClearCacheDialog(_CardDialog):
    """“清理缓存”确认窗口：展示目录、数量与不可删除项。"""

    def __init__(self, parent: tk.Misc, theme: Theme, *, cache_dir: str,
                 meta_text: str, files: int, size_text: str) -> None:
        super().__init__(parent, theme)
        self._confirmed = False
        c = theme.colors
        px = theme.px
        body, footer = self._shell(
            "清理缓存",
            "只删除可再生成的缓存，不会影响配置、备份、元数据或游戏资源。",
            width=620)
        wrap = px(620 - 90)

        _info_row(body, theme, "缓存目录", cache_dir, wrap=wrap)

        stats = tk.Frame(body, bg=c["surface"])
        stats.pack(fill="x", pady=(px(4), px(8)))
        _stat_card(stats, theme, "缓存文件", f"{files} 个")
        _stat_card(stats, theme, "占用空间", size_text, last=True)

        note = tk.Frame(body, bg=c["accent_soft"])
        note.pack(fill="x", pady=(0, px(8)))
        tk.Label(
            note,
            text="清理后下次打开资源包会重新建立索引，首次加载会稍慢。",
            bg=c["accent_soft"], fg=c["accent"], font=theme.font_small,
            anchor="w", justify="left", wraplength=px(540)).pack(
                fill="x", padx=px(12), pady=px(8))

        _info_row(body, theme, "备份元数据（不会被清理）", meta_text,
                  wrap=wrap)

        RoundButton(footer, theme, "开始清理", variant="primary",
                    command=self._confirm).pack(side="right")
        RoundButton(footer, theme, "取消", variant="soft",
                    command=self.close).pack(side="right", padx=(0, px(8)))

        self.resizable(False, False)
        self._fit_and_center(width=620)

    def _confirm(self) -> None:
        self._confirmed = True
        self.close()

    def show(self) -> bool:
        """模态显示；点“开始清理”返回 True，取消 / 关闭返回 False。"""
        self.wait_window()
        return self._confirmed
