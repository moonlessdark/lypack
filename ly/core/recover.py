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
from . import backupmeta, effectplan, iniedit, overlay, transaction
from .history import SwapRecord
from .pck import PckPackage, WriteEntry, rewrite_package
from .respaths import (
    clear_asset_index,
    decode_text,
    encode_text_like,
    find_asset_exact,
)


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


def _patch_key(patch: dict) -> str:
    return (f"{_norm(str(patch.get('path', '')))}|"
            f"{str(patch.get('section', '')).lower()}|"
            f"{str(patch.get('key', '')).lower()}")


def patch_label(patch: dict) -> str:
    path = Path(str(patch.get("path", ""))).name
    return f"{path} [{patch.get('section')}/{patch.get('key')}]"


def record_packages(res_dir: str | Path, record: SwapRecord) -> list[Path]:
    """返回一条换装记录涉及的全部资源包（模型条目 + alias 数据表）。"""
    res_dir = Path(res_dir)
    packages: list[Path] = []
    for dst, _src in record.replacements:
        hit = find_asset_exact(res_dir, dst)
        if hit is not None:
            package = Path(hit[0])
            if package not in packages:
                packages.append(package)
    for patch in getattr(record, "model_patches", []):
        hit = find_asset_exact(res_dir, str(patch.get("path", "")))
        if hit is not None:
            package = Path(hit[0])
            if package not in packages:
                packages.append(package)
    return packages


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
    # 覆盖层 alias 记录只保存数据表补丁；把数据表本身也算作记录涉及的条目，
    # 否则恢复时找不到要删除的覆盖文件。旧版 alias 记录另有专用恢复分支。
    for patch in getattr(record, "model_patches", []) or []:
        if not isinstance(patch, dict):
            continue
        path = str(patch.get("path", ""))
        key = _norm(path)
        if not key or key in seen:
            continue
        seen.add(key)
        names.append(path)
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
    for package in record_packages(res_dir, record):
        if str(package).lower() in paths:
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
    patches = [patch for patch in record.effect_patches
               if outside(str(patch.get("path", "")))]
    model_patches = [patch for patch in getattr(record, "model_patches", [])
                     if outside(str(patch.get("path", "")))]
    if not replacements and not patches and not model_patches:
        return None
    return replace(record, replacements=replacements,
                   effect_patches=patches, model_patches=model_patches)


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
    for patch in getattr(record, "model_patches", []):
        key = _patch_key(patch)
        if key:
            claims[key] = None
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
    for patch in getattr(record, "model_patches", []):
        display.setdefault(_patch_key(patch), patch_label(patch))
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
    if getattr(record, "model_patches", None):
        raise RecoverError(
            "模型指向记录请使用 restore_record_in_res()，"
            "它会按数据表所在包自动定位。")
    return _restore_package(
        Path(package), record, names or entry_names(record),
        progress=progress, should_cancel=should_cancel,
        backup_keep=backup_keep, level=level, on_snapshot=on_snapshot)


def _build_restore_payload(package: Path, record: SwapRecord,
                           names: list[str]
                           ) -> tuple[Path, dict[int, bytes], list[WriteEntry],
                                      set[str], list[str], list[str]]:
    """计算一个包要恢复的条目，不写盘。

    返回 ``(orig_bak, restore_map, additions, remove_names, restored, skipped)``。
    调用方可以先校验所有包，再统一事务写入。
    """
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
                    text, changed = effectplan.revert_style_patch(
                        decode_text(current.read_entry(current_entry)),
                        patch)
                except Exception:  # noqa: BLE001 - 解析失败时退回整条目恢复
                    pass
                else:
                    if changed:
                        restore_map[current_entry.index] = encode_text_like(
                            current.read_entry(current_entry), text)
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
    finally:
        original.close()
        current.close()
    return source, restore_map, added, remove_names, restored, skipped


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
    source, restore_map, added, remove_names, restored, skipped = \
        _build_restore_payload(package, record, names)

    safety = backup_util.create_safety(package)
    if safety is not None and on_snapshot is not None:
        on_snapshot(safety)

    current = PckPackage.open(package)
    try:
        # 只还原记录涉及的条目，其余压缩流原样搬运，避免重压 3GB 的模型包。
        # added：原始备份有、当前被删的条目；remove_names：换装时追加的贴图。
        rewrite_package(current, restore_map, additions=added,
                        remove_names=remove_names, level=level,
                        progress=progress, should_cancel=should_cancel,
                        stage=getattr(progress, "stage", None),
                        before_replace=current.close)
    finally:
        current.close()
    backupmeta.record_written(package)
    clear_asset_index(package.parent)

    return RestoreResult(source=source, safety=safety,
                         restored=restored, skipped=skipped, sources=[source])


