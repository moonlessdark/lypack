"""纯 Python DDS 解码（用于图片查看器的 DDS 预览）。

支持：DXT1 / DXT2 / DXT3 / DXT4 / DXT5，以及 32 位未压缩 BGRA/RGBA。
只解码首个 mip 级别，返回 RGBA 字节（自上而下）。
"""

from __future__ import annotations

import array
import struct

MAGIC = b"DDS "
HEADER_SIZE = 128


class DDSError(Exception):
    pass


def _rgb565(c: int) -> tuple[int, int, int]:
    r = (c >> 11) & 0x1F
    g = (c >> 5) & 0x3F
    b = c & 0x1F
    return (r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)


def _decode_dxt1(block: bytes, out: bytearray, width: int, height: int,
                 x: int, y: int, stride: int) -> None:
    c0, c1 = struct.unpack_from("<HH", block, 0)
    bits = struct.unpack_from("<I", block, 4)[0]
    r0, g0, b0 = _rgb565(c0)
    r1, g1, b1 = _rgb565(c1)
    if c0 > c1:
        palette = (
            (r0, g0, b0, 255),
            (r1, g1, b1, 255),
            ((2 * r0 + r1) // 3, (2 * g0 + g1) // 3, (2 * b0 + b1) // 3, 255),
            ((r0 + 2 * r1) // 3, (g0 + 2 * g1) // 3, (b0 + 2 * b1) // 3, 255),
        )
    else:
        palette = (
            (r0, g0, b0, 255),
            (r1, g1, b1, 255),
            ((r0 + r1) // 2, (g0 + g1) // 2, (b0 + b1) // 2, 255),
            (0, 0, 0, 0),
        )
    pal = [bytes(c) for c in palette]

    if x + 4 <= width and y + 4 <= height:
        # 完整块：直接按行写 4 个像素，省掉逐像素的边界判断与 bytes() 构造。
        for py in range(4):
            o = ((y + py) * stride + x) * 4
            base = py * 8
            out[o:o + 4] = pal[(bits >> base) & 0x3]
            out[o + 4:o + 8] = pal[(bits >> (base + 2)) & 0x3]
            out[o + 8:o + 12] = pal[(bits >> (base + 4)) & 0x3]
            out[o + 12:o + 16] = pal[(bits >> (base + 6)) & 0x3]
        return

    for py in range(4):
        yy = y + py
        if yy >= height:
            break
        for px in range(4):
            xx = x + px
            if xx >= width:
                continue
            idx = (bits >> (2 * (py * 4 + px))) & 0x3
            o = (yy * stride + xx) * 4
            out[o:o + 4] = pal[idx]


def _decode_dxt3(block: bytes, out: bytearray, width: int, height: int,
                 x: int, y: int, stride: int) -> None:
    alphas = struct.unpack_from("<Q", block, 0)[0]
    c0, c1 = struct.unpack_from("<HH", block, 8)
    bits = struct.unpack_from("<I", block, 12)[0]
    r0, g0, b0 = _rgb565(c0)
    r1, g1, b1 = _rgb565(c1)
    palette = [
        bytes((r0, g0, b0)),
        bytes((r1, g1, b1)),
        bytes(((2 * r0 + r1) // 3, (2 * g0 + g1) // 3, (2 * b0 + b1) // 3)),
        bytes(((r0 + 2 * r1) // 3, (g0 + 2 * g1) // 3, (b0 + 2 * b1) // 3)),
    ]
    a4 = [bytes((i * 17,)) for i in range(16)]
    for py in range(4):
        yy = y + py
        if yy >= height:
            break
        for px in range(4):
            xx = x + px
            if xx >= width:
                continue
            i = py * 4 + px
            a = a4[(alphas >> (4 * i)) & 0xF]
            o = (yy * stride + xx) * 4
            out[o:o + 4] = palette[(bits >> (2 * i)) & 0x3] + a


def _decode_dxt5(block: bytes, out: bytearray, width: int, height: int,
                 x: int, y: int, stride: int) -> None:
    a0, a1 = block[0], block[1]
    abits = int.from_bytes(block[2:8], "little")
    if a0 > a1:
        alphas = [a0, a1] + [((7 - i) * a0 + i * a1) // 7 for i in range(1, 7)]
    else:
        alphas = [a0, a1] + [((5 - i) * a0 + i * a1) // 5 for i in range(1, 5)] + [0, 255]
    c0, c1 = struct.unpack_from("<HH", block, 8)
    bits = struct.unpack_from("<I", block, 12)[0]
    r0, g0, b0 = _rgb565(c0)
    r1, g1, b1 = _rgb565(c1)
    palette = [
        bytes((r0, g0, b0)),
        bytes((r1, g1, b1)),
        bytes(((2 * r0 + r1) // 3, (2 * g0 + g1) // 3, (2 * b0 + b1) // 3)),
        bytes(((r0 + 2 * r1) // 3, (g0 + 2 * g1) // 3, (b0 + 2 * b1) // 3)),
    ]
    a4 = [bytes((value,)) for value in alphas]
    for py in range(4):
        yy = y + py
        if yy >= height:
            break
        for px in range(4):
            xx = x + px
            if xx >= width:
                continue
            i = py * 4 + px
            a = a4[(abits >> (3 * i)) & 0x7]
            o = (yy * stride + xx) * 4
            out[o:o + 4] = palette[(bits >> (2 * i)) & 0x3] + a


def decode_dds(data: bytes) -> tuple[int, int, bytes]:
    """返回 (width, height, RGBA bytes)。"""
    if len(data) < HEADER_SIZE or data[:4] != MAGIC:
        raise DDSError("不是有效的 DDS 文件")
    height, width = struct.unpack_from("<II", data, 12)
    pf_flags = struct.unpack_from("<I", data, 80)[0]
    fourcc = data[84:88]
    bitcount = struct.unpack_from("<I", data, 88)[0]
    rmask, gmask, bmask, amask = struct.unpack_from("<IIII", data, 92)
    offset = HEADER_SIZE

    if fourcc == b"DX10":
        if len(data) < HEADER_SIZE + 20:
            raise DDSError("DX10 头被截断")
        dxgi = struct.unpack_from("<I", data, HEADER_SIZE)[0]
        offset = HEADER_SIZE + 20
        fourcc = {71: b"DXT1", 72: b"DXT1", 74: b"DXT3", 75: b"DXT3",
                  77: b"DXT5", 78: b"DXT5", 80: b"ATI2", 83: b"ATI2"}.get(dxgi, b"")

    if width <= 0 or height <= 0 or width > 32768 or height > 32768:
        raise DDSError("DDS 尺寸异常")

    out = bytearray(width * height * 4)

    if fourcc in (b"DXT1", b"DXT2", b"DXT3", b"DXT4", b"DXT5"):
        block_size = 8 if fourcc == b"DXT1" else 16
        bw = (width + 3) // 4
        bh = (height + 3) // 4
        need = offset + bw * bh * block_size
        if len(data) < need:
            raise DDSError("DXT 数据被截断")
        decode = {b"DXT1": _decode_dxt1, b"DXT2": _decode_dxt3, b"DXT3": _decode_dxt3,
                  b"DXT4": _decode_dxt5, b"DXT5": _decode_dxt5}[fourcc]
        p = offset
        for by in range(bh):
            for bx in range(bw):
                decode(data[p:p + block_size], out, width, height,
                       bx * 4, by * 4, width)
                p += block_size
        return width, height, bytes(out)

    if bitcount in (24, 32):
        bpp = bitcount // 8
        need = offset + width * height * bpp
        if len(data) < need:
            raise DDSError("未压缩像素数据被截断")
        # 依据掩码判断通道顺序（多数 DDS 为 BGRA）
        order = _mask_order(rmask, gmask, bmask, amask)
        p = offset
        for y in range(height):
            row = (y * width) * 4
            for x in range(width):
                px = data[p:p + bpp]
                p += bpp
                o = row + x * 4
                if bpp == 4:
                    ch = [px[0], px[1], px[2], px[3]]
                else:
                    ch = [px[0], px[1], px[2], 255]
                if order == "bgra":
                    out[o:o + 4] = bytes((ch[2], ch[1], ch[0], ch[3]))
                else:
                    out[o:o + 4] = bytes((ch[0], ch[1], ch[2], ch[3]))
        return width, height, bytes(out)

    raise DDSError("暂不支持的 DDS 像素格式")


def _mask_order(rmask: int, gmask: int, bmask: int, amask: int) -> str:
    # 简化：若红色掩码位于最低字节则视为 BGRA 存储顺序
    if rmask and rmask < 0x100:
        return "bgra"
    return "rgba"


def downscale_rgba(width: int, height: int, rgba: bytes, max_w: int, max_h: int) -> tuple[int, int, bytes]:
    if width <= max_w and height <= max_h:
        return width, height, rgba
    scale = min(max_w / width, max_h / height)
    nw = max(1, int(width * scale))
    nh = max(1, int(height * scale))
    if array.array("I").itemsize != 4:
        # 极少见平台：退回逐像素拷贝
        out = bytearray(nw * nh * 4)
        for y in range(nh):
            sy = min(height - 1, int(y / scale))
            src_row = sy * width * 4
            dst_row = y * nw * 4
            for x in range(nw):
                sx = min(width - 1, int(x / scale))
                so = src_row + sx * 4
                do = dst_row + x * 4
                out[do:do + 4] = rgba[so:so + 4]
        return nw, nh, bytes(out)
    # 把 RGBA 当作 32 位整数搬运：比逐通道切片快约 3~4 倍。
    xs = [min(width - 1, int(x / scale)) for x in range(nw)]
    src = array.array("I")
    src.frombytes(rgba)
    dst = array.array("I")
    for y in range(nh):
        sy = min(height - 1, int(y / scale))
        base = sy * width
        dst.extend([src[base + sx] for sx in xs])
    return nw, nh, dst.tobytes()
