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

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import appearance
from .cache import (
    CATALOG_CACHE_SCHEMA,
    cache_key,
    read_object,
    write_object,
)
from .effectplan import (ACTION_EFFECT_PATH, parse_card_effect_models,
                         parse_effect_item_models)
from .pck import PckEntry, PckPackage
from .respaths import (
    decode_text,
    find_asset_exact,
    norm_rel,
    read_asset,
    resolve_asset_path,
    resolve_model_path,
    resolve_weapon_sheaths,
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
    # 普通坐骑（鹿 / 牛 / 骆驼 / 机关 / 趣味坐骑）：
    # new_ride.ini 定义坐骑，show_ride.ini 给出游戏内分组。
    "new_ride": r"res\share\ride\new_ride.ini",
    "show_ride": r"res\share\ride\show_ride.ini",
    # 身份装分组名（少林/武当/移花宫/西山古墓…）。真实客户端把中文名放在
    # interface.idres / phrase.idres，attire_origin.ini 只提供分组 key。
    "interface": r"res\text\chineses\interface.idres",
    "phrase": r"res\text\chineses\phrase.idres",
}

# “特殊身份装”的判定来源：这些表里的身份装是商城/商店购买或兑换的。
# 只用于分类，不参与模型解析，因此不加入 DATA_FILES、也不写入 PckData。
SPECIAL_SHOP_TABLES = (
    r"res\share\trade\shop.ini",
    r"res\share\trade\shopsingle.ini",
    r"res\share\trade\shopsingleconfig.ini",
    r"res\share\sweetemploy\shop\shopitem.ini",
    r"res\share\task\origin\origin_marry_item.ini",
    r"res\share\rule\attributemall\attributemall.ini",
)

# 普通门派/帮会/生活成长线即使出现在商店里，也不算“特殊身份装”。
_SPECIAL_SHOP_SCHOOL_RE = re.compile(
    r"^(?:shaolin|wudang|emei|gaibang|junzi|jinyi|jile|tangmen)\d+$", re.I)
_SPECIAL_SHOP_GUILD_RE = re.compile(
    r"^(?:guildlevel\d+|guildleader(?:new)?|guildnormalnew)$", re.I)

# 真实客户端的首选来源包；演示数据只有一个 ini.package，找不到时会自动回退。
DATA_PACKAGE_HINTS = {
    "stringname": "text.package",
    "itemartstatic": "share.package",
    "equipment": "share.package",
    "card": "share.package",
    "new_ride": "share.package",
    "show_ride": "share.package",
    "attire_origin": "ini.package",
    "fashion_suit": "ini.package",
    "interface": "text.package",
    "phrase": "text.package",
}

SOURCE_PACKAGES = ["share.package", "text.package", "ini.package", "icon.package"]
# 可选数据文件：缺失时功能降级，但不应阻止加载真实客户端。
OPTIONAL_DATA_FILES = {
    "attire_origin", "fashion_suit", "new_ride", "show_ride",
    "interface", "phrase"}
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
CATEGORY_ACCESSORY = "饰品"
CATEGORY_OTHER = "其他"

SUB_IDENTITY = "身份装"
# 商店/商城在售、但不是普通门派/帮会/生活成长线的身份装。
# 仍按“身份装”的整身模型处理，换装时可与普通身份装互转。
SUB_IDENTITY_SPECIAL = "特殊身份装"
SUB_CARD_CLOTHING = "风物志·服装"
SUB_CARD_WEAPON = "风物志·武器"
SUB_CARD_ACCESSORY = "风物志"
SUB_MOUNT = "战马"

# 普通坐骑的界面分组来自 share\ride\show_ride.ini 的 [mount_list]：
# mg_horse=马、mg_rare_beast=珍兽、mg_machine=机关、mg_funny=趣味。
# 风物志战马（card.ini MainType=3）也归入“战马”，两类坐骑共用同一套换装流程。
MOUNT_GROUP_LABELS = {
    "mg_horse": SUB_MOUNT,
    "mg_rare_beast": "珍兽",
    "mg_machine": "机关",
    "mg_funny": "趣味",
}
MOUNT_SUBCATEGORIES = (SUB_MOUNT, "珍兽", "机关", "趣味")

# card.ini 的 MainType=5 是“挂件”，实际部位由 SubType 区分。
# 五个部位都归入“饰品 -> 风物志”，由“细分”再次筛选。
ACCESSORY_PARTS = ("手部", "腰部", "背部", "披风", "面具")
_CARD_SUBTYPE_LABELS = {
    "1": "手部",
    "2": "腰部",
    "3": "背部",
    "4": "披风",
    "5": "面具",
}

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
        # 门派之外的势力：移花宫、第一轩（旧桃花岛）、徐家庄、百兽庄、金针沈家、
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


# 星垂城宗派校服：八大宗派各 3 套，QName 形如 ``newsl01`` / ``newwd01``。
# 2021 十周年资料片“驰援星垂”投放，2024-12 重新上架到各宗派“宗派高阶兑换”。
# 游戏资源里 equipment.ini 统一叫“8月版本X门派装”，界面按三档身份展示。
STAR_CITY_RE = re.compile(r"^(new[a-z]{2})(0[1-3])$")
STAR_CITY_TIERS = {
    "01": "低级弟子",
    "02": "中级弟子",
    "03": "高级弟子",
}

# attire_origin.ini 的段名 -> 新版服装界面的二级分组名。
# 真实客户端优先从 text.package 的 interface.idres / phrase.idres 读取；
# 这里保留一份同值兜底，保证旧客户端 / 演示数据仍能正常分组。
IDENTITY_SUBGROUP_LABELS = {
    "school_shaolin": "少林",
    "school_wudang": "武当",
    "school_emei": "峨眉",
    "school_junzi": "君子堂",
    "school_junzitang": "君子堂",
    "school_jinyi": "锦衣卫",
    "school_jinyiwei": "锦衣卫",
    "school_jile": "极乐谷",
    "school_jilegu": "极乐谷",
    "school_gaibang": "丐帮",
    "school_tangmen": "唐门",
    "school_mingjiao": "明教",
    "school_tianshan": "天山派",
    "school_kunlun": "昆仑派",
    "school_xingtianbao": "刑天城",
    "school_wuxu": "巫墟",
    "school_wumenpai": "无门派",
    "force_yihua": "移花宫",
    "force_taohua": "第一轩",
    "force_xujia": "徐家庄",
    "force_wugen": "无根门",
    "force_wanshou": "百兽庄",
    "force_jinzhen": "金针沈家",
    "force_tianlun": "天轮寺",
    "force_qingyi": "青衣阁",
    "newschool_gumu": "西山古墓",
    "newschool_xuedao": "血刀堂",
    "newschool_nianluo": "念萝坝",
    "newschool_changfeng": "长风镖局",
    "newschool_huashan": "华山派",
    "newschool_shenshui": "神水宫",
    "newschool_wuxian": "五仙教",
    "newschool_damo": "达摩派",
    "newschool_shenji": "神机营",
    "newschool_xingmiao": "星渺阁",
    "newschool_tianya": "天涯海阁",
    "newschool_wanghui": "望辉洲",
    "newschool_shenjihui": "长乐坊",
    "guild": "帮会装",
    "life": "生活装",
    "shijia_murong": "慕容世家",
    "shijia_yanmen": "燕门世家",
    "shijia_dongfang": "东方世家",
    "shijia_nangong": "南宫世家",
}

