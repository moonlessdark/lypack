"""原始备份元数据：记录每个资源包的基线版本与最近一次工具写入。

文件位置：``%APPDATA%\\LYPackTool\\backup_meta.json``。
它不放进缓存目录，清理缓存不会删除；删除后会失去“游戏更新检测”和
“原始备份是否还对应当前客户端”的判断能力。

用“文件大小 + 首尾 1MB 哈希”做指纹，3GB 的包每次只读约 2MB，成本很低。
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import datetime
from pathlib import Path

from ..version import APP_VERSION
from .config import appdata_dir

META_FILENAME = "backup_meta.json"
SCHEMA = 1
_LOCK = threading.RLock()


def meta_dir() -> Path:
    """元数据目录；测试可用 ``LYPACK_META_DIR`` 覆盖。"""
    override = os.environ.get("LYPACK_META_DIR")
    path = Path(override) if override else appdata_dir()
    path.mkdir(parents=True, exist_ok=True)
    return path


def meta_path() -> Path:
    return meta_dir() / META_FILENAME


def _norm_res(res_dir: str | Path) -> str:
    try:
        resolved = Path(res_dir).resolve()
    except OSError:
        resolved = Path(res_dir)
    return os.path.normcase(str(resolved))


def _read() -> dict:
    try:
        raw = json.loads(meta_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"schema": SCHEMA, "res": {}}
    if not isinstance(raw, dict):
        return {"schema": SCHEMA, "res": {}}
    raw.setdefault("schema", SCHEMA)
    if not isinstance(raw.get("res"), dict):
        raw["res"] = {}
    return raw


def _write(data: dict) -> None:
    path = meta_path()
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _entry_key(package: Path) -> str:
    return package.name.lower()


def _entry(data: dict, package: Path) -> dict | None:
    rows = data.get("res", {}).get(_norm_res(package.parent), {})
    entry = rows.get(_entry_key(package))
    return entry if isinstance(entry, dict) else None


def fingerprint(path: Path) -> dict | None:
    """返回 ``{"size": ..., "hash": ...}``；读不到文件返回 None。"""
    try:
        stat = path.stat()
        digest = hashlib.blake2b(digest_size=16)
        with path.open("rb") as fh:
            head = fh.read(1024 * 1024)
            digest.update(head)
            if stat.st_size > len(head):
                fh.seek(max(len(head), stat.st_size - 1024 * 1024))
                digest.update(fh.read(1024 * 1024))
        digest.update(str(stat.st_size).encode("ascii"))
        return {"size": stat.st_size, "hash": digest.hexdigest()}
    except OSError:
        return None


def state(package: Path) -> str:
    """返回 ``none / unknown / ok / stale``。"""
    from .backup import original_path

    if not original_path(package).is_file():
        return "none"
    with _LOCK:
        entry = _entry(_read(), package)
    if not entry or not entry.get("baseline"):
        return "unknown"
    current = fingerprint(package)
    if current is None:
        return "unknown"
    return "ok" if current == entry.get("last_written") else "stale"


def state_label(package: Path) -> str:
    return {
        "none": "无原始备份",
        "unknown": "版本未知",
        "ok": "有效",
        "stale": "已过期",
    }.get(state(package), "未知")


def record_baseline(package: Path) -> None:
    """第一次创建原始备份时调用：当前包就是新基线。"""
    current = fingerprint(package)
    if current is None:
        return
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _LOCK:
        data = _read()
        rows = data["res"].setdefault(_norm_res(package.parent), {})
        rows[_entry_key(package)] = {
            "baseline": current,
            "last_written": current,
            "created_at": now,
            "updated_at": now,
            "app_version": APP_VERSION,
        }
        _write(data)


def record_written(package: Path) -> None:
    """工具完成一次写包后调用，更新“最后已知状态”。"""
    current = fingerprint(package)
    if current is None:
        return
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _LOCK:
        data = _read()
        rows = data["res"].setdefault(_norm_res(package.parent), {})
        entry = rows.get(_entry_key(package))
        if not isinstance(entry, dict):
            entry = {
                "baseline": None,
                "created_at": now,
                "app_version": APP_VERSION,
                "legacy": True,
            }
        entry["last_written"] = current
        entry["updated_at"] = now
        rows[_entry_key(package)] = entry
        _write(data)


def record_rebase(package: Path) -> None:
    """重建基线后调用：当前包成为新的“最初状态”。"""
    current = fingerprint(package)
    if current is None:
        return
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _LOCK:
        data = _read()
        rows = data["res"].setdefault(_norm_res(package.parent), {})
        rows[_entry_key(package)] = {
            "baseline": current,
            "last_written": current,
            "created_at": now,
            "updated_at": now,
            "rebased_at": now,
            "app_version": APP_VERSION,
        }
        _write(data)


def forget(package: Path) -> None:
    with _LOCK:
        data = _read()
        rows = data["res"].get(_norm_res(package.parent), {})
        if rows.pop(_entry_key(package), None) is not None:
            _write(data)


def stale_packages(packages) -> list[Path]:
    return [Path(p) for p in packages if state(Path(p)) == "stale"]
