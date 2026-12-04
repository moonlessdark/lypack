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
import re
import threading
import time
from pathlib import Path

from .cache import (
    INDEX_CACHE_SCHEMA,
    cache_dir,
    cache_key,
    read_object,
    write_object,
)
from . import overlay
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


def encode_text_like(raw: bytes, text: str) -> bytes:
    """按原文件的编码写回文本，避免把 GBK ini 写成 UTF-8。

    ``decode_text`` 只负责读；特效/动作表多为 GBK，直接 ``text.encode('utf-8')``
    会让客户端读不出中文注释，甚至破坏后续解析。
    """
    if raw.startswith(b"\xef\xbb\xbf"):
        return b"\xef\xbb\xbf" + text.encode("utf-8", "replace")
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        return text.encode("gb18030", "replace")
    return text.encode("utf-8", "replace")


def _dir_signature(res_dir: Path):
    rows = []
    try:
        for path in res_dir.glob("*.package"):
            stat = path.stat()
            rows.append((path.name, stat.st_size, stat.st_mtime_ns))
        # packages.ini 决定同名条目的优先级；顺序变化后必须重建索引。
        for ini in (res_dir.parent / "bin64" / "packages.ini",
                    res_dir.parent / "bin" / "packages.ini"):
            if ini.is_file():
                stat = ini.stat()
                rows.append((f"<{ini.parent.name}>/{ini.name}",
                             stat.st_size, stat.st_mtime_ns))
    except OSError:
        return ()
    return tuple(sorted(rows))


def _package_paths(res_dir: Path) -> list[Path]:
    """按 packages.ini 的加载顺序返回资源包（先加载的包优先）。"""
    try:
        ordered = overlay.package_order(res_dir)
    except OSError:
        ordered = []
    if ordered:
        return ordered
    try:
        return sorted(res_dir.glob("*.package"), key=lambda p: p.name.lower())
    except OSError:
        return []


def _package_stat(pkg_path: Path) -> tuple[int, int] | None:
    try:
        stat = pkg_path.stat()
    except OSError:
        return None
    return stat.st_size, stat.st_mtime_ns


def _package_cache_key(pkg_path: Path) -> str:
    full = os.path.normcase(os.path.abspath(str(pkg_path)))
    return cache_key("index:" + full)


def _load_package_rows(pkg_path: Path) -> list[tuple] | None:
    stat = _package_stat(pkg_path)
    if stat is None:
        return None
    payload = read_object("index", _package_cache_key(pkg_path),
                          INDEX_CACHE_SCHEMA)
    if not isinstance(payload, dict):
        return None
    cached_path = payload.get("path") or ""
    try:
        same_path = (os.path.normcase(os.path.abspath(cached_path))
                     == os.path.normcase(os.path.abspath(str(pkg_path))))
    except (OSError, ValueError):
        same_path = False
    if (not same_path
            or payload.get("size") != stat[0]
            or payload.get("mtime_ns") != stat[1]):
        return None
    rows = payload.get("rows")
    return rows if isinstance(rows, list) else None


def _save_package_rows(pkg_path: Path,
                       stat: tuple[int, int],
                       rows: list[tuple]) -> None:
    write_object("index", _package_cache_key(pkg_path), INDEX_CACHE_SCHEMA, {
        "path": str(pkg_path),
        "size": stat[0],
        "mtime_ns": stat[1],
        "rows": rows,
    })


def _read_package_rows(pkg_path: Path, stat: tuple[int, int]) -> list[tuple]:
    """优先读单包索引缓存；没有或已失效时打开包并重建。"""
    cached = _load_package_rows(pkg_path)
    if cached is not None:
        return cached
    rows: list[tuple] = []
    with PckPackage.open(pkg_path) as pkg:
        for entry in pkg.entries:
            rel = norm_rel(entry.name)
            rows.append((
                rel,
                entry.name,
                entry.index,
                entry.offset,
                entry.packed_size,
                rel.endswith(_MODEL_EXTENSIONS),
            ))
    _save_package_rows(pkg_path, stat, rows)
    return rows


