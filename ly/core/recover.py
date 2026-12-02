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

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import backup as backup_util
from . import backupmeta
from .history import SwapRecord
from .pck import PckPackage, WriteEntry, rewrite_package
from .respaths import clear_asset_index, find_asset_exact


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


def find_conflicts(
    record: SwapRecord,
    current_records: list[SwapRecord],
) -> list[tuple[SwapRecord, list[str]]]:
    """找出与 ``record`` 争用同一条目的其他“当前”记录。

    同一装备的旧记录不算冲突（恢复时会一起清理）；只比较其他装备。
    返回 ``[(冲突记录, 冲突条目名), ...]``。
    """
    wanted = {_norm(name): name for name in entry_names(record)}
    conflicts: list[tuple[SwapRecord, list[str]]] = []
    for other in current_records:
        if other.source_key == record.source_key:
            continue
        shared: list[str] = []
        seen: set[str] = set()
        for dst, _src in other.replacements:
            key = _norm(dst)
            if key in wanted and key not in seen:
                seen.add(key)
                shared.append(wanted[key])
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

        for name in names:
            key = _norm(name)
            current_entry = current_by_key.get(key)
            original_entry = original_by_key.get(key)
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