# fashion_suit.ini 与 attire_origin.ini 对同一门派使用了不同段名。
IDENTITY_SECTION_ALIASES = {
    "school_junzitang": "school_junzi",
    "school_jinyiwei": "school_jinyi",
    "school_jilegu": "school_jile",
}


@dataclass(frozen=True)
class IdentityRule:
    """一个身份装分组：大类、二级分组（门派/势力/世家名）与排序位置。"""

    group: str
    subgroup: str = ""
    order: int = 0


def _identity_subgroup_label(section: str,
                             labels: dict[str, str] | None = None) -> str:
    key = (section or "").strip().lower()
    labels = labels or {}
    return labels.get(key) or IDENTITY_SUBGROUP_LABELS.get(key, "")


def _identity_rule_for_section(
    section: str,
    meta: dict[str, dict[str, str]] | None,
    labels: dict[str, str] | None,
    order: int,
) -> IdentityRule | None:
    group = _identity_group_from_section(section)
    if not group:
        k = ((meta or {}).get(section, {}) or {}).get("k", "")
        group = _IDENTITY_GROUP_BY_K.get((k or "").strip(), "")
    if not group:
        return None
    return IdentityRule(group, _identity_subgroup_label(section, labels), order)


def build_identity_rules(
    sections: dict[str, list[str]],
    meta: dict[str, dict[str, str]] | None = None,
    labels: dict[str, str] | None = None,
) -> dict[str, IdentityRule]:
    """把 ``attire_origin.ini`` 变成“标识 -> 分组规则”。

    标识同时收录段名和每个 ``r=`` 值；``order`` 采用 ini 中出现顺序，
    这样界面按分组排序时与客户端左侧分类顺序一致。
    """
    rules: dict[str, IdentityRule] = {}
    meta = meta or {}
    for order, (section, names) in enumerate(sections.items()):
        rule = _identity_rule_for_section(section, meta, labels, order)
        if rule is None:
            continue
        rules[section.strip().lower()] = rule
        for name in names:
            for part in str(name).split(","):
                key = part.strip().lower()
                if key:
                    rules[key] = rule
    return rules


def add_star_city_rules(
    rules: dict[str, IdentityRule],
    fashion_sections: dict[str, list[str]],
    labels: dict[str, str] | None = None,
) -> list[str]:
    """把 ``fashion_suit.ini`` 里宗派段的 ``newXX01..03`` 补进白名单。

    星垂城三套校服没有写进 ``attire_origin.ini``，但 ``fashion_suit.ini``
    的 ``[school_*]`` 段和游戏内“星垂城商店”都有它们。只收 01/02/03 三档，
    不收 ``newXX10``（旧活动/特殊变体）和 ``s_*`` 小体型旧装。
    返回新增的 QName 列表，便于日志/测试。
    """
    added: list[str] = []
    next_order = max((r.order for r in rules.values()), default=-1) + 1
    for section, names in fashion_sections.items():
        section_key = section.strip().lower()
        if _identity_group_from_section(section) != "宗派":
            continue
        base = rules.get(section_key)
        if base is None:
            alias = IDENTITY_SECTION_ALIASES.get(section_key, "")
            base = rules.get(alias) if alias else None
        if base is None:
            base = _identity_rule_for_section(
                section, None, labels, next_order)
            if base is None:
                continue
            next_order += 1
        for name in names:
            for part in str(name).split(","):
                key = part.strip().lower()
                if STAR_CITY_RE.match(key) and key not in rules:
                    rules[key] = base
                    added.append(key)
    return added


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
    """返回风物志条目的 (大类, 子类, 细分)；细分为武器类型或饰品部位。"""
    main = (main_type or "").strip()
    if main == "1":
        weapon = (WEAPON_TYPE_BY_ITEMTYPE.get((item_type or "").strip())
                  or WEAPON_TYPE_BY_SUBTYPE.get((subtype or "").strip(), ""))
        return CATEGORY_WEAPON, SUB_CARD_WEAPON, weapon
    if main == "2":
        return CATEGORY_CLOTHING, SUB_CARD_CLOTHING, ""
    if main == "3":
        return CATEGORY_MOUNT, SUB_MOUNT, ""
    if main == "5":
        part = _CARD_SUBTYPE_LABELS.get((subtype or "").strip(), "")
        if part:
            return CATEGORY_ACCESSORY, SUB_CARD_ACCESSORY, part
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
    # identity_group 承载身份装归属，detail_type 承载“细分”（武器类型 / 饰品部位）。
    category: str = ""
    subcategory: str = ""
    identity_group: str = ""
    identity_subgroup: str = ""
    identity_order: int = 0
    identity_tier: int = 0
    detail_type: str = ""
    # 卡牌附带的额外特效：模型自带的 EffectModel 与 actioneffect.xml 的
    # card<段号> 动作特效（例如冰晶莲华的 light_move_1395 莲花）。
    model_effect: str = ""
    action_effects: list[str] = field(default_factory=list)
    # 卡牌 MainSkillID / FemaleSkillID / effect_id 指向的专属特效块模型名
    # （如星沉渊的 fwz_weapon_1697），只用于目录显示与搜索，不参与 card<ID> 复制。
    exclusive_effects: list[str] = field(default_factory=list)
    # 是否为 13 件镇派神兵之一；列表名称前据此显示 ⚔ 标识。
    is_zhenpai: bool = False
    # 外观武技书风格 ID（如 2005 = 金顶绵掌·莲华）；没有映射时为空。
    appearance_style: str = ""
    appearance_style_label: str = ""
    # equipment.ini 的原始 [段名]；attire_origin.ini 白名单有时用段名而不是 QName。
    source_section: str = ""
    # 数据里引用、但资源包中找不到的模型名。界面用它在列表和详情里标注
    # “模型缺失”，避免用户选中后才得到一个笼统的“没有可替换的资源”。
    missing_models: list[str] = field(default_factory=list)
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
        self._rebuild_search()

    def _rebuild_search(self) -> None:
        """重建可搜索串；分类被重新标记后也要调用，否则搜不到新分类名。"""
        self._search = "\0".join(
            (self.name, self.key, self.model, self.icon,
             self.category, self.subcategory,
             self.identity_group, self.identity_subgroup,
             self.detail_type, self.effect_label,
             self.appearance_label,
             "镇派神兵" if self.is_zhenpai else "")).lower()

    def matches(self, text: str) -> bool:
        return text in self._search

    @property
    def effect_label(self) -> str:
        """模型自带特效 + 动作特效 + 卡牌专属特效，去重后用顿号连接。"""
        names: list[str] = []
        if self.model_effect:
            names.append(self.model_effect)
        for name in (*self.action_effects, *self.exclusive_effects):
            if name and name not in names:
                names.append(name)
        return "、".join(names)

    @property
    def appearance_label(self) -> str:
        """外观武技风格名；没有映射时为空串。"""
        return self.appearance_style_label

    @property
    def type_label(self) -> str:
        """列表 / 详情里显示的分类文本。"""
        if self.subcategory == SUB_IDENTITY_SPECIAL:
            return SUB_IDENTITY_SPECIAL
        if self.subcategory == SUB_IDENTITY:
            label = f"身份装·{self.identity_group or '其他'}"
            if self.identity_subgroup:
                label += f"·{self.identity_subgroup}"
            return label
        if (self.category in (CATEGORY_WEAPON, CATEGORY_ACCESSORY)
                and self.detail_type):
            return f"风物志·{self.detail_type}"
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
    def has_model(self) -> bool:
        """是否有任一性别 / 部件的模型。

        只有图标、没有模型的条目仍可浏览，但不能参与换装；界面据此标注
        “模型缺失”。不能用 ``model`` 判断：饰品等 composite 入口在解析失败时
        也可能留下空串，统一看解析后的部件列表更可靠。
        """
        return bool(self.male_model or self.female_model
                    or any(p.male or p.female for p in self.parts))

    @property
    def face_effect_id(self) -> str:
        """面具的 ``FaceBuffEffectID``；非空说明外观由面部特效实现。

        风物志面具在 card.ini 里没有模型字段，只写 buf_fwz_{b,g}_face*；
        这类条目不能按模型换装，界面应显示“面部特效”而不是“模型缺失”。
        """
        return _find_key(self.extra, (
            "MaleFaceBuffEffectID", "FemaleFaceBuffEffectID")).strip()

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
               detail_type: str | None = None,
               has_appearance: bool | None = None) -> list[ArtItem]:
        text = text.strip().lower()
        sort_identity = bool(
            subcategory in (SUB_IDENTITY, SUB_IDENTITY_SPECIAL)
            or identity_group)
        out = []
        for it in self.items:
            if category and it.category != category:
                continue
            if subcategory and it.subcategory != subcategory:
                continue
            if identity_group and it.identity_group != identity_group:
                continue
            if detail_type and it.detail_type != detail_type:
                continue
            if has_appearance is not None and \
                    bool(it.appearance_style) != has_appearance:
                continue
            # 性别只约束服装；武器、坐骑不区分性别，避免切性别后整列表消失。
            if gender and it.category == CATEGORY_CLOTHING and \
                    not it.supports_gender(gender):
                continue
            if text and not it.matches(text):
                continue
            out.append(it)
            # 非身份装保持原来的“够数即停”，避免“全部”列表为了排序扫 2.9 万条。
            if not sort_identity and len(out) >= limit:
                break
        # 身份装按“大类 -> 门派/势力/世家 -> 名称”排序，避免少林/武当/峨眉
        # 的衣服按服装名混在一起；其他类型仍按名称排序。
        if sort_identity:
            group_order = {name: index
                           for index, name in enumerate(IDENTITY_GROUPS)}
            out.sort(key=lambda it: (
                group_order.get(it.identity_group, len(IDENTITY_GROUPS)),
                it.identity_order,
                it.identity_tier,
                it.name.lower(),
                it.key,
            ))
        else:
            out.sort(key=lambda it: (it.name.lower(), it.key))
        return out[:limit]

    def find(self, label: str) -> ArtItem | None:
        for it in self.items:
            if it.label == label:
                return it
        return self.find_by_key(label)

    def find_by_key(self, key: str) -> ArtItem | None:
        for it in self.items:
            if it.key == key:
                return it
        return None


