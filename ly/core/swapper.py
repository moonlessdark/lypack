"""换装规划与批量写回。

数据读取 / 目录构建见 :mod:`ly.core.catalog`；单部件文件映射见
:mod:`ly.core.modelplan`。本模块只负责：
- 配对当前装备与目标装备的模型部件；
- 检查多组修改的目标条目冲突；
- 按目标包分组写回（每个包一次写入、一次备份）。

换装优先只改目标目录中**已经存在**的条目，不新增条目，保证按记录恢复能回到原样。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Collection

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
    SUB_IDENTITY,
    SUB_IDENTITY_SPECIAL,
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
from . import appearance, backupmeta, overlay, styleplan, transaction
from .backup import ensure_original, original_path
from .effectplan import (
    ACTION_EFFECT_PATH,
    apply_style_effects,
    apply_style_lines,
    effect_blocks,
    style_line_map,
    swap_card_effect,
)
from .modelplan import plan_model_pair
from .pck import PckPackage, WriteEntry, rewrite_package
from .respaths import (
    clear_asset_index,
    decode_text,
    find_asset_exact,
    norm_rel,
    encode_text_like,
    read_asset,
)

# 特效移植方式：
# - card：连 actioneffect.xml 的 card<ID> 一起改写，需要游戏内启用对应外观武技；
# - persistent：只写模型自带的 EffectModel，不依赖武技书，但特效常驻、仅本机可见；
# - style：把整套外观武技的默认技能特效替换成外观特效，仅本机可见。
EFFECT_MODE_CARD = "card"
EFFECT_MODE_PERSISTENT = "persistent"
EFFECT_MODE_STYLE = "style"
STYLE_MODE_PREFIX = "style:"


def is_style_mode(mode: str) -> bool:
    """是否整套外观武技模式；``style`` 兼容旧记录，``style:<ID>`` 指定风格。"""
    mode = (mode or "").strip()
    return mode == EFFECT_MODE_STYLE or mode.startswith(STYLE_MODE_PREFIX)


def style_id_from_mode(mode: str) -> str:
    """从 ``style:<ID>`` 取出风格 ID；旧 ``style`` 返回空串。"""
    mode = (mode or "").strip()
    if mode.startswith(STYLE_MODE_PREFIX):
        return mode[len(STYLE_MODE_PREFIX):].strip()
    return ""


def style_mode(style_id: str) -> str:
    """生成指定风格的特效模式字符串。"""
    style_id = (style_id or "").strip()
    return f"{STYLE_MODE_PREFIX}{style_id}" if style_id else EFFECT_MODE_STYLE


def default_effect_mode(original: ArtItem, target: ArtItem,
                        available: Collection[str],
                        preferred: str = "") -> str:
    """返回“特效处理方式”下拉框的默认值。

    优先级：记录里保存的显式模式 > 外观武技（列表中的第一套）>
    目标卡牌动作特效 > 目标模型自带特效 > 当前物品动作特效 >
    当前物品模型特效 > 跟随卡牌动作。

    ``available`` 只检查键，可以直接传界面里的 ``模式 -> 显示文案`` 字典；
    外观武技的先后顺序沿用资源和数据表顺序，多套时取第一套。
    """
    if preferred:
        if preferred in available:
            return preferred
        # 旧记录只存了 "style"，映射到当前第一套外观。
        if preferred == EFFECT_MODE_STYLE:
            first_style = next(
                (mode for mode in available if is_style_mode(mode)), "")
            if first_style:
                return first_style
    first_style = next(
        (mode for mode in available if is_style_mode(mode)), "")
    if first_style:
        return first_style
    # 没有外观武技时优先保留真实存在的外观特效：目标外观优先于当前物品，
    # 避免把当前物品的特效当成目标外观的默认值。
    if target.action_effects and EFFECT_MODE_CARD in available:
        return EFFECT_MODE_CARD
    if target.model_effect and EFFECT_MODE_PERSISTENT in available:
        return EFFECT_MODE_PERSISTENT
    if original.action_effects and EFFECT_MODE_CARD in available:
        return EFFECT_MODE_CARD
    if original.model_effect and EFFECT_MODE_PERSISTENT in available:
        return EFFECT_MODE_PERSISTENT
    return EFFECT_MODE_CARD

MODE_FILE = "file"
MODE_OVERLAY = overlay.MODE
DEFAULT_WRITE_MODE = MODE_OVERLAY

# 整套外观武技会改写这些共享文件；同一批里同一风格可以合并，不同风格要分次。
STYLE_EFFECT_PATHS = {
    norm_rel(ACTION_EFFECT_PATH),
    norm_rel(appearance.SKILL_ACTION_LIST_PATH),
    norm_rel(appearance.SKILL_REPLACE_ACTION_PATH),
}


class SwapError(Exception):
    """换装写回前的预检错误，可直接展示给用户。"""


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
    # file：复制模型文件；overlay：写优先加载覆盖包。
    mode: str = MODE_FILE
    warnings: list[str] = field(default_factory=list)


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
    """把同一风格旧记录里的原始块 / 原始行并入新计划。

    风格第一次应用时可能只认识部分技能块；后续补充映射后再次应用，新计划
    只会看到“还没替换过”的块。合并旧记录后，新记录才能完整回滚整套风格。
    """
    if not plan.style_id or not plan.effect_patches or not old_patches:
        return
    by_path = {norm_rel(str(patch.get("path", ""))): patch
               for patch in plan.effect_patches
               if isinstance(patch, dict) and patch.get("path")}
    for old in old_patches:
        if not isinstance(old, dict):
            continue
        if str(old.get("style", "")) != plan.style_id:
            continue
        current = by_path.get(norm_rel(str(old.get("path", ""))))
        if current is None:
            continue
        originals = dict(current.get("originals") or {})
        for name, block in (old.get("originals") or {}).items():
            originals.setdefault(str(name), str(block))
        current["originals"] = originals
        if not current.get("original_sha1") and old.get("original_sha1"):
            current["original_sha1"] = str(old.get("original_sha1"))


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


_IDENTITY_SUBCATEGORIES = (SUB_IDENTITY, SUB_IDENTITY_SPECIAL)

# 小体型/灵巧型身份装的键名特征。它们和成人体型共用 NeedSex 字段，
# 只看性别会把 b_s_ / g_s_ / s_*_b 与成人装放行，实机会出现骨骼比例错位。
_SMALL_BODY_KEY_RE = re.compile(
    r"(?:^b_s_|^g_s_|^s_[a-z0-9_]+_[bg]$|^marry_[bg]s_)", re.I)


def _is_identity_subcategory(subcategory: str) -> bool:
    return subcategory in _IDENTITY_SUBCATEGORIES


def _is_small_body(item: ArtItem) -> bool:
    return any(_SMALL_BODY_KEY_RE.search(text or "")
               for text in (item.key, item.qname, item.source_section))


def _same_clothing_structure(original: ArtItem, target: ArtItem) -> bool:
    """身份装（含特殊身份装）彼此可换；身份装与风物志服装不可换。"""
    if original.subcategory == target.subcategory:
        return True
    return (_is_identity_subcategory(original.subcategory)
            and _is_identity_subcategory(target.subcategory))


def validate_pair(original: ArtItem, target: ArtItem,
                  gender: str | None = None) -> str:
    """检查一组“当前物品 -> 目标外观”是否允许替换，返回空串表示通过。

    规则来自实测数据：
    - 身份装/特殊身份装都是整身模型（Suit），可以互转；
    - 身份装与风物志服装的衣/帽/裤/鞋分部件结构不同，不能互转；
    - 风物志武器必须同 ItemType（单剑不能换成双剑）；
    - 坐骑按战马 / 珍兽 / 机关 / 趣味分组，只允许同组互换；
    - 服装必须支持当前选择的性别；小体型不能和成人身份装互转。
    """
    if original.category != target.category:
        return "只能替换同一类型：服装→服装、武器→武器、坐骑→坐骑、饰品→饰品。"
    if original.category == CATEGORY_CLOTHING:
        if not _same_clothing_structure(original, target):
            return ("身份装（含特殊身份装）与风物志服装结构不同，不能互相替换。\n"
                    "身份装是一整身模型，风物志服装由衣/帽/裤/鞋多个部件组成，"
                    "互相替换只会改到其中一部分。")
        if gender:
            for item in (original, target):
                if not item.supports_gender(gender):
                    return (f"「{item.label}」不支持{_gender_label(gender)}性外观，"
                            "只能替换相同性别的服装。")
        if (_is_identity_subcategory(original.subcategory)
                and _is_identity_subcategory(target.subcategory)
                and _is_small_body(original) != _is_small_body(target)):
            return ("小体型身份装与成人身份装不能互相替换：\n"
                    "两者共用 NeedSex 字段，但骨骼和模型比例不同。"
                    "请选择相同体型的身份装。")
    elif original.category == CATEGORY_WEAPON:
        if original.detail_type != target.detail_type:
            left = original.detail_type or "未知武器"
            right = target.detail_type or "未知武器"
            return f"武器类型不同：{left} 不能替换 {right}。"
    elif original.category == CATEGORY_MOUNT:
        if original.subcategory != target.subcategory:
            left = original.subcategory or "未分类"
            right = target.subcategory or "未分类"
            return (f"坐骑分类不同：{left} 不能替换 {right}。\n"
                    "战马 / 珍兽 / 机关 / 趣味请分别替换；"
                    "跨分类的骨骼、动作和部件命名可能不匹配。")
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
    # 旧条目可能只有卡图，模型路径已指向删除的资源（如 墨子剑鞘 -> sword_card_039）。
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


@dataclass
class _EffectPlan:
    """一次换装计划中需要同步的动作特效结果。"""

    replacements: list[tuple[str, str]] = field(default_factory=list)
    payloads: dict[str, bytes] = field(default_factory=dict)
    packages: list[Path] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    style_id: str = ""
    style_label: str = ""
    effect_patches: list[dict] = field(default_factory=list)


def _plan_effects(catalog: Catalog, original: ArtItem, target: ArtItem,
                  effect_mode: str) -> _EffectPlan:
    """规划一次换装需要同步的动作特效。"""
    res = catalog.res_dir
    plan = _EffectPlan()
    style: appearance.AppearanceStyle | None = None
    if is_style_mode(effect_mode):
        requested_style = style_id_from_mode(effect_mode)
        plan.style_id = (requested_style
                         or appearance.style_for_item_key(original.key, res)
                         or appearance.style_for_item_key(target.key, res))
        if plan.style_id:
            style = appearance.get_style(plan.style_id, res)
            plan.style_label = appearance.style_label(plan.style_id, res)
        if (not plan.style_id or style is None
                or (not style.effects and not style.action_count)):
            plan.unresolved.append(
                f"「{original.label} → {target.label}」没有已知外观武技映射，"
                "无法应用“整套外观武技”。")

    # 动作特效：
    # - “常驻饰品”刻意跳过，只保留模型自带 EffectModel；
    # - “整套外观武技”替换默认技能特效，不复制 card<ID>；
    # - 其它模式沿用卡牌动作特效的复制/清理。
    if is_style_mode(effect_mode) and style is not None:
        # 优先改动作表：它直接决定客户端加载 CS_/wuji_/hj_ 还是 fwz_* 的
        # 完整动作段落，连变招、蓄力、爆气子特效一起覆盖。
        action_payloads, action_patches, action_unresolved = \
            styleplan.apply_style_actions(
                res, plan.style_id, style.logicals, style.effect_prefix)
        plan.unresolved.extend(action_unresolved)

        changed_any = False
        for path, payload in action_payloads.items():
            action_hit = find_asset_exact(res, path)
            if action_hit is None:
                plan.unresolved.append(
                    f"资源包中找不到 {path}，动作覆盖没有写入。")
                continue
            changed_any = True
            plan.replacements.append((path, f"style:{plan.style_id}"))
            plan.payloads[norm_rel(path)] = payload
            action_pkg = Path(action_hit[0])
            if action_pkg not in plan.packages:
                plan.packages.append(action_pkg)
        plan.effect_patches.extend(action_patches)

        # 动作表单独不够：它只决定客户端加载哪个动作段落，玩家技能仍可能按
        # 服务器下发的默认动作播放（2005 金顶绵掌实测就是这样，只改动作表
        # 游戏内没有变化）。因此始终再替换一次默认 EffectItem 的内容，
        # 让 CS_ / wuji_ / fwz_ 任意分支都落到外观特效块。
        hit = find_asset_exact(res, ACTION_EFFECT_PATH)
        data = read_asset(res, ACTION_EFFECT_PATH) if hit is not None else None
        if hit is None or data is None:
            # 动作表已经改好时不重复报警；只有完全没有任何写入途径才提示。
            if not action_payloads:
                plan.unresolved.append(
                    f"资源包中找不到或无法读取 {ACTION_EFFECT_PATH}，"
                    "无法应用整套外观武技。")
        else:
            original_text = decode_text(data)
            text, changed, originals = apply_style_effects(
                original_text, plan.style_id, style=style)
            if changed:
                changed_any = True
                effect_pkg = Path(hit[0])
                plan.replacements.append(
                    (ACTION_EFFECT_PATH, f"style:{plan.style_id}"))
                plan.payloads[norm_rel(ACTION_EFFECT_PATH)] = \
                    encode_text_like(data, text)
                if effect_pkg not in plan.packages:
                    plan.packages.append(effect_pkg)
                plan.effect_patches.append({
                    "path": ACTION_EFFECT_PATH,
                    "style": plan.style_id,
                    "originals": originals,
                    "original_sha1": hashlib.sha1(data).hexdigest(),
                })

        if not changed_any:
            plan.unresolved.append(
                f"外观武技「{plan.style_label or plan.style_id}」"
                "没有可替换的默认特效块或动作配置。")
    elif effect_mode != EFFECT_MODE_PERSISTENT:
        effect = _plan_action_effect(res, original, target)
        if effect is not None:
            effect_path, effect_data, effect_pkg = effect
            plan.replacements.append(
                (effect_path, f"card-effect:{target.qname}"))
            plan.payloads[norm_rel(effect_path)] = effect_data
            if effect_pkg not in plan.packages:
                plan.packages.append(effect_pkg)
    return plan


def plan_swap(catalog: Catalog, original: ArtItem, target: ArtItem,
              *, gender: str | None = None,
              part_scope: str = "all",
              effect_mode: str = EFFECT_MODE_CARD) -> SwapPlan:
    """计算把 original 的外观替换为 target 所需的条目映射。

    ``effect_mode`` 只影响动作特效（``actioneffect.xml`` / 技能动作表）：
    - ``card``：保持旧行为，把 ``card<来源ID>`` 复制成 ``card<目标ID>``；
      需要游戏内启用对应外观武技才会播放。
    - ``persistent``：不改动作特效，只保留模型自带的 ``EffectModel``；
      穿上饰品就会显示，不依赖武技书，但特效常驻、不跟战斗动作走。
    - ``style``：使用当前物品自动发现的外观风格，把整套默认技能特效替换成
      外观特效；``style:<风格ID>`` 可指定同一张卡上的某一套外观。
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
    same_item = original.key == target.key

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

    effects = _plan_effects(catalog, original, target, effect_mode)
    replacements.extend(effects.replacements)
    payloads.update(effects.payloads)
    unresolved.extend(effects.unresolved)
    for effect_pkg in effects.packages:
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
                    style_id=effects.style_id, style_label=effects.style_label,
                    effect_patches=effects.effect_patches,
                    effect_mode=effect_mode, mode=MODE_FILE)


