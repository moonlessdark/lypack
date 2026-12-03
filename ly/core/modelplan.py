"""单个模型部件的“文件级替换”规划。

真实客户端的服装模型不是一个文件，而是一个目录：

    res\\obj\\char\\g_junzi01\\g_junzi01.xmod
    res\\obj\\char\\g_junzi01\\g_junzi01.dds
    res\\obj\\char\\g_junzi01\\g_junzi01s.dds
    res\\obj\\char\\g_junzi01\\g_junzi01_h.dds

新模型又可能拆成 ``_d`` / ``_n`` / ``_s`` 三张 PBR 贴图，并带 ``.mtl``。
所以换装不能只替换一个 ``.xmod``，而要按“模型 / 漫反射 / 法线 / 高光”角色
把源部件映射到目标目录中**已经存在**的条目上：

- 只改已有条目，不新增条目，保证“按记录恢复”仍能从 ``orig_bak`` 找回原样；
- 目标目录没有对应角色时跳过并记录原因，不猜测性写入；
- 源目录有 ``.mtl`` 且目标目录也有 ``.mtl`` 时，复制并按目标贴图名重写映射。

本模块只做规划（返回包、目标名、来源名、少量合成内容），不写盘。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .pck import PckEntry, PckPackage
from .respaths import dir_of, ext_of, find_asset_exact, stem_of

_TEXTURE_EXTS = (".dds",)
_MODEL_EXTS = (".xmod",)
_MTL_FIELD_RE = re.compile(
    r"^(DiffuseMap|BumpMap|SpecularMap)\s*=\s*([^;\r\n]+)", re.I | re.M)
_COMPOSITE_EFFECT_RE = re.compile(
    r"^[ \t]*EffectModel[ \t]*=[^\r\n]*", re.I | re.M)

_ROLE_FIELDS = {
    "diffusemap": "diffuse",
    "bumpmap": "normal",
    "specularmap": "specular",
}

# 武器 xmod 内部直接写贴图文件名（如 zither_card_003_d.dds），
# 只替换目标目录的同名贴图不够，还要把源 xmod 引用的文件补进目标目录。
_XMOD_TEXTURE_RE = re.compile(r"[A-Za-z0-9_\-\.]+\.(?:dds|tga|png)", re.I)


@dataclass
class ModelFilePlan:
    package: Path
    replacements: list[tuple[str, str]] = field(default_factory=list)
    payloads: dict[str, bytes] = field(default_factory=dict)
    additions: list[tuple[str, str, bytes]] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)


def _texture_suffix(stem: str, base: str) -> str:
    return stem[len(base):] if stem.startswith(base) else ""


_TEXTURE_SINGLE_SUFFIXES = ("s", "d", "n", "h", "hs", "e")


def _role_suffix(stem: str, base: str) -> str | None:
    """``b_new_n`` 相对 ``b_new`` 的后缀 ``_n``；旧式 ``b_news`` 返回 ``s``。

    真实客户端同时存在 ``b_x_d.dds`` 与 ``b_xs.dds`` 两种写法；后者没有下划线，
    旧实现只认 ``base + "_"``，导致这类高光贴图被漏掉。
    """
    if not base:
        return None
    if stem == base:
        return ""
    if stem.startswith(base):
        rest = stem[len(base):]
        if rest.startswith("_") or rest in _TEXTURE_SINGLE_SUFFIXES:
            return rest
    return None


def _suffix_keys(name: str, stem: str, dir_name: str) -> list[str]:
    """一个文件相对模型名 / 目录名可能的后缀，按优先级排列。

    贴图命名有两种真实形态：
    - 跟模型名走：``g_junzi01_d.dds``；
    - 跟目录名走：``b_festival_1_113_d.dds``（同目录还有 cloth/pants/shoes）。
    目标侧也按同样规则建表，两侧后缀一致时即可精确对上。
    """
    base_stem = stem_of(name)
    keys: list[str] = []
    for base in (stem, dir_name):
        key = _role_suffix(base_stem, base)
        if key is not None and key not in keys:
            keys.append(key)
    return keys


def _texture_tokens(rel: str) -> set[str]:
    """取贴图名里的“部件标记”：``b_cloth_1_wuxu02_d`` -> cloth/wuxu/d。

    数字会被拆掉，因此 ``b_cdcloth001_d`` 与 ``b_cdcloth002_d`` 视为同一部件。
    """
    stem = stem_of(rel)
    if stem[:2] in ("b_", "g_"):
        stem = stem[2:]
    return {part for part in re.split(r"[_\-\d]+", stem) if part}


def _token_score(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _texture_role(suffix: str) -> str:
    """贴图后缀 -> 角色；真实客户端同时存在两种命名习惯。"""
    if suffix in ("", "_d"):
        return "diffuse"
    if suffix in ("_n", "_h"):
        return "normal"
    if suffix in ("_s", "s"):
        return "specular"
    return "other"


def _model_role(suffix: str) -> str:
    return "model" + suffix


def _entries_in_dir(pkg: PckPackage, directory: str) -> list[PckEntry]:
    prefix = directory.replace("/", "\\").lower() + "\\"
    result = []
    for entry in pkg.entries:
        if entry.name.replace("/", "\\").lower().startswith(prefix):
            result.append(entry)
    return result


def _composite_effect_value(data: bytes) -> str:
    """读取 ``composite.ini`` 的 ``EffectModel=`` 值（没有时返回空串）。"""
    text = data.decode("latin-1", "replace")
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip().lower() == "effectmodel":
            return value.strip()
    return ""


def _set_composite_effect(data: bytes, value: str) -> bytes:
    """改写 ``composite.ini`` 的 ``EffectModel=``；缺少该行时追加。"""
    text = data.decode("latin-1", "replace")
    line = f"EffectModel={value}"
    if _COMPOSITE_EFFECT_RE.search(text):
        text = _COMPOSITE_EFFECT_RE.sub(lambda _m: line, text, count=1)
    else:
        if not text.endswith(("\n", "\r")):
            text += "\r\n"
        text += line + "\r\n"
    return text.encode("latin-1", "replace")


def _mtl_texture_roles(data: bytes, source_stem: str) -> dict[str, str]:
    """读取 .mtl 的 Diffuse/Bump/Specular 贴图名 -> 角色。"""
    text = data.decode("latin-1", "replace")
    roles: dict[str, str] = {}
    for match in _MTL_FIELD_RE.finditer(text):
        role = _ROLE_FIELDS.get(match.group(1).lower())
        value = match.group(2).strip().strip('"').replace("/", "\\")
        name = value.rsplit("\\", 1)[-1].lower()
        if role and name.endswith(_TEXTURE_EXTS):
            roles[name] = role
    return roles


def _part_token(source_stem: str) -> str:
    """从 ``g_cloth_1_148`` 取 ``cloth``，用于过滤同目录其它部件贴图。"""
    token = source_stem
    if token[:2] in ("b_", "g_"):
        token = token[2:]
    return token.split("_", 1)[0].lower()


def _source_included(stem: str, source_stem: str, source_dir_name: str,
                     mtl_refs: set[str], name_lower: str) -> bool:
    if _role_suffix(stem, source_stem) is not None:
        return True
    if name_lower in mtl_refs:
        return True
    if source_dir_name and stem.startswith(source_dir_name + "_"):
        # 同目录的“整套服装”贴图（如 g_festival_1_148_cloth_d）按部件名过滤，
        # 避免把帽子的贴图写到衣服上；.mtl 已引用的贴图不受此限制。
        return _part_token(source_stem) in stem[len(source_dir_name):]
    return False


def _is_other_part_suffix(kind: str, suffix: str) -> bool:
    """同一目录内 衣服 与 头部 共用前缀时，用 _h/_hs 区分头部文件。

    真实数据里 ``Hat`` 与 ``Cloth`` 常常指向同一目录：
        b_huashan06a.xmod       衣服模型
        b_huashan06a_h.xmod     头部模型
        b_origin_mrsj_2_4_h.dds 头部贴图
    只替换衣服时不能把 ``_h`` / ``_hs`` 文件一起写进去，否则头部也会被换掉。
    """
    return (kind or "").strip().lower() == "cloth" and suffix in ("_h", "_hs")


def plan_model_pair(
    res_dir: Path,
    dest_model: str,
    source_model: str,
    *,
    kind: str = "",
) -> ModelFilePlan | None:
    """规划一个部件（dest_model 当前外观 -> source_model 新外观）。

    真实客户端同一目录里往往有多个部件（衣/裤/鞋/帽），贴图命名也不一定跟
    模型名一致（``b_card001.xmod`` 引用 ``b_cdcloth001_*.dds``）。这里按
    “文件名后缀 -> 目录后缀 -> mtl 角色 + 部件标记”逐级匹配，确保：
    - 模型、头部/物理模型按后缀一一对应；
    - 贴图优先原地替换，目标确实没有时再按源文件名追加；
    - 所有 mtl 都跟随对应的模型重写，不再只处理第一个。
    """
    res_dir = Path(res_dir)
    dest_hit = find_asset_exact(res_dir, dest_model)
    source_hit = find_asset_exact(res_dir, source_model)
    if dest_hit is None or source_hit is None:
        return None

    dest_pkg_path = Path(dest_hit[0])
    source_pkg_path = Path(source_hit[0])
    dest_dir = dir_of(dest_model)
    source_dir = dir_of(source_model)
    dest_stem = stem_of(dest_model)
    source_stem = stem_of(source_model)
    dest_dir_name = dest_dir.rsplit("\\", 1)[-1].lower()
    source_dir_name = source_dir.rsplit("\\", 1)[-1].lower()

    dest_pkg = PckPackage.open(dest_pkg_path)
    source_pkg = dest_pkg if source_pkg_path == dest_pkg_path else PckPackage.open(source_pkg_path)
    plan = ModelFilePlan(package=dest_pkg_path)
    try:
        dest_entries = _entries_in_dir(dest_pkg, dest_dir)
        source_entries = _entries_in_dir(source_pkg, source_dir)
        if not dest_entries:
            plan.unresolved.append(f"目标目录没有可用条目：{dest_dir}")
            return plan

        # 目标目录按“后缀”建表：模型/贴图/物理文件/材质都按同一套后缀对应。
        # 同时保留“目录名后缀”，兼容 b_festival_1_113_d.dds 这种跟目录命名的贴图。
        dest_by_stem: dict[tuple[str, str], PckEntry] = {}
        dest_by_dir: dict[tuple[str, str], PckEntry] = {}
        dest_textures: list[tuple[PckEntry, str, set[str]]] = []
        dest_mtl_entries: list[PckEntry] = []
        for entry in dest_entries:
            stem = stem_of(entry.name)
            ext = ext_of(entry.name)
            key = _role_suffix(stem, dest_stem)
            if key is not None:
                dest_by_stem.setdefault((ext, key), entry)
            key = _role_suffix(stem, dest_dir_name)
            if key is not None:
                dest_by_dir.setdefault((ext, key), entry)
            if ext in _TEXTURE_EXTS:
                base = entry.name.replace("/", "\\").rsplit("\\", 1)[-1].lower()
                dest_textures.append((entry, base, _texture_tokens(entry.name)))
            elif ext == ".mtl":
                dest_mtl_entries.append(entry)

        # 目标目录 mtl 的贴图角色，按 mtl 后缀分组（"" / "_h" / ...），
        # 避免衣服贴图回退到头部材质上。用于“名字对不上但角色一致”。
        dest_roles_by_key: dict[str, dict[str, str]] = {}
        for entry in dest_mtl_entries:
            keys = _suffix_keys(entry.name, dest_stem, dest_dir_name)
            if not keys:
                continue
            try:
                roles = _mtl_texture_roles(dest_pkg.read_entry(entry), dest_stem)
            except Exception:  # noqa: BLE001 - 单个材质损坏不应中断换装
                continue
            dest_roles_by_key.setdefault(keys[0], {}).update(roles)

        # 本部件对应的 mtl：优先 stem 相同/前缀，其次目录内唯一 mtl。
        # 只替换衣服时排除 _h / _hs 头部材质。
        source_mtls = [
            e for e in source_entries
            if ext_of(e.name) == ".mtl"
            and _role_suffix(stem_of(e.name), source_stem) is not None
            and not _is_other_part_suffix(
                kind, _role_suffix(stem_of(e.name), source_stem) or "")
        ]
        if not source_mtls:
            all_mtls = [e for e in source_entries if ext_of(e.name) == ".mtl"]
            if len(all_mtls) == 1:
                source_mtls = all_mtls
        source_roles: dict[str, str] = {}
        source_role_key: dict[str, str] = {}
        for entry in source_mtls:
            keys = _suffix_keys(entry.name, source_stem, source_dir_name)
            key = keys[0] if keys else ""
            roles = _mtl_texture_roles(source_pkg.read_entry(entry), source_stem)
            source_roles.update(roles)
            for name in roles:
                source_role_key.setdefault(name, key)
        mtl_refs = set(source_roles)

        source_by_base = {
            e.name.replace("/", "\\").rsplit("\\", 1)[-1].lower(): e
            for e in source_entries
        }
        dest_by_base = {
            e.name.replace("/", "\\").rsplit("\\", 1)[-1].lower(): e
            for e in dest_entries
        }

        # 本部件所有 xmod 内部直接引用的贴图名（身份装整身模型可能同时有
        # b_x.xmod / b_x_h.xmod / b_x_physx.xmod）。xmod 引用的贴图即使目标
        # 目录没有，也要按源文件名补进去。
        xmod_refs: set[str] = set()
        for entry in source_entries:
            if ext_of(entry.name) not in _MODEL_EXTS:
                continue
            if not _source_included(stem_of(entry.name), source_stem,
                                    source_dir_name, mtl_refs,
                                    entry.name.replace("/", "\\").rsplit("\\", 1)[-1].lower()):
                continue
            suffix = _role_suffix(stem_of(entry.name), source_stem)
            if _is_other_part_suffix(kind, suffix or ""):
                continue
            text = source_pkg.read_entry(entry).decode("latin-1", "ignore")
            xmod_refs.update(
                match.group(0).lower().replace("/", "\\").rsplit("\\", 1)[-1]
                for match in _XMOD_TEXTURE_RE.finditer(text)
            )

        rename: dict[str, str] = {}  # 源贴图 basename -> 目标贴图 basename
        used: set[str] = set()

        def add(dest_entry: PckEntry, source_entry: PckEntry, *,
                payload: bytes | None = None) -> None:
            key = dest_entry.name.replace("/", "\\").lower()
            if key in used:
                return
            used.add(key)
            plan.replacements.append((dest_entry.name, source_entry.name))
            if payload is not None:
                plan.payloads[key] = payload

        def lookup(ext: str, keys: list[str]) -> PckEntry | None:
            for key in keys:
                entry = dest_by_stem.get((ext, key)) or dest_by_dir.get((ext, key))
                if entry is not None:
                    return entry
            return None

        def match_by_role(entry: PckEntry, role: str,
                          mtl_key: str) -> PckEntry | None:
            """名字对不上时，按 mtl 角色 + 部件标记（cloth/pants/helmet）找目标贴图。"""
            if not role:
                return None
            roles = dest_roles_by_key.get(mtl_key, {})
            if not roles:
                return None
            tokens = _texture_tokens(entry.name)
            scored: list[tuple[float, int, str, PckEntry]] = []
            for cand, base, cand_tokens in dest_textures:
                key = cand.name.replace("/", "\\").lower()
                if key in used:
                    continue
                if roles.get(base) != role:
                    continue
                scored.append((_token_score(tokens, cand_tokens), len(base), base, cand))
            if not scored:
                return None
            scored.sort(key=lambda row: (-row[0], row[1], row[2]))
            if len(scored) == 1:
                return scored[0][3]
            best, second = scored[0], scored[1]
            if best[0] > 0 and best[0] > second[0]:
                return best[3]
            return None

        for entry in source_entries:
            stem = stem_of(entry.name)
            ext = ext_of(entry.name)
            name_lower = entry.name.replace("/", "\\").rsplit("\\", 1)[-1].lower()
            if not _source_included(stem, source_stem, source_dir_name,
                                    mtl_refs, name_lower):
                continue
            suffix = _role_suffix(stem, source_stem)
            if _is_other_part_suffix(kind, suffix or ""):
                continue
            if ext == ".mtl":
                continue  # 贴图映射确定后统一处理

            keys = _suffix_keys(entry.name, source_stem, source_dir_name)

            if ext in _MODEL_EXTS:
                dest_entry = lookup(ext, keys)
                if dest_entry is None:
                    plan.unresolved.append(
                        f"目标目录没有模型{(' ' + suffix) if suffix else ''}：{dest_model}")
                    continue
                add(dest_entry, entry)
                continue

            if ext in _TEXTURE_EXTS:
                role = source_roles.get(name_lower) or _texture_role(suffix or "")
                if name_lower in xmod_refs:
                    # xmod 内部写的是贴图文件名，复制新 xmod 后仍会按这个名字
                    # 查找。若把贴图改名成当前目录的旧名字，游戏会找不到贴图，
                    # 表现为整个模型全白；这里只按源文件名替换/追加。
                    dest_entry = dest_by_base.get(name_lower)
                    if dest_entry is not None:
                        add(dest_entry, entry)
                    continue
                dest_entry = lookup(ext, keys)
                if dest_entry is None and name_lower in source_roles:
                    dest_entry = match_by_role(
                        entry, role, source_role_key.get(name_lower, ""))
                if dest_entry is None:
                    # mtl 引用到的贴图会在下面按源文件名追加，不算失败。
                    if name_lower not in mtl_refs:
                        plan.unresolved.append(
                            f"目标目录没有对应贴图（{role}）：{dest_model}")
                    continue
                add(dest_entry, entry)
                rename[name_lower] = (
                    dest_entry.name.replace("/", "\\").rsplit("\\", 1)[-1])
                continue

            # .chb / .cth / .icon 等其它文件：按后缀对应（含 _physx 物理文件）
            dest_entry = lookup(ext, keys)
            if dest_entry is not None:
                add(dest_entry, entry)

        # 补齐 xmod / mtl 引用、但目标目录不存在的贴图（按源文件名追加）。
        additions_seen: set[str] = set()
        for name_lower in sorted(xmod_refs | mtl_refs):
            if name_lower in rename:
                continue
            source_entry = source_by_base.get(name_lower)
            if source_entry is None:
                continue
            dest_entry = dest_by_base.get(name_lower)
            if dest_entry is not None:
                add(dest_entry, source_entry)
                continue
            basename = source_entry.name.replace("/", "\\").rsplit("\\", 1)[-1]
            dest_name = dest_dir + "\\" + basename
            key = dest_name.lower()
            if key in additions_seen:
                continue
            additions_seen.add(key)
            plan.additions.append((dest_name, source_entry.name,
                                   source_pkg.read_entry(source_entry)))

        # 每个 mtl 跟随同后缀的目标 mtl 一起替换；只重写已经映射到目标的贴图名，
        # 没映射的贴图保持原名（上面已按源文件名追加，引用仍然有效）。
        def find_dest_mtl(source_mtl: PckEntry) -> PckEntry | None:
            keys = _suffix_keys(source_mtl.name, source_stem, source_dir_name)
            for entry in dest_mtl_entries:
                dest_keys = _suffix_keys(entry.name, dest_stem, dest_dir_name)
                if any(key in dest_keys for key in keys):
                    return entry
            if len(dest_mtl_entries) == 1 and len(source_mtls) == 1:
                return dest_mtl_entries[0]
            return None

        added_bases = {
            add_name.replace("/", "\\").rsplit("\\", 1)[-1].lower()
            for add_name, _src, _data in plan.additions
        }
        for source_mtl in source_mtls:
            dest_mtl = find_dest_mtl(source_mtl)
            if dest_mtl is None:
                plan.unresolved.append(f"目标目录没有对应材质：{dest_model}")
                continue
            data = source_pkg.read_entry(source_mtl)
            refs = _mtl_texture_roles(data, source_stem)
            # 源包本身就没有的贴图（真实数据里有少量断链，如
            # g_pants_1_97_s.dds）不算映射失败：源模型本身就是这么引用的，
            # 原样保留即可；只有“源包有、目标却写不进去”才跳过 mtl。
            missing = [name for name in refs
                       if name not in rename
                       and name not in dest_by_base
                       and name not in added_bases
                       and name in source_by_base]
            if missing:
                plan.unresolved.append(
                    f"目标目录缺少 mtl 引用的贴图，已跳过 mtl：{', '.join(missing[:3])}")
                continue
            text = data
            for source_name, dest_name in rename.items():
                pattern = re.compile(
                    re.escape(source_name.encode("latin-1", "replace")), re.I)
                text = pattern.sub(dest_name.encode("latin-1", "replace"), text)
            add(dest_mtl, source_mtl, payload=text)

        # composite 模型通过 EffectModel 附加额外特效（如冰晶莲华的莲花）。
        # 换装时把来源目录的 effectmodel.ini 复制到目标目录，并改写目标
        # composite.ini 的 EffectModel 指向；来源没有特效时清空目标配置。
        dest_composite = next(
            (e for e in dest_entries
             if e.name.replace("/", "\\").lower().endswith("\\composite.ini")),
            None)
        source_composite = next(
            (e for e in source_entries
             if e.name.replace("/", "\\").lower().endswith("\\composite.ini")),
            None)
        source_effect_value = ""
        source_effect_entry = None
        if source_composite is not None:
            source_effect_value = _composite_effect_value(
                source_pkg.read_entry(source_composite))
            if source_effect_value:
                effect_base = source_effect_value.replace(
                    "/", "\\").rsplit("\\", 1)[-1].lower()
                source_effect_entry = next(
                    (e for e in source_entries
                     if e.name.replace("/", "\\").lower().rsplit(
                         "\\", 1)[-1] == effect_base), None)
        if dest_composite is not None:
            dest_effect_value = _composite_effect_value(
                dest_pkg.read_entry(dest_composite))
            if source_effect_value and source_effect_entry is not None:
                dest_effect_name = (dest_dir.replace("res\\", "", 1)
                                    + "\\effectmodel.ini")
                dest_effect_entry = next(
                    (e for e in dest_entries
                     if e.name.replace("/", "\\").lower().endswith(
                         "\\effectmodel.ini")), None)
                if dest_effect_entry is not None:
                    add(dest_effect_entry, source_effect_entry)
                else:
                    plan.additions.append((
                        dest_dir + "\\effectmodel.ini",
                        source_effect_entry.name,
                        source_pkg.read_entry(source_effect_entry)))
                add(dest_composite, source_composite or dest_composite,
                    payload=_set_composite_effect(
                        dest_pkg.read_entry(dest_composite), dest_effect_name))
            elif dest_effect_value:
                add(dest_composite, source_composite or dest_composite,
                    payload=_set_composite_effect(
                        dest_pkg.read_entry(dest_composite), ""))
        elif source_effect_value:
            plan.unresolved.append(
                f"目标不是 composite 模型，无法附加特效：{dest_model}")

        if not plan.replacements and not plan.additions:
            plan.unresolved.append(f"没有可替换的文件：{dest_model} -> {source_model}")
    finally:
        if source_pkg is not dest_pkg:
            source_pkg.close()
        dest_pkg.close()
    return plan
