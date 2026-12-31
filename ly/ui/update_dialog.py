"""检查更新 / 下载帮助窗口。

设计目标：
- 用户不需要理解 GitHub 的 Release 结构，打开窗口就能对比版本、下载；
- 国内直连失败时，一键换到其他加速线路，而不是让用户自己拼 URL；
- 加速站是第三方服务，界面里必须明确提示风险，并提供 SHA256 校验工具。

所有链接都来自 ``ly.links``，换发布仓库 / 换线路只改那一个文件。
"""

from __future__ import annotations

import hashlib
import queue
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox

from .. import links, updater
from ..version import APP_NAME, APP_VERSION, BUILD_INFO
from .theme import Theme
from .widgets import RoundButton

_HASH_CHUNK = 1024 * 1024


def _open_url(parent: tk.Misc, url: str) -> None:
    """用系统浏览器打开链接；失败时把地址交给用户手动复制。"""
    try:
        ok = webbrowser.open(url)
    except Exception:  # noqa: BLE001 - 浏览器缺失 / 关联损坏
        ok = False
    if not ok:
        messagebox.showinfo(
            "打开链接",
            f"无法自动打开浏览器，请手动复制下面的地址：\n\n{url}",
            parent=parent)


class UpdateDialog(tk.Toplevel):
    """“获取新版本”窗口：先检查 version.txt，确认有新版才显示下载区。"""

    def __init__(self, parent: tk.Misc, theme: Theme, *,
                 on_close=None) -> None:
        super().__init__(parent)
        self.parent = parent
        self.theme = theme
        self._on_close = on_close
        self._closed = False
        self._flash_after: str | None = None
        self._poll_after: str | None = None
        self._checking = False
        self._check_queue: queue.Queue[str | None] = queue.Queue()
        self._download_area: tk.Frame | None = None
        self._spacer: tk.Frame | None = None
        self._link_buttons: list[RoundButton] = []
        self._hash_win: HashDialog | None = None

        self.title(f"检查更新 · {APP_NAME}")
        self.configure(bg=theme.colors["bg"])
        self.transient(parent)
        self.resizable(False, False)
        self.withdraw()

        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda _e: self.close())
        self._build()
        self._fit_and_center()
        self._start_check()

    def _fit_and_center(self) -> None:
        """按内容实际高度定尺寸，并压回屏幕可用区域。"""
        px = self.theme.px
        self.update_idletasks()
        width = max(px(720), self.winfo_reqwidth())
        height = min(max(px(540), self.winfo_reqheight()),
                     self.winfo_screenheight() - px(80))
        parent = self.parent
        x = parent.winfo_rootx() + max(0, (parent.winfo_width() - width) // 2)
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - height) // 2)
        self.geometry(f"{width}x{height}+{x}+{y}")
        self.deiconify()

    # ------------------------------------------------------------ 构建
    def _build(self) -> None:
        c = self.theme.colors
        px = self.theme.px

        card = tk.Frame(self, bg=c["surface"], highlightthickness=1,
                        highlightbackground=c["border"])
        card.pack(fill="both", expand=True, padx=px(14), pady=px(14))
        pad = tk.Frame(card, bg=c["surface"])
        pad.pack(fill="both", expand=True, padx=px(22), pady=px(18))

        tk.Label(pad, text="检查更新", bg=c["surface"], fg=c["ink"],
                 font=self.theme.font_title, anchor="w").pack(fill="x")
        self._subtitle = tk.Label(
            pad, text=f"当前版本 v{APP_VERSION} · 正在检查新版本…",
            bg=c["surface"], fg=c["muted"], font=self.theme.font_small,
            anchor="w")
        self._subtitle.pack(fill="x", pady=(px(2), px(10)))

        if not links.is_configured():
            tk.Label(
                pad,
                text=("发布地址尚未配置：请先把 ly/links.py 里的 OWNER / REPO "
                      "改成实际的 GitHub 仓库。"),
                bg=c["danger_soft"], fg=c["danger"],
                font=self.theme.font_small, anchor="w", justify="left",
                wraplength=px(640), padx=px(10), pady=px(6)).pack(
                fill="x", pady=(0, px(10)))

        self._build_release_section(pad)
        # 下载区先建好但不 pack：只有确认发现新版本后才显示。
        self._download_area = tk.Frame(pad, bg=c["surface"])
        self._build_download_section(self._download_area)

        # 先占住底部，再让中间的空白吸收剩余高度，避免窗口拉高时
        # 内容全部挤在顶部、按钮悬在半空。
        footer = tk.Frame(pad, bg=c["surface"])
        footer.pack(side="bottom", fill="x", pady=(px(10), 0))
        RoundButton(footer, self.theme, "关闭", variant="primary",
                    command=self.close).pack(side="right")
        RoundButton(footer, self.theme, "校验下载文件…", variant="ghost",
                    command=self._open_hash_tool).pack(side="left")

        self._status = tk.Label(pad, text="", bg=c["surface"], fg=c["accent"],
                                font=self.theme.font_small, anchor="w")
        self._status.pack(side="bottom", fill="x", pady=(px(4), 0))
        self._spacer = tk.Frame(pad, bg=c["surface"])
        self._spacer.pack(fill="both", expand=True)

        if not links.is_configured():
            for button in self._link_buttons:
                button.configure(state="disabled")

    def _build_release_section(self, parent: tk.Frame) -> None:
        c = self.theme.colors
        px = self.theme.px

        row = tk.Frame(parent, bg=c["surface"])
        row.pack(fill="x")
        open_btn = RoundButton(row, self.theme, "打开 GitHub 发布页",
                               variant="primary",
                               command=lambda: _open_url(self, links.releases_url()))
        open_btn.pack(side="left")
        self._recheck_btn = RoundButton(
            row, self.theme, "重新检查", variant="ghost",
            command=self._start_check)
        self._recheck_btn.pack(side="left", padx=(px(8), 0))
        self._link_buttons.extend((open_btn, self._recheck_btn))

    def _build_download_section(self, parent: tk.Frame) -> None:
        """发现新版本后才显示的下载按钮、加速线路与更新步骤。"""
        c = self.theme.colors
        px = self.theme.px

        row = tk.Frame(parent, bg=c["surface"])
        row.pack(fill="x", pady=(px(12), 0))
        download_btn = RoundButton(
            row, self.theme, "下载最新版本", variant="primary",
            command=lambda: _open_url(
                self, links.latest_asset_url(cache_bust=True)))
        download_btn.pack(side="left")
        copy_btn = RoundButton(
            row, self.theme, "复制官方下载链接", variant="soft",
            command=lambda: self._copy(
                links.latest_asset_url(cache_bust=True),
                "已复制官方下载链接"))
        copy_btn.pack(side="left", padx=(px(8), 0))
        self._link_buttons.extend((download_btn, copy_btn))

        self._build_routes(parent)
        self._build_steps(parent)

    def _build_routes(self, parent: tk.Frame) -> None:
        c = self.theme.colors
        px = self.theme.px

        tk.Frame(parent, bg=c["border"], height=1).pack(
            fill="x", pady=(px(14), px(10)))
        tk.Label(parent, text="国内下载慢或失败？换一条线路下载最新版：",
                 bg=c["surface"], fg=c["ink"], font=self.theme.font_bold,
                 anchor="w").pack(fill="x")
        tk.Label(parent,
                 text="加速站只转发文件，不能浏览发布页；请先用上方的按钮确认版本。",
                 bg=c["surface"], fg=c["muted"], font=self.theme.font_small,
                 anchor="w").pack(fill="x", pady=(px(2), px(4)))

        for index, acc in enumerate(links.ACCELERATORS, start=1):
            row = tk.Frame(parent, bg=c["surface_alt"])
            row.pack(fill="x", pady=px(2))
            inner = tk.Frame(row, bg=c["surface_alt"])
            inner.pack(fill="x", padx=px(10), pady=px(5))

            tk.Label(inner, text=f"线路 {index}", bg=c["surface_alt"],
                     fg=c["muted"], font=self.theme.font_small,
                     width=6, anchor="w").pack(side="left")
            tk.Label(inner, text=acc.name, bg=c["surface_alt"], fg=c["ink_soft"],
                     font=self.theme.font, anchor="w").pack(side="left")

            copy_btn = RoundButton(
                inner, self.theme, "复制", variant="ghost",
                command=lambda p=acc.prefix, n=acc.name: self._copy(
                    self._route_url(p), f"已复制 {n} 链接"))
            copy_btn.pack(side="right", padx=(px(6), 0))
            open_btn = RoundButton(
                inner, self.theme, "直接下载最新版", variant="soft",
                command=lambda p=acc.prefix: _open_url(self, self._route_url(p)))
            open_btn.pack(side="right")
            self._link_buttons.extend((open_btn, copy_btn))

        tk.Label(
            parent,
            text=("加速线路由第三方公益服务提供，可能随时失效；只用于下载文件，"
                  "不要在加速站输入 GitHub 账号或密码。若“直接下载最新版”没有反应，"
                  "点“复制”后到加速站首页粘贴地址。下载后建议核对 SHA256。"),
            bg=c["surface"], fg=c["muted"], font=self.theme.font_small,
            anchor="w", justify="left", wraplength=px(640)).pack(
            fill="x", pady=(px(6), 0))

        if links.QQ_GROUP:
            tk.Label(
                parent,
                text=f"所有线路都不可用时，请加群获取：{links.QQ_GROUP}",
                bg=c["surface"], fg=c["muted"], font=self.theme.font_small,
                anchor="w").pack(fill="x", pady=(px(2), 0))

    def _build_steps(self, parent: tk.Frame) -> None:
        c = self.theme.colors
        px = self.theme.px

        tk.Frame(parent, bg=c["border"], height=1).pack(
            fill="x", pady=(px(12), px(10)))
        tk.Label(parent, text="更新方法", bg=c["surface"], fg=c["ink"],
                 font=self.theme.font_bold, anchor="w").pack(fill="x")

        steps = (
            "1. 将所有已经替换的资源恢复为官方文件。",
            "2. 退出 LYPackTool；",
            "3. 把旧的 LYPackTool 文件夹改名为 LYPackTool.bak；",
            "4. 解压新包到同一位置，得到新的 LYPackTool 文件夹；",
            "5. 启动确认正常后删除 .bak。配置、备份和缓存都不会丢。",
        )
        body = tk.Frame(parent, bg=c["surface"])
        body.pack(fill="x", pady=(px(4), 0))
        for line in steps:
            tk.Label(body, text=line, bg=c["surface"], fg=c["ink_soft"],
                     font=self.theme.font, anchor="w").pack(fill="x")

    # ------------------------------------------------------------ 行为
    def _start_check(self) -> None:
        """启动后台检查；结果通过队列回到 Tk 主线程，避免跨线程操作控件。"""
        if self._closed or self._checking:
            return
        if not links.is_configured():
            self._subtitle.configure(
                text=f"当前版本 v{APP_VERSION} · 发布地址尚未配置")
            return
        self._checking = True
        self._recheck_btn.configure(state="disabled")
        self._subtitle.configure(
            text=f"当前版本 v{APP_VERSION} · 正在检查新版本…")
        self._status.configure(text="")
        self._hide_download_area()
        threading.Thread(target=self._check_worker, daemon=True).start()
        self._poll_after = self.after(100, self._poll_check)

    def _check_worker(self) -> None:
        self._check_queue.put(updater.fetch_latest_version())

    def _poll_check(self) -> None:
        self._poll_after = None
        if self._closed:
            return
        try:
            latest = self._check_queue.get_nowait()
        except queue.Empty:
            self._poll_after = self.after(100, self._poll_check)
            return
        self._checking = False
        if links.is_configured():
            self._recheck_btn.configure(state="normal")
        self._apply_check_result(latest)

    def _apply_check_result(self, latest: str | None) -> None:
        c = self.theme.colors
        if latest is None:
            # 网络失败按“无法检查”提示，不能当成已是最新版本。
            self._subtitle.configure(
                text=f"当前版本 v{APP_VERSION} · 检查新版本失败")
            self._status.configure(
                text="暂时无法读取版本信息，请点击“重新检查”或前往发布页确认。",
                fg=c["danger"])
            return
        if updater.is_newer(latest, APP_VERSION):
            self._subtitle.configure(
                text=f"当前版本 v{APP_VERSION} · 发现新版本 v{latest}")
            self._status.configure(
                text=f"发现新版本 v{latest}，请下载后按下方步骤更新。",
                fg=c["accent"])
            self._show_download_area()
            return
        self._subtitle.configure(
            text=f"当前版本 v{APP_VERSION} · 已是最新版本")
        self._status.configure(text="当前已是最新版本，无需下载。", fg=c["accent"])

    def _hide_download_area(self) -> None:
        if self._download_area is None:
            return
        if self._download_area.winfo_manager():
            self._download_area.pack_forget()
            self._fit_and_center()

    def _show_download_area(self) -> None:
        if self._download_area is None or self._spacer is None:
            return
        if self._download_area.winfo_manager():
            return
        self._download_area.pack(fill="x", before=self._spacer)
        self._fit_and_center()

    def _route_url(self, prefix: str) -> str:
        """点击时才生成 URL，确保 ?t= 缓存参数是最新的。"""
        return links.accelerated_url(
            prefix, links.latest_asset_url(cache_bust=True))

    def _copy(self, text: str, message: str) -> None:
        self.clipboard_clear()
        self.clipboard_append(text)
        self.update_idletasks()
        self._flash(message)

    def _flash(self, text: str) -> None:
        if self._flash_after is not None:
            try:
                self.after_cancel(self._flash_after)
            except tk.TclError:
                pass
        self._status.configure(text=text)
        self._flash_after = self.after(
            2600, lambda: self._status.configure(text=""))

    def _open_hash_tool(self) -> None:
        if self._hash_win is not None:
            try:
                if self._hash_win.winfo_exists():
                    self._hash_win.deiconify()
                    self._hash_win.lift()
                    self._hash_win.focus_set()
                    return
            except tk.TclError:
                pass
        self._hash_win = HashDialog(self, self.theme)
        self._hash_win.bind("<Destroy>", self._on_hash_destroy, add="+")

    def _on_hash_destroy(self, event: tk.Event) -> None:
        if event.widget is self._hash_win:
            self._hash_win = None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for after_id in (self._flash_after, self._poll_after):
            if after_id is None:
                continue
            try:
                self.after_cancel(after_id)
            except tk.TclError:
                pass
        callback = self._on_close
        self._on_close = None
        try:
            self.destroy()
        finally:
            if callback is not None:
                callback()