def _style_patch_for(plan: SwapPlan, key: str) -> dict | None:
    """返回该计划里针对共享动作文件的回滚补丁。"""
    for patch in plan.effect_patches:
        if norm_rel(str(patch.get("path", ""))) == key:
            return patch
    return None


def _plan_label(plan: SwapPlan) -> str:
    return plan.original.label if plan.original else "?"


def _merge_effect_blocks(
    text: str, plans: list[SwapPlan], key: str
) -> tuple[str, str]:
    """把多个风格对 ``actioneffect.xml`` 不同块的新内容合并到原文件。"""
    replacements: dict[str, tuple[str, str]] = {}
    labels: dict[str, str] = {}
    owners: dict[str, str] = {}
    for plan in plans:
        patch = _style_patch_for(plan, key)
        payload = plan.payloads.get(key)
        if patch is None or payload is None:
            continue
        new_blocks = effect_blocks(decode_text(payload))
        for name, original_block in (patch.get("originals") or {}).items():
            new_block = new_blocks.get(name)
            if new_block is None:
                return text, (
                    f"外观武技「{plan.style_label or plan.style_id}」缺少 "
                    f"{name} 特效块，无法自动合并。")
            existing = replacements.get(name)
            if existing is not None and (
                    owners.get(name) != plan.style_id
                    or existing[1] != new_block):
                return text, (
                    f"「{_plan_label(plan)}」与「{labels.get(name, '另一项')}」"
                    f"都修改了动作特效 {name}，请分次应用。")
            replacements[name] = (original_block, new_block)
            labels.setdefault(name, _plan_label(plan))
            owners.setdefault(name, plan.style_id)

    for name, (original_block, new_block) in replacements.items():
        if original_block not in text:
            return text, f"动作特效原块 {name} 不在当前文件中，无法自动合并。"
        text = text.replace(original_block, new_block, 1)
    return text, ""