class PackageIndex:
    """``res`` 目录内所有资源包的一次性路径索引。

    ``names`` 的值是 ``(包路径, 条目号, 数据偏移, 压缩后大小)``，前两项保持
    旧接口兼容；后两项让 :func:`read_asset` 可以直接 seek 读取单个条目，
    不必重新解析整个包的索引。
    """

    def __init__(self, res_dir: Path) -> None:
        self.res_dir = res_dir
        self.names: dict[str, tuple[str, int, int, int]] = {}
        self.stems: dict[str, list[str]] = {}
        self.signature = None
        self.loaded = False
        self._last_check = 0.0
        self._lock = threading.RLock()

    def _merge(self, pkg_path: Path, rows: list[tuple],
               names: dict[str, tuple[str, int, int, int]],
               stems: dict[str, list[str]]) -> None:
        pkg_text = str(pkg_path)
        for rel, name, index, offset, packed_size, is_model in rows:
            # 同名条目以目录顺序中第一个包为准
            names.setdefault(rel, (pkg_text, index, offset, packed_size))
            if is_model:
                stems.setdefault(stem_of(rel), []).append(name)

    def ensure(self) -> None:
        # 目录签名要 stat 全部包；解析 2 万件装备时不能每次查找都扫一遍磁盘。
        # 1 秒内复用上一次结果，写包后由调用方 clear_asset_index 或等待超时。
        with self._lock:
            now = time.monotonic()
            if self.loaded and now - self._last_check < 1.0:
                return
            self._last_check = now
            signature = _dir_signature(self.res_dir)
            if self.loaded and signature == self.signature:
                return
            names: dict[str, tuple[str, int, int, int]] = {}
            stems: dict[str, list[str]] = {}
            for pkg_path in _package_paths(self.res_dir):
                stat = _package_stat(pkg_path)
                if stat is None:
                    continue
                try:
                    rows = _read_package_rows(pkg_path, stat)
                    self._merge(pkg_path, rows, names, stems)
                except Exception:
                    # 单个包损坏不应拖垮整个预览 / 换装流程
                    continue
            self.names = names
            self.stems = stems
            self.signature = signature
            self.loaded = True

    def find_exact(self, rel: str) -> tuple[str, int, int, int] | None:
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
            _WEAPON_EFFECT_CACHE.clear()
            return
        key = os.path.normcase(os.path.abspath(str(res_dir)))
        _INDEX_CACHE.pop(key, None)
        _WEAPON_EFFECT_CACHE.pop(key, None)


def find_asset_exact(res_dir: Path, rel: str) -> tuple[str, int, int, int] | None:
    """只在包索引里做精确匹配，不做文件名兜底。

    返回 ``(包路径, 条目号, 数据偏移, 压缩后大小)``；前两项保持旧接口。
    """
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
    # 先查内存索引：绝大多数模型 / 图标都在包内，先命中就不用为每个字段
    # 做一次 ``is_file()``。真实客户端上这一步能省掉几万次磁盘元数据查询。
    if find_asset_exact(res_dir, rel) is not None:
        return True
    return _direct_path(res_dir, rel).is_file()


def read_asset(res_dir: Path, rel: str) -> bytes | None:
    if not rel:
        return None
    res_dir = Path(res_dir)
    # 磁盘上的散文件仍然优先，保留“解包后覆盖”的工作流。
    direct = _direct_path(res_dir, rel)
    if direct.is_file():
        try:
            return direct.read_bytes()
        except OSError:
            pass
    hit = find_asset_exact(res_dir, rel)
    if hit is None:
        return None
    pkg_path, entry_index, offset, packed_size = hit
    try:
        return PckPackage.read_entry_at(pkg_path, offset, packed_size)
    except Exception:
        # 索引缓存与磁盘短暂不同步时，退回完整解析一次，避免预览直接失败。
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


