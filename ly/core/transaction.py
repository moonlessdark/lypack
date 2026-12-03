"""多资源包写入事务。

换装/恢复可能同时修改多个包（模型包、``share.package``、``ini.package``）。
如果写到一半失败，不能让“前一个包已改、后一个包没改”。

这里的做法：

1. 调用方先把所有新包写到 ``<包名>.lypack_new``；
2. ``commit()`` 先把当前包改名为 ``<包名>.lypack_old``，再把新包改名到位；
3. 所有包都换完后写日志 ``phase=committed``，再删除旧包；
4. 任意一步失败立即回滚；进程崩溃则由下次启动的
   :func:`recover_pending` 根据日志把未完成事务整体回滚。

旧包用“改名”而不是复制，3GB 的模型包不会多出一份完整拷贝。
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

JOURNAL_NAME = ".lypack_txn.json"
OLD_SUFFIX = ".lypack_old"
NEW_SUFFIX = ".lypack_new"
JOURNAL_SCHEMA = 1


class TransactionError(Exception):
    """事务无法继续，可直接展示给用户。"""


@dataclass
class TransactionItem:
    package: Path
    new_file: Path
    old_file: Path = field(init=False)
    status: str = "pending"

    def __post_init__(self) -> None:
        self.package = Path(self.package)
        self.new_file = Path(self.new_file)
        self.old_file = self.package.with_name(
            self.package.name + OLD_SUFFIX)


def journal_path(root: str | Path) -> Path:
    return Path(root) / JOURNAL_NAME


def new_path(package: str | Path) -> Path:
    package = Path(package)
    return package.with_name(package.name + NEW_SUFFIX)


def _norm(path: str | Path) -> str:
    try:
        return os.path.normcase(os.path.abspath(str(path)))
    except OSError:
        return os.path.normcase(str(path))


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


class PackageTransaction:
    """一组资源包的原子替换。"""

    def __init__(self, root: str | Path,
                 items: list[tuple[Path, Path]]) -> None:
        self.root = Path(root)
        self.items = [TransactionItem(package, new_file)
                      for package, new_file in items]

    @property
    def journal(self) -> Path:
        return journal_path(self.root)

    def _payload(self, phase: str) -> dict:
        return {
            "schema": JOURNAL_SCHEMA,
            "phase": phase,
            "created": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "root": str(self.root),
            "items": [
                {
                    "package": str(item.package),
                    "new": str(item.new_file),
                    "old": str(item.old_file),
                    "status": item.status,
                }
                for item in self.items
            ],
        }

    def _write_journal(self, phase: str) -> None:
        _write_json(self.journal, self._payload(phase))

    def _check_paths(self) -> None:
        root = _norm(self.root)
        for item in self.items:
            if _norm(item.package.parent) != root:
                raise TransactionError(
                    f"事务目标不在 res 目录下：{item.package}")
            if not item.new_file.is_file():
                raise TransactionError(
                    f"新资源包尚未生成：{item.new_file.name}")

    def commit(self,
               progress: Callable[[int, int, str], None] | None = None,
               should_cancel: Callable[[], bool] | None = None) -> None:
        """提交全部新包；失败时自动回滚。"""
        self._check_paths()
        if self.journal.is_file():
            raise TransactionError(
                f"检测到未完成的事务日志：{self.journal}\n"
                "请先重新打开工具或调用恢复流程。")
        self._write_journal("replacing")
        total = len(self.items)
        try:
            for index, item in enumerate(self.items, 1):
                if should_cancel and should_cancel():
                    raise TransactionError("已取消")
                if progress:
                    progress(index - 1, total, f"正在提交：{item.package.name}")
                if item.old_file.exists():
                    item.old_file.unlink()
                if item.package.exists():
                    os.replace(item.package, item.old_file)
                os.replace(item.new_file, item.package)
                item.status = "replaced"
                self._write_journal("replacing")
                if progress:
                    progress(index, total, item.package.name)
            self._write_journal("committed")
        except Exception:
            self.rollback()
            raise
        self._cleanup()

    def rollback(self) -> None:
        """把已提交的包还原为事务前状态。"""
        for item in reversed(self.items):
            try:
                if item.old_file.is_file():
                    if item.package.exists():
                        item.package.unlink()
                    os.replace(item.old_file, item.package)
                if item.new_file.exists():
                    item.new_file.unlink()
            except OSError:
                # 单个回滚失败时保留日志，交给下次启动的 recover_pending；
                # 不能在这里删日志，否则会留下无法判断状态的文件。
                raise
        self._remove_journal()

    def _cleanup(self) -> None:
        for item in self.items:
            try:
                item.old_file.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                item.new_file.unlink(missing_ok=True)
            except OSError:
                pass
        self._remove_journal()

    def _remove_journal(self) -> None:
        try:
            self.journal.unlink(missing_ok=True)
        except OSError:
            pass


def _safe_item(raw: dict, root: Path) -> tuple[Path, Path, Path] | None:
    try:
        package = Path(str(raw.get("package", "")))
        new_file = Path(str(raw.get("new", "")))
        old_file = Path(str(raw.get("old", "")))
    except (TypeError, ValueError):
        return None
    root_key = _norm(root)
    if (_norm(package.parent) != root_key
            or _norm(new_file.parent) != root_key
            or _norm(old_file.parent) != root_key):
        return None
    return package, new_file, old_file


def recover_pending(root: str | Path) -> list[str]:
    """处理上次崩溃留下的日志；返回给用户看的恢复说明。"""
    root = Path(root)
    journal = journal_path(root)
    if not journal.is_file():
        return []
    try:
        data = json.loads(journal.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TransactionError(
            f"事务日志损坏，无法自动恢复：{journal}\n{exc}") from exc
    if not isinstance(data, dict):
        raise TransactionError(f"事务日志格式不正确：{journal}")
    phase = str(data.get("phase", ""))
    items = []
    for raw in data.get("items") or []:
        if isinstance(raw, dict):
            parsed = _safe_item(raw, root)
            if parsed is not None:
                items.append(parsed)
    messages: list[str] = []
    if phase == "committed":
        # 新包已经全部提交；崩溃只发生在清理旧包阶段。
        for package, new_file, old_file in items:
            if not package.is_file() and old_file.is_file():
                # 理论上不应发生；宁可把旧包改名回来，也不留下空包。
                try:
                    os.replace(old_file, package)
                    messages.append(f"已找回：{package.name}")
                except OSError:
                    pass
                continue
            for path in (old_file, new_file):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
        messages.append("上次写入已完成，已清理临时文件。")
    else:
        # 未完成：把旧包改名回来。逆序处理，尽量恢复到事务前状态。
        for package, new_file, old_file in reversed(items):
            try:
                if old_file.is_file():
                    if package.exists():
                        package.unlink()
                    os.replace(old_file, package)
                    messages.append(f"已回滚：{package.name}")
                if new_file.exists():
                    new_file.unlink()
            except OSError as exc:
                raise TransactionError(
                    f"回滚 {package.name} 失败：{exc}\n"
                    f"事务日志保留在 {journal}，请关闭游戏后重试。") from exc
        if not messages:
            messages.append("已清理未完成事务的临时文件。")
    try:
        journal.unlink(missing_ok=True)
    except OSError as exc:
        raise TransactionError(f"无法删除事务日志：{journal}\n{exc}") from exc
    return messages


def cleanup_orphan_temps(root: str | Path) -> int:
    """没有事务日志时，清理残留的 ``.lypack_new`` 临时包。

    ``.lypack_old`` 绝不自动删除：它可能是崩溃后唯一可回滚的旧包，
    只有存在事务日志时才由 :func:`recover_pending` 处理。
    """
    root = Path(root)
    if journal_path(root).is_file():
        return 0
    count = 0
    try:
        paths = list(root.glob("*" + NEW_SUFFIX))
        olds = list(root.glob("*" + OLD_SUFFIX))
    except OSError:
        return 0
    for path in paths:
        try:
            path.unlink()
            count += 1
        except OSError:
            continue
    # 没有日志时，只有“目标包仍然存在”的 old 才能安全删除；
    # 目标包缺失说明它可能是崩溃后唯一可回滚的副本，保留给用户处理。
    for old in olds:
        package = old.with_name(old.name[:-len(OLD_SUFFIX)])
        if not package.is_file():
            continue
        try:
            old.unlink()
            count += 1
        except OSError:
            continue
    return count


def free_space(root: str | Path) -> int:
    try:
        return shutil.disk_usage(str(root)).free
    except OSError:
        return 0
