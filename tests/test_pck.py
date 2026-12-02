"""PCK0 读写闭环自测（无第三方依赖）。

运行：python tests/test_pck.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import zlib
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ly.core.pck import (
    PckPackage,
    WriteEntry,
    collect_folder,
    datetime_to_timestamp,
    extract_all,
    read_ly_config,
    write_package,
)


def make_entries():
    return [
        WriteEntry(r"res\readme.txt", "你好，九阴真经。\n".encode("utf-8"),
                   datetime_to_timestamp(datetime(2013, 3, 1, 12, 0, 0))),
        WriteEntry(r"res\models\g_test\g_test.xmod", bytes(range(256)) * 40,
                   datetime_to_timestamp(datetime(2012, 12, 24, 8, 30, 15))),
        WriteEntry(r"res\textures\g_test_d.dds", b"DDS " + b"\x00" * 124 + b"\x11" * 1024),
        WriteEntry(r"res\empty.bin", b""),
        WriteEntry(r"res\中文目录\说明.txt", "中文名称测试".encode("gbk")),
    ]


def test_roundtrip(tmp: Path) -> None:
    pkg_path = tmp / "测试.package"
    entries = make_entries()
    size = write_package(pkg_path, entries)
    assert pkg_path.is_file() and size == pkg_path.stat().st_size

    with PckPackage.open(pkg_path) as pkg:
        assert pkg.count == len(entries), pkg.count
        assert pkg.version == 0x0F, pkg.version
        assert pkg.flags == 0 and not pkg.encrypted_index
        assert pkg.header_size == 19 + sum(28 + len(e.name_bytes()) for e in entries)
        for i, (e, orig) in enumerate(zip(pkg.entries, entries)):
            assert e.raw_name == orig.name_bytes(), (e.raw_name, orig.name_bytes())
            assert e.size == len(orig.data)
            assert e.packed_size > 0
            assert pkg.read_entry(e) == orig.data, f"数据不一致: {e.name}"
            if orig.time_raw:
                assert e.time_raw == orig.time_raw
        # 中文名
        assert any("中文目录" in e.name for e in pkg.entries)
        # 文件末尾不越界
        assert pkg.file_size == size

    # 解包
    out = tmp / "测试.package.files"
    files = extract_all(PckPackage.open(pkg_path), out)
    assert len(files) == len(entries)
    assert (out / "res" / "readme.txt").read_bytes() == entries[0].data
    assert (out / "res" / "中文目录" / "说明.txt").read_bytes() == entries[4].data
    assert (tmp / "测试.package.files" / "测试.package.BAK").is_file()
    lys = read_ly_config(out / "配置.LYS")
    assert any("res/readme.txt" in k or "res\\readme.txt" in k for k in lys), lys

    # 重新打包（模拟“打包文件夹”）
    items = collect_folder(out)
    items = [(n, d) for n, d in items if not n.endswith(".BAK") and not n.endswith("配置.LYS")]
    entries2 = [WriteEntry(n.replace("/", "\\"), d) for n, d in items]
    pkg2_path = tmp / "重打包.package"
    write_package(pkg2_path, entries2)
    with PckPackage.open(pkg2_path) as pkg2:
        assert pkg2.count == len(entries2)
        for e in pkg2.entries:
            assert pkg2.read_entry(e) is not None

    # 原始包与重打包包条目集合一致
    with PckPackage.open(pkg_path) as p:
        names1 = {e.name.replace("\\", "/") for e in p.entries}
    with PckPackage.open(pkg2_path) as p:
        names2 = {e.name.replace("\\", "/") for e in p.entries}
    assert names1 == names2, (names1 ^ names2)
    print("roundtrip OK:", pkg_path, size, "bytes")


def test_corrupt(tmp: Path) -> None:
    bad = tmp / "bad.package"
    bad.write_bytes(b"NOPE" + b"\x00" * 100)
    try:
        PckPackage.open(bad)
    except Exception as exc:  # noqa: BLE001
        print("corrupt detected OK:", exc)
    else:
        raise AssertionError("应识别非法文件头")

    trunc = tmp / "trunc.package"
    good = tmp / "good.package"
    write_package(good, make_entries())
    data = good.read_bytes()
    trunc.write_bytes(data[:40])
    try:
        PckPackage.open(trunc)
    except Exception as exc:  # noqa: BLE001
        print("truncated detected OK:", exc)
    else:
        raise AssertionError("应识别截断文件")


def test_rewrite_package(tmp: Path) -> None:
    """增量写回：只替换指定条目，其余条目内容必须保持不变。"""
    from ly.core.pck import rewrite_package

    pkg_path = tmp / "rewrite.package"
    entries = make_entries()
    write_package(pkg_path, entries)
    pkg = PckPackage.open(pkg_path)
    target = next(e for e in pkg.entries if e.name.endswith("g_test.xmod"))
    neighbor = pkg.entries[target.index + 1]
    neighbor_data = pkg.read_entry(neighbor)
    new_data = b"REWRITTEN" + bytes(2048)
    rewrite_package(pkg, {target.index: new_data}, before_replace=pkg.close)

    with PckPackage.open(pkg_path) as updated:
        assert updated.version == 0x0F and updated.flags == 0
        got = updated.read_entry(updated.entries[target.index])
        assert got == new_data
        assert updated.read_entry(updated.entries[neighbor.index]) == neighbor_data
    print("rewrite package OK")


def test_compression_smaller(tmp: Path) -> None:
    # 高重复数据应当被压缩
    pkg = tmp / "c.package"
    payload = b"AAAA" * 100000
    write_package(pkg, [WriteEntry("a.bin", payload)])
    with PckPackage.open(pkg) as p:
        e = p.entries[0]
        assert e.packed_size < len(payload) / 10
        assert p.read_entry(e) == payload
    print("compression OK:", e.packed_size, "of", len(payload))


def test_lazy_loader_and_replace(tmp: Path) -> None:
    """模拟“另存为到原文件”：读取时保持 mmap，替换前关闭。"""
    pkg_path = tmp / "lazy.package"
    write_package(pkg_path, [WriteEntry("a.txt", b"AAA" * 1000)])
    pkg = PckPackage.open(pkg_path)
    entries = [WriteEntry(e.raw_name, None, e.time_raw, e.reserved,
                          loader=lambda e=e: pkg.read_entry(e))
               for e in pkg.entries]
    entries.append(WriteEntry("b.txt", b"BBB"))
    write_package(pkg_path, entries, before_replace=pkg.close)
    with PckPackage.open(pkg_path) as p:
        assert {e.name for e in p.entries} == {"a.txt", "b.txt"}
        assert p.read_by_name("a.txt") == b"AAA" * 1000
        assert p.read_by_name("b.txt") == b"BBB"
    print("lazy loader + in-place replace OK")


def test_progress_stages(tmp: Path) -> None:
    """保存 / 解包要在长时间 IO 阶段给出 stage，供界面切换成流动进度。"""
    pkg_path = tmp / "stage.package"
    entries = make_entries()
    stages: list[str] = []
    events: list[tuple[int, int]] = []

    def on_progress(done: int, total: int, _message: str) -> None:
        events.append((done, total))

    write_package(pkg_path, entries, progress=on_progress, stage=stages.append)
    assert events and all(0 <= d <= t for d, t in events)
    assert events[-1] == (len(entries), len(entries))
    assert any("索引" in s for s in stages), stages

    out = tmp / "stage.package.files"
    stages2: list[str] = []
    events2: list[tuple[int, int]] = []
    extract_all(PckPackage.open(pkg_path), out,
                progress=lambda d, t, _m: events2.append((d, t)),
                stage=stages2.append)
    assert events2 and events2[-1] == (len(entries), len(entries))
    assert stages2 and "备份" in stages2[-1], stages2
    print("progress stages OK")


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        test_roundtrip(tmp)
        test_corrupt(tmp)
        test_rewrite_package(tmp)
        test_compression_smaller(tmp)
        test_lazy_loader_and_replace(tmp)
        test_progress_stages(tmp)
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    main()
