"""应用配置（保存在 %APPDATA%\\LYPackTool\\config.json）。"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any


APP_DIR_NAME = "LYPackTool"


def appdata_dir() -> Path:
    base = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA") or str(Path.home())
    p = Path(base) / APP_DIR_NAME
    p.mkdir(parents=True, exist_ok=True)
    return p


class Config:
    DEFAULTS: dict[str, Any] = {
        "res_dir": "",
        "last_output_dir": "",
        "last_package": "",
        "last_folder": "",
        "compress_level": 6,
        "show_preview": True,
        "window_geometry": "",
        "safe_names": True,
        "keep_backup": True,
        "swap_backup_keep": 5,
        "swap_effect_mode": "card",
        "swap_history": {},
    }

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (appdata_dir() / "config.json")
        self.data: dict[str, Any] = copy.deepcopy(self.DEFAULTS)
        self.load()

    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if k in self.DEFAULTS:
                        self.data[k] = v
        except (OSError, ValueError):
            pass

    def save(self) -> None:
        # 先写临时文件再原子替换，避免游戏资源包写入成功后配置被截断。
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(
                json.dumps(self.data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp, self.path)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self.data[key] = value