def _merge_ini_lines(
    text: str, plans: list[SwapPlan], key: str
) -> tuple[str, str]:
    """把多个风格对动作表不同行的新内容合并到原文件。"""
    replacements: dict[str, str] = {}
    labels: dict[str, str] = {}
    owners: dict[str, str] = {}
    for plan in plans:
        patch = _style_patch_for(plan, key)
        payload = plan.payloads.get(key)
        if patch is None or payload is None:
            continue
        new_lines = style_line_map(decode_text(payload))
        for line_key in (patch.get("originals") or {}):
            new_line = new_lines.get(line_key)
            if new_line is None:
                return text, (
                    f"外观武技「{plan.style_label or plan.style_id}」缺少 "
                    f"{line_key} 行，无法自动合并。")
            existing = replacements.get(line_key)
            if existing is not None and (
                    owners.get(line_key) != plan.style_id
                    or existing != new_line):
                return text, (
                    f"「{_plan_label(plan)}」与「{labels.get(line_key, '另一项')}」"
                    f"都修改了动作配置 {line_key}，请分次应用。")
            replacements[line_key] = new_line
            labels.setdefault(line_key, _plan_label(plan))
            owners.setdefault(line_key, plan.style_id)
    merged, _changed = apply_style_lines(text, replacements)
    return merged, ""