class HashDialog(tk.Toplevel):
    """下载文件 SHA256 校验：不联网，只做本地计算与比对。"""

    def __init__(self, parent: tk.Misc, theme: Theme) -> None:
        super().__init__(parent)
        self.parent = parent
        self.theme = theme
        self._path: Path | None = None
        self._file_var = tk.StringVar(value="尚未选择文件")
        self._expected_var = tk.StringVar()
        self._actual_var = tk.StringVar()

        self.title(f"校验下载文件 · {APP_NAME}")
        self.configure(bg=theme.colors["bg"])
        self.transient(parent)
        self.resizable(False, False)
        self.withdraw()

        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.bind("<Escape>", lambda _e: self.destroy())
        self._build()
        self._fit_and_center()

    def _fit_and_center(self) -> None:
        px = self.theme.px
        self.update_idletasks()
        width = max(px(680), self.winfo_reqwidth())
        height = min(max(px(360), self.winfo_reqheight()),
                     self.winfo_screenheight() - px(80))
        parent = self.parent
        x = parent.winfo_rootx() + max(0, (parent.winfo_width() - width) // 2)
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - height) // 2)
        self.geometry(f"{width}x{height}+{x}+{y}")
        self.deiconify()

    def _build(self) -> None:
        c = self.theme.colors
        px = self.theme.px

        card = tk.Frame(self, bg=c["surface"], highlightthickness=1,
                        highlightbackground=c["border"])
        card.pack(fill="both", expand=True, padx=px(14), pady=px(14))
        pad = tk.Frame(card, bg=c["surface"])
        pad.pack(fill="both", expand=True, padx=px(22), pady=px(18))

        tk.Label(pad, text="校验下载文件", bg=c["surface"], fg=c["ink"],
                 font=self.theme.font_title, anchor="w").pack(fill="x")
        tk.Label(
            pad,
            text=("选择刚下载的 zip，计算 SHA256 后与发布页公布的值比对。"
                  "哈希不一致的文件不要运行。"),
            bg=c["surface"], fg=c["muted"], font=self.theme.font_small,
            anchor="w", justify="left", wraplength=px(600)).pack(
            fill="x", pady=(px(2), px(12)))

        file_row = tk.Frame(pad, bg=c["surface"])
        file_row.pack(fill="x", pady=(0, px(8)))
        tk.Label(file_row, text="文件", bg=c["surface"], fg=c["ink_soft"],
                 font=self.theme.font, width=10, anchor="w").pack(side="left")
        tk.Entry(file_row, textvariable=self._file_var, state="readonly",
                 readonlybackground=c["surface_alt"], fg=c["ink_soft"],
                 relief="flat", highlightthickness=1,
                 highlightbackground=c["border"],
                 font=self.theme.font_small).pack(
            side="left", fill="x", expand=True, padx=(0, px(8)))
        RoundButton(file_row, self.theme, "选择…", variant="soft",
                    command=self._choose_file).pack(side="right")

        # SHA256 有 64 个字符，横向一行放不下；标签和输入框分成两行，
        # 避免中文标签被输入框压住、哈希末尾被截断。
        tk.Label(pad, text="发布页 SHA256", bg=c["surface"], fg=c["ink_soft"],
                 font=self.theme.font, anchor="w").pack(fill="x")
        tk.Entry(pad, textvariable=self._expected_var, relief="flat",
                 highlightthickness=1, highlightbackground=c["border"],
                 font=self.theme.font_mono).pack(
            fill="x", pady=(px(2), px(10)))

        actual_head = tk.Frame(pad, bg=c["surface"])
        actual_head.pack(fill="x")
        tk.Label(actual_head, text="实际 SHA256", bg=c["surface"],
                 fg=c["ink_soft"], font=self.theme.font,
                 anchor="w").pack(side="left")
        RoundButton(actual_head, self.theme, "复制", variant="ghost",
                    command=self._copy_actual).pack(side="right")
        tk.Entry(pad, textvariable=self._actual_var, state="readonly",
                 readonlybackground=c["surface_alt"], fg=c["ink_soft"],
                 relief="flat", highlightthickness=1,
                 highlightbackground=c["border"],
                 font=self.theme.font_mono).pack(fill="x", pady=(px(2), px(8)))

        self._result = tk.Label(pad, text="", bg=c["surface"], fg=c["muted"],
                                font=self.theme.font_bold, anchor="w")
        self._result.pack(fill="x", pady=(px(2), 0))

        footer = tk.Frame(pad, bg=c["surface"])
        footer.pack(side="bottom", fill="x", pady=(px(12), 0))
        RoundButton(footer, self.theme, "关闭", variant="primary",
                    command=self.destroy).pack(side="right")
        self._check_btn = RoundButton(footer, self.theme, "计算并比对",
                                      variant="soft", command=self._compute)
        self._check_btn.pack(side="left")
        tk.Frame(pad, bg=c["surface"]).pack(fill="both", expand=True)

    # ------------------------------------------------------------ 行为
    def _choose_file(self) -> None:
        path = filedialog.askopenfilename(
            parent=self,
            title="选择下载的压缩包",
            filetypes=[("压缩包", "*.zip"), ("所有文件", "*.*")])
        if not path:
            return
        self._path = Path(path)
        self._file_var.set(str(self._path))
        self._actual_var.set("")
        self._result.configure(text="", fg=self.theme.colors["muted"])

    def _compute(self) -> None:
        c = self.theme.colors
        if self._path is None or not self._path.is_file():
            messagebox.showinfo("校验下载文件", "请先选择一个文件。", parent=self)
            return
        self._result.configure(text="正在计算…", fg=c["muted"])
        self.update_idletasks()
        digest = hashlib.sha256()
        try:
            with self._path.open("rb") as fh:
                for chunk in iter(lambda: fh.read(_HASH_CHUNK), b""):
                    digest.update(chunk)
        except OSError as exc:
            self._result.configure(text=f"读取失败：{exc}", fg=c["danger"])
            return

        actual = digest.hexdigest()
        self._actual_var.set(actual)
        expected = self._expected_var.get().strip().lower().replace(" ", "")
        if not expected:
            self._result.configure(
                text="已计算 SHA256，请与发布页公布的值对比。", fg=c["muted"])
        elif expected == actual:
            self._result.configure(text="✓ 哈希一致，文件可以放心使用。",
                                   fg=c["accent"])
        else:
            self._result.configure(
                text="✕ 哈希不一致：文件可能不完整或被替换，请不要运行。",
                fg=c["danger"])

    def _copy_actual(self) -> None:
        text = self._actual_var.get().strip()
        if not text:
            messagebox.showinfo("校验下载文件", "请先计算 SHA256。", parent=self)
            return
        self.clipboard_clear()
        self.clipboard_append(text)
        self.update_idletasks()
        self._result.configure(text="已复制实际 SHA256。",
                               fg=self.theme.colors["accent"])
