"""资源包路径索引与模型路径解析。

真实客户端把角色模型拆到 ``obj_char.package`` / ``obj_char_b.package`` /
``obj_char_g.package`` / ``obj_weapon.package`` 等多个包里，而
``itemartstatic.ini`` 里的模型字段有时是完整相对路径（``obj\\char\\b_x\\b_x``），
有时只有一段文件名（``blade_0001``）。本模块负责：

1. 一次性扫描 ``res`` 下所有 ``.package``，建立“包内完整路径 -> 包文件/条目号”索引；
2. 按完整路径或文件名（stem）解析成真实的 ``.xmod`` 条目路径；
3. 统一文本解码（真实客户端同时存在 GBK/GB18030 与 UTF-8 BOM 的文本表）。

索引按目录缓存，包文件大小 / 修改时间变化时自动重建。
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from .pck import PckPackage

_MODEL_EXTENSIONS = (".xmod",)

_INDEX_LOCK = threading.RLock()
_INDEX_CACHE: dict[str, "PackageIndex"] = {}


def norm_rel(rel: str) -> str:
    """统一成 ``res\\...`` 风格的小写键，用于跨包比较。"""
    return (rel or "").replace("/", "\\").lower()


def stem_of(rel: str) -> str:
    tail = (rel or "").replace("/", "\\").rsplit("\\", 1)[-1]
    dot = tail.rfind(".")
    return (tail[:dot] if dot > 0 else tail).lower()


def dir_of(rel: str) -> str:
    path = (rel or "").replace("/", "\\")
    pos = path.rfind("\\")
    return path[:pos] if pos >= 0 else ""


def ext_of(rel: str) -> str:
    tail = (rel or "").replace("/", "\\").rsplit("\\", 1)[-1]
    dot = tail.rfind(".")
    return tail[dot:].lower() if dot > 0 else ""


def decode_text(raw: bytes) -> str:
    """按 BOM / 实际编码解码文本表。

    真实客户端：``equipment.ini`` / ``card.ini`` 是 GBK（含 GB18030 扩展字节），
    ``stringname.idres`` / ``desc2.idres`` 是 UTF-8（带 BOM）。
    先试 UTF-8 不会误伤 GBK 中文（GBK 多字节序列通常不是合法 UTF-8），
    失败后再统一用 GB18030 兜底。
    """
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", "replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("gb18030", "replace")


def _dir_signature(res_dir: Path):
    rows = []
    try:
        for path in res_dir.glob("*.package"):
            stat = path.stat()
            rows.append((path.name, stat.st_size, stat.st_mtime_ns))
    except OSError:
        return ()
    return tuple(sorted(rows))


class PackageIndex:
    """``res`` 目录内所有资源包的一次性路径索引。"""

    def __init__(self, res_dir: Path) -> None:
        self.res_dir = res_dir
        self.names: dict[str, tuple[str, int]] = {}
        self.stems: dict[str, list[str]] = {}
        self.signature = None
        self.loaded = False
        self._last_check = 0.0

    def ensure(self) -> None:
        # 目录签名要 stat 全部包；解析 2 万件装备时不能每次查找都扫一遍磁盘。
        # 1 秒内复用上一次结果，写包后由调用方 clear_asset_index 或等待超时。
        now = time.monotonic()
        if self.loaded and now - self._last_check < 1.0:
            return
        self._last_check = now
        signature = _dir_signature(self.res_dir)
        if self.loaded and signature == self.signature:
            return
        names: dict[str, tuple[str, int]] = {}
        stems: dict[str, list[str]] = {}
        for pkg_path in self.res_dir.glob("*.package"):
            try:
                with PckPackage.open(pkg_path) as pkg:
                    for entry in pkg.entries:
                        rel = norm_rel(entry.name)
                        # 同名条目以目录顺序中第一个包为准
                        names.setdefault(rel, (str(pkg_path), entry.index))
                        if rel.endswith(_MODEL_EXTENSIONS):
                            stems.setdefault(stem_of(rel), []).append(entry.name)
            except Exception:
                # 单个包损坏不应拖垮整个预览 / 换装流程
                continue
        self.names = names
        self.stems = stems
        self.signature = signature
        self.loaded = True

    def find_exact(self, rel: str) -> tuple[str, int] | None:
        self.ensure()
        return self.names.get(norm_rel(rel))

    def model_hits(self, stem: str) -> list[str]:
        self.ensure()
        return list(self.stems.get((stem or "").lower(), []))


def index_for(res_dir: str | Path) -> PackageIndex:
    key = os.path.normcase(os.path.abspath(str(res_dir)))
    with _INDEX_LOCK:
        index = _INDEX_CACHE.get(key)
        if index is None:
            index = PackageIndex(Path(res_dir))
            _INDEX_CACHE[key] = index
            # 只保留最近几个客户端目录，避免缓存无限增长
            while len(_INDEX_CACHE) > 3:
                _INDEX_CACHE.pop(next(iter(_INDEX_CACHE)))
        return index


def clear_asset_index(res_dir: str | Path | None = None) -> None:
    """清空资源查找索引；``res_dir`` 为空时清空全部。"""
    with _INDEX_LOCK:
        if res_dir is None:
            _INDEX_CACHE.clear()
            return
        key = os.path.normcase(os.path.abspath(str(res_dir)))
        _INDEX_CACHE.pop(key, None)


def find_asset_exact(res_dir: Path, rel: str) -> tuple[str, int] | None:
    """只在包索引里做精确匹配，不做文件名兜底。"""
    try:
        with _INDEX_LOCK:
            return index_for(res_dir).find_exact(rel)
    except OSError:
        return None


def _direct_path(res_dir: Path, rel: str) -> Path:
    # 包内路径统一带 ``res\`` 前缀，但磁盘上的 res 目录本身就是根，不能再拼一层。
    path = (rel or "").replace("/", "\\")
    if path.lower().startswith("res\\"):
        path = path[4:]
    return Path(res_dir) / path


def asset_exists(res_dir: Path, rel: str) -> bool:
    if not rel:
        return False
    direct = _direct_path(res_dir, rel)
    if direct.is_file():
        return True
    return find_asset_exact(res_dir, rel) is not None


def read_asset(res_dir: Path, rel: str) -> bytes | None:
    if not rel:
        return None
    res_dir = Path(res_dir)
    direct = _direct_path(res_dir, rel)
    if direct.is_file():
        try:
            return direct.read_bytes()
        except OSError:
            pass
    hit = find_asset_exact(res_dir, rel)
    if hit is None:
        return None
    pkg_path, entry_index = hit
    try:
        with PckPackage.open(pkg_path) as pkg:
            if 0 <= entry_index < len(pkg.entries):
                return pkg.read_entry(pkg.entries[entry_index])
    except Exception:
        return None
    return None


def _normalize_asset_path(value: str) -> str:
    path = (value or "").strip().strip('"').replace("/", "\\")
    if path.lower().startswith("res\\"):
        path = path[4:]
    return path


def resolve_asset_path(res_dir: Path, value: str) -> str:
    """解析图标 / 贴图这类“有完整相对路径”的字段，找不到返回空串。"""
    raw = _normalize_asset_path(value)
    if not raw:
        return ""
    rel = "res\\" + raw
    if asset_exists(Path(res_dir), rel):
        return rel
    return ""


def _hit_rank(path: str, kind: str) -> tuple[int, int, str]:
    """同名模型有多个候选时的稳定排序：目录名与 stem 相同优先，短路径优先。"""
    rel = path.replace("/", "\\")
    parent = rel.rsplit("\\", 2)[-2].lower() if rel.count("\\") >= 2 else ""
    stem = stem_of(rel)
    preferred = 0
    lower_kind = (kind or "").lower()
    if "weapon" in lower_kind and "\\obj\\weapon\\" in rel.lower():
        preferred = 0
    elif ("mount" in lower_kind or "ride" in lower_kind) and rel.lower().startswith("res\\npc\\"):
        preferred = 0
    elif parent == stem:
        preferred = 0
    else:
        preferred = 1
    return (preferred, len(rel), rel.lower())


def resolve_model_path(res_dir: Path, value: str, kind: str = "") -> str:
    """把 ini 里的模型字段解析成真实包内 ``.xmod`` 路径。

    支持三种真实数据形态：
    - 完整路径：``obj\\char\\b_x\\b_x`` / ``obj\\char\\b_x\\b_x.xmod``；
    - 带 ``res\\`` 前缀的完整路径（演示数据）；
    - 只有 stem：``blade_0001``，按索引查同名 ``.xmod``。

    找不到返回空串，由调用方决定跳过并记录，不做猜测性拼路径。
    """
    raw = _normalize_asset_path(value)
    if not raw or raw.lower() in ("none", "null", "0"):
        return ""

    if "\\" in raw:
        rel = "res\\" + raw
        candidates = [rel]
        if not raw.lower().endswith(_MODEL_EXTENSIONS):
            candidates.append(rel + ".xmod")
        for candidate in candidates:
            if asset_exists(Path(res_dir), candidate):
                return candidate.replace("/", "\\")

    stem = stem_of(raw)
    hits = [h for h in index_for(res_dir).model_hits(stem) if h]
    if not hits:
        return ""
    unique = sorted(set(hits), key=lambda p: _hit_rank(p, kind))
    return unique[0].replace("/", "\\")
