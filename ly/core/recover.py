"""按换装记录恢复单个资源。

只把某条换装记录涉及的包内条目，从**原始备份**
``obj_char.package.orig_bak``（第一次使用本工具修改之前的状态）读出来写回
当前包，因此：

- 不会改动其他装备的修改；
- 不消耗、不切换“还原点”（快照文件本身只读）；
- 写盘前仍会生成一份安全快照，这次“单项恢复”本身也可以撤销。

与整包还原的区别：整包还原会把 ``obj_char.package`` 覆盖成某一时刻的完整
文件；“按记录恢复”只替换这条记录对应的条目，其余条目原样搬运。

冲突规则：如果同一条目还被其他装备的当前换装记录占用，恢复会破坏对方的
外观，因此 :func:`find_conflicts` 会报告冲突，由界面拒绝操作。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

from . import backup as backup_util
from . import backupmeta, effectplan
from .history import SwapRecord
from .pck import PckPackage, WriteEntry, rewrite_package
from .respaths import clear_asset_index, decode_text, find_asset_exact


class RecoverError(Exception):
    """按记录恢复时可以直接展示给用户的错误。"""


@dataclass
class RestoreResult:
    """一次按记录恢复的结果。"""

    source: Path
    safety: Path | None
    restored: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    sources: list[Path] = field(default_factory=list)


def _norm(name: str) -> str:
    return (name or "").replace("/", "\\").lower()


def entry_names(record: SwapRecord) -> list[str]:
    """返回记录涉及的目标条目名（去重，保持原顺序）。"""
    names: list[str] = []
    seen: set[str] = set()
    for dst, _src in record.replacements:
        key = _norm(dst)
        if not key or key in seen:
            continue
        seen.add(key)
        names.append(dst)
    return names


def package_scope(packages: list[Path]) -> tuple[set[str], set[str]]:
    """返回 (包绝对路径小写, 包名小写)，供恢复窗口判断记录归属。"""
    paths = {str(Path(package)).lower() for package in packages}
    names = {Path(package).name.lower() for package in packages}
    return paths, names


def record_touches_packages(res_dir: str | Path, record: SwapRecord,
                            packages: list[Path]) -> bool:
    """记录是否修改了这些包里的条目，或声明使用了这些包。"""
    paths, names = package_scope(packages)
    for dst, _src in record.replacements:
        hit = find_asset_exact(res_dir, dst)
        if hit is not None and str(Path(hit[0])).lower() in paths:
            return True
    if record.packages:
        return bool({name.lower() for name in record.packages} & names)
    return False


def affected_source_keys(res_dir: str | Path, records: list[SwapRecord],
                         packages: list[Path]) -> set[str]:
    """返回所有（含被覆盖的旧记录）涉及这些包的装备键。

    只看当前记录会漏掉“同一装备先改模型、后又只改特效”的旧记录，
    导致恢复资源包后旧记录继续残留。
    """
    return {record.source_key for record in records
            if record.status == "active"
            and record_touches_packages(res_dir, record, packages)}


def dst_names_for_packages(res_dir: str | Path, records: list[SwapRecord],
                           packages: list[Path]) -> set[str]:
    """收集这些包内会被恢复的条目名（含被覆盖的旧记录）。"""
    paths, _names = package_scope(packages)
    names: set[str] = set()
    for record in records:
        for dst, _src in record.replacements:
            hit = find_asset_exact(res_dir, dst)
            if hit is not None and str(Path(hit[0])).lower() in paths:
                names.add(_norm(dst))
    return names


def outside_record(res_dir: str | Path, record: SwapRecord,
                   packages: list[Path]) -> SwapRecord | None:
    """裁剪出记录中不属于这些包的条目，用于恢复资源包后继续回滚。"""
    paths, _names = package_scope(packages)

    def outside(path: str) -> bool:
        hit = find_asset_exact(res_dir, path)
        if hit is None:
            return True
        return str(Path(hit[0])).lower() not in paths

    replacements = [(dst, src) for dst, src in record.replacements
                    if outside(dst)]
    if not replacements:
        return None
    patches = [patch for patch in record.effect_patches
               if outside(str(patch.get("path", "")))]
    return replace(record, replacements=replacements,
                   effect_patches=patches)


def _claims(record: SwapRecord) -> dict[str, set[str] | None]:
    """按包内条目名汇总记录的占用范围。

    整套外观武技的记录带 ``effect_patches``，恢复时只按 ``originals`` 里的
    块名逐个回滚，不会覆盖整个 ``actioneffect.xml``；因此这类记录只占用
    这些块（值为集合）。没有补块数据的记录（旧记录 / ``card-effect:``）
    仍视为独占整个条目（值为 ``None``），保守判为冲突。
    """
    claims: dict[str, set[str] | None] = {}
    for dst, _src in record.replacements:
        key = _norm(dst)
        if not key:
            continue
        patch = next(
            (item for item in getattr(record, "effect_patches", [])
             if isinstance(item, dict)
             and _norm(str(item.get("path", ""))) == key
             and isinstance(item.get("originals"), dict)),
            None)
        blocks = ({_norm(str(name)) for name in patch["originals"]}
                  if patch is not None else None)
        if blocks is None:
            claims[key] = None
        elif key not in claims:
            claims[key] = set(blocks)
        elif claims[key] is not None:
            claims[key].update(blocks)
    return claims


def find_conflicts(
    record: SwapRecord,
    current_records: list[SwapRecord],
) -> list[tuple[SwapRecord, list[str]]]:
    """找出与 ``record`` 争用同一条目的其他“当前”记录。

    同一装备的旧记录不算冲突（恢复时会一起清理）；只比较其他装备。
    对 ``actioneffect.xml`` 这类被多条记录分段修改的文件，只有改到同一段
    才算冲突，避免不同外观武技的记录互相卡住、谁都无法恢复。
    返回 ``[(冲突记录, 冲突条目名), ...]``。
    """
    display = {_norm(name): name for name in entry_names(record)}
    wanted = _claims(record)
    conflicts: list[tuple[SwapRecord, list[str]]] = []
    for other in current_records:
        if other.source_key == record.source_key:
            continue
        shared: list[str] = []
        for key, other_blocks in _claims(other).items():
            if key not in wanted:
                continue
            own_blocks = wanted[key]
            # 任一方独占整个条目（None），或改到同一特效块，才算冲突。
            if (own_blocks is not None and other_blocks is not None
                    and not (own_blocks & other_blocks)):
                continue
            shared.append(display.get(key, key))
        if shared:
            conflicts.append((other, shared))
    return conflicts


def restore_record(
    package: Path,
    record: SwapRecord,
    *,
    names: list[str] | None = None,
    progress: Callable[[int, int, str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    backup_keep: int = backup_util.DEFAULT_KEEP,
    level: int = 6,
    on_snapshot: Callable[[Path], None] | None = None,
) -> RestoreResult:
    """把 ``record`` 涉及的条目从原始备份写回 ``package``。

    - 当前包中不存在的条目，如果原始备份里有，会按原始名称/时间戳补回；
    - 两边都不存在的条目（当年就未写入）会记入 ``skipped``；
    - 当前包有、原始备份没有的条目无法确定原样，直接报错且不写入。
    """
    return _restore_package(
        Path(package), record, names or entry_names(record),
        progress=progress, should_cancel=should_cancel,
        backup_keep=backup_keep, level=level, on_snapshot=on_snapshot)


def _restore_package(
    package: Path,
    record: SwapRecord,
    names: list[str],
    *,
    progress: Callable[[int, int, str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    backup_keep: int = backup_util.DEFAULT_KEEP,
    level: int = 6,
    on_snapshot: Callable[[Path], None] | None = None,
) -> RestoreResult:
    if not package.is_file():
        raise RecoverError(f"当前资源包不存在：{package.name}")

    source = backup_util.original_path(package)
    if not source.is_file():
        raise RecoverError(
            f"未找到原始备份 {source.name}，无法按记录恢复。\n"
            "请使用“改回原来”选择还原点，或先确认原始备份没有被删除。")
    if backupmeta.state(package) == "stale":
        raise RecoverError(
            f"{package.name} 已被游戏更新或外部工具修改，原始备份已经过期。\n"
            "请先在“改回原来”里以当前包重建原始基线，再进行恢复。")

    if not names:
        raise RecoverError("这条换装记录没有可恢复的包内条目。")

    restored: list[str] = []
    skipped: list[str] = []
    restore_map: dict[int, bytes] = {}
    added: list[WriteEntry] = []
    remove_names: set[str] = set()
    safety: Path | None = None

    current = PckPackage.open(package)
    original = PckPackage.open(source)
    try:
        current_by_key = {_norm(e.name): e for e in current.entries}
        original_by_key = {_norm(e.name): e for e in original.entries}
        # 整套外观武技只回滚记录里的默认特效块，不把整个 actioneffect.xml
        # 覆盖成 orig_bak 版本，避免连带撤销其它卡牌/装备的特效修改。
        effect_patches = {
            _norm(str(patch.get("path", ""))): patch
            for patch in getattr(record, "effect_patches", [])
            if isinstance(patch, dict) and patch.get("path")
        }

        for name in names:
            key = _norm(name)
            current_entry = current_by_key.get(key)
            original_entry = original_by_key.get(key)
            patch = effect_patches.get(key)
            if patch is not None and current_entry is not None:
                try:
                    text, changed = effectplan.revert_style_effects(
                        decode_text(current.read_entry(current_entry)),
                        patch.get("originals") or {})
                except Exception:  # noqa: BLE001 - 解析失败时退回整条目恢复
                    pass
                else:
                    if changed:
                        restore_map[current_entry.index] = text.encode("utf-8")
                        restored.append(current_entry.name)
                    else:
                        skipped.append(name)
                    continue
            if current_entry is None and original_entry is None:
                # 当年替换时包内就没有这个条目，无需恢复
                skipped.append(name)
                continue
            if original_entry is None:
                # 当前包有、原始备份没有：这是换装时按源模型文件名追加的贴图，
                # 恢复外观时应当删掉，而不是报错。
                remove_names.add(_norm(name))
                restored.append(current_entry.name)
                continue
            data = original.read_entry(original_entry)
            if current_entry is None:
                # 条目后来被删除：按原始名称与时间戳补回
                added.append(WriteEntry(original_entry.raw_name, data,
                                        original_entry.time_raw,
                                        original_entry.reserved))
                restored.append(original_entry.name)
            else:
                restore_map[current_entry.index] = data
                restored.append(current_entry.name)

        if not restored:
            raise RecoverError("这些条目在当前包和原始备份中都不存在，无需恢复。")

        safety = backup_util.create_safety(package)
        if safety is not None and on_snapshot is not None:
            on_snapshot(safety)

        # 只还原记录涉及的条目，其余压缩流原样搬运，避免重压 3GB 的模型包。
        # added：原始备份有、当前被删的条目；remove_names：换装时追加的贴图。
        rewrite_package(current, restore_map, additions=added,
                        remove_names=remove_names, level=level,
                        progress=progress, should_cancel=should_cancel,
                        stage=getattr(progress, "stage", None),
                        before_replace=current.close)
        backupmeta.record_written(package)
    finally:
        original.close()
        current.close()

    clear_asset_index(package.parent)

    return RestoreResult(source=source, safety=safety,
                         restored=restored, skipped=skipped, sources=[source])


def restore_record_in_res(
    res_dir: str | Path,
    record: SwapRecord,
    *,
    progress: Callable[[int, int, str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    backup_keep: int = backup_util.DEFAULT_KEEP,
    level: int = 6,
    on_snapshot: Callable[[Path], None] | None = None,
) -> RestoreResult:
    """按记录恢复，并自动判断条目当前位于哪个资源包。

    真实客户端的模型可能分布在 ``obj_char_b`` / ``obj_char_g`` / ``obj_weapon``
    等包里；每个包都有自己的 ``*.orig_bak`` 与时间戳快照。先确认所有涉及的
    原始备份都存在，再逐个包写回，避免恢复到一半才发现某个备份缺失。
    """
    res_dir = Path(res_dir)
    names = entry_names(record)
    if not names:
        raise RecoverError("这条换装记录没有可恢复的包内条目。")

    groups: dict[Path, list[str]] = {}
    skipped: list[str] = []
    for name in names:
        hit = find_asset_exact(res_dir, name)
        if hit is None:
            skipped.append(name)
            continue
        groups.setdefault(Path(hit[0]), []).append(name)

    if not groups:
        raise RecoverError(
            "当前资源包中找不到这条记录涉及的任何条目，无法按记录恢复。")

    missing = [pkg for pkg in groups
               if not backup_util.original_path(pkg).is_file()]
    if missing:
        listed = "\n".join(f"  · {pkg.name}.orig_bak" for pkg in missing[:5])
        raise RecoverError(
            f"缺少原始备份，已停止恢复（未写入任何内容）：\n{listed}")
    stale = [pkg for pkg in groups if backupmeta.state(pkg) == "stale"]
    if stale:
        listed = "\n".join(f"  · {pkg.name}" for pkg in stale[:5])
        raise RecoverError(
            f"以下资源包已被游戏更新或外部工具修改，原始备份已过期：\n{listed}\n"
            "请先在“改回原来”里重建原始基线。")

    results = [
        _restore_package(pkg, record, group_names,
                         progress=progress, should_cancel=should_cancel,
                         backup_keep=backup_keep, level=level,
                         on_snapshot=on_snapshot)
        for pkg, group_names in groups.items()
    ]
    primary = results[0]
    return RestoreResult(
        source=primary.source,
        safety=primary.safety,
        restored=[name for result in results for name in result.restored],
        skipped=skipped + [name for result in results for name in result.skipped],
        sources=[result.source for result in results],
    )
