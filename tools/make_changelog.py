"""从 ``ly/changelog.py`` 生成两份文档。

- 根目录 ``更新说明.md``：客户版简版，只写新增 / 修复 / 优化；
- 根目录 ``CHANGELOG.md``：内部详细版，保留文件名、字段与实现细节。

用法（在项目根目录或任意位置）：

```bat
python tools\\make_changelog.py
```

修改更新日志时只改 ``ly/changelog.py``，然后运行本脚本；
不要直接手改生成的两个 Markdown，否则下次生成会被覆盖。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ly.changelog import PENDING, RELEASES  # noqa: E402

CUSTOMER_HEADER = """# 更新说明

> 面向玩家的版本更新说明，只列出新增与修复内容。
> 本文件由 `tools/make_changelog.py` 根据 `ly/changelog.py` 生成，请勿直接修改。
"""

INTERNAL_HEADER = """# 内部更新日志

> 仅供开发维护：保留文件名、字段与实现细节；客户版见 `更新说明.md`。
> 本文件由 `tools/make_changelog.py` 根据 `ly/changelog.py` 生成，请勿直接修改。
"""


def _render_sections(sections: tuple[tuple[str, tuple[str, ...]], ...]) -> list[str]:
    parts: list[str] = []
    for title, items in sections:
        parts.append(f"\n### {title}\n\n")
        parts.extend(f"- {item}\n" for item in items)
    return parts


def render_customer() -> str:
    """客户版：只输出 notes，不包含暂存区。"""
    parts = [CUSTOMER_HEADER]
    for release in RELEASES:
        parts.append(f"\n## [{release.version}] - {release.date}\n")
        parts.extend(_render_sections(release.notes))
    return "".join(parts).rstrip() + "\n"


def render_internal() -> str:
    """内部版：包含暂存区与每个版本的详细条目。"""
    parts = [INTERNAL_HEADER]
    parts.append("\n## [未发布]\n\n")
    if PENDING:
        for index, change in enumerate(PENDING):
            if index:
                parts.append("\n")
            parts.append(f"**{change.date}**\n")
            parts.extend(_render_sections(change.sections))
    else:
        parts.append("暂无暂存改动。\n")
    for release in RELEASES:
        parts.append(f"\n## [{release.version}] - {release.date}\n")
        parts.extend(_render_sections(release.sections))
    return "".join(parts).rstrip() + "\n"


def main() -> None:
    targets = (
        (ROOT / "更新说明.md", render_customer()),
        (ROOT / "CHANGELOG.md", render_internal()),
    )
    for target, content in targets:
        target.write_text(content, encoding="utf-8", newline="\n")
        print(f"已生成 {target}")


if __name__ == "__main__":
    main()