def merge_style_payloads(res: str | Path, plans: list[SwapPlan]) -> list[str]:
    """合并同一批里不同外观风格对共享文件的修改。

    这些计划的 payload 都基于规划时的同一份文件生成；这里按
    ``effect_patches`` 里记录的 ``段名|键`` / ``EffectItem`` 名，把每个
    风格实际改到的行或块叠加到原文件上，再把合并结果写回每个计划。
    这样 2005 和 2022 等不同风格可以一次应用；只有两个风格改到同一个
    行 / 块且内容不同时才需要分次。
    """
    groups: dict[str, list[SwapPlan]] = {}
    for plan in plans:
        for patch in plan.effect_patches:
            key = norm_rel(str(patch.get("path", "")))
            if key not in STYLE_EFFECT_PATHS or not plan.payloads.get(key):
                continue
            group = groups.setdefault(key, [])
            if plan not in group:
                group.append(plan)

    conflicts: list[str] = []
    for key, group in groups.items():
        if len(group) < 2:
            continue
        patch_path = next(
            str(patch.get("path", ""))
            for plan in group
            for patch in plan.effect_patches
            if norm_rel(str(patch.get("path", ""))) == key)
        original = read_asset(res, patch_path)
        if original is None:
            conflicts.append(f"无法读取共享动作文件：{patch_path}")
            continue

        text = decode_text(original)
        if key.endswith(".xml"):
            text, error = _merge_effect_blocks(text, group, key)
        else:
            text, error = _merge_ini_lines(text, group, key)
        if error:
            conflicts.append(error)
            continue

        data = encode_text_like(original, text)
        for plan in group:
            plan.payloads[key] = data
    return conflicts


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
                conflict = (f"「{original.label} → {target.label}」"
                            f"内部有重复目标：{dst}")
                break
            claims[dst_key] = src_key
            owner = owners.get(dst_key)
            # 动作特效是共享文件（actioneffect / 技能动作表）：不同外观
            # 风格改的是不同技能 / 不同 EffectItem，可以按补丁里的行、块
            # 自动合并；只有同一风格以外的其它模式（如 card-effect）或
            # 真改到同一行时才需要分次应用。
            mergeable_style = (dst_key in STYLE_EFFECT_PATHS
                               and owner is not None
                               and src_key.startswith("style:")
                               and owner[1].startswith("style:"))
            if (dst_key in STYLE_EFFECT_PATHS and owner is not None
                    and not mergeable_style):
                other = accepted[owner[0]]
                other_label = other.original.label if other.original else "另一项"
                conflict = (f"「{original.label} → {target.label}」与"
                            f"「{other_label}」同一批都要修改动作特效，"
                            "请分次应用。")
                break
            if (owner is not None and owner[1] != src_key
                    and not mergeable_style):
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
    if accepted:
        conflicts.extend(merge_style_payloads(catalog.res_dir, accepted))
    return BatchPlan(package=package, plans=accepted, conflicts=conflicts)


