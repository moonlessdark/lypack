"""程序入口。

用法：
    python main.py
    python main.py "D:\\game\\res\\fonts.package"
"""

from __future__ import annotations

import sys
from pathlib import Path

# 允许从任意目录运行；打包后由 PyInstaller 负责路径，无需再改 sys.path
if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from ly.ui.app import main  # noqa: E402

if __name__ == "__main__":

    main()
