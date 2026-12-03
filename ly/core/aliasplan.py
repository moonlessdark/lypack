"""模型指向（alias）规划。

与“把目标模型文件复制进当前模型目录”的文件替换不同，alias 只改数据表里
指向模型的那一行：

- 身份装：``itemartstatic.ini[ArtPack]`` 的 ``MaleModel`` / ``FemaleModel``
- 风物志 / 武器 / 坐骑 / 饰品：``card.ini[段]`` 的
  ``MaleModelData`` / ``FemaleModelData``

关键点是 **按部件合成**，不是整串复制目标值。风物志服装的
``Cloth/Pants/Shoes/Hat`` 分段结构允许：

- 目标有同类型部件 → 用目标路径；
- 目标缺少该部件 → 保留当前路径（与文件替换的“缺失部件保持原样”一致）；
- 目标多出的部件 → 忽略（与现有 ``_paired_models`` 一致）。

这样整套、仅衣服、仅头部、目标缺头部都能用同一条 ini 补丁表达。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .catalog import (
    DATA_FILES,
    ArtItem,
    _model_data_pairs,
    _norm_kind,
)
from .iniedit import IniIndex, build_index
from .respaths import find_asset_exact, norm_rel, read_asset

# 模型字段所在的包内路径。真实客户端这三个文件通常都在 share.package，
# 但这里只记录包内路径，实际包由 find_asset_exact() 解析。
TABLE_PATHS = {
    "equipment": DATA_FILES["equipment"],
    "itemartstatic": DATA_FILES["itemartstatic"],
    "card": DATA_FILES["card"],
}

_BODY_KINDS = {"cloth", "pants", "shoes"}
_HEAD_KINDS = {"hat"}


@dataclass
class AliasResult:
    """一次 alias 规划的结果；没有 patches 时由调用方回退文件替换。"""

    patches: list[dict] = field(default_factory=list)
    packages: list[Path] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class TableCache:
    """一次批量规划内复用数据表字节，避免每个物品都重新读包。"""

    def __init__(self, res_dir: str | Path) -> None:
        self.res_dir = Path(res_dir)
        self._data: dict[str, bytes | None] = {}
        self._packages: dict[str, Path | None] = {}
        self._indexes: dict[str, IniIndex | None] = {}

    def read(self, rel: str) -> bytes | None:
        key = norm_rel(rel)
        if key not in self._data:
            self._data[key] = read_asset(self.res_dir, rel)
        return self._data[key]

    def index(self, rel: str) -> IniIndex | None:
        key = norm_rel(rel)
        if key not in self._indexes:
            data = self.read(rel)
            self._indexes[key] = build_index(data) if data is not None else None
        return self._indexes[key]

    def package(self, rel: str) -> Path | None:
        key = norm_rel(rel)
        if key not in self._packages:
            hit = find_asset_exact(self.res_dir, rel)
            self._packages[key] = Path(hit[0]) if hit is not None else None
        return self._packages[key]


def parse_model_parts(raw: str) -> list[tuple[str, str]]:
    """把 ``Kind,path;Kind,path`` 或单路径拆成部件列表。"""
    text = (raw or "").strip()
    if not text:
        return []
    parts = _model_data_pairs(text)
    if parts:
        return parts
    return [("", text)]


def compose_model_data(src_raw: str, dst_raw: str,
                       part_scope: str = "all") -> str:
    """按部件合成模型数据；返回应写入当前物品的新值。

    ``part_scope`` 与界面一致：``all`` / ``body`` / ``head``。目标缺少的部件
    保留当前值，目标多出的部件忽略。
    """
    src_parts = parse_model_parts(src_raw)
    dst_parts = parse_model_parts(dst_raw)
    if not src_parts or not dst_parts:
        return src_raw

    eligible = None
    if part_scope == "body":
        eligible = _BODY_KINDS
    elif part_scope == "head":
        eligible = _HEAD_KINDS

    used: set[int] = set()
    out: list[tuple[str, str]] = []
    changed = False
    for kind, path in src_parts:
        key = _norm_kind(kind)
        # 非本次替换范围的部件必须保留，不能从合成结果里丢掉。
        if eligible is not None and key not in eligible:
            out.append((kind, path))
            continue
        idx = next((i for i, (dk, _dp) in enumerate(dst_parts)
                    if i not in used and _norm_kind(dk) == key), None)
        if idx is None:
            out.append((kind, path))
            continue
        used.add(idx)
        new_path = dst_parts[idx][1]
        if new_path != path:
            changed = True
        out.append((kind, new_path))

    if not changed:
        return src_raw
    if all(not kind for kind, _path in out):
        return out[0][1]
    return ";".join(f"{kind},{path}" for kind, path in out)


def _norm_value(value: str) -> str:
    return (value or "").strip().replace("/", "\\").casefold()


def stale_items(context: "AliasContext", items: list[ArtItem]) -> list[str]:
    """返回加载后模型字段已被其它操作改写的物品标签。

    alias 恢复/应用只改数据表，内存里的 ``ArtItem`` 仍是旧路径；如果用户
    连续操作而没有重新加载，文件替换会按旧路径写进错误的模型目录。
    这里在规划阶段对比当前表值与加载时记录值，提前拒绝这类过期数据。
    """
    stale: list[str] = []
    for item in items:
        for ref in item.model_refs.values():
            path = TABLE_PATHS.get(ref.table)
            if not path:
                continue
            index = context.tables.index(path)
            if index is None:
                continue
            current = index.value(ref.section, ref.key)
            if current is None:
                continue
            if _norm_value(current) != _norm_value(ref.raw):
                stale.append(item.label or item.key)
                break
    return stale


class AliasContext:
    """一次换装规划共享的数据表缓存与共享段统计。"""

    def __init__(self, catalog) -> None:
        self.catalog = catalog
        self.res_dir = Path(catalog.res_dir)
        self.tables = TableCache(self.res_dir)
        self.section_users: dict[str, set[str]] = {}
        for item in catalog.items:
            for ref in item.model_refs.values():
                if ref.table == "itemartstatic" and ref.section:
                    self.section_users.setdefault(
                        ref.section.lower(), set()).add(item.key)

    def plan(self, original: ArtItem, target: ArtItem, *,
             genders: list[str],
             part_scope: str = "all") -> AliasResult:
        result = AliasResult()
        seen: dict[tuple[str, str, str], str] = {}
        warned_sections: set[str] = set()

        for gender in genders:
            src_ref = original.model_refs.get(gender)
            dst_ref = target.model_refs.get(gender)
            if src_ref is None or dst_ref is None:
                missing = "当前物品" if src_ref is None else "目标物品"
                result.blockers.append(
                    f"「{original.label} → {target.label}」缺少{missing}的"
                    f"{'男' if gender == 'male' else '女'}性模型字段，"
                    "无法用模型指向替换。")
                continue
            src_path = TABLE_PATHS.get(src_ref.table)
            dst_path = TABLE_PATHS.get(dst_ref.table)
            if not src_path or not dst_path:
                result.blockers.append(
                    f"「{original.label} → {target.label}」的模型来源未知，"
                    "无法用模型指向替换。")
                continue
            src_pkg = self.tables.package(src_path)
            dst_pkg = self.tables.package(dst_path)
            if src_pkg is None or dst_pkg is None:
                result.blockers.append(
                    f"「{original.label} → {target.label}」的数据表缺失："
                    f"{Path(src_path).name if src_pkg is None else Path(dst_path).name}")
                continue
            src_index = self.tables.index(src_path)
            dst_index = self.tables.index(dst_path)
            if src_index is None or dst_index is None:
                result.blockers.append(
                    f"「{original.label} → {target.label}」无法读取数据表，"
                    "无法用模型指向替换。")
                continue
            src_raw = src_index.value(src_ref.section, src_ref.key)
            dst_raw = dst_index.value(dst_ref.section, dst_ref.key)
            if src_raw is None or dst_raw is None:
                result.blockers.append(
                    f"「{original.label} → {target.label}」的模型字段已不存在，"
                    "可能需要重新加载客户端数据。")
                continue
            applied = compose_model_data(src_raw, dst_raw, part_scope)
            if _norm_value(applied) == _norm_value(src_raw):
                continue

            claim = (norm_rel(src_path), src_ref.section.lower(),
                     src_ref.key.lower())
            previous = seen.get(claim)
            if previous is not None:
                if _norm_value(previous) != _norm_value(applied):
                    result.blockers.append(
                        f"「{original.label} → {target.label}」同一数据行出现"
                        "不同修改，请分次应用。")
                continue
            seen[claim] = applied
            patch = {
                "path": src_path,
                "section": src_ref.section,
                "key": src_ref.key,
                "original": src_raw,
                "applied": applied,
                "original_line": src_index.line(
                    src_ref.section, src_ref.key) or "",
            }
            result.patches.append(patch)
            if src_pkg not in result.packages:
                result.packages.append(src_pkg)

            if (src_ref.table == "itemartstatic"
                    and len(self.section_users.get(
                        src_ref.section.lower(), ())) > 1
                    and src_ref.section.lower() not in warned_sections):
                warned_sections.add(src_ref.section.lower())
                result.warnings.append(
                    f"ArtPack 段 {src_ref.section} 被多件装备共用，"
                    "修改会同时影响它们（与现有文件替换一致）。")

        return result
