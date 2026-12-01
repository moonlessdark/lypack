"""生成演示数据：一个 .package 示例包 + 一个可试用的 res 目录。

运行：
    python tools/make_demo.py
生成：
    demo/demo.package
    demo_res/{ini.package,obj_char.package,...}
"""

from __future__ import annotations

import math
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ly.core.pck import WriteEntry, write_package  # noqa: E402


def make_dxt1_dds(w: int, h: int) -> bytes:
    """生成一张 DXT1 渐变色 DDS，用于预览测试。"""
    header = bytearray(128)
    header[0:4] = b"DDS "
    struct.pack_into("<I", header, 4, 124)
    flags = 0x1 | 0x2 | 0x4 | 0x1000 | 0x80000
    struct.pack_into("<I", header, 8, flags)
    struct.pack_into("<I", header, 12, h)
    struct.pack_into("<I", header, 16, w)
    struct.pack_into("<I", header, 20, max(1, w * h // 2))
    struct.pack_into("<I", header, 28, 1)
    struct.pack_into("<I", header, 76, 32)
    struct.pack_into("<I", header, 80, 0x4)
    header[84:88] = b"DXT1"
    struct.pack_into("<I", header, 108, 0x1000)

    blocks = bytearray()
    for by in range((h + 3) // 4):
        for bx in range((w + 3) // 4):
            cx = bx * 4 + 2
            cy = by * 4 + 2
            r = int(40 + 180 * cx / max(1, w))
            g = int(60 + 160 * cy / max(1, h))
            b = int(180 - 120 * cx / max(1, w))
            rgb = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
            blocks += struct.pack("<HHI", rgb, rgb, 0)
    return bytes(header) + bytes(blocks)


README = """九阴真经资源包演示
====================
这是一个由 Python 重构版工具生成的示例资源包。
包含文本、二进制、DDS 贴图与中文路径，用于测试解包 / 打包 / 预览。
"""

STRINGNAME = """[QingYiShan]
Name=青衫
QName=QingYiShan
Text=青衫
[FeiXue]
Name=飞雪
QName=FeiXue
Text=飞雪
"""

EQUIPMENT = """[QingYiShan]
Name=青衫
QName=QingYiShan
ArtPack=res\\obj\\char\\g_qingyi\\g_qingyi.xmod
EquipType=Cloth
Photo=res\\obj\\char\\g_qingyi\\g_qingyi_icon.dds
NeedSex=Female
[FeiXue]
Name=飞雪
QName=FeiXue
ArtPack=res\\obj\\char\\g_feixue\\g_feixue.xmod
EquipType=Cloth
Photo=res\\obj\\char\\g_feixue\\g_feixue_icon.dds
NeedSex=Female
"""

ITEMART = """[QingYiShan]
Name=青衫
ArtPack=res\\obj\\char\\g_qingyi\\g_qingyi.xmod
FemaleModel=res\\obj\\char\\g_qingyi\\g_qingyi.xmod
FemalePhoto=res\\obj\\char\\g_qingyi\\g_qingyi_icon.dds
[FeiXue]
Name=飞雪
ArtPack=res\\obj\\char\\g_feixue\\g_feixue.xmod
FemaleModel=res\\obj\\char\\g_feixue\\g_feixue.xmod
FemalePhoto=res\\obj\\char\\g_feixue\\g_feixue_icon.dds
"""

CARD = """[Card_QingYiShan]
Name=青衫
QName=QingYiShan
EquipType=Cloth
"""


def build_demo_package(path: Path) -> None:
    entries = [
        WriteEntry(r"res\readme.txt", README.encode("utf-8")),
        WriteEntry(r"res\text\chineses\stringname.idres", STRINGNAME.encode("gbk")),
        WriteEntry(r"res\share\item\equipment.ini", EQUIPMENT.encode("gbk")),
        WriteEntry(r"res\share\item\itemartstatic.ini", ITEMART.encode("gbk")),
        WriteEntry(r"res\share\rule\card.ini", CARD.encode("gbk")),
        WriteEntry(r"res\demo\logo.dds", make_dxt1_dds(96, 96)),
        WriteEntry(r"res\demo\data.bin", bytes(range(256)) * 8),
        WriteEntry(r"res\中文\说明.txt", "中文路径测试。".encode("gbk")),
    ]
    write_package(path, entries)


def build_demo_res(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    ini_entries = [
        WriteEntry(r"res\text\chineses\stringname.idres", STRINGNAME.encode("gbk")),
        WriteEntry(r"res\share\item\equipment.ini", EQUIPMENT.encode("gbk")),
        WriteEntry(r"res\share\item\itemartstatic.ini", ITEMART.encode("gbk")),
        WriteEntry(r"res\share\rule\card.ini", CARD.encode("gbk")),
    ]
    write_package(root / "ini.package", ini_entries)

    obj_entries = [
        WriteEntry(r"res\obj\char\g_qingyi\g_qingyi.xmod", b"XMOD-QINGYI" + b"\x00" * 100),
        WriteEntry(r"res\obj\char\g_qingyi\g_qingyi_icon.dds", make_dxt1_dds(96, 96)),
        WriteEntry(r"res\obj\char\g_feixue\g_feixue.xmod", b"XMOD-FEIXUE" + b"\x01" * 100),
        WriteEntry(r"res\obj\char\g_feixue\g_feixue_icon.dds", make_dxt1_dds(96, 96)),
    ]
    write_package(root / "obj_char.package", obj_entries)


def main() -> None:
    base = Path(__file__).resolve().parents[1]
    demo = base / "demo"
    demo.mkdir(exist_ok=True)
    build_demo_package(demo / "demo.package")
    build_demo_res(demo / "demo_res")
    print("已生成：")
    print(" ", demo / "demo.package")
    print(" ", demo / "demo_res")


if __name__ == "__main__":
    main()
