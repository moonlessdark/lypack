"""应用缓存：资源索引、装备目录解析结果与预览图。

缓存统一放在 ``%LOCALAPPDATA%\\LYPackTool\\cache`` 下；配置文件仍在
``%APPDATA%\\LYPackTool\\config.json``，清理缓存不会动配置、备份或游戏资源。

测试或便携场景可以用环境变量 ``LYPACK_CACHE_DIR`` 覆盖缓存根目录。
"""

from __future__ import annotations

import hashlib
import os
import pickle
import shutil
import tempfile
import zlib
from pathlib import Path
from typing import Any

APP_DIR_NAME = "LYPackTool"
CACHE_SUBDIR = "cache"

# 缓存格式版本。改动了缓存里的数据结构时同步 +1，旧缓存会自动失效。
INDEX_CACHE_SCHEMA = 1
# 2：新增“腰饰”分类；3：腰饰卡图补充 gui_language 回退路径；
# 4：腰饰卡图回退只对腰饰生效；5：目录记录模型自带特效 / card<ID> 动作特效；
# 6：目录记录资源包中缺失的模型名，用于“模型缺失”提示；
# 7：按 playerweapon 映射解析武器的逻辑模型名（如 sword_card_039）；
# 8：风物志武器把主模型和独立武器鞘拆成两个部件；
# 9：武器逻辑名优先使用 playerweapon 映射，修复同名文件遮蔽映射的情况；
# 10：跨 weapon_*.ini 的重复键按出现次数取多数，避免取到 8h 的 stuff 模型；
# 11：移除带天数限制（如“墨子剑鞘（1天）”）的限时资源；
# 12：“腰饰”改为“饰品”，细分为手部/腰部/背部/披风/面具。
# 13：目录记录外观武技风格（appearance_style），供“整套外观武技”模式使用。
# 14：外观风格改为从 book_fwz_* / condition.ini CardRec 自动解析。
# 15：目录记录外观风格显示名；外观风格改为按 wuji.ini 自动发现。
# 16：风物志饰品逻辑键按 ini\card\<键>.ini 的 Model= 解析（修复背部/手部误报缺失）。
# 17：ArtItem 曾记录 model_refs（模型字段所在表/段/键），alias 模式已移除。
# 18：外观书卡牌绑定优先取 desc2 “解锁风物志卡牌”，并过滤只有通用动作的旧武器。
# 19：新增普通坐骑（new_ride / show_ride），坐骑展开 body + bridge 部件。
# 20：屏蔽武道风物志 / 万影镜天服装（多为旧风物志、身份装复用）。
# 23：同名同模型的 equipment 与 card 重复时，风物志卡牌条目优先保留。
# 24：目录记录卡牌专属特效（MainSkillID / FemaleSkillID / effect_id 指向的 EffectItem）。
# 25：目录记录镇派神兵标记（is_zhenpai），供列表名称前显示 ⚔ 标识。
CATALOG_CACHE_SCHEMA = 25


def cache_root() -> Path:
    """返回缓存根目录（不保证存在）。"""
    override = os.environ.get("LYPACK_CACHE_DIR")
    if override:
        return Path(override)
    base = (os.environ.get("LOCALAPPDATA")
            or os.environ.get("APPDATA")
            or str(Path.home()))
    return Path(base) / APP_DIR_NAME / CACHE_SUBDIR


def cache_dir(category: str) -> Path:
    """返回某个缓存分类目录并确保它存在。"""
    path = cache_root() / category
    path.mkdir(parents=True, exist_ok=True)
    return path


def cache_key(value: str) -> str:
    """把路径 / 标识转成稳定的短文件名。"""
    return hashlib.sha1(value.encode("utf-8", "replace")).hexdigest()[:24]


def _cache_path(category: str, key: str) -> Path:
    return cache_root() / category / f"{key}.cache"


def read_object(category: str, key: str, schema: int) -> Any | None:
    """读取缓存对象；文件缺失、损坏或格式版本不符时返回 None。"""
    path = _cache_path(category, key)
    try:
        payload = pickle.loads(zlib.decompress(path.read_bytes()))
        if isinstance(payload, dict) and payload.get("schema") == schema:
            return payload.get("data")
    except Exception:  # noqa: BLE001 - 缓存损坏只应导致重建，不能影响主流程
        return None
    return None


def write_object(category: str, key: str, schema: int, data: Any) -> None:
    """原子写入缓存对象；失败时静默忽略。"""
    path = _cache_path(category, key)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        blob = zlib.compress(
            pickle.dumps({"schema": schema, "data": data}, protocol=5), 1)
        tmp.write_bytes(blob)
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _iter_files(root: Path):
    try:
        for path in root.rglob("*"):
            if path.is_file():
                yield path
    except OSError:
        return


def cache_stats() -> tuple[int, int]:
    """返回 (文件数, 字节数)。包含旧版临时预览目录。"""
    count = 0
    total = 0
    for root in (cache_root(), _legacy_preview_dir()):
        for path in _iter_files(root):
            try:
                total += path.stat().st_size
                count += 1
            except OSError:
                continue
    return count, total


def _legacy_preview_dir() -> Path:
    return Path(tempfile.gettempdir()) / "lypack_preview"


def clear_cache() -> tuple[int, int]:
    """清空缓存，返回 (删除文件数, 释放字节数)。"""
    before = cache_stats()
    for root in (cache_root(), _legacy_preview_dir()):
        try:
            shutil.rmtree(root, ignore_errors=True)
        except OSError:
            continue
    after = cache_stats()
    return max(0, before[0] - after[0]), max(0, before[1] - after[1])
