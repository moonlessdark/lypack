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
    if name_lower.endswith(".mtl"):
        return stem == source_stem
    if stem == source_stem or stem.startswith(source_stem + "_"):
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
    """规划一个部件（dest_model 当前外观 -> source_model 新外观）。"""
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

        # 目标目录按角色建表：模型后缀 / 贴图后缀 / mtl
        dest_models: dict[str, PckEntry] = {}
        dest_textures: dict[str, PckEntry] = {}
        dest_other: dict[str, PckEntry] = {}
        for entry in dest_entries:
            stem = stem_of(entry.name)
            ext = ext_of(entry.name)
            if ext in _MODEL_EXTS and stem.startswith(dest_stem):
                dest_models[_texture_suffix(stem, dest_stem)] = entry
            elif ext in _TEXTURE_EXTS and stem.startswith(dest_stem):
                dest_textures[_texture_suffix(stem, dest_stem)] = entry
            elif stem == dest_stem:
                dest_other[ext] = entry

        source_mtl = next(
            (e for e in source_entries
             if stem_of(e.name) == source_stem and ext_of(e.name) == ".mtl"), None)
        mtl_refs: dict[str, str] = {}
        mtl_bytes = b""
        if source_mtl is not None:
            mtl_bytes = source_pkg.read_entry(source_mtl)
            mtl_refs = _mtl_texture_roles(mtl_bytes, source_stem)

        source_by_base = {
            e.name.replace("/", "\\").rsplit("\\", 1)[-1].lower(): e
            for e in source_entries
        }
        dest_by_base = {
            e.name.replace("/", "\\").rsplit("\\", 1)[-1].lower(): e
            for e in dest_entries
        }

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

        for entry in source_entries:
            stem = stem_of(entry.name)
            ext = ext_of(entry.name)
            name_lower = entry.name.replace("/", "\\").rsplit("\\", 1)[-1].lower()
            if not _source_included(stem, source_stem, source_dir_name,
                                    set(mtl_refs), name_lower):
                continue
            suffix = _texture_suffix(stem, source_stem)
            if _is_other_part_suffix(kind, suffix):
                continue

            if ext == ".mtl":
                dest_mtl = dest_other.get(".mtl")
                if dest_mtl is not None:
                    add(dest_mtl, entry, payload=b"")  # 等贴图映射确定后再重写
                continue

            if ext in _MODEL_EXTS:
                dest_entry = dest_models.get(suffix)
                if dest_entry is None:
                    plan.unresolved.append(
                        f"目标目录没有模型{(' ' + suffix) if suffix else ''}：{dest_model}")
                    continue
                add(dest_entry, entry)
                continue

            if ext in _TEXTURE_EXTS:
                role = mtl_refs.get(name_lower) or _texture_role(suffix)
                dest_entry = None
                if suffix and suffix in dest_textures:
                    dest_entry = dest_textures[suffix]
                elif role == "diffuse":
                    dest_entry = dest_textures.get("", dest_textures.get("_d"))
                elif role == "normal":
                    dest_entry = dest_textures.get("_n", dest_textures.get("_h"))
                elif role == "specular":
                    dest_entry = dest_textures.get("_s", dest_textures.get("s"))
                elif suffix:
                    dest_entry = dest_textures.get(suffix)
                if dest_entry is None:
                    plan.unresolved.append(
                        f"目标目录没有对应贴图（{role}）：{dest_model}")
                    continue
                add(dest_entry, entry)
                rename[name_lower] = dest_entry.name.replace("/", "\\").rsplit("\\", 1)[-1]
                continue

            # .chb / .cth 等碰撞文件：只在目标同名文件存在时替换
            dest_entry = dest_other.get(ext)
            if dest_entry is not None:
                add(dest_entry, entry)

        # 武器 xmod 内部直接引用贴图文件名。除了按角色替换目标贴图，还要
        # 把 xmod 引用的文件补进目标目录：已有的按同名替换，没有的按源文件名追加。
        source_xmod = next(
            (e for e in source_entries
             if stem_of(e.name) == source_stem and ext_of(e.name) == ".xmod"), None)
        if source_xmod is not None:
            text = source_pkg.read_entry(source_xmod).decode("latin-1", "ignore")
            refs = {match.group(0).lower().replace("/", "\\").rsplit("\\", 1)[-1]
                    for match in _XMOD_TEXTURE_RE.finditer(text)}
            additions_seen: set[str] = set()
            for name_lower in sorted(refs):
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

        # 重写 .mtl 里的贴图名，让它指向目标目录真实存在的贴图。
        # 只要有一张贴图没能映射过去，就不替换 mtl——半截映射比不换更危险。
        mtl_dest = dest_other.get(".mtl")
        mtl_key = (mtl_dest.name.replace("/", "\\").lower()
                   if mtl_dest is not None else None)
        if mtl_key is not None and mtl_key in plan.payloads:
            missing = [name for name in mtl_refs if name not in rename]
            if missing:
                plan.payloads.pop(mtl_key, None)
                plan.replacements = [pair for pair in plan.replacements
                                     if pair[0].replace("/", "\\").lower() != mtl_key]
                used.discard(mtl_key)
                plan.unresolved.append(
                    f"目标目录缺少 mtl 引用的贴图，已跳过 mtl：{', '.join(missing[:3])}")
            else:
                # 只改贴图文件名，不改 [材质段名]：xmod 内部模型名是原样复制的，
                # 材质段仍需与源模型名一致。
                text = mtl_bytes
                for source_name, dest_name in rename.items():
                    pattern = re.compile(
                        re.escape(source_name.encode("latin-1", "replace")), re.I)
                    text = pattern.sub(dest_name.encode("latin-1", "replace"), text)
                plan.payloads[mtl_key] = text

        if not plan.replacements:
            plan.unresolved.append(f"没有可替换的文件：{dest_model} -> {source_model}")
    finally:
        if source_pkg is not dest_pkg:
            source_pkg.close()
        dest_pkg.close()
    return plan
