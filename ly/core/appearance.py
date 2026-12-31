"""外观武技书（整套技能特效）的映射与发现。

外观武技书不是给单个技能换特效，而是解锁一个“风格”，由客户端把该风格下
每个技能的默认特效替换成对应的外观特效。真实客户端里可以看到成对的特效块：

    CS_em_jdmz01  -> 默认技能特效
    fwz_CS_em_jdmz01 -> 莲华外观技能特效

资源与风格的绑定优先从客户端数据自动解析：

    desc2.idres 的“解锁风物志卡牌【…】”  ->  卡牌显示名
    stringname.idres 的 card_item_<ID>     ->  卡牌 ID
    tool_item.ini 的 book_fwz_*           ->  WuJiIndex / UseCondition
    condition.ini 的 CardRec              ->  Para1 = 前置卡牌 ID

`UseCondition` 只表示“使用这本书需要先拥有哪张卡”，不能单独说明卡牌自带
外观武技；旧客户端没有 `desc2.idres` 时才回退到它。武器卡还需要 `card.ini`
的 `MainSkillID` 在 `actioneffect.xml` 中有自己的 `fwz_weapon_*` 块，
只有通用动作的旧武器（如天剑绝刀双刀鞘 / 双剑鞘）不会被绑定。

技能列表从 ``wuji.ini`` 的 ``[wuji_skill_waiguan]`` 读取；外观特效名则按
几套真实命名习惯做匹配（``fwz_`` 前缀、去门派前缀、数字前补下划线等）。
匹配结果会带 ``matched / total``，未在游戏内验证的风格标记为未验证。

``verified`` 表示映射是否已经在游戏内确认。未确认时界面会附加“待验证”提示，
避免把推测当成官方数据。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from .pck import PckPackage
from .respaths import decode_text, norm_rel, read_asset


TOOL_ITEM_PATH = r"res\share\item\tool_item.ini"
CONDITION_PATH = r"res\share\rule\condition.ini"
CARD_PATH = r"res\share\rule\card.ini"
WUJI_PATH = r"res\share\skill\jingmai\wuji.ini"
STRINGNAME_PATH = r"res\text\chineses\stringname.idres"
DESC2_PATH = r"res\text\chineses\desc2.idres"
ACTION_EFFECT_PATH = r"res\ini\effect\effectcontent\actioneffect.xml"
SKILL_ACTION_LIST_PATH = r"res\share\skill\skill_action_list.ini"
SKILL_REPLACE_ACTION_PATH = r"res\share\skill\skill_replace_action.ini"
ZHAOSHI_PLAYER_PATH = r"res\ini\action\zhaoshi_player.ini"
CONDITION_FORMULA_PATH = r"res\share\rule\condition_formula.ini"


@dataclass(frozen=True)
class AppearanceStyle:
    """一个外观武技风格的技能特效替换表。"""

    style_id: str
    label: str
    # (默认特效 EffectItem 名, 外观特效 EffectItem 名)
    effects: tuple[tuple[str, str], ...]
    verified: bool = False
    # 已匹配 / 该风格的技能总数（按技能算，不是按特效块算）。
    matched: int = 0
    total: int = 0
    # wuji.ini 里的技能逻辑名（如 CS_jz_yxjf01），用于匹配动作配置。
    logicals: tuple[str, ...] = ()
    # 该风格在 zhaoshi_player.ini / skill_replace_action.ini 里的动作名前缀
    # （如 fwz_ / fwz2_）。空串表示无法从数据表解析。
    effect_prefix: str = ""
    # 已找到外观动作段落的技能数；界面用它显示“动作覆盖”而不是只数特效块。
    action_count: int = 0

    @property
    def effect_count(self) -> int:
        return len(self.effects)


# 已在游戏内验证过的风格。发现结果会与这里合并，硬编码项优先。
STYLES: dict[str, AppearanceStyle] = {
    "2005": AppearanceStyle(
        style_id="2005",
        label="金顶绵掌·莲华",
        verified=True,
        matched=7,
        total=7,
        effects=(
            ("CS_em_jdmz01", "fwz_CS_em_jdmz01"),
            ("CS_em_jdmz02", "fwz_CS_em_jdmz02"),
            ("CS_em_jdmz03", "fwz_CS_em_jdmz03"),
            ("CS_em_jdmz04", "fwz_CS_em_jdmz04"),
            ("CS_em_jdmz05", "fwz_CS_em_jdmz05"),
            ("CS_em_jdmz06", "fwz_CS_em_jdmz06"),
            ("CS_em_jdmz07", "fwz_CS_em_jdmz07"),
        ),
        logicals=(
            "CS_em_jdmz01", "CS_em_jdmz02", "CS_em_jdmz03",
            "CS_em_jdmz04", "CS_em_jdmz05", "CS_em_jdmz06",
            "CS_em_jdmz07",
        ),
        effect_prefix="fwz_",
        action_count=7,
    ),
    "2021": AppearanceStyle(
        style_id="2021",
        label="谪仙剑法·春翠",
        verified=True,
        matched=8,
        total=8,
        effects=(
            ("wuji_CS_em_ynjf01", "fwz_CS_em_ynjf01"),
            ("wuji_CS_em_ynjf02", "fwz_CS_em_ynjf02"),
            ("wuji_CS_em_ynjf03", "fwz_CS_em_ynjf03"),
            ("wuji_CS_em_ynjf04", "fwz_CS_em_ynjf04"),
            ("wuji_CS_em_ynjf05", "fwz_CS_em_ynjf05"),
            ("wuji_CS_em_ynjf06", "fwz_CS_em_ynjf06"),
            ("wuji_CS_em_ynjf07", "fwz_CS_em_ynjf07"),
            # 第 8 式（怒气招）默认拆成 3 个块，外观侧按 a/b/c 对应。
            ("wuji_CS_em_ynjf08_1", "fwz_CS_em_ynjf08a"),
            ("wuji_CS_em_ynjf08_2", "fwz_CS_em_ynjf08b"),
            ("wuji_CS_em_ynjf08_3", "fwz_CS_em_ynjf08c"),
        ),
        logicals=(
            "CS_em_ynjf01", "CS_em_ynjf02", "CS_em_ynjf03",
            "CS_em_ynjf04", "CS_em_ynjf05", "CS_em_ynjf06",
            "CS_em_ynjf07", "CS_em_ynjf08",
        ),
        effect_prefix="fwz_",
        action_count=8,
    ),
}


# 资源 key -> 外观风格 ID（数据解析失败时的兜底）。
ITEM_STYLES: dict[str, str] = {
    "card:649": "2005",
    "card:1689": "2021",
}


@dataclass
class _Discovery:
    item_styles: dict[str, str]
    styles: dict[str, AppearanceStyle]
    item_style_options: dict[str, list[str]]


_DISCOVERY_CACHE: dict[str, tuple[tuple, _Discovery]] = {}


def read_base_asset(res_dir: Path, rel: str) -> bytes | None:
    """从原始资源包读取风格定义，绕过 ``lypack_override`` 覆盖层。

    外观武技记录会改写 ``skill_action_list.ini`` / ``skill_replace_action.ini``；
    如果再次解析时读到覆盖层版本，2006 龙焰和 2019 墨渊的 ``fwz_`` / ``fwz2_``
    前缀会被混在一起。风格发现与卡牌专属特效解析都必须始终基于客户端原始数据；
    覆盖层若来自旧客户端，还会遮蔽新版本新增的 ``fwz_weapon_*`` 特效块。
    """
    rel_key = norm_rel(rel)
    if rel_key.startswith("res\\share\\"):
        package_name = "share.package"
    elif rel_key.startswith("res\\text\\"):
        package_name = "text.package"
    elif rel_key.startswith("res\\ini\\"):
        package_name = "ini.package"
    else:
        package_name = ""
    package = Path(res_dir) / package_name if package_name else None
    if package is not None and package.is_file():
        try:
            with PckPackage.open(package) as pkg:
                for entry in pkg.entries:
                    if norm_rel(entry.name) == rel_key:
                        return pkg.read_entry(entry)
        except Exception:
            pass
    return read_asset(res_dir, rel)


def _source_signature(res_dir: Path) -> tuple:
    """用 share / text / ini 包的大小与修改时间判断缓存是否过期。"""
    signature = []
    for name in ("share.package", "text.package", "ini.package"):
        try:
            stat = (res_dir / name).stat()
            signature.append((stat.st_size, stat.st_mtime_ns))
        except OSError:
            signature.append((0, 0))
    return tuple(signature)


def _book_style_rows(text: str) -> dict[str, dict[str, str]]:
    """只抽取 tool_item.ini 里 ``book_fwz_*`` 段的 WuJiIndex / UseCondition。"""
    rows: dict[str, dict[str, str]] = {}
    current: dict[str, str] | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith((";", "#", "//")):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            current = (rows.setdefault(section, {})
                       if section.lower().startswith("book_fwz_") else None)
            continue
        if current is None or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().lower()
        if key in ("wujiindex", "usecondition"):
            current[key] = value.strip().strip('"')
    return rows


def _ini_rows(text: str) -> dict[str, dict[str, str]]:
    """轻量 INI 解析：段名保持原样，键统一小写。"""
    rows: dict[str, dict[str, str]] = {}
    current: dict[str, str] | None = None
    for raw in text.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith((";", "#", "//")):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = rows.setdefault(line[1:-1].strip(), {})
            continue
        if current is None or "=" not in line:
            continue
        key, _, value = line.partition("=")
        current[key.strip().lower()] = value.strip().strip('"')
    return rows


def _card_rec_conditions(text: str) -> dict[str, str]:
    """只抽取 condition.ini 里 ``Name=CardRec`` 的条件 -> 卡牌 ID。"""
    result: dict[str, str] = {}
    section = ""
    name = ""
    para1 = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith((";", "#", "//")):
            continue
        if line.startswith("[") and line.endswith("]"):
            if name.lower() == "cardrec" and para1.isdigit():
                result[section] = para1
            section = line[1:-1].strip()
            name = para1 = ""
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().lower()
        if key == "name":
            name = value.strip().strip('"')
        elif key == "para1":
            para1 = value.strip().strip('"')
    if name.lower() == "cardrec" and para1.isdigit():
        result[section] = para1
    return result


def _func_style_conditions(text: str) -> dict[str, list[str]]:
    """``condition.ini`` 中 ``Func 98 <风格ID> 1`` 的条件 -> 风格 ID。

    98 是客户端“外观武技是否启用”的函数号；Para2 是 wuji.ini 里的风格 ID。
    ``Para3=1`` 表示“已启用”，``0`` 表示“未启用”。
    """
    result: dict[str, list[str]] = {}
    section = ""
    values: dict[str, str] = {}

    def flush() -> None:
        if (values.get("name", "").strip().lower() == "func"
                and values.get("para1", "").strip() == "98"
                and values.get("para3", "").strip() == "1"):
            style_id = values.get("para2", "").strip()
            if style_id and section not in result.setdefault(style_id, []):
                result[style_id].append(section)

    for raw in text.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if line.startswith("[") and line.endswith("]"):
            flush()
            section = line[1:-1].strip()
            values = {}
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().lower()
        if key in ("name", "para1", "para2", "para3"):
            values[key] = value.strip().strip('"')
    flush()
    return result


def _condition_effects(text: str) -> list[tuple[str, str]]:
    """``skill_replace_action.ini`` 里的 ``(条件ID, 替换动作名)`` 对。"""
    pairs: list[tuple[str, str]] = []
    for raw in text.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith((";", "#", "//")) or "=" not in line:
            continue
        _key, _, value = line.partition("=")
        for item in value.split(";"):
            cond, sep, name = item.partition(",")
            if not sep:
                continue
            cond = cond.strip()
            name = name.strip()
            if cond and name:
                pairs.append((cond, name))
    return pairs


def _formula_rows(text: str) -> dict[str, str]:
    """``condition_formula.ini`` 的 ``条件ID -> Formula``。"""
    result: dict[str, str] = {}
    section = ""
    for raw in text.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            continue
        if section and "=" in line:
            key, _, value = line.partition("=")
            if key.strip().lower() == "formula":
                result[section] = value.strip()
    return result


def _expand_conditions(seed: set[str], formulas: dict[str, str]) -> set[str]:
    """把引用风格条件的组合条件（Formula）一并展开。"""
    expanded = set(seed)
    changed = True
    while changed:
        changed = False
        for cond_id, formula in formulas.items():
            if cond_id in expanded or not formula:
                continue
            for token in expanded:
                if re.search(rf"(?<!\d){re.escape(token)}(?!\d)", formula):
                    expanded.add(cond_id)
                    changed = True
                    break
    return expanded


def _appearance_prefix(names: list[str]) -> str:
    """从外观动作名里选主前缀：``fwz_`` / ``fwz2_`` 等。

    ``fwz_hj_`` / ``fwz_wuji_`` 属于同一主前缀下的变体，不能单独当成风格
    前缀，否则会把 2006 龙焰和 2019 墨渊混在一起。这里优先选“后面直接跟
    CS_”数量最多的前缀。
    """
    stats: dict[str, list[int]] = {}
    for name in names:
        match = re.match(r"^(fwz\d*_)(.+)$", name, re.I)
        if not match:
            continue
        prefix, rest = match.group(1), match.group(2)
        row = stats.setdefault(prefix, [0, 0])
        row[1] += 1
        if rest.upper().startswith("CS_"):
            row[0] += 1
    if not stats:
        return ""
    return max(stats, key=lambda item: (stats[item][0], stats[item][1],
                                        -len(item)))


def _style_prefix(style_id: str, fallback: list[str],
                  style_conditions: dict[str, list[str]],
                  formulas: dict[str, str],
                  condition_effects: list[tuple[str, str]]) -> str:
    """结合条件表与替换动作表解析某个风格的实际动作名前缀。"""
    seed = set(style_conditions.get(style_id, []))
    if seed:
        expanded = _expand_conditions(seed, formulas)
        names = [name for cond, name in condition_effects
                 if cond in expanded]
        prefix = _appearance_prefix(names)
        if prefix:
            return prefix
    return _appearance_prefix(fallback)


def _string_labels(text: str) -> dict[str, str]:
    """只抽取 stringname.idres 里 ``book_fwz_*`` 的显示名。"""
    labels: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if not line or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().lower()
        if key.startswith("book_fwz_"):
            value = value.strip()
            if value:
                labels[key] = value
    return labels


def _card_name_index(text: str, card_ids: set[str]) -> dict[str, str]:
    """``stringname.idres`` 中 ``card_item_<卡牌ID>`` 的显示名 -> 卡牌 ID。"""
    names: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().lower()
        if not key.startswith("card_item_"):
            continue
        card_id = key[len("card_item_"):]
        # 同一张卡还有 card_item_1xxxx 这类“解锁道具”条目，只保留 card.ini
        # 里真实存在的卡牌 ID，避免把道具 ID 当成卡牌 ID。
        if card_id not in card_ids:
            continue
        value = value.strip()
        if value:
            names.setdefault(value, card_id)
    return names


def _book_card_names(text: str) -> dict[str, str]:
    """``desc2.idres`` 的“获取途径：解锁风物志卡牌【…】” -> 书段名。

    书段名是 ``book_fwz_*``，说明键则把 ``book_`` 前缀换成 ``desc_``，
    例如 ``book_fwz_CS_em_jdmz01`` <-> ``desc_fwz_CS_em_jdmz01``。
    这比 ``tool_item.ini`` 的 ``UseCondition`` 更直接：UseCondition 只说明
    “使用这本书需要先拥有哪张卡”，旧武器 / 通用武器也可能满足条件，并不
    代表这张卡本身带外观武技。
    """
    names: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().lower()
        if not key.startswith("desc_fwz_"):
            continue
        match = re.search(r"解锁风物志卡牌【([^】]+)】", value)
        if not match:
            continue
        name = match.group(1).strip()
        # 描述键通常以武技风格 ID 结尾（如 desc_fwz_CS_em_jdmz2005），
        # 书段名则可能是 book_fwz_CS_em_jdmz01；两种都记一份。
        names["book_" + key[len("desc_"):]] = name
        suffix = re.search(r"(\d+)$", key)
        if suffix:
            names[suffix.group(1)] = name
    return names


def _card_has_own_effect(card: dict[str, str], blocks: set[str]) -> bool:
    """卡牌是否有自己的外观效果，用于过滤“只是解锁条件”的卡牌。

    真实客户端里天剑绝刀双刀鞘 / 双剑鞘只挂通用 ``fwz_weapon_daojian01``
    （实际触发 ``light_move_541``），``actioneffect.xml`` 中没有
    ``fwz_weapon_daojian*`` 块；这类卡牌不应被外观书的 UseCondition 误绑。
    饰品（MainType=5）没有 MainSkillID，外观由模型 / 挂件特效承担，直接放行。
    """
    if not card:
        return True
    if card.get("maintype", "").strip() == "5":
        return True
    skill = card.get("mainskillid", "").strip().lower()
    if not skill:
        return True
    # card.ini 有历史拼写错误（如 fwz_wepaon_386），按真实 actioneffect 名修正。
    skill = skill.replace("wepaon", "weapon")
    return any(name.lower().startswith(skill) for name in blocks)


def _style_logicals(text: str) -> dict[str, list[str]]:
    """解析 ``wuji.ini [wuji_skill_waiguan]``：style_id -> 逻辑特效名。"""
    result: dict[str, list[str]] = {}
    section = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith((";", "#", "//")):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower()
            continue
        if section != "wuji_skill_waiguan" or "=" not in line:
            continue
        key, _, value = line.partition("=")
        logical = key.strip()
        if not logical:
            continue
        for style_id in re.split(r"[,;]", value):
            style_id = style_id.strip()
            if style_id and logical not in result.setdefault(style_id, []):
                result[style_id].append(logical)
    return result


def _effect_names(text: str) -> set[str]:
    return {m.group(1) for m in re.finditer(
        r'<EffectItem\b[^>]*\bName="([^"]+)"', text, re.I)}


def _action_sections(text: str) -> set[str]:
    """``zhaoshi_player.ini`` 的动作段落名。"""
    return {match.group(1).strip()
            for match in re.finditer(r"^\s*\[([^\]]+)\]", text, re.M)}


def _strip_cs(name: str) -> str:
    return name[3:] if name.upper().startswith("CS_") else name


def _strip_school(name: str) -> str:
    match = re.match(r"CS_[a-z]{2}_(.+)$", name, re.I)
    return match.group(1) if match else _strip_cs(name)


def _underscore_before_num(name: str) -> str:
    return re.sub(r"([A-Za-z])(\d+)$", r"\1_\2", name)


def _default_stems(logical: str) -> list[str]:
    cs = _strip_cs(logical)
    school = _strip_school(logical)
    stems = [
        logical,
        "wuji_" + logical,
        "wuji_" + cs,
        "wuji_" + school,
        school,
    ]
    # 有些默认块是 bxjf01 -> bxjf01_01 这类带编号段的形式。
    stems.extend([school + "_01", cs + "_01"])
    return list(dict.fromkeys(stems))


def _appearance_stems(logical: str) -> list[str]:
    cs = _strip_cs(logical)
    school = _strip_school(logical)
    school_u = _underscore_before_num(school)
    stems = [
        "fwz_" + logical,
        "fwz_" + cs,
        "fwz_" + school,
        "fwz_" + school_u,
        "fwz_" + logical + "_01",
        "fwz_" + cs + "_01",
        "fwz_" + school + "_01",
        "fwz_" + school_u + "_01",
        "fwz_CS_" + cs,
        "fwz_CS_" + school,
    ]
    return list(dict.fromkeys(stems))


def _names_by_stem(stem: str, blocks: set[str]) -> list[str]:
    if stem in blocks:
        return [stem]
    return sorted(
        name for name in blocks
        if name.startswith(stem + "_") or name.startswith(stem + "-"))


def _pair_by_suffix(default_names: list[str], default_stem: str,
                    appearance_names: list[str], appearance_stem: str
                    ) -> list[tuple[str, str]]:
    if not default_names or not appearance_names:
        return []
    if len(default_names) == 1 and len(appearance_names) == 1:
        return [(default_names[0], appearance_names[0])]
    default_map = {name[len(default_stem):]: name for name in default_names}
    appearance_map = {name[len(appearance_stem):]: name for name in appearance_names}
    pairs = [(default_map[suffix], appearance_map[suffix])
             for suffix in default_map if suffix in appearance_map]
    if not pairs and len(default_names) == len(appearance_names):
        pairs = list(zip(default_names, appearance_names))
    return pairs


def _effect_pairs(logicals: list[str], blocks: set[str]
                  ) -> tuple[list[tuple[str, str]], int]:
    """返回 (特效对, 有匹配的技能数)。"""
    pairs: list[tuple[str, str]] = []
    used_appearance: set[str] = set()
    used_default: set[str] = set()
    matched_skills = 0
    for logical in logicals:
        best: list[tuple[str, str]] = []
        for default_stem in _default_stems(logical):
            default_names = _names_by_stem(default_stem, blocks)
            if not default_names:
                continue
            for appearance_stem in _appearance_stems(logical):
                appearance_names = _names_by_stem(appearance_stem, blocks)
                if not appearance_names:
                    continue
                candidate = _pair_by_suffix(
                    default_names, default_stem,
                    appearance_names, appearance_stem)
                if len(candidate) > len(best):
                    best = candidate
        if not best:
            continue
        matched_skills += 1
        for default_name, appearance_name in best:
            if appearance_name in used_appearance or default_name in used_default:
                continue
            used_appearance.add(appearance_name)
            used_default.add(default_name)
            pairs.append((default_name, appearance_name))
    return pairs, matched_skills


def _discover(res_dir: Path) -> _Discovery:
    tool_data = read_base_asset(res_dir, TOOL_ITEM_PATH)
    condition_data = read_base_asset(res_dir, CONDITION_PATH)
    card_data = read_base_asset(res_dir, CARD_PATH)
    wuji_data = read_base_asset(res_dir, WUJI_PATH)
    effect_data = read_base_asset(res_dir, ACTION_EFFECT_PATH)
    string_data = read_base_asset(res_dir, STRINGNAME_PATH)
    desc_data = read_base_asset(res_dir, DESC2_PATH)
    formula_data = read_base_asset(res_dir, CONDITION_FORMULA_PATH)
    replace_data = read_base_asset(res_dir, SKILL_REPLACE_ACTION_PATH)
    zhaoshi_data = read_base_asset(res_dir, ZHAOSHI_PLAYER_PATH)

    books = _book_style_rows(decode_text(tool_data)) if tool_data else {}
    conditions = _card_rec_conditions(decode_text(condition_data)) if condition_data else {}
    cards = _ini_rows(decode_text(card_data)) if card_data else {}
    strings = decode_text(string_data) if string_data else ""
    card_names = _card_name_index(strings, set(cards)) if strings else {}
    book_cards = _book_card_names(decode_text(desc_data)) if desc_data else {}
    string_labels = _string_labels(strings) if strings else {}
    logicals = _style_logicals(decode_text(wuji_data)) if wuji_data else {}
    blocks = _effect_names(decode_text(effect_data)) if effect_data else set()
    style_conditions = (_func_style_conditions(decode_text(condition_data))
                        if condition_data else {})
    formulas = _formula_rows(decode_text(formula_data)) if formula_data else {}
    condition_effects = (_condition_effects(decode_text(replace_data))
                         if replace_data else [])
    action_names = (_action_sections(decode_text(zhaoshi_data))
                    if zhaoshi_data else set())

    # card:<ID> -> style_id
    item_styles: dict[str, str] = {}
    item_style_options: dict[str, list[str]] = {}
    book_by_style: dict[str, str] = {}
    for section, values in books.items():
        style_id = values.get("wujiindex", "").strip()
        if not style_id:
            continue
        book_by_style.setdefault(style_id, section.lower())
        condition_id = values.get("usecondition", "").strip()
        card_id = ""

        # 优先取外观书说明里明确写出的“解锁风物志卡牌【…】”。
        desc_card = (book_cards.get(style_id)
                     or book_cards.get(section.lower(), ""))
        if desc_card:
            card_id = card_names.get(desc_card, "")

        # 旧客户端没有 desc2.idres 时，退回 UseCondition -> CardRec。
        if not card_id and condition_id:
            for token in re.split(r"[,;|]", condition_id):
                candidate = conditions.get(token.strip(), "")
                if candidate:
                    card_id = candidate
                    break

        if not card_id:
            continue
        # UseCondition 可能只是“拥有某把武器才能使用这本书”，不能据此认定
        # 该武器卡自带外观武技；再检查卡牌自身的 MainSkillID 是否有专属特效。
        if not _card_has_own_effect(cards.get(card_id, {}), blocks):
            continue
        item_styles.setdefault(f"card:{card_id}", style_id)
        options = item_style_options.setdefault(f"card:{card_id}", [])
        if style_id not in options:
            options.append(style_id)

    # 动态发现未内置的风格；已内置的 2005/2021 会覆盖同名结果。
    styles: dict[str, AppearanceStyle] = {}
    for style_id, style_logicals in logicals.items():
        if not style_logicals or not blocks:
            continue
        pairs, matched = _effect_pairs(style_logicals, blocks)
        book_key = book_by_style.get(style_id, "")
        label = string_labels.get(book_key, "") or f"风格 {style_id}"
        fallback_names = [appearance_name for _default, appearance_name in pairs]
        prefix = _style_prefix(style_id, fallback_names, style_conditions,
                               formulas, condition_effects)
        action_matched = 0
        if prefix:
            for logical in style_logicals:
                stem = (prefix + logical).lower()
                if any(name.lower() == stem
                       or name.lower().startswith(stem + "_")
                       for name in action_names):
                    action_matched += 1
            matched = max(matched, action_matched)
        # 有的风格可能只有动作段落、没有可配对的默认/外观 EffectItem；
        # 只要动作覆盖存在，也应保留，交给动作表覆盖处理。
        if not pairs and action_matched == 0:
            continue
        styles[style_id] = AppearanceStyle(
            style_id=style_id,
            label=label,
            effects=tuple(pairs),
            verified=False,
            matched=matched,
            total=len(style_logicals),
            logicals=tuple(style_logicals),
            effect_prefix=prefix,
            action_count=action_matched,
        )
    return _Discovery(item_styles=item_styles, styles=styles,
                      item_style_options=item_style_options)


def _discovery(res_dir: str | Path) -> _Discovery:
    res_dir = Path(res_dir)
    cache_key = os.path.normcase(os.path.abspath(str(res_dir)))
    signature = _source_signature(res_dir)
    cached = _DISCOVERY_CACHE.get(cache_key)
    if cached is not None and cached[0] == signature:
        return cached[1]
    discovery = _discover(res_dir)
    _DISCOVERY_CACHE[cache_key] = (signature, discovery)
    return discovery


def discovered_item_styles(res_dir: str | Path) -> dict[str, str]:
    """返回当前客户端解析出的 ``card:<ID> -> style_id``。"""
    return _discovery(res_dir).item_styles


def styles_for_res(res_dir: str | Path) -> dict[str, AppearanceStyle]:
    """返回当前客户端可用的风格；已内置的验证结果优先。"""
    styles = dict(_discovery(res_dir).styles)
    styles.update(STYLES)
    return styles


def style_for_item_key(key: str, res_dir: str | Path | None = None) -> str:
    """返回资源 key 对应的外观风格 ID；没有映射时返回空串。

    传入 ``res_dir`` 时优先使用客户端数据解析结果，失败再退回内置映射。
    """
    key = (key or "").strip().lower()
    if not key:
        return ""
    if res_dir is not None:
        discovered = discovered_item_styles(res_dir)
        if key in discovered:
            return discovered[key]
    return ITEM_STYLES.get(key, "")


def style_options_for_item_key(
        key: str, res_dir: str | Path | None = None) -> list[str]:
    """返回资源 key 对应的全部外观风格 ID（保持数据表顺序）。

    同一张卡可能解锁多套外观武技，例如盘龙腾焰弓同时有 2006 龙焰和
    2019 墨渊；旧接口只返回第一套，适合默认值，界面需要完整列表时用这里。
    """
    key = (key or "").strip().lower()
    if not key:
        return []
    if res_dir is not None:
        discovery = _discovery(res_dir)
        options = discovery.item_style_options.get(key)
        if options:
            return list(options)
        if key in discovery.item_styles:
            return [discovery.item_styles[key]]
    fallback = ITEM_STYLES.get(key, "")
    return [fallback] if fallback else []


def get_style(style_id: str, res_dir: str | Path | None = None
              ) -> AppearanceStyle | None:
    """按风格 ID 返回定义；传入 res_dir 时使用当前客户端的发现结果。"""
    style_id = (style_id or "").strip()
    if not style_id:
        return None
    if res_dir is not None:
        return styles_for_res(res_dir).get(style_id)
    return STYLES.get(style_id)


def style_label(style_id: str, res_dir: str | Path | None = None) -> str:
    """界面显示用名称；未验证的风格会带“待验证”后缀。"""
    style = get_style(style_id, res_dir)
    if style is None:
        return ""
    return style.label if style.verified else f"{style.label}（待验证）"
