"""资源包备份管理。

备份策略：

1. **原始备份**：``obj_char.package.orig_bak``
   第一次修改前创建，作为“最初状态”的整包基线。
2. **还原前安全快照**：``obj_char.package.restore_bak``
   每次还原前覆盖保存一份，用于撤销最近一次还原，不累积。

旧版本的滚动快照 ``*.bak_时间戳`` 仍保留读取/清理函数，但新逻辑不再生成。
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import backupmeta

ORIGINAL_SUFFIX = ".orig_bak"
SNAPSHOT_MARK = ".bak_"
SAFETY_SUFFIX = ".restore_bak"
DEFAULT_KEEP = 5

# 逻辑类别 -> 物理包。obj_other / obj_npc 都算坐骑。
RESTORE_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("服装男", ("obj_char_b.package",)),
    ("服装女", ("obj_char_g.package",)),
    ("武器", ("obj_weapon.package",)),
    ("坐骑", ("obj_other.package", "obj_npc.package")),
    # 旧版文件替换可能改 share.package 里的模型字段或特效数据表；
    # 单独归组，避免混在“其他”里。
    ("数据表", ("share.package",)),
)


@dataclass
class BackupPoint:
    """一个可用的还原点。"""

    path: Path
    kind: str  # "original" | "snapshot"
    time: datetime
    size: int

    @property
    def label(self) -> str:
        return "原始备份" if self.kind == "original" else "自动快照"

    @property
    def time_text(self) -> str:
        return self.time.strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class RestoreGroup:
    """还原窗口的一行：一个逻辑类别，可包含多个物理包。"""

    label: str
    packages: list[Path]

    @property
    def size(self) -> int:
        total = 0
        for package in self.packages:
            try:
                total += original_path(package).stat().st_size
            except OSError:
                continue
        return total

    @property
    def time_text(self) -> str:
        moments = []
        for package in self.packages:
            try:
                moments.append(original_path(package).stat().st_mtime)
            except OSError:
                continue
        if not moments:
            return "-"
        return datetime.fromtimestamp(max(moments)).strftime("%Y-%m-%d %H:%M:%S")

    @property
    def state(self) -> str:
        states = [backupmeta.state(package) for package in self.packages]
        if any(value == "stale" for value in states):
            return "stale"
        if any(value == "unknown" for value in states):
            return "unknown"
        if any(value == "none" for value in states):
            return "none"
        return "ok"

    @property
    def state_label(self) -> str:
        return {
            "stale": "已过期",
            "unknown": "版本未知",
            "none": "无原始备份",
            "ok": "有效",
        }.get(self.state, "未知")


def original_path(package: Path) -> Path:
    return package.with_name(package.name + ORIGINAL_SUFFIX)


def safety_path(package: Path) -> Path:
    return package.with_name(package.name + SAFETY_SUFFIX)


def snapshot_paths(package: Path) -> list[Path]:
    """按时间从旧到新返回所有滚动快照。"""
    return sorted(package.parent.glob(package.name + SNAPSHOT_MARK + "*"))


def list_points(package: Path) -> list[BackupPoint]:
    """返回全部还原点：原始备份在前，快照从新到旧。"""
    points: list[BackupPoint] = []
    orig = original_path(package)
    if orig.is_file():
        points.append(_point(orig, "original"))
    for path in reversed(snapshot_paths(package)):
        points.append(_point(path, "snapshot"))
    return points


def packages_with_backups(res_dir: str | Path) -> list[Path]:
    """返回 ``res`` 下存在备份的资源包，最近有备份的排在前面。

    真实客户端的换装条目分布在 ``obj_char_b`` / ``obj_char_g`` /
    ``obj_weapon`` / ``obj_npc`` 等多个包里，备份也分别生成在各自的包旁边；
    还原窗口不能只看 ``obj_char.package``。
    """
    res_dir = Path(res_dir)
    try:
        candidates = list(res_dir.glob("*.package"))
    except OSError:
        return []
    found: list[tuple[float, Path]] = []
    for package in candidates:
        points = list_points(package)
        if not points:
            continue
        newest = max(point.time.timestamp() for point in points)
        found.append((newest, package))
    found.sort(key=lambda item: item[0], reverse=True)
    return [package for _stamp, package in found]


def restore_groups(res_dir: str | Path) -> list[RestoreGroup]:
    """返回还原窗口的逻辑类别；只包含当前存在 ``orig_bak`` 的包。"""
    res_dir = Path(res_dir)
    groups: list[RestoreGroup] = []
    known: set[str] = set()
    for label, names in RESTORE_GROUPS:
        packages = [res_dir / name for name in names
                    if (res_dir / name).is_file()
                    and original_path(res_dir / name).is_file()]
        known.update(name.lower() for name in names)
        if packages:
            groups.append(RestoreGroup(label, packages))

    # 兼容旧客户端 / 历史遗留包；不要静默隐藏，否则用户无法恢复。
    try:
        candidates = sorted(res_dir.glob("*.package"))
    except OSError:
        candidates = []
    others = [package for package in candidates
              if package.name.lower() not in known
              and original_path(package).is_file()]
    if others:
        groups.append(RestoreGroup("其他", others))
    return groups


def create_safety(package: Path) -> Path | None:
    """保存一份固定的还原前安全快照，覆盖旧文件。"""
    if not package.is_file():
        return None
    safety = safety_path(package)
    tmp = safety.with_name(safety.name + ".tmp")
    try:
        shutil.copy2(package, tmp)
        os.replace(tmp, safety)
        return safety
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return None


def restore_original(package: Path) -> Path:
    """用 ``orig_bak`` 原子覆盖当前包，返回原始备份路径。"""
    original = original_path(package)
    if not original.is_file():
        raise FileNotFoundError(f"缺少原始备份：{original}")
    tmp = package.with_name(package.name + ".restore.tmp")
    try:
        shutil.copy2(original, tmp)
        os.replace(tmp, package)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    backupmeta.record_written(package)
    return original


def restore_originals(
    packages: list[Path],
    *,
    progress: Callable[[int, int, str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    on_snapshot: Callable[[Path], None] | None = None,
) -> list[Path]:
    """把多个包一起恢复为 ``orig_bak``；全部成功或全部回滚。

    先校验所有原始备份、保存所有安全快照、复制所有新包，最后统一事务提交；
    任意一步失败都不会留下“只恢复了一部分”的状态。
    """
    from . import transaction

    packages = [Path(package) for package in packages]
    if not packages:
        return []
    try:
        transaction.recover_pending(packages[0].parent)
    except transaction.TransactionError as exc:
        raise OSError(str(exc)) from exc
    missing = [package for package in packages
               if not original_path(package).is_file()]
    if missing:
        listed = "\n".join(f"  · {p.name}.orig_bak" for p in missing[:6])
        raise FileNotFoundError(f"缺少原始备份：\n{listed}")

    # 安全快照 + 新包临时文件各需要一份完整大小；空间不足时在写任何
    # 文件之前拒绝，避免恢复到一半。
    try:
        needed = sum(package.stat().st_size for package in packages) * 2
    except OSError as exc:
        raise OSError(f"无法读取资源包大小：{exc}") from exc
    free = transaction.free_space(packages[0].parent)
    if free and needed > free:
        raise OSError(
            "磁盘可用空间不足，已停止恢复。\n"
            f"预计需要：{needed / (1024 ** 3):.2f} GB\n"
            f"当前可用：{free / (1024 ** 3):.2f} GB")
    if should_cancel and should_cancel():
        raise OSError("已取消")

    safeties: list[Path] = []
    for package in packages:
        safety = create_safety(package)
        if safety is None:
            raise OSError(f"无法保存还原前安全快照：{package.name}")
        safeties.append(safety)
        if on_snapshot is not None:
            on_snapshot(safety)

    txn_items: list[tuple[Path, Path]] = []
    temps: list[Path] = []
    try:
        total = len(packages)
        for index, package in enumerate(packages, 1):
            if should_cancel and should_cancel():
                raise OSError("已取消")
            if progress:
                progress(index - 1, total, f"正在准备恢复：{package.name}")
            tmp = transaction.new_path(package)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            shutil.copy2(original_path(package), tmp)
            temps.append(tmp)
            txn_items.append((package, tmp))
            if progress:
                progress(index, total, package.name)
        txn = transaction.PackageTransaction(packages[0].parent, txn_items)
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
    return safeties


def rebase_original(package: Path) -> Path:
    """把当前包设为新的原始基线；旧 ``orig_bak`` 被原子替换。

    调用方必须先确认当前包已经是官方状态；如果当前仍是换装后的外观，
    这里会把它当成新的“最初状态”。
    """
    if not package.is_file():
        raise FileNotFoundError(f"资源包不存在：{package}")
    original = original_path(package)
    tmp = package.with_name(package.name + ".orig_bak.tmp")
    try:
        shutil.copy2(package, tmp)
        os.replace(tmp, original)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        safety_path(package).unlink(missing_ok=True)
    except OSError:
        pass
    backupmeta.record_rebase(package)
    return original


def cleanup_old_snapshots(res_dir: str | Path) -> tuple[int, int]:
    """删除旧版本留下的 ``*.bak_时间戳``，返回 (文件数, 字节数)。"""
    res_dir = Path(res_dir)
    count = 0
    total = 0
    try:
        paths = list(res_dir.glob("*.bak_*"))
    except OSError:
        return 0, 0
    for path in paths:
        try:
            size = path.stat().st_size
            path.unlink()
            count += 1
            total += size
        except OSError:
            continue
    return count, total


def _point(path: Path, kind: str) -> BackupPoint:
    try:
        stat = path.stat()
        size = stat.st_size
        mtime = datetime.fromtimestamp(stat.st_mtime)
    except OSError:
        size = 0
        mtime = datetime.now()
    moment = _snapshot_time(path, mtime) if kind == "snapshot" else mtime
    return BackupPoint(path=path, kind=kind, time=moment, size=size)


def _snapshot_time(path: Path, fallback: datetime) -> datetime:
    stamp = path.name.rsplit(SNAPSHOT_MARK, 1)[-1]
    for fmt in ("%Y%m%d_%H%M%S_%f", "%Y%m%d_%H%M%S"):
        try:
            return datetime.strptime(stamp, fmt)
        except ValueError:
            continue
    return fallback


def ensure_original(package: Path) -> Path | None:
    """首次修改前保存原始包；已存在则保持不变。"""
    orig = original_path(package)
    if orig.is_file() or not package.is_file():
        return None
    tmp = orig.with_name(orig.name + ".tmp")
    try:
        shutil.copy2(package, tmp)
        os.replace(tmp, orig)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    backupmeta.record_baseline(package)
    return orig


def create_snapshot(package: Path, stamp: str | None = None) -> Path | None:
    """把当前包复制为一份时间戳快照，返回快照路径。"""
    if not package.is_file():
        return None
    stamp = stamp or datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    bak = package.with_name(package.name + SNAPSHOT_MARK + stamp)
    shutil.copy2(package, bak)
    return bak


def prune_snapshots(package: Path, keep: int, *,
                    protect: Path | None = None) -> list[Path]:
    """只保留最近 ``keep`` 份快照，返回被删除的文件。"""
    keep = max(1, int(keep))
    paths = snapshot_paths(package)
    if protect is not None and protect in paths:
        others = [p for p in paths if p != protect]
        keep_set = set(others[-(keep - 1):]) | {protect} if keep > 1 else {protect}
    else:
        keep_set = set(paths[-keep:])
    removed: list[Path] = []
    for path in paths:
        if path in keep_set:
            continue
        try:
            path.unlink()
            removed.append(path)
        except OSError:
            continue
    return removed