def _restore_alias_record_in_res(
    res_dir: str | Path,
    record: SwapRecord,
    *,
    progress: Callable[[int, int, str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    level: int = 6,
    on_snapshot: Callable[[Path], None] | None = None,
) -> RestoreResult:
    """按 alias 记录只回滚它改过的 ini 行。

    先打开所有包校验当前值，再统一保存安全快照、生成临时包、事务提交；
    任何一行当前值已被外部修改时整体拒绝，不会出现“恢复一半”。
    """
    res_dir = Path(res_dir)
    patches = list(getattr(record, "model_patches", []) or [])
    if not patches:
        raise RecoverError("这条模型指向记录没有可恢复的数据行。")
    if record.replacements:
        raise RecoverError(
            "该记录同时包含模型指向和文件替换，请先恢复文件替换部分。")

    by_path: dict[str, list[dict]] = {}
    for patch in patches:
        path = str(patch.get("path", ""))
        if not path:
            raise RecoverError("模型指向记录缺少数据表路径。")
        by_path.setdefault(path, []).append(patch)

    payloads: list[tuple[Path, int, bytes]] = []
    packages: list[Path] = []
    opened: dict[Path, PckPackage] = {}
    try:
        for path, path_patches in by_path.items():
            hit = find_asset_exact(res_dir, path)
            if hit is None:
                raise RecoverError(f"找不到数据表：{path}")
            package = Path(hit[0])
            if package not in packages:
                packages.append(package)
            pkg = opened.get(package)
            if pkg is None:
                pkg = PckPackage.open(package)
                opened[package] = pkg
            entries = {_norm(e.name): e for e in pkg.entries}
            entry = entries.get(_norm(path))
            if entry is None:
                raise RecoverError(f"包内数据表不存在：{package.name} :: {path}")
            current = pkg.read_entry(entry)
            try:
                new_data = iniedit.revert_patches(current, path_patches)
            except iniedit.IniPatchError as exc:
                raise RecoverError(
                    f"{package.name} 的数据表已被其他修改，已停止恢复：\n{exc}"
                ) from exc
            payloads.append((package, entry.index, new_data))
    finally:
        for pkg in opened.values():
            pkg.close()

    if not payloads:
        raise RecoverError("没有可恢复的数据行。")

    safeties: list[Path] = []
    for package in packages:
        safety = backup_util.create_safety(package)
        if safety is None:
            raise RecoverError(
                f"无法保存还原前安全快照：{package.name}，已停止恢复。")
        safeties.append(safety)
        if on_snapshot is not None:
            on_snapshot(safety)

    txn_items: list[tuple[Path, Path]] = []
    temps: list[Path] = []
    try:
        for package in packages:
            pkg = PckPackage.open(package)
            try:
                repl_map = {
                    entry_index: data
                    for pkg_path, entry_index, data in payloads
                    if pkg_path == package
                }
                tmp = transaction.new_path(package)
                try:
                    tmp.unlink(missing_ok=True)
                except OSError as exc:
                    raise RecoverError(
                        f"无法清理旧临时包 {tmp.name}：{exc}") from exc
                rewrite_package(
                    pkg, repl_map, level=level, progress=progress,
                    stage=getattr(progress, "stage", None),
                    should_cancel=should_cancel,
                    dest=tmp, replace=False)
                temps.append(tmp)
                txn_items.append((package, tmp))
            finally:
                pkg.close()
        txn = transaction.PackageTransaction(res_dir, txn_items)
        txn.commit(progress=progress, should_cancel=should_cancel)
    except Exception:
        for tmp in temps:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        raise

    for package in packages:
        backupmeta.record_written(package)
    clear_asset_index(res_dir)
    return RestoreResult(
        source=packages[0], safety=safeties[0] if safeties else None,
        restored=[patch_label(patch) for patch in patches],
        sources=packages)


def record_is_overlay(res_dir: str | Path, record: SwapRecord) -> bool:
    """判断记录是否为优先加载覆盖层记录。

    ``mode`` 是首选依据；旧版记录没有 mode 时，若其条目出现在覆盖层里，
    也按覆盖层恢复，避免误去写原始包。
    """
    if getattr(record, "mode", "") == overlay.MODE:
        return True
    if getattr(record, "model_patches", None):
        # 旧版 alias 记录必须回滚原始数据表，不能按覆盖层处理。
        return False
    names = {_norm(name) for name in entry_names(record)}
    if not names:
        return False
    try:
        return bool(names & set(overlay.read_entries(res_dir)))
    except overlay.OverlayError:
        return False


def _restore_overlay_record_in_res(
    res_dir: str | Path,
    record: SwapRecord,
    *,
    progress: Callable[[int, int, str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    keep_records: list[SwapRecord] | None = None,
) -> RestoreResult:
    """从覆盖层删除一条记录的条目；其他记录与原始资源包保持不变。"""
    res_dir = Path(res_dir)
    path = overlay.overlay_path(res_dir)
    try:
        current = overlay.read_entries(res_dir)
    except overlay.OverlayError as exc:
        raise RecoverError(str(exc)) from exc
    if not current:
        raise RecoverError(
            "覆盖层不存在或已经为空；这条记录可能已经恢复。")

    names = {_norm(name) for name in entry_names(record)}
    remove = names & set(current)
    if not remove:
        raise RecoverError(
            "覆盖层中找不到这条记录涉及的文件；"
            "请确认没有手动删除过 lypack_override.package。")

    patches = {
        _norm(str(patch.get("path", ""))): patch
        for patch in getattr(record, "effect_patches", [])
        if isinstance(patch, dict) and patch.get("path")
        and isinstance(patch.get("originals"), dict)
    }

    keep: set[str] = set()
    for other in keep_records or []:
        if other is record:
            continue
        if not record_is_overlay(res_dir, other):
            continue
        keep.update(_norm(name) for name in entry_names(other))

    # 其他记录在同一文件里改到的行：不同行可以合并恢复，同一行会互相覆盖。
    other_lines: dict[str, set[str]] = {}
    for other in keep_records or []:
        if other is record or not record_is_overlay(res_dir, other):
            continue
        for item in getattr(other, "effect_patches", []) or []:
            if not isinstance(item, dict):
                continue
            originals = item.get("originals")
            if not isinstance(originals, dict) or not originals:
                continue
            key = _norm(str(item.get("path", "")))
            other_lines.setdefault(key, set()).update(
                str(line) for line in originals)
    for key, patch in patches.items():
        own = {str(line) for line in (patch.get("originals") or {})}
        overlap = own & other_lines.get(key, set())
        if overlap:
            shown = "、".join(sorted(overlap)[:3])
            raise RecoverError(
                "这条记录改到的行仍被其他换装记录占用，单独恢复会破坏它们的外观；"
                "请先恢复占用这些行的记录。\n"
                f"冲突行：{shown}")

    merged = dict(current)
    restored: list[str] = []
    changed_any = False
    for key in sorted(remove):
        name, data = current[key]
        patch = patches.get(key)
        if patch is not None:
            if key not in keep:
                # 最后一个占用该文件的记录：直接移除条目即可回到原始资源。
                merged.pop(key, None)
                restored.append(name)
                changed_any = True
                continue
            try:
                text, changed = effectplan.revert_style_patch(
                    decode_text(data), patch)
            except Exception:  # noqa: BLE001 - 解析失败时退回整条目删除
                text, changed = "", False
            if not changed:
                # 本次改到的行已经回滚过，文件里只剩其他记录的修改。
                restored.append(name)
                changed_any = True
                continue
            # 文件仍被其他记录占用：只写回本次回滚后的内容，保留对方改到的
            # 其它行；不能整条移除，也不能把本次未回滚的旧值留在覆盖层里。
            merged[key] = (name, encode_text_like(data, text))
            restored.append(name)
            changed_any = True
            continue
        if key not in keep:
            merged.pop(key, None)
            restored.append(name)
            changed_any = True

    if not changed_any:
        raise RecoverError(
            "这条记录的文件仍被其他换装记录占用，单独恢复会破坏它们的外观；"
            "请先恢复占用这些文件的记录。")

    safety = backup_util.create_safety(path) if path.is_file() else None
    if should_cancel is not None and should_cancel():
        raise RecoverError("已取消")
    try:
        if merged:
            overlay.write_entries(
                res_dir, merged, progress=progress,
                should_cancel=should_cancel)
        else:
            overlay.remove_all(res_dir)
    except overlay.OverlayError as exc:
        raise RecoverError(str(exc)) from exc

    clear_asset_index(res_dir)
    skipped = [name for name in entry_names(record)
               if _norm(name) not in remove]
    return RestoreResult(
        source=path, safety=safety, restored=sorted(set(restored)),
        skipped=skipped,
        sources=[path] if path.exists() else [])


def restore_record_in_res(
    res_dir: str | Path,
    record: SwapRecord,
    *,
    progress: Callable[[int, int, str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    backup_keep: int = backup_util.DEFAULT_KEEP,
    level: int = 6,
    on_snapshot: Callable[[Path], None] | None = None,
    keep_records: list[SwapRecord] | None = None,
) -> RestoreResult:
    """按记录恢复，并自动判断条目当前位于覆盖层还是原始资源包。

    覆盖层记录只删除 ``lypack_override.package`` 里的对应条目，原始资源包
    完全没有被修改；旧版文件替换记录仍按 ``*.orig_bak`` 回写。
    ``keep_records`` 是仍然生效的其他记录，用于避免误删共享条目。
    """
    res_dir = Path(res_dir)
    try:
        transaction.recover_pending(res_dir)
    except transaction.TransactionError as exc:
        raise RecoverError(str(exc)) from exc
    if record_is_overlay(res_dir, record):
        return _restore_overlay_record_in_res(
            res_dir, record, progress=progress, should_cancel=should_cancel,
            keep_records=keep_records)
    if getattr(record, "model_patches", None):
        return _restore_alias_record_in_res(
            res_dir, record, progress=progress, should_cancel=should_cancel,
            level=level, on_snapshot=on_snapshot)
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

    safeties: list[Path] = []
    prepared = []
    for pkg, group_names in groups.items():
        safety = backup_util.create_safety(pkg)
        if safety is None:
            raise RecoverError(
                f"无法保存还原前安全快照：{pkg.name}，已停止恢复。")
        safeties.append(safety)
        if on_snapshot is not None:
            on_snapshot(safety)
        prepared.append((pkg, _build_restore_payload(pkg, record, group_names)))

    txn_items: list[tuple[Path, Path]] = []
    temps: list[Path] = []
    try:
        for pkg, payload in prepared:
            source, restore_map, added, remove_names, _restored, _skipped = payload
            current = PckPackage.open(pkg)
            try:
                tmp = transaction.new_path(pkg)
                try:
                    tmp.unlink(missing_ok=True)
                except OSError as exc:
                    raise RecoverError(
                        f"无法清理旧临时包 {tmp.name}：{exc}") from exc
                rewrite_package(
                    current, restore_map, additions=added,
                    remove_names=remove_names, level=level,
                    progress=progress, should_cancel=should_cancel,
                    stage=getattr(progress, "stage", None),
                    dest=tmp, replace=False)
                temps.append(tmp)
                txn_items.append((pkg, tmp))
            finally:
                current.close()
        txn = transaction.PackageTransaction(res_dir, txn_items)
        txn.commit(progress=progress, should_cancel=should_cancel)
    except Exception:
        for tmp in temps:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        raise

    for pkg in groups:
        backupmeta.record_written(pkg)
    clear_asset_index(res_dir)

    return RestoreResult(
        source=prepared[0][1][0],
        safety=safeties[0] if safeties else None,
        restored=[name for _pkg, payload in prepared for name in payload[4]],
        skipped=skipped + [name for _pkg, payload in prepared
                           for name in payload[5]],
        sources=[payload[0] for _pkg, payload in prepared],
    )
