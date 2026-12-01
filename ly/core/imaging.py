"""图片预览支持：把任意资源（含 DDS）转换成 Tk 可显示的图片。"""

from __future__ import annotations

import hashlib
import os
import struct
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .dds import DDSError, decode_dds, downscale_rgba

try:  # Pillow 为可选增强
    from PIL import Image  # type: ignore
    HAS_PIL = True
except Exception:  # pragma: no cover
    HAS_PIL = False


@dataclass
class Preview:
    path: Path | None
    width: int = 0
    height: int = 0
    error: str | None = None


def _cache_dir() -> Path:
    d = Path(tempfile.gettempdir()) / "lypack_preview"
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_png(path: Path, w: int, h: int, rgb: bytes) -> None:
    """最小 PNG 编码器（RGB，无滤波），Tk 8.6 可直接读取。"""
    import struct
    import zlib

    stride = w * 3
    raw = bytearray((stride + 1) * h)
    for y in range(h):
        o = y * (stride + 1)
        raw[o] = 0
        raw[o + 1:o + 1 + stride] = rgb[y * stride:(y + 1) * stride]
    comp = zlib.compress(bytes(raw), 1)  # 预览图只写临时目录，速度优先

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", comp)
    png += chunk(b"IEND", b"")
    path.write_bytes(png)


def _rgba_to_rgb(w: int, h: int, rgba: bytes, bg=(32, 36, 42)) -> bytes:
    out = bytearray(w * h * 3)
    br, bgc, bb = bg
    for i in range(w * h):
        o = i * 4
        a = rgba[o + 3]
        if a == 255:
            out[i * 3] = rgba[o]
            out[i * 3 + 1] = rgba[o + 1]
            out[i * 3 + 2] = rgba[o + 2]
        elif a == 0:
            out[i * 3] = br
            out[i * 3 + 1] = bgc
            out[i * 3 + 2] = bb
        else:
            inv = 255 - a
            out[i * 3] = (rgba[o] * a + br * inv) // 255
            out[i * 3 + 1] = (rgba[o + 1] * a + bgc * inv) // 255
            out[i * 3 + 2] = (rgba[o + 2] * a + bb * inv) // 255
    return bytes(out)


def build_preview(src: str | os.PathLike, max_w: int = 720, max_h: int = 520) -> Preview:
    src = Path(src)
    if not src.is_file():
        return Preview(None, error="文件不存在")
    suffix = src.suffix.lower()
    cache = _cache_dir()
    try:
        if suffix == ".dds":
            data = src.read_bytes()
            digest = hashlib.blake2b(data, digest_size=10).hexdigest()
            out = cache / f"dds_v2_{digest}.png"
            if len(data) >= 20:
                h, w = struct.unpack_from("<II", data, 12)
                if out.is_file():
                    return Preview(out, w, h)
            w, h, rgba = decode_dds(data)
            nw, nh, small = downscale_rgba(w, h, rgba, max_w, max_h)
            rgb = _rgba_to_rgb(nw, nh, small)
            write_png(out, nw, nh, rgb)
            return Preview(out, w, h)

        if HAS_PIL:
            img = Image.open(src)
            img.load()
            w, h = img.size
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA")
            img.thumbnail((max_w, max_h), Image.LANCZOS)
            out = cache / f"{abs(hash(str(src))):x}.png"
            if img.mode == "RGBA":
                bg = Image.new("RGB", img.size, (32, 36, 42))
                bg.paste(img, mask=img.split()[3])
                bg.save(out, "PNG")
            else:
                img.convert("RGB").save(out, "PNG")
            return Preview(out, w, h)

        if suffix in (".png", ".gif", ".ppm", ".pgm"):
            return Preview(src)
        return Preview(None, error="缺少 Pillow，无法预览该格式")
    except DDSError as exc:
        return Preview(None, error=str(exc))
    except Exception as exc:  # noqa: BLE001
        return Preview(None, error=f"无法预览：{exc}")
