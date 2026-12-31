"""风物志卡牌附带的动作特效（``card<ID>``）读写。

真实客户端在 ``res\\ini\\effect\\effectcontent\\actioneffect.xml`` 里按
``<EffectItem Name="card649">`` 的形式记录卡牌特效。冰晶莲华（card 649）
就是通过这里的 ``light_move_1395`` 播放在腰部的莲花特效。

换装时如果要让目标饰品也拥有来源饰品的战斗特效，需要把来源的
``card<来源ID>`` 配置复制成目标卡牌的 ``card<目标ID>``；换走时则删除
目标卡牌原有配置。本模块只负责纯文本解析与替换，不写盘。
"""

from __future__ import annotations

import re

from . import appearance

ACTION_EFFECT_PATH = r"res\ini\effect\effectcontent\actioneffect.xml"

_EFFECT_ITEM_RE = re.compile(
    r"<EffectItem\b[^>]*?\bName=\"card(\d+)\"[^>]*>.*?</EffectItem>",
    re.S | re.I,
)
_ANY_EFFECT_ITEM_RE = re.compile(
    r"<EffectItem\b[^>]*?\bName=\"([^\"]+)\"[^>]*>.*?</EffectItem>",
    re.S | re.I,
)
_SUBEFFECT_MODEL_RE = re.compile(
    r"<SubEffect\b[^>]*?\bModel=\"([^\"]+)\"", re.I)
_EFFECT_ROOT_RE = re.compile(r"\n?[ \t]*</Effect>\s*$", re.I)


def card_effect_blocks(text: str) -> dict[str, str]:
    """返回 ``卡牌段号 -> 完整 EffectItem XML``；只收录 ``card<数字>``。"""
    return {match.group(1): match.group(0)
            for match in _EFFECT_ITEM_RE.finditer(text or "")}


def effect_blocks(text: str) -> dict[str, str]:
    """返回 ``EffectItem Name -> 完整 EffectItem XML``，用于整套外观替换。"""
    return {match.group(1): match.group(0)
            for match in _ANY_EFFECT_ITEM_RE.finditer(text or "")}


def _rename_effect_item(block: str, old_name: str, new_name: str) -> str:
    """只改 ``EffectItem`` 开头标签里的 Name，保留外观块的全部内容。"""
    pattern = re.compile(
        r'(<EffectItem\b[^>]*?\bName=")' + re.escape(old_name) + r'(")',
        re.I)
    return pattern.sub(lambda m: m.group(1) + new_name + m.group(2),
                       block, count=1)


def apply_style_effects(
    text: str,
    style_id: str,
    style: appearance.AppearanceStyle | None = None,
) -> tuple[str, bool, dict[str, str]]:
    """把一套外观武技的技能特效复制到默认特效块上。

    返回 ``(新文本, 是否有变化, 原始默认块)``。``原始默认块`` 会写进换装记录，
    用于“只回滚该风格”的恢复，避免整文件回滚冲掉其它卡牌特效。
    ``style`` 由调用方按当前客户端解析后传入；不传时退回内置定义。
    """
    if style is None:
        style = appearance.get_style(style_id)
    if style is None:
        return text, False, {}

    blocks = effect_blocks(text)
    originals: dict[str, str] = {}
    for original_name, appearance_name in style.effects:
        original_block = blocks.get(original_name)
        appearance_block = blocks.get(appearance_name)
        if original_block is None or appearance_block is None:
            # 缺任意一侧时跳过：宁可少改，也不要凭空造一个客户端不认识的块。
            continue
        new_block = _rename_effect_item(
            appearance_block, appearance_name, original_name)
        if new_block == original_block:
            continue
        text = text.replace(original_block, new_block, 1)
        originals[original_name] = original_block
        blocks[original_name] = new_block
    return text, bool(originals), originals


def revert_style_effects(
    text: str, originals: dict[str, str]
) -> tuple[str, bool]:
    """按记录里的原始默认块回滚外观特效，只动这些 ``EffectItem``。"""
    if not originals:
        return text, False

    blocks = effect_blocks(text)
    changed = False
    for name, original_block in originals.items():
        current_block = blocks.get(name)
        if current_block is None or current_block == original_block:
            continue
        text = text.replace(current_block, original_block, 1)
        changed = True
    return text, changed


def ini_line_key(section: str, key: str) -> str:
    """动作表补丁的行键：``段名|键``，统一小写。"""
    return f"{str(section).strip().lower()}|{str(key).strip().lower()}"


def style_line_map(text: str) -> dict[str, str]:
    """按 ``段名|键`` 返回 ini 行（不含换行），用于合并多个外观补丁。"""
    result: dict[str, str] = {}
    section = ""
    for raw in (text or "").splitlines():
        line = raw.rstrip("\r\n")
        stripped = line.strip().lstrip("\ufeff")
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip()
            continue
        if (not stripped or stripped.startswith((";", "#", "//"))
                or "=" not in line):
            continue
        key = line.partition("=")[0].strip()
        result[ini_line_key(section, key)] = line
    return result