def _check_disk_space(res: Path,
                      prepared: dict[Path, tuple[dict[int, bytes],
                                                  list[WriteEntry]]],
                      *, backup: bool) -> None:
    """写入前估算空间，避免写到一半才发现磁盘不足。

    估算偏保守：新包按“原包大小 + 新内容大小 + 16MB”计算；首次写入还会
    额外复制一份 ``orig_bak``。空间不足时直接拒绝，不创建任何临时文件。
    """
    needed = 0
    for pkg_path, (repl_map, add_entries) in prepared.items():
        try:
            current = pkg_path.stat().st_size
        except OSError as exc:
            raise SwapError(f"无法读取资源包大小：{pkg_path.name}：{exc}") from exc
        needed += current + 16 * 1024 * 1024
        needed += sum(len(payload) for payload in repl_map.values())
        needed += sum(len(entry.read()) for entry in add_entries)
        if backup and not original_path(pkg_path).is_file():
            needed += current
    free = transaction.free_space(res)
    if free and needed > free:
        raise SwapError(
            "磁盘可用空间不足，已停止写入。\n"
            f"预计需要：{needed / (1024 ** 3):.2f} GB\n"
            f"当前可用：{free / (1024 ** 3):.2f} GB\n"
            "请清理磁盘或分批应用。")


