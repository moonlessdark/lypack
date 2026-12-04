"""整套外观武技的动作配置覆盖。

``actioneffect.xml`` 只保存特效块；客户端真正播放哪一组特效，由
``res\\share\\skill\\skill_action_list.ini`` 和
``res\\share\\skill\\skill_replace_action.ini`` 决定：

    skill_action_list.ini      技能 -> 基础动作（CS_*）
    skill_replace_action.ini   技能等级 / 条件 -> 替换动作（wuji_ / hj_ / fwz_）

外观武技的 ``fwz_*`` 动作段落已经写在 ``zhaoshi_player.ini`` 里，并且包含
完整的变招触发（例如洞天箫法第 7 式的蓄力、爆气、凤凰等子特效）。只改
``actioneffect.xml`` 的默认块，客户端仍会按默认动作段落播默认子特效，所以
会出现“模型换了、武技特效没变”或“只变了主特效、变招还是旧特效”。

本模块把技能实际会命中到的所有默认动作名（CS_ / wuji_ / hj_ / wuji_hj_）
改写成同一外观风格的动作名；这样无论客户端最终走哪条条件分支，都会加载
``fwz_*`` 的完整动作段落。只改 ini 行，不复制大模型文件。
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from . import appearance
from .respaths import decode_text, encode_text_like, find_asset_exact, read_asset

_APPEARANCE_PREFIX_RE = re.compile(r"^(fwz\d*_)(.+)$", re.I)
_DEFAULT_PREFIXES = ("wuji_hj_", "wuji_", "hj_")


def _available_actions(text: str) -> set[str]:
    """``zhaoshi_player.ini`` 里真实存在的动作段落名。"""
    return {match.group(1).strip()
            for match in re.finditer(r"^\s*\[([^\]]+)\]", text, re.M)}


def _strip_appearance(name: str) -> str:
    """去掉 ``fwz_`` / ``fwz2_`` / ``fwz_wuji_`` 等外观前缀。"""
    match = _APPEARANCE_PREFIX_RE.match(name.strip())
    return match.group(2) if match else name.strip()


def _base_core(core: str) -> str:
    """去掉默认动作前缀，得到 ``CS_*`` 技能名。"""
    low = core.lower()
    for prefix in _DEFAULT_PREFIXES:
        if low.startswith(prefix):
            return core[len(prefix):]
    return core


def _matches_style(core: str, logicals: tuple[str, ...] | list[str]) -> bool:
    base = _base_core(core).lower()
    for logical in logicals:
        key = logical.lower()
        if base == key or base.startswith(key + "_"):
            return True
    return False


def _target_action(name: str, prefix: str,
                   logicals: tuple[str, ...] | list[str],
                   available: set[str]) -> str | None:
    """把一个默认动作名映射成该风格的外观动作名。

    优先保留客户端原有的变体层级：
    ``wuji_`` -> ``fwz_wuji_``，``wuji_hj_`` -> ``fwz_wuji_hj_``；
    如果外观数据没有对应层级，再退回 ``fwz_CS_*``。
    """
    core = _strip_appearance(name)
    if not core or not _matches_style(core, logicals):
        return None

    available_lower = {item.lower() for item in available}
    low = core.lower()
    if low.startswith("wuji_hj_"):
        rest = core[len("wuji_hj_"):]
        candidates = [
            prefix + "wuji_hj_" + rest,
            prefix + "wuji_" + rest,
            prefix + rest,
        ]
    elif low.startswith("wuji_"):
        rest = core[len("wuji_"):]
        candidates = [prefix + core, prefix + rest]
    elif low.startswith("hj_"):
        rest = core[len("hj_"):]
        candidates = [prefix + core, prefix + rest]
    else:
        candidates = [prefix + core]

    for candidate in candidates:
        if candidate.lower() in available_lower:
            return candidate
    return None


def _apply_action_list(text: str, prefix: str, logicals: tuple[str, ...],
                       available: set[str]) -> tuple[str, dict[str, str], bool]:
    """改写 ``skill_action_list.ini``：技能每一层的动作都指向外观动作。"""
    lines = text.splitlines(keepends=True)
    originals: dict[str, str] = {}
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
        key, sep, value = line.partition("=")
        skill_key = key.strip()
        if not _matches_style(_strip_appearance(skill_key), logicals):
            continue
        parts = value.split(";")
        new_parts: list[str] = []
        for part in parts:
            sub = part.split(",")
            if len(sub) >= 2:
                target = _target_action(sub[-1], prefix, logicals, available)
                if target:
                    sub[-1] = target
            new_parts.append(",".join(sub))
        new_value = ";".join(new_parts)
        if new_value == value:
            continue
        originals[f"{section.lower()}|{skill_key.lower()}"] = line
        lines[index] = key + sep + new_value + raw[len(line):]
        changed = True
    return "".join(lines), originals, changed


def _apply_replace_action(text: str, prefix: str, logicals: tuple[str, ...],
                          available: set[str]
                          ) -> tuple[str, dict[str, str], bool]:
    """改写 ``skill_replace_action.ini``：所有条件分支都指向外观动作。"""
    lines = text.splitlines(keepends=True)
    originals: dict[str, str] = {}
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
        key, sep, value = line.partition("=")
        parts = value.split(";")
        new_parts: list[str] = []
        for part in parts:
            cond, comma, name = part.partition(",")
            if comma:
                target = _target_action(name, prefix, logicals, available)
                if target:
                    name = target
            new_parts.append(cond + comma + name)
        new_value = ";".join(new_parts)
        if new_value == value:
            continue
        originals[f"{section.lower()}|{key.strip().lower()}"] = line
        lines[index] = key + sep + new_value + raw[len(line):]
        changed = True
    return "".join(lines), originals, changed


def apply_style_actions(res_dir: str | Path, style_id: str,
                        logicals: tuple[str, ...],
                        prefix: str
                        ) -> tuple[dict[str, bytes], list[dict], list[str]]:
    """生成外观武技的动作配置覆盖。

    返回 ``(路径 -> 新内容, 回滚补丁, 未解决提示)``。回滚补丁按 ini 行保存
    原始内容；记录只占用实际改到的 ``段名|键``，不会把整份动作表锁死。
    """
    res_dir = Path(res_dir)
    if not style_id or not logicals or not prefix:
        return {}, [], ["没有可用的动作配置映射（缺少 wuji.ini / 条件表）。"]

    zhaoshi = read_asset(res_dir, appearance.ZHAOSHI_PLAYER_PATH)
    if zhaoshi is None:
        return {}, [], [
            f"资源包中找不到 {appearance.ZHAOSHI_PLAYER_PATH}，"
            "无法匹配外观武技的动作段落。"]
    available = _available_actions(decode_text(zhaoshi))

    payloads: dict[str, bytes] = {}
    patches: list[dict] = []
    unresolved: list[str] = []

    targets = (
        (appearance.SKILL_ACTION_LIST_PATH, _apply_action_list),
        (appearance.SKILL_REPLACE_ACTION_PATH, _apply_replace_action),
    )
    for path, apply in targets:
        hit = find_asset_exact(res_dir, path)
        data = read_asset(res_dir, path)
        if hit is None or data is None:
            unresolved.append(f"资源包中找不到 {path}，动作覆盖可能不完整。")
            continue
        text = decode_text(data)
        new_text, originals, changed = apply(text, prefix, logicals, available)
        if not changed:
            continue
        payloads[path] = encode_text_like(data, new_text)
        patches.append({
            "path": path,
            "style": style_id,
            "originals": originals,
            "original_sha1": hashlib.sha1(data).hexdigest(),
        })

    if not payloads:
        unresolved.append(
            "外观武技的动作配置没有可改写的行；客户端可能仍会播放默认动作。")
    return payloads, patches, unresolved