# 武器模型别名表：真实客户端的 card.ini 只给“武器外观键”
# （如 墨子剑鞘 -> sword_card_039），实际模型写在
# res\ini\effect\playerweapon\weapon_*.ini 的 [段名] Model= 里。
# 只按文件名找 .xmod 会漏掉这批“逻辑名 != 文件名”的武器。
_WEAPON_EFFECT_PREFIX = "res\\ini\\effect\\playerweapon\\"
_WEAPON_EFFECT_CACHE: dict[str, tuple[object, dict[str, str]]] = {}


def _parse_weapon_effect_models(text: str) -> dict[str, str]:
    """解析 weapon_*.ini 的 ``[段名] -> Model=``；只保留有模型的行。"""
    models: dict[str, str] = {}
    section = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith((";", "#")):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower()
            continue
        key, sep, value = line.partition("=")
        if not sep or not section or key.strip().lower() != "model":
            continue
        value = value.strip().strip('"').replace("/", "\\")
        if value:
            models.setdefault(section, value)
    return models


def weapon_effect_models(res_dir: str | Path) -> dict[str, str]:
    """返回当前客户端的“武器外观键 -> 实际模型路径”映射。

    映射文件体积很小（十几个 ini），但目录解析会对每个装备字段调用
    ``resolve_model_path``，因此按包签名缓存；包更新后自动重建。
    """
    res_dir = Path(res_dir)
    index = index_for(res_dir)
    index.ensure()
    key = os.path.normcase(os.path.abspath(str(res_dir)))
    cached = _WEAPON_EFFECT_CACHE.get(key)
    if cached is not None and cached[0] == index.signature:
        return cached[1]

    models: dict[str, str] = {}
    votes: dict[str, dict[str, int]] = {}
    for rel in index.names:
        if not rel.startswith(_WEAPON_EFFECT_PREFIX) or not rel.endswith(".ini"):
            continue
        data = read_asset(res_dir, rel)
        if not data:
            continue
        for name, path in _parse_weapon_effect_models(
                data.decode("latin-1", "replace")).items():
            counts = votes.setdefault(name, {})
            counts[path] = counts.get(path, 0) + 1
    # 少数键会同时出现在不同 weapon_*.ini（如 sword_card_072 在 1h/2h/8h），
    # 取出现次数最多的映射；次数相同保留先读到的，避免依赖包内条目顺序。
    for name, counts in votes.items():
        models[name] = max(counts, key=counts.get)
    _WEAPON_EFFECT_CACHE[key] = (index.signature, models)
    return models


_COMPOSITE_MODEL_RE = re.compile(r"^\s*Model\s*=\s*(.+?)\s*$", re.I | re.M)
# 风物志背部 / 手部饰品在 card.ini 里只写逻辑键（back_37 / arm_6c），
# 真实模型写在 res\ini\card\<逻辑键>.ini 的 Model= 里。
_CARD_MODEL_PREFIX = "res\\ini\\card\\"


def _resolve_composite_model(res_dir: Path, raw: str, kind: str,
                             depth: int) -> str:
    """风物志饰品等挂件使用 ``...\\composite`` 作为模型入口。

    真实客户端在模型目录里放一个 ``composite.ini``，真正加载的 ``.xmod``
    写在 ``[COMPOSITE] Model=``。这里读取该字段后再按普通模型路径解析。
    """
    if depth >= 2:
        return ""
    rel = "res\\" + raw.replace("/", "\\") + ".ini"
    data = read_asset(Path(res_dir), rel)
    if not data:
        return ""
    match = _COMPOSITE_MODEL_RE.search(decode_text(data))
    if not match:
        return ""
    model = match.group(1).strip().strip('"')
    return (resolve_model_path(res_dir, model, kind, _depth=depth + 1)
            if model else "")