def _apply_batch_overlay(
    catalog: Catalog,
    batch: BatchPlan,
    *,
    progress: Callable[[int, int, str], None] | None = None,
) -> tuple[list[tuple[SwapPlan, int]], list[str]]:
    """把整批修改写入优先加载覆盖包，原始资源包保持不动。"""
    res = Path(catalog.res_dir)
    log: list[str] = []
    if not batch.plans:
        return [], log
    if batch.conflicts:
        raise SwapError("\n".join(batch.conflicts))

    # 兼容旧版本留下的事务日志；覆盖层本身不走“整包替换”事务。
    try:
        recovered = transaction.recover_pending(res)
    except transaction.TransactionError as exc:
        raise SwapError(str(exc)) from exc
    if recovered:
        log.extend(recovered)
    orphans = transaction.cleanup_orphan_temps(res)
    if orphans:
        log.append(f"已清理 {orphans} 个上次残留的临时包。")

    try:
        entries = overlay.read_entries(res)
    except overlay.OverlayError as exc:
        raise SwapError(str(exc)) from exc
    existing_keys = set(entries)
    counts = [0] * len(batch.plans)

    def source_bytes(name: str) -> bytes | None:
        key = norm_rel(name)
        if key in entries:
            return entries[key][1]
        return read_asset(res, name)

    for index, plan in enumerate(batch.plans):
        add_keys = {norm_rel(dst) for _pkg, dst, _src, _data in plan.additions}
        # 动作配置按 ini 行 / XML 块回滚，允许和其他外观记录共享同一个
        # skill_action_list.ini / actioneffect.xml。payload 是在 read_asset()
        # 读到的当前覆盖层内容上生成的，覆盖时只会改到本次命中的行。
        mergeable = {
            norm_rel(str(patch.get("path", "")))
            for patch in plan.effect_patches
            if isinstance(patch, dict) and patch.get("path")
            and isinstance(patch.get("originals"), dict)
            and patch.get("originals")
        }
        for dst_name, src_name in plan.replacements:
            key = norm_rel(dst_name)
            if key in add_keys:
                continue
            inherited = key in existing_keys
            if inherited and key not in mergeable:
                raise SwapError(
                    f"「{plan.original.label if plan.original else '?'}」"
                    f"的目标文件已在覆盖层中：{dst_name}\n"
                    "请先在“替换记录”里恢复占用该文件的旧记录，再应用新外观。")
            if find_asset_exact(res, dst_name) is None:
                raise SwapError(
                    f"「{plan.original.label if plan.original else '?'}」"
                    f"的目标条目不存在：{dst_name}")
            payload = plan.payloads.get(key)
            if payload is None:
                if inherited:
                    raise SwapError(
                        f"「{plan.original.label if plan.original else '?'}」"
                        f"的动作配置已在覆盖层中，但本次没有可合并的新内容："
                        f"{dst_name}")
                payload = source_bytes(src_name)
            if payload is None:
                raise SwapError(f"来源条目不存在：{src_name}")
            entries[key] = (dst_name, payload)
            counts[index] += 1

        for _pkg, dst_name, _src_name, data in plan.additions:
            key = norm_rel(dst_name)
            if key in existing_keys:
                raise SwapError(
                    f"「{plan.original.label if plan.original else '?'}」"
                    f"需要追加的文件已在覆盖层中：{dst_name}\n"
                    "请先恢复占用该文件的旧记录。")
            if key not in entries:
                entries[key] = (dst_name, data)
                counts[index] += 1

    applied = [(plan, counts[i]) for i, plan in enumerate(batch.plans)
               if counts[i] > 0]
    if not applied:
        return [], log

    needed = sum(len(data) for _name, data in entries.values())
    needed = int(needed * 1.3) + 8 * 1024 * 1024
    free = transaction.free_space(res)
    if free and needed > free:
        raise SwapError(
            "磁盘可用空间不足，已停止写入覆盖层。\n"
            f"预计需要：{needed / (1024 ** 3):.2f} GB\n"
            f"当前可用：{free / (1024 ** 3):.2f} GB")

    cancelled = getattr(progress, "cancelled", None)
    if cancelled is not None and cancelled():
        raise SwapError("已取消")
    try:
        overlay.write_entries(
            res, entries, progress=progress,
            should_cancel=getattr(progress, "cancelled", None))
    except overlay.OverlayError as exc:
        raise SwapError(str(exc)) from exc

    clear_asset_index(res)
    for plan, _count in applied:
        plan.mode = MODE_OVERLAY
    total = sum(count for _plan, count in applied)
    log.append(
        f"完成：优先加载覆盖层写入 {total} 个资源"
        f"（{len(applied)} 项，原始资源包未修改）。")
    return applied, log


