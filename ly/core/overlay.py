"""优先加载覆盖包（override package）。

客户端 ``bin64\\packages.ini`` 按书写顺序加载资源包。实测 32 位
``bin\\fxpackage.dll`` 的 ``PackFileSys::LoadConfig`` 在发现同名条目时，
会记录 ``file already exists`` 并跳过后面包里的同名文件，也就是
**先加载的包优先**。

因此本工具把所有换装需要修改的文件（``.xmod`` / ``.dds`` / ``.ini`` /
``.xml`` 等）写进一个很小的 ``res\\lypack_override.package``，并把它放到
``packages.ini`` 最前面。原始 ``obj_char_g.package`` / ``ini.package`` 等
完全不动：

- 写入量从 GB 级降到 MB 级；
- 恢复只需删除覆盖包里的条目，不会把 3GB 模型包重压一遍；
- 游戏更新后原始包仍是官方文件，覆盖包可以单独删除重建。

本模块只负责覆盖包与 ``packages.ini`` 的读写，不参与换装规划。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Callable

from . import backup as backup_util
from .pck import PckPackage, WriteEntry, write_package

MODE = "overlay"
PACKAGE_NAME = "lypack_override.package"
SECTION_NAME = "lypack_override"
SECTION_FILE = "res\\lypack_override.package"
BACKUP_SUFFIX = ".lypack_bak"

_SECTION_RE = re.compile(rb"^[ \t]*\[" + SECTION_NAME.encode("ascii") + rb"\][ \t]*\r?\n?",
                         re.IGNORECASE | re.MULTILINE)
_HEADER_RE = re.compile(rb"^[ \t]*\[[^\]]+\]", re.MULTILINE)
_COMMENT = b"; LYPackTool override package. Do not remove."


class OverlayError(Exception):
    """覆盖包读写错误，可直接展示给用户。"""


def norm(name: str) -> str:
    return (name or "").replace("/", "\\").lower()


def overlay_path(res_dir: str | Path) -> Path:
    return Path(res_dir) / PACKAGE_NAME


def is_active(res_dir: str | Path) -> bool:
    return overlay_path(res_dir).is_file()


def size_of(res_dir: str | Path) -> int:
    try:
        return overlay_path(res_dir).stat().st_size
    except OSError:
        return 0


# --------------------------------------------------------------------------- #
# packages.ini
# --------------------------------------------------------------------------- #
def _ini_paths(res_dir: Path) -> list[Path]:
    """返回需要同步的 packages.ini（64 位优先，32 位存在时也一起改）。"""
    game = res_dir.parent
    paths = [game / "bin64" / "packages.ini", game / "bin" / "packages.ini"]
    return [path for path in paths if path.is_file()]


def _backup_path(ini: Path) -> Path:
    return ini.with_name(ini.name + BACKUP_SUFFIX)


def _read_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise OverlayError(f"无法读取 {path}：{exc}") from exc


def _write_atomic(path: Path, data: bytes) -> None:
    """先写同目录临时文件再原子替换，失败不会留下半个 ini。"""
    tmp = path.with_name(path.name + ".lypack_tmp")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError as exc:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise OverlayError(f"无法写入 {path}：{exc}") from exc


def _line_ending(data: bytes) -> bytes:
    return b"\r\n" if b"\r\n" in data else b"\n"


def _section_block(nl: bytes) -> bytes:
    # packages.ini 可能是 ANSI/UTF-8，注释只用 ASCII，避免破坏原文件编码。
    return (_COMMENT + nl
            + b"[" + SECTION_NAME.encode("ascii") + b"]" + nl
            + b"File=" + SECTION_FILE.encode("ascii") + nl)


def _strip_section(data: bytes) -> bytes:
    """删除本工具的节（含前面的说明注释，直到下一个节头之前）。"""
    match = _SECTION_RE.search(data)
    if match is None:
        return data
    start = match.start()
    # 注释是本工具块的一部分；只删节会留下越来越长的孤儿注释。
    prefix = data[:start].splitlines(keepends=True)
    if prefix and prefix[-1].strip() == _COMMENT:
        start -= len(prefix[-1])
    following = _HEADER_RE.search(data, match.end())
    end = following.start() if following is not None else len(data)
    return data[:start] + data[end:]


def _ensure_section(data: bytes) -> bytes:
    """把覆盖包节放到文件最前面（保留 BOM 与原有换行风格）。"""
    cleaned = _strip_section(data)
    bom = b""
    if cleaned.startswith(b"\xef\xbb\xbf"):
        bom = b"\xef\xbb\xbf"
        cleaned = cleaned[3:]
    block = _section_block(_line_ending(cleaned))
    return bom + block + cleaned


def ensure_active(res_dir: str | Path) -> list[str]:
    """确保覆盖包位于 packages.ini 最前面，返回实际修改的文件。"""
    res_dir = Path(res_dir)
    changed: list[str] = []
    for ini in _ini_paths(res_dir):
        data = _read_bytes(ini)
        desired = _ensure_section(data)
        if desired == data:
            continue
        backup = _backup_path(ini)
        if not backup.is_file():
            _write_atomic(backup, _strip_section(data))
        _write_atomic(ini, desired)
        changed.append(str(ini))
    return changed


def disable(res_dir: str | Path) -> list[str]:
    """从 packages.ini 移除覆盖包节，并删除对应备份。"""
    res_dir = Path(res_dir)
    changed: list[str] = []
    for ini in _ini_paths(res_dir):
        data = _read_bytes(ini)
        cleaned = _strip_section(data)
        if cleaned != data:
            _write_atomic(ini, cleaned)
            changed.append(str(ini))
        try:
            _backup_path(ini).unlink(missing_ok=True)
        except OSError:
            pass
    return changed


def reconcile(res_dir: str | Path) -> list[str]:
    """启动时自愈：有覆盖包就确保已启用，没有就移除残留的 ini 节。

    覆盖包写入与 packages.ini 更新不是同一个原子操作；如果上次在两步之间
    崩溃，这里会把状态修正回来，避免“文件已写入但游戏不加载”或“ini 还
    指向已删除的包”。
    """
    res_dir = Path(res_dir)
    if overlay_path(res_dir).is_file():
        return ensure_active(res_dir)
    return disable(res_dir)


def package_order(res_dir: str | Path) -> list[Path]:
    """按 packages.ini 顺序返回资源包；覆盖包永远排在最前面。

    未在 packages.ini 里列出的包按文件名排在后面，保证旧测试 / 手工目录
    仍能被索引到。这里只读文件，不打开资源包。
    """
    res_dir = Path(res_dir)
    game = res_dir.parent
    ordered: list[Path] = []
    seen: set[str] = set()

    def add(path: Path) -> None:
        key = os.path.normcase(os.path.abspath(str(path)))
        if key in seen or not path.is_file():
            return
        seen.add(key)
        ordered.append(path)

    add(overlay_path(res_dir))
    ini = next((path for path in (game / "bin64" / "packages.ini",
                                  game / "bin" / "packages.ini")
                if path.is_file()), None)
    if ini is not None:
        current_section = ""
        try:
            lines = ini.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        for line in lines:
            text = line.strip()
            if not text or text.startswith(";") or text.startswith("#"):
                continue
            if text.startswith("[") and text.endswith("]"):
                current_section = text[1:-1].strip()
                continue
            if "=" not in text:
                continue
            key, value = text.split("=", 1)
            key = key.strip().lower()
            value = value.strip().strip('"')
            if key not in ("file", "path") or not value:
                continue
            value = value.replace("/", "\\")
            if value.lower().startswith("res\\"):
                candidate = res_dir / value[4:]
            else:
                candidate = game / value
            add(candidate)
            if current_section:
                add(res_dir / f"{current_section}.package")
    try:
        for path in sorted(res_dir.glob("*.package"), key=lambda p: p.name.lower()):
            add(path)
    except OSError:
        pass
    return ordered


# --------------------------------------------------------------------------- #
# 覆盖包读写
# --------------------------------------------------------------------------- #
def read_entries(res_dir: str | Path) -> dict[str, tuple[str, bytes]]:
    """读取覆盖包，返回 ``规范化路径 -> (包内原始名称, 内容)``。"""
    path = overlay_path(res_dir)
    if not path.is_file():
        return {}
    try:
        with PckPackage.open(path) as pkg:
            return {norm(entry.name): (entry.name, pkg.read_entry(entry))
                    for entry in pkg.entries}
    except Exception as exc:  # noqa: BLE001 - 损坏时给出可操作提示
        raise OverlayError(
            f"覆盖包损坏，无法读取：{path.name}：{exc}\n"
            "请先删除该文件或从备份恢复后再操作。") from exc


def _write_entries_file(path: Path,
                        entries: dict[str, tuple[str, bytes]],
                        *,
                        progress: Callable[[int, int, str], None] | None = None,
                        should_cancel: Callable[[], bool] | None = None) -> None:
    rows = sorted(entries.items(), key=lambda item: item[0])
    write_rows = [WriteEntry(name, data) for _key, (name, data) in rows]
    write_package(path, write_rows, level=6, progress=progress,
                  stage=getattr(progress, "stage", None),
                  should_cancel=should_cancel)


def _verify(path: Path, expected: dict[str, tuple[str, bytes]]) -> None:
    try:
        with PckPackage.open(path) as pkg:
            actual = {norm(entry.name): pkg.read_entry(entry) for entry in pkg.entries}
    except Exception as exc:  # noqa: BLE001
        raise OverlayError(f"覆盖包校验失败：{exc}") from exc
    if set(actual) != set(expected):
        raise OverlayError("覆盖包条目数量校验失败，已停止写入。")
    for key, (_name, data) in expected.items():
        if actual.get(key) != data:
            raise OverlayError(f"覆盖包内容校验失败：{key}")


def write_entries(res_dir: str | Path,
                  entries: dict[str, tuple[str, bytes]],
                  *,
                  progress: Callable[[int, int, str], None] | None = None,
                  should_cancel: Callable[[], bool] | None = None) -> int:
    """原子写入覆盖包并校验，然后确保 packages.ini 已启用它。

    先写到临时文件、校验通过后再替换正式文件；``ensure_active`` 失败时
    回滚到上一份覆盖包，不会留下“包已写入但游戏不加载”的半成品。
    """
    res_dir = Path(res_dir)
    path = overlay_path(res_dir)
    cleaned: dict[str, tuple[str, bytes]] = {}
    for key, (name, data) in entries.items():
        key = norm(key)
        if not key or not name:
            continue
        previous = cleaned.get(key)
        if previous is not None and previous[1] != data:
            raise OverlayError(f"同一路径出现不同内容：{name}")
        cleaned[key] = (name, bytes(data))
    if not cleaned:
        raise OverlayError("没有要写入覆盖层的内容。")

    stage = path.with_name(path.name + ".lypack_new")
    for leftover in (stage, stage.with_name(stage.name + ".tmp")):
        try:
            leftover.unlink(missing_ok=True)
        except OSError:
            pass
    previous = path.read_bytes() if path.is_file() else None
    try:
        _write_entries_file(stage, cleaned, progress=progress,
                            should_cancel=should_cancel)
        _verify(stage, cleaned)
        if path.is_file():
            try:
                backup_util.create_safety(path)
            except OSError:
                pass
        os.replace(stage, path)
    except Exception:
        try:
            stage.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    try:
        ensure_active(res_dir)
    except Exception:
        # 回滚覆盖包，避免游戏读到未启用的新内容。
        try:
            if previous is None:
                path.unlink(missing_ok=True)
            else:
                _write_atomic(path, previous)
        except (OSError, OverlayError):
            pass
        raise
    return path.stat().st_size


def remove_all(res_dir: str | Path) -> list[str]:
    """删除覆盖包并清理 packages.ini；删除前保存一份安全快照。"""
    res_dir = Path(res_dir)
    path = overlay_path(res_dir)
    safety: Path | None = None
    if path.is_file():
        try:
            safety = backup_util.create_safety(path)
        except OSError:
            safety = None
        try:
            path.unlink()
        except OSError as exc:
            raise OverlayError(f"无法删除覆盖包 {path.name}：{exc}") from exc
    try:
        changed = disable(res_dir)
    except Exception:
        # ini 清理失败时把覆盖包放回去，保持“包和 ini 都存在”的一致状态。
        if safety is not None and safety.is_file():
            try:
                _write_atomic(path, safety.read_bytes())
            except OverlayError:
                pass
        raise
    for tmp in (path.with_name(path.name + ".lypack_new"),
                path.with_name(path.name + ".lypack_new.tmp")):
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return changed


def describe(res_dir: str | Path) -> str:
    entries = read_entries(res_dir)
    return f"{len(entries)} 个文件 / {size_of(res_dir) / 1024:.0f} KB"
