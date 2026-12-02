"""换装规划与批量写回。

数据读取 / 目录构建见 :mod:`ly.core.catalog`；单部件文件映射见
:mod:`ly.core.modelplan`。本模块只负责：
- 配对当前装备与目标装备的模型部件；
- 检查多组修改的目标条目冲突；
- 按目标包分组写回（每个包一次写入、一次备份）。

换装优先只改目标目录中**已经存在**的条目，不新增条目，保证按记录恢复能回到原样。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .catalog import (
    CATEGORY_ACCESSORY,
    CATEGORY_CLOTHING,
    CATEGORY_MOUNT,
    CATEGORY_OTHER,
    CATEGORY_WEAPON,
    DATA_FILES,
    DATA_PACKAGE_HINTS,
    DATA_SOURCE_PACKAGES,
    ICON_FIELDS,
    MODEL_FIELDS,
    OBJ_PACKAGE,
    OPTIONAL_DATA_FILES,
    REQUIRED_PACKAGES,
    SOURCE_PACKAGES,
    SUB_CARD_CLOTHING,
    ArtItem,
    Catalog,
    ModelPart,
    _find_entry,
    _norm_kind,
    extract_data_files,
    find_asset,
    load_catalog,
    parse_ini,
    parse_key_values,
    read_asset_bytes,
)
from . import appearance, backupmeta
from .backup import ensure_original, original_path
from .effectplan import (
    ACTION_EFFECT_PATH,
    apply_style_effects,
    swap_card_effect,
)
from .modelplan import plan_model_pair
from .pck import PckPackage, WriteEntry, rewrite_package
from .respaths import (
    clear_asset_index,
    decode_text,
    find_asset_exact,
    norm_rel,
    read_asset,
)

# 特效移植方式：
# - card：连 actioneffect.xml 的 card<ID> 一起改写，需要游戏内启用对应外观武技；
# - persistent：只写模型自带的 EffectModel，不依赖武技书，但特效常驻、仅本机可见；
# - style：把整套外观武技的默认技能特效替换成外观特效，仅本机可见。
EFFECT_MODE_CARD = "card"
EFFECT_MODE_PERSISTENT = "persistent"
EFFECT_MODE_STYLE = "style"


# --------------------------------------------------------------------------- #
# 执行替换
# --------------------------------------------------------------------------- #
@dataclass
class SwapPlan:
    package: Path
    replacements: list[tuple[str, str]]  # (目标条目名, 来源条目名)
    payloads: dict[str, bytes] = field(default_factory=dict)  # 需要重写的内容
    # 目标包中不存在、需要新增的条目：(目标包, 目标名, 来源名, 内容)
    additions: list[tuple[Path, str, str, bytes]] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    original: ArtItem | None = None
    target: ArtItem | None = None
    # 本次计划实际会写入的资源包（模型包、图标包、ini 特效包等）。
    packages: list[Path] = field(default_factory=list)
    # “整套外观武技”模式：风格 ID / 显示名与可回滚的原始默认特效块。
    style_id: str = ""
    style_label: str = ""
    effect_patches: list[dict] = field(default_factory=list)
    # 本计划实际使用的特效模式（card / persistent / style），供记录与重新应用。
    effect_mode: str = EFFECT_MODE_CARD


@dataclass
class BatchPlan:
    """一次确认中要执行的多组替换。"""

    package: Path
    plans: list[SwapPlan] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)

    @property
    def pairs(self) -> list[tuple[ArtItem, ArtItem]]:
        return [(p.original, p.target) for p in self.plans
                if p.original is not None and p.target is not None]

    @property
    def packages(self) -> list[Path]:
        seen: list[Path] = []
        for plan in self.plans:
            for package in (plan.packages or [plan.package]):
                if package not in seen:
                    seen.append(package)
        return seen

    @property
    def style_ids(self) -> list[str]:
        """本批实际应用的外观风格 ID（去重，保持顺序）。"""
        return list(dict.fromkeys(
            plan.style_id for plan in self.plans if plan.style_id))


def merge_style_patches(plan: SwapPlan, old_patches: list[dict]) -> None:
    """把同一风格旧记录里的原始块并入新计划。

    风格第一次应用时可能只认识部分技能块；后续补充映射后再次应用，新计划
    只会看到“还没替换过”的块。合并旧记录后，新记录才能完整回滚整套风格。
    """
    if not plan.style_id or not plan.effect_patches or not old_patches:
        return
    current = plan.effect_patches[0]
    originals = dict(current.get("originals") or {})
    for patch in old_patches:
        if not isinstance(patch, dict):
            continue
        if str(patch.get("style", "")) != plan.style_id:
            continue
        for name, block in (patch.get("originals") or {}).items():
            originals.setdefault(str(name), str(block))
    current["originals"] = originals


def _pick_gender(original: ArtItem, target: ArtItem,
                 gender: str | None) -> str:
    candidates = [gender] if gender else ["female", "male"]
    for candidate in candidates:
        if candidate and original.models_for(candidate) and target.models_for(candidate):
            return candidate
    return gender or "female"


def _paired_models(original: ArtItem, target: ArtItem,
                   gender: str,
                   part_scope: str = "all") -> list[tuple[str, str, str]]:
    """返回 [(kind, 要改写的模型, 提供新外观的模型)]，按部件类型配对。

    ``part_scope`` 只对风物志服装生效：
    - ``body``：只替换衣/裤/鞋；
    - ``head``：只替换头部；
    - ``all``：全部部件。
    """
    def collect(item: ArtItem) -> list[tuple[str, str]]:
        rows = []
        for part in item.parts:
            path = part.male if gender == "male" else part.female
            if path:
                rows.append((_norm_kind(part.kind), path))
        if not rows:
            rows = [("", path) for path in item.models_for(gender)]
        return rows

    src_rows = collect(original)
    dst_rows = collect(target)
    if part_scope == "body":
        allowed = {"cloth", "pants", "shoes"}
        src_rows = [row for row in src_rows if row[0] in allowed]
        dst_rows = [row for row in dst_rows if row[0] in allowed]
    elif part_scope == "head":
        src_rows = [row for row in src_rows if row[0] == "hat"]
        dst_rows = [row for row in dst_rows if row[0] == "hat"]

    pairs: list[tuple[str, str, str]] = []
    used: set[int] = set()
    for kind, src in src_rows:
        idx = next((i for i, (k, _) in enumerate(dst_rows)
                    if i not in used and k == kind), None)
        # 只有“两边都是单部件”时才允许跨 kind 配对（兼容旧数据）。
        # 风物志服装的部件数不一致时（例如目标没有头部），绝不能拿裤子去顶帽子，
        # 否则会把当前帽子写成目标裤子的模型。缺失部件保持当前外观。
        if idx is None and len(src_rows) == 1 and len(dst_rows) == 1:
            idx = 0
        if idx is not None:
            used.add(idx)
            # dst = 当前装备（被改写），src = 目标装备（提供新外观）
            pairs.append((kind, src, dst_rows[idx][1]))
    return pairs


def _gender_label(gender: str | None) -> str:
    return "男" if gender == "male" else "女"


def _missing_model_message(item: ArtItem, gender: str | None) -> str:
    """条目没有可用模型时返回面向用户的说明，有模型时返回空串。

    真实客户端里存在只保留卡图、模型字段指向已删除资源的旧条目
    （例如 card.ini 的 墨子剑鞘 -> sword_card_039，资源包里没有该文件）。
    这类条目仍可浏览，但换装规划会得到空计划，界面最终只显示
    “没有可替换的资源”，用户无法判断是工具问题还是资源缺失。
    """
    if item.category == CATEGORY_CLOTHING and gender:
        available = bool(item.models_for(gender))
    else:
        available = item.has_model
    if available:
        return ""
    refs = list(dict.fromkeys(ref for ref in item.missing_models if ref))
    if refs:
        shown = "、".join(refs[:3])
        if len(refs) > 3:
            shown += " 等"
        return (f"「{item.label}」在当前客户端中找不到模型：{shown}。\n"
                "该条目无法参与替换，请确认游戏资源是否完整。")
    return (f"「{item.label}」在当前客户端中没有可用模型"
            "（模型字段为空或无法解析），无法参与替换。")


def validate_pair(original: ArtItem, target: ArtItem,
                  gender: str | None = None) -> str:
    """检查一组“当前物品 -> 目标外观”是否允许替换，返回空串表示通过。

    规则来自实测数据：
    - 身份装是整身模型（Suit），风物志服装是衣/帽/裤/鞋分部件，两者不能互转；
    - 风物志武器必须同 ItemType（单剑不能换成双剑）；
    - 坐骑只开放战马，战马之间可以互换；
    - 服装必须支持当前选择的性别。
    """
    if original.category != target.category:
        return "只能替换同一类型：服装→服装、武器→武器、坐骑→坐骑、饰品→饰品。"
    if original.category == CATEGORY_CLOTHING:
        if original.subcategory != target.subcategory:
            return ("身份装与风物志服装结构不同，不能互相替换。\n"
                    "身份装是一整身模型，风物志服装由衣/帽/裤/鞋多个部件组成，"
                    "互相替换只会改到其中一部分。")
        if gender:
            for item in (original, target):
                if not item.supports_gender(gender):
                    return (f"「{item.label}」不支持{_gender_label(gender)}性外观，"
                            "只能替换相同性别的服装。")
    elif original.category == CATEGORY_WEAPON:
        if original.detail_type != target.detail_type:
            left = original.detail_type or "未知武器"
            right = target.detail_type or "未知武器"
            return f"武器类型不同：{left} 不能替换 {right}。"
    elif original.category == CATEGORY_MOUNT:
        if original.subcategory != target.subcategory:
            return "坐骑只支持战马之间替换。"
    elif original.category == CATEGORY_ACCESSORY:
        if original.subcategory != target.subcategory:
            return "饰品只支持风物志饰品之间替换。"
        if original.detail_type != target.detail_type:
            left = original.detail_type or "未知部位"
            right = target.detail_type or "未知部位"
            return f"饰品部位不同：{left} 不能替换 {right}。"
    elif original.category != CATEGORY_OTHER:
        return "当前分类不支持换装。"
    # 分类 / 性别 / 武器类型都通过后，再确认两边真的有可替换的模型。
    # 旧条目可能只有卡图，模型指向已删除的资源（如 墨子剑鞘 -> sword_card_039）。
    for item in (original, target):
        message = _missing_model_message(item, gender)
        if message:
            return message
    return ""


def _card_id(item: ArtItem) -> str:
    qname = (item.qname or "").strip()
    return qname if item.key.startswith("card:") and qname.isdigit() else ""


def _plan_action_effect(
    res: Path, original: ArtItem, target: ArtItem
) -> tuple[str, bytes, Path] | None:
    """把来源卡牌的 ``card<ID>`` 动作特效复制到当前卡牌。"""
    source_id = _card_id(target)
    dest_id = _card_id(original)
    if not source_id or not dest_id or source_id == dest_id:
        return None
    hit = find_asset_exact(res, ACTION_EFFECT_PATH)
    if hit is None:
        return None
    data = read_asset(res, ACTION_EFFECT_PATH)
    if not data:
        return None
    text, changed = swap_card_effect(
        decode_text(data), source_id, dest_id)
    if not changed:
        return None
    return ACTION_EFFECT_PATH, text.encode("utf-8"), Path(hit[0])


def plan_swap(catalog: Catalog, original: ArtItem, target: ArtItem,
              *, gender: str | None = None,
              part_scope: str = "all",
              effect_mode: str = EFFECT_MODE_CARD) -> SwapPlan:
    """计算把 original 的外观替换为 target 所需的条目映射。

    ``effect_mode`` 只影响动作特效（``actioneffect.xml``）：
    - ``card``：保持旧行为，把 ``card<来源ID>`` 复制成 ``card<目标ID>``；
      需要游戏内启用对应外观武技才会播放。
    - ``persistent``：不改动作特效，只保留模型自带的 ``EffectModel``；
      穿上饰品就会显示，不依赖武技书，但特效常驻、不跟战斗动作走。
    - ``style``：把整套外观武技的默认技能特效替换成外观特效；
      不复制 ``card<ID>``，仅本机客户端可见。
    """
    res = catalog.res_dir
    chosen = _pick_gender(original, target, gender)
    scope = (part_scope
             if original.subcategory == SUB_CARD_CLOTHING
             and target.subcategory == SUB_CARD_CLOTHING else "all")
    replacements: list[tuple[str, str]] = []
    payloads: dict[str, bytes] = {}
    additions: list[tuple[Path, str, str, bytes]] = []
    unresolved: list[str] = []
    package: Path | None = None
    packages: list[Path] = []
    style_id = ""
    style_label = ""
    style: appearance.AppearanceStyle | None = None
    effect_patches: list[dict] = []
    same_item = original.key == target.key
    if effect_mode == EFFECT_MODE_STYLE:
        style_id = (appearance.style_for_item_key(original.key, res)
                    or appearance.style_for_item_key(target.key, res))
        if style_id:
            style = appearance.get_style(style_id, res)
            style_label = appearance.style_label(style_id, res)
        if not style_id or style is None or not style.effects:
            unresolved.append(
                f"「{original.label} → {target.label}」没有已知外观武技映射，"
                "无法应用“整套外观武技”。")

    # 整套外观模式允许“当前物品 → 同一物品”，只应用技能特效、不改模型。
    model_pairs = [] if same_item else _paired_models(original, target, chosen,
                                                      scope)
    for kind, dst_model, src_model in model_pairs:
        file_plan = plan_model_pair(res, dst_model, src_model, kind=kind)
        if file_plan is None:
            # 资源包索引里找不到时保留一条直接映射，让界面能提示“跳过”，
            # 同时兼容旧测试 / 手工构造的 ArtItem。
            unresolved.append(f"资源包中找不到模型：{dst_model} -> {src_model}")
            replacements.append((dst_model, src_model))
            continue
        package = package or file_plan.package
        if file_plan.package not in packages:
            packages.append(file_plan.package)
        replacements.extend(file_plan.replacements)
        payloads.update(file_plan.payloads)
        for add_dst, add_src, data in file_plan.additions:
            additions.append((file_plan.package, add_dst, add_src, data))
            # 记录 / 冲突检查也要看到新增条目
            replacements.append((add_dst, add_src))
        unresolved.extend(file_plan.unresolved)

    # 图标只在“和模型同一个包”时替换，避免为了一个图标重写 1GB 的 icon.package。
    if original.icon and target.icon and original.icon != target.icon:
        dest_hit = find_asset_exact(res, original.icon)
        if dest_hit is not None:
            dest_pkg = Path(dest_hit[0])
            # 只有图标和模型在同一个包时才顺带替换。真实图标在 580MB 的
            # icon.package 里，单独为一张图标重写整包不划算。
            if package is not None and dest_pkg == package:
                replacements.append((original.icon, target.icon))
                if dest_pkg not in packages:
                    packages.append(dest_pkg)

    # 动作特效：
    # - “常驻饰品”刻意跳过，只保留模型自带 EffectModel；
    # - “整套外观武技”替换默认技能特效，不复制 card<ID>；
    # - 其它模式沿用卡牌动作特效的复制/清理。
    if effect_mode == EFFECT_MODE_STYLE and style is not None:
        hit = find_asset_exact(res, ACTION_EFFECT_PATH)
        if hit is None:
            unresolved.append(
                f"资源包中找不到 {ACTION_EFFECT_PATH}，无法应用整套外观武技。")
        else:
            data = read_asset(res, ACTION_EFFECT_PATH)
            if data is None:
                unresolved.append(
                    f"无法读取 {ACTION_EFFECT_PATH}，无法应用整套外观武技。")
            else:
                text, changed, originals = apply_style_effects(
                    decode_text(data), style_id, style=style)
                if changed:
                    effect_pkg = Path(hit[0])
                    replacements.append(
                        (ACTION_EFFECT_PATH, f"style:{style_id}"))
                    payloads[norm_rel(ACTION_EFFECT_PATH)] = text.encode("utf-8")
                    if effect_pkg not in packages:
                        packages.append(effect_pkg)
                    effect_patches.append({
                        "path": ACTION_EFFECT_PATH,
                        "style": style_id,
                        "originals": originals,
                    })
                else:
                    unresolved.append(
                        f"外观武技「{style_label or style_id}」"
                        "没有可替换的默认特效块。")
    elif effect_mode != EFFECT_MODE_PERSISTENT:
        effect = _plan_action_effect(res, original, target)
        if effect is not None:
            effect_path, effect_data, effect_pkg = effect
            replacements.append((effect_path, f"card-effect:{target.qname}"))
            payloads[norm_rel(effect_path)] = effect_data
            if effect_pkg not in packages:
                packages.append(effect_pkg)

    seen: set[str] = set()
    deduped: list[tuple[str, str]] = []
    for dst, src in replacements:
        key = norm_rel(dst)
        if not key or key in seen:
            continue
        seen.add(key)
        deduped.append((dst, src))

    seen_add: set[str] = set()
    deduped_add: list[tuple[Path, str, str, bytes]] = []
    for pkg, dst, src, data in additions:
        key = norm_rel(dst)
        if not key or key in seen_add:
            continue
        seen_add.add(key)
        deduped_add.append((pkg, dst, src, data))

    return SwapPlan(package=package or (res / OBJ_PACKAGE),
                    replacements=deduped, payloads=payloads,
                    additions=deduped_add, unresolved=unresolved,
                    original=original, target=target,
                    packages=packages or [package or (res / OBJ_PACKAGE)],
                    style_id=style_id, style_label=style_label,
                    effect_patches=effect_patches, effect_mode=effect_mode)


def plan_batch(
    catalog: Catalog,
    pairs: list[tuple[ArtItem, ArtItem]],
    *,
    gender: str | None = None,
    part_scope: str = "all",
    effect_mode: str = EFFECT_MODE_CARD,
    effect_modes: list[str] | None = None,
) -> BatchPlan:
    """合并多组替换，并检查目标条目冲突。

    ``effect_modes`` 按 ``pairs`` 顺序给出每件装备的特效模式；缺省时统一使用
    ``effect_mode``，保持旧调用兼容。
    """
    accepted: list[SwapPlan] = []
    conflicts: list[str] = []
    owners: dict[str, tuple[int, str]] = {}

    for index, (original, target) in enumerate(pairs):
        error = validate_pair(original, target, gender)
        if error:
            conflicts.append(f"「{original.label} → {target.label}」{error}")
            continue
        mode = (effect_modes[index]
                if effect_modes and index < len(effect_modes) and effect_modes[index]
                else effect_mode)
        plan = plan_swap(catalog, original, target, gender=gender,
                         part_scope=part_scope, effect_mode=mode)
        claims: dict[str, str] = {}
        conflict = ""
        for dst, src in plan.replacements:
            dst_key, src_key = norm_rel(dst), norm_rel(src)
            if dst_key in claims and claims[dst_key] != src_key:
                conflict = (f"「{original.label} → {target.label}」内部有重复目标：{dst}")
                break
            claims[dst_key] = src_key
            owner = owners.get(dst_key)
            # 动作特效是整张 actioneffect.xml：同一批多项都基于同一份原文件
            # 生成新内容，最后只会保留一份。强制分次应用，避免静默丢特效。
            # 例外：同一套外观武技的多次应用生成的是同一份内容，可以放到一批里。
            if dst_key == norm_rel(ACTION_EFFECT_PATH) and owner is not None:
                same_style = (src_key.startswith("style:")
                              and src_key == owner[1])
                if not same_style:
                    other = accepted[owner[0]]
                    other_label = other.original.label if other.original else "另一项"
                    conflict = (f"「{original.label} → {target.label}」与"
                                f"「{other_label}」同一批都要修改动作特效，"
                                "请分次应用。")
                    break
            if owner is not None and owner[1] != src_key:
                other = accepted[owner[0]]
                other_label = other.original.label if other.original else "另一项"
                conflict = (f"「{original.label} → {target.label}」与"
                            f"「{other_label}」都要修改 {dst}，无法同时应用。")
                break
        if conflict:
            conflicts.append(conflict)
            continue
        index = len(accepted)
        accepted.append(plan)
        for dst_key, src_key in claims.items():
            owners[dst_key] = (index, src_key)

    package = accepted[0].package if accepted else catalog.res_dir / OBJ_PACKAGE
    return BatchPlan(package=package, plans=accepted, conflicts=conflicts)


def apply_batch(
    catalog: Catalog,
    batch: BatchPlan,
    *,
    progress: Callable[[int, int, str], None] | None = None,
    backup: bool = True,
    backup_keep: int = 5,
    on_backup: Callable[[Path], None] | None = None,
) -> tuple[list[tuple[SwapPlan, int]], list[str]]:
    """按目标包分组：每个包一次读取、一次写入、一次备份。"""
    res = catalog.res_dir
    log: list[str] = []
    if not batch.plans:
        return [], log

    groups: dict[Path, list[tuple[int, str, str, bytes | None]]] = {}
    additions: dict[Path, list[tuple[int, str, bytes]]] = {}
    for index, plan in enumerate(batch.plans):
        add_names = {norm_rel(dst) for _pkg, dst, _src, _data in plan.additions}
        for dst_name, src_name in plan.replacements:
            if norm_rel(dst_name) in add_names:
                continue
            hit = find_asset_exact(res, dst_name)
            if hit is None:
                log.append(f"跳过（包内不存在）：{dst_name}")
                continue
            payload = plan.payloads.get(norm_rel(dst_name))
            groups.setdefault(Path(hit[0]), []).append(
                (index, dst_name, src_name, payload))
        for pkg, dst_name, _src_name, data in plan.additions:
            additions.setdefault(Path(pkg), []).append((index, dst_name, data))

    package_paths = list(dict.fromkeys(list(groups) + list(additions)))
    if not package_paths:
        return [], log

    counts = [0] * len(batch.plans)
    total_groups = len(package_paths)
    for group_no, pkg_path in enumerate(package_paths, 1):
        if not pkg_path.is_file():
            log.append(f"跳过（资源包不存在）：{pkg_path.name}")
            continue
        pkg = PckPackage.open(pkg_path)
        try:
            entries_by_name = {
                norm_rel(e.name): e for e in pkg.entries
            }
            repl_map: dict[int, bytes] = {}
            for index, dst_name, src_name, payload in groups.get(pkg_path, []):
                entry = entries_by_name.get(norm_rel(dst_name))
                if entry is None:
                    log.append(f"跳过（包内不存在）：{dst_name}")
                    continue
                if payload is None:
                    payload = read_asset(res, src_name)
                if payload is None:
                    log.append(f"跳过（来源不存在）：{src_name}")
                    continue
                repl_map[entry.index] = payload
                counts[index] += 1

            add_entries: list[WriteEntry] = []
            added_names: set[str] = set()
            for index, dst_name, data in additions.get(pkg_path, []):
                key = norm_rel(dst_name)
                entry = entries_by_name.get(key)
                if entry is not None:
                    # 计划后被其他修改补上了，退化成替换，避免重名条目
                    repl_map[entry.index] = data
                elif key in added_names:
                    pass
                else:
                    added_names.add(key)
                    add_entries.append(WriteEntry(dst_name, data))
                counts[index] += 1

            if not repl_map and not add_entries:
                continue

            if backup:
                original = ensure_original(pkg_path)
                if original is not None:
                    log.append(f"已保存原始备份：{original.name}")
                # 不再为每次应用复制整包快照；只保留首次的 orig_bak。
                target = original or original_path(pkg_path)
                if target.is_file() and on_backup is not None:
                    on_backup(target)

            rewrite_package(pkg, repl_map, additions=add_entries,
                            level=6, progress=progress,
                            stage=getattr(progress, "stage", None),
                            before_replace=pkg.close)
            backupmeta.record_written(pkg_path)
            if total_groups > 1 and progress:
                progress(group_no, total_groups, pkg_path.name)
        finally:
            pkg.close()

    clear_asset_index(res)
    applied = [(plan, counts[i]) for i, plan in enumerate(batch.plans) if counts[i] > 0]
    total = sum(counts)
    log.append(f"完成，共替换 {total} 个资源（{len(groups)} 个包）。")
    return applied, log


def apply_swap(
    catalog: Catalog,
    plan: SwapPlan,
    *,
    progress: Callable[[int, int, str], None] | None = None,
    backup: bool = True,
    backup_keep: int = 5,
    on_backup: Callable[[Path], None] | None = None,
) -> tuple[int, list[str]]:
    """执行单组替换（内部复用批量流程），返回 (替换数量, 日志)。"""
    applied, log = apply_batch(
        catalog,
        BatchPlan(package=plan.package, plans=[plan]),
        progress=progress,
        backup=backup,
        backup_keep=backup_keep,
        on_backup=on_backup,
    )
    replaced = applied[0][1] if applied else 0
    return replaced, log


# --------------------------------------------------------------------------- #
# 早期校验
# --------------------------------------------------------------------------- #
def validate_res_dir(res_dir: str | Path) -> tuple[list[str], list[str]]:
    """在加载数据前检查目录是否是可用的真实客户端。

    返回 ``(errors, warnings)``。``errors`` 出现时界面应直接拒绝加载，
    并在提示里说明缺哪个包 / 哪个数据文件，而不是给一条笼统警告。
    """
    res_dir = Path(res_dir)
    errors: list[str] = []
    warnings: list[str] = []
    if not res_dir.is_dir():
        return [f"目录不存在：{res_dir}"], warnings

    for name in REQUIRED_PACKAGES:
        if not (res_dir / name).is_file():
            errors.append(f"缺少资源包：{name}")
    if not any((res_dir / name).is_file() for name in DATA_SOURCE_PACKAGES):
        errors.append("缺少数据来源包：share.package / text.package / ini.package 至少需要一个")
    if not (res_dir / "obj_char_b.package").is_file() and \
            not (res_dir / "obj_char_g.package").is_file():
        warnings.append("未找到 obj_char_b.package / obj_char_g.package，"
                        "角色模型可能不在该目录。")

    opened: dict[str, PckPackage] = {}
    try:
        check_names = (list(REQUIRED_PACKAGES)
                       + list(DATA_PACKAGE_HINTS.values())
                       + list(DATA_SOURCE_PACKAGES))
        for name in dict.fromkeys(check_names):
            path = res_dir / name
            if not path.is_file():
                continue
            try:
                opened[name] = PckPackage.open(path)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"无法读取 {name}：{exc}")

        # 不只检查首选包：新版本可能把某个 ini 挪到别的数据包里。
        for key, internal in DATA_FILES.items():
            found = any(_find_entry(pkg, internal) is not None
                        for pkg in opened.values())
            if found:
                continue
            if key in OPTIONAL_DATA_FILES:
                if key in ("interface", "phrase"):
                    warnings.append(
                        f"未找到可选数据文件 {internal}；"
                        "身份装分组名将使用内置兜底。")
                else:
                    warnings.append(
                        f"未找到可选数据文件 {internal}；"
                        "身份装不会按新版界面过滤。")
                continue
            hint = DATA_PACKAGE_HINTS.get(key, "数据包")
            errors.append(f"所有数据包中都没有 {internal}（首选 {hint}）")
    finally:
        for pkg in opened.values():
            pkg.close()
    return errors, warnings