def _resolve_card_model(res_dir: Path, stem: str, kind: str,
                        depth: int) -> str:
    """风物志背部 / 手部饰品：把 ``back_37`` 这类逻辑键解析成真实模型。

    card.ini 的 ``MaleModelData=back,back_37`` 不是文件名，真实模型在
    ``res\\ini\\card\\back_37.ini`` 的 ``Model=``。只按 stem 查 .xmod 会
    漏掉这批资源，界面就会误报“模型缺失”。
    """
    if depth >= 2 or not stem:
        return ""
    data = read_asset(Path(res_dir), _CARD_MODEL_PREFIX + stem + ".ini")
    if not data:
        return ""
    match = _COMPOSITE_MODEL_RE.search(decode_text(data))
    if not match:
        return ""
    model = match.group(1).strip().strip('"')
    return (resolve_model_path(res_dir, model, kind, _depth=depth + 1)
            if model else "")


def resolve_weapon_sheaths(res_dir: str | Path, value: str,
                           kind: str = "Weapon") -> list[str]:
    """返回某把武器在 playerweapon 映射里登记的鞘模型。

    真实客户端把剑/刀鞘拆成独立模型（``[sword_card_039_sheath01]`` ->
    ``sword_card_035_sheath01.xmod``）。换装只改主武器时，角色背后的鞘仍会
    保持旧外观，所以武器部件需要把主模型和鞘一起配对。
    """
    stem = stem_of(_normalize_asset_path(value))
    if not stem:
        return []
    models = weapon_effect_models(res_dir)
    result: list[str] = []
    for suffix in ("_sheath", "_sheath01", "_sheath02", "_sheath03"):
        mapped = models.get(stem + suffix)
        if not mapped:
            continue
        resolved = resolve_model_path(res_dir, mapped, kind)
        if resolved and resolved not in result:
            result.append(resolved)
    return result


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


def resolve_model_path(res_dir: Path, value: str, kind: str = "",
                       *, _depth: int = 0) -> str:
    """把 ini 里的模型字段解析成真实包内 ``.xmod`` 路径。

    支持四种真实数据形态：
    - 完整路径：``obj\\char\\b_x\\b_x`` / ``obj\\char\\b_x\\b_x.xmod``；
    - 带 ``res\\`` 前缀的完整路径（演示数据）；
    - 只有 stem：``blade_0001``，按索引查同名 ``.xmod``；
    - 挂件入口：``obj\\part\\part_waist_1_89\\composite``，读取同目录
      ``composite.ini`` 的 ``Model=`` 后再解析（腰饰 / 背饰等）。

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
        if raw.rsplit("\\", 1)[-1].lower() == "composite":
            composite = _resolve_composite_model(
                Path(res_dir), raw, kind, _depth)
            if composite:
                return composite

    stem = stem_of(raw)
    # 风物志饰品逻辑键：card.ini 只写 back_37 / arm_6c，真实模型在同名
    # res\ini\card\*.ini。逻辑键没有目录分隔符，按 stem 查文件命中前先解析。
    if "\\" not in raw and _depth < 2:
        card_model = _resolve_card_model(Path(res_dir), stem, kind, _depth)
        if card_model:
            return card_model
    is_weapon = "weapon" in (kind or "").lower()
    # 武器外观键优先查 playerweapon 映射：同一个名字可能既是逻辑键、又有
    # 同名 .xmod 文件，但游戏实际加载的是映射里的 Model（如 card 191 的
    # sword_card_035 -> sword_card_033）。不能先按文件名命中就返回。
    mapped = ""
    if is_weapon and _depth < 2:
        mapped = weapon_effect_models(res_dir).get(stem, "")
        if mapped:
            resolved = resolve_model_path(res_dir, mapped, kind,
                                          _depth=_depth + 1)
            if resolved:
                return resolved

    hits = [h for h in index_for(res_dir).model_hits(stem) if h]
    if hits:
        unique = sorted(set(hits), key=lambda p: _hit_rank(p, kind))
        return unique[0].replace("/", "\\")

    # 非武器部件 / 未标记 kind 的旧数据：直接文件找不到时再尝试映射。
    if not mapped and _depth < 2:
        mapped = weapon_effect_models(res_dir).get(stem, "")
        if mapped:
            return resolve_model_path(res_dir, mapped, kind,
                                      _depth=_depth + 1)
    return ""