def _apply_batch_file(
    catalog: Catalog,
    batch: BatchPlan,
    *,
    progress: Callable[[int, int, str], None] | None = None,
    backup: bool = True,
    backup_keep: int = 5,
    on_backup: Callable[[Path], None] | None = None,
) -> tuple[list[tuple[SwapPlan, int]], list[str]]:
    """预检全部包后一次性事务提交；任何一步失败都不留下半套修改。"""
    res = Path(catalog.res_dir)
    log: list[str] = []
    if not batch.plans:
        return [], log
    if batch.conflicts:
        raise SwapError("\n".join(batch.conflicts))

    try:
        recovered = transaction.recover_pending(res)
    except transaction.TransactionError as exc:
        raise SwapError(str(exc)) from exc
    if recovered:
        log.extend(recovered)
    orphans = transaction.cleanup_orphan_temps(res)
    if orphans:
        log.append(f"已清理 {orphans} 个上次残留的临时包。")

    groups: dict[Path, list[tuple[int, str, str, bytes | None]]] = {}
    additions: dict[Path, list[tuple[int, str, bytes]]] = {}
    counts = [0] * len(batch.plans)

    # 1) 只做规划与来源校验，不写任何文件。
    for index, plan in enumerate(batch.plans):
        add_names = {norm_rel(dst) for _pkg, dst, _src, _data in plan.additions}
        for dst_name, src_name in plan.replacements:
            if norm_rel(dst_name) in add_names:
                continue
            hit = find_asset_exact(res, dst_name)
            if hit is None:
                raise SwapError(
                    f"「{plan.original.label if plan.original else '?'}」"
                    f"的目标条目不存在：{dst_name}")
            payload = plan.payloads.get(norm_rel(dst_name))
            groups.setdefault(Path(hit[0]), []).append(
                (index, dst_name, src_name, payload))
        for pkg, dst_name, _src_name, data in plan.additions:
            additions.setdefault(Path(pkg), []).append((index, dst_name, data))

    package_paths = list(dict.fromkeys(
        list(groups) + list(additions)))
    if not package_paths:
        return [], log

    # 2) 在内存里生成每个包的新内容；这一步仍不写盘。
    prepared: dict[Path, tuple[dict[int, bytes], list[WriteEntry]]] = {}
    for pkg_path in package_paths:
        if not pkg_path.is_file():
            raise SwapError(f"资源包不存在：{pkg_path.name}")
        pkg = PckPackage.open(pkg_path)
        try:
            entries_by_name = {norm_rel(e.name): e for e in pkg.entries}
            repl_map: dict[int, bytes] = {}
            for index, dst_name, src_name, payload in groups.get(pkg_path, []):
                entry = entries_by_name.get(norm_rel(dst_name))
                if entry is None:
                    raise SwapError(f"包内条目不存在：{pkg_path.name} :: {dst_name}")
                if payload is None:
                    payload = read_asset(res, src_name)
                if payload is None:
                    raise SwapError(f"来源条目不存在：{src_name}")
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
                elif key not in added_names:
                    added_names.add(key)
                    add_entries.append(WriteEntry(dst_name, data))
                counts[index] += 1

            if repl_map or add_entries:
                prepared[pkg_path] = (repl_map, add_entries)
        finally:
            pkg.close()

    if not prepared:
        return [], log

    # 3) 空间预检 + 原始备份 + 生成临时包 + 事务提交。
    cancelled = getattr(progress, "cancelled", None)
    if cancelled is not None and cancelled():
        raise SwapError("已取消")
    _check_disk_space(res, prepared, backup=backup)
    txn_items: list[tuple[Path, Path]] = []
    temps: list[Path] = []
    try:
        for pkg_path, (repl_map, add_entries) in prepared.items():
            if backup:
                if progress:
                    progress.stage(f"正在保存原始备份：{pkg_path.name}")
                original = ensure_original(pkg_path)
                if original is not None:
                    log.append(f"已保存原始备份：{original.name}")
                target = original or original_path(pkg_path)
                if target.is_file() and on_backup is not None:
                    on_backup(target)
            tmp = transaction.new_path(pkg_path)
            try:
                tmp.unlink(missing_ok=True)
            except OSError as exc:
                raise SwapError(f"无法清理旧临时包 {tmp.name}：{exc}") from exc
            pkg = PckPackage.open(pkg_path)
            try:
                rewrite_package(
                    pkg, repl_map, additions=add_entries, level=6,
                    progress=progress,
                    stage=getattr(progress, "stage", None),
                    should_cancel=getattr(progress, "cancelled", None),
                    dest=tmp, replace=False)
            finally:
                pkg.close()
            temps.append(tmp)
            txn_items.append((pkg_path, tmp))

        txn = transaction.PackageTransaction(res, txn_items)
        txn.commit(
            progress=progress,
            should_cancel=getattr(progress, "cancelled", None))
    except Exception:
        for tmp in temps:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        raise

    for pkg_path, _tmp in txn_items:
        backupmeta.record_written(pkg_path)
    clear_asset_index(res)

    applied = [(plan, counts[i]) for i, plan in enumerate(batch.plans)
               if counts[i] > 0]
    total = sum(counts)
    log.append(
        f"完成，共替换 {total} 个资源（{len(prepared)} 个包）。")
    return applied, log


