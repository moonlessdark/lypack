"""无控制台启动入口（双击运行）。"""

from __future__ import annotations

import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from ly.ui.app import main  # noqa: E402

if __name__ == "__main__":
    main()
