"""换装（基础版）页面。

还原旧版“换装伴侣”的流程：加载 res 数据 -> 选择当前装备与目标装备 ->
修改模型所在资源包（obj_char_b / obj_char_g / obj_weapon 等）中的对应条目，
并记录哪些装备已被替换。
"""

from __future__ import annotations

import os
import tkinter as tk
from collections import OrderedDict
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from ..core import appearance
from ..core import backup as backup_util
from ..core import backupmeta, gameproc, overlay, recover, swapper
from ..core.catalog import (
    ACCESSORY_PARTS,
    CATEGORY_ACCESSORY,
    CATEGORY_CLOTHING,
    CATEGORY_MOUNT,
    CATEGORY_WEAPON,
    IDENTITY_GROUPS,
    MOUNT_SUBCATEGORIES,
    SUB_CARD_ACCESSORY,
    SUB_CARD_CLOTHING,
    SUB_IDENTITY,
    WEAPON_TYPES,
)
from ..core.history import SwapHistory, SwapRecord, normalize_dir
from ..core.pck import human_size
from ..core.respaths import clear_asset_index, find_asset_exact
from ..core.swapper import OBJ_PACKAGE, ArtItem, Catalog
from ..core.worker import BackgroundTask
from .theme import Theme
from .widgets import (
    AdaptiveColumns,
    AsyncPreview,
    Card,
    LoadingOverlay,
    RoundButton,
    StatusBar,
    TableColumn,
    ToolTip,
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


# 带有“外观武技书”的风物志武器 / 饰品在列表名称前加这个标记，
# 与特效标记“✦”区分开，方便一眼筛出可整套替换的条目。
_APPEARANCE_MARK = "❖ "


# 特效移植方式：显示文案与 core 常量分开，配置里只存稳定值。
_EFFECT_MODE_LABELS = {
    swapper.EFFECT_MODE_CARD: "跟随卡牌动作",
    swapper.EFFECT_MODE_PERSISTENT: "常驻饰品",
    swapper.EFFECT_MODE_STYLE: "整套外观武技",
}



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
        self.filter_state = (None, None, None, None, None)  # 大类/子类/身份归属/细分/外观武技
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
        for label in ("名称", "图标", "模型", "美术编号", "特效", "外观武技", "类型", "状态"):
            row = tk.Frame(right, bg=theme.colors["surface"])
            row.pack(fill="x", pady=px(1))
            # width 按字符宽度计（约等于数字宽度），中文一个字约占 1.7 个宽度单位；
            # 这里最长的标签“美术编号”“外观武技”有 4 个字，width=5 会把首字裁掉，
            # 所以留到 7。右对齐保证各行的值仍从同一列开始。
            tk.Label(row, text=label, width=7, anchor="e", bg=theme.colors["surface"],
                     fg=theme.colors["muted"], font=theme.font_small).pack(side="left")
            val = tk.Label(row, text="-", anchor="w", bg=theme.colors["surface"],
                           fg=theme.colors["ink_soft"], font=theme.font_small)
            val.pack(side="left", fill="x", expand=True, padx=(px(6), 0))
            self.detail[label] = val
            ToolTip(val, lambda l=label: self._detail_tooltip(l))

    # ------------------------------------------------------------- 数据
    def set_filter(self, category: str | None = None,
                   subcategory: str | None = None,
                   identity_group: str | None = None,
                   detail_type: str | None = None,
                   has_appearance: bool | None = None) -> None:
        """更新类型筛选（不改变搜索词与性别）。"""
        state = (category, subcategory, identity_group, detail_type,
                 has_appearance)
        if state == self.filter_state:
            return
        self.filter_state = state
        # 刷新列表时由 _refresh_list 统一恢复 / 清空当前选中项。
        self._refresh_list()

    def set_gender(self, gender: str | None) -> None:
        """切换男女模型视图；只影响列表筛选，不改动已加载的目录。"""
        if self.gender == gender:
            return
        self.gender = gender
        # 当前装备如果仍然符合新条件，继续保留选中；否则由 _refresh_list 清空。
        self._refresh_list()

    def set_catalog(self, catalog: Catalog) -> None:
        self.catalog = catalog
        self.current = None
        self._thumb_cache.clear()
        self._thumb_key = None
        self._refresh_list()
        self._detail_full.clear()
        for key in ("名称", "图标", "模型", "美术编号", "特效", "外观武技", "类型", "状态"):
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
        current = self.current
        self.listbox.delete(0, "end")
        self.items = []
        if not self.catalog:
            if current is not None:
                self._clear_current()
            return
        labels: list[str] = []
        replaced_rows: list[int] = []
        category, subcategory, identity_group, detail_type, has_appearance = \
            self.filter_state
        for it in self.catalog.filter(self.search_var.get(), limit=PICKER_LIMIT,
                                      gender=self.gender,
                                      category=category,
                                      subcategory=subcategory,
                                      identity_group=identity_group,
                                      detail_type=detail_type,
                                      has_appearance=has_appearance):
            self.items.append(it)
            # 身份装按门派/势力分组后，在行首显示二级分组，长名称也一眼能看出
            # 属于哪个门派；行尾只保留一级分类，避免重复。
            prefix = ""
            type_label = it.type_label
            if it.subcategory == SUB_IDENTITY and it.identity_subgroup:
                prefix = f"{it.identity_subgroup} · "
                type_label = f"身份装·{it.identity_group or '其他'}"
            tag = f"  [{type_label}]" if type_label else ""
            if not it.has_model:
                tag += "  [面部特效]" if it.face_effect_id else "  [模型缺失]"
            replaced = self.badges.get(it.key)
            effect = "✦ " if it.effect_label else ""
            appearance = (
                _APPEARANCE_MARK
                if it.appearance_style
                and it.category in (CATEGORY_WEAPON, CATEGORY_ACCESSORY)
                else "")
            labels.append(
                f"{'✓ ' if replaced else ''}{effect}{appearance}{prefix}{it.label}{tag}")
            if replaced:
                replaced_rows.append(len(labels) - 1)
        if labels:
            # 一次性插入比逐条 insert 少几百次 Tcl 调用，搜索输入明显更跟手。
            self.listbox.insert("end", *labels)
        for index in replaced_rows:
            self.listbox.itemconfig(index,
                                    foreground=self.theme.colors["accent"])
        # 搜索词 / 类型筛选变化后，原来选中的装备如果还在结果里就恢复选中，
        # 保持右侧预览不变；已经不在结果里则取消选中并清空预览信息。
        self._restore_current(current)

    def _restore_current(self, previous: ArtItem | None) -> None:
        if previous is None:
            return
        index = None
        match = None
        for i, it in enumerate(self.items):
            if it is previous or it.key == previous.key:
                index, match = i, it
                break
        if index is None or match is None:
            self._clear_current()
            return
        if match is not previous:
            # 目录重新加载后对象可能变化，按 key 命中时同步刷新右侧详情。
            self.current = match
            self._set_detail(match)
            self._show_thumb(match)
        self.listbox.selection_clear(0, "end")
        self.listbox.selection_set(index)
        self.listbox.see(index)

    def _clear_current(self) -> None:
        """取消当前选择，并清空右侧预览缩略图与详情。"""
        self.current = None
        self._thumb_key = None
        self._photo = None
        self.thumb.delete("all")
        self.listbox.selection_clear(0, "end")
        for key in ("名称", "图标", "模型", "美术编号", "特效", "外观武技", "类型", "状态"):
            self._set_detail_value(key, "-")
        self.detail["状态"].configure(fg=self.theme.colors["muted"])

    def _set_detail_value(self, key: str, text: str, limit: int = 22) -> None:
        full = text or "-"
        self._detail_full[key] = full
        self.detail[key].configure(text=_short(full, limit))

    def _detail_tooltip(self, key: str) -> str:
        """详情行的悬浮说明；“美术编号”要解释清楚它不是贴图路径。"""
        if key == "美术编号":
            return ("装备 / 卡牌的美术编号（ArtPack / ConfigID），不是 .dds 贴图路径。\n"
                    "坐骑和风物志服装的模型字段直接指向目录，贴图在模型目录内按 "
                    "_d / _n / _s 角色匹配，因此这里可能为空。")
        if key == "外观武技":
            return ("该资源关联的外观武技书风格；只在“整套外观武技”特效模式下生效。\n"
                    "列表名称前的 ❖ 表示该风物志武器 / 饰品带外观武技书。\n"
                    "替换范围是整套技能特效，仅本机客户端可见。")
        return self._detail_full.get(key, "")

    def _set_detail(self, it: ArtItem) -> None:
        self.current = it
        self._set_detail_value("名称", it.label)
        self._set_detail_value("图标", it.icon)
        model_text = it.model
        if not model_text and it.missing_models:
            # 直接显示数据里引用、但资源包中找不到的模型名，用户能判断是
            # 客户端资源缺失，而不是工具没有识别到条目。
            model_text = "缺失：" + "、".join(dict.fromkeys(it.missing_models))
        self._set_detail_value("模型", model_text)
        self._set_detail_value("美术编号", it.art_pack)
        self._set_detail_value("特效", it.effect_label)
        self._set_detail_value("外观武技", it.appearance_label)
        self._set_detail_value("类型", it.type_label)
        record = self.badges.get(it.key)
        if record:
            self._set_detail_value("状态", f"已替换 → {record.target_label}", 26)
            self.detail["状态"].configure(fg=self.theme.colors["accent"])
        elif not it.has_model:
            # 风物志面具没有模型，靠 FaceBuffEffectID 挂在头部；它不是资源缺失。
            if it.face_effect_id:
                self._set_detail_value("状态", "面部特效（不支持模型替换）", 26)
                self.detail["状态"].configure(fg=self.theme.colors["muted"])
            else:
                self._set_detail_value("状态", "模型缺失（无法替换）", 26)
                self.detail["状态"].configure(fg=self.theme.colors["danger"])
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
        self.loading = LoadingOverlay(self.winfo_toplevel(), theme)
        self.catalog: Catalog | None = None
        self.history = SwapHistory(config)
        self.gender_var = tk.StringVar(
            value="男" if config.get("swap_gender") == "male" else "女")
        self.type_var = tk.StringVar(value=CATEGORY_CLOTHING)
        self.class_var = tk.StringVar(value="全部")
        self.sub_var = tk.StringVar(value="全部")
        self.appearance_var = tk.StringVar(value="全部")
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
        # 待修改清单里的“性别”跟随当前选择，避免显示与实际写入不一致。
        self._refresh_pending()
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
            classes = ("全部",) + MOUNT_SUBCATEGORIES
            if self.catalog and any(
                    it.category == CATEGORY_MOUNT
                    and it.subcategory not in MOUNT_SUBCATEGORIES
                    for it in self.catalog.items):
                classes += ("其他坐骑",)
        elif type_ == CATEGORY_ACCESSORY:
            classes = (SUB_CARD_ACCESSORY,)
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
        elif type_ == CATEGORY_ACCESSORY:
            subs = ("全部",) + ACCESSORY_PARTS
        else:
            subs = ("全部",)
        self.sub_box.configure(values=subs)
        if self.sub_var.get() not in subs:
            self.sub_var.set(subs[0])
        self._update_part_visibility()
        self._update_gender_visibility()
        self._update_appearance_visibility()

    def _update_part_visibility(self) -> None:
        """部件选择只对风物志服装显示；身份装/武器/坐骑没有这个选择。"""
        visible = (self.type_var.get() == CATEGORY_CLOTHING
                   and self.class_var.get() == "风物志服装")
        if visible:
            if not self.part_frame.winfo_manager():
                self.part_frame.pack(side="left", before=self.filter_info)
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

    def _style_options(
            self, src: ArtItem, dst: ArtItem
    ) -> list[tuple[appearance.AppearanceStyle, str]]:
        """返回当前换装可用的全部外观风格与摘要。

        同一张卡可能解锁多套外观（例如盘龙腾焰弓同时有龙焰 / 墨渊），
        不能只取第一套；先列当前物品，再列目标物品，按发现顺序去重。
        """
        res = self.catalog.res_dir if self.catalog else None
        style_ids: list[str] = []
        for key in (src.key, dst.key):
            for style_id in appearance.style_options_for_item_key(key, res):
                if style_id and style_id not in style_ids:
                    style_ids.append(style_id)
        result: list[tuple[appearance.AppearanceStyle, str]] = []
        for style_id in style_ids:
            style = appearance.get_style(style_id, res)
            if style is None or (not style.effects and not style.action_count):
                continue
            summary = (f"{style.matched}/{style.total} 技能，"
                       f"{style.action_count or style.effect_count} 个动作")
            result.append((style, summary))
        return result

    def _style_option(
            self, src: ArtItem, dst: ArtItem
    ) -> tuple[appearance.AppearanceStyle | None, str]:
        """返回第一套外观风格与摘要；保留给旧调用点。"""
        options = self._style_options(src, dst)
        return options[0] if options else (None, "")

    def _style_summary(self, src: ArtItem, dst: ArtItem) -> str:
        """第三列摘要：多套外观时逐套列出名称与匹配数。"""
        options = self._style_options(src, dst)
        if not options:
            return ""
        if len(options) == 1:
            return options[0][1]
        return "；".join(f"{style.label}：{summary}"
                        for style, summary in options)

    def _effect_options(self, src: ArtItem, dst: ArtItem) -> dict[str, str]:
        """按当前资源返回可用的特效处理方式（显示文案 -> 模式）。"""
        options = {
            swapper.EFFECT_MODE_CARD:
                _EFFECT_MODE_LABELS[swapper.EFFECT_MODE_CARD],
        }
        # 只有模型目录里确实带 EffectModel 的资源才值得提供“常驻饰品”。
        if src.model_effect or dst.model_effect:
            options[swapper.EFFECT_MODE_PERSISTENT] = \
                _EFFECT_MODE_LABELS[swapper.EFFECT_MODE_PERSISTENT]
        style_options = self._style_options(src, dst)
        for style, _summary in style_options:
            label = f"整套外观武技：{style.label}"
            if style.matched < style.total:
                label += "（部分匹配）"
            if not style.verified:
                label += "（待验证）"
            options[swapper.style_mode(style.style_id)] = label
        return options

    def _default_effect_mode(self, src: ArtItem, dst: ArtItem,
                             options: dict[str, str],
                             preferred: str = "") -> str:
        if preferred:
            if preferred in options:
                return preferred
            # 旧记录只存了 "style"，映射到当前第一套外观。
            if preferred == swapper.EFFECT_MODE_STYLE:
                first_style = next(
                    (mode for mode in options
                     if swapper.is_style_mode(mode)), "")
                if first_style:
                    return first_style
        first_style = next(
            (mode for mode in options if swapper.is_style_mode(mode)), "")
        if src.key == dst.key and first_style:
            return first_style
        return swapper.EFFECT_MODE_CARD

    def _choose_effect_modes(self, pairs, preferred=None) -> list[str] | None:
        """应用前按资源实际能力弹出特效选择；没有可选特效时直接返回默认。"""
        options_list = [self._effect_options(src, dst) for src, dst in pairs]
        # 第三列展示“N/N 技能，N 个特效块”；多套外观时逐套列出。
        summary_list = [self._style_summary(src, dst) for src, dst in pairs]
        defaults = []
        for index, (src, dst) in enumerate(pairs):
            preferred_mode = (preferred[index]
                              if preferred and index < len(preferred) else "")
            defaults.append(self._default_effect_mode(
                src, dst, options_list[index], preferred_mode))

        if not any(len(options) > 1 for options in options_list):
            return defaults

        c = self.theme.colors
        px = self.theme.px
        win = tk.Toplevel(self)
        win.title("选择特效处理方式")
        win.transient(self.winfo_toplevel())
        win.configure(bg=c["bg"])
        win.resizable(True, True)

        tk.Label(
            win, text="只有带额外特效的资源才会出现在下面；未列出的资源仅替换外观。",
            bg=c["bg"], fg=c["muted"], font=self.theme.font_small,
            anchor="w", justify="left").pack(
                fill="x", padx=px(16), pady=(px(12), px(6)))

        result: list[list[str] | None] = [None]

        def close(value: list[str] | None) -> None:
            result[0] = value
            win.grab_release()
            win.destroy()

        # 按钮先按 bottom 入包：列表再长也只会让滚动区收缩，
        # 不会把“确定 / 取消”挤出窗口（旧实现按钮排在 expand 的滚动区之后，
        # 窗口变矮时会被裁掉）。
        buttons = tk.Frame(win, bg=c["bg"])
        buttons.pack(side="bottom", fill="x", padx=px(16), pady=(px(8), px(12)))

        holder = tk.Frame(win, bg=c["bg"])
        holder.pack(fill="both", expand=True, padx=px(16), pady=(0, px(4)))
        canvas = tk.Canvas(holder, bg=c["bg"], highlightthickness=0)
        scroll = ttk.Scrollbar(holder, orient="vertical", command=canvas.yview)
        body = tk.Frame(canvas, bg=c["bg"])
        body.bind(
            "<Configure>",
            lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        window_id = canvas.create_window((0, 0), window=body, anchor="nw")
        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfigure(window_id, width=e.width))
        canvas.configure(yscrollcommand=scroll.set)
        canvas.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        # 表头与每个列表行共用同一套列宽，保证各行下拉框纵向对齐。
        name_width = px(180)
        mode_width = px(300)
        info_width = px(190)

        def configure_columns(frame: tk.Frame) -> None:
            frame.columnconfigure(0, weight=1, minsize=name_width)
            frame.columnconfigure(1, weight=0, minsize=mode_width)
            frame.columnconfigure(2, weight=0, minsize=info_width)

        header = tk.Frame(body, bg=c["bg"])
        header.pack(fill="x", pady=(0, px(4)))
        configure_columns(header)
        for col, text in ((0, "当前物品 → 目标外观"),
                          (1, "特效处理方式"),
                          (2, "技能 / 外观")):
            tk.Label(header, text=text, bg=c["bg"], fg=c["muted"],
                     font=self.theme.font_small, anchor="w").grid(
                         row=0, column=col, sticky="w",
                         padx=(px(10), px(8)))

        choices: list[tuple[tk.StringVar, dict[str, str]]] = []
        rows = 0
        for index, (src, dst) in enumerate(pairs):
            options = options_list[index]
            if len(options) <= 1:
                continue
            rows += 1
            row = tk.Frame(body, bg=c["surface"], highlightthickness=1,
                           highlightbackground=c["border"])
            row.pack(fill="x", pady=(0, px(6)))
            configure_columns(row)
            tk.Label(
                row, text=f"{src.label} → {dst.label}", bg=c["surface"],
                fg=c["ink"], font=self.theme.font_bold, anchor="w",
                justify="left", width=1, wraplength=px(160)).grid(
                    row=0, column=0, sticky="ew",
                    padx=(px(10), px(8)), pady=px(8))
            display_to_mode = {display: mode for mode, display in options.items()}
            default_mode = defaults[index]
            var = tk.StringVar(
                value=next((display for display, mode in display_to_mode.items()
                            if mode == default_mode),
                           next(iter(display_to_mode))))
            box = ttk.Combobox(
                row, textvariable=var, values=list(display_to_mode),
                state="readonly", font=self.theme.font_small, width=1)
            box.grid(row=0, column=1, sticky="ew",
                     padx=(0, px(8)), pady=px(8))
            summary = summary_list[index]
            tk.Label(
                row, text=summary or "无技能特效", bg=c["surface"],
                fg=c["ink_soft"] if summary else c["muted"],
                font=self.theme.font_small, anchor="w", justify="left",
                wraplength=px(180)).grid(
                    row=0, column=2, sticky="w",
                    padx=(0, px(10)), pady=px(8))
            choices.append((var, display_to_mode))

        if not rows:
            win.destroy()
            return defaults

        def selected_modes() -> list[str]:
            modes = list(defaults)
            choice_index = 0
            for index, options in enumerate(options_list):
                if len(options) <= 1:
                    continue
                var, display_to_mode = choices[choice_index]
                choice_index += 1
                modes[index] = display_to_mode.get(var.get(), defaults[index])
            return modes

        RoundButton(buttons, self.theme, "取消", variant="soft",
                    command=lambda: close(None)).pack(side="right")
        RoundButton(buttons, self.theme, "确定", variant="primary",
                    command=lambda: close(selected_modes())).pack(
                        side="right", padx=(0, px(8)))

        win.protocol("WM_DELETE_WINDOW", lambda: close(None))
        win.grab_set()
        win.update_idletasks()
        # 内容实际请求高度 + 说明文字 / 表头 / 按钮的固定占用；
        # 超过屏幕高度时封顶，多出的行由滚动区承载。
        width = min(px(960), max(px(780), self.winfo_width() - px(60)))
        needed = body.winfo_reqheight() + px(170)
        screen_h = self.winfo_screenheight()
        height = max(px(300), min(needed, px(760), screen_h - px(120)))
        x = self.winfo_rootx() + max(0, (self.winfo_width() - width) // 2)
        y = self.winfo_rooty() + max(0, (self.winfo_height() - height) // 2)
        win.geometry(f"{width}x{height}+{x}+{y}")
        win.minsize(px(780), px(300))
        win.wait_window()
        return result[0]

    def _merge_existing_style_patches(self, catalog, batch) -> None:
        """把同一物品旧记录里的外观原始块并入新计划。

        外观风格是全局的：第一次应用可能只覆盖了当时认识的技能块，后续补了
        新映射后再次应用时，新计划只会看到“还没替换过”的几个块。如果不合并
        旧记录，新记录就只能回滚这几个块，旧块会一直留在客户端里。
        """
        if not batch.style_ids:
            return
        records = self.history.mapping(catalog.res_dir)
        for plan in batch.plans:
            if not plan.style_id or plan.original is None:
                continue
            # 本次没有新的 actioneffect 改动时不需要合并，否则记录里会出现
            # 没有对应 replacements 的幽灵回滚数据。
            if not plan.effect_patches:
                continue
            record = records.get(plan.original.key)
            if record is None or not record.effect_patches:
                continue
            swapper.merge_style_patches(plan, record.effect_patches)

    def _warn_style_line_conflicts(self, catalog, batch) -> bool:
        """检查本次动作配置是否改到了其他记录已经改过的同一行。

        不同外观武技可以共享 ``skill_action_list.ini``，但同一行只能由一条
        记录负责；否则恢复其中一条时会把另一条的外观一起改掉。返回 ``True``
        表示已经提示用户并应停止本次应用。
        """
        records = self.history.current_records(catalog.res_dir)
        if not records:
            return False
        conflicts: list[str] = []
        for plan in batch.plans:
            if not plan.effect_patches or plan.original is None:
                continue
            probe = SwapRecord(
                source_key=plan.original.key,
                source_label=plan.original.label,
                target_key=plan.target.key if plan.target else "",
                target_label=plan.target.label if plan.target else "",
                replacements=list(plan.replacements),
                effect_patches=plan.effect_patches,
                model_patches=list(plan.model_patches))
            for other, names in recover.find_conflicts(probe, records):
                shown = "、".join(names[:3])
                if len(names) > 3:
                    shown += " 等"
                target = plan.target.label if plan.target else "?"
                conflicts.append(
                    f"  · {plan.original.label} → {target}："
                    f"{other.source_label or other.source_key} 已修改 {shown}")
        if not conflicts:
            return False
        messagebox.showwarning(
            "动作配置被其他记录占用",
            "以下动作行已经被其他换装记录修改，叠加应用会破坏它们的外观：\n"
            + "\n".join(conflicts[:6])
            + ("\n  · …" if len(conflicts) > 6 else "")
            + "\n\n请先在“替换记录”里恢复这些记录，再应用本次修改。",
            parent=self)
        return True

    def _update_gender_visibility(self) -> None:
        """性别是服装专属条件：其他类型直接隐藏，避免误以为武器/坐骑也分性别。"""
        if self.type_var.get() == CATEGORY_CLOTHING:
            if not self.gender_frame.winfo_manager():
                # 性别紧跟在“类型”后面；分类/细分之后才是部件与说明。
                self.gender_frame.pack(side="left", before=self.class_label)
        else:
            self.gender_frame.pack_forget()

    def _update_appearance_visibility(self) -> None:
        """外观武技筛选只对武器 / 饰品显示；其它类型隐藏且不参与过滤。"""
        visible = self.type_var.get() in (CATEGORY_WEAPON, CATEGORY_ACCESSORY)
        if visible:
            if not self.appearance_frame.winfo_manager():
                self.appearance_frame.pack(side="left", before=self.filter_info)
        else:
            self.appearance_frame.pack_forget()

    def _on_appearance_change(self, _event=None) -> None:
        self._apply_filters()

    def _on_type_change(self, _event=None) -> None:
        self.class_var.set("全部")
        self.sub_var.set("全部")
        self.appearance_var.set("全部")
        self._refresh_filter_options()
        self._apply_filters()

    def _on_class_change(self, _event=None) -> None:
        self.sub_var.set("全部")
        self._refresh_filter_options()
        self._apply_filters()

    def _on_sub_change(self, _event=None) -> None:
        self._apply_filters()

    def _filter_values(self) -> tuple[str | None, str | None,
                                      str | None, str | None,
                                      bool | None]:
        """把筛选下拉框翻译成 Catalog.filter 的参数。"""
        type_ = self.type_var.get()
        cls = self.class_var.get()
        sub = self.sub_var.get()
        category = subcategory = identity_group = detail_type = None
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
                detail_type = sub
        elif type_ == CATEGORY_MOUNT:
            category = CATEGORY_MOUNT
            if cls != "全部":
                subcategory = cls
        elif type_ == CATEGORY_ACCESSORY:
            category = CATEGORY_ACCESSORY
            subcategory = SUB_CARD_ACCESSORY
            if sub != "全部":
                detail_type = sub
        has_appearance = None
        if type_ in (CATEGORY_WEAPON, CATEGORY_ACCESSORY):
            text = self.appearance_var.get()
            if text == "有外观武技":
                has_appearance = True
            elif text == "无外观武技":
                has_appearance = False
        return category, subcategory, identity_group, detail_type, \
            has_appearance

    def _apply_filters(self) -> None:
        # 性别只在对“服装”筛选时生效；切到武器/坐骑时显式解除，
        # 否则会残留上一次的性别条件。
        gender = (self._gender_key()
                  if self.type_var.get() == CATEGORY_CLOTHING else None)
        self.left.set_gender(gender)
        self.right.set_gender(gender)
        values = self._filter_values()
        self.left.set_filter(*values)
        self.right.set_filter(*values)

    @staticmethod
    def _type_label_for_item(item: ArtItem | None) -> str:
        """把目标条目映射回“类型”下拉框的值；未知类型按服装处理。"""
        if item is not None:
            if item.category == CATEGORY_WEAPON:
                return CATEGORY_WEAPON
            if item.category == CATEGORY_MOUNT:
                return CATEGORY_MOUNT
            if item.category == CATEGORY_ACCESSORY:
                return CATEGORY_ACCESSORY
        return CATEGORY_CLOTHING

    def _reset_filters(self, item: ArtItem | None = None) -> None:
        """定位记录 / 清单项前切换到目标所属类型，避免目标被当前筛选隐藏。"""
        self.type_var.set(self._type_label_for_item(item))
        self.class_var.set("全部")
        self.sub_var.set("全部")
        self.appearance_var.set("全部")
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
        ToolTip(info, "第一次修改某个模型包前会生成 orig_bak 原始备份；之后不再为每次应用复制整包。\n"
                      "批量应用时每个包只写一次；换装记录可在“替换记录”中查看。\n"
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
            filters, textvariable=self.type_var,
            values=(CATEGORY_CLOTHING, CATEGORY_WEAPON, CATEGORY_MOUNT,
                    CATEGORY_ACCESSORY),
            width=6, state="readonly", font=self.theme.font_small)
        self.type_box.pack(side="left", padx=(0, px(12)))
        self.type_box.bind("<<ComboboxSelected>>", self._on_type_change)
        ToolTip(self.type_box,
                "只替换同一类型：服装→服装、武器→武器、坐骑→坐骑、饰品→饰品。\n"
                "坐骑内部再按战马 / 珍兽 / 机关 / 趣味分组，只允许同组替换。\n"
                "“全部”选项会在后续“自由搭配”模式开放。")

        self.class_label = tk.Label(
            filters, text="分类", bg=c["surface"], fg=c["muted"],
            font=self.theme.font_small)
        self.class_label.pack(side="left", padx=(0, px(4)))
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

        # 外观武技筛选只对武器 / 饰品显示；服装和坐骑没有“外观武技书”概念。
        self.appearance_frame = tk.Frame(filters, bg=c["surface"])
        tk.Label(self.appearance_frame, text="外观武技", bg=c["surface"],
                 fg=c["muted"], font=self.theme.font_small).pack(
                     side="left", padx=(0, px(4)))
        self.appearance_box = ttk.Combobox(
            self.appearance_frame, textvariable=self.appearance_var,
            values=("全部", "有外观武技", "无外观武技"), width=10,
            state="readonly", font=self.theme.font_small)
        self.appearance_box.pack(side="left", padx=(0, px(12)))
        self.appearance_box.bind("<<ComboboxSelected>>",
                                 self._on_appearance_change)
        ToolTip(self.appearance_box,
                "只对武器 / 饰品生效：按卡牌是否绑定外观武技风格筛选。\n"
                "“有外观武技”包含龙焰 / 墨渊这类整套技能特效；\n"
                "“无外观武技”只改模型或卡牌动作，不会替换整套武技特效。")

        self.filter_info = tk.Label(
            filters, text="身份装与风物志服装不能互转；武器需同类型；服装需同性别。",
            bg=c["surface"], fg=c["muted"], font=self.theme.font_small,
            anchor="w")
        self.filter_info.pack(side="left", fill="x", expand=True,
                              padx=(0, px(14)))
        ToolTip(self.filter_info,
                "身份装是一整身模型，风物志服装由衣/帽/裤/鞋多个部件组成，两者不能互转。\n"
                "身份装列表按门派/势力/世家分组排序；星垂城校服在所属门派下按低/中/高排列。\n"
                "风物志服装缺少头部时，只替换它实际拥有的部件，头部保持原样。\n"
                "武器只允许同类型替换（单剑不能换成双剑）；服装必须支持当前性别。\n"
                "饰品只允许同部位替换（手部不能换成腰部），不会与服装或其它挂件混排。")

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
        self.gender_frame.pack(side="left", before=self.class_label)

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
        RoundButton(self.actions, self.theme, "恢复到最初状态",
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
        columns = ("source", "target", "gender", "type")
        self.pending_tree = ttk.Treeview(table, columns=columns, show="headings",
                                         height=4, selectmode="extended")
        self.pending_table = AdaptiveColumns(self.pending_tree, self.theme, (
            TableColumn("source", "当前装备（将被改写）", 300,
                        adaptive=True, weight=3),
            TableColumn("target", "改为外观", 300, adaptive=True, weight=3),
            TableColumn("gender", "性别", 64, sample="未记录"),
            TableColumn("type", "类型", 150, adaptive=True, weight=2),
        ))
        sb = ttk.Scrollbar(table, orient="vertical",
                           command=self.pending_tree.yview)
        self.pending_tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.pending_tree.pack(side="left", fill="both", expand=True)
        self.pending_tree.bind("<Double-1>", lambda _e: self._locate_pending())

        footer = tk.Frame(self.pending_body, bg=c["surface"])
        footer.pack(fill="x", padx=px(16), pady=(0, px(10)))
        gap = px(8)
        RoundButton(footer, self.theme, "删除选中", variant="ghost",
                    command=self._remove_pending).pack(side="left")
        RoundButton(footer, self.theme, "清空清单", variant="ghost",
                    command=self._clear_pending).pack(side="left",
                                                     padx=(gap, 0))
        self.pending_info = tk.Label(footer, text="应用时按包各写一次；首次生成原始备份",
                                     bg=c["surface"], fg=c["muted"],
                                     font=self.theme.font_small)
        self.pending_info.pack(side="left", padx=(px(12), 0))
        RoundButton(footer, self.theme, "关闭",
                    command=self._collapse_pending).pack(side="right",
                                                         padx=(gap, 0))
        self.drawer_apply_button = RoundButton(
            footer, self.theme, "应用修改", variant="primary", command=self.apply)
        self.drawer_apply_button.pack(side="right", padx=(gap, 0))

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
        columns = ("source", "target", "type", "gender", "status", "replaced",
                   "style", "time")
        self.history_tree = ttk.Treeview(table, columns=columns,
                                         show="headings", height=4,
                                         selectmode="browse")
        self.history_table = AdaptiveColumns(self.history_tree, self.theme, (
            TableColumn("source", "当前装备（原始外观）", 280,
                        adaptive=True, weight=3),
            TableColumn("target", "已替换为", 280, adaptive=True, weight=3),
            TableColumn("type", "类型", 140, adaptive=True, weight=2),
            TableColumn("gender", "性别", 64, sample="未记录"),
            TableColumn("status", "状态", 95),
            TableColumn("replaced", "资源数", 60),
            TableColumn("style", "武技外观", 80),
            TableColumn("time", "修改时间", 145,
                        sample="2026-12-04 23:59:59"),
        ))
        sb = ttk.Scrollbar(table, orient="vertical",
                           command=self.history_tree.yview)
        self.history_tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.history_tree.pack(side="left", fill="both", expand=True)
        self.history_tree.bind("<Double-1>", lambda _e: self._locate_history())

        footer = tk.Frame(self.history_body, bg=c["surface"])
        footer.pack(fill="x", padx=px(16), pady=(0, px(10)))
        gap = px(8)
        RoundButton(footer, self.theme, "清空记录", variant="ghost",
                    command=self._clear_history).pack(side="left")
        self.history_info = tk.Label(
            footer, text="双击记录可定位到左右选择框", bg=c["surface"],
            fg=c["muted"], font=self.theme.font_small)
        self.history_info.pack(side="left", padx=(px(12), 0))
        RoundButton(footer, self.theme, "关闭",
                    command=self._collapse_history).pack(side="right",
                                                         padx=(gap, 0))
        self.reapply_button = RoundButton(
            footer, self.theme, "重新应用待处理", variant="primary",
            command=self._reapply_pending)
        self.reapply_button.configure(state="disabled")
        self.reapply_button.pack(side="right", padx=(gap, 0))
        RoundButton(footer, self.theme, "恢复这一项",
                    command=self._restore_history_record).pack(side="right",
                                                               padx=(gap, 0))
        RoundButton(footer, self.theme, "定位到选择框",
                    command=self._locate_history).pack(side="right",
                                                       padx=(gap, 0))

    def _pending_gender_label(self, src: ArtItem) -> str:
        """待修改项按当前顶部性别显示将要写入的男 / 女模型。"""
        if src.category != CATEGORY_CLOTHING:
            return "不分"
        return "男" if self._gender_key() == "male" else "女"

    def _refresh_pending(self) -> None:
        """刷新清单表格、按钮文字与摘要（不改变抽屉开合状态）。"""
        self.pending_table.clear()
        for index, (src, dst) in enumerate(self.pending):
            self.pending_table.insert("", "end", iid=str(index), values=(
                src.label or src.key,
                dst.label or dst.key,
                self._pending_gender_label(src),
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
                text=f"共 {count} 项；应用时一次性写入，首次生成原始备份")
        else:
            self.pending_info.configure(text="应用时一次性写入，首次生成原始备份")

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
        self._reset_filters(src)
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
            # 整套外观武技是全局技能特效：允许“同一物品 → 同一物品”，
            # 这样可以在不换饰品外观的情况下单独应用整套外观。
            same_item_style = bool(src.appearance_style or dst.appearance_style)
            if not same_item_style:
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
        pending = self.history.pending_records(res) if res else []

        self._sync_history_button(len(records) + len(pending))
        self._sync_reapply_button(bool(pending))
        self._sync_badges(records)
        if self._history_expanded:
            self._refresh_history_drawer(records + pending)

    def _refresh_history_drawer(
            self, records: list[SwapRecord] | None = None) -> None:
        if records is None:
            res = self.res_var.get().strip()
            records = ((self.history.current_records(res)
                        + self.history.pending_records(res)) if res else [])
        previous = self.history_tree.selection()
        self.history_table.clear()
        self.history_ids.clear()
        for rec in reversed(records):
            iid = self.history_table.insert("", "end", values=(
                rec.source_label or rec.source_key,
                rec.target_label or rec.target_key,
                rec.source_type or "-",
                rec.gender_label,
                rec.status_label,
                rec.replaced,
                rec.appearance_label,
                rec.time,
            ))
            self.history_ids[iid] = rec
        active = [rec for rec in records if rec.status != "pending"]
        pending = [rec for rec in records if rec.status == "pending"]
        self._sync_reapply_button(bool(pending))
        if pending:
            self.history_count_label.configure(
                text=f"{len(active)} 项已应用 · {len(pending)} 项待处理")
        else:
            self.history_count_label.configure(text=f"{len(active)} 项")
        if not active and pending:
            self.history_summary_label.configure(
                text=f"有 {len(pending)} 项旧版本换装待重新应用")
        else:
            self.history_summary_label.configure(
                text=self._history_summary(active))

        # 尽量保留当前选择；首次打开时默认选中最近一条
        children = self.history_tree.get_children()
        target = next((iid for iid in previous if iid in self.history_ids), None)
        if target is None and children:
            target = children[0]
        if target is not None:
            self.history_tree.selection_set(target)
            self.history_tree.focus(target)

    def _sync_reapply_button(self, has_pending: bool) -> None:
        """没有待处理记录时，“重新应用待处理”保持灰色不可点。"""
        button = getattr(self, "reapply_button", None)
        if button is None:
            return
        button.configure(state="normal" if has_pending else "disabled")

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
        records = (self.history.current_records(res)
                   + self.history.pending_records(res)) if res else []
        if not records:
            messagebox.showinfo("提示", "当前没有换装记录。", parent=self)
            return
        if not messagebox.askyesno(
                "清空记录",
                "只清除“已替换记录”列表，不会还原已修改的资源包。\n"
                "如果想把外观改回去，请使用“恢复到最初状态”。\n\n是否继续？",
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
        src = next((it for it in self.catalog.items if it.key == rec.source_key), None)
        dst = next((it for it in self.catalog.items if it.key == rec.target_key), None)
        self._reset_filters(src or dst)
        if src is not None:
            self.left.select_item(src)
        if dst is not None:
            self.right.select_item(dst)
        if src is None and dst is None:
            messagebox.showinfo("提示", "记录中的装备已不在当前数据里。", parent=self)

    def _restore_alias_history_record(self, res_dir: Path,
                                      rec: SwapRecord) -> None:
        """恢复一条模型指向记录：只回滚它改过的 ini 行。"""
        packages = recover.record_packages(res_dir, rec)
        if not packages:
            messagebox.showerror(
                "资源包不存在",
                "记录涉及的数据表在当前资源包里找不到，无法恢复。",
                parent=self)
            return
        conflicts = recover.find_conflicts(
            rec, self.history.current_records(res_dir))
        if conflicts:
            lines = []
            for other, conflict_names in conflicts[:6]:
                shown = "、".join(conflict_names[:3])
                if len(conflict_names) > 3:
                    shown += " 等"
                lines.append(
                    f"  · {other.source_label or other.source_key}：{shown}")
            if len(conflicts) > 6:
                lines.append("  · …")
            messagebox.showwarning(
                "数据行被其他记录占用",
                "以下装备的换装记录也修改了这些数据行：\n"
                + "\n".join(lines) +
                "\n\n单独恢复会破坏它们的外观，已停止操作。\n"
                "请先恢复这些记录，再恢复当前项。", parent=self)
            return
        if not self._require_game_closed():
            return

        labels = [recover.patch_label(patch)
                  for patch in rec.model_patches]
        preview = "\n".join(f"  · {label}" for label in labels[:8])
        if len(labels) > 8:
            preview += f"\n  · …共 {len(labels)} 个数据行"
        sources = "、".join(pkg.name for pkg in packages)
        if not messagebox.askyesno(
                "恢复这一项",
                f"将把「{rec.source_label or rec.source_key}」恢复为原始外观：\n\n"
                f"{preview}\n\n"
                f"数据来源：{sources}\n"
                "只回滚这些 ini 数据行，不覆盖整个数据表；"
                "其他装备的修改保持不变。\n"
                "恢复前会覆盖保存 <包名>.restore_bak 安全快照，"
                "完成后会清除这件装备的换装记录。\n\n"
                "是否继续？",
                parent=self):
            return

        for package in packages:
            self._close_archive_package(package)
        self.status.start_progress(self._cancel)

        def work(progress):
            return recover.restore_record_in_res(
                res_dir, rec, progress=progress)

        def done(result: recover.RestoreResult) -> None:
            label = rec.source_label or rec.source_key
            self.status.stop_progress(
                f"已恢复「{label}」（{len(result.restored)} 个数据行）")
            self.history.remove(res_dir, rec.source_key)
            self._refresh_history()
            self.history_info.configure(text=f"已恢复：{label}")
            extra = (f"\n已保存还原前安全快照：{result.safety.name}"
                     if result.safety is not None else "")
            source_names = "、".join(
                p.name for p in (result.sources or [result.source]))
            messagebox.showinfo(
                "恢复完成",
                f"已把「{label}」恢复为原始外观。\n"
                f"数据来源：{source_names}\n"
                f"回滚 {len(result.restored)} 个数据行，其他修改保持不变。"
                f"{extra}\n\n"
                "将自动重新加载装备数据，避免继续使用恢复前的模型路径。",
                parent=self)
            # 恢复改的是 card.ini / itemartstatic.ini；内存里的 ArtItem 仍是
            # 恢复前的模型路径，不重新加载会把下一次文件替换写进旧目录。
            self.load_data()

        self._task = BackgroundTask(
            self, work, on_done=done, on_error=self._error,
            on_progress=self.status.update_progress).start()

    def _restore_overlay_history_record(self, res_dir: Path,
                                        rec: SwapRecord) -> None:
        """恢复一条覆盖层记录：只删除覆盖包里的条目，原始包不动。"""
        names = recover.entry_names(rec)
        if not names:
            messagebox.showerror(
                "没有可恢复的文件",
                "这条记录没有覆盖层条目，无法按记录恢复。",
                parent=self)
            return
        if not self._require_game_closed():
            return

        preview = "\n".join(f"  · {name}" for name in names[:8])
        if len(names) > 8:
            preview += f"\n  · …共 {len(names)} 个文件"
        if not messagebox.askyesno(
                "恢复这一项",
                f"将把「{rec.source_label or rec.source_key}」恢复为原始外观：\n\n"
                f"{preview}\n\n"
                "只从优先加载覆盖层删除这些文件，原始资源包不会被修改；"
                "其他装备的覆盖层修改保持不变。\n"
                "删除前会保存覆盖层安全快照。\n\n"
                "是否继续？",
                parent=self):
            return

        keep_records = [other for other in self.history.current_records(res_dir)
                        if other.source_key != rec.source_key]
        self._close_archive_package(overlay.overlay_path(res_dir))
        self.status.start_progress(self._cancel)
        self.show_loading("正在恢复覆盖层…")

        def work(progress):
            return recover.restore_record_in_res(
                res_dir, rec, progress=progress, keep_records=keep_records)

        def done(result: recover.RestoreResult) -> None:
            self.hide_loading()
            label = rec.source_label or rec.source_key
            self.status.stop_progress(
                f"已恢复「{label}」（删除 {len(result.restored)} 个覆盖文件）")
            self.history.remove(res_dir, rec.source_key)
            self._refresh_history()
            self.history_info.configure(text=f"已恢复：{label}")
            extra = (f"\n安全快照：{result.safety.name}"
                     if result.safety is not None else "")
            messagebox.showinfo(
                "恢复完成",
                f"已把「{label}」恢复为原始外观。\n"
                f"从覆盖层删除 {len(result.restored)} 个文件；"
                f"原始资源包未修改。{extra}",
                parent=self)

        def error(exc: Exception, trace: str) -> None:
            self.hide_loading()
            self._error(exc, trace)

        self._task = BackgroundTask(
            self, work, on_done=done, on_error=error,
            on_progress=self.status.update_progress).start()

    def _restore_history_record(self) -> None:
        """把选中记录涉及的条目从原始备份恢复，其他修改保持不变。"""
        if self._is_busy():
            messagebox.showinfo(
                "正在处理", "上一个操作尚未完成，请稍候。", parent=self)
            return
        sel = self.history_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选择一条记录。", parent=self)
            return
        rec = self.history_ids.get(sel[0])
        if rec is None:
            return
        if rec.status == "pending":
            messagebox.showinfo(
                "待重新应用",
                "这条记录来自旧游戏版本，当前没有应用。\n"
                "请先点击“重新应用待处理”，或重新选择外观。",
                parent=self)
            return
        res = self.res_var.get().strip()
        if not res:
            messagebox.showinfo("提示", "请先选择游戏 res 目录。", parent=self)
            return
        res_dir = Path(res)
        if getattr(rec, "mode", "") == overlay.MODE:
            self._restore_overlay_history_record(res_dir, rec)
            return
        if getattr(rec, "model_patches", None):
            self._restore_alias_history_record(res_dir, rec)
            return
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
                "请使用“恢复到最初状态”重建基线或恢复。", parent=self)
            return
        stale = [pkg for pkg in packages
                 if backupmeta.state(pkg) == "stale"]
        if stale:
            listed = "\n".join(f"  · {pkg.name}" for pkg in stale[:5])
            messagebox.showwarning(
                "游戏资源已更新",
                f"以下资源包已被游戏更新或外部工具修改：\n{listed}\n\n"
                "原始备份已经过期，请先在“恢复到最初状态”里重建原始基线。",
                parent=self)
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
                "恢复前会覆盖保存 <包名>.restore_bak 安全快照，"
                "完成后会清除这件装备的换装记录。\n\n"
                "是否继续？",
                parent=self):
            return

        # 资源包页可能正打开着这些文件，先关闭 mmap
        for pkg in packages:
            self._close_archive_package(pkg)
        self.status.start_progress(self._cancel)

        def work(progress):
            return recover.restore_record_in_res(
                res_dir, rec, progress=progress)

        def done(result: recover.RestoreResult) -> None:
            label = rec.source_label or rec.source_key
            self.status.stop_progress(
                f"已恢复「{label}」（{len(result.restored)} 个条目）")
            self.history.remove(res, rec.source_key)
            self._refresh_history()
            self.history_info.configure(text=f"已恢复：{label}")
            extra = (f"\n已保存还原前安全快照：{result.safety.name}"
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

    def _reapply_pending(self) -> None:
        """把旧基线留下的记录重新应用到当前客户端。"""
        if self._is_busy():
            messagebox.showinfo(
                "正在处理", "上一个操作尚未完成，请稍候。", parent=self)
            return
        res = self.res_var.get().strip()
        if not res:
            messagebox.showinfo("提示", "请先选择游戏 res 目录。", parent=self)
            return
        pending = self.history.pending_records(res)
        if not pending:
            messagebox.showinfo("提示", "当前没有待重新应用的记录。", parent=self)
            return
        if not self.catalog:
            messagebox.showinfo("提示", "请先加载装备数据。", parent=self)
            return

        pairs: list[tuple[ArtItem, ArtItem]] = []
        by_pair: dict[tuple[str, str], SwapRecord] = {}
        missing: list[str] = []
        for rec in pending:
            src = self.catalog.find_by_key(rec.source_key)
            dst = self.catalog.find_by_key(rec.target_key)
            if src is None or dst is None:
                missing.append(
                    f"  · {rec.source_label or rec.source_key} → "
                    f"{rec.target_label or rec.target_key}")
                continue
            pairs.append((src, dst))
            by_pair[(src.key, dst.key)] = rec

        if not pairs:
            messagebox.showerror(
                "无法重新应用",
                "待处理记录对应的装备已经不在当前客户端数据中：\n"
                + "\n".join(missing[:8]), parent=self)
            return
        if missing and not messagebox.askyesno(
                "部分记录无法重新应用",
                f"有 {len(missing)} 条记录的目标装备已不在当前数据中：\n"
                + "\n".join(missing[:8])
                + "\n\n是否只重新应用其余记录？", parent=self):
            return

        preferred = []
        for src, dst in pairs:
            record = by_pair.get((src.key, dst.key))
            preferred.append(record.effect_mode if record is not None else "")
        modes = self._choose_effect_modes(pairs, preferred)
        if modes is None:
            return
        batch = swapper.plan_batch(
            self.catalog, pairs, gender=self._gender_key(),
            part_scope=self._part_scope(), effect_modes=modes,
            prefer_alias=False)
        if batch.conflicts:
            messagebox.showerror(
                "无法重新应用", "\n\n".join(batch.conflicts[:6]), parent=self)
            return
        if self._warn_style_line_conflicts(self.catalog, batch):
            return
        if not batch.plans:
            messagebox.showinfo("提示", "没有可重新应用的记录。", parent=self)
            return
        if not self._prepare_stale_packages(self.catalog.res_dir, batch.packages):
            return
        if not self._require_game_closed():
            return

        lines = "\n".join(
            f"  {p.original.label} → {p.target.label}"
            for p in batch.plans[:12]
            if p.original is not None and p.target is not None)
        if len(batch.plans) > 12:
            lines += f"\n  … 共 {len(batch.plans)} 项"
        if not messagebox.askyesno(
                "重新应用待处理记录",
                f"将在当前客户端上重新应用 {len(batch.plans)} 项换装：\n"
                f"{lines}\n\n是否继续？", parent=self):
            return

        for package in batch.packages:
            self._close_archive_package(package)
        self._close_archive_package(overlay.overlay_path(self.catalog.res_dir))
        backup_holder: dict[str, list[str]] = {"names": []}
        self.status.start_progress(self._cancel)
        self.show_loading("正在重新应用覆盖层…")

        def work(progress):
            return swapper.apply_batch(
                self.catalog, batch, progress=progress, backup=True,
                on_backup=lambda p: backup_holder["names"].append(p.name))

        def done(result) -> None:
            self.hide_loading()
            applied, log = result
            if not applied:
                self.status.stop_progress("没有可应用的记录")
                messagebox.showinfo("重新应用完成",
                                    "\n".join(log[:20]), parent=self)
                return
            done_records: list[SwapRecord] = []
            entries = []
            entry_packages = []
            for plan, count in applied:
                rec = by_pair.get((plan.original.key, plan.target.key))
                if rec is not None:
                    done_records.append(rec)
                entries.append((plan.original, plan.target, count,
                                plan.replacements, plan.effect_patches,
                                plan.effect_mode, plan.model_patches,
                                plan.mode))
                names = {p.name for p in plan.packages}
                for pkg, _dst, _src, _data in plan.additions:
                    names.add(Path(pkg).name)
                entry_packages.append(sorted(names))
            self.history.remove_pending(
                self.catalog.res_dir, [r.source_key for r in done_records])
            self.history.add_batch(
                self.catalog.res_dir, entries,
                backup=";".join(backup_holder["names"]),
                packages=[p.name for p in batch.packages],
                entry_packages=entry_packages,
                gender=self._gender_key())
            self._refresh_history()
            self.status.stop_progress(
                f"已重新应用 {len(applied)} 项")
            messagebox.showinfo(
                "重新应用完成",
                f"已重新应用 {len(applied)} 项换装。\n"
                f"仍有 {len(missing)} 条记录因装备不存在而保留待处理。"
                if missing else f"已重新应用 {len(applied)} 项换装。",
                parent=self)

        self._task = BackgroundTask(
            self, work, on_done=done, on_error=self._error,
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
        if self._is_busy():
            messagebox.showinfo(
                "正在处理", "上一个操作尚未完成，请稍候。", parent=self)
            return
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
        # 上次若在“写覆盖包”和“改 packages.ini”之间异常退出，加载时自愈。
        if not gameproc.find_game_processes(res_dir.parent):
            try:
                overlay.reconcile(res_dir)
            except overlay.OverlayError as exc:
                messagebox.showwarning(
                    "优先加载项未启用",
                    f"覆盖包与 packages.ini 状态不一致，且无法修复：\n{exc}\n\n"
                    "游戏可能不会读取新的外观。请关闭游戏后重试。",
                    parent=self)
        self.status.start_progress(self._cancel)
        self.action_info.configure(text="正在读取装备数据…")
        self.show_loading("正在读取装备数据，请稍候…")

        def work(progress):
            cat = swapper.load_catalog(res_dir, progress=progress)
            # 外观风格发现要读 actioneffect.xml / wuji.ini / tool_item.ini 等，
            # 第一次约 3~4 秒；放到加载阶段的后台线程预热，避免点击“确认修改”
            # 时在 UI 线程卡住。解析失败不影响装备数据加载。
            try:
                progress.stage("正在预解析外观特效…")
                appearance.styles_for_res(res_dir)
            except Exception:  # noqa: BLE001 - 仅预热，失败时换装时再重试
                pass
            return cat

        def done(cat: Catalog):
            self.hide_loading()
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
            stale = [package
                     for group in backup_util.restore_groups(cat.res_dir)
                     for package in group.packages
                     if backupmeta.state(package) == "stale"]
            if stale:
                changed = self.history.mark_pending_for_packages(
                    cat.res_dir, [pkg.name for pkg in stale],
                    reason="游戏资源已更新")
                if changed:
                    self._refresh_history()
                listed = "\n".join(f"  · {pkg.name}" for pkg in stale[:6])
                messagebox.showwarning(
                    "检测到游戏资源更新",
                    "以下资源包的原始备份来自旧版本：\n"
                    f"{listed}\n\n"
                    "相关换装记录已标记为“待重新应用”。请打开"
                    "“恢复到最初状态”，以当前包重建原始基线后再重新应用。",
                    parent=self)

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

    def _close_archive_package(self, package: Path) -> None:
        """资源包页正打开着同一个包时先关闭，释放 mmap 后再覆盖文件。"""
        archive = getattr(self.app, "archive", None)
        pkg = getattr(archive, "pkg", None) if archive is not None else None
        if pkg is None or not hasattr(archive, "close_package"):
            return
        try:
            same = (os.path.normcase(os.path.abspath(str(pkg.path)))
                    == os.path.normcase(os.path.abspath(str(package))))
        except (OSError, AttributeError):
            same = False
        if same:
            archive.close_package()

    def _prepare_stale_packages(self, res_dir: Path,
                                packages: list[Path]) -> bool:
        """写包前检查原始备份是否仍对应当前游戏版本。"""
        stale = [pkg for pkg in packages
                 if backupmeta.state(pkg) == "stale"]
        if not stale:
            return True
        listed = "\n".join(f"  · {pkg.name}" for pkg in stale[:6])
        if not messagebox.askyesno(
                "游戏资源已更新",
                "检测到以下资源包已被游戏更新或外部工具修改：\n"
                f"{listed}\n\n"
                "旧原始备份已经不能作为当前版本的“最初状态”。\n"
                "继续前会以当前包重建原始基线，旧的换装记录将标记为"
                "“待重新应用”。\n\n是否继续？",
                parent=self, icon="warning"):
            return False
        try:
            for pkg in stale:
                self._close_archive_package(pkg)
                backup_util.rebase_original(pkg)
            self.history.mark_pending_for_packages(
                res_dir, [pkg.name for pkg in stale],
                reason="游戏资源更新后重建基线")
        except OSError as exc:
            messagebox.showerror("重建基线失败", str(exc), parent=self)
            return False
        self._refresh_history()
        self.status.set_message(
            f"已以当前包重建 {len(stale)} 个原始基线")
        return True

    def _existing_swap_records(self, catalog, pairs):
        """找出“当前物品已替换成别的外观”的记录，用于覆盖前提示恢复。"""
        records = self.history.mapping(catalog.res_dir)
        result = []
        for src, dst in pairs:
            record = records.get(src.key)
            if record is None:
                continue
            # 目标没变时视为重复应用；外观特效的补块由专用合并逻辑处理。
            if record.target_key == dst.key:
                continue
            result.append((record, src, dst))
        return result

    def _ask_reapply_restore(self, stale) -> bool | None:
        lines = []
        for record, _src, dst in stale[:8]:
            lines.append(
                f"  · {record.source_label or record.source_key}："
                f"{record.target_label or record.target_key} → {dst.label}")
        if len(stale) > 8:
            lines.append(f"  · …另有 {len(stale) - 8} 项")
        return messagebox.askyesnocancel(
            "检测到已有替换",
            "以下装备已经替换过：\n" + "\n".join(lines) +
            "\n\n优先加载覆盖层要求从干净基线开始，不能叠加在旧文件替换上。\n\n"
            "是：先恢复旧记录，再应用新外观（推荐）\n"
            "否：停止操作\n"
            "取消：停止操作",
            parent=self, icon="warning")

    def _restore_then_apply(self, stale, catalog) -> None:
        """先按旧记录恢复原外观，再重新进入换装流程。"""
        current = self.history.current_records(catalog.res_dir)
        conflict_lines = []
        for record, _src, _dst in stale:
            conflicts = recover.find_conflicts(record, current)
            if conflicts:
                names = "、".join(conflicts[0][1][:3])
                conflict_lines.append(
                    f"  · {record.source_label or record.source_key}：{names}")
        if conflict_lines:
            messagebox.showwarning(
                "无法先恢复旧外观",
                "以下旧记录涉及的条目还被其他换装记录占用：\n"
                + "\n".join(conflict_lines[:8]) +
                "\n\n请先恢复占用这些条目的记录，再重试。",
                parent=self)
            return

        for record, _src, _dst in stale:
            for package in recover.record_packages(catalog.res_dir, record):
                self._close_archive_package(package)

        self.status.start_progress(self._cancel)
        self.show_loading("正在恢复旧外观…")

        def work(progress):
            return [
                recover.restore_record_in_res(
                    catalog.res_dir, record, progress=progress)
                for record, _src, _dst in stale
            ]

        def done(results) -> None:
            self.hide_loading()
            self.status.stop_progress(f"已恢复 {len(results)} 项旧外观")
            for record, _src, _dst in stale:
                self.history.remove(catalog.res_dir, record.source_key)
            self._refresh_history()
            # 旧记录已恢复，重新规划 A→C；此时 base 是原始外观。
            self.apply()

        self._task = BackgroundTask(
            self, work, on_done=done, on_error=self._error,
            on_progress=self.status.update_progress).start()

    def _is_busy(self) -> bool:
        """同一时间只允许一个换装/还原任务写包，避免并发事务互相覆盖。"""
        task = getattr(self, "_task", None)
        return task is not None and not getattr(task, "_finished", True)

    def show_loading(self, text: str = "正在处理…") -> None:
        try:
            self.loading.show(text)
        except tk.TclError:
            pass

    def hide_loading(self) -> None:
        try:
            self.loading.hide()
        except tk.TclError:
            pass

    def apply(self) -> None:
        if self._is_busy():
            messagebox.showinfo(
                "正在处理", "上一个操作尚未完成，请稍候。", parent=self)
            return
        if not self.catalog:
            messagebox.showinfo("提示", "请先加载数据。", parent=self)
            return
        if not self._require_game_closed():
            return
        catalog = self.catalog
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

        stale = self._existing_swap_records(catalog, pairs)
        if stale:
            decision = self._ask_reapply_restore(stale)
            if decision is None:
                return
            if decision:
                self._restore_then_apply(stale, catalog)
                return
            labels = "、".join(record.source_label or record.source_key
                             for record, _src, _dst in stale[:5])
            messagebox.showwarning(
                "需要先恢复旧外观",
                f"以下装备已有换装记录：\n  · {labels}\n\n"
                "优先加载覆盖层不能叠加在旧文件替换上；否则恢复新外观时，"
                "会回到旧外观而不是游戏原始外观。\n\n"
                "请重新应用，并选择“先恢复旧记录，再应用新外观”。",
                parent=self)
            return

        part_scope = self._part_scope()
        modes = self._choose_effect_modes(pairs)
        if modes is None:
            return
        batch = swapper.plan_batch(catalog, pairs, gender=self._gender_key(),
                                   part_scope=part_scope,
                                   effect_modes=modes, prefer_alias=False)
        self._merge_existing_style_patches(catalog, batch)
        if batch.conflicts:
            messagebox.showerror("无法同时修改", "\n\n".join(batch.conflicts),
                                 parent=self)
            return
        if self._warn_style_line_conflicts(catalog, batch):
            return
        if not batch.plans:
            messagebox.showinfo("提示", "没有可执行的修改。", parent=self)
            return
        active_records = self.history.mapping(catalog.res_dir)
        alias_over_records = [
            plan.original.label for plan in batch.plans
            if plan.original is not None
            and active_records.get(plan.original.key) is not None
            and (plan.mode == swapper.MODE_ALIAS
                 or getattr(active_records.get(plan.original.key),
                            "model_patches", None))]
        if alias_over_records:
            labels = "、".join(alias_over_records[:5])
            messagebox.showwarning(
                "需要先恢复旧外观",
                f"以下装备已有模型指向或换装记录：\n  · {labels}\n\n"
                "模型指向不能叠加在旧记录上，否则恢复时会把旧记录一起清掉、"
                "但旧模型文件仍然保留。\n\n"
                "请先在“替换记录”里恢复这些装备，再应用新的模型指向。",
                parent=self)
            return
        style_plans = [p for p in batch.plans
                       if swapper.is_style_mode(p.effect_mode)]
        if style_plans and not any(p.effect_patches for p in style_plans):
            messagebox.showerror(
                "外观特效无法应用",
                "已选择整套外观武技，但没有匹配到可覆盖的动作配置或"
                "默认技能特效块。\n"
                "请确认客户端版本或反馈具体技能名。",
                parent=self)
            return
        if not self._prepare_stale_packages(catalog.res_dir, batch.packages):
            return

        lines = "\n".join(
            f"  {p.original.label} → {p.target.label}"
            for p in batch.plans[:12]
            if p.original is not None and p.target is not None)
        if len(batch.plans) > 12:
            lines += f"\n  … 共 {len(batch.plans)} 项"
        package_names = "、".join(p.name for p in batch.packages) or OBJ_PACKAGE
        detail = (f"将把修改写入优先加载覆盖包 {overlay.PACKAGE_NAME}，"
                  f"原始资源包（{package_names}）不会被修改。"
                  f"共 {len(batch.plans)} 项，写入量通常只有几 MB。")
        has_card_cloth = any(
            src.subcategory == "风物志·服装" and dst.subcategory == "风物志·服装"
            for src, dst in pairs)
        if has_card_cloth and part_scope == "head":
            detail += "\n本次只替换风物志头部，衣服/裤子/鞋子保持当前外观。"
        elif has_card_cloth and part_scope == "body":
            detail += "\n本次只替换风物志衣服（衣/裤/鞋），头部保持当前外观。"
        if has_card_cloth:
            selected_label = "男" if self._gender_key() == "male" else "女"
            # 服装男女模型互相独立；写错性别时游戏内完全不会变化。
            detail += (f"\n本次服装替换按“{selected_label}”性模型写入。"
                       "男女模型是两套数据，请确认顶部“性别”与游戏角色一致；"
                       "不一致时游戏内不会变化。")
        mode_lines = []
        for plan in batch.plans:
            if plan.original is None or plan.target is None:
                continue
            label = _EFFECT_MODE_LABELS.get(plan.effect_mode, plan.effect_mode)
            if swapper.is_style_mode(plan.effect_mode) and plan.style_label:
                label = f"{_EFFECT_MODE_LABELS[swapper.EFFECT_MODE_STYLE]}：{plan.style_label}"
            mode_lines.append(
                f"  · {plan.original.label} → {plan.target.label}：{label}")
        if mode_lines:
            detail += "\n本次特效处理：\n" + "\n".join(mode_lines[:12])
            if len(mode_lines) > 12:
                detail += f"\n  · …另有 {len(mode_lines) - 12} 项"
        fast_plans = [p for p in batch.plans
                      if p.mode == swapper.MODE_ALIAS]
        if fast_plans:
            detail += (f"\n快速模式（模型指向）：{len(fast_plans)} 项，"
                       "只修改数据表里的模型引用，不复制模型文件。")
        file_reasons = list(dict.fromkeys(
            p.mode_reason for p in batch.plans
            if p.mode == swapper.MODE_FILE and p.mode_reason))
        if file_reasons:
            detail += ("\n以下项按文件替换执行："
                       + "；".join(file_reasons[:3]))
        warnings = list(dict.fromkeys(
            warning for p in batch.plans for warning in p.warnings))
        if warnings:
            detail += "\n" + "\n".join(warnings[:4])

        if any(p.effect_mode == swapper.EFFECT_MODE_PERSISTENT
               for p in batch.plans):
            detail += ("\n常驻饰品只写模型自带的 EffectModel，不改 "
                       "actioneffect.xml；不依赖外观武技书，但特效常驻、"
                       "不跟战斗动作走，且仅本机可见。")
            no_model_effect = [
                p.target.label for p in batch.plans
                if p.effect_mode == swapper.EFFECT_MODE_PERSISTENT
                and p.target is not None
                and p.target.action_effects and not p.target.model_effect]
            if no_model_effect:
                detail += ("\n以下目标只有卡牌动作特效、没有模型自带特效，"
                           "常驻模式无法移植：" + "、".join(no_model_effect[:4]))
                if len(no_model_effect) > 4:
                    detail += " 等"
            effect_unresolved = list(dict.fromkeys(
                msg for p in batch.plans for msg in p.unresolved
                if "无法附加特效" in msg))
            if effect_unresolved:
                detail += ("\n以下目标模型不是 composite 结构，"
                           "常驻特效无法附加（外观仍会替换）：\n  · "
                           + "\n  · ".join(effect_unresolved[:4]))
                if len(effect_unresolved) > 4:
                    detail += "\n  · …"

        if style_plans:
            style_labels = "、".join(dict.fromkeys(
                p.style_label or p.style_id for p in style_plans
                if p.style_label or p.style_id))
            applied_effects = max(
                (sum(len(patch.get("originals") or {})
                     for patch in p.effect_patches)
                 for p in style_plans if p.effect_patches), default=0)
            detail += (f"\n整套外观武技：{style_labels}；本次共匹配 "
                       f"{applied_effects} 处特效块 / 动作配置"
                       "（已经替换过的会自动跳过）。\n"
                       "替换只影响本机客户端，其他玩家 / NPC 使用同一招式时"
                       "也会看到新特效。")
            missing_style = [
                p.original.label for p in style_plans
                if p.original is not None and not p.style_id]
            if missing_style:
                detail += ("\n以下项没有外观武技映射，只会替换外观、"
                           "不会改变技能特效：\n  · "
                           + "\n  · ".join(missing_style[:4]))
                if len(missing_style) > 4:
                    detail += "\n  · …"

        if any(p.effect_mode == swapper.EFFECT_MODE_CARD for p in batch.plans):
            detail += ("\n跟随卡牌动作会同步处理 card<ID> 动作特效；"
                       "若依赖外观武技书，请先在游戏内启用对应武技。")

        stale_effects = [
            p.original.label for p in batch.plans
            if p.original is not None and p.original.action_effects
            and p.effect_mode != swapper.EFFECT_MODE_CARD]
        if stale_effects:
            detail += ("\n注意：以下当前物品已有 card<ID> 动作特效，"
                       "非卡牌模式不会删除它：\n  · "
                       + "\n  · ".join(stale_effects[:4]))
            if len(stale_effects) > 4:
                detail += "\n  · …"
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

        for package in batch.packages:
            self._close_archive_package(package)
        self._close_archive_package(overlay.overlay_path(catalog.res_dir))
        backup_holder: dict[str, list[str]] = {"names": []}
        self.status.start_progress(self._cancel)
        self.show_loading("正在写入优先加载覆盖层…")

        def work(progress):
            return swapper.apply_batch(
                catalog, batch, progress=progress, backup=True,
                on_backup=lambda p: backup_holder["names"].append(p.name))

        def done(result):
            self.hide_loading()
            applied, log = result
            total = sum(n for _plan, n in applied)
            self.status.stop_progress(
                f"替换完成（{len(applied)} 项 / {total} 个资源）")
            if applied:
                entries = [(plan.original, plan.target, n, plan.replacements,
                            plan.effect_patches, plan.effect_mode,
                            plan.model_patches, plan.mode)
                           for plan, n in applied
                           if plan.original is not None and plan.target is not None]
                entry_packages = []
                for plan, _n in applied:
                    if plan.original is None or plan.target is None:
                        continue
                    names = {p.name for p in plan.packages}
                    for pkg, _dst, _src, _data in plan.additions:
                        names.add(Path(pkg).name)
                    entry_packages.append(sorted(names))
                self.history.add_batch(
                    catalog.res_dir, entries,
                    backup=";".join(backup_holder["names"]),
                    packages=[p.name for p in batch.packages],
                    entry_packages=entry_packages,
                    gender=self._gender_key())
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
                    text=f"完成 {len(applied)} 项，共 {total} 个资源")
            else:
                self.action_info.configure(text="没有可替换的资源")
            messagebox.showinfo("替换完成",
                                "\n".join(log[:24]) or "没有可替换的资源。",
                                parent=self)
            # 模型指向会改数据表；重新加载后，紧接着的文件替换/恢复才会
            # 使用新的模型路径，而不是启动时缓存的旧路径。
            if any(plan.mode == swapper.MODE_ALIAS for plan, _n in applied):
                self.action_info.configure(text="模型指向已写入，正在重新加载数据…")
                self.load_data()

        self._task = BackgroundTask(self, work, on_done=done, on_error=self._error,
                                    on_progress=self.status.update_progress).start()

    # ------------------------------------------------------------- 还原
    def restore(self) -> None:
        """打开“恢复到最初状态”窗口：原始备份 + 优先加载覆盖层。"""
        if self._is_busy():
            messagebox.showinfo(
                "正在处理", "上一个操作尚未完成，请稍候。", parent=self)
            return
        res = self.res_var.get().strip()
        if not res:
            messagebox.showinfo("提示", "请先选择游戏 res 目录。", parent=self)
            return
        res_dir = Path(res)
        groups = backup_util.restore_groups(res_dir)
        overlay_records = [
            record for record in self.history.current_records(res_dir)
            if record.mode == overlay.MODE]
        if not groups and not overlay_records and not overlay.is_active(res_dir):
            messagebox.showinfo(
                "没有可恢复的修改",
                "未找到原始备份，也没有优先加载覆盖层。\n"
                "本工具的新版换装只写覆盖包，原始资源包不会被修改。",
                parent=self)
            return
        if not self._require_game_closed():
            return
        self._open_restore_window(groups, overlay_records)

    @staticmethod
    def _norm_dst(name: str) -> str:
        return (name or "").replace("/", "\\").lower()

    def _affected_source_keys(self, res_dir: Path,
                              packages: list[Path]) -> set[str]:
        return recover.affected_source_keys(
            res_dir, self.history.records(res_dir), packages)

    def _outside_record(self, res_dir: Path, rec: SwapRecord,
                        packages: list[Path]) -> SwapRecord | None:
        return recover.outside_record(res_dir, rec, packages)

    def _dst_names_for_packages(self, res_dir: Path,
                                packages: list[Path]) -> set[str]:
        return recover.dst_names_for_packages(
            res_dir, self.history.records(res_dir), packages)

    def _open_restore_window(self, groups: list[backup_util.RestoreGroup],
                             overlay_records: list[SwapRecord] | None = None) -> None:
        overlay_records = list(overlay_records or [])
        c = self.theme.colors
        px = self.theme.px
        res_dir = Path(self.res_var.get().strip())
        win = tk.Toplevel(self)
        win.title("恢复到最初状态")
        win.configure(bg=c["bg"])
        win.transient(self.winfo_toplevel())
        win.minsize(px(980), px(460))
        self.update_idletasks()
        root = self.winfo_toplevel()
        width, height = px(1040), px(540)
        x = root.winfo_rootx() + max(0, (root.winfo_width() - width) // 2)
        y = root.winfo_rooty() + max(0, (root.winfo_height() - height) // 2)
        win.geometry(f"{width}x{height}+{x}+{y}")

        card = tk.Frame(win, bg=c["surface"], highlightthickness=1,
                        highlightbackground=c["border"])
        card.pack(fill="both", expand=True, padx=px(14), pady=px(14))
        pad = tk.Frame(card, bg=c["surface"])
        pad.pack(fill="both", expand=True, padx=px(14), pady=px(12))

        tk.Label(pad, text="恢复到最初状态", bg=c["surface"], fg=c["ink"],
                 font=self.theme.font_bold, anchor="w").pack(fill="x")
        info = tk.Label(
            pad, text="", bg=c["surface"], fg=c["muted"],
            font=self.theme.font_small, anchor="w")
        info.pack(fill="x", pady=(px(4), px(8)))

        overlay_bar = tk.Frame(pad, bg=c["surface"])
        if overlay_records or overlay.is_active(res_dir):
            overlay_bar.pack(fill="x", pady=(0, px(8)))
            try:
                overlay_text = overlay.describe(res_dir)
            except overlay.OverlayError:
                overlay_text = "覆盖包损坏"
            tk.Label(
                overlay_bar,
                text=(f"优先加载覆盖层：{len(overlay_records)} 条换装记录，"
                      f"{overlay_text}；原始资源包未被修改。"),
                bg=c["surface"], fg=c["accent"],
                font=self.theme.font_small, anchor="w").pack(
                    side="left", fill="x", expand=True)
            RoundButton(overlay_bar, self.theme, "撤销覆盖层",
                        variant="danger",
                        command=lambda: do_restore_overlay()).pack(
                            side="right", padx=(px(8), 0))

        body = tk.Frame(pad, bg=c["surface"])
        body.pack(fill="both", expand=True)
        columns = ("category", "packages", "status", "time", "size", "affected")
        tree = ttk.Treeview(body, columns=columns, show="headings",
                            selectmode="extended")
        restore_table = AdaptiveColumns(tree, self.theme, (
            TableColumn("category", "类别", 90, adaptive=True, weight=1),
            TableColumn("packages", "资源包", 270, adaptive=True, weight=4),
            TableColumn("status", "原始备份状态", 110),
            TableColumn("time", "备份时间", 145,
                        sample="2012-07-31 06:56:35"),
            TableColumn("size", "大小", 80, sample="999.9 MB"),
            TableColumn("affected", "会影响", 90, sample="999 项"),
        ))
        tree.tag_configure("stale", foreground=c["danger"])
        tree.tag_configure("unknown", foreground=c["muted"])
        sb = ttk.Scrollbar(body, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)

        ids: dict[str, backup_util.RestoreGroup] = {}

        def refresh() -> None:
            previous = set(tree.selection())
            restore_table.clear()
            ids.clear()
            current = self.history.current_records(res_dir)
            for group in groups:
                keys = self._affected_source_keys(res_dir, group.packages)
                recs = [rec for rec in current if rec.source_key in keys]
                iid = restore_table.insert("", "end", values=(
                    group.label,
                    "、".join(package.name for package in group.packages),
                    group.state_label,
                    group.time_text,
                    human_size(group.size),
                    f"{len(recs)} 项" if recs else "-",
                ))
                ids[iid] = group
                if group.state == "stale":
                    tree.item(iid, tags=("stale",))
                elif group.state == "unknown":
                    tree.item(iid, tags=("unknown",))
                if iid in previous:
                    tree.selection_add(iid)
            total_packages = sum(len(group.packages) for group in groups)
            info.configure(
                text=f"逻辑类别 {len(groups)} 个　·　资源包 {total_packages} 个"
                     "　·　只显示原始备份（orig_bak）")

        refresh()
        if tree.get_children() and not tree.selection():
            first = tree.get_children()[0]
            tree.selection_set(first)
            tree.focus(first)

        def do_restore_overlay(records: list[SwapRecord] | None = None) -> None:
            records = list(records if records is not None else overlay_records)
            if not overlay.is_active(res_dir) and not records:
                messagebox.showinfo("提示", "当前没有优先加载覆盖层。", parent=win)
                return
            if not self._require_game_closed(parent=win):
                return
            lines = "\n".join(
                f"  · {rec.source_label or rec.source_key} → "
                f"{rec.target_label or rec.target_key}"
                for rec in records[:8])
            if len(records) > 8:
                lines += f"\n  · …另有 {len(records) - 8} 项"
            if not messagebox.askyesno(
                    "撤销覆盖层",
                    "将删除 res\\lypack_override.package，并从 packages.ini "
                    "移除优先加载项。\n"
                    "原始资源包（obj_char_g / ini 等）不会被修改，"
                    "所有覆盖外观会立即回到原始状态。\n\n"
                    f"会清除以下 {len(records)} 条换装记录：\n"
                    f"{lines or '  （没有对应记录，仅清理覆盖层文件）'}\n\n"
                    "是否继续？", parent=win, icon="warning"):
                return
            self._close_archive_package(overlay.overlay_path(res_dir))
            self.status.start_progress(self._cancel)
            loader = LoadingOverlay(win, self.theme)
            loader.show("正在撤销优先加载覆盖层…")

            def work(progress):
                return overlay.remove_all(res_dir)

            def done(_changed) -> None:
                loader.hide()
                for rec in records:
                    self.history.remove(res_dir, rec.source_key)
                self._refresh_history()
                overlay_bar.pack_forget()
                refresh()
                self.status.stop_progress("覆盖层已撤销")
                messagebox.showinfo(
                    "撤销完成",
                    "已删除覆盖包并恢复 packages.ini；原始资源包未修改。",
                    parent=win)

            def error(exc: Exception, tb: str) -> None:
                loader.hide()
                self._error(exc, tb)

            self._task = BackgroundTask(
                win, work, on_done=done, on_error=error,
                on_progress=self.status.update_progress).start()

        def selected_groups() -> list[backup_util.RestoreGroup]:
            return [ids[iid] for iid in tree.selection() if iid in ids]

        def do_rebase(selected: list[backup_util.RestoreGroup] | None = None) -> None:
            selected = selected or selected_groups()
            if not selected:
                messagebox.showinfo("提示", "请先选择要重建基线的类别。", parent=win)
                return
            packages = [package for group in selected for package in group.packages]
            listed = "\n".join(f"  · {package.name}" for package in packages[:8])
            if not self._require_game_closed(parent=win):
                return
            if not messagebox.askyesno(
                    "重建原始基线",
                    "将把当前资源包作为新的“最初状态”：\n"
                    f"{listed}\n\n"
                    "旧原始备份会被删除；当前已应用的换装记录会标记为"
                    "“待重新应用”。\n"
                    "如果当前外观仍然是换装后的状态，它会被当成新的初始外观。\n\n"
                    "是否继续？", parent=win, icon="warning"):
                return
            for package in packages:
                self._close_archive_package(package)
            self.status.start_progress(self._cancel)
            loader = LoadingOverlay(win, self.theme)
            loader.show("正在重建原始基线…")

            def work(progress):
                for index, package in enumerate(packages, 1):
                    progress.stage(f"正在重建基线：{package.name}")
                    backup_util.rebase_original(package)
                    progress(index, len(packages), package.name)
                return packages

            def done(result) -> None:
                loader.hide()
                self.status.stop_progress("原始基线已重建")
                self.history.mark_pending_for_packages(
                    res_dir, [p.name for p in result],
                    reason="游戏资源更新后重建基线")
                self._refresh_history()
                refresh()
                messagebox.showinfo(
                    "重建完成",
                    f"已重建 {len(result)} 个原始基线。\n"
                    "相关换装记录已标记为“待重新应用”。",
                    parent=win)

            def error(exc: Exception, tb: str) -> None:
                loader.hide()
                self._error(exc, tb)

            self._task = BackgroundTask(
                win, work, on_done=done, on_error=error,
                on_progress=self.status.update_progress).start()

        def do_restore(selected: list[backup_util.RestoreGroup] | None = None) -> None:
            selected = selected or selected_groups()
            if not selected:
                messagebox.showinfo("提示", "请先选择要恢复的类别。", parent=win)
                return
            stale = [group.label for group in selected if group.state == "stale"]
            if stale:
                messagebox.showwarning(
                    "原始备份已过期",
                    "以下类别的原始备份来自旧游戏版本，不能直接恢复：\n"
                    + "、".join(stale)
                    + "\n\n请先选择“重建基线”，再重新换装。",
                    parent=win)
                return
            if not self._require_game_closed(parent=win):
                return
            packages = [package for group in selected for package in group.packages]
            affected_keys = self._affected_source_keys(res_dir, packages)
            current_records = self.history.current_records(res_dir)
            records = [rec for rec in current_records
                       if rec.source_key in affected_keys]
            dst_names = self._dst_names_for_packages(res_dir, packages)
            # 恢复某个包后，同一装备可能还有 ini.package 里的关联特效；
            # 这些条目不在本次恢复范围内，需要单独按记录回滚，否则记录
            # 删除后仍会留下无法追踪的修改。
            revert_records: list[SwapRecord] = []
            for rec in records:
                outside = self._outside_record(res_dir, rec, packages)
                if outside is None:
                    continue
                conflicts = recover.find_conflicts(outside, current_records)
                if conflicts:
                    lines = []
                    for other, names in conflicts[:6]:
                        shown = "、".join(names[:3])
                        if len(names) > 3:
                            shown += " 等"
                        lines.append(
                            f"  · {other.source_label or other.source_key}：{shown}")
                    if len(conflicts) > 6:
                        lines.append("  · …")
                    messagebox.showwarning(
                        "关联修改存在冲突",
                        "恢复这些类别时还需要回滚装备在其他包里的关联修改，"
                        "但以下记录的条目被其他换装占用：\n"
                        + "\n".join(lines) +
                        "\n\n继续恢复会破坏这些装备的外观，已停止操作。\n"
                        "请先恢复对应记录，再重试。", parent=win)
                    return
                revert_records.append(outside)
            affected = "\n".join(
                f"  · {rec.source_label or rec.source_key} → "
                f"{rec.target_label or rec.target_key}"
                for rec in records[:8])
            if len(records) > 8:
                affected += f"\n  · …另有 {len(records) - 8} 项"
            if not affected:
                affected = "  （没有需要同步删除的换装记录）"
            unknown = [group.label for group in selected
                       if group.state == "unknown"]
            warning = ""
            if unknown:
                warning = ("\n注意：以下类别的原始备份没有版本元数据，"
                           "无法确认是否匹配当前客户端：\n  "
                           + "、".join(unknown) + "\n")
            if not messagebox.askyesno(
                    "确认恢复",
                    f"将把以下类别恢复为最初状态：\n"
                    + "\n".join(f"  · {group.label}："
                                 + "、".join(p.name for p in group.packages)
                                 for group in selected)
                    + f"\n\n会撤销以下已替换外观：\n{affected}\n"
                    + warning
                    + "\n恢复前会把当前文件覆盖保存为 <包名>.restore_bak。\n"
                    "这些装备的换装记录会同步删除；如果它还修改了其他包"
                    "（例如外观特效），会一并回滚。\n"
                    "其他类别不受影响。\n\n"
                    "是否继续？", parent=win, icon="warning"):
                return
            close_packages = list(packages)
            for rec in revert_records:
                for name in recover.entry_names(rec):
                    hit = find_asset_exact(res_dir, name)
                    if hit is None:
                        continue
                    package = Path(hit[0])
                    if package not in close_packages:
                        close_packages.append(package)
            for package in close_packages:
                self._close_archive_package(package)
            self.status.start_progress(self._cancel)
            loader = LoadingOverlay(win, self.theme)
            loader.show("正在恢复原始资源包…")

            def work(progress):
                safeties = backup_util.restore_originals(
                    packages, progress=progress,
                    should_cancel=getattr(progress, "cancelled", None))
                clear_asset_index(res_dir)
                failed: list[str] = []
                errors: list[str] = []
                for index, rec in enumerate(revert_records, 1):
                    label = rec.source_label or rec.source_key
                    progress.stage(f"正在回滚关联修改：{label}")
                    try:
                        recover.restore_record_in_res(
                            res_dir, rec, progress=progress)
                    except (recover.RecoverError, OSError) as exc:
                        failed.append(rec.source_key)
                        errors.append(f"{label}：{exc}")
                    progress(index, len(revert_records), label)
                return safeties, failed, errors

            def done(result) -> None:
                loader.hide()
                safeties, failed, errors = result
                self.status.stop_progress(
                    f"已恢复 {len(packages)} 个资源包")
                clear_asset_index(res_dir)
                failed_keys = set(failed)
                success_keys = affected_keys - failed_keys
                for key in success_keys:
                    self.history.remove(res_dir, key)
                # 关联修改回滚失败的记录不能整条删除，只按包裁剪，
                # 保证记录仍能反映其余仍然生效的修改。
                dropped = 0
                if failed_keys:
                    dropped = self.history.drop_replacements(
                        res_dir,
                        lambda dst: self._norm_dst(dst) in dst_names,
                        status="active")
                self._refresh_history()
                refresh()
                extra = (f"\n已保存还原前安全快照："
                         + "、".join(path.name for path in safeties)
                         if safeties else "")
                failed_note = ""
                if errors:
                    failed_note = ("\n以下记录的关联修改未能回滚，已保留记录：\n"
                                   + "\n".join(f"  · {line}"
                                               for line in errors[:6]))
                messagebox.showinfo(
                    "恢复完成",
                    f"已恢复 {len(packages)} 个资源包到最初状态。\n"
                    f"同步取消 {len(success_keys)} 件装备的换装记录"
                    + (f"，裁剪 {dropped} 个残留条目" if dropped else "")
                    + f"。{extra}{failed_note}",
                    parent=win)

            def error(exc: Exception, tb: str) -> None:
                loader.hide()
                self._error(exc, tb)

            self._task = BackgroundTask(
                win, work, on_done=done, on_error=error,
                on_progress=self.status.update_progress).start()

        def do_cleanup() -> None:
            try:
                paths = list(res_dir.glob("*.bak_*"))
            except OSError:
                paths = []
            total = 0
            for path in paths:
                try:
                    total += path.stat().st_size
                except OSError:
                    continue
            if not paths:
                messagebox.showinfo("清理旧版快照", "没有旧版快照文件。",
                                    parent=win)
                return
            if not messagebox.askyesno(
                    "清理旧版快照",
                    f"将删除 {len(paths)} 份旧版滚动快照，"
                    f"约 {human_size(total)}。\n"
                    "原始备份 orig_bak 和 restore_bak 不会被删除。\n\n"
                    "是否继续？", parent=win, icon="warning"):
                return
            removed, freed = backup_util.cleanup_old_snapshots(res_dir)
            messagebox.showinfo(
                "清理完成",
                f"已删除 {removed} 份旧版快照，释放 {human_size(freed)}。",
                parent=win)

        def select_all() -> None:
            tree.selection_set(tree.get_children())

        def open_folder() -> None:
            packages = [package for group in groups for package in group.packages]
            if not packages:
                return
            try:
                os.startfile(str(packages[0].parent))  # type: ignore[attr-defined]
            except (OSError, AttributeError) as exc:
                messagebox.showerror("打开失败", str(exc), parent=win)

        footer = tk.Frame(pad, bg=c["surface"])
        footer.pack(fill="x", pady=(px(10), 0))
        gap = px(8)
        RoundButton(footer, self.theme, "全选", variant="ghost",
                    command=select_all).pack(side="left")
        RoundButton(footer, self.theme, "重建基线", variant="ghost",
                    command=do_rebase).pack(side="left", padx=(gap, 0))
        RoundButton(footer, self.theme, "清理旧版快照", variant="ghost",
                    command=do_cleanup).pack(side="left", padx=(gap, 0))
        RoundButton(footer, self.theme, "打开备份目录", variant="ghost",
                    command=open_folder).pack(side="left", padx=(gap, 0))
        RoundButton(footer, self.theme, "关闭",
                    command=win.destroy).pack(side="right")
        RoundButton(footer, self.theme, "恢复选中", variant="primary",
                    command=do_restore).pack(side="right", padx=(gap, 10))
        RoundButton(footer, self.theme, "全部恢复", variant="primary",
                    command=lambda: do_restore(list(groups))).pack(
                        side="right", padx=(gap, 0))

        tk.Label(
            pad,
            text="提示：只显示原始备份；恢复会覆盖整包并按包同步换装记录。"
                 "还原前会覆盖保存 <包名>.restore_bak，用于撤销最近一次还原。",
            bg=c["surface"], fg=c["muted"], font=self.theme.font_small,
            anchor="w").pack(fill="x", pady=(px(8), 0))
        win.bind("<Escape>", lambda _e: win.destroy())
        win.focus_set()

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
        self.hide_loading()
        self.status.stop_progress("操作失败")
        messagebox.showerror("出错了", str(exc), parent=self)
