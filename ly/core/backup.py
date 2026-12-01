"""obj_char.package 备份管理。

备份策略（两级）：

1. **原始备份**：``obj_char.package.orig_bak``
   只在第一次修改前创建一次，之后永不覆盖，用于彻底还原到最初状态。
2. **滚动快照**：``obj_char.package.bak_YYYYMMDD_HHMMSS_ffffff``
   每次修改 / 还原前创建，只保留最近 N 份（默认 5 份），更早的自动清理。

所有备份都是完整文件快照，不是增量；恢复时直接复制覆盖，不会消耗备份点。
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

ORIGINAL_SUFFIX = ".orig_bak"
SNAPSHOT_MARK = ".bak_"
DEFAULT_KEEP = 5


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


def original_path(package: Path) -> Path:
    return package.with_name(package.name + ORIGINAL_SUFFIX)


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
    shutil.copy2(package, orig)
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
