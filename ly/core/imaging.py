"""图片预览支持：把任意资源（含 DDS）转换成 Tk 可显示的图片。"""

from __future__ import annotations

import hashlib
import io
import os
import struct
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .cache import cache_dir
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


# Pillow 的 DDS 解码器是原生实现，DXT1/3/5 实测比纯 Python 快 10~50 倍。
# 只在确实是 DXT 时走 Pillow；未压缩 DDS 的 Pillow 解码器反而更慢。
_DXT_FOURCC = {b"DXT1", b"DXT2", b"DXT3", b"DXT4", b"DXT5"}
_DX10_DXT = {71, 72, 74, 75, 77, 78}


def _cache_dir() -> Path:
    try:
        return cache_dir("preview")
    except OSError:
        # %LOCALAPPDATA% 不可写时退回临时目录，预览功能不能因此中断。
        path = Path(tempfile.gettempdir()) / "lypack_preview"
        path.mkdir(parents=True, exist_ok=True)
        return path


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
    comp = zlib.compress(bytes(raw), 1)  # 预览图只写缓存目录，速度优先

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


def _dds_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) < 20:
        return 0, 0
    h, w = struct.unpack_from("<II", data, 12)
    if 0 < w <= 32768 and 0 < h <= 32768:
        return w, h
    return 0, 0


def _dds_is_dxt(data: bytes) -> bool:
    if len(data) < 128:
        return False
    fourcc = data[84:88]
    if fourcc == b"DX10":
        if len(data) < 148:
            return False
        dxgi = struct.unpack_from("<I", data, 128)[0]
        return dxgi in _DX10_DXT
    return fourcc in _DXT_FOURCC


def _save_pillow_preview(img, out: Path, max_w: int, max_h: int) -> tuple[int, int]:
    """用 Pillow 缩放 / 合成透明背景并写出 PNG，返回原始尺寸。"""
    img.load()
    w, h = img.size
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGBA")
    img.thumbnail((max_w, max_h), Image.LANCZOS)
    if img.mode == "RGBA":
        bg = Image.new("RGB", img.size, (32, 36, 42))
        bg.paste(img, mask=img.split()[3])
        bg.save(out, "PNG")
    else:
        img.convert("RGB").save(out, "PNG")
    return w, h


def sniff_suffix(data: bytes) -> str:
    if data[:4] == b"DDS ":
        return ".dds"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:2] == b"BM":
        return ".bmp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    return ".bin"


def build_preview_bytes(data: bytes, suffix: str = "",
                         max_w: int = 720, max_h: int = 520) -> Preview:
    """从内存字节生成预览；DDS 优先走 Pillow，纯 Python 作为回退。"""
    suffix = (suffix or sniff_suffix(data)).lower()
    cache = _cache_dir()
    try:
        if suffix == ".dds":
            digest = hashlib.blake2b(data, digest_size=10).hexdigest()
            out = cache / f"dds_v3_{digest}.png"
            w, h = _dds_dimensions(data)
            if out.is_file() and w and h:
                return Preview(out, w, h)
            if HAS_PIL and _dds_is_dxt(data):
                try:
                    img = Image.open(io.BytesIO(data))
                    w, h = _save_pillow_preview(img, out, max_w, max_h)
                    return Preview(out, w, h)
                except Exception:  # noqa: BLE001 - 个别 DDS 变体回退纯 Python
                    pass
            w, h, rgba = decode_dds(data)
            nw, nh, small = downscale_rgba(w, h, rgba, max_w, max_h)
            rgb = _rgba_to_rgb(nw, nh, small)
            write_png(out, nw, nh, rgb)
            return Preview(out, w, h)

        digest = hashlib.blake2b(data, digest_size=10).hexdigest()
        if HAS_PIL:
            out = cache / f"img_v3_{digest}.png"
            if out.is_file():
                try:
                    w, h = Image.open(io.BytesIO(data)).size
                except Exception:
                    w = h = 0
                return Preview(out, w, h)
            try:
                img = Image.open(io.BytesIO(data))
                w, h = _save_pillow_preview(img, out, max_w, max_h)
                return Preview(out, w, h)
            except Exception:  # noqa: BLE001
                pass

        if suffix in (".png", ".gif", ".ppm", ".pgm"):
            out = cache / f"raw_v3_{digest}{suffix}"
            if not out.is_file():
                out.write_bytes(data)
            return Preview(out)
        return Preview(None, error="缺少 Pillow，无法预览该格式")
    except DDSError as exc:
        return Preview(None, error=str(exc))
    except Exception as exc:  # noqa: BLE001
        return Preview(None, error=f"无法预览：{exc}")


def build_preview(src: str | os.PathLike, max_w: int = 720, max_h: int = 520) -> Preview:
    src = Path(src)
    if not src.is_file():
        return Preview(None, error="文件不存在")
    suffix = src.suffix.lower()
    if suffix == ".dds":
        try:
            return build_preview_bytes(src.read_bytes(), ".dds", max_w, max_h)
        except OSError as exc:
            return Preview(None, error=f"无法读取：{exc}")

    cache = _cache_dir()
    try:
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
    except Exception as exc:  # noqa: BLE001
        return Preview(None, error=f"无法预览：{exc}")
