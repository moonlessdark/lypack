"""从 ``ly/changelog.py`` 生成仓库根目录的 ``CHANGELOG.md``。

用法（在项目根目录或任意位置）：

```bat
python tools\\make_changelog.py
```

修改更新日志时只改 ``ly/changelog.py``，然后运行本脚本；
不要直接手改 ``CHANGELOG.md``，否则下次生成会被覆盖。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ly.changelog import RELEASES  # noqa: E402

HEADER = """# 更新日志

本项目所有值得注意的变更都记录在这里。

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

> 本文件由 `tools/make_changelog.py` 根据 `ly/changelog.py` 生成，
> 请勿直接修改。
"""


def render() -> str:
    parts = [HEADER]
    for release in RELEASES:
        parts.append(f"\n## [{release.version}] - {release.date}\n")
        for title, items in release.sections:
            parts.append(f"\n### {title}\n\n")
            parts.extend(f"- {item}\n" for item in items)
    return "".join(parts).rstrip() + "\n"


def main() -> None:
    target = ROOT / "CHANGELOG.md"
    target.write_text(render(), encoding="utf-8", newline="\n")
    print(f"已生成 {target}")


if __name__ == "__main__":
    main()