def apply_style_lines(
    text: str, replacements: dict[str, str]
) -> tuple[str, bool]:
    """按 ``段名|键`` 把 ini 行替换成 ``replacements`` 里的新内容。

    与 :func:`revert_style_lines` 对称：只改命中的行，保留文件其余内容
    与换行风格，供同一批不同外观武技合并共用动作表时使用。
    """
    if not replacements:
        return text, False

    lines = text.splitlines(keepends=True)
    section = ""
    changed = False
    for index, raw in enumerate(lines):
        line = raw.rstrip("\r\n")
        stripped = line.strip().lstrip("\ufeff")
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip()
            continue
        if (not stripped or stripped.startswith((";", "#", "//"))
                or "=" not in line):
            continue
        key = line.partition("=")[0].strip()
        new_line = replacements.get(ini_line_key(section, key))
        if new_line is None or new_line == line:
            continue
        lines[index] = new_line + raw[len(line):]
        changed = True
    return "".join(lines), changed


def revert_style_lines(
    text: str, originals: dict[str, str]
) -> tuple[str, bool]:
    """按记录里的原始行回滚 ini，只动这些 ``段名|键``。"""
    if not originals:
        return text, False

    lines = text.splitlines(keepends=True)
    section = ""
    changed = False
    for index, raw in enumerate(lines):
        line = raw.rstrip("\r\n")
        stripped = line.strip().lstrip("\ufeff")
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip()
            continue
        if (not stripped or stripped.startswith((";", "#", "//"))
                or "=" not in line):
            continue
        key = line.partition("=")[0].strip()
        original = originals.get(ini_line_key(section, key))
        if original is None or line == original:
            continue
        lines[index] = original + raw[len(line):]
        changed = True
    return "".join(lines), changed


def revert_style_patch(text: str, patch: dict) -> tuple[str, bool]:
    """按补丁路径分派：XML 回滚特效块，ini 回滚整行。"""
    path = str(patch.get("path", "")).lower()
    originals = patch.get("originals") or {}
    if path.endswith(".xml"):
        return revert_style_effects(text, originals)
    return revert_style_lines(text, originals)


def _block_effect_models(block: str) -> list[str]:
    """从单个 ``EffectItem`` 块里按出现顺序提取去重后的模型名。"""
    models: list[str] = []
    for match in _SUBEFFECT_MODEL_RE.finditer(block):
        name = match.group(1).strip()
        if name and name not in models:
            models.append(name)
    return models


def parse_card_effect_models(text: str) -> dict[str, list[str]]:
    """返回 ``卡牌段号 -> 特效模型名列表``，用于目录显示。"""
    result: dict[str, list[str]] = {}
    for card_id, block in card_effect_blocks(text).items():
        models = _block_effect_models(block)
        if models:
            result[card_id] = models
    return result


def parse_effect_item_models(text: str) -> dict[str, list[str]]:
    """返回 ``EffectItem Name -> 特效模型名列表``。

    风物志卡牌的专属特效不一定写成 ``card<段号>``，而是由 ``card.ini`` 的
    ``MainSkillID`` / ``FemaleSkillID`` / ``effect_id`` 直接指向同名
    ``EffectItem``（例如星沉渊的 ``fwz_weapon_1697``）。目录显示需要按块名
    反查这些特效，不能只解析 ``card<数字>``。
    """
    result: dict[str, list[str]] = {}
    for name, block in effect_blocks(text).items():
        models = _block_effect_models(block)
        if models:
            result[name] = models
    return result


def swap_card_effect(text: str, source_card: str, target_card: str) -> tuple[str, bool]:
    """把 ``card<source>`` 的特效配置复制成 ``card<target>``。

    返回 ``(新文本, 是否有变化)``：
    - 来源有配置、目标没有：在 ``</Effect>`` 前插入一份；
    - 来源有配置、目标已有：原地替换目标的 ``EffectItem``；
    - 来源没有配置、目标已有：删除目标配置（换走特效）。
    """
    source_card = (source_card or "").strip()
    target_card = (target_card or "").strip()
    if (not source_card or not target_card
            or not source_card.isdigit() or not target_card.isdigit()
            or source_card == target_card):
        return text, False

    blocks = card_effect_blocks(text)
    source_block = blocks.get(source_card)
    target_block = blocks.get(target_card)

    if source_block:
        new_block = _EFFECT_ITEM_RE.sub(
            lambda m: m.group(0).replace(
                f'Name="card{source_card}"',
                f'Name="card{target_card}"', 1),
            source_block, count=1)
        if target_block is not None:
            if target_block == new_block:
                return text, False
            return text.replace(target_block, new_block, 1), True
        root = _EFFECT_ROOT_RE.search(text)
        if root is None:
            return text, False
        return text[:root.start()] + "\n" + new_block + "\n" + text[root.start():], True

    if target_block is not None:
        return text.replace(target_block, "", 1), True
    return text, False
