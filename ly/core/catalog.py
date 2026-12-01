"""换装数据目录：从资源包读取装备 / 风物志数据并解析成可浏览条目。

数据链路（2026-12 实测客户端）：

    equipment.ini / card.ini
        ArtPack / ConfigID
            -> itemartstatic.ini（美术 ID）
                -> MaleModel / FemaleModel / Photo
                    -> obj_char_b.package / obj_char_g.package
                    -> obj_weapon.package / obj_npc.package / ...

``equipment.ini`` 本身通常**不含**模型路径，只有 ``ArtPack`` 数字；
``itemartstatic.ini`` 才是“美术 ID -> 模型/图标”的桥梁。旧版代码把两份 ini
按 QName 合并，在真实数据上会拿不到模型，这里改为按 ArtPack / ConfigID 关联。

写盘、备份与冲突检查在 :mod:`ly.core.swapper`。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .pck import PckEntry, PckPackage
from .respaths import (
    decode_text,
    find_asset_exact,
    norm_rel,
    read_asset,
    resolve_asset_path,
    resolve_model_path,
    stem_of,
)

# 换装所需的数据文件（包内路径）
DATA_FILES = {
    "stringname": r"res\text\chineses\stringname.idres",
    "itemartstatic": r"res\share\item\itemartstatic.ini",
    "equipment": r"res\share\item\equipment.ini",
    "card": r"res\share\rule\card.ini",
    "attire_origin": r"res\ini\ui\attire\attire_origin.ini",
    "fashion_suit": r"res\ini\form\fashion_suit.ini",
}

# 真实客户端的首选来源包；演示数据只有一个 ini.package，找不到时会自动回退。
DATA_PACKAGE_HINTS = {
    "stringname": "text.package",
    "itemartstatic": "share.package",
    "equipment": "share.package",
    "card": "share.package",
    "attire_origin": "ini.package",
    "fashion_suit": "ini.package",
}

SOURCE_PACKAGES = ["share.package", "text.package", "ini.package", "icon.package"]
# 可选数据文件：缺失时功能降级，但不应阻止加载真实客户端。
OPTIONAL_DATA_FILES = {"attire_origin", "fashion_suit"}
OBJ_PACKAGE = "obj_char.package"

# 兼容旧接口 / 旧演示数据；真实数据的模型路径解析由 respaths 负责。
MODEL_FIELDS = ("MaleModel", "FemaleModel", "ArtPack", "Model", "EquipPath", "ModelPath")
ICON_FIELDS = ("Photo", "FemalePhoto", "Icon", "ArtIcon", "Image")

REQUIRED_PACKAGES = ("obj_char.package",)
DATA_SOURCE_PACKAGES = ("share.package", "text.package", "ini.package")

_CARD_TYPE_LABELS = {
    "1": "武器",
    "2": "服装",
    "3": "坐骑",
    "4": "饰品",
}

# 换装筛选用的分类。界面只允许同类型互换，分类必须稳定，不能靠装备名猜。
CATEGORY_CLOTHING = "服装"
CATEGORY_WEAPON = "武器"
CATEGORY_MOUNT = "坐骑"
CATEGORY_OTHER = "其他"

SUB_IDENTITY = "身份装"
SUB_CARD_CLOTHING = "风物志·服装"
SUB_CARD_WEAPON = "风物志·武器"
SUB_MOUNT = "战马"

# 身份装分类：与新版“人物属性 -> 服装 -> 身份装”的左侧分类保持一致。
IDENTITY_GROUPS = ("宗派", "势力", "隐世", "世家", "帮会", "生活", "玩法")

# 风物志武器的 11 个类型。ItemType 与 SubType 在真实 card.ini 中一一对应，
# 这里同时保留两套映射：优先 ItemType，缺失时再看 SubType。
WEAPON_TYPES = ("单剑", "双剑", "单刀", "双刀", "短棍", "长棍",
                "匕首", "双刺", "弓", "琴", "长斧")
WEAPON_TYPE_BY_ITEMTYPE = {
    "102": "单剑",
    "105": "双剑",
    "101": "单刀",
    "104": "双刀",
    "108": "短棍",
    "107": "长棍",
    "103": "匕首",
    "106": "双刺",
    "127": "弓",
    "126": "琴",
    "129": "长斧",
}
WEAPON_TYPE_BY_SUBTYPE = {
    "1": "单剑",
    "2": "双剑",
    "3": "单刀",
    "4": "双刀",
    "5": "短棍",
    "6": "长棍",
    "7": "匕首",
    "8": "双刺",
    "9": "弓",
    "10": "琴",
    "11": "长斧",
}

# 身份装按 QName 前缀归属。规则只做“前缀 -> 类别”，不做模糊匹配：
# 真实数据里同名/同前缀的变体很多，模糊匹配会把生活装误判成门派装。
# 顺序有意义：帮会/生活/世家的前缀更具体，必须排在宗派、势力之前。
IDENTITY_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("帮会", (
        "guildleader", "guildlevel", "guildnormalnew",
        "smzb_10", "smzb_11", "smzb_12", "cloth_difengwar",
    )),
    ("生活", (
        "sh_", "kuanggong", "qiaofu", "tiejiang", "liehu",
    )),
    ("世家", (
        "cloth_origin_murong", "cloth_origin_yanmen",
        "cloth_origin_dongfang", "cloth_origin_nangong",
        "cloth_origin_270", "cloth_origin_271",
        "cloth_origin_272", "cloth_origin_273",
        "cloth_origin_294",
        "origin_mrsj", "origin_ymsj", "origin_dfsj", "origin_ngsj",
        "b_s_origin_mrsj", "g_s_origin_mrsj",
        "b_s_origin_ymsj", "g_s_origin_ymsj",
        "b_s_origin_dfsj", "g_s_origin_dfsj",
        "b_s_origin_ngsj", "g_s_origin_ngsj",
    )),
    ("宗派", (
        "shaolin", "wudang", "emei", "gaibang", "junzi",
        "jinyi", "jile", "tangmen",
        "game_eqp_", "newem", "newgb", "newjl", "newjy",
        "newjz", "newsl", "newtm", "newwd",
        "s_shaolin", "s_wudang", "s_emei", "s_gaibang",
        "s_junzi", "s_jinyi", "s_jile", "s_tangmen",
    )),
    ("隐世", (
        "newschool_", "gumu", "xuedao", "huashan", "damo",
        "shenshui", "changfeng", "nianluoba", "wuxian",
        "shenjiy", "xingmiaog", "tianyhg", "wanghuicheng",
        "wuxu", "xingtian", "mingjiao", "tianshan", "kunlun",
        "s_gumu", "s_xuedao", "s_huashan", "s_damo",
        "s_shenshui", "s_changfeng", "s_nianluo", "s_wuxian",
        "s_shenjiy", "s_xingmiaog", "s_tianyhg", "s_whui",
        "s_wuxu", "s_xingtian", "s_mingjiao", "s_tianshan",
        "s_kunlun", "b_origin_kunl",
    )),
    ("势力", (
        # 门派之外的势力：移花宫、桃花岛、徐家庄、万兽山庄、金针沈家、
        # 无根门、天轮寺、青衣阁。
        "yihuagong", "yihua", "taohua", "xujia", "wssz",
        "wanshou", "jinzhen", "jzsj", "wugenmen", "wugen",
        "tianlun", "qyg", "qingyi",
        # 东海/新东海系列。
        "dh_origin", "wujidao", "wuqibao", "lanxige",
        "lianshanzong", "shengsipan", "shenyuegong",
        "qingyinbi", "mojianmen",
        # 其他有明确名称的势力/组织。
        "bgsjh", "biluo", "hongchen", "huangquan", "khd_",
        "yanbang", "origin_guishi", "origin_tiguan", "ttf",
        "origin_yyc", "b_origin_yyc", "g_origin_yyc",
        "b_s_origin_yyc", "g_s_origin_yyc",
        "b_lingxiao_ch", "g_lingxiao_ch",
        "s_jianghu", "s_shashou", "s_bgsjh", "s_taohua",
        "s_wanshou", "s_xujia", "s_yihua", "s_tianlun",
        "s_qyg", "s_jinzhen", "s_wugen",
        # 小体型 / 新东海版本使用 b_s_ / g_s_ 前缀。
        "b_s_mojianmen", "g_s_mojianmen",
        "b_s_qingyinbi", "g_s_qingyinbi",
        "b_s_shengsipan", "g_s_shengsipan",
        "b_s_shenyuegong", "g_s_shenyuegong",
        "b_s_jianghu", "g_s_jianghu",
        "b_yihuagong", "g_qingfang",
        # 南海身份装、西域/北原身份装按势力装处理。
        "cloth_nanhai", "newworld_",
    )),
)


def classify_identity(*names: str) -> str:
    """把身份装名称归入新版服装界面的分类；未知前缀暂归“玩法”。

    真实客户端优先使用 ``attire_origin.ini`` 白名单里的分类；这个前缀规则只在
    白名单缺失（旧客户端 / 演示数据）时兜底，不能作为“当前是否有效”的依据。
    """
    texts = [name.strip().lower() for name in names if name]
    for group, prefixes in IDENTITY_RULES:
        for text in texts:
            if text.startswith(prefixes):
                return group
    return "玩法"


def classify_equipment(equip_type: str, *names: str) -> tuple[str, str, str]:
    """返回 (大类, 子类, 身份装归属)。

    只有 ``Suit`` / ``NewSuit`` 被当作身份装；普通衣服、武器、宝物仍归“其他”，
    继续保留在“全部”列表里，但不参与本次新增的三类筛选。
    """
    kind = (equip_type or "").strip().lower()
    if kind in ("suit", "newsuit"):
        return CATEGORY_CLOTHING, SUB_IDENTITY, classify_identity(*names)
    return CATEGORY_OTHER, "", ""


def classify_card(main_type: str, item_type: str,
                  subtype: str) -> tuple[str, str, str]:
    """返回风物志条目的 (大类, 子类, 武器类型)。"""
    main = (main_type or "").strip()
    if main == "1":
        weapon = (WEAPON_TYPE_BY_ITEMTYPE.get((item_type or "").strip())
                  or WEAPON_TYPE_BY_SUBTYPE.get((subtype or "").strip(), ""))
        return CATEGORY_WEAPON, SUB_CARD_WEAPON, weapon
    if main == "2":
        return CATEGORY_CLOTHING, SUB_CARD_CLOTHING, ""
    if main == "3":
        return CATEGORY_MOUNT, SUB_MOUNT, ""
    return CATEGORY_OTHER, "", ""


# --------------------------------------------------------------------------- #
# 数据模型
# --------------------------------------------------------------------------- #
@dataclass
class ModelPart:
    kind: str = ""
    male: str = ""
    female: str = ""


@dataclass
class ArtItem:
    key: str
    name: str = ""
    qname: str = ""
    art_pack: str = ""
    equip_type: str = ""
    model: str = ""
    icon: str = ""
    sex: str = ""
    extra: dict[str, str] = field(default_factory=dict)
    male_model: str = ""
    female_model: str = ""
    male_icon: str = ""
    female_icon: str = ""
    parts: list[ModelPart] = field(default_factory=list)
    # 换装筛选字段：category 决定“类型”，subcategory 决定“身份装/风物志”，
    # identity_group 与 weapon_type 分别承载身份装归属和武器细分。
    category: str = ""
    subcategory: str = ""
    identity_group: str = ""
    weapon_type: str = ""
    # equipment.ini 的原始 [段名]；attire_origin.ini 白名单有时用段名而不是 QName。
    source_section: str = ""
    _search: str = field(default="", init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self.category:
            self.category, self.subcategory, self.identity_group = \
                classify_equipment(self.equip_type, self.qname, self.key)
        self.parts = [p for p in self.parts if p.male or p.female]
        if not self.parts:
            if self.male_model or self.female_model:
                self.parts = [ModelPart(self.equip_type,
                                        self.male_model or self.model,
                                        self.female_model or self.model)]
            elif self.model:
                # 旧测试 / 旧记录只给一个 model：按单一部件处理
                self.parts = [ModelPart(self.equip_type, self.model, self.model)]
        if not self.male_model:
            self.male_model = next((p.male for p in self.parts if p.male), "")
        if not self.female_model:
            self.female_model = next((p.female for p in self.parts if p.female), "")
        if not self.model:
            self.model = self.male_model or self.female_model
        if not self.icon:
            self.icon = self.male_icon or self.female_icon
        # 预先把可搜索字段拼成一个小写串，列表过滤时不再逐项 lower()。
        self._search = "\0".join(
            (self.name, self.key, self.model, self.icon,
             self.category, self.subcategory,
             self.identity_group, self.weapon_type)).lower()

    def matches(self, text: str) -> bool:
        return text in self._search

    @property
    def type_label(self) -> str:
        """列表 / 详情里显示的分类文本。"""
        if self.subcategory == SUB_IDENTITY:
            return f"身份装·{self.identity_group or '其他'}"
        if self.category == CATEGORY_WEAPON and self.weapon_type:
            return f"风物志·{self.weapon_type}"
        return self.subcategory or self.equip_type or self.category

    def models_for(self, gender: str) -> list[str]:
        paths = []
        for part in self.parts:
            path = part.male if gender == "male" else part.female
            if path and path not in paths:
                paths.append(path)
        if not paths:
            fallback = self.male_model if gender == "male" else self.female_model
            if fallback:
                paths.append(fallback)
        return paths

    def supports_gender(self, gender: str) -> bool:
        if not gender:
            return True
        if gender not in _sex_scope(self.sex):
            return False
        if self.models_for(gender):
            return True
        # 只认“对应性别”的图标；不能用男图标兜底女性，否则只有男模型的
        # 风物志服装会在女性筛选里出现，进而被错误替换。
        icon = self.male_icon if gender == "male" else self.female_icon
        return bool(icon)

    @property
    def label(self) -> str:
        return self.name or self.qname or self.key


@dataclass
class Catalog:
    res_dir: Path
    items: list[ArtItem]
    data_dir: Path
    warnings: list[str] = field(default_factory=list)

    def filter(self, text: str, limit: int = 400,
               gender: str | None = None,
               *, category: str | None = None,
               subcategory: str | None = None,
               identity_group: str | None = None,
               weapon_type: str | None = None) -> list[ArtItem]:
        text = text.strip().lower()
        out = []
        for it in self.items:
            if category and it.category != category:
                continue
            if subcategory and it.subcategory != subcategory:
                continue
            if identity_group and it.identity_group != identity_group:
                continue
            if weapon_type and it.weapon_type != weapon_type:
                continue
            # 性别只约束服装；武器、坐骑不区分性别，避免切性别后整列表消失。
            if gender and it.category == CATEGORY_CLOTHING and \
                    not it.supports_gender(gender):
                continue
            if text and not it.matches(text):
                continue
            out.append(it)
            if len(out) >= limit:
                break
        return out

    def find(self, label: str) -> ArtItem | None:
        for it in self.items:
            if it.label == label:
                return it
        for it in self.items:
            if it.key == label:
                return it
        return None


# --------------------------------------------------------------------------- #
# 文本解析
# --------------------------------------------------------------------------- #
_SECTION_RE = re.compile(r"^\s*\[(.+?)\]\s*$")
_CN_RE = re.compile(r"[\u4e00-\u9fff]")


def parse_ini(text: str) -> dict[str, dict[str, str]]:
    sections: dict[str, dict[str, str]] = {}
    current = ""
    sections[current] = {}
    for raw in text.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith((";", "#", "//")):
            continue
        m = _SECTION_RE.match(line)
        if m:
            current = m.group(1).strip()
            sections.setdefault(current, {})
            continue
        if "=" in line:
            k, _, v = line.partition("=")
            sections.setdefault(current, {})[k.strip()] = v.strip().strip('"')
    return sections


def parse_key_values(text: str) -> dict[str, str]:
    """解析 ``stringname.idres`` 这类 ``key=value`` 文本表（没有 section）。"""
    table: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith(("#", ";", "//")) or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key:
            table[key] = value.strip()
    return table


def parse_r_sections(text: str) -> dict[str, list[str]]:
    """解析 ``attire_origin.ini`` 这类同段内重复 ``r=`` 的列表。

    普通 :func:`parse_ini` 用 dict 保存段内字段，重复的 ``r=`` 会互相覆盖，
    因此身份装白名单必须用这个专用解析器。
    """
    sections: dict[str, list[str]] = {}
    current = ""
    for raw in text.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith((";", "#", "//")):
            continue
        m = _SECTION_RE.match(line)
        if m:
            current = m.group(1).strip()
            sections.setdefault(current, [])
            continue
        if line.lower().startswith("r="):
            value = line.split("=", 1)[1].strip().strip('"')
            if value:
                sections.setdefault(current, []).append(value)
    return sections


_IDENTITY_GROUP_BY_K = {
    "1": "宗派",
    "2": "势力",
    "3": "隐世",
    "4": "帮会",
    "5": "玩法",
    "6": "生活",
    "7": "世家",
    "8": "玩法",
}


def _identity_group_from_section(section: str) -> str:
    """按新版服装界面的分组名解析 attire_origin.ini 的段名。"""
    s = (section or "").strip().lower()
    if s.startswith("school_"):
        return "宗派"
    if s.startswith("force_"):
        return "势力"
    if s.startswith("newschool_"):
        return "隐世"
    if s.startswith("shijia_"):
        return "世家"
    if s == "guild" or s.startswith("guild_"):
        return "帮会"
    if s == "life" or s.startswith("life_"):
        return "生活"
    if s.startswith(("activity_", "play_", "wanfa_")):
        return "玩法"
    return ""


def build_identity_whitelist(
    sections: dict[str, list[str]],
    meta: dict[str, dict[str, str]] | None = None,
) -> dict[str, str]:
    """把 ``attire_origin.ini`` 变成“标识 -> 新版分类”的白名单。

    标识同时收录段名和每个 ``r=`` 值：真实数据里有的段名是
    ``cloth_origin_2701``，而 QName 是 ``b_origin_mrsj_1_1``，两者都要能命中。
    """
    lookup: dict[str, str] = {}
    meta = meta or {}
    for section, names in sections.items():
        group = _identity_group_from_section(section)
        if not group:
            k = (meta.get(section, {}) or {}).get("k", "")
            group = _IDENTITY_GROUP_BY_K.get((k or "").strip(), "")
        if not group:
            continue
        lookup[section.strip().lower()] = group
        for name in names:
            for part in str(name).split(","):
                key = part.strip().lower()
                if key:
                    lookup[key] = group
    return lookup


def filter_identity_items(
    items: list["ArtItem"], lookup: dict[str, str]
) -> tuple[list["ArtItem"], int]:
    """只保留白名单里的身份装，并用白名单分类覆盖前缀推断结果。"""
    if not lookup:
        return items, 0
    kept: list["ArtItem"] = []
    hidden = 0
    for item in items:
        if item.subcategory != SUB_IDENTITY:
            kept.append(item)
            continue
        candidates = (
            item.key.lower(),
            (item.qname or "").lower(),
            (item.source_section or "").lower(),
        )
        group = next((lookup[key] for key in candidates if key in lookup), None)
        if group is None:
            hidden += 1
            continue
        item.identity_group = group
        kept.append(item)
    return kept, hidden


def _find_key(d: dict[str, str], names: tuple[str, ...]) -> str:
    lower = {k.lower(): v for k, v in d.items()}
    for n in names:
        value = lower.get(n.lower(), "")
        if value:
            return value
    return ""


def _sex_scope(value: str) -> set[str]:
    """NeedSex 的真实含义：0=男、1=女、2=男女通用。"""
    text = (value or "").strip().lower()
    if text in ("0", "male", "m", "男"):
        return {"male"}
    if text in ("1", "female", "f", "女"):
        return {"female"}
    return {"male", "female"}


def _has_chinese(text: str) -> bool:
    return bool(_CN_RE.search(text or ""))


def _lookup_string(strings: dict[str, str], key: str) -> str:
    if not key:
        return ""
    value = strings.get(key, "")
    if not value:
        value = strings.get(key.lower(), "")
    return value if _has_chinese(value) else ""


def _display_name(name: str, strings: dict[str, str],
                  candidates: list[str], model_stem: str = "") -> str:
    """装备 Name 常见为数字内部 ID（如 ``10101``），用 stringname 回查中文名。

    旧版界面显示成 ``清音衫 [junzi01]``：中文名来自 stringname 的模型 stem 键，
    方括号里是模型名。stringname 是客户端界面真正显示的名字，优先级高于
    ``equipment.ini`` 的 ``Name``（后者有时是“君子1”这类内部变体名）。
    """
    for key in candidates:
        value = _lookup_string(strings, key)
        if value:
            return value
    if name and _has_chinese(name):
        return name
    if name and name.isdigit() and model_stem:
        return f"{name} [{model_stem}]"
    return name


def _norm_kind(kind: str) -> str:
    text = (kind or "").strip().lower()
    text = text.replace("fashion", "")
    aliases = {
        "coat": "cloth", "shirt": "cloth", "dress": "cloth",
        "helmet": "hat", "cap": "hat",
        "boots": "shoes", "shoe": "shoes",
        "suit": "suit", "weapon": "weapon",
    }
    return aliases.get(text, text)


# --------------------------------------------------------------------------- #
# 数据文件提取
# --------------------------------------------------------------------------- #
def _package_order(res_dir: Path, preferred: str | None) -> list[Path]:
    paths: list[Path] = []
    if preferred:
        path = res_dir / preferred
        if path.is_file():
            paths.append(path)
    for name in SOURCE_PACKAGES:
        path = res_dir / name
        if path.is_file() and path not in paths:
            paths.append(path)
    if res_dir.is_dir():
        for path in sorted(res_dir.glob("*.package")):
            if path not in paths:
                paths.append(path)
    return paths


def _find_entry(pkg: PckPackage, internal: str,
                warnings: list[str] | None = None,
                package_name: str = "") -> PckEntry | None:
    want = internal.replace("/", "\\").lower()
    for entry in pkg.entries:
        if entry.name.replace("/", "\\").lower() == want:
            return entry
    # 兜底：只比较文件名。真实包量大时可能误命中，因此必须留下警告。
    base = want.rsplit("\\", 1)[-1]
    for entry in pkg.entries:
        if entry.name.replace("/", "\\").lower().rsplit("\\", 1)[-1] == base:
            if warnings is not None:
                warnings.append(
                    f"{package_name or pkg.path.name} 中未找到 {internal}，"
                    f"已按文件名兜底命中 {entry.name}")
            return entry
    return None


def extract_data_files(
    res_dir: str | Path,
    *,
    progress: Callable[[int, int, str], None] | None = None,
    data_dir: str | Path | None = None,
) -> tuple[Path, list[str]]:
    """把换装所需 ini 提取到 ``res\\PckData``，返回 (目录, 警告列表)。"""
    res_dir = Path(res_dir)
    out_dir = Path(data_dir) if data_dir else res_dir / "PckData"
    out_dir.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []
    total = len(DATA_FILES)
    opened: dict[Path, PckPackage] = {}
    try:
        for done, (key, internal) in enumerate(DATA_FILES.items(), 1):
            filename = Path(internal).name
            target = out_dir / filename
            found = False
            for pkg_path in _package_order(res_dir, DATA_PACKAGE_HINTS.get(key)):
                pkg = opened.get(pkg_path)
                if pkg is None:
                    try:
                        pkg = PckPackage.open(pkg_path)
                    except Exception as exc:  # noqa: BLE001
                        warnings.append(f"打开 {pkg_path.name} 失败：{exc}")
                        continue
                    opened[pkg_path] = pkg
                entry = _find_entry(pkg, internal, warnings, pkg_path.name)
                if entry is None:
                    continue
                try:
                    target.write_bytes(pkg.read_entry(entry))
                    found = True
                    break
                except Exception as exc:  # noqa: BLE001
                    warnings.append(f"读取 {internal} 失败：{exc}")
            if not found:
                if target.exists():
                    warnings.append(
                        f"未找到数据文件：{internal}，沿用上一次提取的 {filename}")
                else:
                    warnings.append(f"未找到数据文件：{internal}")
            if progress:
                progress(done, total, filename)
    finally:
        for pkg in opened.values():
            pkg.close()
    return out_dir, warnings


# --------------------------------------------------------------------------- #
# 目录构建
# --------------------------------------------------------------------------- #
def _model_data_pairs(value: str) -> list[tuple[str, str]]:
    """解析 ``Weapon,blade_card_001`` / 多部件 ``Hat,..;Cloth,..``。"""
    result: list[tuple[str, str]] = []
    for segment in (value or "").split(";"):
        segment = segment.strip().strip(";")
        if not segment:
            continue
        kind, sep, rest = segment.partition(",")
        if not sep:
            continue
        kind = kind.strip().lstrip(";")
        for path in rest.split(","):
            path = path.strip()
            if path and path.lower() not in ("none", "null", "0"):
                result.append((kind, path))
    return result


def _pair_card_parts(male: list[tuple[str, str]],
                     female: list[tuple[str, str]]) -> list[tuple[str, str, str]]:
    """按部件类型把男女模型配对，返回 [(kind, male_path, female_path)]。"""
    parts: list[tuple[str, str, str]] = []
    used: set[int] = set()
    for kind, path in male:
        key = _norm_kind(kind)
        idx = next((i for i, (fk, _) in enumerate(female)
                    if i not in used and _norm_kind(fk) == key), None)
        if idx is None and len(female) == len(male):
            idx = len(parts) if len(parts) < len(female) else None
        fpath = ""
        if idx is not None:
            used.add(idx)
            fpath = female[idx][1]
        parts.append((kind, path, fpath))
    for idx, (kind, path) in enumerate(female):
        if idx not in used:
            parts.append((kind, "", path))
    return parts


def _art_fields(values: dict[str, str], art: dict[str, dict[str, str]],
                art_lower: dict[str, dict[str, str]], section: str) -> dict[str, str]:
    for key in (values.get("ArtPack", ""), values.get("QName", ""), section):
        if not key:
            continue
        hit = art.get(key) or art_lower.get(key.lower())
        if hit:
            return hit
    return {}


def _field(values: dict[str, str], art_fields: dict[str, str],
           names: tuple[str, ...]) -> str:
    return _find_key(values, names) or _find_key(art_fields, names)


def _build_equipment_items(res_dir: Path, equipment: dict[str, dict[str, str]],
                           art: dict[str, dict[str, str]],
                           strings: dict[str, str]) -> tuple[list[ArtItem], int]:
    items: list[ArtItem] = []
    unresolved = 0
    art_lower = {k.lower(): v for k, v in art.items()}
    for section, values in equipment.items():
        if not section or not values:
            continue
        art_fields = _art_fields(values, art, art_lower, section)
        qname = _find_key(values, ("QName", "Key", "ID")) or section
        kind = _field(values, art_fields, ("EquipType", "Type", "EquipKind"))
        male_raw = _field(values, art_fields, ("MaleModel", "Model", "EquipPath", "ModelPath"))
        female_raw = _field(values, art_fields, ("FemaleModel", "Model", "EquipPath", "ModelPath"))
        category, subcategory, identity_group = classify_equipment(
            kind, qname, section,
            stem_of(male_raw) if male_raw else "",
            stem_of(female_raw) if female_raw else "")
        male_model = resolve_model_path(res_dir, male_raw, kind) if male_raw else ""
        female_model = resolve_model_path(res_dir, female_raw, kind) if female_raw else ""
        male_icon = resolve_asset_path(
            res_dir, _field(values, art_fields, ("Photo", "Icon", "ArtIcon", "Image")))
        female_icon = resolve_asset_path(
            res_dir, _field(values, art_fields, ("FemalePhoto",)))
        if male_raw and not male_model:
            unresolved += 1
        if female_raw and not female_model:
            unresolved += 1
        if not (male_model or female_model or male_icon or female_icon):
            continue
        name = _find_key(values, ("Name", "QName", "Text", "DisplayName"))
        model_stem = stem_of(female_model or male_model) if (female_model or male_model) else ""
        name = _display_name(
            name, strings,
            [qname, section, values.get("ArtPack", ""),
             stem_of(male_model), stem_of(female_model), stem_of(male_icon)],
            model_stem)
        parts = []
        if male_model or female_model:
            parts.append(ModelPart(kind, male_model, female_model))
        display_type = kind
        if category == CATEGORY_CLOTHING:
            display_type = f"身份装·{identity_group or '其他'}"
        items.append(ArtItem(
            key=qname.lower(), name=name or qname, qname=qname,
            art_pack=values.get("ArtPack", ""), equip_type=display_type,
            model=female_model or male_model, icon=female_icon or male_icon,
            sex=_find_key(values, ("NeedSex", "Sex", "Gender")),
            extra=values, male_model=male_model, female_model=female_model,
            male_icon=male_icon, female_icon=female_icon, parts=parts,
            category=category, subcategory=subcategory,
            identity_group=identity_group, source_section=section,
        ))
    return items, unresolved


def _build_card_items(res_dir: Path, card: dict[str, dict[str, str]],
                      art: dict[str, dict[str, str]],
                      strings: dict[str, str]) -> tuple[list[ArtItem], int]:
    items: list[ArtItem] = []
    unresolved = 0
    art_lower = {k.lower(): v for k, v in art.items()}
    for section, values in card.items():
        if not section or not values:
            continue
        main_type = values.get("MainType", "")
        label = _CARD_TYPE_LABELS.get(main_type, "风物志")
        category, subcategory, weapon_type = classify_card(
            main_type, values.get("ItemType", ""), values.get("SubType", ""))
        if category == CATEGORY_WEAPON:
            equip_type = (f"风物志·{weapon_type}" if weapon_type
                          else "风物志·武器")
        elif category == CATEGORY_MOUNT:
            equip_type = SUB_MOUNT
        elif label == "风物志":
            equip_type = "风物志"
        else:
            equip_type = f"风物志·{label}"
        art_fields = _art_fields(values, art, art_lower,
                                 values.get("ConfigID", ""))
        male_raw = _model_data_pairs(values.get("MaleModelData", ""))
        female_raw = _model_data_pairs(values.get("FemaleModelData", ""))
        if not male_raw and not female_raw:
            male_raw = [(label, _find_key(art_fields, ("MaleModel",)))]
            female_raw = [(label, _find_key(art_fields, ("FemaleModel",)))]
        parts: list[ModelPart] = []
        for kind, male_path, female_path in _pair_card_parts(male_raw, female_raw):
            male_model = resolve_model_path(res_dir, male_path, kind) if male_path else ""
            female_model = resolve_model_path(res_dir, female_path, kind) if female_path else ""
            if male_path and not male_model:
                unresolved += 1
            if female_path and not female_model:
                unresolved += 1
            if male_model or female_model:
                parts.append(ModelPart(kind, male_model, female_model))
        # 风物志卡牌图标统一在 gui\special\card\<段号>.png；实测 MainType 1/2/3
        # 全部命中。不能用 itemartstatic 的段号兜底：card.ini 的段号会和武器
        # 美术 ID 撞车，导致衣服/坐骑显示成武器图标。
        card_icon = ""
        if section.isdigit():
            card_icon = resolve_asset_path(
                res_dir, rf"gui\special\card\{section}.png")
        has_male = any(p.male for p in parts)
        has_female = any(p.female for p in parts)
        if card_icon:
            # 卡牌图标是男女共用图；但 male_icon/female_icon 还参与性别判断，
            # 所以只给实际有模型的性别赋值。没有模型时仅用于展示。
            male_icon = card_icon if has_male else ""
            female_icon = card_icon if has_female else ""
            if not has_male and not has_female:
                male_icon = female_icon = card_icon
        else:
            male_icon = resolve_asset_path(
                res_dir, _find_key(art_fields, ("Photo", "Icon", "ArtIcon", "Image")))
            female_icon = resolve_asset_path(
                res_dir, _find_key(art_fields, ("FemalePhoto",)))
        if not (parts or male_icon or female_icon):
            continue
        male_model = next((p.male for p in parts if p.male), "")
        female_model = next((p.female for p in parts if p.female), "")
        model_stem = stem_of(female_model or male_model) if (female_model or male_model) else ""
        candidates = []
        if section.isdigit():
            candidates.extend([f"card_item_{section}",
                               f"card_item_{int(section) + 10000}"])
        candidates.extend([values.get("ConfigID", ""), values.get("QName", ""),
                           stem_of(male_model), stem_of(female_model), stem_of(male_icon)])
        name = _display_name(values.get("Name", "").strip(), strings,
                             candidates, model_stem)
        items.append(ArtItem(
            key=f"card:{section.lower()}", name=name or section,
            qname=section, art_pack=values.get("ConfigID", ""),
            equip_type=equip_type, model=female_model or male_model,
            icon=female_icon or male_icon, sex="",
            extra=values, male_model=male_model, female_model=female_model,
            male_icon=male_icon, female_icon=female_icon, parts=parts,
            category=category, subcategory=subcategory,
            weapon_type=weapon_type,
        ))
    return items, unresolved


def load_catalog(
    res_dir: str | Path,
    *,
    progress: Callable[[int, int, str], None] | None = None,
    data_dir: str | Path | None = None,
) -> Catalog:
    res_dir = Path(res_dir)
    data_dir_path, warnings = extract_data_files(
        res_dir, progress=progress, data_dir=data_dir)

    def read_table(filename: str) -> str:
        path = data_dir_path / filename
        if not path.is_file():
            return ""
        try:
            return decode_text(path.read_bytes())
        except OSError as exc:
            warnings.append(f"读取 {filename} 失败：{exc}")
            return ""

    strings = parse_key_values(read_table("stringname.idres"))
    art = parse_ini(read_table("itemartstatic.ini"))
    equipment = parse_ini(read_table("equipment.ini"))
    card = parse_ini(read_table("card.ini"))
    attire_text = read_table("attire_origin.ini")
    attire_sections = parse_r_sections(attire_text)
    attire_meta = parse_ini(attire_text)
    identity_lookup = build_identity_whitelist(attire_sections, attire_meta)
    # 新版服装界面的“玩法”分类来自 fashion_suit.ini 的 [activity]，
    # 它不放在 attire_origin.ini 里；其它 section 含旧小体型/活动变体，不能整体采用。
    fashion_text = read_table("fashion_suit.ini")
    fashion_sections = parse_r_sections(fashion_text)
    for name in fashion_sections.get("activity", []):
        for part in str(name).split(","):
            key = part.strip().lower()
            if key:
                identity_lookup[key] = "玩法"

    items, unresolved_eq = _build_equipment_items(res_dir, equipment, art, strings)
    hidden_identity = 0
    if attire_sections:
        items, hidden_identity = filter_identity_items(items, identity_lookup)
    card_items, unresolved_card = _build_card_items(res_dir, card, art, strings)
    # 演示数据 / 旧配置里 card.ini 可能与 equipment.ini 指向同一个 QName 和模型；
    # 名称与主模型都相同时只保留装备条目，避免列表里出现两遍。
    existing = {(it.name.lower(), norm_rel(it.model)) for it in items}
    items.extend(it for it in card_items
                 if (it.name.lower(), norm_rel(it.model)) not in existing)
    items.sort(key=lambda x: (x.name.lower(), x.key))

    if hidden_identity:
        warnings.append(
            f"已按新版服装界面隐藏 {hidden_identity} 件不在当前白名单中的旧身份装"
            "（attire_origin.ini + fashion_suit.ini[activity]）。")
    if unresolved_eq or unresolved_card:
        warnings.append(
            f"有 {unresolved_eq + unresolved_card} 个模型字段未能在资源包中定位，"
            "这些条目仍可浏览，但不会参与替换。")
    if not items:
        warnings.append("未能从资源中解析出装备数据（可能不是完整客户端或版本不同）。")
    return Catalog(res_dir=res_dir, items=items, data_dir=data_dir_path,
                   warnings=warnings)


# --------------------------------------------------------------------------- #
# 资源查找 / 预览
# --------------------------------------------------------------------------- #
def find_asset(res_dir: Path, relpath: str) -> Path | bool:
    """在磁盘或资源包内查找某个资源，命中返回 Path（磁盘）或 True（包内）。"""
    if not relpath:
        return False
    rel = relpath.replace("/", "\\")
    disk_rel = rel[4:] if rel.lower().startswith("res\\") else rel
    direct = Path(res_dir) / disk_rel
    if direct.is_file():
        return direct
    if find_asset_exact(Path(res_dir), rel) is not None:
        return True
    return False


def read_asset_bytes(res_dir: Path, relpath: str) -> bytes | None:
    return read_asset(Path(res_dir), relpath)