def apply_batch(
    catalog: Catalog,
    batch: BatchPlan,
    *,
    progress: Callable[[int, int, str], None] | None = None,
    backup: bool = True,
    backup_keep: int = 5,
    on_backup: Callable[[Path], None] | None = None,
    write_mode: str = DEFAULT_WRITE_MODE,
) -> tuple[list[tuple[SwapPlan, int]], list[str]]:
    """执行一批修改。

    ``write_mode="overlay"``（默认）写入优先加载覆盖包，原始资源包不动；
    ``write_mode="file"`` 保留旧版整包替换行为，只用于兼容历史记录与测试。
    """
    if write_mode == MODE_OVERLAY:
        return _apply_batch_overlay(catalog, batch, progress=progress)
    if write_mode != MODE_FILE:
        raise SwapError(f"未知的写入模式：{write_mode}")
    return _apply_batch_file(
        catalog, batch, progress=progress, backup=backup,
        backup_keep=backup_keep, on_backup=on_backup)


def apply_swap(
    catalog: Catalog,
    plan: SwapPlan,
    *,
    progress: Callable[[int, int, str], None] | None = None,
    backup: bool = True,
    backup_keep: int = 5,
    on_backup: Callable[[Path], None] | None = None,
    write_mode: str = DEFAULT_WRITE_MODE,
) -> tuple[int, list[str]]:
    """执行单组替换（内部复用批量流程），返回 (替换数量, 日志)。"""
    applied, log = apply_batch(
        catalog,
        BatchPlan(package=plan.package, plans=[plan]),
        progress=progress,
        backup=backup,
        backup_keep=backup_keep,
        on_backup=on_backup,
        write_mode=write_mode,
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
                elif key in ("new_ride", "show_ride"):
                    warnings.append(
                        f"未找到可选数据文件 {internal}；"
                        "普通坐骑（鹿 / 牛 / 骆驼等）不会出现在列表中。")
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
