"""换装（基础版）页面。

还原旧版“换装伴侣”的流程：加载 res 数据 -> 选择当前装备与目标装备 ->
修改 obj_char.package 中对应的模型/贴图条目，并记录哪些装备已被替换。
"""

from __future__ import annotations

import os
import shutil
import tkinter as tk
from collections import OrderedDict
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from ..core import backup as backup_util
from ..core import gameproc, recover, swapper
from ..core.catalog import (
    CATEGORY_CLOTHING,
    CATEGORY_MOUNT,
    CATEGORY_WEAPON,
    IDENTITY_GROUPS,
    SUB_CARD_CLOTHING,
    SUB_IDENTITY,
    WEAPON_TYPES,
)
from ..core.history import SwapHistory, SwapRecord, normalize_dir
from ..core.pck import human_size
from ..core.respaths import find_asset_exact
from ..core.swapper import OBJ_PACKAGE, ArtItem, Catalog
from ..core.worker import BackgroundTask
from .theme import Theme
from .widgets import (
    AsyncPreview,
    Card,
    RoundButton,
    StatusBar,
    ToolTip,
    fit_column_width,
    fit_photo,
    preview_from_bytes,
)


def _short(text: str, limit: int = 22) -> str:
    """单行显示用：超长路径截断，完整内容交给悬浮提示。"""
    text = text or "-"
    return text if len(text) <= limit else text[:limit - 1] + "…"


_PART_LABELS = {
    "cloth": "衣服",
    "hat": "头部",
    "pants": "裤子",
    "shoes": "鞋子",
    "suit": "整身",
}


def _part_label(kind: str) -> str:
    return _PART_LABELS.get((kind or "").lower(), kind or "部件")


# 抽屉遮罩：Toplevel + -alpha，只在 Windows 上启用；不要时直接改 False。
DRAWER_SCRIM_ENABLED = True
DRAWER_SCRIM_ALPHA = 0.18

THUMB_CACHE_LIMIT = 32
SEARCH_DEBOUNCE_MS = 160
PICKER_LIMIT = 1200


