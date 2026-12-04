"""换装记录。

记录“哪件装备的外观已经被替换成了什么”，按 res 目录分开保存。
数据放在应用配置（config.json）的 ``swap_history`` 字段里，结构为：

    {
      "<规范化后的 res 目录>": [
        {"source_key": "...", "source_label": "青衫", "target_label": "飞雪",
         "batch": "批次号", "batch_size": 3, ...}
      ]
    }

同一个“当前装备”被连续替换多次时会保留操作记录，
但界面上只显示最后一次的结果；回退备份后再自动恢复上一次的结果。
一次批量修改的多条记录共用同一个 ``backup`` 与 ``batch``，
回退该备份时整批记录会一起丢弃。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .catalog import WEAPON_TYPES
from .swapper import ArtItem


def _norm_path(path: str) -> str:
    """包内条目名比较用：反斜杠 + 小写。"""
    return (path or "").replace("/", "\\").lower()


def normalize_dir(path: str | Path) -> str:
    """把 res 目录规范化为可用于配置键的字符串（Windows 下忽略大小写）。"""
    try:
        resolved = Path(path).resolve()
    except OSError:
        resolved = Path(path)
    return os.path.normcase(str(resolved))


def _category_of(equip_type: str) -> str:
    text = (equip_type or "").lower()
    if "武器" in text or "兵器" in text or "weapon" in text:
        return "武器"
    if any(k in text for k in WEAPON_TYPES):
        return "武器"
    if "坐骑" in text or "战马" in text or "mount" in text:
        return "坐骑"
    if any(k in text for k in ("饰品", "腰饰", "手饰", "背饰",
                               "手部", "腰部", "背部", "披风", "面具",
                               "waist")):
        return "饰品"
    if any(k in text for k in ("时装", "服饰", "衣服", "服装",
                               "cloth", "fashion", "dress", "身份装")):
        return "时装"
    return ""


@dataclass
class SwapRecord:
    """一条换装记录：source 的外观已被替换为 target。"""

    source_key: str
    source_label: str
    source_type: str = ""
    target_key: str = ""
    target_label: str = ""
    target_type: str = ""
    # 本次换装使用的性别（male / female）；旧记录没有该字段时为空。
    gender: str = ""
    replaced: int = 0
    backup: str = ""
    time: str = ""
    replacements: list[tuple[str, str]] = field(default_factory=list)
    batch: str = ""
    batch_size: int = 1
    # active：当前已应用；pending：旧基线换装，等待在新客户端上重新应用
    status: str = "active"
    pending_reason: str = ""
    packages: list[str] = field(default_factory=list)
    # “整套外观武技”的原始默认特效块，用于只回滚该风格，不影响其它卡牌特效。
    effect_patches: list[dict] = field(default_factory=list)
    # 本条记录使用的特效模式（card / persistent / style），供重新应用时做默认值。
    effect_mode: str = ""
    # 模型指向（alias）记录的 ini 行补丁：path/section/key/original/applied。
    model_patches: list[dict] = field(default_factory=list)
    # overlay：写优先加载覆盖包；file：旧版整包替换；alias：只改数据表模型指向。
    mode: str = ""

    @property
    def category(self) -> str:
        return _category_of(self.source_type)

    @property
    def batch_label(self) -> str:
        return f"批量 {self.batch_size} 件" if self.batch_size > 1 else "单件"

    @property
    def uses_appearance_style(self) -> bool:
        """这条记录是否使用了“武技外观”（整套外观武技）。

        新记录看 ``effect_mode``；旧记录可能只在 ``replacements`` 里留下
        ``style:<ID>`` 目标，或在 ``effect_patches`` 里保存了风格块。
        """
        mode = (self.effect_mode or "").strip().lower()
        if mode == "style" or mode.startswith("style:"):
            return True
        for pair in self.replacements:
            if isinstance(pair, (list, tuple)) and len(pair) == 2 \
                    and str(pair[1]).startswith("style:"):
                return True
        for patch in self.effect_patches:
            if isinstance(patch, dict) and patch.get("style"):
                return True
        return False

    @property
    def appearance_label(self) -> str:
        return "是" if self.uses_appearance_style else "否"

    @property
    def gender_label(self) -> str:
        """服装显示本次换装使用的性别；武器 / 坐骑 / 饰品不分性别。"""
        if self.category != "时装":
            return "不分"
        if self.gender == "male":
            return "男"
        if self.gender == "female":
            return "女"
        # 2.1.1 之前的服装记录没有保存性别，不能猜测。
        return "未记录"

    @property
    def status_label(self) -> str:
        return "待重新应用" if self.status == "pending" else "已应用"

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_key": self.source_key,
            "source_label": self.source_label,
            "source_type": self.source_type,
            "target_key": self.target_key,
            "target_label": self.target_label,
            "target_type": self.target_type,
            "gender": self.gender,
            "replaced": self.replaced,
            "backup": self.backup,
            "time": self.time,
            "replacements": [list(pair) for pair in self.replacements],
            "batch": self.batch,
            "batch_size": self.batch_size,
            "status": self.status,
            "pending_reason": self.pending_reason,
            "packages": list(self.packages),
            "effect_patches": self.effect_patches,
            "effect_mode": self.effect_mode,
            "model_patches": self.model_patches,
            "mode": self.mode,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "SwapRecord":
        replacements = []
        for pair in raw.get("replacements") or []:
            if isinstance(pair, (list, tuple)) and len(pair) == 2:
                replacements.append((str(pair[0]), str(pair[1])))
        effect_patches = []
        for patch in raw.get("effect_patches") or []:
            if not isinstance(patch, dict):
                continue
            originals = patch.get("originals")
            if not isinstance(originals, dict):
                continue
            effect_patches.append({
                "path": str(patch.get("path", "")),
                "style": str(patch.get("style", "")),
                "originals": {str(k): str(v) for k, v in originals.items()},
                "original_sha1": str(patch.get("original_sha1", "")),
            })
        model_patches = []
        for patch in raw.get("model_patches") or []:
            if not isinstance(patch, dict):
                continue
            path = str(patch.get("path", ""))
            section = str(patch.get("section", ""))
            key = str(patch.get("key", ""))
            if not path or not section or not key:
                continue
            model_patches.append({
                "path": path,
                "section": section,
                "key": key,
                "original": str(patch.get("original", "")),
                "applied": str(patch.get("applied", "")),
                "original_line": str(patch.get("original_line", "")),
                "applied_line": str(patch.get("applied_line", "")),
            })
        return cls(
            source_key=str(raw.get("source_key", "")),
            source_label=str(raw.get("source_label", "")),
            source_type=str(raw.get("source_type", "")),
            target_key=str(raw.get("target_key", "")),
            target_label=str(raw.get("target_label", "")),
            target_type=str(raw.get("target_type", "")),
            gender=str(raw.get("gender", "") or ""),
            replaced=int(raw.get("replaced", 0) or 0),
            backup=str(raw.get("backup", "")),
            time=str(raw.get("time", "")),
            replacements=replacements,
            batch=str(raw.get("batch", "")),
            batch_size=max(1, int(raw.get("batch_size", 1) or 1)),
            status=str(raw.get("status", "active") or "active"),
            pending_reason=str(raw.get("pending_reason", "")),
            packages=[str(name) for name in (raw.get("packages") or [])],
            effect_patches=effect_patches,
            effect_mode=str(raw.get("effect_mode", "")),
            model_patches=model_patches,
            mode=str(raw.get("mode", "") or ""),
        )


class SwapHistory:
    """换装记录的读写入口（自动持久化到 config.json）。"""

    KEY = "swap_history"

    def __init__(self, config) -> None:
        self.config = config
        raw = config.get(self.KEY, {})
        # 拷贝一份，避免直接持有 Config.DEFAULTS 里的默认字典
        self._data: dict[str, list[dict[str, Any]]] = {}
        if isinstance(raw, dict):
            for key, value in raw.items():
                if isinstance(value, list):
                    self._data[key] = [v for v in value if isinstance(v, dict)]

    # ------------------------------------------------------------- 查询
    def records(self, res_dir: str | Path) -> list[SwapRecord]:
        """返回该 res 目录下的全部操作记录（按添加顺序，最早在前）。"""
        raw = self._data.get(normalize_dir(res_dir), [])
        return [SwapRecord.from_dict(item) for item in raw]

    def current_records(self, res_dir: str | Path) -> list[SwapRecord]:
        """每个“当前装备”只保留最后一次替换结果。

        同一个装备被连续替换多次时，较早的记录仍保留在 ``records()`` 里，
        供历史查看与按记录恢复使用；待重新应用的记录不参与当前标记。
        """
        latest: dict[str, SwapRecord] = {}
        for rec in self.records(res_dir):
            if rec.status != "active":
                continue
            # pop 后再插入，让顺序反映“最后一次操作”的先后
            latest.pop(rec.source_key, None)
            latest[rec.source_key] = rec
        return list(latest.values())

    def pending_records(self, res_dir: str | Path) -> list[SwapRecord]:
        """返回等待重新应用的记录（每个装备只保留最后一次）。"""
        latest: dict[str, SwapRecord] = {}
        for rec in self.records(res_dir):
            if rec.status != "pending":
                continue
            latest.pop(rec.source_key, None)
            latest[rec.source_key] = rec
        return list(latest.values())

    def mapping(self, res_dir: str | Path) -> dict[str, SwapRecord]:
        """以 source_key 为键的“当前状态”映射，方便在装备列表中做标记。"""
        return {rec.source_key: rec for rec in self.current_records(res_dir)}

    def has_any(self, res_dir: str | Path) -> bool:
        return bool(self._data.get(normalize_dir(res_dir)))

    # ------------------------------------------------------------- 修改
    def add(
        self,
        res_dir: str | Path,
        source: ArtItem,
        target: ArtItem,
        replaced: int,
        backup: str = "",
        replacements: list[tuple[str, str]] | None = None,
        packages: list[str] | None = None,
        effect_patches: list[dict] | None = None,
        effect_mode: str = "",
        model_patches: list[dict] | None = None,
        mode: str = "",
        gender: str = "",
    ) -> SwapRecord:
        """追加一条操作记录：source 被替换成 target。"""
        return self.add_batch(
            res_dir,
            [(source, target, replaced, replacements, effect_patches,
              effect_mode, model_patches, mode)],
            backup=backup,
            packages=packages,
            gender=gender,
        )[0]

    def add_batch(
        self,
        res_dir: str | Path,
        entries: list[tuple],
        *,
        backup: str = "",
        batch: str = "",
        packages: list[str] | None = None,
        entry_packages: list[list[str]] | None = None,
        gender: str = "",
    ) -> list[SwapRecord]:
        """追加一整批换装记录，共用同一份备份与批次号。

        ``entries`` 每项为 ``(source, target, replaced, replacements)``，
        可额外带第 5 项 ``effect_patches``（整套外观武技的回滚数据）、
        第 6 项 ``effect_mode``、第 7 项 ``model_patches``（alias 行补丁）、
        第 8 项 ``mode``。一次保存写盘，界面上可以按批次归组，
        回退该备份时会整批丢弃。
        """
        if not entries:
            return []
        now = datetime.now()
        batch_id = batch or now.strftime("%Y%m%d_%H%M%S_%f")
        time_text = now.strftime("%Y-%m-%d %H:%M:%S")
        records: list[SwapRecord] = []
        for order, entry in enumerate(entries):
            source, target, replaced, replacements = entry[:4]
            effect_patches = entry[4] if len(entry) > 4 else None
            effect_mode = entry[5] if len(entry) > 5 else ""
            model_patches = entry[6] if len(entry) > 6 else None
            mode = str(entry[7] if len(entry) > 7 else "")
            own_packages = (entry_packages[order]
                            if entry_packages and order < len(entry_packages)
                            else packages)
            records.append(SwapRecord(
                source_key=source.key,
                source_label=source.label,
                source_type=source.equip_type,
                target_key=target.key,
                target_label=target.label,
                target_type=target.equip_type,
                # 性别只属于服装；武器 / 坐骑 / 饰品即使批量里带了性别也不保存。
                gender=gender if _category_of(source.equip_type) == "时装" else "",
                replaced=replaced,
                backup=backup,
                time=time_text,
                replacements=list(replacements or []),
                batch=batch_id,
                batch_size=len(entries),
                packages=list(own_packages or []),
                effect_patches=list(effect_patches or []),
                effect_mode=str(effect_mode or ""),
                model_patches=list(model_patches or []),
                mode=mode,
            ))
        key = normalize_dir(res_dir)
        items = list(self._data.get(key, []))
        items.extend(record.to_dict() for record in records)
        self._data[key] = items
        self.save()
        return records

    def remove(self, res_dir: str | Path, source_key: str) -> bool:
        """删除指定“当前装备”的全部记录，返回是否删除了内容。"""
        key = normalize_dir(res_dir)
        items = self._data.get(key, [])
        remain = [v for v in items if v.get("source_key") != source_key]
        if len(remain) == len(items):
            return False
        if remain:
            self._data[key] = remain
        else:
            self._data.pop(key, None)
        self.save()
        return True

    def remove_by_backup(self, res_dir: str | Path, backup_name: str) -> bool:
        """按备份文件名回退记录（用于“改回原来”后同步状态）。

        备份代表“执行该次替换之前”的状态，因此要丢弃该次及其之后的记录，
        保留更早的操作。返回是否找到了对应记录。
        """
        key = normalize_dir(res_dir)
        items = self._data.get(key, [])
        for index, raw in enumerate(items):
            backups = str(raw.get("backup", "")).split(";")
            if backup_name in backups:
                remain = items[:index]
                if remain:
                    self._data[key] = remain
                else:
                    self._data.pop(key, None)
                self.save()
                return True
        return False

    def mark_pending_for_packages(self, res_dir: str | Path,
                                  package_names: list[str],
                                  reason: str = "") -> int:
        """把涉及指定包的“已应用”记录标为待重新应用。"""
        wanted = {str(name).lower() for name in package_names if name}
        key = normalize_dir(res_dir)
        items = self._data.get(key, [])
        changed = 0
        for raw in items:
            if str(raw.get("status", "active")) != "active":
                continue
            packages = {str(name).lower() for name in (raw.get("packages") or [])}
            # 旧记录没有 packages 字段，无法判断归属；保守地一起标记。
            if packages and not (packages & wanted):
                continue
            raw["status"] = "pending"
            raw["pending_reason"] = reason or "游戏资源已更新"
            changed += 1
        if changed:
            self._data[key] = items
            self.save()
        return changed

    def drop_replacements(self, res_dir: str | Path, predicate,
                          *, status: str = "active") -> int:
        """按目标条目裁剪记录；返回移除的条目数。

        ``predicate(dst_name)`` 返回 True 表示该条目属于被还原的包。
        跨包记录只删除对应条目，其他包的部分继续保留。
        """
        key = normalize_dir(res_dir)
        items = self._data.get(key, [])
        removed = 0
        kept: list[dict[str, Any]] = []
        for raw in items:
            if status and str(raw.get("status", "active")) != status:
                kept.append(raw)
                continue
            pairs = raw.get("replacements") or []
            dropped = [
                str(pair[0]) for pair in pairs
                if isinstance(pair, (list, tuple)) and len(pair) == 2
                and predicate(str(pair[0]))]
            remain = [pair for pair in pairs
                      if not (isinstance(pair, (list, tuple)) and len(pair) == 2
                              and predicate(str(pair[0])))]
            if len(remain) != len(pairs):
                removed += len(pairs) - len(remain)
                raw["replacements"] = remain
                # 条目被整包恢复/裁剪后，对应的外观特效回滚数据也不再需要。
                if dropped and raw.get("effect_patches"):
                    drop_keys = {_norm_path(path) for path in dropped}
                    raw["effect_patches"] = [
                        patch for patch in raw["effect_patches"]
                        if isinstance(patch, dict)
                        and _norm_path(str(patch.get("path", "")))
                        not in drop_keys]
                try:
                    raw["replaced"] = max(
                        0, int(raw.get("replaced", 0) or 0)
                        - (len(pairs) - len(remain)))
                except (TypeError, ValueError):
                    raw["replaced"] = len(remain)
            if remain:
                kept.append(raw)
        if removed:
            if kept:
                self._data[key] = kept
            else:
                self._data.pop(key, None)
            self.save()
        return removed

    def remove_pending(self, res_dir: str | Path,
                       source_keys: list[str]) -> int:
        wanted = set(source_keys)
        key = normalize_dir(res_dir)
        items = self._data.get(key, [])
        kept = [raw for raw in items
                if not (str(raw.get("status", "active")) == "pending"
                        and raw.get("source_key") in wanted)]
        removed = len(items) - len(kept)
        if removed:
            if kept:
                self._data[key] = kept
            else:
                self._data.pop(key, None)
            self.save()
        return removed

    def clear(self, res_dir: str | Path) -> None:
        self._data.pop(normalize_dir(res_dir), None)
        self.save()

    def save(self) -> None:
        self.config.set(self.KEY, self._data)
        self.config.save()
