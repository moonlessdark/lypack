"""资源包管理页（打开 / 解包 / 打包 / 编辑 / 预览）。"""

from __future__ import annotations

import os
import tkinter as tk
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from ..core.pck import (
    PckEntry,
    PckError,
    PckPackage,
    WriteEntry,
    datetime_to_timestamp,
    extract_all,
    human_size,
    read_ly_config,
    sanitize_relpath,
    write_package,
)
from ..core.worker import BackgroundTask
from .theme import Theme
from .widgets import (
    AsyncPreview,
    Card,
    PreviewPane,
    RoundButton,
    StatusBar,
    fit_column_width,
    preview_from_bytes,
)

IMAGE_SUFFIXES = {".dds", ".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tga"}
PREVIEW_CACHE_LIMIT = 48
RENDER_CHUNK = 1500
RENDER_HIDE_THRESHOLD = 8000
SEARCH_DEBOUNCE_MS = 180


@dataclass
class Row:
    key: str
    name: str
    suffix: str
    time_text: str
    size: int
    packed: int
    entry: PckEntry | None = None
    add: WriteEntry | None = None
    edited: bool = False

    @property
    def ratio(self) -> float:
        if not self.size:
            return 0.0
        return self.packed / self.size * 100.0


class ArchiveTab(tk.Frame):
    def __init__(self, parent: tk.Misc, theme: Theme, status: StatusBar,
                 config, app) -> None:
        super().__init__(parent, bg=theme.colors["bg"])
        self.theme = theme
        self.status = status
        self.config = config
        self.app = app
        self.pkg: PckPackage | None = None
        self.rows: list[Row] = []
        self.edits: dict[int, bytes] = {}
        self.deleted: set[int] = set()
        self.added: list[WriteEntry] = []
        self._filtered: list[Row] = []
        self._by_key: dict[str, Row] = {}
        self._preview_cache: OrderedDict = OrderedDict()
        self._preview_loader = AsyncPreview(self, self._on_preview_ready)
        self._active_preview_key = None
        self._preview_row: Row | None = None
        self._preview_info: list[str] = []
        self._edit_version = 0
        self._edit_versions: dict[int, int] = {}
        self._filter_after = None
        self._render_after = None
        self._render_token = 0
        self._render_hidden = False
        self._sort = ("name", False)
        self._task: BackgroundTask | None = None
        self._add_seq = 0
        self._restore_keys: list[str] = []
        self._selection_dropped = False
        self._build()

    # ------------------------------------------------------------------ UI
    def _build(self) -> None:
        c = self.theme.colors
        px = self.theme.px
        outer = tk.Frame(self, bg=c["bg"])
        outer.pack(fill="both", expand=True, padx=px(14), pady=(px(12), px(10)))

        # 顶部工具条
        bar = tk.Frame(outer, bg=c["bg"])
        bar.pack(fill="x", pady=(0, px(10)))

        self.btn_open = RoundButton(bar, self.theme, "打开资源包",
                                    variant="primary", command=self.choose_open)
        self.btn_open.pack(side="left")
        self.btn_extract_all = RoundButton(bar, self.theme, "一键解压",
                                           command=self.extract_all)
        self.btn_extract_all.pack(side="left", padx=(px(8), 0))
        self.btn_extract_sel = RoundButton(bar, self.theme, "解压选中",
                                           command=self.extract_selected)
        self.btn_extract_sel.pack(side="left", padx=(px(8), 0))
        self.btn_save = RoundButton(bar, self.theme, "另存为",
                                    command=self.save_as)
        self.btn_save.pack(side="left", padx=(px(8), 0))
        self.btn_pack = RoundButton(bar, self.theme, "打包文件夹",
                                    command=self.pack_folder)
        self.btn_pack.pack(side="left", padx=(px(8), 0))

        # 视图选项：预览开关 / 压缩级别（原菜单栏功能）
        tk.Frame(bar, bg=c["border"], width=1, height=px(22)).pack(
            side="left", padx=(px(14), px(12)), pady=px(2))

        self.show_preview_var = tk.BooleanVar(
            value=bool(self.config.get("show_preview", True)))
        tk.Checkbutton(
            bar, text="预览面板", variable=self.show_preview_var,
            command=self._toggle_preview, bg=c["bg"], fg=c["muted"],
            activebackground=c["bg"], activeforeground=c["accent"],
            selectcolor=c["surface"], bd=0, highlightthickness=0,
            font=self.theme.font_small, cursor="hand2").pack(side="left")

        tk.Label(bar, text="压缩级别", bg=c["bg"], fg=c["muted"],
                 font=self.theme.font_small).pack(side="left", padx=(px(12), px(4)))
        self.level_var = tk.StringVar(
            value=str(int(self.config.get("compress_level", 6))))
        self.level_box = ttk.Combobox(
            bar, textvariable=self.level_var, width=3, state="readonly",
            values=[str(i) for i in range(1, 10)])
        self.level_box.pack(side="left")
        self.level_box.bind("<<ComboboxSelected>>", self._on_level_changed)

        # 搜索
        search_box = tk.Frame(bar, bg=c["surface"], highlightthickness=1,
                              highlightbackground=c["border"])
        search_box.pack(side="right")
        tk.Label(search_box, text="查找", bg=c["surface"], fg=c["muted"],
                 font=self.theme.font_small).pack(side="left", padx=(px(8), px(2)))
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._schedule_filter())
        entry = tk.Entry(search_box, textvariable=self.search_var, bd=0,
                         bg=c["surface"], fg=c["ink"], insertbackground=c["ink"],
                         font=self.theme.font, width=22, highlightthickness=0)
        entry.pack(side="left", padx=(0, px(8)), pady=px(5))
        self.search_entry = entry

        # 包信息
        info = tk.Frame(outer, bg=c["surface"], highlightthickness=1,
                        highlightbackground=c["border"])
        info.pack(fill="x", pady=(0, px(10)))
        self.info_title = tk.Label(info, text="尚未打开资源包", bg=c["surface"],
                                   fg=c["ink"], font=self.theme.font_bold, anchor="w")
        self.info_title.pack(side="left", padx=px(14), pady=px(8))
        self.info_meta = tk.Label(info, text="打开一个 .package 文件，或把文件拖入窗口",
                                  bg=c["surface"], fg=c["muted"],
                                  font=self.theme.font_small, anchor="e")
        self.info_meta.pack(side="right", padx=px(14))

        # 主体：列表 + 预览
        self.paned = tk.PanedWindow(outer, orient="horizontal", bd=0,
                                    sashwidth=px(8), bg=c["bg"], sashrelief="flat")
        self.paned.pack(fill="both", expand=True)

        list_card = Card(self.paned, self.theme, padding=0)
        self.paned.add(list_card, stretch="always", minsize=px(420))

        columns = ("name", "type", "time", "size", "packed", "ratio")
        self.tree = ttk.Treeview(list_card.inner, columns=columns, show="headings",
                                 selectmode="extended")
        headings = {
            "name": ("名称", 216, "w"),
            "type": ("类型", 62, "center"),
            "time": ("修改时间", 140, "center"),
            "size": ("原始大小", 82, "e"),
            "packed": ("压缩后", 82, "e"),
            "ratio": ("压缩率", 64, "e"),
        }
        # 这些列显示固定格式的文本，量一下真实宽度，避免高 DPI 下末尾被截断
        samples = {
            "time": "2012-07-31 06:56:35",
            "size": "999.9 MB",
            "packed": "999.9 MB",
            "ratio": "100%",
            "type": ".idres",
        }
        for key, (text, width, anchor) in headings.items():
            self.tree.heading(key, text=text, command=lambda k=key: self._sort_by(k))
            self.tree.column(
                key, width=fit_column_width(self.theme, width, text,
                                            samples.get(key, "")),
                minwidth=px(48), anchor=anchor, stretch=(key == "name"))
        self.tree.tag_configure("odd", background=c["row_alt"])
        self.tree.tag_configure("edited", foreground=c["accent"])
        vsb = ttk.Scrollbar(list_card.inner, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(list_card.inner, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        list_card.inner.rowconfigure(0, weight=1)
        list_card.inner.columnconfigure(0, weight=1)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", lambda e: self.preview_selected())
        self.tree.bind("<Button-3>", self._context_menu)

        self.empty_hint = tk.Label(
            list_card.inner, text="打开一个 .package 文件开始\n或把文件直接拖入窗口",
            bg=c["surface"], fg=c["muted"], font=self.theme.font, justify="center")
        self.empty_hint.place(relx=0.5, rely=0.5, anchor="center")

        self.render_hint = tk.Label(
            list_card.inner, text="", bg=c["surface"], fg=c["muted"],
            font=self.theme.font, justify="center")

        self.preview = PreviewPane(self.paned, self.theme)
        if self.show_preview_var.get():
            self.paned.add(self.preview, stretch="never", minsize=px(300))

        self._build_menu()
        self._update_buttons()

    # ------------------------------------------------------------ 视图选项
    def _toggle_preview(self) -> None:
        show = self.show_preview_var.get()
        self.config.set("show_preview", show)
        if show:
            try:
                self.paned.add(self.preview, stretch="never",
                               minsize=self.theme.px(300))
            except tk.TclError:
                pass
            # 隐藏期间没有生成预览；重新打开时补一次。
            if self.tree.selection():
                self._on_select()
        else:
            try:
                self.paned.forget(self.preview)
            except tk.TclError:
                pass

    def _on_level_changed(self, _event=None) -> None:
        try:
            level = int(self.level_var.get())
        except ValueError:
            level = 6
        self.config.set("compress_level", level)

    def _build_menu(self) -> None:
        self.menu = tk.Menu(self, tearoff=0, bg=self.theme.colors["surface"],
                            fg=self.theme.colors["ink"], activebackground=self.theme.colors["accent_soft"],
                            activeforeground=self.theme.colors["ink"], bd=0)
        self.menu.add_command(label="预览", command=self.preview_selected)
        self.menu.add_command(label="解压选中", command=self.extract_selected)
        self.menu.add_separator()
        self.menu.add_command(label="替换文件…", command=self.replace_selected)
        self.menu.add_command(label="添加文件…", command=self.add_files)
        self.menu.add_command(label="删除条目", command=self.delete_selected)
        self.menu.add_separator()
        self.menu.add_command(label="复制内部路径", command=self.copy_path)
        self.menu.add_command(label="在资源管理器中定位", command=self.reveal_selected)

    def _context_menu(self, event) -> None:
        row = self.tree.identify_row(event.y)
        if row:
            if row not in self.tree.selection():
                self.tree.selection_set(row)
            self.menu.tk_popup(event.x_root, event.y_root)

    # ------------------------------------------------------------- 状态
    def _update_buttons(self) -> None:
        has_pkg = self.pkg is not None
        sel = bool(self.tree.selection())
        state = "normal" if has_pkg else "disabled"
        for b in (self.btn_extract_all, self.btn_extract_sel, self.btn_save):
            b.configure(state=state)
        for b in (self.btn_extract_sel,):
            b.configure(state="normal" if (has_pkg and sel) else "disabled")

    # --------------------------------------------------------------- 打开
    def choose_open(self) -> None:
        initial = self.config.get("last_package") or ""
        path = filedialog.askopenfilename(
            title="选择资源包",
            initialdir=str(Path(initial).parent) if initial else (self.config.get("last_folder") or None),
            filetypes=[("九阴资源包", "*.package *.patch"), ("所有文件", "*.*")],
        )
        if path:
            self.load_package(path)

    def load_package(self, path: str | Path) -> None:
        path = Path(path)
        if self.pkg is not None:
            self.pkg.close()
            self.pkg = None
        self.rows.clear()
        self._by_key.clear()
        self.edits.clear()
        self.deleted.clear()
        self.added.clear()
        self._add_seq = 0
        self._edit_version = 0
        self._edit_versions.clear()
        self._preview_cache.clear()
        self._active_preview_key = None
        self._preview_row = None
        self._preview_info = []
        self._render_token += 1
        if self._render_after is not None:
            try:
                self.after_cancel(self._render_after)
            except tk.TclError:
                pass
            self._render_after = None
        if self._filter_after is not None:
            try:
                self.after_cancel(self._filter_after)
            except tk.TclError:
                pass
            self._filter_after = None
        self._show_tree()
        self.tree.delete(*self.tree.get_children())
        self.preview.clear("正在读取资源包…")
        self.empty_hint.configure(text="正在读取资源包…")
        self.empty_hint.place(relx=0.5, rely=0.5, anchor="center")
        self.info_title.configure(text=path.name)
        self.info_meta.configure(text="正在解析…")
        self.status.set_message(f"正在打开 {path.name} …")

        def work(progress):
            pkg = PckPackage.open(path)
            if progress:
                progress.stage("正在整理条目列表…")
            rows = [
                Row(key=str(e.index), name=e.name, suffix=e.suffix,
                    time_text=e.display_time(), size=e.size, packed=e.packed_size,
                    entry=e)
                for e in pkg.entries
            ]
            return pkg, rows

        self._task = BackgroundTask(
            self, work,
            on_done=lambda result: self._on_loaded(*result),
            on_error=self._on_error,
        ).start()

    def _on_loaded(self, pkg: PckPackage, rows: list[Row]) -> None:
        self.pkg = pkg
        self.rows = rows
        self.config.set("last_package", str(pkg.path))
        self._apply_filter()
        self.info_meta.configure(
            text=f"{pkg.count} 个文件 · {human_size(pkg.file_size)} · PCK0")
        self.status.set_message(f"已打开：{pkg.path.name}")
        self.preview.clear("选择一个文件查看预览")
        self.empty_hint.place_forget()
        self._update_buttons()

    # ------------------------------------------------------------- 过滤/排序
    def _schedule_filter(self) -> None:
        if self._filter_after is not None:
            try:
                self.after_cancel(self._filter_after)
            except tk.TclError:
                pass
        self._filter_after = self.after(SEARCH_DEBOUNCE_MS, self._apply_filter)

    def _apply_filter(self) -> None:
        if self._filter_after is not None:
            try:
                self.after_cancel(self._filter_after)
            except tk.TclError:
                pass
            self._filter_after = None
        q = self.search_var.get().strip().lower()
        rows = [r for r in self.rows if not q or q in r.name.lower()]
        self._filtered = rows
        self._render()

    def _sort_by(self, key: str) -> None:
        asc = not (self._sort[0] == key and not self._sort[1])
        self._sort = (key, asc)
        rows = list(self._filtered)
        if key == "name":
            rows.sort(key=lambda r: r.name.lower(), reverse=not asc)
        elif key == "size":
            rows.sort(key=lambda r: r.size, reverse=not asc)
        elif key == "packed":
            rows.sort(key=lambda r: r.packed, reverse=not asc)
        elif key == "ratio":
            rows.sort(key=lambda r: r.ratio, reverse=not asc)
        elif key == "time":
            rows.sort(key=lambda r: r.time_text, reverse=not asc)
        elif key == "type":
            rows.sort(key=lambda r: r.suffix, reverse=not asc)
        self._filtered = rows
        self._render()

    def _render(self) -> None:
        self._render_token += 1
        token = self._render_token
        if self._render_after is not None:
            try:
                self.after_cancel(self._render_after)
            except tk.TclError:
                pass
            self._render_after = None
        self._by_key = {r.key: r for r in self.rows}
        rows = self._filtered
        # 过滤 / 排序会删除并重建整个 Treeview，先记住原选中项：仍在结果里的
        # 稍后恢复选中，全部被筛掉时同步清空预览，避免预览停留在不可见条目上。
        selected = list(self.tree.selection())
        if not selected and self._preview_row is not None:
            selected = [self._preview_row.key]
        visible = {r.key for r in rows}
        keep = [k for k in selected if k in visible]
        self._restore_keys = keep
        self._selection_dropped = len(keep) != len(selected)
        if selected and not keep:
            self._reset_preview()
        # 大列表先隐藏 Treeview 再填充：逐行插入时 Tk 不再逐块重绘，
        # 60k 行可从“几秒卡顿”降到约 0.4 秒，期间用提示文字占位。
        if len(rows) >= RENDER_HIDE_THRESHOLD:
            self._render_hidden = True
            self.tree.grid_remove()
            self.render_hint.configure(text=f"正在显示 {len(rows)} 个文件…")
            self.render_hint.place(relx=0.5, rely=0.5, anchor="center")
        else:
            self._show_tree()
        self.tree.delete(*self.tree.get_children())
        self._render_chunk(token, 0)

    def _render_chunk(self, token: int, start: int) -> None:
        """分批插入列表，避免几万条时一次卡住事件循环。"""
        if token != self._render_token:
            return
        rows = self._filtered
        end = min(start + RENDER_CHUNK, len(rows))
        for i in range(start, end):
            r = rows[i]
            tags = []
            if i % 2:
                tags.append("odd")
            if r.edited:
                tags.append("edited")
            name = ("● " if r.edited else "") + r.name
            self.tree.insert("", "end", iid=r.key, values=(
                name, r.suffix or "-", r.time_text, human_size(r.size),
                human_size(r.packed), f"{r.ratio:.0f}%"), tags=tags)
        if end < len(rows):
            self.status.set_extra(f"正在显示 {end} / {len(rows)} 个文件…")
            self._render_after = self.after(1, lambda: self._render_chunk(token, end))
        else:
            self._render_after = None
            self._finish_render()
            self.status.set_extra(f"显示 {len(rows)} / {len(self.rows)} 个文件")

    def _show_tree(self) -> None:
        if not self._render_hidden:
            return
        self._render_hidden = False
        self.render_hint.place_forget()
        self.tree.grid(row=0, column=0, sticky="nsew")

    def _finish_render(self) -> None:
        self._show_tree()
        keep = self._restore_keys
        self._restore_keys = []
        dropped = self._selection_dropped
        self._selection_dropped = False
        if keep:
            self.tree.selection_set(keep)
            self.tree.focus(keep[0])
            self.tree.see(keep[0])
            # 大列表分批插入期间，删除旧行可能已经触发过空选择事件把预览清空；
            # 这里按恢复后的选中项补一次预览（缓存命中时几乎无开销）。
            preview_key = (self._preview_row.key
                           if self._preview_row is not None else None)
            if dropped or preview_key != keep[0]:
                self._on_select()
        self._update_buttons()

    # --------------------------------------------------------------- 选择
    def _selected_rows(self) -> list[Row]:
        by_key = self._by_key
        if len(by_key) < len(self.rows):
            by_key = self._by_key = {r.key: r for r in self.rows}
        return [by_key[k] for k in self.tree.selection() if k in by_key]

    def _reset_preview(self) -> None:
        self._active_preview_key = None
        self._preview_row = None
        self._preview_info = []
        self.preview.clear("选择一个文件查看预览")

    def _on_select(self, _event=None) -> None:
        self._update_buttons()
        rows = self._selected_rows()
        if not rows:
            self._reset_preview()
            return
        row = rows[0]
        info = [
            f"内部路径：{row.name}",
            f"类型：{row.suffix or '无扩展名'}",
            f"修改时间：{row.time_text}",
            f"原始大小：{human_size(row.size)}",
            f"压缩后：{human_size(row.packed)}    压缩率：{row.ratio:.1f}%",
        ]
        if row.entry and row.entry.is_patch:
            info.insert(1, f"补丁目标：{row.entry.patch_target}")
        if row.edited:
            info.append("状态：已修改（保存后写入）")
        if len(rows) > 1:
            total = sum(r.size for r in rows)
            info.append(f"已选择 {len(rows)} 个文件，合计 {human_size(total)}")
        self._show_row_preview(row, info)

    # ------------------------------------------------------------ 异步预览
    def _preview_key(self, row: Row):
        if row.add is not None:
            return ("add", row.key, id(row.add))
        if row.entry is None or self.pkg is None:
            return None
        index = row.entry.index
        if index in self.edits:
            return ("edit", str(self.pkg.path), index,
                    self._edit_versions.get(index, 0))
        return ("entry", str(self.pkg.path), index)

    def _preview_bytes(self, row: Row, pkg: PckPackage | None) -> bytes | None:
        """后台线程使用：只读数据，不能触碰任何 Tk 控件。"""
        if row.add is not None:
            return row.add.data
        if row.entry is None or pkg is None:
            return None
        if row.entry.index in self.edits:
            return self.edits.get(row.entry.index)
        if row.size > 64 * 1024 * 1024:
            return None
        try:
            return pkg.read_entry(row.entry)
        except Exception:  # noqa: BLE001 - 包被关闭 / 读取失败都按无预览处理
            return None

    def _show_row_preview(self, row: Row, info: list[str]) -> None:
        key = self._preview_key(row)
        self._active_preview_key = key
        self._preview_row = row
        self._preview_info = info
        subtitle = f"{row.suffix} · {human_size(row.size)}"
        if row.suffix not in IMAGE_SUFFIXES:
            self.preview.show(None, row.name, row.suffix or "文件", info)
            return
        if not self.show_preview_var.get():
            # 预览面板关闭时不解码图片，避免无意义的 CPU 占用。
            return
        if key is None:
            self.preview.show(None, row.name, subtitle, info)
            return
        cached = self._preview_cache.get(key)
        if key in self._preview_cache:
            self._preview_cache.move_to_end(key)
            if cached is not None:
                self.preview.show_preview(cached, row.name, subtitle, info)
            else:
                self.preview.show(None, row.name, row.suffix or "文件", info)
            return
        self.preview.show_message(row.name, f"{row.suffix} · 正在生成预览…", info)
        pkg = self.pkg
        self._preview_loader.request(
            key, lambda: self._load_preview(row, pkg))

    def _load_preview(self, row: Row, pkg: PckPackage | None):
        data = self._preview_bytes(row, pkg)
        if not data:
            return None
        return preview_from_bytes(data)

    def _on_preview_ready(self, key, preview) -> None:
        if isinstance(preview, Exception) or preview is None:
            preview = None
        self._preview_cache[key] = preview
        self._preview_cache.move_to_end(key)
        while len(self._preview_cache) > PREVIEW_CACHE_LIMIT:
            self._preview_cache.popitem(last=False)
        if key != self._active_preview_key or self._preview_row is None:
            return
        row = self._preview_row
        if preview is None:
            self.preview.show(None, row.name, row.suffix or "文件",
                              self._preview_info)
        else:
            self.preview.show_preview(
                preview, row.name,
                f"{row.suffix} · {human_size(row.size)}", self._preview_info)

    def _read_row_data(self, row: Row, *, preview_only: bool = False) -> bytes | None:
        if row.add is not None:
            return row.add.data
        if row.entry is None or self.pkg is None:
            return None
        if row.entry.index in self.edits:
            return self.edits[row.entry.index]
        if preview_only and row.size > 64 * 1024 * 1024:
            return None
        try:
            return self.pkg.read_entry(row.entry)
        except PckError:
            # 这里可能被后台线程调用，不能弹 Tk 对话框。
            return None

    # --------------------------------------------------------------- 解包
    def extract_all(self) -> None:
        if not self.pkg:
            return
        default = self.config.get("last_output_dir") or str(self.pkg.path.parent)
        out = filedialog.askdirectory(title="选择解压输出目录", initialdir=default)
        if not out:
            return
        target = Path(out) / (self.pkg.path.name + ".files")
        if target.exists():
            if not messagebox.askyesno("目录已存在",
                                       f"{target.name} 已存在，是否覆盖其中的同名文件？",
                                       parent=self):
                return
        self.config.set("last_output_dir", out)
        pkg = self.pkg
        self.status.start_progress(self._cancel_task)

        def work(progress):
            return extract_all(pkg, target,
                               progress=progress, stage=progress.stage,
                               should_cancel=progress.cancelled)

        def done(files):
            self.status.stop_progress(f"解压完成，共 {len(files)} 个文件")
            if messagebox.askyesno("解压完成",
                                   f"已解压 {len(files)} 个文件到：\n{target}\n\n是否打开目录？",
                                   parent=self):
                self._open_folder(target)

        self._task = BackgroundTask(self, work, on_done=done,
                                    on_error=self._on_error,
                                    on_progress=self.status.update_progress).start()

    def extract_selected(self) -> None:
        if not self.pkg:
            return
        rows = self._selected_rows()
        if not rows:
            return
        default = self.config.get("last_output_dir") or str(self.pkg.path.parent)
        out = filedialog.askdirectory(title="选择解压输出目录", initialdir=default)
        if not out:
            return
        self.config.set("last_output_dir", out)
        root = Path(out)
        self.status.start_progress(self._cancel_task)

        def work(progress):
            written = 0
            for i, row in enumerate(rows):
                if progress.cancelled():
                    break
                if i == 0:
                    progress.stage(f"正在解压：{row.name}")
                else:
                    progress(i, len(rows), f"正在解压：{row.name}")
                data = self._read_row_data(row)
                if data is None:
                    continue
                target = root / sanitize_relpath(row.name)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                written += 1
                progress(i + 1, len(rows), row.name)
            return written

        def done(n):
            self.status.stop_progress(f"已解压 {n} 个文件")
            if messagebox.askyesno("解压完成", f"已解压 {n} 个文件到：\n{root}\n\n是否打开目录？",
                                   parent=self):
                self._open_folder(root)

        self._task = BackgroundTask(self, work, on_done=done, on_error=self._on_error,
                                    on_progress=self.status.update_progress).start()

    # --------------------------------------------------------------- 保存
    def save_as(self) -> None:
        if not self.pkg:
            return
        initial = self.pkg.path.name
        path = filedialog.asksaveasfilename(
            title="另存为资源包", initialdir=str(self.pkg.path.parent),
            initialfile=initial, defaultextension=".package",
            filetypes=[("九阴资源包", "*.package"), ("所有文件", "*.*")],
        )
        if not path:
            return
        pkg = self.pkg
        same_file = Path(path).resolve() == pkg.path.resolve()
        self.status.start_progress(self._cancel_task)
        level = int(self.config.get("compress_level", 6))

        def work(progress):
            progress.stage("正在整理要写入的条目…")
            entries = self._build_write_entries(pkg)
            return write_package(
                path, entries, level=level, progress=progress,
                stage=progress.stage,
                should_cancel=progress.cancelled,
                before_replace=(pkg.close if same_file else None))

        def done(size):
            self.status.stop_progress(f"已保存：{Path(path).name}（{human_size(size)}）")
            if same_file:
                self.load_package(path)
            else:
                messagebox.showinfo("保存完成",
                                    f"已写入：\n{path}\n\n大小：{human_size(size)}",
                                    parent=self)

        def fail(exc, tb):
            # 覆盖原文件失败时，原 mmap 可能已关闭，重新打开以恢复可用状态
            if same_file and self.pkg is not None and self.pkg._mm is None:
                self.pkg = None
                self.load_package(path)
            self._on_error(exc, tb)

        self._task = BackgroundTask(self, work, on_done=done, on_error=fail,
                                    on_progress=self.status.update_progress).start()

    def _build_write_entries(self, pkg: PckPackage) -> list[WriteEntry]:
        entries: list[WriteEntry] = []
        edits = self.edits

        def make_loader(entry):
            def load() -> bytes:
                data = edits.get(entry.index)
                return data if data is not None else pkg.read_entry(entry)
            return load

        for e in pkg.entries:
            if e.index in self.deleted:
                continue
            entries.append(WriteEntry(e.raw_name, None, e.time_raw, e.reserved,
                                      loader=make_loader(e)))
        entries.extend(self.added)
        return entries

    def pack_folder(self) -> None:
        folder = filedialog.askdirectory(title="选择要打包的文件夹",
                                         initialdir=self.config.get("last_folder") or None)
        if not folder:
            return
        root = Path(folder)
        # 若选中的是 xxx.package.files，自动以内部目录为根
        template: PckPackage | None = None
        bak = None
        for cand in root.glob("*.BAK"):
            bak = cand
            break
        if bac := bak:
            try:
                template = PckPackage.open(bac)
            except Exception:
                template = None

        default_name = root.name[:-6] if root.name.lower().endswith(".files") else root.name
        if not default_name.lower().endswith((".package", ".patch")):
            default_name += ".package"
        out = filedialog.asksaveasfilename(
            title="保存资源包", initialdir=str(root.parent), initialfile=default_name,
            defaultextension=".package",
            filetypes=[("九阴资源包", "*.package"), ("所有文件", "*.*")],
        )
        if not out:
            return
        self.config.set("last_folder", str(root))

        timestamps: dict[str, bytes] = {}
        lys = root / "配置.LYS"
        if lys.is_file():
            timestamps = read_ly_config(lys)
        order_hint: list[str] = []
        if template is not None:
            order_hint = [e.name for e in template.entries]

        def gather() -> list[tuple[str, Path]]:
            items: list[tuple[str, Path]] = []
            for p in root.rglob("*"):
                if not p.is_file():
                    continue
                rel = p.relative_to(root).as_posix()
                low = rel.lower()
                if low.endswith(".bak") or low.endswith("配置.lys"):
                    continue
                items.append((rel, p))
            pos = {n.replace("/", "\\").lower(): i for i, n in enumerate(order_hint)}
            items.sort(key=lambda it: pos.get(it[0].replace("/", "\\").lower(), 10 ** 9))
            return items

        self.status.start_progress(self._cancel_task)

        def work(progress):
            progress.stage("正在扫描文件夹…")
            items = gather()
            entries: list[WriteEntry] = []
            for rel, path in items:
                raw_name = rel.replace("/", "\\")
                ts = timestamps.get(raw_name) or timestamps.get(rel)
                if ts is None:
                    try:
                        ts = datetime_to_timestamp(
                            datetime.fromtimestamp(path.stat().st_mtime))
                    except OSError:
                        ts = None
                entries.append(WriteEntry(encode_name_safe(raw_name), None, ts,
                                          loader=path.read_bytes))
            return write_package(
                out, entries, level=int(self.config.get("compress_level", 6)),
                name_field=template.name_field if template else 0x000F,
                reserved_field=template.reserved_field if template else 0,
                tail=template.tail if template else 0,
                progress=lambda d, t, m: progress(d, t, m),
                stage=progress.stage,
                should_cancel=progress.cancelled,
                before_replace=(template.close if template else None))

        def done(size):
            if template is not None:
                template.close()
            self.status.stop_progress(f"打包完成：{Path(out).name}")
            if messagebox.askyesno("打包完成",
                                   f"已生成：\n{out}\n\n大小：{human_size(size)}\n\n是否立即打开？",
                                   parent=self):
                self.load_package(out)

        def fail(exc, tb):
            if template is not None:
                template.close()
            self._on_error(exc, tb)

        self._task = BackgroundTask(self, work, on_done=done, on_error=fail,
                                    on_progress=self.status.update_progress).start()

    # --------------------------------------------------------------- 编辑
    def replace_selected(self) -> None:
        rows = self._selected_rows()
        if not rows or not self.pkg:
            return
        if len(rows) != 1:
            messagebox.showinfo("提示", "请先选择单个条目再替换。", parent=self)
            return
        row = rows[0]
        path = filedialog.askopenfilename(title=f"选择用于替换「{row.name}」的文件")
        if not path:
            return
        data = Path(path).read_bytes()
        if row.add is not None:
            row.add = WriteEntry(row.add.name, data, row.add.time_raw, row.add.reserved)
        elif row.entry is not None:
            self.edits[row.entry.index] = data
            self._edit_version += 1
            self._edit_versions[row.entry.index] = self._edit_version
        row.size = len(data)
        row.packed = len(data)
        row.edited = True
        self._apply_filter()
        self._on_select()
        self.status.set_message(f"已准备替换：{row.name}")

    def add_files(self) -> None:
        if not self.pkg:
            messagebox.showinfo("提示", "请先打开一个资源包。", parent=self)
            return
        paths = filedialog.askopenfilenames(title="选择要添加的文件")
        if not paths:
            return
        for path in paths:
            p = Path(path)
            default_name = p.name
            if not messagebox.askyesno(
                    "添加文件", f"添加「{p.name}」\n\n内部路径默认为：{default_name}\n\n是否继续？",
                    parent=self):
                continue
            data = p.read_bytes()
            ts = datetime_to_timestamp(datetime.fromtimestamp(p.stat().st_mtime))
            w = WriteEntry(encode_name_safe(default_name), data, ts)
            self.added.append(w)
            self._add_seq += 1
            self.rows.append(Row(
                key=f"new:{self._add_seq}", name=default_name,
                suffix=p.suffix.lower(), time_text=datetime.fromtimestamp(
                    p.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                size=len(data), packed=len(data), add=w, edited=True))
        self._apply_filter()
        self.status.set_message("已添加文件，保存后写入资源包")

    def delete_selected(self) -> None:
        rows = self._selected_rows()
        if not rows or not self.pkg:
            return
        if not messagebox.askyesno("删除条目",
                                   f"确定删除选中的 {len(rows)} 个条目吗？\n（需要点击“另存为”才会写入文件）",
                                   parent=self):
            return
        for row in rows:
            if row.add is not None:
                for i, w in enumerate(self.added):
                    if w is row.add:
                        self.added.pop(i)
                        break
            elif row.entry is not None:
                self.deleted.add(row.entry.index)
            if row in self.rows:
                self.rows.remove(row)
        self._apply_filter()
        self._update_buttons()
        self._active_preview_key = None
        self._preview_row = None
        self.preview.clear("已删除，保存后生效")
        self.status.set_message("已标记删除，保存后生效")

    # --------------------------------------------------------------- 预览
    def preview_selected(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        row = rows[0]
        if row.suffix not in IMAGE_SUFFIXES:
            messagebox.showinfo("无法预览",
                                f"「{row.name}」不是支持的图片格式。\n"
                                f"支持：{', '.join(sorted(IMAGE_SUFFIXES))}", parent=self)
            return
        if not self.show_preview_var.get():
            self.show_preview_var.set(True)
            self._toggle_preview()
        else:
            self._on_select()

    def copy_path(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        text = "\n".join(r.name for r in rows)
        self.clipboard_clear()
        self.clipboard_append(text)
        self.status.set_message("已复制内部路径")

    def reveal_selected(self) -> None:
        if self.pkg:
            self._open_folder(self.pkg.path.parent)

    # --------------------------------------------------------------- 工具
    def _open_folder(self, path: Path) -> None:
        try:
            os.startfile(str(path))  # type: ignore[attr-defined]
        except OSError as exc:
            messagebox.showerror("打开失败", str(exc), parent=self)

    def _cancel_task(self) -> None:
        if self._task:
            self._task.cancel()

    def _on_error(self, exc: Exception, tb: str) -> None:
        self.status.stop_progress("操作失败")
        if self.pkg is None:
            self.empty_hint.configure(text="打开一个 .package 文件开始\n或把文件直接拖入窗口")
        messagebox.showerror("出错了", str(exc), parent=self)

    def close_package(self) -> None:
        if self.pkg:
            self.pkg.close()
            self.pkg = None
        self.rows.clear()
        self._by_key.clear()
        self._preview_cache.clear()
        self._active_preview_key = None
        self._preview_row = None
        self._render_token += 1
        self._show_tree()
        self.tree.delete(*self.tree.get_children())
        self.preview.clear()
        self.info_title.configure(text="尚未打开资源包")
        self.info_meta.configure(text="打开一个 .package 文件，或把文件拖入窗口")
        self.empty_hint.configure(text="打开一个 .package 文件开始\n或把文件直接拖入窗口")
        self.empty_hint.place(relx=0.5, rely=0.5, anchor="center")
        self._update_buttons()


def encode_name_safe(name: str) -> bytes:
    try:
        return name.encode("gbk")
    except UnicodeEncodeError:
        return name.encode("gbk", "replace")