class EquipPicker(tk.Frame):
    def __init__(self, parent, theme: Theme, title: str, status: StatusBar,
                 on_change=None) -> None:
        super().__init__(parent, bg=theme.colors["bg"])
        px = theme.px
        self.theme = theme
        self.status = status
        self.on_change = on_change
        self.catalog: Catalog | None = None
        self.items: list[ArtItem] = []
        self.current: ArtItem | None = None
        self.gender: str | None = None
        self.filter_state = (None, None, None, None)  # 大类/子类/身份归属/武器类型
        self.badges: dict[str, SwapRecord] = {}
        self._list_after = None
        self._thumb_cache: OrderedDict = OrderedDict()
        self._thumb_key = None
        self._thumb_loader = AsyncPreview(self, self._on_thumb_ready)

        card = Card(self, theme, padding=12)
        card.pack(fill="both", expand=True)
        root = card.inner

        tk.Label(root, text=title, bg=theme.colors["surface"], fg=theme.colors["ink"],
                 font=theme.font_bold, anchor="w").pack(fill="x")

        search_row = tk.Frame(root, bg=theme.colors["surface"])
        search_row.pack(fill="x", pady=(px(8), px(6)))
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._schedule_refresh_list())
        ent = tk.Entry(search_row, textvariable=self.search_var, bd=0,
                       bg=theme.colors["surface_alt"], fg=theme.colors["ink"],
                       insertbackground=theme.colors["ink"], font=theme.font,
                       highlightthickness=1, highlightbackground=theme.colors["border"],
                       highlightcolor=theme.colors["accent"])
        ent.pack(side="left", fill="x", expand=True, ipady=px(5), padx=(0, px(6)))
        RoundButton(search_row, theme, "查找", variant="soft",
                    command=self._refresh_list).pack(side="left")

        body = tk.Frame(root, bg=theme.colors["surface"])
        body.pack(fill="both", expand=True)

        left = tk.Frame(body, bg=theme.colors["surface"])
        left.pack(side="left", fill="both", expand=True)
        self.listbox = tk.Listbox(left, bd=0, relief="flat",
                                  highlightthickness=1,
                                  highlightbackground=theme.colors["border"],
                                  highlightcolor=theme.colors["accent"],
                                  bg=theme.colors["surface_alt"], fg=theme.colors["ink"],
                                  selectbackground=theme.colors["select"],
                                  selectforeground=theme.colors["ink"],
                                  selectborderwidth=0,
                                  font=theme.font_small, activestyle="none",
                                  exportselection=False)
        sb = ttk.Scrollbar(left, orient="vertical", command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=sb.set)
        self.listbox.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.listbox.bind("<<ListboxSelect>>", self._on_pick)

        right = tk.Frame(body, bg=theme.colors["surface"], width=px(220))
        right.pack(side="left", fill="y", padx=(px(10), 0))
        right.pack_propagate(False)

        # 预览优先占用剩余高度，详情文字放在下方（单行 + 悬浮提示）
        self.thumb = tk.Canvas(right, bg=theme.colors["surface_alt"], height=px(150),
                               bd=0, highlightthickness=1,
                               highlightbackground=theme.colors["border"])
        self.thumb.pack(fill="both", expand=True, pady=(0, px(8)))
        self._photo = None
        self._thumb_after = None
        self.thumb.bind("<Configure>", self._on_thumb_resize)

        self.detail = {}
        self._detail_full: dict[str, str] = {}
        for label in ("名称", "图标", "模型", "贴图", "类型", "状态"):
            row = tk.Frame(right, bg=theme.colors["surface"])
            row.pack(fill="x", pady=px(1))
            tk.Label(row, text=label, width=4, anchor="e", bg=theme.colors["surface"],
                     fg=theme.colors["muted"], font=theme.font_small).pack(side="left")
            val = tk.Label(row, text="-", anchor="w", bg=theme.colors["surface"],
                           fg=theme.colors["ink_soft"], font=theme.font_small)
            val.pack(side="left", fill="x", expand=True, padx=(px(6), 0))
            self.detail[label] = val
            ToolTip(val, lambda l=label: self._detail_full.get(l, ""))

    # ------------------------------------------------------------- 数据
    def set_filter(self, category: str | None = None,
                   subcategory: str | None = None,
                   identity_group: str | None = None,
                   weapon_type: str | None = None) -> None:
        """更新类型筛选（不改变搜索词与性别）。"""
        state = (category, subcategory, identity_group, weapon_type)
        if state == self.filter_state:
            return
        self.filter_state = state
        self._refresh_list()
        if self.current is not None and self.current not in self.items:
            self.current = None
            self.thumb.delete("all")
            self._photo = None
            for key in ("名称", "图标", "模型", "贴图", "类型", "状态"):
                self._set_detail_value(key, "-")

    def set_gender(self, gender: str | None) -> None:
        """切换男女模型视图；只影响列表筛选，不改动已加载的目录。"""
        if self.gender == gender:
            return
        self.gender = gender
        self.current = None
        self._thumb_cache.clear()
        self._thumb_key = None
        self._refresh_list()

    def set_catalog(self, catalog: Catalog) -> None:
        self.catalog = catalog
        self.current = None
        self._thumb_cache.clear()
        self._thumb_key = None
        self._refresh_list()
        self._detail_full.clear()
        for key in ("名称", "图标", "模型", "贴图", "类型", "状态"):
            self._detail_full[key] = "-"
            self.detail[key].configure(text="-")
        self.thumb.delete("all")
        self._photo = None

    def _schedule_refresh_list(self) -> None:
        if self._list_after is not None:
            try:
                self.after_cancel(self._list_after)
            except tk.TclError:
                pass
        self._list_after = self.after(SEARCH_DEBOUNCE_MS, self._refresh_list)

    def _refresh_list(self) -> None:
        if self._list_after is not None:
            try:
                self.after_cancel(self._list_after)
            except tk.TclError:
                pass
            self._list_after = None
        self.listbox.delete(0, "end")
        self.items = []
        if not self.catalog:
            return
        labels: list[str] = []
        replaced_rows: list[int] = []
        category, subcategory, identity_group, weapon_type = self.filter_state
        for it in self.catalog.filter(self.search_var.get(), limit=PICKER_LIMIT,
                                      gender=self.gender,
                                      category=category,
                                      subcategory=subcategory,
                                      identity_group=identity_group,
                                      weapon_type=weapon_type):
            self.items.append(it)
            tag = f"  [{it.type_label}]" if it.type_label else ""
            replaced = self.badges.get(it.key)
            labels.append(f"{'✓ ' if replaced else ''}{it.label}{tag}")
            if replaced:
                replaced_rows.append(len(labels) - 1)
        if labels:
            # 一次性插入比逐条 insert 少几百次 Tcl 调用，搜索输入明显更跟手。
            self.listbox.insert("end", *labels)
        for index in replaced_rows:
            self.listbox.itemconfig(index,
                                    foreground=self.theme.colors["accent"])

    def _set_detail_value(self, key: str, text: str, limit: int = 22) -> None:
        full = text or "-"
        self._detail_full[key] = full
        self.detail[key].configure(text=_short(full, limit))

    def _set_detail(self, it: ArtItem) -> None:
        self.current = it
        self._set_detail_value("名称", it.label)
        self._set_detail_value("图标", it.icon)
        self._set_detail_value("模型", it.model)
        self._set_detail_value("贴图", it.art_pack)
        self._set_detail_value("类型", it.type_label)
        record = self.badges.get(it.key)
        if record:
            self._set_detail_value("状态", f"已替换 → {record.target_label}", 26)
            self.detail["状态"].configure(fg=self.theme.colors["accent"])
        else:
            self._set_detail_value("状态", "未替换（原始外观）", 26)
            self.detail["状态"].configure(fg=self.theme.colors["muted"])

    def _on_pick(self, _event=None) -> None:
        sel = self.listbox.curselection()
        if not sel:
            return
        it = self.items[sel[0]]
        self._set_detail(it)
        self._show_thumb(it)
        if self.on_change:
            self.on_change()

    def _thumb_key_for(self, it: ArtItem):
        if not self.catalog:
            return None
        return (str(self.catalog.res_dir), it.icon, it.model)

    def _show_thumb(self, it: ArtItem) -> None:
        self.thumb.delete("all")
        self._photo = None
        if not self.catalog:
            return
        key = self._thumb_key_for(it)
        if key is not None and key in self._thumb_cache:
            cached = self._thumb_cache[key]
            self._thumb_cache.move_to_end(key)
            self._thumb_key = key
            if cached is not None and getattr(cached, "path", None):
                self._draw_thumb(cached)
            else:
                self._draw_thumb_text("无预览")
            return
        self._thumb_key = key
        self._draw_thumb_text("正在加载预览…")
        if key is None:
            return
        res_dir = self.catalog.res_dir
        icon, model = it.icon, it.model
        self._thumb_loader.request(
            key, lambda: self._load_thumb(res_dir, icon, model))

    @staticmethod
    def _load_thumb(res_dir: Path, icon: str, model: str):
        """后台线程：依次尝试图标、模型，返回 Preview 或 None。"""
        for field in (icon, model):
            if not field:
                continue
            data = swapper.read_asset_bytes(res_dir, field)
            if not data:
                continue
            preview = preview_from_bytes(data)
            if preview is not None and preview.path:
                return preview
        return None

    def _on_thumb_ready(self, key, preview) -> None:
        if isinstance(preview, Exception):
            preview = None
        if key is not None:
            if preview is None:
                self._thumb_cache[key] = None
            else:
                self._thumb_cache[key] = preview
                self._thumb_cache.move_to_end(key)
            while len(self._thumb_cache) > THUMB_CACHE_LIMIT:
                self._thumb_cache.popitem(last=False)
        if key != self._thumb_key:
            return
        if preview is None or not getattr(preview, "path", None):
            if preview is not None and getattr(preview, "error", None):
                self._draw_thumb_text(preview.error)
            else:
                self._draw_thumb_text("无预览")
            return
        self._draw_thumb(preview)

    def _draw_thumb(self, preview) -> None:
        try:
            self.thumb.delete("all")
            self._photo = None
            cw = max(self.thumb.winfo_width(), self.theme.px(200))
            ch = max(self.thumb.winfo_height(), self.theme.px(150))
            max_w = max(cw - self.theme.px(12), self.theme.px(100))
            max_h = max(ch - self.theme.px(12), self.theme.px(100))
            photo = fit_photo(preview.path, max_w, max_h, self.thumb)
            self._photo = photo
            self.thumb.create_image(cw // 2, ch // 2, image=photo)
        except tk.TclError as exc:
            self._draw_thumb_text(f"无法显示图片：{exc}")

    def _draw_thumb_text(self, text: str) -> None:
        self.thumb.delete("all")
        self._photo = None
        self.thumb.create_text(self.theme.px(10), self.theme.px(10), anchor="nw", text=text,
                               fill=self.theme.colors["muted"], font=self.theme.font_small)

    def _on_thumb_resize(self, _event=None) -> None:
        """窗口缩放后延后重绘预览，避免拖动时反复解码图片。"""
        if self.current is None:
            return
        if self._thumb_after is not None:
            try:
                self.after_cancel(self._thumb_after)
            except tk.TclError:
                pass
        self._thumb_after = self.after(150, self._redraw_thumb)

    def _redraw_thumb(self) -> None:
        self._thumb_after = None
        if self.current is not None:
            self._show_thumb(self.current)

    def set_item(self, item: ArtItem | None) -> None:
        if item is None:
            return
        for i, it in enumerate(self.items):
            if it is item:
                self.listbox.selection_clear(0, "end")
                self.listbox.selection_set(i)
                self.listbox.see(i)
                self._set_detail(item)
                self._show_thumb(item)
                return

    def set_badges(self, badges: dict[str, SwapRecord]) -> None:
        """更新“已替换”标记（只影响列表显示，不修改数据）。"""
        new_badges = dict(badges)
        if new_badges == self.badges:
            return
        self.badges = new_badges
        current = self.current
        self._refresh_list()
        if current is not None:
            self.set_item(current)

    def select_item(self, item: ArtItem) -> None:
        """清空搜索条件并选中指定装备（用于从记录列表定位）。"""
        self.search_var.set(item.label or item.key)
        self._refresh_list()
        self.set_item(item)


class SwapTab(tk.Frame):
    def __init__(self, parent, theme: Theme, status: StatusBar, config, app) -> None:
        super().__init__(parent, bg=theme.colors["bg"])
        self.theme = theme
        self.status = status
        self.config = config
        self.app = app
        self.catalog: Catalog | None = None
        self.history = SwapHistory(config)
        self.gender_var = tk.StringVar(
            value="男" if config.get("swap_gender") == "male" else "女")
        self.type_var = tk.StringVar(value="全部")
        self.class_var = tk.StringVar(value="全部")
        self.sub_var = tk.StringVar(value="全部")
        self.part_var = tk.StringVar(value="整套")
        self.pending: list[tuple[ArtItem, ArtItem]] = []
        self._pending_expanded = False
        self._history_expanded = False
        self._active_drawer: tk.Frame | None = None
        self.history_ids: dict[str, SwapRecord] = {}
        self._drawer_anim = None
        self._scrim = None
        self._scrim_visible = False
        self._build()
        self._refresh_filter_options()
        self._apply_filters()

    def _gender_key(self) -> str:
        return "male" if self.gender_var.get() == "男" else "female"

    def _on_gender_change(self, _event=None) -> None:
        """切换男女外观；同一件装备的男女模型是两套资源，必须分别挑选。"""
        if self.type_var.get() != CATEGORY_CLOTHING:
            return
        key = self._gender_key()
        self.config.set("swap_gender", key)
        self.left.set_gender(key)
        self.right.set_gender(key)
        self.action_info.configure(text=f"已切换为{'男' if key == 'male' else '女'}性外观")

    # ------------------------------------------------------------- 类型筛选
    def _refresh_filter_options(self) -> None:
        """按“类型 -> 分类 -> 细分”级联刷新下拉选项。"""
        type_ = self.type_var.get()
        if type_ == CATEGORY_CLOTHING:
            classes = ("全部", SUB_IDENTITY, "风物志服装")
        elif type_ == CATEGORY_WEAPON:
            classes = ("风物志武器",)
        elif type_ == CATEGORY_MOUNT:
            classes = ("战马",)
        else:
            classes = ("全部",)
        self.class_box.configure(values=classes)
        if self.class_var.get() not in classes:
            self.class_var.set(classes[0])

        cls = self.class_var.get()
        if type_ == CATEGORY_CLOTHING and cls == SUB_IDENTITY:
            subs = ("全部",) + IDENTITY_GROUPS
        elif type_ == CATEGORY_WEAPON:
            subs = ("全部",) + WEAPON_TYPES
        else:
            subs = ("全部",)
        self.sub_box.configure(values=subs)
        if self.sub_var.get() not in subs:
            self.sub_var.set(subs[0])
        self._update_part_visibility()
        self._update_gender_visibility()

    def _update_part_visibility(self) -> None:
        """部件选择只对风物志服装显示；身份装/武器/坐骑没有这个选择。"""
        visible = (self.type_var.get() == CATEGORY_CLOTHING
                   and self.class_var.get() == "风物志服装")
        if visible:
            if not self.part_frame.winfo_manager():
                before = (self.gender_frame
                          if self.gender_frame.winfo_manager() else self.filter_info)
                self.part_frame.pack(side="left", before=before)
        else:
            self.part_frame.pack_forget()

    def _on_part_change(self) -> None:
        scope = self._part_scope()
        text = {"body": "只替换衣服（衣/裤/鞋）",
                "head": "只替换头部",
                "all": "整套替换（衣服 + 头部）"}[scope]
        self.action_info.configure(text=f"风物志部件：{text}")

    def _part_scope(self) -> str:
        text = self.part_var.get()
        if text == "仅头部":
            return "head"
        if text.startswith("仅衣服"):
            return "body"
        return "all"

    def _update_gender_visibility(self) -> None:
        """性别是服装专属条件：其他类型直接隐藏，避免误以为武器/坐骑也分性别。"""
        if self.type_var.get() == CATEGORY_CLOTHING:
            if not self.gender_frame.winfo_manager():
                self.gender_frame.pack(side="left", before=self.filter_info)
        else:
            self.gender_frame.pack_forget()

    def _on_type_change(self, _event=None) -> None:
        self.class_var.set("全部")
        self.sub_var.set("全部")
        self._refresh_filter_options()
        self._apply_filters()

    def _on_class_change(self, _event=None) -> None:
        self.sub_var.set("全部")
        self._refresh_filter_options()
        self._apply_filters()

    def _on_sub_change(self, _event=None) -> None:
        self._apply_filters()

    def _filter_values(self) -> tuple[str | None, str | None,
                                      str | None, str | None]:
        """把三个下拉框翻译成 Catalog.filter 的参数。"""
        type_ = self.type_var.get()
        cls = self.class_var.get()
        sub = self.sub_var.get()
        category = subcategory = identity_group = weapon_type = None
        if type_ == CATEGORY_CLOTHING:
            category = CATEGORY_CLOTHING
            if cls == SUB_IDENTITY:
                subcategory = SUB_IDENTITY
                if sub != "全部":
                    identity_group = sub
            elif cls == "风物志服装":
                subcategory = SUB_CARD_CLOTHING
        elif type_ == CATEGORY_WEAPON:
            category = CATEGORY_WEAPON
            if sub != "全部":
                weapon_type = sub
        elif type_ == CATEGORY_MOUNT:
            category = CATEGORY_MOUNT
        return category, subcategory, identity_group, weapon_type

    def _apply_filters(self) -> None:
        # 性别只在对“服装”筛选时生效；切到武器/坐骑/全部时显式解除，
        # 否则会残留上一次的性别条件。
        gender = (self._gender_key()
                  if self.type_var.get() == CATEGORY_CLOTHING else None)
        self.left.set_gender(gender)
        self.right.set_gender(gender)
        values = self._filter_values()
        self.left.set_filter(*values)
        self.right.set_filter(*values)

    def _reset_filters(self) -> None:
        """定位记录 / 清单项前先回到“全部”，避免目标被当前筛选隐藏。"""
        self.type_var.set("全部")
        self.class_var.set("全部")
        self.sub_var.set("全部")
        self._refresh_filter_options()
        self._apply_filters()

    def _build(self) -> None:
        c = self.theme.colors
        px = self.theme.px
        outer = tk.Frame(self, bg=c["bg"])
        outer.pack(fill="both", expand=True, padx=px(14), pady=(px(12), px(10)))

        # res 目录
        top = tk.Frame(outer, bg=c["surface"], highlightthickness=1,
                       highlightbackground=c["border"])
        top.pack(fill="x", pady=(0, px(10)))
        tk.Label(top, text="游戏 res 目录", bg=c["surface"], fg=c["ink"],
                 font=self.theme.font_bold).pack(side="left", padx=(px(14), px(6)),
                                                 pady=px(10))
        info = tk.Label(top, text="ⓘ", bg=c["surface"], fg=c["muted"],
                        font=self.theme.font_small, cursor="hand2")
        info.pack(side="left", padx=(0, px(8)), pady=px(10))
        ToolTip(info, "修改前工具会自动备份涉及的模型包；批量应用时每个包只写一次、只备份 1 次。\n"
                      "每次应用都会记录在“替换记录”中。\n"
                      "模型包较大（3GB 级），首次修改前请确认磁盘空间。")
        self.res_var = tk.StringVar(value=self.config.get("res_dir", ""))
        tk.Entry(top, textvariable=self.res_var, state="readonly", bd=0,
                 readonlybackground=c["surface_alt"], fg=c["ink_soft"],
                 font=self.theme.font_small, width=60, relief="flat",
                 highlightthickness=1, highlightbackground=c["border"],
                 highlightcolor=c["accent"]).pack(side="left", fill="x",
                                                  expand=True, pady=px(8),
                                                  ipady=px(3), padx=(0, px(8)))
        RoundButton(top, self.theme, "浏览…", variant="soft",
                    command=self.choose_res).pack(side="left", padx=px(6),
                                                  pady=px(6))
        RoundButton(top, self.theme, "加载数据", variant="primary",
                    command=self.load_data).pack(side="left", padx=(0, px(14)),
                                                 pady=px(6))

        # 类型筛选。左右两侧共用同一套条件，避免选出跨类型的一组。
        filters = tk.Frame(outer, bg=c["surface"], highlightthickness=1,
                           highlightbackground=c["border"])
        filters.pack(fill="x", pady=(0, px(10)))
        tk.Label(filters, text="类型", bg=c["surface"], fg=c["muted"],
                 font=self.theme.font_small).pack(side="left",
                                                  padx=(px(14), px(4)),
                                                  pady=px(8))
        self.type_box = ttk.Combobox(
            filters, textvariable=self.type_var, values=("全部", "服装", "武器", "坐骑"),
            width=6, state="readonly", font=self.theme.font_small)
        self.type_box.pack(side="left", padx=(0, px(12)))
        self.type_box.bind("<<ComboboxSelected>>", self._on_type_change)
        ToolTip(self.type_box, "只替换同一类型：服装→服装、武器→武器、坐骑→坐骑。")

        tk.Label(filters, text="分类", bg=c["surface"], fg=c["muted"],
                 font=self.theme.font_small).pack(side="left",
                                                  padx=(0, px(4)))
        self.class_box = ttk.Combobox(
            filters, textvariable=self.class_var, values=("全部",),
            width=10, state="readonly", font=self.theme.font_small)
        self.class_box.pack(side="left", padx=(0, px(12)))
        self.class_box.bind("<<ComboboxSelected>>", self._on_class_change)

        tk.Label(filters, text="细分", bg=c["surface"], fg=c["muted"],
                 font=self.theme.font_small).pack(side="left",
                                                  padx=(0, px(4)))
        self.sub_box = ttk.Combobox(
            filters, textvariable=self.sub_var, values=("全部",),
            width=12, state="readonly", font=self.theme.font_small)
        self.sub_box.pack(side="left", padx=(0, px(12)))
        self.sub_box.bind("<<ComboboxSelected>>", self._on_sub_change)

        self.filter_info = tk.Label(
            filters, text="身份装与风物志服装不能互转；武器需同类型；服装需同性别。",
            bg=c["surface"], fg=c["muted"], font=self.theme.font_small,
            anchor="w")
        self.filter_info.pack(side="left", fill="x", expand=True,
                              padx=(0, px(14)))
        ToolTip(self.filter_info,
                "身份装是一整身模型，风物志服装由衣/帽/裤/鞋多个部件组成，两者不能互转。\n"
                "风物志服装缺少头部时，只替换它实际拥有的部件，头部保持原样。\n"
                "武器只允许同类型替换（单剑不能换成双剑）；服装必须支持当前性别。")

        # 部件选择只对“风物志服装”生效：衣服与头部可以分开替换。
        self.part_frame = tk.Frame(filters, bg=c["surface"])
        tk.Label(self.part_frame, text="部件", bg=c["surface"], fg=c["muted"],
                 font=self.theme.font_small).pack(side="left", padx=(0, px(4)))
        self.part_box = ttk.Combobox(
            self.part_frame, textvariable=self.part_var,
            values=("整套", "仅衣服（衣/裤/鞋）", "仅头部"),
            width=15, state="readonly", font=self.theme.font_small)
        self.part_box.pack(side="left", padx=(0, px(12)))
        self.part_box.bind("<<ComboboxSelected>>", lambda _e: self._on_part_change())
        ToolTip(self.part_box,
                "风物志服装的衣服与头部是独立部件，可以分开替换。\n"
                "“仅衣服”会替换衣/裤/鞋，“仅头部”只替换头部；\n"
                "目标缺少对应部件时保持当前外观。\n"
                "该选择对本次应用的所有风物志服装生效；需要不同部位请分两次应用。")
        self.part_frame.pack(side="left", before=self.filter_info)

        # 性别只属于服装筛选：类型不是“服装”时整组控件不渲染，也不参与过滤。
        self.gender_frame = tk.Frame(filters, bg=c["surface"])
        tk.Label(self.gender_frame, text="性别", bg=c["surface"], fg=c["muted"],
                 font=self.theme.font_small).pack(side="left", padx=(0, px(4)))
        self.gender_box = ttk.Combobox(
            self.gender_frame, textvariable=self.gender_var,
            values=("女", "男"), width=4, state="readonly",
            font=self.theme.font_small)
        self.gender_box.pack(side="left", padx=(0, px(12)))
        self.gender_box.bind("<<ComboboxSelected>>", self._on_gender_change)
        ToolTip(self.gender_box,
                "只对服装生效：只显示/替换所选性别的服装。\n"
                "武器、坐骑不区分性别；身份装与风物志服装也不能跨性别替换。\n"
                "少林等男性门派装选“男”，峨眉等女性门派装选“女”。")
        self.gender_frame.pack(side="left", before=self.filter_info)

        panes = tk.Frame(outer, bg=c["bg"])
        panes.pack(fill="both", expand=True)
        self.left = EquipPicker(panes, self.theme, "当前物品（将被改写）", self.status)
        self.left.pack(side="left", fill="both", expand=True)
        self.right = EquipPicker(panes, self.theme, "改为外观（提供新外观）", self.status)
        self.right.pack(side="left", fill="both", expand=True, padx=(px(12), 0))
        # 双击右侧装备 = 把当前这一对加入待修改清单
        self.right.listbox.bind("<Double-1>", lambda _e: self.add_pending())

        self._build_pending(self, c)
        self._build_history_drawer(self, c)

        self.actions = tk.Frame(outer, bg=c["bg"])
        self.actions.pack(fill="x", pady=(px(8), 0))
        RoundButton(self.actions, self.theme, "改回原来",
                    command=self.restore).pack(side="left")
        RoundButton(self.actions, self.theme, "＋ 加入待修改", variant="soft",
                    command=self.add_pending).pack(side="left", padx=(px(8), 0))
        self.apply_button = RoundButton(self.actions, self.theme, "确认修改",
                                        variant="primary", command=self.apply)
        self.apply_button.pack(side="left", padx=px(8))
        self.pending_toggle = RoundButton(self.actions, self.theme, "待修改清单 ▾",
                                          variant="ghost",
                                          command=self._toggle_pending)
        self.pending_toggle.pack(side="left")
        self.history_button = RoundButton(self.actions, self.theme, "替换记录 ▾",
                                          variant="soft",
                                          command=self._toggle_history)
        self.history_button.pack(side="left", padx=(px(8), 0))
        self.action_info = tk.Label(self.actions, text="尚未加载数据", bg=c["bg"],
                                    fg=c["muted"], font=self.theme.font_small)
        self.action_info.pack(side="left", padx=px(12))
        RoundButton(self.actions, self.theme, "运行游戏",
                    command=self.run_game).pack(side="right")

        self._refresh_pending()
        self._refresh_history()
        self.bind("<Configure>", self._on_swap_configure, add="+")
        self.bind("<Map>", self._on_swap_map, add="+")
        self.bind("<Unmap>", self._on_swap_unmap, add="+")
        root = self.winfo_toplevel()
        root.bind("<Configure>", self._on_root_configure, add="+")
        root.bind("<Unmap>", self._on_root_unmap, add="+")
        root.bind("<Map>", self._on_root_map, add="+")
        self._build_scrim()

    def _build_pending(self, parent: tk.Misc, c: dict[str, str]) -> None:
        """底部抽屉式待修改清单：浮在页面上层，不挤压其他元素。"""
        px = self.theme.px
        self.pending_body = tk.Frame(parent, bg=c["surface"],
                                     highlightthickness=1,
                                     highlightbackground=c["border"],
                                     bd=0)
        # 顶部强调线，作为抽屉的“把手”
        tk.Frame(self.pending_body, bg=c["accent"], height=px(3)).pack(fill="x")

        head = tk.Frame(self.pending_body, bg=c["surface"])
        head.pack(fill="x", padx=px(16), pady=(px(8), px(4)))
        tk.Label(head, text="待修改清单", bg=c["surface"], fg=c["ink"],
                 font=self.theme.font_bold, anchor="w").pack(side="left")
        self.pending_count_label = tk.Label(
            head, text="0 项", bg=c["surface"], fg=c["muted"],
            font=self.theme.font_small, anchor="w")
        self.pending_count_label.pack(side="left", padx=(px(8), 0))
        RoundButton(head, self.theme, "收起 ▾", variant="ghost",
                    command=self._collapse_pending).pack(side="right")

        table = tk.Frame(self.pending_body, bg=c["surface"])
        table.pack(fill="both", expand=True, padx=px(16), pady=(0, px(6)))
        columns = ("source", "target", "type")
        self.pending_tree = ttk.Treeview(table, columns=columns, show="headings",
                                         height=4, selectmode="extended")
        for col, text, width_, anchor, stretch in (
            ("source", "当前装备（将被改写）", 300, "w", True),
            ("target", "改为外观", 300, "w", True),
            ("type", "类型", 120, "w", False),
        ):
            self.pending_tree.heading(col, text=text)
            self.pending_tree.column(
                col, width=fit_column_width(self.theme, width_, text),
                anchor=anchor, stretch=stretch)
        sb = ttk.Scrollbar(table, orient="vertical",
                           command=self.pending_tree.yview)
        self.pending_tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.pending_tree.pack(side="left", fill="both", expand=True)
        self.pending_tree.bind("<Double-1>", lambda _e: self._locate_pending())

        footer = tk.Frame(self.pending_body, bg=c["surface"])
        footer.pack(fill="x", padx=px(16), pady=(0, px(10)))
        RoundButton(footer, self.theme, "删除选中", variant="ghost",
                    command=self._remove_pending).pack(side="left")
        RoundButton(footer, self.theme, "清空清单", variant="ghost",
                    command=self._clear_pending).pack(side="left",
                                                     padx=(px(6), 0))
        self.pending_info = tk.Label(footer, text="应用时按包各写一次、各备份 1 次",
                                     bg=c["surface"], fg=c["muted"],
                                     font=self.theme.font_small)
        self.pending_info.pack(side="left", padx=(px(12), 0))
        RoundButton(footer, self.theme, "关闭",
                    command=self._collapse_pending).pack(side="right",
                                                         padx=(0, px(8)))
        self.drawer_apply_button = RoundButton(
            footer, self.theme, "应用修改", variant="primary", command=self.apply)
        self.drawer_apply_button.pack(side="right")

    def _build_history_drawer(self, parent: tk.Misc, c: dict[str, str]) -> None:
        """与待修改清单共用同一种底部抽屉样式。"""
        px = self.theme.px
        self.history_body = tk.Frame(parent, bg=c["surface"],
                                     highlightthickness=1,
                                     highlightbackground=c["border"], bd=0)
        tk.Frame(self.history_body, bg=c["accent"], height=px(3)).pack(fill="x")

        head = tk.Frame(self.history_body, bg=c["surface"])
        head.pack(fill="x", padx=px(16), pady=(px(8), px(2)))
        tk.Label(head, text="替换记录", bg=c["surface"], fg=c["ink"],
                 font=self.theme.font_bold, anchor="w").pack(side="left")
        self.history_count_label = tk.Label(
            head, text="0 项", bg=c["surface"], fg=c["muted"],
            font=self.theme.font_small, anchor="w")
        self.history_count_label.pack(side="left", padx=(px(8), 0))
        RoundButton(head, self.theme, "收起 ▾", variant="ghost",
                    command=self._collapse_history).pack(side="right")

        self.history_summary_label = tk.Label(
            self.history_body, text="尚未替换任何装备", bg=c["surface"],
            fg=c["ink_soft"], font=self.theme.font_small, anchor="w")
        self.history_summary_label.pack(fill="x", padx=px(16), pady=(0, px(6)))

        table = tk.Frame(self.history_body, bg=c["surface"])
        table.pack(fill="both", expand=True, padx=px(16), pady=(0, px(6)))
        columns = ("source", "target", "type", "replaced", "batch", "time")
        self.history_tree = ttk.Treeview(table, columns=columns,
                                         show="headings", height=4,
                                         selectmode="browse")
        for col, text, width_, anchor, stretch in (
            ("source", "当前装备（原始外观）", 220, "w", True),
            ("target", "已替换为", 220, "w", True),
            ("type", "类型", 90, "w", False),
            ("replaced", "资源数", 65, "center", False),
            ("batch", "批次", 80, "center", False),
            ("time", "修改时间", 150, "w", False),
        ):
            self.history_tree.heading(col, text=text)
            self.history_tree.column(
                col, width=fit_column_width(self.theme, width_, text),
                anchor=anchor, stretch=stretch)
        sb = ttk.Scrollbar(table, orient="vertical",
                           command=self.history_tree.yview)
        self.history_tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.history_tree.pack(side="left", fill="both", expand=True)
        self.history_tree.bind("<Double-1>", lambda _e: self._locate_history())

        footer = tk.Frame(self.history_body, bg=c["surface"])
        footer.pack(fill="x", padx=px(16), pady=(0, px(10)))
        RoundButton(footer, self.theme, "清空记录", variant="ghost",
                    command=self._clear_history).pack(side="left")
        self.history_info = tk.Label(
            footer, text="双击记录可定位到左右选择框", bg=c["surface"],
            fg=c["muted"], font=self.theme.font_small)
        self.history_info.pack(side="left", padx=(px(12), 0))
        RoundButton(footer, self.theme, "关闭",
                    command=self._collapse_history).pack(side="right")
        RoundButton(footer, self.theme, "恢复这一项", variant="primary",
                    command=self._restore_history_record).pack(side="right",
                                                               padx=(0, px(8)))
        RoundButton(footer, self.theme, "定位到选择框",
                    command=self._locate_history).pack(side="right")

    def _refresh_pending(self) -> None:
        """刷新清单表格、按钮文字与摘要（不改变抽屉开合状态）。"""
        self.pending_tree.delete(*self.pending_tree.get_children())
        for index, (src, dst) in enumerate(self.pending):
            self.pending_tree.insert("", "end", iid=str(index), values=(
                src.label or src.key,
                dst.label or dst.key,
                src.type_label or "-",
            ))
        count = len(self.pending)
        self.pending_count_label.configure(text=f"{count} 项")
        self.apply_button.configure(
            text=f"应用 {count} 项修改" if count else "确认修改")
        self.drawer_apply_button.configure(
            text=f"应用 {count} 项修改" if count else "应用修改",
            state="normal" if count else "disabled")
        if self._pending_expanded:
            self.pending_toggle.configure(text="收起清单 ▴")
        elif count:
            self.pending_toggle.configure(text=f"待修改 {count} 项 ▾")
        else:
            self.pending_toggle.configure(text="待修改清单 ▾")
        if count > 1:
            self.pending_info.configure(
                text=f"共 {count} 项；应用时一次性写入，只备份 1 次")
        else:
            self.pending_info.configure(text="应用时一次性写入，只备份 1 次")

    # ------------------------------------------------------------- 抽屉
    def _drawer_height(self) -> int:
        height = self.winfo_height()
        if height <= 1:
            height = self.theme.px(620)
        # 比例是相对“换装页内容区”而不是整个窗口。
        # 原来的 min(320, ...) 是硬上限：内容区 586px 时 70%=410px，
        # 会被截成 320px（约为窗口总高的 42%），所以看起来不到 50%。
        # 现在只保留“顶部至少露出 120px”的保护，不再固定截到 320px。
        target = int(height * 0.70)
        return max(self.theme.px(220),
                   min(target, height - self.theme.px(120)))

    def _place_drawer(self, body: tk.Frame, y: int, height: int) -> None:
        body.place(x=0, y=y, width=max(self.winfo_width(), 1), height=height)

    def _toggle_pending(self) -> None:
        if self._active_drawer is self.pending_body:
            self._collapse_drawer()
        else:
            self._expand_drawer(self.pending_body)

    def _toggle_history(self) -> None:
        if self._active_drawer is self.history_body:
            self._collapse_drawer()
        else:
            self._expand_drawer(self.history_body)

    def _expand_drawer(self, body: tk.Frame) -> None:
        if self._active_drawer is body:
            return
        self._cancel_drawer_anim()
        # 两个抽屉互斥：切换时先让另一个立即让位
        self.pending_body.place_forget()
        self.history_body.place_forget()
        self._active_drawer = body
        self._pending_expanded = body is self.pending_body
        self._history_expanded = body is self.history_body
        if self._pending_expanded:
            self._refresh_pending()
        if self._history_expanded:
            self._refresh_history_drawer()
        self._sync_history_button()
        height = self._drawer_height()
        bottom = max(self.winfo_height(), 1)
        body.lift()
        self._place_drawer(body, bottom, height)
        self._animate_drawer(body, bottom, bottom - height, height)

    def _collapse_drawer(self, body: tk.Frame | None = None) -> None:
        body = body or self._active_drawer
        if body is None or body is not self._active_drawer:
            return
        self._active_drawer = None
        self._pending_expanded = False
        self._history_expanded = False
        height = self._drawer_height()
        bottom = max(self.winfo_height(), 1)
        self._animate_drawer(body, bottom - height, bottom, height, hide=True)
        if body is self.pending_body:
            self._refresh_pending()
        self._sync_history_button()

    def _expand_pending(self) -> None:
        self._expand_drawer(self.pending_body)

    def _collapse_pending(self) -> None:
        self._collapse_drawer(self.pending_body)

    def _collapse_history(self) -> None:
        self._collapse_drawer(self.history_body)

    def _cancel_drawer_anim(self) -> None:
        if self._drawer_anim is not None:
            try:
                self.after_cancel(self._drawer_anim)
            except tk.TclError:
                pass
            self._drawer_anim = None

    def _animate_drawer(self, body: tk.Frame, start_y: int, end_y: int,
                        height: int, *, hide: bool = False,
                        steps: int = 8) -> None:
        self._cancel_drawer_anim()
        # 遮罩是独立的半透明 Toplevel：每帧改 geometry 都会让 DWM 重新合成，
        # 核显上很容易掉帧。这里只在动画开始/结束时定位一次，滑动过程中只移动抽屉。
        self._sync_scrim(start_y if hide else end_y)

        def tick(i: int) -> None:
            progress = 1 - (1 - i / steps) ** 2  # ease out
            y = int(start_y + (end_y - start_y) * progress)
            self._place_drawer(body, y, height)
            if i < steps:
                self._drawer_anim = self.after(16, lambda: tick(i + 1))
            else:
                self._drawer_anim = None
                if hide:
                    body.place_forget()
                    self._hide_scrim()
                else:
                    self._sync_scrim(end_y)

        tick(0)

    def _on_swap_configure(self, _event=None) -> None:
        """窗口尺寸变化时，让抽屉和遮罩继续贴住底部。"""
        body = self._active_drawer
        if body is None:
            return
        self._cancel_drawer_anim()
        height = self._drawer_height()
        y = max(self.winfo_height(), 1) - height
        self._place_drawer(body, y, height)
        self._sync_scrim(y)

    # ------------------------------------------------------------- 遮罩
    def _build_scrim(self) -> None:
        """半透明遮罩用独立的 Toplevel 实现，Tk 内嵌控件本身不支持 alpha。"""
        if not DRAWER_SCRIM_ENABLED:
            return
        try:
            scrim = tk.Toplevel(self)
            scrim.withdraw()
            scrim.overrideredirect(True)
            scrim.configure(bg="#000000")
            scrim.attributes("-alpha", DRAWER_SCRIM_ALPHA)
            scrim.transient(self.winfo_toplevel())
        except tk.TclError:
            return
        self._scrim = scrim
        self._make_click_through(scrim)

    @staticmethod
    def _make_click_through(window: tk.Toplevel) -> None:
        """让遮罩只负责显示，不拦截鼠标点击（Windows）。"""
        try:
            import ctypes
            hwnd = window.winfo_id()
            gwl_exstyle = -20
            ws_ex_layered = 0x00080000
            ws_ex_transparent = 0x00000020
            user32 = ctypes.windll.user32
            style = user32.GetWindowLongW(hwnd, gwl_exstyle)
            user32.SetWindowLongW(hwnd, gwl_exstyle,
                                  style | ws_ex_layered | ws_ex_transparent)
        except Exception:  # noqa: BLE001
            pass

    def _sync_scrim(self, drawer_top: int) -> None:
        """遮罩只盖住抽屉上方，避免把抽屉本身也压暗。"""
        if self._scrim is None:
            return
        try:
            if not self.winfo_ismapped():
                self._hide_scrim()
                return
            height = max(0, int(drawer_top) - 1)  # 留 1px，避免盖住抽屉顶边
            if height <= 1:
                self._hide_scrim()
                return
            self._scrim.geometry(
                f"{max(self.winfo_width(), 1)}x{height}"
                f"+{self.winfo_rootx()}+{self.winfo_rooty()}")
            if not self._scrim_visible:
                self._scrim.deiconify()
                self._scrim.lift()
                self._scrim_visible = True
        except tk.TclError:
            pass

    def _hide_scrim(self) -> None:
        if self._scrim is None:
            return
        try:
            self._scrim.withdraw()
        except tk.TclError:
            pass
        self._scrim_visible = False

    def _on_swap_map(self, _event=None) -> None:
        # 页面重新显示时，等待布局完成再同步抽屉和遮罩
        if self._active_drawer is not None:
            self.after_idle(self._on_swap_configure)

    def _on_swap_unmap(self, _event=None) -> None:
        self._hide_scrim()

    def _on_root_configure(self, event=None) -> None:
        root = self.winfo_toplevel()
        if event is not None and event.widget is not root:
            return
        if self._active_drawer is not None:
            self._on_swap_configure()

    def _on_root_unmap(self, event=None) -> None:
        if event is not None and event.widget is not self.winfo_toplevel():
            return
        self._hide_scrim()

    def _on_root_map(self, event=None) -> None:
        if event is not None and event.widget is not self.winfo_toplevel():
            return
        if self._active_drawer is not None:
            self.after_idle(self._on_swap_configure)

    def add_pending(self) -> None:
        """把左右两侧当前选择加入待修改清单。"""
        pair = self._selected_pair()
        if pair is None:
            return
        src, dst = pair
        for index, (old_src, old_dst) in enumerate(self.pending):
            if old_src.key != src.key:
                continue
            if old_dst.key == dst.key:
                messagebox.showinfo("提示", "这一组已经在待修改清单里了。",
                                    parent=self)
                return
            if not messagebox.askyesno(
                    "替换清单项",
                    f"清单中已有：\n  {old_src.label} → {old_dst.label}\n\n"
                    f"是否改为：\n  {src.label} → {dst.label}？",
                    parent=self):
                return
            self.pending[index] = (src, dst)
            self._refresh_pending()
            self.status.set_message(f"已更新待修改项（共 {len(self.pending)} 项）")
            return
        self.pending.append((src, dst))
        self._refresh_pending()
        self.status.set_message(f"已加入待修改（共 {len(self.pending)} 项）")

    def _remove_pending(self) -> None:
        selected = sorted((int(iid) for iid in self.pending_tree.selection()),
                          reverse=True)
        if not selected:
            messagebox.showinfo("提示", "请先在清单中选择要删除的项。",
                                parent=self)
            return
        for index in selected:
            if 0 <= index < len(self.pending):
                self.pending.pop(index)
        self._refresh_pending()
        if not self.pending:
            self._collapse_pending()

    def _clear_pending(self) -> None:
        if not self.pending:
            return
        if messagebox.askyesno("清空清单", "确定清空待修改清单吗？\n"
                                          "这不会修改任何文件。", parent=self):
            self.pending.clear()
            self._refresh_pending()
            self._collapse_pending()

    def _locate_pending(self) -> None:
        """双击清单项时，把这一对重新选到左右两侧。"""
        selected = self.pending_tree.selection()
        if not selected:
            return
        index = int(selected[0])
        if not (0 <= index < len(self.pending)):
            return
        src, dst = self.pending[index]
        self._reset_filters()
        self.left.select_item(src)
        self.right.select_item(dst)
        self.status.set_message(f"已定位：{src.label} → {dst.label}")

    def _selected_pair(self) -> tuple[ArtItem, ArtItem] | None:
        """检查左右选择是否构成一组有效修改。"""
        if not self.catalog:
            messagebox.showinfo("提示", "请先加载数据。", parent=self)
            return None
        src = self.left.current
        dst = self.right.current
        if not src or not dst:
            messagebox.showinfo("提示", "请在左右两侧各选择一个装备。",
                                parent=self)
            return None
        if src is dst:
            messagebox.showinfo("提示", "当前装备与目标装备相同。", parent=self)
            return None
        error = swapper.validate_pair(src, dst, self._gender_key())
        if error:
            messagebox.showwarning("不能替换", error, parent=self)
            return None
        return src, dst

    def _part_notes(self, pairs: list[tuple[ArtItem, ArtItem]],
                    gender: str, scope: str = "all") -> list[str]:
        """风物志服装部件数不一致时，提前说明哪些部件会保持原样。"""
        def allowed(kind: str) -> bool:
            kind = kind.lower()
            if scope == "head":
                return kind == "hat"
            if scope == "body":
                return kind in ("cloth", "pants", "shoes")
            return True

        notes: list[str] = []
        for src, dst in pairs:
            if src.subcategory != "风物志·服装" or dst.subcategory != "风物志·服装":
                continue
            src_kinds = {p.kind.lower() for p in src.parts
                         if allowed(p.kind)
                         and (p.male if gender == "male" else p.female)}
            dst_kinds = {p.kind.lower() for p in dst.parts
                         if allowed(p.kind)
                         and (p.male if gender == "male" else p.female)}
            missing = src_kinds - dst_kinds
            extra = dst_kinds - src_kinds
            if missing:
                labels = "、".join(_part_label(k) for k in sorted(missing))
                notes.append(f"{src.label} → {dst.label}：目标没有{labels}，"
                             "这些部件保持当前外观。")
            if extra:
                labels = "、".join(_part_label(k) for k in sorted(extra))
                notes.append(f"{src.label} → {dst.label}：目标多出{labels}，"
                             "当前没有对应部件，不会新增。")
        return notes

    # ------------------------------------------------------------- 记录
    def _sync_history_button(self, count: int | None = None) -> None:
        if count is None:
            res = self.res_var.get().strip()
            count = len(self.history.current_records(res)) if res else 0
        if self._history_expanded:
            text = "收起记录 ▴"
        elif count:
            text = f"替换记录 ({count}) ▾"
        else:
            text = "替换记录 ▾"
        self.history_button.configure(text=text)

    def _refresh_history(self) -> None:
        """从配置读取记录，刷新摘要、列表标记与底部抽屉。"""
        res = self.res_var.get().strip()
        records = self.history.current_records(res) if res else []

        self._sync_history_button(len(records))
        self._sync_badges(records)
        if self._history_expanded:
            self._refresh_history_drawer(records)

    def _refresh_history_drawer(
            self, records: list[SwapRecord] | None = None) -> None:
        if records is None:
            res = self.res_var.get().strip()
            records = self.history.current_records(res) if res else []
        previous = self.history_tree.selection()
        self.history_tree.delete(*self.history_tree.get_children())
        self.history_ids.clear()
        for rec in reversed(records):
            iid = self.history_tree.insert("", "end", values=(
                rec.source_label or rec.source_key,
                rec.target_label or rec.target_key,
                rec.source_type or "-",
                rec.replaced,
                rec.batch_label,
                rec.time,
            ))
            self.history_ids[iid] = rec
        self.history_count_label.configure(text=f"{len(records)} 项")
        self.history_summary_label.configure(
            text=self._history_summary(records))

        # 尽量保留当前选择；首次打开时默认选中最近一条
        children = self.history_tree.get_children()
        target = next((iid for iid in previous if iid in self.history_ids), None)
        if target is None and children:
            target = children[0]
        if target is not None:
            self.history_tree.selection_set(target)
            self.history_tree.focus(target)

    @staticmethod
    def _history_summary(records: list[SwapRecord]) -> str:
        """把换装记录汇总成一行文字（主界面与抽屉共用）。"""
        if not records:
            return "尚未替换任何装备"
        counts: dict[str, int] = {}
        for rec in records:
            if rec.category:
                counts[rec.category] = counts.get(rec.category, 0) + 1
        text = f"共 {len(records)} 件"
        if counts:
            text += "（" + " / ".join(f"{k} {v} 件" for k, v in counts.items()) + "）"
        recent = list(reversed(records))[:4]
        shown = "、".join(f"{rec.source_label} → {rec.target_label}"
                         for rec in recent)
        if len(records) > 4:
            shown += " 等"
        return f"{text}：{shown}"

    def _sync_badges(self, records: list[SwapRecord]) -> None:
        res = self.res_var.get().strip()
        if self.catalog is not None and res and \
                normalize_dir(self.catalog.res_dir) == normalize_dir(res):
            mapping = {rec.source_key: rec for rec in records}
        else:
            mapping = {}
        self.left.set_badges(mapping)
        self.right.set_badges({})

    def show_history(self) -> None:
        """打开替换记录抽屉，查看 / 定位 / 清空已替换记录。"""
        self._expand_drawer(self.history_body)

    def _locate_history(self) -> None:
        sel = self.history_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选择一条记录。", parent=self)
            return
        rec = self.history_ids.get(sel[0])
        if rec is None:
            return
        self._collapse_drawer()
        self._locate_record(rec)

    def _clear_history(self) -> None:
        res = self.res_var.get().strip()
        records = self.history.current_records(res) if res else []
        if not records:
            messagebox.showinfo("提示", "当前没有换装记录。", parent=self)
            return
        if not messagebox.askyesno(
                "清空记录",
                "只清除“已替换记录”列表，不会还原 obj_char.package。\n"
                "如果想把外观改回去，请使用“改回原来”。\n\n是否继续？",
                parent=self):
            return
        self.history.clear(res)
        self._refresh_history()
        self._collapse_drawer()
        self.status.set_message("换装记录已清空")

    def _locate_record(self, rec: SwapRecord) -> None:
        if not self.catalog:
            messagebox.showinfo("提示", "请先加载数据。", parent=self)
            return
        self._reset_filters()
        src = next((it for it in self.catalog.items if it.key == rec.source_key), None)
        dst = next((it for it in self.catalog.items if it.key == rec.target_key), None)
        if src is not None:
            self.left.select_item(src)
        if dst is not None:
            self.right.select_item(dst)
        if src is None and dst is None:
            messagebox.showinfo("提示", "记录中的装备已不在当前数据里。", parent=self)

    def _restore_history_record(self) -> None:
        """把选中记录涉及的条目从原始备份恢复，其他修改保持不变。"""
        sel = self.history_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选择一条记录。", parent=self)
            return
        rec = self.history_ids.get(sel[0])
        if rec is None:
            return
        res = self.res_var.get().strip()
        if not res:
            messagebox.showinfo("提示", "请先选择游戏 res 目录。", parent=self)
            return
        res_dir = Path(res)
        names = recover.entry_names(rec)
        packages: dict[Path, list[str]] = {}
        for name in names:
            hit = find_asset_exact(res_dir, name)
            if hit is not None:
                packages.setdefault(Path(hit[0]), []).append(name)
        if not packages:
            messagebox.showerror(
                "资源包不存在",
                "记录涉及的条目在当前资源包里都找不到，无法按记录恢复。",
                parent=self)
            return
        missing = [pkg for pkg in packages
                   if not backup_util.original_path(pkg).is_file()]
        if missing:
            listed = "\n".join(f"  · {pkg.name}.orig_bak" for pkg in missing[:5])
            messagebox.showinfo(
                "没有原始备份",
                f"以下资源包缺少原始备份，无法按记录恢复：\n{listed}\n\n"
                "请使用“改回原来”选择还原点。", parent=self)
            return

        conflicts = recover.find_conflicts(
            rec, self.history.current_records(res))
        if conflicts:
            lines = []
            for other, conflict_names in conflicts[:6]:
                shown = "、".join(conflict_names[:3])
                if len(conflict_names) > 3:
                    shown += " 等"
                lines.append(f"  · {other.source_label or other.source_key}：{shown}")
            if len(conflicts) > 6:
                lines.append("  · …")
            messagebox.showwarning(
                "条目被其他记录占用",
                "以下装备的换装记录也修改了这些条目：\n"
                + "\n".join(lines) +
                "\n\n单独恢复会破坏它们的外观，已停止操作。\n"
                "请先恢复这些记录，再恢复当前项。", parent=self)
            return

        if not self._require_game_closed():
            return

        preview = "\n".join(f"  · {name}" for name in names[:8])
        if len(names) > 8:
            preview += f"\n  · …共 {len(names)} 个条目"
        sources = "、".join(pkg.name for pkg in packages)
        if not messagebox.askyesno(
                "恢复这一项",
                f"将把「{rec.source_label or rec.source_key}」恢复为原始外观：\n\n"
                f"{preview}\n\n"
                f"数据来源：{sources} 的原始备份\n"
                "实际只写回包内存在的条目；其他已替换装备保持不变。\n"
                "恢复前会自动备份当前文件，完成后会清除这件装备的换装记录。\n\n"
                "是否继续？",
                parent=self):
            return

        # 资源包页可能正打开着这些文件，先关闭 mmap
        for pkg in packages:
            self._close_archive_package(pkg)
        keep = self._backup_keep()
        self.status.start_progress(self._cancel)

        def work(progress):
            return recover.restore_record_in_res(
                res_dir, rec, progress=progress, backup_keep=keep)

        def done(result: recover.RestoreResult) -> None:
            label = rec.source_label or rec.source_key
            self.status.stop_progress(
                f"已恢复「{label}」（{len(result.restored)} 个条目）")
            self.history.remove(res, rec.source_key)
            self._refresh_history()
            self.history_info.configure(text=f"已恢复：{label}")
            extra = (f"\n已保存恢复前快照：{result.safety.name}"
                     if result.safety is not None else "")
            source_names = "、".join(p.name for p in (result.sources or [result.source]))
            skipped = (f"\n跳过（当前包与原始备份均无）：{len(result.skipped)} 个条目"
                       if result.skipped else "")
            messagebox.showinfo(
                "恢复完成",
                f"已把「{label}」恢复为原始外观。\n"
                f"来源：{source_names} 的原始备份\n"
                f"写回 {len(result.restored)} 个条目，其他修改保持不变。"
                f"{skipped}{extra}", parent=self)

        self._task = BackgroundTask(self, work, on_done=done,
                                    on_error=self._error,
                                    on_progress=self.status.update_progress).start()

    # ------------------------------------------------------------- 数据
    def choose_res(self) -> None:
        initial = self.res_var.get() or (self.config.get("last_folder") or None)
        path = filedialog.askdirectory(title="选择游戏 res 目录", initialdir=initial)
        if path:
            self.res_var.set(path)
            self.config.set("res_dir", path)
            self.pending.clear()
            self._refresh_pending()
            self._collapse_drawer()
            self._refresh_history()

    def load_data(self) -> None:
        res = self.res_var.get().strip()
        if not res:
            self.choose_res()
            res = self.res_var.get().strip()
        if not res:
            return
        res_dir = Path(res)
        if not res_dir.is_dir():
            messagebox.showerror("目录不存在", f"找不到目录：\n{res_dir}", parent=self)
            return
        errors, warnings = swapper.validate_res_dir(res_dir)
        if errors:
            messagebox.showerror(
                "资源目录不完整",
                "无法加载真实客户端数据：\n\n" + "\n".join(f"  · {e}" for e in errors),
                parent=self)
            return
        if warnings:
            messagebox.showwarning(
                "资源目录提示",
                "\n".join(f"  · {w}" for w in warnings), parent=self)
        self.status.start_progress(self._cancel)
        self.action_info.configure(text="正在读取装备数据…")

        def work(progress):
            return swapper.load_catalog(res_dir, progress=progress)

        def done(cat: Catalog):
            self.status.stop_progress("装备数据已加载")
            self.catalog = cat
            # 旧目录的 ArtItem 可能已经失效，重新加载后清空清单
            self.pending.clear()
            self._refresh_pending()
            self._collapse_drawer()
            self.left.set_catalog(cat)
            self.right.set_catalog(cat)
            self._refresh_filter_options()
            self._apply_filters()
            self._refresh_history()
            self.action_info.configure(text=f"已加载 {len(cat.items)} 条装备数据")
            if cat.warnings:
                messagebox.showwarning("加载提示",
                                       "\n".join(cat.warnings[:8]), parent=self)

        self._task = BackgroundTask(self, work, on_done=done, on_error=self._error,
                                    on_progress=self.status.update_progress).start()

    # ------------------------------------------------------------- 操作
    def _require_game_closed(self, parent=None) -> bool:
        """写文件前确认游戏已退出，避免文件占用或客户端读到半成品资源。"""
        res = self.res_var.get().strip()
        root = Path(res).parent if res else None
        running = gameproc.find_game_processes(root)
        if not running:
            return True
        listed = "\n".join(f"  · {item}" for item in running[:6])
        if len(running) > 6:
            listed += f"\n  · …另有 {len(running) - 6} 个进程"
        messagebox.showwarning(
            "游戏正在运行",
            "检测到游戏相关进程仍在运行：\n"
            f"{listed}\n\n"
            "请先完全退出游戏（包括启动器）后再操作。\n"
            "游戏运行时替换文件可能被占用，也可能导致客户端资源异常或闪退。",
            parent=parent or self)
        return False

    def apply(self) -> None:
        if not self.catalog:
            messagebox.showinfo("提示", "请先加载数据。", parent=self)
            return
        if not self._require_game_closed():
            return
        pairs = list(self.pending)
        if not pairs:
            pair = self._selected_pair()
            if pair is None:
                return
            pairs = [pair]

        errors = []
        for src, dst in pairs:
            error = swapper.validate_pair(src, dst, self._gender_key())
            if error:
                errors.append(f"  · {src.label} → {dst.label}：{error}")
        if errors:
            messagebox.showerror(
                "存在不能替换的项",
                "请先移除或修正以下项：\n" + "\n".join(errors[:8]),
                parent=self)
            return

        catalog = self.catalog
        part_scope = self._part_scope()
        batch = swapper.plan_batch(catalog, pairs, gender=self._gender_key(),
                                   part_scope=part_scope)
        if batch.conflicts:
            messagebox.showerror("无法同时修改", "\n\n".join(batch.conflicts),
                                 parent=self)
            return
        if not batch.plans:
            messagebox.showinfo("提示", "没有可执行的修改。", parent=self)
            return

        lines = "\n".join(
            f"  {p.original.label} → {p.target.label}"
            for p in batch.plans[:12]
            if p.original is not None and p.target is not None)
        if len(batch.plans) > 12:
            lines += f"\n  … 共 {len(batch.plans)} 项"
        package_names = "、".join(p.name for p in batch.packages) or OBJ_PACKAGE
        if len(batch.plans) > 1:
            detail = (f"将一次性写入 {package_names}，"
                      f"整批每个包只生成 1 份备份（共 {len(batch.plans)} 项）。")
        else:
            detail = f"这会修改 {package_names}（自动备份）。"
        has_card_cloth = any(
            src.subcategory == "风物志·服装" and dst.subcategory == "风物志·服装"
            for src, dst in pairs)
        if has_card_cloth and part_scope == "head":
            detail += "\n本次只替换风物志头部，衣服/裤子/鞋子保持当前外观。"
        elif has_card_cloth and part_scope == "body":
            detail += "\n本次只替换风物志衣服（衣/裤/鞋），头部保持当前外观。"
        notes = self._part_notes(pairs, self._gender_key(), part_scope)
        if notes:
            detail += "\n\n部件差异：\n" + "\n".join(f"  · {n}" for n in notes[:4])
            if len(notes) > 4:
                detail += "\n  · …"
        if not messagebox.askyesno(
                "确认修改",
                f"即将应用以下 {len(batch.plans)} 项修改：\n{lines}\n\n"
                f"{detail}\n\n是否继续？",
                parent=self):
            return

        backup_holder: dict[str, list[str]] = {"names": []}
        keep = self._backup_keep()
        self.status.start_progress(self._cancel)

        def work(progress):
            return swapper.apply_batch(
                catalog, batch, progress=progress, backup=True,
                backup_keep=keep,
                on_backup=lambda p: backup_holder["names"].append(p.name))

        def done(result):
            applied, log = result
            total = sum(n for _plan, n in applied)
            self.status.stop_progress(
                f"替换完成（{len(applied)} 项 / {total} 个资源）")
            if applied:
                entries = [(plan.original, plan.target, n, plan.replacements)
                           for plan, n in applied
                           if plan.original is not None and plan.target is not None]
                self.history.add_batch(catalog.res_dir, entries,
                                       backup=";".join(backup_holder["names"]))
                done_keys = {(plan.original.key, plan.target.key)
                             for plan, _n in applied
                             if plan.original is not None and plan.target is not None}
                self.pending = [(src, dst) for src, dst in self.pending
                                if (src.key, dst.key) not in done_keys]
                self._refresh_pending()
                if not self.pending:
                    self._collapse_pending()
                self._refresh_history()
                self.action_info.configure(
                    text=f"完成 {len(applied)} 项，共 {total} 个资源（一次备份）")
            else:
                self.action_info.configure(text="没有可替换的资源")
            messagebox.showinfo("替换完成",
                                "\n".join(log[:24]) or "没有可替换的资源。",
                                parent=self)

        self._task = BackgroundTask(self, work, on_done=done, on_error=self._error,
                                    on_progress=self.status.update_progress).start()

    # ------------------------------------------------------------- 还原
    def restore(self) -> None:
        """打开还原备份窗口：可选原始备份或任意时间点快照。"""
        res = self.res_var.get().strip()
        if not res:
            messagebox.showinfo("提示", "请先选择游戏 res 目录。", parent=self)
            return
        package = Path(res) / OBJ_PACKAGE
        if not backup_util.list_points(package):
            messagebox.showinfo(
                "没有备份",
                "未找到 obj_char.package 的备份。\n"
                "第一次执行“应用修改”时会自动创建原始备份和时间戳快照。",
                parent=self)
            return
        if not self._require_game_closed():
            return
        self._open_restore_window(package)

    def _backup_keep(self) -> int:
        try:
            keep = int(self.config.get("swap_backup_keep", backup_util.DEFAULT_KEEP))
        except (TypeError, ValueError):
            keep = backup_util.DEFAULT_KEEP
        return max(1, keep)

    def _open_restore_window(self, package: Path) -> None:
        c = self.theme.colors
        px = self.theme.px
        win = tk.Toplevel(self)
        win.title("还原 obj_char.package")
        win.configure(bg=c["bg"])
        win.transient(self.winfo_toplevel())
        win.minsize(px(820), px(420))
        self.update_idletasks()
        root = self.winfo_toplevel()
        width, height = px(940), px(500)
        x = root.winfo_rootx() + max(0, (root.winfo_width() - width) // 2)
        y = root.winfo_rooty() + max(0, (root.winfo_height() - height) // 2)
        win.geometry(f"{width}x{height}+{x}+{y}")

        card = tk.Frame(win, bg=c["surface"], highlightthickness=1,
                        highlightbackground=c["border"])
        card.pack(fill="both", expand=True, padx=px(14), pady=px(14))
        pad = tk.Frame(card, bg=c["surface"])
        pad.pack(fill="both", expand=True, padx=px(12), pady=px(12))

        tk.Label(pad, text="选择要还原的备份：", bg=c["surface"], fg=c["ink"],
                 font=self.theme.font_bold, anchor="w").pack(fill="x")
        info = tk.Label(pad, text="", bg=c["surface"], fg=c["muted"],
                        font=self.theme.font_small, anchor="w")
        info.pack(fill="x", pady=(px(4), px(8)))

        body = tk.Frame(pad, bg=c["surface"])
        body.pack(fill="both", expand=True)
        columns = ("kind", "time", "size", "summary", "file")
        tree = ttk.Treeview(body, columns=columns, show="headings", selectmode="browse")
        for col, text, width_, anchor in (
            ("kind", "类型", 80, "w"),
            ("time", "时间", 140, "w"),
            ("size", "大小", 80, "e"),
            ("summary", "这一份备份对应的修改", 300, "w"),
            ("file", "备份文件", 280, "w"),
        ):
            # 只有“时间”列显示固定 19 字符的时间串，其余列按表头算宽度即可
            sample = "2012-07-31 06:56:35" if col == "time" else ""
            tree.heading(col, text=text)
            tree.column(col, width=fit_column_width(self.theme, width_, text, sample),
                        anchor=anchor, stretch=(col == "summary"))
        tree.tag_configure("original", foreground=c["accent"])
        sb = ttk.Scrollbar(body, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)

        ids: dict[str, backup_util.BackupPoint] = {}
        history_by_backup: dict[str, list[SwapRecord]] = {}
        for rec in self.history.records(package.parent):
            if rec.backup:
                history_by_backup.setdefault(rec.backup, []).append(rec)

        def refresh() -> None:
            tree.delete(*tree.get_children())
            ids.clear()
            all_points = backup_util.list_points(package)
            orig = next((p for p in all_points if p.kind == "original"), None)
            for point in all_points:
                if point.kind == "original":
                    summary = "最初状态（第一次修改前）"
                else:
                    recs = history_by_backup.get(point.path.name, [])
                    if recs:
                        summary = "、".join(
                            f"{r.source_label}→{r.target_label}" for r in recs[:2])
                        if len(recs) > 2:
                            summary += f" 等 {len(recs)} 件"
                    else:
                        summary = "（无对应换装记录）"
                iid = tree.insert("", "end", values=(
                    point.label,
                    point.time_text,
                    human_size(point.size),
                    summary,
                    point.path.name,
                ))
                ids[iid] = point
                if point.kind == "original":
                    tree.item(iid, tags=("original",))
            snapshots = sum(1 for p in all_points if p.kind == "snapshot")
            orig_text = f"原始备份：{orig.time_text}" if orig else "原始备份：尚未创建"
            current = "当前包：存在" if package.is_file() else "当前包：不存在"
            info.configure(text=f"{current}　·　{orig_text}　·　自动快照 {snapshots} 份")

            newest = next((iid for iid, p in ids.items() if p.kind == "snapshot"), None)
            if newest is None and ids:
                newest = next(iter(ids))
            if newest is not None:
                tree.selection_set(newest)
                tree.focus(newest)

        refresh()

        def do_restore() -> None:
            sel = tree.selection()
            if not sel:
                messagebox.showinfo("提示", "请先选择要还原的备份。", parent=win)
                return
            point = ids.get(sel[0])
            if point is None:
                return
            if not point.path.is_file():
                messagebox.showerror("备份不存在", f"文件已不存在：\n{point.path}", parent=win)
                refresh()
                return
            try:
                if point.path.stat().st_size <= 0:
                    messagebox.showerror("备份无效", "该备份文件为空，可能已损坏，已停止还原。",
                                         parent=win)
                    return
            except OSError as exc:
                messagebox.showerror("读取失败", str(exc), parent=win)
                return
            if not self._require_game_closed(parent=win):
                return
            extra = ("\n\n注意：将回到第一次使用本工具修改之前的状态。"
                     if point.kind == "original" else "")
            if not messagebox.askyesno(
                    "确认还原",
                    f"将使用：\n  {point.label}　{point.time_text}\n  {point.path.name}\n\n"
                    f"覆盖当前的 obj_char.package。\n"
                    f"还原前会自动把当前文件备份为一份新快照。{extra}\n\n是否继续？",
                    parent=win):
                return
            try:
                safety, known = self._restore_point(package, point)
            except OSError as exc:
                messagebox.showerror("还原失败", str(exc), parent=win)
                return
            win.destroy()
            extra_line = f"\n已保存还原前状态：{safety.name}" if safety is not None else ""
            note = "" if known else "\n该备份没有对应的换装记录，替换记录已清空。"
            messagebox.showinfo(
                "完成",
                f"已还原 obj_char.package。\n来源：{point.path.name}{extra_line}\n\n"
                f"“已替换记录”已同步更新。{note}",
                parent=self)

        def apply_keep() -> None:
            try:
                keep = max(1, min(20, int(keep_var.get())))
            except (tk.TclError, ValueError):
                messagebox.showerror("数值无效", "请输入 1～20 之间的整数。", parent=win)
                return
            keep_var.set(keep)
            self.config.set("swap_backup_keep", keep)
            self.config.save()
            removed = backup_util.prune_snapshots(package, keep)
            if removed:
                messagebox.showinfo("已清理", f"已删除 {len(removed)} 份较早的快照。",
                                    parent=win)
            refresh()

        def open_folder() -> None:
            try:
                os.startfile(str(package.parent))  # type: ignore[attr-defined]
            except (OSError, AttributeError) as exc:
                messagebox.showerror("打开失败", str(exc), parent=win)

        footer = tk.Frame(pad, bg=c["surface"])
        footer.pack(fill="x", pady=(px(10), 0))
        tk.Label(footer, text="自动快照保留最近", bg=c["surface"], fg=c["muted"],
                 font=self.theme.font_small).pack(side="left")
        keep_var = tk.IntVar(value=self._backup_keep())
        ttk.Spinbox(footer, from_=1, to=20, width=4,
                    textvariable=keep_var).pack(side="left", padx=px(4))
        tk.Label(footer, text="份", bg=c["surface"], fg=c["muted"],
                 font=self.theme.font_small).pack(side="left")
        RoundButton(footer, self.theme, "应用", variant="ghost",
                    command=apply_keep).pack(side="left", padx=(px(2), 0))
        RoundButton(footer, self.theme, "打开备份目录", variant="ghost",
                    command=open_folder).pack(side="left", padx=(px(12), 0))
        RoundButton(footer, self.theme, "还原选中", variant="primary",
                    command=do_restore).pack(side="right", padx=(0, px(8)))
        RoundButton(footer, self.theme, "关闭",
                    command=win.destroy).pack(side="right")

        tk.Label(pad, text="提示：所有备份都是完整文件；还原前会再备份当前状态，"
                           "因此还原操作本身也可以撤销。",
                 bg=c["surface"], fg=c["muted"], font=self.theme.font_small,
                 anchor="w").pack(fill="x", pady=(px(8), 0))
        tree.bind("<Double-1>", lambda _e: do_restore())
        win.focus_set()

    def _close_archive_package(self, package: Path) -> None:
        """资源包页若正打开着该文件，先关闭 mmap，避免覆盖失败。"""
        arch = getattr(self.app, "archive", None)
        if arch is None or getattr(arch, "pkg", None) is None:
            return
        try:
            if arch.pkg.path.resolve() == package.resolve():
                arch.close_package()
        except OSError:
            pass

    def _restore_point(self, package: Path,
                       point: backup_util.BackupPoint) -> tuple[Path | None, bool]:
        """把指定备份复制回 obj_char.package，并同步换装记录。

        返回 (还原前保存的快照, 记录是否与备份匹配)。
        """
        self._close_archive_package(package)

        # 先保存当前状态，保证“还原”本身也能撤销
        safety = backup_util.create_snapshot(package)
        shutil.copy2(point.path, package)

        res_dir = package.parent
        known = True
        if point.kind == "original":
            self.history.clear(res_dir)
        else:
            known = self.history.remove_by_backup(res_dir, point.path.name)
            if not known:
                # 不是本工具记录的备份，无法判断当前状态，清空以免显示错误
                self.history.clear(res_dir)

        backup_util.prune_snapshots(package, self._backup_keep(), protect=safety)
        self._refresh_history()
        return safety, known

    def run_game(self) -> None:
        res = self.res_var.get().strip()
        if not res:
            messagebox.showinfo("提示", "请先选择游戏 res 目录。", parent=self)
            return
        base = Path(res)
        candidates = [
            base.parent / "fxlaunch.exe",
            base.parent / "fxgame.exe",
            base / "fxlaunch.exe",
        ]
        for cand in candidates:
            if cand.is_file():
                if not messagebox.askyesno(
                    "运行游戏",
                    f"即将启动：\n{cand}\n\n是否继续？",
                    parent=self,
                ):
                    return
                try:
                    os.startfile(str(cand))  # type: ignore[attr-defined]
                    return
                except OSError as exc:
                    messagebox.showerror("启动失败", str(exc), parent=self)
                    return
        messagebox.showinfo("未找到启动器",
                            "在 res 目录的上级目录中未找到 fxlaunch.exe。", parent=self)

    def _cancel(self) -> None:
        if getattr(self, "_task", None):
            self._task.cancel()

    def _error(self, exc: Exception, tb: str) -> None:
        self.status.stop_progress("操作失败")
        messagebox.showerror("出错了", str(exc), parent=self)
