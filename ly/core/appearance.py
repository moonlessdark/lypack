"""外观武技书（整套技能特效）的映射与发现。

外观武技书不是给单个技能换特效，而是解锁一个“风格”，由客户端把该风格下
每个技能的默认特效替换成对应的外观特效。真实客户端里可以看到成对的特效块：

    CS_em_jdmz01  -> 默认技能特效
    fwz_CS_em_jdmz01 -> 莲华外观技能特效

资源与风格的绑定优先从客户端数据自动解析：

    tool_item.ini 的 book_fwz_*  ->  WuJiIndex / UseCondition
    condition.ini 的 CardRec       ->  Para1 = 卡牌 ID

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

from .respaths import decode_text, read_asset


TOOL_ITEM_PATH = r"res\share\item\tool_item.ini"
CONDITION_PATH = r"res\share\rule\condition.ini"
WUJI_PATH = r"res\share\skill\jingmai\wuji.ini"
STRINGNAME_PATH = r"res\text\chineses\stringname.idres"
ACTION_EFFECT_PATH = r"res\ini\effect\effectcontent\actioneffect.xml"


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


_DISCOVERY_CACHE: dict[str, tuple[tuple, _Discovery]] = {}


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
    tool_data = read_asset(res_dir, TOOL_ITEM_PATH)
    condition_data = read_asset(res_dir, CONDITION_PATH)
    wuji_data = read_asset(res_dir, WUJI_PATH)
    effect_data = read_asset(res_dir, ACTION_EFFECT_PATH)
    string_data = read_asset(res_dir, STRINGNAME_PATH)

    books = _book_style_rows(decode_text(tool_data)) if tool_data else {}
    conditions = _card_rec_conditions(decode_text(condition_data)) if condition_data else {}
    string_labels = _string_labels(decode_text(string_data)) if string_data else {}
    logicals = _style_logicals(decode_text(wuji_data)) if wuji_data else {}
    blocks = _effect_names(decode_text(effect_data)) if effect_data else set()

    # card:<ID> -> style_id
    item_styles: dict[str, str] = {}
    book_by_style: dict[str, str] = {}
    for section, values in books.items():
        style_id = values.get("wujiindex", "").strip()
        if not style_id:
            continue
        book_by_style.setdefault(style_id, section.lower())
        condition_id = values.get("usecondition", "").strip()
        if not condition_id:
            continue
        for token in re.split(r"[,;|]", condition_id):
            card_id = conditions.get(token.strip())
            if card_id:
                item_styles.setdefault(f"card:{card_id}", style_id)
                break

    # 动态发现未内置的风格；已内置的 2005/2021 会覆盖同名结果。
    styles: dict[str, AppearanceStyle] = {}
    for style_id, style_logicals in logicals.items():
        if not style_logicals or not blocks:
            continue
        pairs, matched = _effect_pairs(style_logicals, blocks)
        if not pairs:
            continue
        book_key = book_by_style.get(style_id, "")
        label = string_labels.get(book_key, "") or f"风格 {style_id}"
        styles[style_id] = AppearanceStyle(
            style_id=style_id,
            label=label,
            effects=tuple(pairs),
            verified=False,
            matched=matched,
            total=len(style_logicals),
        )
    return _Discovery(item_styles=item_styles, styles=styles)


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
