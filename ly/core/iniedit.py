"""按“段 / 键”精确修改 ini，并保留原编码与换行。

alias 模式只改模型字段所在的那一行，不能为了改一个 ``MaleModel`` 把整个
``equipment.ini`` / ``card.ini`` 重新编码写回。这里采用“按行字节替换”：

- 未修改的行原样保留，字节完全不变；
- 只对被替换的行按原编码重新编码；
- 保留 UTF-8 BOM、CRLF / LF 和 ``key=`` 两侧的空白；
- 应用前校验当前值仍等于记录里的原值，不静默覆盖外部修改；
- 恢复时校验当前值仍等于记录里的新值，冲突时拒绝。

本模块不负责读写资源包，只处理字节；包级事务在 :mod:`ly.core.transaction`。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_BOM = b"\xef\xbb\xbf"
_SECTION_RE = re.compile(r"^\s*\[(.+?)\]\s*$")
_KEY_RE = re.compile(r"^(\s*[^=]+?\s*=\s*)(.*?)(\s*)$")


class IniPatchError(Exception):
    """ini 行补丁失败，可直接展示给用户。"""


@dataclass
class LineInfo:
    """一行 ini 的定位信息。"""

    index: int
    section: str
    key: str
    value: str
    content: str
    ending: str


@dataclass
class IniIndex:
    """一次扫描得到的只读索引，供批量 alias 规划 O(1) 查询。"""

    values: dict[tuple[str, str], str]
    lines: dict[tuple[str, str], str]

    def value(self, section: str, key: str) -> str | None:
        return self.values.get(((section or "").strip().lower(),
                                (key or "").strip().lower()))

    def line(self, section: str, key: str) -> str | None:
        return self.lines.get(((section or "").strip().lower(),
                               (key or "").strip().lower()))


def _detect_codec(raw: bytes) -> tuple[str, bytes]:
    """返回 (codec, BOM 前缀)。

    ``equipment.ini`` / ``card.ini`` 是 GBK；``stringname.idres`` 是 UTF-8 BOM。
    这里按“BOM → UTF-8 → GB18030”判断，未修改的行不会被重新编码。
    """
    if raw.startswith(_BOM):
        return "utf-8", _BOM
    try:
        raw.decode("utf-8")
        return "utf-8", b""
    except UnicodeDecodeError:
        return "gb18030", b""


def _split_ending(line: str) -> tuple[str, str]:
    if line.endswith("\r\n"):
        return line[:-2], "\r\n"
    if line.endswith("\n"):
        return line[:-1], "\n"
    if line.endswith("\r"):
        return line[:-1], "\r"
    return line, ""


def _parse_key(content: str) -> tuple[str, str] | None:
    stripped = content.lstrip("\ufeff")
    if not stripped or stripped.startswith((";", "#", "//")):
        return None
    if _SECTION_RE.match(stripped):
        return None
    if "=" not in stripped:
        return None
    key, _, value = stripped.partition("=")
    key = key.strip()
    if not key:
        return None
    return key, value.strip().strip('"')


def _lines(raw: bytes) -> tuple[list[bytes], str, bytes]:
    codec, bom = _detect_codec(raw)
    body = raw[len(bom):]
    return body.splitlines(keepends=True), codec, bom


def _iter_lines(lines: list[bytes], codec: str):
    section = ""
    for index, raw_line in enumerate(lines):
        text = raw_line.decode(codec, "replace").lstrip("\ufeff")
        content, ending = _split_ending(text)
        match = _SECTION_RE.match(content)
        if match:
            section = match.group(1).strip()
            yield index, section, "", "", content, ending, raw_line
            continue
        parsed = _parse_key(content)
        if parsed is None:
            yield index, section, "", "", content, ending, raw_line
            continue
        key, value = parsed
        yield index, section, key, value, content, ending, raw_line


def _find_line_in_lines(lines: list[bytes], codec: str,
                        section: str, key: str) -> LineInfo | None:
    wanted_section = (section or "").strip().lower()
    wanted_key = (key or "").strip().lower()
    hit: LineInfo | None = None
    # ini 解析器对重复键是“后写覆盖先写”，这里同样取最后一次出现。
    for index, current_section, current_key, value, content, ending, _raw in _iter_lines(lines, codec):
        if (current_section.strip().lower() == wanted_section
                and current_key.strip().lower() == wanted_key):
            hit = LineInfo(index, current_section, current_key, value,
                           content, ending)
    return hit


def build_index(raw: bytes) -> IniIndex:
    """扫描一次 ini，返回按 (段, 键) 索引的值与原始行。"""
    lines, codec, _bom = _lines(raw)
    values: dict[tuple[str, str], str] = {}
    texts: dict[tuple[str, str], str] = {}
    for _index, section, key, value, content, _ending, _raw in _iter_lines(lines, codec):
        if not key:
            continue
        claim = (section.strip().lower(), key.strip().lower())
        values[claim] = value
        texts[claim] = content
    return IniIndex(values=values, lines=texts)


def _require_line(lines: list[bytes], codec: str,
                  section: str, key: str) -> LineInfo:
    hit = _find_line_in_lines(lines, codec, section, key)
    if hit is None:
        raise IniPatchError(f"找不到 ini 段/键：section={section!r} key={key!r}")
    return hit


def _find_line(raw: bytes, section: str, key: str) -> tuple[LineInfo, str, bytes, list[bytes]]:
    lines, codec, bom = _lines(raw)
    hit = _require_line(lines, codec, section, key)
    return hit, codec, bom, lines


def _norm_value(value: str) -> str:
    return (value or "").strip().replace("/", "\\").casefold()


def _replace_content(content: str, new_value: str) -> str:
    """替换 ``key=`` 后面的值，保留空白与引号风格。"""
    match = _KEY_RE.match(content)
    if match is None:
        raise IniPatchError(f"无法解析 ini 行：{content!r}")
    prefix, old_value, suffix = match.group(1), match.group(2), match.group(3)
    quoted = len(old_value.strip()) >= 2 and old_value.strip().startswith('"') \
        and old_value.strip().endswith('"')
    value = new_value
    if quoted and not (value.startswith('"') and value.endswith('"')):
        value = f'"{value}"'
    return prefix + value + suffix


def read_value(raw: bytes, section: str, key: str) -> str | None:
    """读取一段一行的值；段/键不存在返回 None。"""
    try:
        info, _codec, _bom, _lines_ = _find_line(raw, section, key)
        return info.value
    except IniPatchError:
        return None


def read_line(raw: bytes, section: str, key: str) -> str | None:
    """读取一段一行的原始文本（不含换行），用于记录原始行。"""
    try:
        info, _codec, _bom, _lines_ = _find_line(raw, section, key)
        return info.content
    except IniPatchError:
        return None


def _verify(raw: bytes, patches: list[dict], *, reverse: bool
            ) -> tuple[list[bytes], str, bytes, list[tuple[dict, LineInfo]]]:
    """先整体校验再写入，避免多个补丁中有一个失败时已经改了前半部分。"""
    lines, codec, bom = _lines(raw)
    found: list[tuple[dict, LineInfo]] = []
    seen: set[int] = set()
    for patch in patches:
        section = str(patch.get("section", ""))
        key = str(patch.get("key", ""))
        expected = str(patch.get("applied" if reverse else "original", ""))
        info = _require_line(lines, codec, section, key)
        if _norm_value(info.value) != _norm_value(expected):
            raise IniPatchError(
                f"ini 数据已被其他修改：section={section!r} key={key!r}\n"
                f"期望：{expected}\n当前：{info.value}")
        if info.index in seen:
            raise IniPatchError(
                f"同一 ini 行出现多个补丁：section={section!r} key={key!r}")
        seen.add(info.index)
        found.append((patch, info))
    return lines, codec, bom, found


def apply_patches(raw: bytes, patches: list[dict]) -> bytes:
    """应用一组补丁，返回新字节。

    ``patches`` 每项至少包含 ``section`` / ``key`` / ``original`` / ``applied``。
    应用成功后会补齐 ``original_line`` / ``applied_line``，供换装记录审计。
    """
    if not patches:
        return raw
    lines, codec, bom, found = _verify(raw, patches, reverse=False)
    for patch, info in found:
        applied = str(patch.get("applied", ""))
        if "\r" in applied or "\n" in applied:
            raise IniPatchError(
                f"ini 新值不能包含换行：section={patch.get('section')!r} "
                f"key={patch.get('key')!r}")
        patch.setdefault("original_line", info.content)
        new_content = _replace_content(info.content, applied)
        patch["applied_line"] = new_content
        lines[info.index] = (new_content + info.ending).encode(codec)
    return bom + b"".join(lines)


def revert_patches(raw: bytes, patches: list[dict]) -> bytes:
    """按相反方向恢复一组补丁；当前值不等于记录的新值时拒绝。"""
    if not patches:
        return raw
    lines, codec, bom, found = _verify(raw, patches, reverse=True)
    # 恢复顺序反过来，便于审计“后改的先退”；不同行之间顺序不影响结果。
    for patch, info in reversed(found):
        original = str(patch.get("original", ""))
        if "\r" in original or "\n" in original:
            raise IniPatchError(
                f"ini 原值不能包含换行：section={patch.get('section')!r} "
                f"key={patch.get('key')!r}")
        new_content = _replace_content(info.content, original)
        lines[info.index] = (new_content + info.ending).encode(codec)
    return bom + b"".join(lines)