# --------------------------------------------------------------------------- #
# 文本解析
# --------------------------------------------------------------------------- #
_SECTION_RE = re.compile(r"^\s*\[(.+?)\]\s*$")
_CN_RE = re.compile(r"[\u4e00-\u9fff]")

# 限时外观在客户端名称里带“（N天）”后缀（如“墨子剑鞘（1天）”）。
# 这类资源到期后失效，换到角色上会在到期后变回默认外观，必须从目录移除。
# 2026-12-31：原始 Name 还有“（镇派神兵7天）”这类括号内含前缀的写法，
# 只要括号内出现“数字+天”就按限时处理。
_DAY_LIMIT_RE = re.compile(r"[（(][^（）()]*\d+\s*天\s*[）)]")


def is_day_limited(name: str) -> bool:
    """名称是否带天数限制；只认括号内的“数字 + 天”，避免误伤普通名称。"""
    return bool(_DAY_LIMIT_RE.search(name or ""))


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

    这是保持旧接口的浅层字典；需要二级分组时用 :func:`build_identity_rules`。
    """
    return {key: rule.group
            for key, rule in build_identity_rules(sections, meta).items()}


def filter_identity_items(
    items: list["ArtItem"], lookup: dict[str, str | IdentityRule]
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
        rule = next((lookup[key] for key in candidates if key in lookup), None)
        if rule is None:
            hidden += 1
            continue
        if isinstance(rule, IdentityRule):
            item.identity_group = rule.group
            item.identity_subgroup = rule.subgroup
            item.identity_order = rule.order
        else:
            item.identity_group = rule
        kept.append(item)
    return kept, hidden


def _collect_special_shop_keys(
    res_dir: Path,
    items: list["ArtItem"],
) -> set[str]:
    """收集商店/商城在售的特殊身份装键。

    只从商店表里取“实际商品”，再排除普通成长线：
    - 星垂城 ``newXX01..03``、门派 N 级封武装、帮会等级装、生活职业装；
    - 冰晖裳、遁入永夜、桃花岛、花粉、情侣佣兵、婚礼喜服等保留。

    返回的是 ``ArtItem.key``，调用方还需要用 ``key/qname/source_section``
    三个别名去匹配，因为商店表有时写段名（``cloth_nightwar_001``），
    有时写 QName（``nightwar_sf_black``）。
    """
    alias_to_keys: dict[str, set[str]] = {}
    for item in items:
        if item.subcategory != SUB_IDENTITY:
            continue
        for alias in (item.key, item.qname, item.source_section):
            alias = (alias or "").strip().lower()
            if alias:
                alias_to_keys.setdefault(alias, set()).add(item.key)

    if not alias_to_keys:
        return set()

    # shopsingleconfig.ini 把“包装道具”映射到真实商品；先建表再展开。
    wrappers: dict[str, str] = {}
    data = read_asset(res_dir, r"res\share\trade\shopsingleconfig.ini")
    if data:
        current = ""
        for raw in decode_text(data).splitlines():
            line = raw.strip().lstrip("\ufeff")
            match = _SECTION_RE.match(line)
            if match:
                current = match.group(1).strip().lower()
                continue
            if current and line.lower().startswith("r="):
                actual = line.split("=", 1)[1].split(";", 1)[0].strip().lower()
                if actual:
                    wrappers[current] = actual

    found: set[str] = set()
    for rel in SPECIAL_SHOP_TABLES:
        data = read_asset(res_dir, rel)
        if not data:
            continue
        for raw in decode_text(data).splitlines():
            line = raw.strip().lstrip("\ufeff")
            if not line or line.startswith((";", "#", "//")):
                continue
            section = _SECTION_RE.match(line)
            if section:
                # shopitem.ini / sweetemploy 的段名本身就是商品 ID。
                tokens = [section.group(1).strip()]
            elif "=" in line:
                left, right = line.split("=", 1)
                left = left.strip().lower()
                right = right.strip()
                tokens = []
                if left == "itemid":
                    tokens.append(right)
                elif left == "r":
                    tokens.append(right.split(";", 1)[0].strip())
                else:
                    # shop.ini 的 ``0=item,...``；shopsingle 的 ``0=0;item``。
                    first = right.split(",", 1)[0].strip()
                    if first and not first.isdigit():
                        tokens.append(first)
                    if ";" in right:
                        after = right.split(";", 1)[1].split(",", 1)[0].strip()
                        if after:
                            tokens.append(after)
            else:
                continue
            for token in tokens:
                key = token.strip().lower()
                key = wrappers.get(key, key)
                found.update(alias_to_keys.get(key, ()))

    special: set[str] = set()
    for item_key in found:
        if STAR_CITY_RE.match(item_key):
            continue
        if _SPECIAL_SHOP_SCHOOL_RE.match(item_key):
            continue
        if _SPECIAL_SHOP_GUILD_RE.match(item_key):
            continue
        if item_key.startswith("sh_"):
            continue
        special.add(item_key)
    return special


def mark_special_identity_items(res_dir: Path,
                                items: list["ArtItem"]) -> int:
    """把商店在售的特殊身份装标记为 ``SUB_IDENTITY_SPECIAL``。

    必须在 :func:`filter_identity_items` 之前调用：特殊身份装不再受
    ``attire_origin.ini`` 白名单过滤，像冰晖裳这种“在售但不在白名单”的
    条目会保留下来。
    """
    special = _collect_special_shop_keys(res_dir, items)
    if not special:
        return 0
    changed = 0
    for item in items:
        if item.subcategory != SUB_IDENTITY:
            continue
        aliases = {
            (item.key or "").strip().lower(),
            (item.qname or "").strip().lower(),
            (item.source_section or "").strip().lower(),
        }
        if not aliases & special:
            continue
        item.subcategory = SUB_IDENTITY_SPECIAL
        item.equip_type = SUB_IDENTITY_SPECIAL
        item.identity_group = ""
        item.identity_subgroup = ""
        item.identity_order = 0
        item._rebuild_search()
        changed += 1
    return changed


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


def _star_city_display_name(qname: str) -> str:
    """星垂城三套宗派校服在 equipment.ini 里都叫“8月版本X门派装”，
    这里按 QName 的 01/02/03 补回界面上的低/中/高身份名。"""
    match = STAR_CITY_RE.match((qname or "").strip().lower())
    if not match:
        return ""
    tier = STAR_CITY_TIERS.get(match.group(2), "")
    return f"星垂城{tier}" if tier else ""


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
                    data = pkg.read_entry(entry)
                    # 内容没变时不要重写，否则每次加载都会刷新 mtime，
                    # 让目录解析缓存永远失效。
                    unchanged = (target.is_file()
                                 and target.stat().st_size == len(data)
                                 and target.read_bytes() == data)
                    if not unchanged:
                        # 单文件原子替换：写一半失败时保留旧数据，避免
                        # PckData 出现半截 ini 导致后续目录解析错乱。
                        tmp = target.with_name(
                            f"{target.name}.{os.getpid()}.tmp")
                        try:
                            tmp.write_bytes(data)
                            os.replace(tmp, target)
                        finally:
                            try:
                                tmp.unlink(missing_ok=True)
                            except OSError:
                                pass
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


def _art_lookup(values: dict[str, str], art: dict[str, dict[str, str]],
                art_lower: dict[str, dict[str, str]],
                section: str) -> tuple[str, dict[str, str]]:
    """返回实际命中的 ``itemartstatic`` 段名与字段。

    ``ArtPack`` / ``QName`` / 段名依次尝试；保留命中键，方便外层
    读取该段对应的模型字段。
    """
    for key in (values.get("ArtPack", ""), values.get("QName", ""), section):
        if not key:
            continue
        hit = art.get(key) or art_lower.get(key.lower())
        if hit:
            return key, hit
    return "", {}


def _art_fields(values: dict[str, str], art: dict[str, dict[str, str]],
                art_lower: dict[str, dict[str, str]], section: str) -> dict[str, str]:
    return _art_lookup(values, art, art_lower, section)[1]


def _field(values: dict[str, str], art_fields: dict[str, str],
           names: tuple[str, ...]) -> str:
    return _find_key(values, names) or _find_key(art_fields, names)


def _composite_effect_name(res_dir: Path, raw_model: str) -> str:
    """读取 ``composite.ini`` -> ``effectmodel.ini`` 的模型自带特效名。"""
    raw = (raw_model or "").replace("/", "\\")
    if not raw.lower().endswith("\\composite"):
        return ""
    data = read_asset(res_dir, "res\\" + raw + ".ini")
    if not data:
        return ""
    composite = parse_ini(decode_text(data)).get("COMPOSITE", {})
    effect_path = (composite.get("EffectModel", "") or "").strip()
    if not effect_path:
        return ""
    effect_data = read_asset(
        res_dir, "res\\" + effect_path.replace("/", "\\"))
    if not effect_data:
        return ""
    for section in parse_ini(decode_text(effect_data)).values():
        name = (section.get("Name", "") or "").strip()
        if name:
            return name
    return ""


def _build_equipment_items(res_dir: Path, equipment: dict[str, dict[str, str]],
                           art: dict[str, dict[str, str]],
                           strings: dict[str, str]) -> tuple[list[ArtItem], int]:
    items: list[ArtItem] = []
    unresolved = 0
    art_lower = {k.lower(): v for k, v in art.items()}
    for section, values in equipment.items():
        if not section or not values:
            continue
        art_key, art_fields = _art_lookup(values, art, art_lower, section)
        qname = _find_key(values, ("QName", "Key", "ID")) or section
        kind = _field(values, art_fields, ("EquipType", "Type", "EquipKind"))
        male_raw = _field(
            values, art_fields, ("MaleModel", "Model", "EquipPath", "ModelPath"))
        female_raw = _field(
            values, art_fields, ("FemaleModel", "Model", "EquipPath", "ModelPath"))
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
        missing_models: list[str] = []
        if (male_raw and not male_model
                and male_raw.strip().lower() not in ("none", "null", "0")):
            unresolved += 1
            missing_models.append(male_raw)
        if (female_raw and not female_model
                and female_raw.strip().lower() not in ("none", "null", "0")):
            unresolved += 1
            missing_models.append(female_raw)
        missing_models = list(dict.fromkeys(missing_models))
        if not (male_model or female_model or male_icon or female_icon):
            continue
        name = _find_key(values, ("Name", "QName", "Text", "DisplayName"))
        model_stem = stem_of(female_model or male_model) if (female_model or male_model) else ""
        name = _display_name(
            name, strings,
            [qname, section, values.get("ArtPack", ""),
             stem_of(male_model), stem_of(female_model), stem_of(male_icon)],
            model_stem)
        # 星垂城校服在资源里统一叫“8月版本X门派装”，按 QName 还原低/中/高名。
        star_match = STAR_CITY_RE.match((qname or section).strip().lower())
        star_city_name = _star_city_display_name(qname or section)
        if star_city_name:
            name = star_city_name
        star_tier = int(star_match.group(2)) if star_match else 0
        parts = []
        if male_model or female_model:
            parts.append(ModelPart(kind, male_model, female_model))
        display_type = kind
        if category == CATEGORY_CLOTHING:
            display_type = f"身份装·{identity_group or '其他'}"
        appearance_style = (
            appearance.style_for_item_key(qname.lower(), res_dir)
            or appearance.style_for_item_key(section.lower(), res_dir))
        appearance_style_label = (
            appearance.style_label(appearance_style, res_dir)
            if appearance_style else "")
        items.append(ArtItem(
            key=qname.lower(), name=name or qname, qname=qname,
            art_pack=values.get("ArtPack", ""), equip_type=display_type,
            model=female_model or male_model, icon=female_icon or male_icon,
            sex=_find_key(values, ("NeedSex", "Sex", "Gender")),
            extra=values, male_model=male_model, female_model=female_model,
            male_icon=male_icon, female_icon=female_icon, parts=parts,
            category=category, subcategory=subcategory,
            identity_group=identity_group, identity_tier=star_tier,
            source_section=section, missing_models=missing_models,
            appearance_style=appearance_style,
            appearance_style_label=appearance_style_label,
        ))
    return items, unresolved


_MOUNT_NPC_PREFIX = "res\\ini\\npc\\"


def _mount_model_parts(res_dir: Path, raw_model: str) -> list[tuple[str, str]]:
    """把坐骑逻辑名解析成真实部件（body / bridge）。

    真实客户端的坐骑模型入口是 ``res\\ini\\npc\\<stem>.ini``：
    ``horse=`` 是主体，``bridge=`` 是第二部件（马鞍/鞍具/鹿角等）；
    少数组合坐骑（如轿子）没有 horse，只有 ``[COMPOSITE] mount=``。
    只看模型文件名会把 ``ride_hawk_0101 -> ride_tercel_1_1.xmod``、
    ``ride_haigui_0101 -> Tpose.xmod`` 这类条目误判成“模型缺失”。
    """
    raw = (raw_model or "").strip().strip('"').replace("/", "\\")
    if not raw:
        return []
    stem = stem_of(raw)
    if not stem:
        return []
    data = read_asset(Path(res_dir), _MOUNT_NPC_PREFIX + stem + ".ini")
    if not data:
        return []
    merged: dict[str, str] = {}
    for values in parse_ini(decode_text(data)).values():
        merged.update(values)
    horse = _find_key(merged, ("horse",))
    bridge = _find_key(merged, ("bridge",))
    mount = _find_key(merged, ("mount",))
    parts: list[tuple[str, str]] = []
    if horse:
        parts.append(("body", horse))
    if bridge:
        parts.append(("bridge", bridge))
    if not horse and mount:
        # 轿子这类组合模型只有 mount=，它就是整体外观。
        parts.append(("body", mount))
    return parts


def _expand_mount_parts(
    res_dir: Path,
    pairs: list[tuple[str, str, str]],
) -> list[tuple[str, str, str]]:
    """把坐骑的单条模型记录展开成 body / bridge 部件。

    男女坐骑共用外观；一侧缺失时用另一侧补齐，避免女性视图里只剩一个部件。
    """
    expanded: list[tuple[str, str, str]] = []
    for kind, male_path, female_path in pairs:
        male_parts = _mount_model_parts(res_dir, male_path)
        female_parts = _mount_model_parts(res_dir, female_path)
        if not male_parts and not female_parts:
            expanded.append((kind, male_path, female_path))
            continue
        male_by = {part_kind: path for part_kind, path in male_parts}
        female_by = {part_kind: path for part_kind, path in female_parts}
        part_kinds = list(dict.fromkeys(
            [part_kind for part_kind, _ in male_parts]
            + [part_kind for part_kind, _ in female_parts]))
        for part_kind in part_kinds:
            mp = male_by.get(part_kind, "")
            fp = female_by.get(part_kind, "")
            if mp or fp:
                expanded.append((part_kind, mp or fp, fp or mp))
    return expanded


def _clean_ride_name(name: str) -> str:
    """把“马哨【蒙古马】(14天)”这类道具名整理成坐骑名。"""
    text = (name or "").strip()
    if not text:
        return ""
    text = re.sub(r"^马哨\s*", "", text)
    text = text.replace("【", "").replace("】", "")
    text = _DAY_LIMIT_RE.sub("", text).strip()
    return text


def _build_ride_items(
    res_dir: Path,
    new_ride: dict[str, dict[str, str]],
    show_ride: dict[str, dict[str, str]],
    art: dict[str, dict[str, str]],
    strings: dict[str, str],
) -> tuple[list[ArtItem], int]:
    """构建普通坐骑（new_ride.ini + itemartstatic.ini）。

    与风物志战马（card.ini MainType=3）分开建条目，再统一归入“坐骑”类型；
    分组直接采用 show_ride.ini 的 mg_horse / mg_rare_beast / mg_machine /
    mg_funny，保证鹿、牛、骆驼等不会混进“战马”。
    """
    items: list[ArtItem] = []
    unresolved = 0
    art_lower = {k.lower(): v for k, v in art.items()}

    group_of: dict[str, str] = {}
    mount_list = next(
        (values for key, values in show_ride.items()
         if key.lower() == "mount_list"), {})
    for group, ids in mount_list.items():
        label = MOUNT_GROUP_LABELS.get((group or "").strip().lower(), "")
        if not label:
            continue
        for section in str(ids).split(","):
            section = section.strip()
            if section:
                group_of[section] = label

    for section, values in new_ride.items():
        if not section or not values:
            continue
        mount_name = (values.get("MountName", "") or "").strip()
        art_fields = art.get(section) or art_lower.get(section.lower()) or {}
        male_data = (art_fields.get("MaleModel", "") or "").strip()
        female_data = (art_fields.get("FemaleModel", "") or "").strip()
        if not male_data and not female_data:
            continue

        # 名称优先用 MountName（new_ride_deer_0102 -> 玉光雪鹿）；
        # new_ 只是客户端内部前缀，查 stringname 时去掉。马类/水下坐骑
        # 的 MountName 没有中文名时，再回退到 itemartstatic 的实际模型名。
        model_stem = stem_of(male_data or female_data)
        mount_key = mount_name[4:] if mount_name.lower().startswith("new_") else ""
        candidates = [mount_name, mount_key, model_stem]
        name = ""
        for candidate in candidates:
            if not candidate:
                continue
            name = _clean_ride_name(_lookup_string(strings, candidate))
            if name:
                break
        if not name:
            name = _clean_ride_name(mount_name) or mount_name or f"坐骑 {section}"

        pairs = _expand_mount_parts(
            res_dir, [("Mount", male_data, female_data)])
        parts: list[ModelPart] = []
        missing_models: list[str] = []
        for kind, male_path, female_path in pairs:
            male_model = (resolve_model_path(res_dir, male_path, "Mount")
                          if male_path else "")
            female_model = (resolve_model_path(res_dir, female_path, "Mount")
                            if female_path else "")
            if male_path and not male_model:
                unresolved += 1
                missing_models.append(male_path)
            if female_path and not female_model:
                unresolved += 1
                missing_models.append(female_path)
            if male_model or female_model:
                parts.append(ModelPart(kind, male_model, female_model))

        icon = resolve_asset_path(
            res_dir, _find_key(art_fields, ("Photo", "Icon", "ArtIcon", "Image")))
        if not icon and section.isdigit():
            icon = resolve_asset_path(
                res_dir, rf"gui\special\card\{section}.png")
        if not (parts or icon):
            continue

        male_model = next((p.male for p in parts if p.male), "")
        female_model = next((p.female for p in parts if p.female), "")
        items.append(ArtItem(
            key=f"ride:{section}",
            name=name,
            qname=mount_name,
            equip_type="Mount",
            icon=icon,
            male_model=male_model,
            female_model=female_model,
            male_icon=icon,
            female_icon=icon,
            parts=parts,
            category=CATEGORY_MOUNT,
            subcategory=group_of.get(section, "其他坐骑"),
            extra=dict(values),
            source_section=section,
            missing_models=list(dict.fromkeys(missing_models)),
        ))
    return items, unresolved


def _card_exclusive_effects(
    values: dict[str, str],
    effect_models: dict[str, list[str]],
) -> list[str]:
    """读取卡牌字段指向的专属 ``EffectItem`` 模型名。

    ``MainSkillID`` / ``FemaleSkillID`` / ``effect_id`` 可能用逗号或分号列出
    多个特效名，也可能存在历史拼写 ``wepaon``；只有 actioneffect.xml 中确实
    存在对应块时才收录，避免把普通技能名误当成特效显示。
    """
    models: list[str] = []
    for field in ("MainSkillID", "FemaleSkillID", "effect_id"):
        raw = _find_key(values, (field,))
        if not raw:
            continue
        for token in re.split(r"[,;]", raw):
            name = token.strip().strip('"').lower().replace("wepaon", "weapon")
            if not name:
                continue
            for model in effect_models.get(name, []):
                if model not in models:
                    models.append(model)
    return models


def _build_card_items(res_dir: Path, card: dict[str, dict[str, str]],
                      art: dict[str, dict[str, str]],
                      strings: dict[str, str],
                      action_effects: dict[str, list[str]] | None = None,
                      effect_item_models: dict[str, list[str]] | None = None
                      ) -> tuple[list[ArtItem], int]:
    items: list[ArtItem] = []
    unresolved = 0
    art_lower = {k.lower(): v for k, v in art.items()}
    action_effects = action_effects or {}
    effect_models_lower = {str(k).strip().lower(): v
                           for k, v in (effect_item_models or {}).items()}
    # 部分镇派神兵原始 Name 不带“（镇派神兵）”后缀（如刑天血斧），但与其
    # 限时变体（…7天）共用同一个 ConfigID；先收集所有镇派神兵 ConfigID 再按
    # 名称或 ConfigID 标记，避免只认名字漏掉刑天血斧。
    zhenpai_art_ids = {
        (values.get("ConfigID", "") or "").strip().lower()
        for values in card.values()
        if "镇派神兵" in (values.get("Name", "") or "")
        and (values.get("ConfigID", "") or "").strip()
    }
    for section, values in card.items():
        if not section or not values:
            continue
        main_type = values.get("MainType", "")
        subtype = values.get("SubType", "")
        if main_type.strip() == "5":
            label = _CARD_SUBTYPE_LABELS.get(subtype.strip(), "挂件")
        else:
            label = _CARD_TYPE_LABELS.get(main_type, "风物志")
        category, subcategory, detail_type = classify_card(
            main_type, values.get("ItemType", ""), subtype)
        if category == CATEGORY_WEAPON:
            equip_type = (f"风物志·{detail_type}" if detail_type
                          else "风物志·武器")
        elif category == CATEGORY_MOUNT:
            equip_type = SUB_MOUNT
        elif category == CATEGORY_ACCESSORY:
            equip_type = f"风物志·{detail_type or '饰品'}"
        elif label == "风物志":
            equip_type = "风物志"
        else:
            equip_type = f"风物志·{label}"
        art_key, art_fields = _art_lookup(
            values, art, art_lower, values.get("ConfigID", ""))
        male_data = values.get("MaleModelData", "")
        female_data = values.get("FemaleModelData", "")
        male_raw = _model_data_pairs(male_data)
        female_raw = _model_data_pairs(female_data)
        if not male_raw and not female_raw:
            male_fallback = _find_key(art_fields, ("MaleModel",))
            female_fallback = _find_key(art_fields, ("FemaleModel",))
            male_raw = [(label, male_fallback)]
            female_raw = [(label, female_fallback)]
        model_effect = ""
        for _kind, raw_path in (*male_raw, *female_raw):
            if raw_path:
                model_effect = _composite_effect_name(res_dir, raw_path)
                if model_effect:
                    break
        parts: list[ModelPart] = []
        missing_models: list[str] = []
        card_pairs = _pair_card_parts(male_raw, female_raw)
        if category == CATEGORY_MOUNT:
            # card.ini 只写 npc\ride_xxx，body / bridge 两个部件在 ini\npc 里；
            # 展开后才能把鞍具等第二部件一起替换。
            card_pairs = _expand_mount_parts(res_dir, card_pairs)
        for kind, male_path, female_path in card_pairs:
            resolve_kind = "Mount" if category == CATEGORY_MOUNT else kind
            male_model = resolve_model_path(res_dir, male_path, resolve_kind) if male_path else ""
            female_model = resolve_model_path(res_dir, female_path, resolve_kind) if female_path else ""
            if male_path and not male_model:
                unresolved += 1
                missing_models.append(male_path)
            if female_path and not female_model:
                unresolved += 1
                missing_models.append(female_path)
            if male_model or female_model:
                parts.append(ModelPart(kind, male_model, female_model))
                if category == CATEGORY_WEAPON:
                    # 武器鞘是独立模型：主模型换了、鞘不换会只换一半。
                    # 按原始逻辑名查 playerweapon 映射，主/鞘各自配对。
                    male_sheaths = resolve_weapon_sheaths(
                        res_dir, male_path, kind)
                    female_sheaths = resolve_weapon_sheaths(
                        res_dir, female_path, kind)
                    for idx in range(max(len(male_sheaths),
                                         len(female_sheaths))):
                        sheath_male = (male_sheaths[idx]
                                       if idx < len(male_sheaths) else "")
                        sheath_female = (female_sheaths[idx]
                                         if idx < len(female_sheaths) else "")
                        # 风物志武器男女共用外观；一侧缺失时用另一侧补齐，
                        # 避免切到女性视图后鞘部件被过滤掉。
                        sheath_male = sheath_male or sheath_female
                        sheath_female = sheath_female or sheath_male
                        parts.append(ModelPart(
                            f"{kind}Sheath", sheath_male, sheath_female))
        missing_models = list(dict.fromkeys(missing_models))
        # 风物志卡牌图标统一在 gui\special\card\<段号>.png；实测 MainType 1/2/3
        # 全部命中。不能用 itemartstatic 的段号兜底：card.ini 的段号会和武器
        # 美术 ID 撞车，导致衣服/坐骑显示成武器图标。
        # 极少数旧饰品只在 gui_language.package 里保留同名卡图（如 1552），
        # 主路径缺失时再查一次本地化目录；其它类型仍只认主路径。
        card_icon = ""
        if section.isdigit():
            icon_paths = [rf"gui\special\card\{section}.png"]
            if category == CATEGORY_ACCESSORY:
                icon_paths.append(
                    rf"gui\language\chineses\card\{section}.png")
            for icon_rel in icon_paths:
                card_icon = resolve_asset_path(res_dir, icon_rel)
                if card_icon:
                    break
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
        raw_name = (values.get("Name", "") or "").strip()
        is_zhenpai = (
            "镇派神兵" in raw_name
            or (values.get("ConfigID", "") or "").strip().lower()
            in zhenpai_art_ids
        )
        name = _display_name(raw_name, strings, candidates, model_stem)
        # 名称里的“（镇派神兵）”只用于识别，列表标记由界面按 is_zhenpai 渲染。
        appearance_style = appearance.style_for_item_key(
            f"card:{section.lower()}", res_dir)
        appearance_style_label = (
            appearance.style_label(appearance_style, res_dir)
            if appearance_style else "")
        items.append(ArtItem(
            key=f"card:{section.lower()}", name=name or section,
            qname=section, art_pack=values.get("ConfigID", ""),
            equip_type=equip_type, model=female_model or male_model,
            icon=female_icon or male_icon, sex="",
            extra=values, male_model=male_model, female_model=female_model,
            male_icon=male_icon, female_icon=female_icon, parts=parts,
            category=category, subcategory=subcategory,
            detail_type=detail_type,
            model_effect=model_effect,
            action_effects=list(action_effects.get(section, [])),
            exclusive_effects=_card_exclusive_effects(
                values, effect_models_lower),
            is_zhenpai=is_zhenpai,
            missing_models=missing_models,
            appearance_style=appearance_style,
            appearance_style_label=appearance_style_label,
        ))
    return items, unresolved


_CATALOG_FILES = tuple(sorted({Path(path).name for path in DATA_FILES.values()}))


def _drop_day_limited(items: list[ArtItem]) -> tuple[list[ArtItem], int]:
    """移除带天数限制的限时资源，返回 (保留条目, 移除数量)。

    同时检查解析后的显示名、QName 和 ini 原始 Name：旧数据里 stringname
    可能把显示名换成不带后缀的版本，但限时变体的原始 Name 仍带“（N天）”。
    """
    def limited(item: ArtItem) -> bool:
        return any(is_day_limited(value) for value in (
            item.name, item.qname, item.extra.get("Name", "")))

    kept = [it for it in items if not limited(it)]
    return kept, len(items) - len(kept)


# 武道风物志 / 万影镜天：实测基本是旧风物志或身份装的整套复用、拆件或改色版，
# 放进换装列表会让人误以为有独立外观。名称标记用于兜底没有 IsWuDao 字段的旧数据。
_WUDAO_NAME_MARKERS = ("武道风物志", "万影镜天", "万影境天", "【武道")


def _is_hidden_wudao(item: ArtItem) -> bool:
    """是否是应从换装目录中屏蔽的武道风物志 / 万影镜天服装。"""
    if item.category != CATEGORY_CLOTHING:
        return False
    extra = item.extra or {}
    if str(extra.get("IsWuDao", "")).strip() == "1":
        return True
    if str(extra.get("WuDaoDesc", "")).strip():
        return True
    return any(marker in item.name for marker in _WUDAO_NAME_MARKERS)


def _drop_wudao_items(items: list[ArtItem]) -> tuple[list[ArtItem], int]:
    """屏蔽武道风物志 / 万影镜天服装，返回 (保留条目, 屏蔽数量)。"""
    kept = [it for it in items if not _is_hidden_wudao(it)]
    return kept, len(items) - len(kept)


def _catalog_signature(data_dir: Path) -> tuple:
    rows = []
    for name in _CATALOG_FILES:
        path = data_dir / name
        try:
            stat = path.stat()
            rows.append((name, stat.st_size, stat.st_mtime_ns))
        except OSError:
            rows.append((name, 0, 0))
    return tuple(rows)


def _source_package_signature(res_dir: Path) -> tuple:
    """数据包签名：只包含 share/text/ini，不含换装会改写的模型包。"""
    rows = []
    for name in DATA_SOURCE_PACKAGES:
        path = res_dir / name
        try:
            stat = path.stat()
            rows.append((name, stat.st_size, stat.st_mtime_ns))
        except OSError:
            rows.append((name, 0, 0))
    return tuple(rows)


def _catalog_cache_key(res_dir: Path, data_dir: Path) -> str:
    key = (os.path.normcase(os.path.abspath(str(res_dir))) + "|"
           + os.path.normcase(os.path.abspath(str(data_dir))))
    return cache_key("catalog:" + key)


def _read_catalog_cache(res_dir: Path, data_dir: Path) -> dict | None:
    payload = read_object("catalog", _catalog_cache_key(res_dir, data_dir),
                          CATALOG_CACHE_SCHEMA)
    if not isinstance(payload, dict):
        return None
    catalog = payload.get("catalog")
    if not isinstance(catalog, Catalog):
        return None
    return payload


def _cached_catalog(payload: dict, res_dir: Path, data_dir: Path) -> Catalog:
    catalog: Catalog = payload["catalog"]
    catalog.res_dir = res_dir
    catalog.data_dir = data_dir
    catalog.warnings = list(payload.get("warnings") or [])
    return catalog


def _save_catalog_cache(res_dir: Path, data_dir: Path,
                        payload: dict) -> None:
    write_object("catalog", _catalog_cache_key(res_dir, data_dir),
                 CATALOG_CACHE_SCHEMA, payload)


def load_catalog(
    res_dir: str | Path,
    *,
    progress: Callable[[int, int, str], None] | None = None,
    data_dir: str | Path | None = None,
) -> Catalog:
    res_dir = Path(res_dir)
    data_dir_path = Path(data_dir) if data_dir else res_dir / "PckData"
    source_signature = _source_package_signature(res_dir)
    cached = _read_catalog_cache(res_dir, data_dir_path)
    if cached is not None:
        # 数据包没变、PckData 也没变时连提取都可以跳过。换装只会改模型包，
        # 所以 share/text/ini 的签名保持稳定，二次加载基本是瞬间完成。
        if (cached.get("source_signature") == source_signature
                and cached.get("data_signature") == _catalog_signature(data_dir_path)):
            stage = getattr(progress, "stage", None)
            if stage:
                stage("正在从缓存加载装备数据…")
            return _cached_catalog(cached, res_dir, data_dir_path)

    data_dir_path, warnings = extract_data_files(
        res_dir, progress=progress, data_dir=data_dir_path)
    data_signature = _catalog_signature(data_dir_path)

    if cached is not None:
        # 提取过程中可能发现数据文件丢失 / 沿用旧文件；数据签名一致时仍可复用。
        if (cached.get("source_signature") == source_signature
                and cached.get("data_signature") == data_signature):
            catalog = _cached_catalog(cached, res_dir, data_dir_path)
            catalog.warnings = list(dict.fromkeys(
                warnings + catalog.warnings))
            return catalog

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
    new_ride = parse_ini(read_table("new_ride.ini"))
    show_ride = parse_ini(read_table("show_ride.ini"))
    attire_text = read_table("attire_origin.ini")
    attire_sections = parse_r_sections(attire_text)
    attire_meta = parse_ini(attire_text)
    # 身份装二级分组的中文名在 text.package 的 interface/phrase 表里；
    # 旧客户端或演示数据缺失时由 IDENTITY_SUBGROUP_LABELS 兜底。
    section_labels: dict[str, str] = {}
    for table_name in ("phrase.idres", "interface.idres"):
        section_labels.update(
            {k.lower(): v for k, v in
             parse_key_values(read_table(table_name)).items()})
    identity_rules = build_identity_rules(
        attire_sections, attire_meta, section_labels)
    # 新版服装界面的“玩法”分类来自 fashion_suit.ini 的 [activity]，
    # 它不放在 attire_origin.ini 里；其它 section 含旧小体型/活动变体，不能整体采用。
    fashion_text = read_table("fashion_suit.ini")
    fashion_sections = parse_r_sections(fashion_text)
    # 星垂城宗派校服：只从 fashion_suit 的宗派段补 newXX01..03 三档。
    add_star_city_rules(identity_rules, fashion_sections, section_labels)
    for name in fashion_sections.get("activity", []):
        for part in str(name).split(","):
            key = part.strip().lower()
            if key and key not in identity_rules:
                identity_rules[key] = IdentityRule("玩法", "")

    items, unresolved_eq = _build_equipment_items(res_dir, equipment, art, strings)
    # 商店/商城在售的特殊身份装先单独归类：它们不走 attire_origin.ini 白名单，
    # 否则冰晖裳、花舞羽衣、桃花岛等会被当成旧身份装隐藏。
    mark_special_identity_items(res_dir, items)
    hidden_identity = 0
    if attire_sections:
        items, hidden_identity = filter_identity_items(items, identity_rules)
    action_effect_text = decode_text(
        appearance.read_base_asset(res_dir, ACTION_EFFECT_PATH) or b"")
    card_items, unresolved_card = _build_card_items(
        res_dir, card, art, strings,
        action_effects=parse_card_effect_models(action_effect_text),
        effect_item_models=parse_effect_item_models(action_effect_text))
    card_items, hidden_wudao = _drop_wudao_items(card_items)
    ride_items, unresolved_ride = _build_ride_items(
        res_dir, new_ride, show_ride, art, strings)
    # 演示数据 / 旧配置里 card.ini 可能与 equipment.ini 指向同一个 QName 和模型；
    # 名称与主模型都相同时只保留装备条目，避免列表里出现两遍。
    # 2026-12-31：equipment 只是“其他”而 card 已归入风物志分类时改为保留 card，
    # 否则像镇派神兵这样同时出现在两张表里的武器会从筛选列表消失。
    equipment_by_appearance = {
        (it.name.lower(), norm_rel(it.model)): index
        for index, it in enumerate(items)
    }
    for item in card_items:
        key = (item.name.lower(), norm_rel(item.model))
        index = equipment_by_appearance.get(key)
        if index is None:
            items.append(item)
            continue
        kept = items[index]
        if (kept.category == CATEGORY_OTHER
                and item.category != CATEGORY_OTHER):
            items[index] = item
    existing = {(it.name.lower(), norm_rel(it.model)) for it in items}
    for item in ride_items:
        key = (item.name.lower(), norm_rel(item.model))
        if key in existing:
            continue
        existing.add(key)
        items.append(item)
    items.sort(key=lambda x: (x.name.lower(), x.key))

    items, hidden_day_limited = _drop_day_limited(items)

    if hidden_identity:
        warnings.append(
            f"已按新版服装界面隐藏 {hidden_identity} 件不在当前白名单中的旧身份装"
            "（attire_origin.ini + fashion_suit.ini[activity]）。")
    if hidden_day_limited:
        warnings.append(
            f"已移除 {hidden_day_limited} 件带天数限制的限时资源"
            "（如“墨子剑鞘（1天）”）。")
    if hidden_wudao:
        warnings.append(
            f"已屏蔽 {hidden_wudao} 件武道风物志 / 万影镜天服装"
            "（多为旧风物志、身份装的复制件，避免换装列表误选）。")
    unresolved_total = unresolved_eq + unresolved_card + unresolved_ride
    if unresolved_total:
        warnings.append(
            f"有 {unresolved_total} 个模型字段未能在资源包中定位，"
            "这些条目仍可浏览，但不会参与替换。")
    if not items:
        warnings.append("未能从资源中解析出装备数据（可能不是完整客户端或版本不同）。")
    catalog = Catalog(res_dir=res_dir, items=items, data_dir=data_dir_path,
                      warnings=warnings)
    _save_catalog_cache(res_dir, data_dir_path, {
        "source_signature": source_signature,
        "data_signature": data_signature,
        "catalog": catalog,
        "warnings": list(warnings),
    })
    return catalog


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


