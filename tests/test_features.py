"""功能自测：DDS 解码、换装流程（基于 tools/make_demo.py 生成的数据）。

运行：python tests/test_features.py
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# 测试缓存 / 备份元数据写到临时目录，避免污染真实用户目录。
_CACHE_TMP = tempfile.mkdtemp(prefix="lypack_test_cache_")
_META_TMP = tempfile.mkdtemp(prefix="lypack_test_meta_")
os.environ["LYPACK_CACHE_DIR"] = _CACHE_TMP
os.environ["LYPACK_META_DIR"] = _META_TMP

from ly.core import (appearance, backup, backupmeta, effectplan,
                     iniedit, overlay, recover, styleplan, swapper,
                     transaction)  # noqa: E402
from ly.core import catalog as catalog_mod  # noqa: E402
from ly.core.config import Config  # noqa: E402
from ly.core.dds import decode_dds  # noqa: E402
from ly.core.history import SwapHistory, SwapRecord  # noqa: E402
from ly.core.pck import PckPackage, WriteEntry, write_package  # noqa: E402
from ly.core.modelplan import plan_model_pair  # noqa: E402
from ly.core.respaths import (clear_asset_index, decode_text, find_asset_exact,
                              read_asset, resolve_model_path)  # noqa: E402

DEMO_RES = ROOT / "demo" / "demo_res"


def test_dds() -> None:
    with PckPackage.open(DEMO_RES / "obj_char.package") as pkg:
        entry = next(e for e in pkg.entries if e.name.endswith(".dds"))
        data = pkg.read_entry(entry)
    w, h, rgba = decode_dds(data)
    assert (w, h) == (96, 96), (w, h)
    assert len(rgba) == w * h * 4
    # 左上与右下颜色不同（渐变色贴图）
    assert rgba[0:3] != rgba[(h - 1) * w * 4 + (w - 1) * 4:(h - 1) * w * 4 + (w - 1) * 4 + 3]
    print("DDS decode OK:", w, h)


def test_dds_odd_size() -> None:
    """非 4 的倍数尺寸：DXT 块不能写出图像范围（旧实现会越界扩展 bytearray）。"""
    import struct

    def make(fmt: bytes, w: int, h: int) -> bytes:
        header = bytearray(128)
        header[0:4] = b"DDS "
        struct.pack_into("<I", header, 4, 124)
        struct.pack_into("<I", header, 8, 0x1 | 0x2 | 0x4 | 0x1000 | 0x80000)
        struct.pack_into("<II", header, 12, h, w)
        struct.pack_into("<I", header, 76, 32)
        struct.pack_into("<I", header, 80, 0x4)
        header[84:88] = fmt
        size = 8 if fmt == b"DXT1" else 16
        return bytes(header) + b"\x00" * (((w + 3) // 4) * ((h + 3) // 4) * size)

    for fmt in (b"DXT1", b"DXT5"):
        for w, h in ((6, 5), (17, 13), (1, 1)):
            ww, hh, rgba = decode_dds(make(fmt, w, h))
            assert (ww, hh) == (w, h), (fmt, w, h, ww, hh)
            assert len(rgba) == w * h * 4, (fmt, w, h, len(rgba))
    print("DDS odd size OK")


def test_dds_preview() -> None:
    """DDS 预览统一走缓存目录；有 Pillow 时使用原生 DXT 解码。"""
    from ly.core.imaging import build_preview_bytes

    with PckPackage.open(DEMO_RES / "obj_char.package") as pkg:
        entry = next(e for e in pkg.entries if e.name.endswith(".dds"))
        data = pkg.read_entry(entry)
    preview = build_preview_bytes(data, ".dds")
    assert preview.path is not None and preview.path.is_file(), preview.error
    assert (preview.width, preview.height) == (96, 96), preview
    print("DDS preview OK")


def test_index_cache_and_direct_read() -> None:
    """索引缓存 + 偏移直读：缓存命中时不需要重新打开 / 解析整个包。"""
    from unittest.mock import patch

    from ly.core import respaths
    from ly.core.cache import cache_root

    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        shutil.copytree(DEMO_RES, res)
        clear_asset_index(res)
        with PckPackage.open(res / "obj_char.package") as pkg:
            entry = next(e for e in pkg.entries if e.name.endswith(".dds"))
            name, data = entry.name, pkg.read_entry(entry)

        hit = find_asset_exact(res, name)
        assert hit is not None and len(hit) == 4, hit
        assert read_asset(res, name) == data
        assert any((cache_root() / "index").glob("*.cache")), "应写入单包索引缓存"

        clear_asset_index(res)
        with patch.object(respaths.PckPackage, "open",
                          side_effect=AssertionError("缓存命中时不应重开包")):
            assert read_asset(res, name) == data
        print("index cache + direct read OK")


def test_catalog_cache() -> None:
    """第二次加载目录应命中 PckData / Catalog 缓存，不再解析 ini。"""
    from unittest.mock import patch

    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        shutil.copytree(DEMO_RES, res)
        clear_asset_index(res)
        first = swapper.load_catalog(res)
        labels = [it.label for it in first.items]

        with patch.object(catalog_mod, "parse_ini",
                          side_effect=AssertionError("目录缓存命中时不应重解析")):
            second = swapper.load_catalog(res)
        assert [it.label for it in second.items] == labels
        print("catalog cache OK")


def test_swap() -> None:
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        shutil.copytree(DEMO_RES, res)
        cat = swapper.load_catalog(res)
        assert len(cat.items) == 2, [i.label for i in cat.items]
        src = cat.find("青衫")
        dst = cat.find("飞雪")
        assert src and dst, [i.label for i in cat.items]
        original_bytes = (res / "obj_char.package").read_bytes()
        plan = swapper.plan_swap(cat, src, dst)
        captured = {}
        n, log = swapper.apply_swap(
            cat, plan, on_backup=lambda p: captured.__setitem__("bak", p),
            write_mode="file")
        assert n >= 2, log
        assert captured["bak"].name.endswith(".orig_bak")
        assert captured["bak"].read_bytes() == original_bytes
        assert not list(res.glob("obj_char.package.bak_*")), \
            "新策略不再生成滚动快照"
        orig = res / "obj_char.package.orig_bak"
        assert orig.is_file(), "应创建原始备份"
        assert orig.read_bytes() == original_bytes
        assert backupmeta.state(res / "obj_char.package") == "ok"
        with PckPackage.open(res / "obj_char.package") as pkg:
            e = next(e for e in pkg.entries if e.name.endswith("g_qingyi.xmod"))
            assert pkg.read_entry(e).startswith(b"XMOD-FEIXUE")

        # 再次替换：仍然不生成滚动快照，原始备份保持不变
        plan2 = swapper.plan_swap(cat, dst, src)
        n2, log2 = swapper.apply_swap(cat, plan2, write_mode="file")
        assert n2 >= 2, log2
        assert not list(res.glob("obj_char.package.bak_*"))
        assert orig.read_bytes() == original_bytes
        print("swap OK:", n, "replacements")


def test_batch_swap() -> None:
    """一次应用两组修改：一次备份、一次写入，且两组都生效。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        shutil.copytree(DEMO_RES, res)
        cat = swapper.load_catalog(res)
        src = cat.find("青衫")
        dst = cat.find("飞雪")
        assert src and dst
        original_bytes = (res / "obj_char.package").read_bytes()

        # 同时把两件外观对调，目标条目互不重叠，不应冲突
        batch = swapper.plan_batch(cat, [(src, dst), (dst, src)])
        assert not batch.conflicts, batch.conflicts
        assert len(batch.plans) == 2
        captured = {}
        applied, log = swapper.apply_batch(
            cat, batch, on_backup=lambda p: captured.__setitem__("bak", p),
            write_mode="file")
        assert len(applied) == 2, log
        assert sum(n for _plan, n in applied) >= 4, log

        # 新策略只保留一份原始备份，不再生成滚动快照
        assert not list(res.glob("obj_char.package.bak_*"))
        assert captured["bak"].name.endswith(".orig_bak")
        assert captured["bak"].read_bytes() == original_bytes
        assert (res / "obj_char.package.orig_bak").read_bytes() == original_bytes

        with PckPackage.open(res / "obj_char.package") as pkg:
            qingyi = next(e for e in pkg.entries
                          if e.name.endswith("g_qingyi.xmod"))
            feixue = next(e for e in pkg.entries
                          if e.name.endswith("g_feixue.xmod"))
            assert pkg.read_entry(qingyi).startswith(b"XMOD-FEIXUE")
            assert pkg.read_entry(feixue).startswith(b"XMOD-QINGYI")
        print("batch swap OK:", sum(n for _plan, n in applied), "replacements")


def _write_overlay_demo_ini(res: Path) -> Path:
    """给演示目录补一个最小 packages.ini，模拟真实客户端加载顺序。"""
    ini = res.parent / "bin64" / "packages.ini"
    ini.parent.mkdir(parents=True, exist_ok=True)
    ini.write_text(
        "[obj_char]\nFile=res\\obj_char.package\n\n"
        "[obj_char_g]\nFile=res\\obj_char_g.package\n\n"
        "[share]\nFile=res\\share.package\n",
        encoding="utf-8")
    return ini


def test_overlay_swap_and_restore() -> None:
    """优先加载覆盖层：原始包不动，恢复只删覆盖条目。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        shutil.copytree(DEMO_RES, res)
        ini = _write_overlay_demo_ini(res)
        clear_asset_index(res)
        cat = swapper.load_catalog(res)
        src, dst = cat.find("青衫"), cat.find("飞雪")
        assert src and dst
        original = (res / "obj_char.package").read_bytes()

        batch = swapper.plan_batch(cat, [(src, dst)])
        applied, log = swapper.apply_batch(cat, batch)
        assert applied, log
        plan, count = applied[0]
        assert count >= 2, log
        assert plan.mode == swapper.MODE_OVERLAY

        # 原始包、原始备份都不应出现
        assert (res / "obj_char.package").read_bytes() == original
        assert not (res / "obj_char.package.orig_bak").exists()
        assert (res / overlay.PACKAGE_NAME).is_file()
        assert overlay.package_order(res)[0].name == overlay.PACKAGE_NAME
        ini_text = ini.read_text(encoding="utf-8")
        assert "[lypack_override]" in ini_text
        assert ini_text.index("[lypack_override]") < ini_text.index("[obj_char]")
        assert (ini.parent / ("packages.ini" + overlay.BACKUP_SUFFIX)).is_file()

        dst_path = next(d for d, _s in plan.replacements
                        if d.lower().endswith("g_qingyi.xmod"))
        assert read_asset(res, dst_path).startswith(b"XMOD-FEIXUE")

        hist = SwapHistory(Config(Path(td) / "config.json"))
        records = hist.add_batch(
            res, [(plan.original, plan.target, count, plan.replacements)],
            packages=[p.name for p in plan.packages])
        result = recover.restore_record_in_res(
            res, records[0], keep_records=[])
        assert result.restored, result
        assert not (res / overlay.PACKAGE_NAME).exists()
        assert "[lypack_override]" not in ini.read_text(encoding="utf-8")
        assert not (ini.parent / ("packages.ini" + overlay.BACKUP_SUFFIX)).exists()
        assert (res / "obj_char.package").read_bytes() == original
        assert read_asset(res, dst_path).startswith(b"XMOD-QINGYI")
        print("overlay swap/restore OK:", count, "files")


def test_overlay_restore_keeps_other_records() -> None:
    """恢复一条覆盖层记录时，不能删除其他记录仍在使用的文件。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        shutil.copytree(DEMO_RES, res)
        _write_overlay_demo_ini(res)
        clear_asset_index(res)
        cat = swapper.load_catalog(res)
        src, dst = cat.find("青衫"), cat.find("飞雪")
        assert src and dst
        batch = swapper.plan_batch(cat, [(src, dst), (dst, src)])
        assert not batch.conflicts, batch.conflicts
        applied, _log = swapper.apply_batch(cat, batch)
        assert len(applied) == 2

        hist = SwapHistory(Config(Path(td) / "config.json"))
        entries = [(plan.original, plan.target, n, plan.replacements)
                   for plan, n in applied]
        recs = hist.add_batch(res, entries)
        first, second = recs
        result = recover.restore_record_in_res(
            res, first, keep_records=[second])
        assert result.restored
        remaining = overlay.read_entries(res)
        assert remaining
        second_names = {d.replace("/", "\\").lower()
                        for d, _s in second.replacements}
        assert second_names <= set(remaining)
        first_names = {d.replace("/", "\\").lower()
                       for d, _s in first.replacements}
        assert not (first_names - second_names) & set(remaining)
        print("overlay keep-other OK:", len(remaining), "files")


def test_overlay_style_lines_merge() -> None:
    """不同外观记录改同一动作表的不同行时，应能叠加写入并逐条恢复。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        path = appearance.SKILL_ACTION_LIST_PATH
        original = (
            "[action_list]\n"
            "CS_a=skill_actionshow,CS_a\n"
            "CS_b=skill_actionshow,CS_b\n"
        ).encode("ascii")
        write_package(res / "share.package", [WriteEntry(path, original)])
        _write_overlay_demo_ini(res)
        clear_asset_index(res)
        cat = catalog_mod.Catalog(res_dir=res, items=[], data_dir=res)

        def make_plan(style: str, payload: bytes, patch: dict) -> swapper.SwapPlan:
            return swapper.SwapPlan(
                package=res / "share.package",
                replacements=[(path, f"style:{style}")],
                payloads={swapper.norm_rel(path): payload},
                effect_patches=[patch],
                effect_mode=swapper.style_mode(style))

        def apply(plan: swapper.SwapPlan) -> None:
            batch = swapper.BatchPlan(package=plan.package, plans=[plan])
            applied, log = swapper.apply_batch(cat, batch)
            assert len(applied) == 1, log

        line_a = "CS_a=skill_actionshow,CS_a"
        patch_a = {"path": path, "style": "1",
                   "originals": {"action_list|cs_a": line_a}}
        payload_a = original.replace(
            line_a.encode(), b"CS_a=skill_actionshow,fwz_CS_a")
        apply(make_plan("1", payload_a, patch_a))

        # 第二条记录基于当前覆盖层内容生成：只能改 CS_b，不能丢 CS_a。
        current = read_asset(res, path)
        line_b = "CS_b=skill_actionshow,CS_b"
        assert line_b.encode() in current
        patch_b = {"path": path, "style": "2",
                   "originals": {"action_list|cs_b": line_b}}
        payload_b = current.replace(
            line_b.encode(), b"CS_b=skill_actionshow,fwz_CS_b")
        apply(make_plan("2", payload_b, patch_b))

        merged = read_asset(res, path)
        assert b"CS_a=skill_actionshow,fwz_CS_a" in merged
        assert b"CS_b=skill_actionshow,fwz_CS_b" in merged

        rec_a = SwapRecord(
            source_key="a", source_label="甲",
            replacements=[(path, "style:1")],
            effect_patches=[patch_a], mode=overlay.MODE)
        rec_b = SwapRecord(
            source_key="b", source_label="乙",
            replacements=[(path, "style:2")],
            effect_patches=[patch_b], mode=overlay.MODE)

        # 两条记录都改到 action_list|cs_a 时必须拒绝，避免互相覆盖。
        rec_overlap = SwapRecord(
            source_key="c", source_label="丙",
            replacements=[(path, "style:3")],
            effect_patches=[{"path": path, "style": "3",
                             "originals": {"action_list|cs_a": line_a}}],
            mode=overlay.MODE)
        try:
            recover.restore_record_in_res(
                res, rec_overlap, keep_records=[rec_a, rec_b])
        except recover.RecoverError as exc:
            assert "仍被其他换装记录占用" in str(exc), exc
        else:
            raise AssertionError("同一动作行被多条记录占用时应拒绝恢复")

        # 恢复甲：只回滚 CS_a，乙的 CS_b 保持外观动作。
        result = recover.restore_record_in_res(
            res, rec_a, keep_records=[rec_b])
        assert result.restored
        text = read_asset(res, path).decode("ascii")
        assert "CS_a=skill_actionshow,CS_a" in text
        assert "CS_b=skill_actionshow,fwz_CS_b" in text

        # 恢复乙：最后一个占用者，直接删除覆盖条目回到原始资源。
        result = recover.restore_record_in_res(res, rec_b, keep_records=[])
        assert result.restored
        assert not overlay.overlay_path(res).exists()
        assert read_asset(res, path) == original
        print("overlay style line merge/restore OK")


def test_model_role_mapping() -> None:
    """真实客户端的 _d/_n/_s 与旧版 base/s/_h 命名要能按角色互相对上。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        dest = r"res\obj\char\g_old\g_old.xmod"
        source = r"res\obj\char\g_new\g_new.xmod"
        entries = [
            WriteEntry(r"res\obj\char\g_old\g_old.xmod", b"OLD-XMOD"),
            WriteEntry(r"res\obj\char\g_old\g_old.dds", b"OLD-DIFFUSE"),
            WriteEntry(r"res\obj\char\g_old\g_old_h.dds", b"OLD-NORMAL"),
            WriteEntry(r"res\obj\char\g_old\g_olds.dds", b"OLD-SPECULAR"),
            WriteEntry(r"res\obj\char\g_old\g_old.mtl",
                       b"[g_old]\nDiffuseMap=g_old.dds\n"
                       b"BumpMap=g_old_h.dds\nSpecularMap=g_olds.dds\n"),
            WriteEntry(r"res\obj\char\g_new\g_new.xmod", b"NEW-XMOD"),
            WriteEntry(r"res\obj\char\g_new\g_new_d.dds", b"NEW-DIFFUSE"),
            WriteEntry(r"res\obj\char\g_new\g_new_n.dds", b"NEW-NORMAL"),
            WriteEntry(r"res\obj\char\g_new\g_new_s.dds", b"NEW-SPECULAR"),
            WriteEntry(r"res\obj\char\g_new\g_new.mtl",
                       b"[g_new]\nDiffuseMap=g_new_d.dds\n"
                       b"BumpMap=g_new_n.dds\nSpecularMap=g_new_s.dds\n"),
        ]
        write_package(res / "obj_char_g.package", entries)
        old = swapper.ArtItem(
            key="old", name="旧", sex="1", female_model=dest, model=dest,
            parts=[swapper.ModelPart("Cloth", "", dest)])
        new = swapper.ArtItem(
            key="new", name="新", sex="1", female_model=source, model=source,
            parts=[swapper.ModelPart("Cloth", "", source)])
        cat = swapper.Catalog(res_dir=res, items=[old, new], data_dir=res)
        plan = swapper.plan_swap(cat, old, new, gender="female")
        mapping = {dst: src for dst, src in plan.replacements}
        assert mapping[dest] == source
        assert mapping[dest[:-5] + ".dds"] == source[:-5] + "_d.dds"
        assert mapping[dest[:-5] + "_h.dds"] == source[:-5] + "_n.dds"
        assert mapping[dest[:-5] + "s.dds"] == source[:-5] + "_s.dds"
        assert mapping[dest[:-5] + ".mtl"] == source[:-5] + ".mtl"
        mtl_key = (dest[:-5] + ".mtl").lower()
        mtl = plan.payloads[mtl_key]
        assert b"DiffuseMap=g_old.dds" in mtl, mtl
        assert b"BumpMap=g_old_h.dds" in mtl, mtl
        assert b"SpecularMap=g_olds.dds" in mtl, mtl
        assert b"g_new_d" not in mtl and b"g_new_n" not in mtl and b"g_new_s" not in mtl, mtl

        batch = swapper.plan_batch(cat, [(old, new)], gender="female")
        applied, log = swapper.apply_batch(cat, batch, write_mode="file")
        assert applied and applied[0][1] == 5, log
        with PckPackage.open(res / "obj_char_g.package") as pkg:
            data = {e.name: pkg.read_entry(e) for e in pkg.entries}
        assert data[dest] == b"NEW-XMOD"
        assert data[dest[:-5] + ".dds"] == b"NEW-DIFFUSE"
        assert data[dest[:-5] + "_h.dds"] == b"NEW-NORMAL"
        assert data[dest[:-5] + "s.dds"] == b"NEW-SPECULAR"
        assert b"DiffuseMap=g_old.dds" in data[dest[:-5] + ".mtl"]
        print("model role mapping OK")


def test_cross_named_textures() -> None:
    """贴图名与模型名不一致（b_card001 -> b_cdcloth001）时也要原地替换并重写 mtl。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        dest = r"res\obj\char\b_card001\b_card001.xmod"
        source = r"res\obj\char\b_card002\b_card002.xmod"

        def tex(dir_name, stem):
            return [
                WriteEntry(rf"res\obj\char\{dir_name}\{stem}_d.dds", b"OLD-D"),
                WriteEntry(rf"res\obj\char\{dir_name}\{stem}_n.dds", b"OLD-N"),
                WriteEntry(rf"res\obj\char\{dir_name}\{stem}_s.dds", b"OLD-S"),
            ]

        write_package(res / "obj_char_b.package", [
            WriteEntry(dest, b"OLD-XMOD"),
            WriteEntry(r"res\obj\char\b_card001\b_card001.mtl",
                       b"[b_card001]\nDiffuseMap=b_CDcloth001_d.dds\n"
                       b"BumpMap=b_CDcloth001_n.dds\n"
                       b"SpecularMap=b_CDcloth001_s.dds\n"),
            *tex("b_card001", "b_cdcloth001"),
            WriteEntry(source, b"NEW-XMOD"),
            WriteEntry(r"res\obj\char\b_card002\b_card002.mtl",
                       b"[standard_1]\nDiffuseMap=b_CDcloth002_d.dds\n"
                       b"BumpMap=b_CDcloth002_n.dds\n"
                       b"SpecularMap=b_CDcloth002_s.dds\n"),
            *tex("b_card002", "b_cdcloth002"),
        ])
        plan = plan_model_pair(res, dest, source, kind="Cloth")
        assert not plan.unresolved, plan.unresolved
        assert not plan.additions, plan.additions
        mapping = {dst.lower(): src.lower() for dst, src in plan.replacements}
        assert mapping[dest.lower()] == source.lower()
        for suffix in ("d", "n", "s"):
            dst = rf"res\obj\char\b_card001\b_cdcloth001_{suffix}.dds".lower()
            src = rf"res\obj\char\b_card002\b_cdcloth002_{suffix}.dds".lower()
            assert mapping[dst] == src, mapping
        mtl = plan.payloads[r"res\obj\char\b_card001\b_card001.mtl".lower()]
        assert b"b_cdcloth001_d.dds" in mtl, mtl
        assert b"b_cdcloth001_n.dds" in mtl, mtl
        assert b"b_cdcloth001_s.dds" in mtl, mtl
        assert b"b_CDcloth002" not in mtl, mtl
        print("cross named textures OK")


def test_identity_all_parts() -> None:
    """身份装整身模型：头部材质、_physx 物理文件也要跟着替换。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        dest = r"res\obj\char\b_old\b_old.xmod"
        source = r"res\obj\char\b_new\b_new.xmod"

        def part(dir_name, stem, tag):
            files = [
                WriteEntry(rf"res\obj\char\{dir_name}\{stem}.xmod", tag + b"-XMOD"),
                WriteEntry(rf"res\obj\char\{dir_name}\{stem}_d.dds", tag + b"-D"),
                WriteEntry(rf"res\obj\char\{dir_name}\{stem}_n.dds", tag + b"-N"),
                WriteEntry(rf"res\obj\char\{dir_name}\{stem}_s.dds", tag + b"-S"),
                WriteEntry(rf"res\obj\char\{dir_name}\{stem}.mtl",
                           f"[{stem}]\nDiffuseMap={stem}_d.dds\n"
                           f"BumpMap={stem}_n.dds\nSpecularMap={stem}_s.dds\n"
                           .encode("latin-1")),
                WriteEntry(rf"res\obj\char\{dir_name}\{stem}_h.xmod", tag + b"-H-XMOD"),
                WriteEntry(rf"res\obj\char\{dir_name}\{stem}_h_d.dds", tag + b"-H-D"),
                WriteEntry(rf"res\obj\char\{dir_name}\{stem}_h_n.dds", tag + b"-H-N"),
                WriteEntry(rf"res\obj\char\{dir_name}\{stem}_h_s.dds", tag + b"-H-S"),
                WriteEntry(rf"res\obj\char\{dir_name}\{stem}_h.mtl",
                           f"[{stem}_h]\nDiffuseMap={stem}_h_d.dds\n"
                           f"BumpMap={stem}_h_n.dds\nSpecularMap={stem}_h_s.dds\n"
                           .encode("latin-1")),
                WriteEntry(rf"res\obj\char\{dir_name}\{stem}_physx.xmod", tag + b"-PHYSX"),
                WriteEntry(rf"res\obj\char\{dir_name}\{stem}_physx.chb", tag + b"-CHB"),
                WriteEntry(rf"res\obj\char\{dir_name}\{stem}_physx.cth", tag + b"-CTH"),
            ]
            return files

        write_package(res / "obj_char_b.package",
                      part("b_old", "b_old", b"OLD") + part("b_new", "b_new", b"NEW"))
        plan = plan_model_pair(res, dest, source, kind="Suit")
        assert not plan.unresolved, plan.unresolved
        assert not plan.additions, plan.additions
        mapping = {dst.lower(): src.lower() for dst, src in plan.replacements}
        for suffix in ("", "_h", "_physx"):
            dst = rf"res\obj\char\b_old\b_old{suffix}.xmod".lower()
            src = rf"res\obj\char\b_new\b_new{suffix}.xmod".lower()
            assert mapping[dst] == src, (suffix, mapping)
        for suffix in ("_d", "_n", "_s", "_h_d", "_h_n", "_h_s"):
            dst = rf"res\obj\char\b_old\b_old{suffix}.dds".lower()
            src = rf"res\obj\char\b_new\b_new{suffix}.dds".lower()
            assert mapping[dst] == src, (suffix, mapping)
        for suffix in ("_physx.chb", "_physx.cth"):
            dst = rf"res\obj\char\b_old\b_old{suffix}".lower()
            src = rf"res\obj\char\b_new\b_new{suffix}".lower()
            assert mapping[dst] == src, (suffix, mapping)
        main_mtl = plan.payloads[r"res\obj\char\b_old\b_old.mtl".lower()]
        head_mtl = plan.payloads[r"res\obj\char\b_old\b_old_h.mtl".lower()]
        assert b"b_old_d.dds" in main_mtl and b"b_old_h_d" not in main_mtl, main_mtl
        assert b"b_old_h_d.dds" in head_mtl and b"b_old_d.dds" not in head_mtl, head_mtl
        print("identity all parts OK")


def test_shared_dir_parts() -> None:
    """衣服/头部共用目录时，仅换衣服不能把 _h 头部模型一起换掉。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        dest = r"res\obj\char\b_old\b_old.xmod"
        source = r"res\obj\char\b_new\b_new.xmod"
        write_package(res / "obj_char_b.package", [
            WriteEntry(r"res\obj\char\b_old\b_old.xmod", b"OLD"),
            WriteEntry(r"res\obj\char\b_old\b_old_h.xmod", b"OLD-H"),
            WriteEntry(r"res\obj\char\b_new\b_new.xmod", b"NEW"),
            WriteEntry(r"res\obj\char\b_new\b_new_h.xmod", b"NEW-H"),
        ])
        body = plan_model_pair(res, dest, source, kind="Cloth")
        assert [pair[0] for pair in body.replacements] == [dest]
        head = plan_model_pair(
            res, r"res\obj\char\b_old\b_old_h.xmod",
            r"res\obj\char\b_new\b_new_h.xmod", kind="Hat")
        assert [pair[0] for pair in head.replacements] == [
            r"res\obj\char\b_old\b_old_h.xmod"]
        print("shared dir parts OK")


def test_xmod_texture_names_preserved() -> None:
    """xmod 引用的贴图必须按源文件名补进目标目录，不能改名成旧贴图名。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        dest = r"res\obj\char\g_old\g_old.xmod"
        source = r"res\obj\char\g_new\g_new.xmod"
        write_package(res / "obj_char_g.package", [
            WriteEntry(dest, b"OLD-XMOD"),
            WriteEntry(r"res\obj\char\g_old\g_old_d.dds", b"OLD-TEX"),
            WriteEntry(source, b"g_new_d.dds g_new_n.dds g_new_s.dds"),
            WriteEntry(r"res\obj\char\g_new\g_new_d.dds", b"NEW-D"),
            WriteEntry(r"res\obj\char\g_new\g_new_n.dds", b"NEW-N"),
            WriteEntry(r"res\obj\char\g_new\g_new_s.dds", b"NEW-S"),
        ])
        plan = plan_model_pair(res, dest, source, kind="Cloth")
        assert plan is not None
        replaced = {dst.lower() for dst, _src in plan.replacements}
        added = {dst.lower(): (src.lower(), data)
                 for dst, src, data in plan.additions}
        assert dest.lower() in replaced
        # 不能把新贴图改名成 g_old_d.dds；否则新 xmod 找不到 g_new_d.dds。
        assert r"res\obj\char\g_old\g_old_d.dds".lower() not in replaced
        for name in ("d", "n", "s"):
            key = rf"res\obj\char\g_old\g_new_{name}.dds".lower()
            assert key in added, added
        assert added[r"res\obj\char\g_old\g_new_d.dds".lower()][1] == b"NEW-D"
    print("xmod texture names preserved OK")


def test_xmod_additions_and_restore() -> None:
    """xmod 内部引用的贴图目标目录没有时，要按源文件名补进去；恢复时删掉。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        dest = r"res\obj\weapon\w_old\w_old.xmod"
        source = r"res\obj\weapon\w_new\w_new.xmod"
        entries = [
            WriteEntry(r"res\obj\weapon\w_old\w_old.xmod", b"OLD-XMOD"),
            WriteEntry(r"res\obj\weapon\w_old\w_old.dds", b"OLD-TEX"),
            WriteEntry(r"res\obj\weapon\w_new\w_new.xmod",
                       b"NEW-XMOD w_new_d.dds extra_fx.dds"),
            WriteEntry(r"res\obj\weapon\w_new\w_new_d.dds", b"NEW-TEX"),
            WriteEntry(r"res\obj\weapon\w_new\extra_fx.dds", b"EXTRA-FX"),
        ]
        write_package(res / "obj_weapon.package", entries)
        old = swapper.ArtItem(key="old", name="旧", sex="2", model=dest,
                              male_model=dest, female_model=dest,
                              parts=[swapper.ModelPart("Weapon", dest, dest)])
        new = swapper.ArtItem(key="new", name="新", sex="2", model=source,
                              male_model=source, female_model=source,
                              parts=[swapper.ModelPart("Weapon", source, source)])
        cat = swapper.Catalog(res_dir=res, items=[old, new], data_dir=res)
        plan = swapper.plan_swap(cat, old, new, gender="female")
        added = {dst.lower() for _pkg, dst, _src, _data in plan.additions}
        assert r"res\obj\weapon\w_old\extra_fx.dds".lower() in added, added
        assert r"res\obj\weapon\w_old\w_new_d.dds".lower() in added, added

        batch = swapper.plan_batch(cat, [(old, new)], gender="female")
        applied, log = swapper.apply_batch(cat, batch, write_mode="file")
        assert applied, log
        with PckPackage.open(res / "obj_weapon.package") as pkg:
            names = {e.name.replace("/", "\\").lower(): pkg.read_entry(e)
                     for e in pkg.entries}
        key = r"res\obj\weapon\w_old\extra_fx.dds".lower()
        assert names[key] == b"EXTRA-FX"

        rec = SwapRecord(source_key="old", source_label="旧",
                         replacements=plan.replacements)
        result = recover.restore_record_in_res(res, rec)
        assert result.restored, result
        with PckPackage.open(res / "obj_weapon.package") as pkg:
            names = {e.name.replace("/", "\\").lower() for e in pkg.entries}
        assert key not in names, "恢复时应删除换装追加的贴图"
        print("xmod additions restore OK")


def test_overlay_additions_and_restore() -> None:
    """覆盖层追加贴图：原始包不动，恢复时把追加项一起删掉。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        dest = r"res\obj\weapon\w_old\w_old.xmod"
        source = r"res\obj\weapon\w_new\w_new.xmod"
        entries = [
            WriteEntry(r"res\obj\weapon\w_old\w_old.xmod", b"OLD-XMOD"),
            WriteEntry(r"res\obj\weapon\w_old\w_old.dds", b"OLD-TEX"),
            WriteEntry(r"res\obj\weapon\w_new\w_new.xmod",
                       b"NEW-XMOD w_new_d.dds extra_fx.dds"),
            WriteEntry(r"res\obj\weapon\w_new\w_new_d.dds", b"NEW-TEX"),
            WriteEntry(r"res\obj\weapon\w_new\extra_fx.dds", b"EXTRA-FX"),
        ]
        write_package(res / "obj_weapon.package", entries)
        original = (res / "obj_weapon.package").read_bytes()
        old = swapper.ArtItem(key="old", name="旧", sex="2", model=dest,
                              male_model=dest, female_model=dest,
                              parts=[swapper.ModelPart("Weapon", dest, dest)])
        new = swapper.ArtItem(key="new", name="新", sex="2", model=source,
                              male_model=source, female_model=source,
                              parts=[swapper.ModelPart("Weapon", source, source)])
        cat = swapper.Catalog(res_dir=res, items=[old, new], data_dir=res)
        batch = swapper.plan_batch(cat, [(old, new)], gender="female")
        applied, log = swapper.apply_batch(cat, batch)
        assert applied, log
        plan, _count = applied[0]
        added = r"res\obj\weapon\w_old\extra_fx.dds".lower()
        assert added in overlay.read_entries(res)
        assert (res / "obj_weapon.package").read_bytes() == original

        rec = SwapRecord(source_key="old", source_label="旧",
                         replacements=plan.replacements,
                         mode=swapper.MODE_OVERLAY)
        result = recover.restore_record_in_res(res, rec)
        assert result.restored, result
        assert not overlay.overlay_path(res).exists()
        assert (res / "obj_weapon.package").read_bytes() == original
        print("overlay additions restore OK")


def test_overlay_packages_ini_safety() -> None:
    """packages.ini 只动自己的节，外部新增的包和注释要保留。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        ini = res.parent / "bin64" / "packages.ini"
        ini.parent.mkdir(parents=True)
        ini.write_text("[obj_char]\nFile=res\\obj_char.package\n",
                       encoding="utf-8")
        overlay.write_entries(
            res, {"res\\obj\\char\\x.dds": ("res\\obj\\char\\x.dds", b"X")})
        text = ini.read_text(encoding="utf-8")
        assert text.index("[lypack_override]") < text.index("[obj_char]")
        assert (ini.parent / ("packages.ini" + overlay.BACKUP_SUFFIX)).is_file()

        # 模拟启动器 / 玩家在覆盖层启用后又加了一个新包
        ini.write_text(text + "\n[extra]\nFile=res\\extra.package\n",
                       encoding="utf-8")
        overlay.reconcile(res)
        text = ini.read_text(encoding="utf-8")
        assert text.index("[lypack_override]") < text.index("[obj_char]")
        assert "[extra]" in text and "extra.package" in text

        overlay.remove_all(res)
        text = ini.read_text(encoding="utf-8")
        assert "[lypack_override]" not in text
        assert "LYPackTool override" not in text
        assert "[extra]" in text and "extra.package" in text
        assert not overlay.overlay_path(res).exists()
        print("overlay packages.ini safety OK")


def test_restore_in_res() -> None:
    """按记录恢复要能自己判断条目位于哪个包，不写死 obj_char.package。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        shutil.copytree(DEMO_RES, res)
        cat = swapper.load_catalog(res)
        src = cat.find("青衫")
        dst = cat.find("飞雪")
        assert src and dst
        hist = SwapHistory(Config(Path(td) / "config.json"))
        batch = swapper.plan_batch(cat, [(src, dst)])
        applied, log = swapper.apply_batch(cat, batch, write_mode="file")
        assert applied, log
        plan, count = applied[0]
        rec = hist.add(res, src, dst, count, replacements=plan.replacements)
        result = recover.restore_record_in_res(res, rec)
        assert result.sources and result.sources[0].name == "obj_char.package.orig_bak"
        assert result.restored, result
        print("restore in res OK")


def test_style_effect_restore() -> None:
    """整套外观武技恢复只回滚 CS_* 块，不覆盖其它 actioneffect 修改。"""
    xml = (
        "<Effect>\n"
        '\t<EffectItem Name="CS_em_jdmz01" ActionEndDelete="false">\n'
        '\t\t<SubEffect Type="1" Self="true" Model="CS_em_jdmz01_ysf" '
        'Loop="false"/>\n'
        "\t</EffectItem>\n"
        '\t<EffectItem Name="fwz_CS_em_jdmz01" ActionEndDelete="false">\n'
        '\t\t<SubEffect Type="1" Self="true" Model="light_move_1380a_ys" '
        'Loop="false"/>\n'
        "\t</EffectItem>\n"
        '\t<EffectItem Name="card649" ActionEndDelete="true">\n'
        '\t\t<SubEffect Type="0" Model="light_move_1395"/>\n'
        "\t</EffectItem>\n"
        "</Effect>\n"
    )
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        pkg = res / "ini.package"
        path = effectplan.ACTION_EFFECT_PATH
        write_package(pkg, [
            WriteEntry(path, xml.encode("utf-8")),
            WriteEntry(r"res\other.txt", b"keep"),
        ])
        backup.ensure_original(pkg)

        new_xml, changed, originals = effectplan.apply_style_effects(xml, "2005")
        assert changed and originals
        write_package(pkg, [
            WriteEntry(path, new_xml.encode("utf-8")),
            WriteEntry(r"res\other.txt", b"keep"),
        ])
        backupmeta.record_written(pkg)

        rec = SwapRecord(
            source_key="card:649", source_label="冰晶莲华",
            replacements=[(path, "style:2005")],
            effect_patches=[{
                "path": path, "style": "2005", "originals": originals}])
        roundtrip = SwapRecord.from_dict(rec.to_dict())
        assert (roundtrip.effect_patches[0]["originals"]["CS_em_jdmz01"]
                == originals["CS_em_jdmz01"])
        result = recover.restore_record(pkg, rec)
        assert result.restored, result
        restored = decode_text(read_asset(res, path) or b"")
        blocks = effectplan.effect_blocks(restored)
        assert "CS_em_jdmz01_ysf" in blocks["CS_em_jdmz01"]
        assert "light_move_1395" in blocks["card649"]
        print("style effect restore OK")


def test_style_conflict_scope() -> None:
    """不同外观武技改的是同一文件的不同特效块，不应互相阻塞恢复。"""
    path = effectplan.ACTION_EFFECT_PATH
    style_a = SwapRecord(
        source_key="card:195", source_label="墨子剑鞘",
        replacements=[(path, "style:2021")],
        effect_patches=[{
            "path": path, "style": "2021",
            "originals": {"wuji_CS_em_ynjf01": "<a/>"}}])
    style_b = SwapRecord(
        source_key="card:1651", source_label="粉黛留香",
        replacements=[(path, "style:2005")],
        effect_patches=[{
            "path": path, "style": "2005",
            "originals": {"CS_em_jdmz01": "<b/>"}}])
    assert not recover.find_conflicts(style_a, [style_a, style_b])

    # 改到同一个特效块：恢复任一条都会覆盖另一条，仍应判冲突
    style_c = SwapRecord(
        source_key="card:999", source_label="其它",
        replacements=[(path, "style:2021")],
        effect_patches=[{
            "path": path, "style": "2021",
            "originals": {"wuji_CS_em_ynjf01": "<c/>"}}])
    conflicts = recover.find_conflicts(style_a, [style_a, style_c])
    assert len(conflicts) == 1 and conflicts[0][0].source_key == "card:999"

    # 没有补块数据（旧记录 / card 特效）仍视为独占整个文件
    whole = SwapRecord(source_key="card:1", source_label="旧记录",
                       replacements=[(path, "card-effect:card1")])
    assert recover.find_conflicts(style_a, [style_a, whole])
    print("style conflict scope OK")


def test_default_effect_mode() -> None:
    """下拉框默认值：外观武技优先，其次才是外观特效。"""
    card = swapper.EFFECT_MODE_CARD
    persistent = swapper.EFFECT_MODE_PERSISTENT
    style_a = swapper.style_mode("2006")
    style_b = swapper.style_mode("2019")
    plain = swapper.ArtItem(key="plain", name="无特效")
    effect = swapper.ArtItem(key="effect", name="卡牌特效",
                             action_effects=["light_move_1"])
    model = swapper.ArtItem(key="model", name="模型特效",
                            model_effect="fx_1")

    # 有外观武技时默认第一套，即使当前物品和目标物品不是同一个。
    assert swapper.default_effect_mode(
        plain, effect, {card: "", style_a: "", style_b: ""}) == style_a
    # 多套时取传入顺序里的第一套（界面按列表顺序传入）。
    assert swapper.default_effect_mode(
        plain, effect, {card: "", style_b: "", style_a: ""}) == style_b
    # 没有外观武技时，目标卡牌动作特效优先于常驻饰品。
    assert swapper.default_effect_mode(
        plain, effect, {card: "", persistent: ""}) == card
    # 目标只有模型自带特效时默认常驻饰品。
    assert swapper.default_effect_mode(
        plain, model, {card: "", persistent: ""}) == persistent
    # 目标没有特效时再看当前物品。
    assert swapper.default_effect_mode(
        effect, plain, {card: "", persistent: ""}) == card
    assert swapper.default_effect_mode(
        model, plain, {card: "", persistent: ""}) == persistent
    # 两边都没有特效时保持“跟随卡牌动作”。
    assert swapper.default_effect_mode(
        plain, plain, {card: "", persistent: ""}) == card
    # 显式记录优先；旧记录只存 style 时映射到第一套。
    assert swapper.default_effect_mode(
        plain, effect, {card: "", style_a: ""}, preferred=style_a) == style_a
    assert swapper.default_effect_mode(
        plain, effect, {card: "", style_a: "", style_b: ""},
        preferred=swapper.EFFECT_MODE_STYLE) == style_a
    print("default effect mode OK")


def test_batch_conflict() -> None:
    """两组修改争用同一个目标条目时，应被识别为冲突。"""
    # 两件装备共用同一个模型条目，却要改成不同外观 -> 目标条目冲突
    a1 = swapper.ArtItem(key="a1", name="甲",
                         model=r"res\obj\char\shared\shared.xmod")
    a2 = swapper.ArtItem(key="a2", name="乙",
                         model=r"res\obj\char\shared\shared.xmod")
    c = swapper.ArtItem(key="c", name="丙", model=r"res\obj\char\c\c.xmod")
    d = swapper.ArtItem(key="d", name="丁", model=r"res\obj\char\d\d.xmod")
    cat = swapper.Catalog(res_dir=Path("not-used"), items=[a1, a2, c, d],
                          data_dir=Path("not-used"))
    batch = swapper.plan_batch(cat, [(a1, c), (a2, d)])
    assert batch.conflicts, "同一目标条目被两个来源占用时应报告冲突"
    assert len(batch.plans) == 1
    assert "无法同时应用" in batch.conflicts[0]
    print("batch conflict OK")


def test_backup() -> None:
    with tempfile.TemporaryDirectory() as td:
        pkg = Path(td) / "obj_char.package"
        pkg.write_bytes(b"v0")

        orig = backup.ensure_original(pkg)
        assert orig is not None and orig.name == "obj_char.package.orig_bak"
        assert orig.read_bytes() == b"v0"
        assert backup.ensure_original(pkg) is None, "原始备份不应被覆盖"

        for i in range(1, 7):
            backup.create_snapshot(pkg, stamp=f"20260101_00000{i}_000000")
        assert len(backup.snapshot_paths(pkg)) == 6

        removed = backup.prune_snapshots(pkg, 3)
        assert len(removed) == 3
        remain = backup.snapshot_paths(pkg)
        assert len(remain) == 3
        assert remain[-1].name.endswith("000006_000000")

        points = backup.list_points(pkg)
        assert points[0].kind == "original"
        assert [p.kind for p in points[1:]] == ["snapshot"] * 3
        assert points[1].time_text == "2026-01-01 00:00:06"

        # “改回原来”要能发现所有有备份的包，而不是只查 obj_char.package
        other = pkg.parent / "obj_weapon.package"
        other.write_bytes(b"no-backup")
        assert backup.packages_with_backups(pkg.parent) == [pkg]
        print("backup OK")


def test_restore_groups_and_safety() -> None:
    """还原窗口按逻辑类别归组；坐骑合并 obj_other / obj_npc。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        names = ["obj_char_b.package", "obj_char_g.package",
                 "obj_weapon.package", "obj_other.package",
                 "obj_npc.package", "obj_other_unknown.package"]
        for name in names:
            package = res / name
            package.write_bytes(b"NOW-" + name.encode())
            backup.ensure_original(package)
            (res / (name + ".orig_bak")).write_bytes(b"ORIG-" + name.encode())

        groups = {group.label: group for group in backup.restore_groups(res)}
        assert set(groups) == {"服装男", "服装女", "武器", "坐骑", "其他"}
        assert [p.name for p in groups["坐骑"].packages] == [
            "obj_other.package", "obj_npc.package"]

        weapon = res / "obj_weapon.package"
        safety = backup.create_safety(weapon)
        assert safety is not None and safety.name.endswith(".restore_bak")
        assert safety.read_bytes() == weapon.read_bytes()
        backup.restore_original(weapon)
        assert weapon.read_bytes() == b"ORIG-obj_weapon.package"

        # 重建基线：当前包成为新原始备份，旧备份被替换，安全快照删除
        new = res / "obj_char_b.package"
        new.write_bytes(b"NEW-GAME-VERSION")
        backup.rebase_original(new)
        assert backup.original_path(new).read_bytes() == b"NEW-GAME-VERSION"
        assert not backup.safety_path(new).exists()
        print("restore groups / safety OK")


def test_backupmeta_stale_and_rebase() -> None:
    """工具写入后指纹有效；外部改写后过期；重建基线后恢复有效。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        package = res / "obj_char_g.package"
        package.write_bytes(b"GAME-V1")
        backup.ensure_original(package)
        assert backupmeta.state(package) == "ok"

        package.write_bytes(b"GAME-V2-UPDATED")
        assert backupmeta.state(package) == "stale"

        backup.rebase_original(package)
        assert backupmeta.state(package) == "ok"
        assert backup.original_path(package).read_bytes() == b"GAME-V2-UPDATED"
        print("backup metadata / rebase OK")


def test_history_pending_and_drop() -> None:
    """换装记录支持待重新应用，并按包裁剪跨包记录。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        hist = SwapHistory(Config(Path(td) / "config.json"))
        src = swapper.ArtItem(key="k1", name="青衫", equip_type="时装")
        dst = swapper.ArtItem(key="k2", name="飞雪", equip_type="时装")
        rec = hist.add(
            res, src, dst, 2, backup="obj_char_g.package.orig_bak",
            replacements=[
                (r"res\obj\char\g_a\g_a.xmod", "src_a"),
                (r"res\obj\char\g_b\g_b.xmod", "src_b"),
            ],
            packages=["obj_char_g.package"])
        rec2 = hist.add(
            res, swapper.ArtItem(key="k3", name="帽子", equip_type="时装"),
            swapper.ArtItem(key="k4", name="斗笠", equip_type="时装"),
            2, backup="obj_weapon.package.orig_bak",
            replacements=[
                (r"res\obj\weapon\w_a\w_a.xmod", "src_w1"),
                (r"res\obj\weapon\w_b\w_b.xmod", "src_w2"),
            ],
            packages=["obj_weapon.package"])

        hist.mark_pending_for_packages(
            res, ["obj_char_g.package"], reason="游戏更新")
        current = hist.current_records(res)
        assert [r.source_key for r in current] == ["k3"]
        pending = hist.pending_records(res)
        assert len(pending) == 1 and pending[0].source_key == "k1"
        assert pending[0].pending_reason == "游戏更新"

        # 另一条记录仍有效，可以按条目裁剪
        dropped = hist.drop_replacements(
            res, lambda name: name.lower().endswith(r"w_a\w_a.xmod"))
        assert dropped == 1
        remaining = hist.records(res)
        assert len(remaining) == 2
        assert len(remaining[1].replacements) == 1
        print("history pending / drop OK")


def test_history() -> None:
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        cfg_path = Path(td) / "config.json"
        hist = SwapHistory(Config(cfg_path))
        src = swapper.ArtItem(key="k1", name="青衫", equip_type="时装")
        dst = swapper.ArtItem(key="k2", name="飞雪", equip_type="时装")

        hist.add(res, src, dst, 4, backup="obj_char.package.bak_1",
                 replacements=[("a.xmod", "b.xmod")], gender="male")
        recs = hist.records(res)
        assert len(recs) == 1 and recs[0].target_label == "飞雪"
        assert recs[0].category == "时装"
        assert recs[0].gender == "male" and recs[0].gender_label == "男"

        # 同一装备再次替换：保留操作记录，当前状态取最后一次
        hist.add(res, src, swapper.ArtItem(key="k3", name="流云"), 2,
                 backup="obj_char.package.bak_2")
        assert len(hist.records(res)) == 2
        current = hist.current_records(res)
        assert len(current) == 1 and current[0].target_label == "流云"
        assert hist.mapping(res)["k1"].replaced == 2

        # 重新打开配置后记录仍在
        hist2 = SwapHistory(Config(cfg_path))
        assert len(hist2.records(res)) == 2
        assert hist2.current_records(res)[0].target_label == "流云"
        assert hist2.records(res)[0].gender_label == "男"

        # 按备份回退：回到 bak_2 之前，应重新显示“青衫 → 飞雪”
        assert hist2.remove_by_backup(res, "obj_char.package.bak_2") is True
        current = hist2.current_records(res)
        assert len(current) == 1 and current[0].target_label == "飞雪"
        # 再回退到 bak_1 之前，记录全部消失
        assert hist2.remove_by_backup(res, "obj_char.package.bak_1") is True
        assert not hist2.records(res)

        # 批量记录：两条共用同一备份与批次号
        src2 = swapper.ArtItem(key="k4", name="帽子", equip_type="时装")
        dst2 = swapper.ArtItem(key="k5", name="斗笠", equip_type="时装")
        batch_recs = hist2.add_batch(
            res,
            [(src, dst, 3, [("a.xmod", "b.xmod")]),
             (src2, dst2, 2, [("c.xmod", "d.xmod")])],
            backup="obj_char.package.bak_batch",
            gender="female",
        )
        assert len(batch_recs) == 2
        assert batch_recs[0].batch == batch_recs[1].batch
        assert all(r.batch_size == 2 for r in batch_recs)
        assert all(r.gender_label == "女" for r in batch_recs)
        assert batch_recs[0].batch_label == "批量 2 件"
        assert len(hist2.current_records(res)) == 2

        # 回退这一份备份时，整批记录应一起消失
        assert hist2.remove_by_backup(res, "obj_char.package.bak_batch") is True
        assert not hist2.records(res)
        print("history OK")


def test_restore_record() -> None:
    """按记录恢复：只从原始备份写回该记录的条目，其他修改保持不变。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        shutil.copytree(DEMO_RES, res)
        cat = swapper.load_catalog(res)
        src = cat.find("青衫")
        dst = cat.find("飞雪")
        assert src and dst
        pkg_path = res / "obj_char.package"
        original_bytes = pkg_path.read_bytes()

        hist = SwapHistory(Config(Path(td) / "config.json"))
        batch = swapper.plan_batch(cat, [(src, dst), (dst, src)])
        assert not batch.conflicts, batch.conflicts
        captured = {}
        applied, log = swapper.apply_batch(
            cat, batch, on_backup=lambda p: captured.__setitem__("bak", p),
            write_mode="file")
        assert len(applied) == 2, log
        entries = [(plan.original, plan.target, n, plan.replacements)
                   for plan, n in applied]
        recs = hist.add_batch(res, entries, backup=captured["bak"].name)
        qingyi_rec = next(r for r in recs if r.source_key == src.key)
        feixue_rec = next(r for r in recs if r.source_key == dst.key)

        with PckPackage.open(pkg_path) as pkg:
            qingyi = next(e for e in pkg.entries if e.name.endswith("g_qingyi.xmod"))
            feixue = next(e for e in pkg.entries if e.name.endswith("g_feixue.xmod"))
            assert pkg.read_entry(qingyi).startswith(b"XMOD-FEIXUE")
            assert pkg.read_entry(feixue).startswith(b"XMOD-QINGYI")

        # 两件装备改的是不同条目，不应有冲突
        assert not recover.find_conflicts(qingyi_rec, recs)

        # 真实数据里模型可能带 _h/_physx 等目标目录不存在的关联文件；
        # 恢复时这类条目应记入 skipped，而不是报错或写入垃圾。
        qingyi_rec.replacements.append(
            (r"res\obj\char\g_qingyi\g_qingyi_missing_h.xmod",
             r"res\obj\char\g_feixue\g_feixue_missing_h.xmod"))

        result = recover.restore_record(pkg_path, qingyi_rec)
        assert result.source.name == "obj_char.package.orig_bak"
        assert len(result.restored) == 2, result.restored
        assert result.skipped, "不存在的关联后缀条目应记入跳过"
        assert result.safety is not None and result.safety.is_file()
        assert result.safety.name.endswith(".restore_bak")
        assert result.safety.read_bytes() != original_bytes

        with PckPackage.open(pkg_path) as pkg:
            qingyi = next(e for e in pkg.entries if e.name.endswith("g_qingyi.xmod"))
            feixue = next(e for e in pkg.entries if e.name.endswith("g_feixue.xmod"))
            assert pkg.read_entry(qingyi).startswith(b"XMOD-QINGYI"), "青衫应恢复原样"
            assert pkg.read_entry(feixue).startswith(b"XMOD-QINGYI"), "飞雪的修改应保留"

        # 恢复后清除这件装备的全部记录，其他装备记录保留
        assert hist.remove(res, qingyi_rec.source_key) is True
        remain = hist.current_records(res)
        assert [r.source_key for r in remain] == [dst.key]

        # 原始备份缺失时拒绝恢复，且不改动当前包
        (res / "obj_char.package.orig_bak").unlink()
        before = pkg_path.read_bytes()
        try:
            recover.restore_record(pkg_path, feixue_rec)
        except recover.RecoverError as exc:
            assert "原始备份" in str(exc)
        else:
            raise AssertionError("缺少原始备份时应拒绝恢复")
        assert pkg_path.read_bytes() == before

        # 不同装备争用同一条目时，冲突检测应命中
        shared_a = SwapRecord(source_key="a", source_label="甲",
                              replacements=[(r"res\x\shared.xmod", "s1")])
        shared_b = SwapRecord(source_key="b", source_label="乙",
                              replacements=[(r"res\x\shared.xmod", "s2")])
        conflicts = recover.find_conflicts(shared_a, [shared_a, shared_b])
        assert len(conflicts) == 1 and conflicts[0][0].source_key == "b"
        print("restore record OK")


def test_restore_package_scope() -> None:
    """恢复资源包时，要能定位被覆盖的旧记录和其他包里的关联特效。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        weapon = res / "obj_weapon.package"
        ini = res / "ini.package"
        w_dst = r"res\obj\weapon\w\w.xmod"
        effect_dst = effectplan.ACTION_EFFECT_PATH
        write_package(weapon, [WriteEntry(w_dst, b"W")])
        write_package(ini, [WriteEntry(effect_dst, b"<Effect></Effect>")])
        clear_asset_index(res)

        old = SwapRecord(
            source_key="card:195", source_label="墨子剑鞘",
            replacements=[(w_dst, "old-src")])
        current = SwapRecord(
            source_key="card:195", source_label="墨子剑鞘",
            target_key="card:1689", target_label="玉裁春",
            replacements=[(effect_dst, "style:2021")],
            packages=["ini.package", "obj_weapon.package"],
            effect_patches=[{
                "path": effect_dst, "style": "2021",
                "originals": {"wuji_CS_em_ynjf01": "<old/>"}}])
        other = SwapRecord(
            source_key="card:1651", source_label="粉黛留香",
            replacements=[(effect_dst, "style:2005")],
            packages=["ini.package"])

        records = [old, current, other]
        assert recover.affected_source_keys(
            res, records, [weapon]) == {"card:195"}
        assert recover.dst_names_for_packages(
            res, records, [weapon]) == {
                w_dst.replace("/", "\\").lower()}
        assert not recover.record_touches_packages(res, other, [weapon])

        outside = recover.outside_record(res, current, [weapon])
        assert outside is not None
        assert [dst for dst, _src in outside.replacements] == [effect_dst]
        assert outside.effect_patches[0]["style"] == "2021"
        assert recover.outside_record(res, old, [weapon]) is None
        clear_asset_index(res)
    print("restore package scope OK")


def test_restore_blocks_stale() -> None:
    """游戏更新后旧原始备份过期，按记录恢复必须拒绝。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        shutil.copytree(DEMO_RES, res)
        cat = swapper.load_catalog(res)
        src = cat.find("青衫")
        dst = cat.find("飞雪")
        assert src and dst
        batch = swapper.plan_batch(cat, [(src, dst)])
        applied, log = swapper.apply_batch(cat, batch, write_mode="file")
        assert applied, log
        plan, count = applied[0]
        rec = SwapRecord(source_key=src.key, source_label=src.label,
                         target_key=dst.key, target_label=dst.label,
                         replaced=count, replacements=plan.replacements)
        package = res / "obj_char.package"
        package.write_bytes(package.read_bytes() + b"external-update")
        assert backupmeta.state(package) == "stale"
        try:
            recover.restore_record(package, rec)
        except recover.RecoverError as exc:
            assert "过期" in str(exc)
        else:
            raise AssertionError("原始备份过期时应拒绝恢复")
        print("stale restore blocked OK")


def test_swap_filters() -> None:
    """类型 / 身份装归属 / 武器类型 / 性别筛选与替换规则。"""
    assert catalog_mod.classify_identity("shaolin01") == "宗派"
    assert catalog_mod.classify_identity("b_s_mojianmen_1") == "势力"
    assert catalog_mod.classify_identity("gumu01") == "隐世"
    assert catalog_mod.classify_identity("cloth_origin_2701") == "世家"
    assert catalog_mod.classify_identity("Guildlevel01") == "帮会"
    assert catalog_mod.classify_identity("sh_cf_01") == "生活"
    assert catalog_mod.classify_identity("marry_b_01") == "玩法"

    assert catalog_mod.classify_card("1", "102", "1") == (
        "武器", "风物志·武器", "单剑")
    assert catalog_mod.classify_card("2", "180", "1") == (
        "服装", "风物志·服装", "")
    assert catalog_mod.classify_card("3", "200", "5") == (
        "坐骑", "战马", "")

    male_id = swapper.ArtItem(
        key="m1", name="少林", sex="0", male_model="m1",
        category="服装", subcategory="身份装", identity_group="宗派")
    female_id = swapper.ArtItem(
        key="f1", name="峨眉", sex="1", female_model="f1",
        category="服装", subcategory="身份装", identity_group="宗派")
    card_male = swapper.ArtItem(
        key="c1", name="风物志男", sex="0", male_model="c1",
        category="服装", subcategory="风物志·服装")
    assert swapper.validate_pair(male_id, male_id, "male") == ""
    assert "性别" in swapper.validate_pair(male_id, female_id, "male")
    assert "身份装" in swapper.validate_pair(male_id, card_male, "male")

    male_only_card = swapper.ArtItem(
        key="c4", name="只有男模型", male_model="m4", male_icon="i4",
        category="服装", subcategory="风物志·服装")
    assert not male_only_card.supports_gender("female")

    sword = swapper.ArtItem(
        key="w1", name="单剑", category="武器",
        subcategory="风物志·武器", detail_type="单剑",
        male_model="sword_w1", female_model="sword_w1",
        appearance_style="2006", appearance_style_label="演示外观")
    dual = swapper.ArtItem(
        key="w2", name="双剑", category="武器",
        subcategory="风物志·武器", detail_type="双剑",
        male_model="sword_w2", female_model="sword_w2")
    assert swapper.validate_pair(sword, sword) == ""
    assert "武器类型" in swapper.validate_pair(sword, dual)
    mount = swapper.ArtItem(
        key="h1", name="战马", category="坐骑", subcategory="战马",
        male_model="mount_h1", female_model="mount_h1")
    assert swapper.validate_pair(mount, mount) == ""

    # 风物志服装部件数不一致：目标缺头部时不能拿裤子/鞋子顶替帽子。
    with_hat = swapper.ArtItem(
        key="c2", name="有帽", category="服装", subcategory="风物志·服装",
        parts=[
            swapper.ModelPart("Cloth", "m_cloth", "f_cloth"),
            swapper.ModelPart("Hat", "m_hat", "f_hat"),
            swapper.ModelPart("Pants", "m_pants", "f_pants"),
            swapper.ModelPart("Shoes", "m_shoes", "f_shoes"),
        ])
    no_hat = swapper.ArtItem(
        key="c3", name="无帽", category="服装", subcategory="风物志·服装",
        parts=[
            swapper.ModelPart("Cloth", "m_cloth2", "f_cloth2"),
            swapper.ModelPart("Pants", "m_pants2", "f_pants2"),
            swapper.ModelPart("Shoes", "m_shoes2", "f_shoes2"),
        ])
    pairs = swapper._paired_models(with_hat, no_hat, "male")
    assert [kind for kind, _src, _dst in pairs] == ["cloth", "pants", "shoes"]
    pairs = swapper._paired_models(no_hat, with_hat, "male")
    assert [kind for kind, _src, _dst in pairs] == ["cloth", "pants", "shoes"]

    pairs = swapper._paired_models(with_hat, with_hat, "male", "head")
    assert [kind for kind, _src, _dst in pairs] == ["hat"]
    pairs = swapper._paired_models(with_hat, no_hat, "male", "body")
    assert [kind for kind, _src, _dst in pairs] == ["cloth", "pants", "shoes"]

    cat = swapper.Catalog(
        res_dir=Path("."), data_dir=Path("."),
        items=[male_id, female_id, card_male, sword, dual, mount])
    got = cat.filter("", category="服装", subcategory="身份装", gender="male")
    assert [it.key for it in got] == ["m1"]
    got = cat.filter("", category="武器", detail_type="单剑")
    assert [it.key for it in got] == ["w1"]
    got = cat.filter("", category="武器", has_appearance=True)
    assert [it.key for it in got] == ["w1"]
    got = cat.filter("", category="武器", has_appearance=False)
    assert [it.key for it in got] == ["w2"]
    got = cat.filter("", category="坐骑")
    assert [it.key for it in got] == ["h1"]

    # 批量规划也要拒绝跨类型/跨武器类型，不能只靠界面拦。
    batch = swapper.plan_batch(cat, [(sword, dual)])
    assert batch.conflicts and "武器类型" in batch.conflicts[0]
    print("swap filters OK")


def test_ride_mounts() -> None:
    """普通坐骑（鹿等）按 show_ride 四组接入，并展开 body + bridge 部件。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        write_package(res / "share.package", [
            WriteEntry(r"res\share\ride\new_ride.ini", (
                "[9564]\r\nMountName=new_ride_deer_0102\r\n"
                "[9566]\r\nMountName=new_ride_sika_0201\r\n"
                "[9504]\r\nMountName=new_mount_2_001qd\r\n"
                "[9568]\r\nMountName=new_ride_wheelchair_0101\r\n"
            ).encode("gbk")),
            WriteEntry(r"res\share\ride\show_ride.ini", (
                "[mount_list]\r\n"
                "mg_horse=9504\r\n"
                "mg_rare_beast=9564,9566\r\n"
                "mg_machine=\r\n"
                "mg_funny=9568\r\n"
            ).encode("gbk")),
            WriteEntry(r"res\share\rule\card.ini", (
                "[9001]\r\nMainType=3\r\nSubType=5\r\nItemType=200\r\n"
                "Name=测试战马\r\n"
                "MaleModelData=Mount,npc\\ride_cardhorse\r\n"
                "FemaleModelData=Mount,npc\\ride_cardhorse\r\n"
            ).encode("gbk")),
            WriteEntry(r"res\share\item\itemartstatic.ini", (
                "[9564]\r\nMaleModel=npc\\ride_deer_0101\r\n"
                "FemaleModel=npc\\ride_deer_0101\r\n"
                "Photo=icon\\prop\\hride_deer_01.png\r\n"
                "[9566]\r\nMaleModel=npc\\ride_sika_0201\r\n"
                "FemaleModel=npc\\ride_sika_0201\r\n"
                "Photo=icon\\prop\\hride_sika_02.png\r\n"
                "[9504]\r\nMaleModel=npc\\ride_horse_0101\r\n"
                "FemaleModel=npc\\ride_horse_0101\r\n"
                "Photo=icon\\prop\\hprop0101.png\r\n"
                "[9568]\r\nMaleModel=npc\\ride_wheelchair_0101\r\n"
                "FemaleModel=npc\\ride_wheelchair_0101\r\n"
                "Photo=icon\\prop\\hride_wheel_01.png\r\n"
            ).encode("gbk")),
            WriteEntry(r"res\text\chineses\stringname.idres", (
                "ride_deer_0102=玉光雪鹿\r\n"
                "ride_sika_0201=羁侠鹿\r\n"
                "mount_2_001qd=马哨【老马】\r\n"
                "ride_wheelchair_0101=玄机仙轮\r\n"
            ).encode("utf-8")),
            WriteEntry(r"res\gui\special\card\9001.png", b"CARD-9001"),
        ])
        write_package(res / "ini.package", [
            WriteEntry(r"res\ini\npc\ride_deer_0101.ini", (
                "[root]\r\n"
                "horse=obj\\mount\\ride_deer_0101\\ride_deer_0101.xmod\r\n"
                "bridge=obj\\mount\\ride_deer_0101\\ride_deer_0101_2.xmod\r\n"
            ).encode("gbk")),
            WriteEntry(r"res\ini\npc\ride_sika_0201.ini", (
                "[root]\r\n"
                "horse=obj\\mount\\ride_sika_0201\\ride_sika_0201.xmod\r\n"
                "bridge=obj\\mount\\ride_sika_0201\\ride_sika_0201_2.xmod\r\n"
            ).encode("gbk")),
            WriteEntry(r"res\ini\npc\ride_horse_0101.ini", (
                "[root]\r\n"
                "horse=obj\\mount\\ride_horse_0101\\ride_horse_0101.xmod\r\n"
                "bridge=obj\\mount\\ride_horse_0101\\ride_horse_0101_02.xmod\r\n"
            ).encode("gbk")),
            WriteEntry(r"res\ini\npc\ride_wheelchair_0101.ini", (
                "[root]\r\n"
                "horse=obj\\mount\\ride_wheelchair_0101\\ride_wheelchair_0101.xmod\r\n"
            ).encode("gbk")),
            WriteEntry(r"res\ini\npc\ride_cardhorse.ini", (
                "[root]\r\n"
                "horse=obj\\mount\\ride_cardhorse\\ride_cardhorse.xmod\r\n"
                "bridge=obj\\mount\\ride_cardhorse\\ride_cardhorse_02.xmod\r\n"
            ).encode("gbk")),
        ])
        obj_entries = []
        for dir_name, stem, bridge in (
                ("ride_deer_0101", "ride_deer_0101", "ride_deer_0101_2"),
                ("ride_sika_0201", "ride_sika_0201", "ride_sika_0201_2"),
                ("ride_horse_0101", "ride_horse_0101", "ride_horse_0101_02"),
                ("ride_wheelchair_0101", "ride_wheelchair_0101", None),
                ("ride_cardhorse", "ride_cardhorse", "ride_cardhorse_02")):
            obj_entries.append(WriteEntry(
                rf"res\obj\mount\{dir_name}\{stem}.xmod", (stem + "-BODY").encode()))
            obj_entries.append(WriteEntry(
                rf"res\obj\mount\{dir_name}\{stem}_d.dds", b"TEX-D"))
            if bridge:
                obj_entries.append(WriteEntry(
                    rf"res\obj\mount\{dir_name}\{bridge}.xmod", (bridge + "-BRIDGE").encode()))
        write_package(res / "obj_other.package", obj_entries)
        clear_asset_index(res)

        cat = swapper.load_catalog(res)
        by_key = {it.key: it for it in cat.items}
        deer = by_key["ride:9564"]
        sika = by_key["ride:9566"]
        horse = by_key["ride:9504"]
        wheel = by_key["ride:9568"]
        card = by_key["card:9001"]

        assert deer.category == "坐骑"
        assert deer.subcategory == "珍兽", deer.subcategory
        assert deer.name == "玉光雪鹿", deer.name
        assert [p.kind for p in deer.parts] == ["body", "bridge"]
        assert deer.parts[0].male.endswith(r"ride_deer_0101.xmod")
        assert deer.parts[1].male.endswith(r"ride_deer_0101_2.xmod")

        assert horse.subcategory == "战马"
        assert horse.name == "老马", horse.name
        assert wheel.subcategory == "趣味"
        assert wheel.name == "玄机仙轮", wheel.name
        assert card.subcategory == "战马"
        assert [p.kind for p in card.parts] == ["body", "bridge"]

        got = cat.filter("", category="坐骑", subcategory="珍兽")
        assert {it.key for it in got} == {"ride:9564", "ride:9566"}
        assert swapper.validate_pair(deer, sika) == ""
        cross = swapper.validate_pair(deer, horse)
        assert "坐骑分类不同" in cross, cross

        batch = swapper.plan_batch(cat, [(deer, sika)])
        assert not batch.conflicts, batch.conflicts
        assert batch.plans
        replacements = {dst for dst, _src in batch.plans[0].replacements}
        assert r"res\obj\mount\ride_deer_0101\ride_deer_0101.xmod" in replacements
        assert r"res\obj\mount\ride_deer_0101\ride_deer_0101_2.xmod" in replacements
        assert batch.plans[0].package.name == "obj_other.package"
        clear_asset_index(res)
        print("ride mounts OK")


def test_card_icon() -> None:
    """风物志图标必须取 gui\\special\\card\\<段号>.png，不能被同号武器美术 ID 覆盖。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        write_package(res / "gui_special.package", [
            WriteEntry(r"res\gui\special\card\9.png", b"CARD-ICON"),
        ])
        write_package(res / "icon.package", [
            WriteEntry(r"res\icon\equip\blade_0003.png", b"WEAPON-ICON"),
        ])
        card = {
            "9": {
                "MainType": "2",
                "Name": "测试衣",
                "ItemType": "180",
            },
        }
        art = {
            "9": {
                "Photo": r"icon\equip\blade_0003.png",
                "MaleModel": "blade_0003",
            },
        }
        items, _unresolved = catalog_mod._build_card_items(res, card, art, {})
        assert len(items) == 1, items
        item = items[0]
        assert item.icon == r"res\gui\special\card\9.png", item.icon
        assert item.type_label == "风物志·服装", item.type_label
        print("card icon OK")


def test_missing_model_items() -> None:
    """模型指向不存在资源的条目：保留浏览，但明确拒绝换装。

    这里用一个假的模型名，模拟“既没有真实文件、也没有 playerweapon 映射”
    的旧条目；旧实现会生成空计划，界面只提示“没有可替换的资源”。
    """
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        valid_model = r"res\obj\weapon\sword_card_068\sword_card_068.xmod"
        write_package(res / "obj_weapon.package", [
            WriteEntry(valid_model, b"VALID-XMOD"),
        ])
        write_package(res / "gui_special.package", [
            WriteEntry(r"res\gui\special\card\390.png", b"CARD-390"),
            WriteEntry(r"res\gui\special\card\195.png", b"CARD-195"),
        ])
        clear_asset_index(res)

        card = {
            "390": {
                "MainType": "1", "ItemType": "102", "SubType": "1",
                "Name": "凤炎剑",
                "MaleModelData": "Weapon,sword_card_068",
                "FemaleModelData": "Weapon,sword_card_068",
            },
            "195": {
                "MainType": "1", "ItemType": "102", "SubType": "1",
                "Name": "墨子剑鞘",
                "MaleModelData": "Weapon,sword_card_999",
                "FemaleModelData": "Weapon,sword_card_999",
            },
        }
        items, unresolved = catalog_mod._build_card_items(res, card, {}, {})
        assert unresolved == 2, unresolved
        by_key = {item.key: item for item in items}
        valid = by_key["card:390"]
        missing = by_key["card:195"]
        assert valid.has_model
        assert not missing.has_model
        assert missing.missing_models == ["sword_card_999"], missing.missing_models
        # 图标仍然保留，条目可以浏览。
        assert missing.icon == r"res\gui\special\card\195.png"

        assert swapper.validate_pair(valid, valid) == ""
        forward = swapper.validate_pair(valid, missing)
        assert "sword_card_999" in forward and "无法参与替换" in forward, forward
        backward = swapper.validate_pair(missing, valid)
        assert "sword_card_999" in backward and "无法参与替换" in backward, backward

        cat = swapper.Catalog(res_dir=res, items=items, data_dir=res)
        batch = swapper.plan_batch(cat, [(valid, missing)])
        assert not batch.plans, batch.plans
        assert batch.conflicts and "sword_card_999" in batch.conflicts[0]
        clear_asset_index(res)
        print("missing model items OK")


def test_day_limited_removed() -> None:
    """带“（N天）”的限时资源不能进入装备目录。"""
    assert catalog_mod.is_day_limited("墨子剑鞘（1天）")
    assert catalog_mod.is_day_limited("墨子剑鞘(30天)")
    assert catalog_mod.is_day_limited("墨子剑鞘（7 天）")
    assert catalog_mod.is_day_limited("冷月刀（镇派神兵7天）")
    assert not catalog_mod.is_day_limited("冷月刀（镇派神兵）")
    assert not catalog_mod.is_day_limited("墨子剑鞘")
    assert not catalog_mod.is_day_limited("墨子剑鞘（永久）")

    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        shutil.copytree(DEMO_RES, res)
        # load_catalog 会从 ini.package 重新提取 equipment.ini，必须改包内源文件。
        pkg_path = res / "ini.package"
        with PckPackage.open(pkg_path) as pkg:
            entries = [(e.name, pkg.read_entry(e)) for e in pkg.entries]
        equipment_name = r"res\share\item\equipment.ini"
        text = next(decode_text(data) for name, data in entries
                    if name == equipment_name)
        text += (
            "\r\n[TimedSheath]\r\n"
            "Name=墨子剑鞘（1天）\r\n"
            "QName=TimedSheath\r\n"
            "FemaleModel=res\\obj\\char\\g_qingyi\\g_qingyi.xmod\r\n"
            "EquipType=Cloth\r\n"
            "\r\n[PermanentSheath]\r\n"
            "Name=墨子剑鞘\r\n"
            "QName=PermanentSheath\r\n"
            "FemaleModel=res\\obj\\char\\g_qingyi\\g_qingyi.xmod\r\n"
            "EquipType=Cloth\r\n"
        )
        write_package(pkg_path, [
            WriteEntry(name, text.encode("utf-8") if name == equipment_name
                       else data)
            for name, data in entries
        ])
        clear_asset_index(res)
        cat = swapper.load_catalog(res)
        labels = [it.label for it in cat.items]
        assert "墨子剑鞘（1天）" not in labels, labels
        assert "墨子剑鞘" in labels, labels
        assert any("天数限制" in w for w in cat.warnings), cat.warnings
        clear_asset_index(res)
        print("day limited resources OK")


def test_card_overrides_equipment_duplicate() -> None:
    """同名同模型的普通装备与风物志卡牌重复时保留卡牌，并排除限时卡。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        shutil.copytree(DEMO_RES, res)
        pkg_path = res / "ini.package"
        with PckPackage.open(pkg_path) as pkg:
            entries = [(e.name, pkg.read_entry(e)) for e in pkg.entries]
        equipment_name = r"res\share\item\equipment.ini"
        card_name = r"res\share\rule\card.ini"
        model = r"res\obj\char\g_qingyi\g_qingyi.xmod"
        updated = []
        for name, data in entries:
            text = decode_text(data)
            if name == equipment_name:
                text += (
                    "\r\n[LeaderBladeTest]\r\n"
                    "Name=测试镇派刀\r\n"
                    "QName=LeaderBladeTest\r\n"
                    f"MaleModel={model}\r\n"
                    f"FemaleModel={model}\r\n"
                    "EquipType=Weapon\r\n"
                    "ItemType=101\r\n"
                    "NeedSex=2\r\n"
                )
                data = text.encode("utf-8")
            elif name == card_name:
                text += (
                    "\r\n[9001]\r\n"
                    "Name=测试镇派刀\r\n"
                    "MainType=1\r\n"
                    "ItemType=101\r\n"
                    "SubType=3\r\n"
                    f"MaleModelData=Weapon,{model}\r\n"
                    f"FemaleModelData=Weapon,{model}\r\n"
                    "\r\n[9002]\r\n"
                    "Name=测试镇派刀（镇派神兵7天）\r\n"
                    "MainType=1\r\n"
                    "ItemType=101\r\n"
                    "SubType=3\r\n"
                    f"MaleModelData=Weapon,{model}\r\n"
                    f"FemaleModelData=Weapon,{model}\r\n"
                )
                data = text.encode("utf-8")
            updated.append(WriteEntry(name, data))
        write_package(pkg_path, updated)
        clear_asset_index(res)

        cat = swapper.load_catalog(res)
        by_key = {it.key: it for it in cat.items}
        assert "leaderbladetest" not in by_key, by_key.keys()
        blade = by_key["card:9001"]
        assert blade.category == "武器"
        assert blade.subcategory == "风物志·武器"
        assert blade.detail_type == "单刀"
        assert "card:9002" not in by_key
        got = cat.filter("", category="武器")
        assert [it.key for it in got] == ["card:9001"]
        clear_asset_index(res)
        print("card duplicate equipment kept OK")


def test_zhenpai_marker_data() -> None:
    """13 件镇派神兵要标记 is_zhenpai，包含名字里没有后缀的刑天血斧。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        write_package(res / "gui_special.package", [
            WriteEntry(r"res\gui\special\card\1758.png", b"CARD-1758"),
            WriteEntry(r"res\gui\special\card\1769.png", b"CARD-1769"),
            WriteEntry(r"res\gui\special\card\218.png", b"CARD-218"),
            WriteEntry(r"res\gui\special\card\1783.png", b"CARD-1783"),
        ])
        clear_asset_index(res)
        card = {
            "1758": {
                "MainType": "1", "ItemType": "101", "SubType": "3",
                "ConfigID": "17200", "Name": "冷月刀（镇派神兵）",
            },
            "1769": {
                "MainType": "1", "ItemType": "129", "SubType": "11",
                "ConfigID": "55520", "Name": "刑天血斧",
            },
            "1783": {
                "MainType": "1", "ItemType": "129", "SubType": "11",
                "ConfigID": "55520", "Name": "刑天血斧（镇派神兵7天）",
            },
            "218": {
                "MainType": "1", "ItemType": "102", "SubType": "1",
                "ConfigID": "14043", "Name": "倚天剑鞘",
            },
        }
        items, _unresolved = catalog_mod._build_card_items(res, card, {}, {})
        by_key = {item.key: item for item in items}
        assert by_key["card:1758"].is_zhenpai
        assert by_key["card:1769"].is_zhenpai
        assert by_key["card:1769"].matches("镇派神兵")
        assert not by_key["card:218"].is_zhenpai
        clear_asset_index(res)
    print("zhenpai marker data OK")


def test_wudao_catalog_hidden() -> None:
    """武道风物志 / 万影镜天多为旧资源复用，不能进入换装目录。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        shutil.copytree(DEMO_RES, res)
        pkg_path = res / "ini.package"
        with PckPackage.open(pkg_path) as pkg:
            entries = [(e.name, pkg.read_entry(e)) for e in pkg.entries]
        card_name = r"res\share\rule\card.ini"
        text = next(decode_text(data) for name, data in entries
                    if name == card_name)
        text += (
            "\r\n[WudaoCloth]\r\n"
            "Name=万影境天-武道风物志\r\n"
            "MaleModelData=Cloth,obj\\char\\g_qingyi\\g_qingyi\r\n"
            "FemaleModelData=Cloth,obj\\char\\g_qingyi\\g_qingyi\r\n"
            "MainType=2\r\nSubType=1\r\nIsWuDao=1\r\n"
            "\r\n[WudaoNamed]\r\n"
            "Name=万影镜天（名称兜底）\r\n"
            "MaleModelData=Cloth,obj\\char\\g_qingyi\\g_qingyi\r\n"
            "FemaleModelData=Cloth,obj\\char\\g_qingyi\\g_qingyi\r\n"
            "MainType=2\r\nSubType=1\r\n"
            "\r\n[NormalCloth]\r\n"
            "Name=普通风物志\r\n"
            "MaleModelData=Cloth,obj\\char\\g_feixue\\g_feixue\r\n"
            "FemaleModelData=Cloth,obj\\char\\g_feixue\\g_feixue\r\n"
            "MainType=2\r\nSubType=1\r\n"
        )
        write_package(pkg_path, [
            WriteEntry(name, text.encode("gbk") if name == card_name else data)
            for name, data in entries
        ])
        clear_asset_index(res)
        cat = catalog_mod.load_catalog(res)
        labels = [it.label for it in cat.items]
        assert "万影境天-武道风物志" not in labels, labels
        assert not any("武道" in it.name or "万影镜天" in it.name
                       for it in cat.items), labels
        assert "普通风物志" in labels, labels
        assert any("武道风物志" in w and "万影镜天" in w
                   for w in cat.warnings), cat.warnings
        clear_asset_index(res)
        print("wudao catalog hidden OK")


def test_weapon_model_mapping() -> None:
    """card.ini 只给逻辑名时，按 playerweapon 的 Model= 映射到真实模型。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        model = r"res\obj\weapon\sword_card_035\sword_card_035.xmod"
        model_033 = r"res\obj\weapon\sword_card_033\sword_card_033.xmod"
        sheath = r"res\obj\weapon\sword_card_035_sheath01\sword_card_035_sheath01.xmod"
        write_package(res / "obj_weapon.package", [
            WriteEntry(model, b"MODEL"),
            WriteEntry(model_033, b"MODEL-033"),
            WriteEntry(sheath, b"SHEATH"),
        ])
        weapon_ini = (
            "[sword_card_039]\r\n"
            "Model=obj\\weapon\\sword_card_035\\sword_card_035.xmod\r\n"
            "[sword_card_035]\r\n"
            "Model=obj\\weapon\\sword_card_033\\sword_card_033.xmod\r\n"
            "[sword_card_039_sheath01]\r\n"
            "Model=obj\\weapon\\sword_card_035_sheath01\\sword_card_035_sheath01.xmod\r\n"
        )
        write_package(res / "ini.package", [
            WriteEntry(r"res\ini\effect\playerweapon\weapon_2h.ini",
                       weapon_ini.encode("latin-1")),
        ])
        clear_asset_index(res)

        assert resolve_model_path(res, "sword_card_039", "Weapon") == model
        # 同名文件存在时也以映射为准：card 191 的 sword_card_035 实际是 033。
        assert resolve_model_path(res, "sword_card_035", "Weapon") == model_033
        assert resolve_model_path(res, model, "Weapon") == model

        # 映射文件变化后，缓存按包签名失效并重新读取。
        weapon_ini2 = weapon_ini.replace(
            "obj\\weapon\\sword_card_035\\sword_card_035.xmod",
            "obj\\weapon\\sword_card_068\\sword_card_068.xmod")
        write_package(res / "obj_weapon.package", [
            WriteEntry(r"res\obj\weapon\sword_card_068\sword_card_068.xmod",
                       b"MODEL-068"),
        ])
        write_package(res / "ini.package", [
            WriteEntry(r"res\ini\effect\playerweapon\weapon_2h.ini",
                       weapon_ini2.encode("latin-1")),
        ])
        clear_asset_index(res)
        assert resolve_model_path(res, "sword_card_039", "Weapon") == (
            r"res\obj\weapon\sword_card_068\sword_card_068.xmod")
        clear_asset_index(res)
        print("weapon model mapping OK")


def test_accessories() -> None:
    """风物志饰品：MainType=5 的五个部位统一归类，composite 入口可解析。"""
    assert catalog_mod.classify_card("5", "", "2") == (
        "饰品", "风物志", "腰部")
    assert catalog_mod.classify_card("5", "", "1") == (
        "饰品", "风物志", "手部")
    assert catalog_mod.classify_card("5", "", "3") == (
        "饰品", "风物志", "背部")
    assert catalog_mod.classify_card("5", "", "4") == (
        "饰品", "风物志", "披风")
    assert catalog_mod.classify_card("5", "", "5") == (
        "饰品", "风物志", "面具")
    # 未知部位仍归“其他”，不会混进饰品列表。
    assert catalog_mod.classify_card("5", "", "9") == ("其他", "", "")

    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        waist_model = r"res\obj\part\part_waist_1_60\part_waist_1_60.xmod"
        back_model = r"res\obj\part\part_back_1_45\part_back_1_45a.xmod"
        write_package(res / "obj_other.package", [
            WriteEntry(waist_model, b"XVAM-WAIST"),
            WriteEntry(back_model, b"XVAM-BACK"),
            WriteEntry(
                r"res\obj\part\part_waist_1_60\composite.ini",
                b"[COMPOSITE]\r\n"
                b"Model=obj\\part\\part_waist_1_60\\part_waist_1_60.xmod\r\n"),
        ])
        # 背部 / 手部饰品的 card.ini 只写逻辑键，真实模型在 ini\card 下。
        write_package(res / "ini.package", [
            WriteEntry(
                r"res\ini\card\back_37.ini",
                b"Model=obj\\part\\part_back_1_45\\part_back_1_45a.xmod\r\n"),
        ])
        write_package(res / "gui_special.package", [
            WriteEntry(r"res\gui\special\card\900.png", b"CARD-900"),
            WriteEntry(r"res\gui\special\card\903.png", b"CARD-903"),
        ])
        clear_asset_index(res)
        assert resolve_model_path(
            res, r"obj\part\part_waist_1_60\composite", "Waist",
        ) == waist_model
        assert resolve_model_path(res, "back_37", "back") == back_model

        card = {
            "900": {
                "MainType": "5",
                "SubType": "2",
                "Name": "测试腰饰",
                "MaleModelData": r"Waist,obj\part\part_waist_1_60\composite",
                "FemaleModelData": r"Waist,obj\part\part_waist_1_60\composite",
            },
            "901": {
                "MainType": "5",
                "SubType": "1",
                "Name": "测试手饰",
                "MaleModelData": r"Waist,obj\part\part_waist_1_60\composite",
                "FemaleModelData": r"Waist,obj\part\part_waist_1_60\composite",
            },
            "902": {
                "MainType": "5",
                "SubType": "3",
                "Name": "测试背饰",
                "MaleModelData": "back,back_37",
                "FemaleModelData": "back,back_37",
            },
            "903": {
                "MainType": "5",
                "SubType": "5",
                "Name": "测试面具",
                "MaleFaceBuffEffectID": "buf_fwz_b_face49",
                "FemaleFaceBuffEffectID": "buf_fwz_g_face49",
            },
        }
        items, _unresolved = catalog_mod._build_card_items(res, card, {}, {})
        waist = next(item for item in items if item.key == "card:900")
        hand = next(item for item in items if item.key == "card:901")
        back = next(item for item in items if item.key == "card:902")
        mask = next(item for item in items if item.key == "card:903")
        assert waist.category == "饰品"
        assert waist.subcategory == "风物志"
        assert waist.detail_type == "腰部"
        assert waist.equip_type == "风物志·腰部"
        assert waist.type_label == "风物志·腰部"
        assert waist.icon == r"res\gui\special\card\900.png"
        assert waist.model == waist_model
        assert hand.category == "饰品"
        assert hand.detail_type == "手部"
        # 逻辑键必须解析成真实模型，不能留下“模型缺失”。
        assert back.has_model
        assert not back.missing_models
        assert back.detail_type == "背部"
        assert back.model == back_model
        # 面具没有模型字段，靠 FaceBuffEffectID 实现，不能算“模型缺失”。
        assert not mask.has_model
        assert mask.missing_models == []
        assert mask.face_effect_id == "buf_fwz_b_face49"

        cat = swapper.Catalog(res_dir=res, items=items, data_dir=res)
        got = cat.filter("", category="饰品", subcategory="风物志")
        assert sorted(item.key for item in got) == [
            "card:900", "card:901", "card:902", "card:903"]
        got = cat.filter("", category="饰品", detail_type="腰部")
        assert [item.key for item in got] == ["card:900"]
        assert swapper.validate_pair(waist, waist) == ""
        assert "细分" in swapper.validate_pair(waist, hand) or \
            "部位" in swapper.validate_pair(waist, hand)

        rec = SwapRecord(source_key=waist.key, source_label=waist.label,
                         source_type=waist.equip_type)
        assert rec.category == "饰品"
        clear_asset_index(res)
        print("accessories OK")


def test_card_effect_xml() -> None:
    """card<ID> 动作特效：复制、替换、删除。"""
    xml = (
        "<Effect>\n"
        '\t<EffectItem Name="card649" ActionEndDelete="true">\n'
        "\t\t<!--冰晶莲华-->\n"
        '\t\t<SubEffect Type="0" Self="true" Point="cloth_Q22" '
        'Model="light_move_1395" Loop="true" BeginTime="0.0" '
        'LifeTime="-1" FollowAngle="true"/>\n'
        "\t</EffectItem>\n"
        "</Effect>\n"
    )
    assert effectplan.parse_card_effect_models(xml) == {
        "649": ["light_move_1395"]}

    copied, changed = effectplan.swap_card_effect(xml, "649", "600")
    assert changed
    assert 'Name="card600"' in copied
    assert 'Name="card649"' in copied
    assert "light_move_1395" in copied

    removed, changed = effectplan.swap_card_effect(copied, "999", "600")
    assert changed
    assert 'Name="card600"' not in removed

    same, changed = effectplan.swap_card_effect(xml, "649", "649")
    assert not changed and same == xml
    print("card effect xml OK")


def test_style_effect_xml() -> None:
    """整套外观武技：只替换原默认块，保留其它 EffectItem，并能精确回滚。"""
    xml = (
        "<Effect>\n"
        '\t<EffectItem Name="CS_em_jdmz01" ActionEndDelete="false">\n'
        '\t\t<SubEffect Type="1" Self="true" Model="CS_em_jdmz01_ysf" '
        'Loop="false"/>\n'
        "\t</EffectItem>\n"
        '\t<EffectItem Name="fwz_CS_em_jdmz01" ActionEndDelete="false">\n'
        '\t\t<SubEffect Type="1" Self="true" Model="light_move_1380a_ys" '
        'Loop="false"/>\n'
        "\t</EffectItem>\n"
        '\t<EffectItem Name="card649" ActionEndDelete="true">\n'
        '\t\t<SubEffect Type="0" Model="light_move_1395"/>\n'
        "\t</EffectItem>\n"
        "</Effect>\n"
    )
    new, changed, originals = effectplan.apply_style_effects(xml, "2005")
    assert changed and set(originals) == {"CS_em_jdmz01"}
    blocks = effectplan.effect_blocks(new)
    assert "light_move_1380a_ys" in blocks["CS_em_jdmz01"]
    assert "light_move_1395" in blocks["card649"]

    reverted, changed = effectplan.revert_style_effects(new, originals)
    assert changed and reverted == xml

    same, changed, empty = effectplan.apply_style_effects(xml, "9999")
    assert not changed and not empty and same == xml
    print("style effect xml OK")


def test_style_sword_2021() -> None:
    """第二套外观：谪仙剑法·春翠（2021），玉裁春 card 1689。"""
    xml = (
        "<Effect>\n"
        '\t<EffectItem Name="wuji_CS_em_ynjf01" ActionEndDelete="false">\n'
        '\t\t<SubEffect Type="1" Self="true" Model="light_move_1134a_ys" '
        'Loop="false"/>\n'
        "\t</EffectItem>\n"
        '\t<EffectItem Name="fwz_CS_em_ynjf01" ActionEndDelete="false">\n'
        '\t\t<SubEffect Type="1" Self="true" Model="light_move_1641_01" '
        'Loop="false"/>\n'
        "\t</EffectItem>\n"
        '\t<EffectItem Name="wuji_CS_em_ynjf08_1" ActionEndDelete="false">\n'
        '\t\t<SubEffect Type="1" Self="true" Model="light_move_1134h_ys01" '
        'Loop="false"/>\n'
        "\t</EffectItem>\n"
        '\t<EffectItem Name="fwz_CS_em_ynjf08a" ActionEndDelete="false">\n'
        '\t\t<SubEffect Type="1" Self="true" Model="light_move_1641h_ys01" '
        'Loop="false"/>\n'
        "\t</EffectItem>\n"
        "</Effect>\n"
    )
    new, changed, originals = effectplan.apply_style_effects(xml, "2021")
    assert changed and set(originals) == {
        "wuji_CS_em_ynjf01", "wuji_CS_em_ynjf08_1"}
    blocks = effectplan.effect_blocks(new)
    assert "light_move_1641_01" in blocks["wuji_CS_em_ynjf01"]
    assert "light_move_1641h_ys01" in blocks["wuji_CS_em_ynjf08_1"]
    reverted, changed = effectplan.revert_style_effects(new, originals)
    assert changed and reverted == xml
    assert "谪仙剑法" in appearance.style_label("2021")
    print("style sword 2021 OK")


def test_style_action_override() -> None:
    """外观武技要把默认动作和变招一起改到 fwz_* 动作段落。"""
    zhaoshi = (
        "[CS_test01]\n"
        "1=jb_1h_01;0;20;-1;-1;1\n"
        "\n[CS_test07]\n"
        "1=jb_1h_07;0;20;-1;-1;1\n"
        "\n[fwz_CS_test01]\n"
        "1=jb_1h_01;0;20;-1;-1;1\n"
        "\n[fwz_CS_test07]\n"
        "1=jb_1h_07;0;20;-1,-1;1\n"
    )
    action_list = (
        "[action_list]\n"
        "CS_test01=skill_actionshow,CS_test01;"
        "wuji_CS_test_actionshow,wuji_CS_test01;"
        "fwz_CS_test_actionshow,fwz_CS_test01\n"
        "CS_test07=skill_actionshow,CS_test07;"
        "wuji_CS_test_actionshow,wuji_CS_test07\n"
    )
    replace_action = (
        "[100]\n"
        "1=202770,fwz_CS_test01;121973,wuji_CS_test01\n"
        "[101]\n"
        "2=202770,fwz_CS_test07\n"
    )
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        write_package(res / "ini.package", [
            WriteEntry(appearance.ZHAOSHI_PLAYER_PATH,
                       zhaoshi.encode("gb18030"))])
        write_package(res / "share.package", [
            WriteEntry(appearance.SKILL_ACTION_LIST_PATH,
                       action_list.encode("gb18030")),
            WriteEntry(appearance.SKILL_REPLACE_ACTION_PATH,
                       replace_action.encode("gb18030"))])
        clear_asset_index(res)

        payloads, patches, unresolved = styleplan.apply_style_actions(
            res, "2016", ("CS_test01", "CS_test07"), "fwz_")
        assert not unresolved, unresolved
        assert set(payloads) == {
            appearance.SKILL_ACTION_LIST_PATH,
            appearance.SKILL_REPLACE_ACTION_PATH}

        new_actions = decode_text(payloads[appearance.SKILL_ACTION_LIST_PATH])
        assert "skill_actionshow,fwz_CS_test01" in new_actions
        assert "wuji_CS_test_actionshow,fwz_CS_test01" in new_actions
        assert "skill_actionshow,fwz_CS_test07" in new_actions

        new_replace = decode_text(
            payloads[appearance.SKILL_REPLACE_ACTION_PATH])
        assert "1=202770,fwz_CS_test01;121973,fwz_CS_test01" in new_replace
        assert "2=202770,fwz_CS_test07" in new_replace

        # 只回滚实际改到的行，不整文件覆盖。
        patch = next(item for item in patches
                     if item["path"] == appearance.SKILL_ACTION_LIST_PATH)
        reverted, changed = effectplan.revert_style_patch(
            new_actions, patch)
        assert changed and reverted == action_list

        # 变体层级：wuji / hj 优先保留到外观同名动作。
        available = {
            "fwz_CS_test05", "fwz_wuji_CS_test05",
            "fwz_hj_CS_test05", "fwz_wuji_hj_CS_test05",
        }
        assert styleplan._target_action(
            "CS_test05", "fwz_", ("CS_test05",), available) == \
            "fwz_CS_test05"
        assert styleplan._target_action(
            "wuji_CS_test05", "fwz_", ("CS_test05",), available) == \
            "fwz_wuji_CS_test05"
        assert styleplan._target_action(
            "hj_CS_test05", "fwz_", ("CS_test05",), available) == \
            "fwz_hj_CS_test05"
        assert styleplan._target_action(
            "wuji_hj_CS_test05", "fwz_", ("CS_test05",), available) == \
            "fwz_wuji_hj_CS_test05"
        clear_asset_index(res)
    print("style action override OK")


def test_style_plan_keeps_default_effect_blocks() -> None:
    """整套外观武技必须同时改动作表和默认特效块。

    真实客户端里玩家技能仍可能按服务器下发的默认动作播放，只改
    ``skill_action_list.ini`` 时 2005 金顶绵掌在游戏内看不到变化；
    默认 ``EffectItem`` 的内容替换不能因为动作表可用就被跳过。
    """
    zhaoshi = (
        "[CS_em_jdmz01]\n"
        "1=jb_1h_01;0;20;-1;-1;1\n"
        "\n[fwz_CS_em_jdmz01]\n"
        "1=jb_1h_01;0;20;-1;-1;1\n"
    )
    action_list = (
        "[action_list]\n"
        "CS_em_jdmz01=skill_actionshow,CS_em_jdmz01;"
        "wuji_CS_em_jdmz_actionshow,wuji_CS_em_jdmz01;"
        "fwz_CS_em_jdmz_actionshow,fwz_CS_em_jdmz01\n"
    )
    replace_action = (
        "[3942]\n"
        "78821=201779,wuji_CS_em_jdmz01\n"
    )
    xml = (
        "<Effect>\n"
        '\t<EffectItem Name="CS_em_jdmz01" ActionEndDelete="false">\n'
        '\t\t<SubEffect Type="1" Self="true" Model="CS_em_jdmz01_ysf"/>\n'
        "\t</EffectItem>\n"
        '\t<EffectItem Name="fwz_CS_em_jdmz01" ActionEndDelete="false">\n'
        '\t\t<SubEffect Type="1" Self="true" Model="light_move_1380a_ys"/>\n'
        "\t</EffectItem>\n"
        "</Effect>\n"
    )
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        write_package(res / "share.package", [
            WriteEntry(appearance.SKILL_ACTION_LIST_PATH,
                       action_list.encode("gb18030")),
            WriteEntry(appearance.SKILL_REPLACE_ACTION_PATH,
                       replace_action.encode("gb18030")),
        ])
        write_package(res / "ini.package", [
            WriteEntry(appearance.ZHAOSHI_PLAYER_PATH,
                       zhaoshi.encode("gb18030")),
            WriteEntry(effectplan.ACTION_EFFECT_PATH, xml.encode("utf-8")),
        ])
        clear_asset_index(res)

        item = swapper.ArtItem(
            key="card:649", name="冰晶莲华", qname="649",
            category="饰品", subcategory="风物志", detail_type="腰部")
        cat = swapper.Catalog(res_dir=res, items=[item], data_dir=res)
        plan = swapper.plan_swap(
            cat, item, item, effect_mode=swapper.style_mode("2005"))

        assert not plan.unresolved, plan.unresolved
        assert appearance.SKILL_ACTION_LIST_PATH.lower() in plan.payloads
        assert appearance.SKILL_REPLACE_ACTION_PATH.lower() in plan.payloads
        assert effectplan.ACTION_EFFECT_PATH.lower() in plan.payloads
        assert {patch["path"].lower() for patch in plan.effect_patches} == {
            appearance.SKILL_ACTION_LIST_PATH.lower(),
            appearance.SKILL_REPLACE_ACTION_PATH.lower(),
            effectplan.ACTION_EFFECT_PATH.lower(),
        }

        actions = decode_text(
            plan.payloads[appearance.SKILL_ACTION_LIST_PATH.lower()])
        assert "skill_actionshow,fwz_CS_em_jdmz01" in actions
        blocks = effectplan.effect_blocks(
            plan.payloads[effectplan.ACTION_EFFECT_PATH.lower()].decode("utf-8"))
        assert "light_move_1380a_ys" in blocks["CS_em_jdmz01"]
        clear_asset_index(res)
    print("style plan keeps default effect blocks OK")


def test_style_batch_merges_different_styles() -> None:
    """同一批里的不同外观风格要自动合并共享动作文件，而不是要求分次。"""
    zhaoshi = (
        "[CS_em_jdmz01]\n1=jb_1h_01;0;20;-1;-1;1\n"
        "\n[fwz_CS_em_jdmz01]\n1=jb_1h_01;0;20;-1;-1;1\n"
        "\n[fwz_CS_em_ynjf01]\n1=jb_1h_01;0;20;-1;-1;1\n"
    )
    action_list = (
        "[action_list]\n"
        "CS_em_jdmz01=skill_actionshow,CS_em_jdmz01;"
        "wuji_CS_em_jdmz_actionshow,wuji_CS_em_jdmz01;"
        "fwz_CS_em_jdmz_actionshow,fwz_CS_em_jdmz01\n"
        "CS_em_ynjf01=skill_actionshow,CS_em_ynjf01;"
        "wuji_CS_em_ynjf_actionshow,wuji_CS_em_ynjf01;"
        "fwz_CS_em_ynjf_actionshow,fwz_CS_em_ynjf01\n"
    )
    replace_action = (
        "[3942]\n78821=201779,wuji_CS_em_jdmz01\n"
        "[4000]\n90001=202770,wuji_CS_em_ynjf01\n"
    )
    xml = (
        "<Effect>\n"
        '\t<EffectItem Name="CS_em_jdmz01" ActionEndDelete="false">\n'
        '\t\t<SubEffect Type="1" Self="true" Model="CS_em_jdmz01_ysf"/>\n'
        "\t</EffectItem>\n"
        '\t<EffectItem Name="fwz_CS_em_jdmz01" ActionEndDelete="false">\n'
        '\t\t<SubEffect Type="1" Self="true" Model="light_move_1380a_ys"/>\n'
        "\t</EffectItem>\n"
        '\t<EffectItem Name="wuji_CS_em_ynjf01" ActionEndDelete="false">\n'
        '\t\t<SubEffect Type="1" Self="true" Model="light_move_1134a_ys"/>\n'
        "\t</EffectItem>\n"
        '\t<EffectItem Name="fwz_CS_em_ynjf01" ActionEndDelete="false">\n'
        '\t\t<SubEffect Type="1" Self="true" Model="light_move_1641_01"/>\n'
        "\t</EffectItem>\n"
        "</Effect>\n"
    )
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        write_package(res / "share.package", [
            WriteEntry(appearance.SKILL_ACTION_LIST_PATH,
                       action_list.encode("gb18030")),
            WriteEntry(appearance.SKILL_REPLACE_ACTION_PATH,
                       replace_action.encode("gb18030")),
        ])
        write_package(res / "ini.package", [
            WriteEntry(appearance.ZHAOSHI_PLAYER_PATH,
                       zhaoshi.encode("gb18030")),
            WriteEntry(effectplan.ACTION_EFFECT_PATH, xml.encode("utf-8")),
        ])
        clear_asset_index(res)

        jdmz = swapper.ArtItem(
            key="card:649", name="冰晶莲华", qname="649",
            category="饰品", subcategory="风物志", detail_type="腰部",
            male_model="waist_a", female_model="waist_a")
        ynjf = swapper.ArtItem(
            key="card:1689", name="玉裁春", qname="1689",
            category="饰品", subcategory="风物志", detail_type="腰部",
            male_model="waist_b", female_model="waist_b")
        cat = swapper.Catalog(res_dir=res, items=[jdmz, ynjf], data_dir=res)
        batch = swapper.plan_batch(
            cat, [(jdmz, jdmz), (ynjf, ynjf)],
            effect_mode=swapper.EFFECT_MODE_STYLE)

        assert not batch.conflicts, batch.conflicts
        assert batch.style_ids == ["2005", "2021"]
        effect_key = effectplan.ACTION_EFFECT_PATH.lower()
        action_key = appearance.SKILL_ACTION_LIST_PATH.lower()
        replace_key = appearance.SKILL_REPLACE_ACTION_PATH.lower()
        # 合并结果要写回每个计划，覆盖层最后一次写入不会丢前一套风格。
        assert batch.plans[0].payloads[effect_key] == \
            batch.plans[1].payloads[effect_key]
        assert batch.plans[0].payloads[action_key] == \
            batch.plans[1].payloads[action_key]
        assert batch.plans[0].payloads[replace_key] == \
            batch.plans[1].payloads[replace_key]

        blocks = effectplan.effect_blocks(
            batch.plans[0].payloads[effect_key].decode("utf-8"))
        assert "light_move_1380a_ys" in blocks["CS_em_jdmz01"]
        assert "light_move_1641_01" in blocks["wuji_CS_em_ynjf01"]
        actions = decode_text(batch.plans[0].payloads[action_key])
        assert "skill_actionshow,fwz_CS_em_jdmz01" in actions
        assert "skill_actionshow,fwz_CS_em_ynjf01" in actions
        replace = decode_text(batch.plans[0].payloads[replace_key])
        assert "78821=201779,fwz_CS_em_jdmz01" in replace
        assert "90001=202770,fwz_CS_em_ynjf01" in replace

        # 各自只记录自己改到的行；恢复其中一项不会撤销另一套风格。
        own_patches = [
            (plan.style_id, {patch["path"].lower() for patch in plan.effect_patches})
            for plan in batch.plans]
        assert own_patches == [
            ("2005", {action_key, replace_key, effect_key}),
            ("2021", {action_key, replace_key, effect_key}),
        ]
        first_patch = next(
            patch for patch in batch.plans[0].effect_patches
            if patch["path"].lower() == action_key)
        reverted, changed = effectplan.revert_style_patch(actions, first_patch)
        assert changed
        assert "skill_actionshow,CS_em_jdmz01" in reverted
        assert "skill_actionshow,fwz_CS_em_ynjf01" in reverted

        first_xml_patch = next(
            patch for patch in batch.plans[0].effect_patches
            if patch["path"].lower() == effect_key)
        reverted_xml, changed = effectplan.revert_style_patch(
            batch.plans[0].payloads[effect_key].decode("utf-8"),
            first_xml_patch)
        assert changed
        reverted_blocks = effectplan.effect_blocks(reverted_xml)
        assert "light_move_1380a_ys" not in reverted_blocks["CS_em_jdmz01"]
        assert "light_move_1641_01" in reverted_blocks["wuji_CS_em_ynjf01"]
        clear_asset_index(res)
    print("style batch merge OK")


def test_merge_style_patches() -> None:
    """补充映射后再次应用时，应把旧记录里的原始块并进新记录。"""
    plan = swapper.SwapPlan(
        package=Path("unused"),
        replacements=[("actioneffect.xml", "style:2021")],
        style_id="2021",
        effect_patches=[{
            "path": "actioneffect.xml",
            "style": "2021",
            "originals": {"wuji_CS_em_ynjf08_1": "new-08"},
        }])
    old = [
        {"path": "actioneffect.xml", "style": "2021",
         "originals": {"wuji_CS_em_ynjf01": "old-01"}},
        {"path": "actioneffect.xml", "style": "2005",
         "originals": {"CS_em_jdmz01": "other-style"}},
    ]
    swapper.merge_style_patches(plan, old)
    assert plan.effect_patches[0]["originals"] == {
        "wuji_CS_em_ynjf08_1": "new-08",
        "wuji_CS_em_ynjf01": "old-01",
    }
    print("merge style patches OK")


def test_dynamic_style_discovery() -> None:
    """wuji.ini + actioneffect.xml 应能自动发现未内置的外观风格。"""
    wuji = (
        "[wuji_skill_waiguan]\r\n"
        "CS_demo_abc01=9999,9998\r\n"
        "CS_demo_abc02=9999,9998\r\n"
    )
    effects = (
        "<Effect>\r\n"
        '<EffectItem Name="CS_demo_abc01"></EffectItem>\r\n'
        '<EffectItem Name="CS_demo_abc02"></EffectItem>\r\n'
        '<EffectItem Name="fwz_CS_demo_abc01"></EffectItem>\r\n'
        '<EffectItem Name="fwz_CS_demo_abc02"></EffectItem>\r\n'
        "</Effect>\r\n"
    )
    tool = (
        "[book_fwz_demo9999]\r\n"
        "WuJiIndex=9999\r\n"
        "UseCondition=1\r\n"
        "\r\n"
        "[book_fwz_demo9998]\r\n"
        "WuJiIndex=9998\r\n"
        "UseCondition=1\r\n"
    )
    conditions = (
        "[1]\r\n"
        "Name=CardRec\r\n"
        "Para1=123\r\n"
    )
    strings = (
        "book_fwz_demo9999=演示风格一\r\n"
        "book_fwz_demo9998=演示风格二\r\n"
    )
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        write_package(res / "share.package", [
            WriteEntry(appearance.WUJI_PATH, wuji.encode("gbk")),
            WriteEntry(r"res\ini\effect\effectcontent\actioneffect.xml",
                       effects.encode("utf-8")),
            WriteEntry(appearance.TOOL_ITEM_PATH, tool.encode("gbk")),
            WriteEntry(appearance.CONDITION_PATH, conditions.encode("gbk")),
            WriteEntry(appearance.STRINGNAME_PATH, strings.encode("utf-8")),
        ])
        clear_asset_index(res)
        styles = appearance.styles_for_res(res)
        style = styles.get("9999")
        assert style is not None
        assert style.label == "演示风格一"
        assert not style.verified
        assert (style.matched, style.total, style.effect_count) == (2, 2, 2)
        assert "9998" in styles
        assert styles["9998"].label == "演示风格二"
        assert appearance.style_for_item_key("card:123", res) == "9999"
        assert appearance.style_options_for_item_key("card:123", res) == [
            "9999", "9998"]
        assert swapper.is_style_mode("style:9998")
        assert swapper.style_id_from_mode("style:9998") == "9998"
        assert swapper.style_mode("9998") == "style:9998"
        assert not swapper.is_style_mode(swapper.EFFECT_MODE_CARD)
        clear_asset_index(res)
    print("dynamic style discovery OK")


def test_appearance_card_resolver() -> None:
    """外观书 UseCondition=CardRec 应能自动解析出 card:<ID> -> style。"""
    tool = (
        "[book_fwz_CS_em_jdmz01]\r\n"
        "WuJiIndex=2005\r\n"
        "UseCondition=201790\r\n"
        "\r\n"
        "[book_fwz_CS_em_ynjf2021]\r\n"
        "WuJiIndex=2021\r\n"
        "UseCondition=203616\r\n"
    )
    conditions = (
        "[201790]\r\n"
        "Type=8\r\n"
        "Name=CardRec\r\n"
        "Para1=649\r\n"
        "min=1\r\n"
        "\r\n"
        "[203616]\r\n"
        "Type=8\r\n"
        "Name=CardRec\r\n"
        "Para1=1689\r\n"
        "min=1\r\n"
    )
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        write_package(res / "share.package", [
            WriteEntry(appearance.TOOL_ITEM_PATH, tool.encode("gbk")),
            WriteEntry(appearance.CONDITION_PATH, conditions.encode("gbk")),
        ])
        clear_asset_index(res)
        mapping = appearance.discovered_item_styles(res)
        assert mapping.get("card:649") == "2005"
        assert mapping.get("card:1689") == "2021"
        assert appearance.style_for_item_key("card:1689", res) == "2021"
        clear_asset_index(res)
    print("appearance card resolver OK")


def test_appearance_card_filter() -> None:
    """外观书优先按 desc2 的卡牌名绑定，并过滤只有通用动作的武器卡。"""
    tool = (
        "[book_fwz_A]\r\n"
        "WuJiIndex=9001\r\n"
        "UseCondition=c1\r\n"
        "\r\n"
        "[book_fwz_B]\r\n"
        "WuJiIndex=9002\r\n"
        "UseCondition=c2\r\n"
        "\r\n"
        "[book_fwz_C]\r\n"
        "WuJiIndex=9003\r\n"
        "UseCondition=c3\r\n"
        "\r\n"
        "[book_fwz_D]\r\n"
        "WuJiIndex=9004\r\n"
        "UseCondition=c4\r\n"
    )
    conditions = (
        "[c1]\r\nName=CardRec\r\nPara1=777\r\n"
        "[c2]\r\nName=CardRec\r\nPara1=778\r\n"
        "[c3]\r\nName=CardRec\r\nPara1=779\r\n"
        "[c4]\r\nName=CardRec\r\nPara1=780\r\n"
    )
    cards = (
        "[777]\r\nMainType=1\r\nMainSkillID=fwz_weapon_777\r\nName=专属外观\r\n"
        "[778]\r\nMainType=1\r\nMainSkillID=fwz_weapon_daojian\r\nName=通用武器\r\n"
        "[779]\r\nMainType=5\r\nSubType=2\r\nName=饰品外观\r\n"
        "[780]\r\nMainType=5\r\nSubType=2\r\nName=前置饰品\r\n"
        "[781]\r\nMainType=5\r\nSubType=2\r\nName=正确卡牌\r\n"
    )
    strings = (
        "card_item_777=专属外观\r\n"
        "card_item_778=通用武器\r\n"
        "card_item_779=饰品外观\r\n"
        "card_item_780=前置饰品\r\n"
        "card_item_781=正确卡牌\r\n"
        "card_item_10777=前置饰品\r\n"
    )
    desc = (
        "desc_fwz_A9001=解锁风物志卡牌【专属外观】后领取\r\n"
        "desc_fwz_B9002=解锁风物志卡牌【通用武器】后领取\r\n"
        "desc_fwz_C9003=解锁风物志卡牌【饰品外观】后领取\r\n"
        "desc_fwz_D9004=解锁风物志卡牌【正确卡牌】后领取\r\n"
    )
    effects = (
        "<Effect>\r\n"
        '<EffectItem Name="fwz_weapon_777a"></EffectItem>\r\n'
        '<EffectItem Name="light_move_541"></EffectItem>\r\n'
        "</Effect>\r\n"
    )
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        write_package(res / "share.package", [
            WriteEntry(appearance.TOOL_ITEM_PATH, tool.encode("gbk")),
            WriteEntry(appearance.CONDITION_PATH, conditions.encode("gbk")),
            WriteEntry(appearance.CARD_PATH, cards.encode("gbk")),
            WriteEntry(appearance.STRINGNAME_PATH, strings.encode("utf-8")),
            WriteEntry(appearance.DESC2_PATH, desc.encode("utf-8")),
            WriteEntry(r"res\ini\effect\effectcontent\actioneffect.xml",
                       effects.encode("utf-8")),
        ])
        clear_asset_index(res)
        mapping = appearance.discovered_item_styles(res)
        assert mapping.get("card:777") == "9001"       # 武器有专属特效
        assert "card:778" not in mapping               # 只有通用刀剑动作
        assert mapping.get("card:779") == "9003"       # 饰品没有 MainSkillID
        assert mapping.get("card:781") == "9004"       # desc2 优先于 UseCondition
        assert "card:780" not in mapping
        clear_asset_index(res)
    print("appearance card filter OK")


def test_waist_effect_swap() -> None:
    """冰晶莲华的模型自带特效 + card649 动作特效要随腰饰换装。"""
    xml = (
        "<Effect>\n"
        '\t<EffectItem Name="card649" ActionEndDelete="true">\n'
        "\t\t<!--冰晶莲华-->\n"
        '\t\t<SubEffect Type="0" Self="true" Point="cloth_Q22" '
        'Model="light_move_1395" Loop="true" BeginTime="0.0" '
        'LifeTime="-1" FollowAngle="true"/>\n'
        "\t</EffectItem>\n"
        '\t<EffectItem Name="CS_em_jdmz01" ActionEndDelete="false">\n'
        '\t\t<SubEffect Type="1" Self="true" Model="CS_em_jdmz01_ysf" '
        'Loop="false"/>\n'
        "\t</EffectItem>\n"
        '\t<EffectItem Name="fwz_CS_em_jdmz01" ActionEndDelete="false">\n'
        '\t\t<SubEffect Type="1" Self="true" Model="light_move_1380a_ys" '
        'Loop="false"/>\n'
        "\t</EffectItem>\n"
        "</Effect>\n"
    )
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        target_composite = (
            "[COMPOSITE]\r\n"
            "Action=obj\\part\\part_waist_1_60\\action.ini\r\n"
            "DefaultAction=part_waist_1_60\r\n"
            "Model=obj\\part\\part_waist_1_60\\part_waist_1_60.xmod\r\n"
            "EffectModel=\r\n"
        )
        source_composite = (
            "[COMPOSITE]\r\n"
            "Action=obj\\part\\part_waist_2_64\\action.ini\r\n"
            "DefaultAction=part_waist_2_64\r\n"
            "Model=obj\\part\\part_waist_2_64\\part_waist_1_64.xmod\r\n"
            "EffectModel=obj\\part\\part_waist_2_64\\effectmodel.ini\r\n"
        )
        effect_model = (
            "[part_waist_2_64]\r\n"
            "Type=EffectModel\r\n"
            "File=ini\\effect\\model.ini\r\n"
            "Name=light_move_1395\r\n"
            "LinkPoint=Model::ZZZ01\r\n"
        )
        write_package(res / "obj_other.package", [
            WriteEntry(
                r"res\obj\part\part_waist_1_60\composite.ini",
                target_composite.encode("latin-1")),
            WriteEntry(
                r"res\obj\part\part_waist_1_60\part_waist_1_60.xmod",
                b"XVAM-TARGET"),
            WriteEntry(
                r"res\obj\part\part_waist_2_64\composite.ini",
                source_composite.encode("latin-1")),
            WriteEntry(
                r"res\obj\part\part_waist_2_64\effectmodel.ini",
                effect_model.encode("latin-1")),
            WriteEntry(
                r"res\obj\part\part_waist_2_64\part_waist_1_64.xmod",
                b"XVAM-SOURCE"),
            # 老腰饰直接指向 .xmod，没有 composite.ini；常驻特效没有挂载入口。
            WriteEntry(
                r"res\obj\part\part_waist_3_00\part_waist_3_00.xmod",
                b"XVAM-PLAIN"),
        ])
        write_package(res / "ini.package", [
            WriteEntry(effectplan.ACTION_EFFECT_PATH, xml.encode("utf-8")),
        ])
        clear_asset_index(res)
        card = {
            "600": {
                "MainType": "5", "SubType": "2", "Name": "目标腰饰",
                "MaleModelData": r"Waist,obj\part\part_waist_1_60\composite",
                "FemaleModelData": r"Waist,obj\part\part_waist_1_60\composite",
            },
            "649": {
                "MainType": "5", "SubType": "2", "Name": "冰晶莲华",
                "MaleModelData": r"Waist,obj\part\part_waist_2_64\composite",
                "FemaleModelData": r"Waist,obj\part\part_waist_2_64\composite",
            },
        }
        items, _unresolved = catalog_mod._build_card_items(
            res, card, {}, {},
            action_effects=effectplan.parse_card_effect_models(xml))
        target = next(item for item in items if item.key == "card:600")
        source = next(item for item in items if item.key == "card:649")
        assert source.model_effect == "light_move_1395"
        assert source.action_effects == ["light_move_1395"]
        assert source.effect_label == "light_move_1395"
        assert source.appearance_style == "2005"
        assert "金顶绵掌" in source.appearance_label
        assert target.effect_label == ""
        assert target.appearance_style == ""

        cat = swapper.Catalog(res_dir=res, items=items, data_dir=res)
        plan = swapper.plan_swap(cat, target, source)
        target_composite_key = (
            r"res\obj\part\part_waist_1_60\composite.ini").lower()
        assert target_composite_key in plan.payloads
        text = plan.payloads[target_composite_key].decode("latin-1")
        assert ("EffectModel=obj\\part\\part_waist_1_60\\effectmodel.ini"
                in text)
        added = {dst.lower() for _pkg, dst, _src, _data in plan.additions}
        assert r"res\obj\part\part_waist_1_60\effectmodel.ini" in added
        effect_key = effectplan.ACTION_EFFECT_PATH.lower()
        assert effect_key in plan.payloads
        effect_text = plan.payloads[effect_key].decode("utf-8")
        assert 'Name="card600"' in effect_text
        assert "light_move_1395" in effect_text
        assert any(pkg.name == "ini.package" for pkg in plan.packages)

        # 同一批不能有多个目标同时改写 actioneffect.xml，否则后一份会覆盖前一份。
        second = swapper.ArtItem(
            key="card:601", name="第二个腰饰", qname="601",
            category="饰品", subcategory="风物志", detail_type="腰部",
            parts=[swapper.ModelPart("Waist", target.male_model,
                                     target.female_model)])
        conflict = swapper.plan_batch(cat, [(target, source), (second, source)])
        assert conflict.conflicts
        assert "动作特效" in conflict.conflicts[0]

        reverse = swapper.plan_swap(cat, source, target)
        source_composite_key = (
            r"res\obj\part\part_waist_2_64\composite.ini").lower()
        reverse_text = reverse.payloads[source_composite_key].decode("latin-1")
        assert "EffectModel=\r\n" in reverse_text
        reverse_effect = reverse.payloads[effect_key].decode("utf-8")
        assert 'Name="card649"' not in reverse_effect
        assert 'Name="card600"' not in reverse_effect

        # 常驻模式：只写模型自带 EffectModel，不改 actioneffect.xml，
        # 因此不需要外观武技书，也不会再产生“同批多项改动作特效”的冲突。
        persistent = swapper.plan_swap(
            cat, target, source, effect_mode=swapper.EFFECT_MODE_PERSISTENT)
        assert target_composite_key in persistent.payloads
        assert ("EffectModel=obj\\part\\part_waist_1_60\\effectmodel.ini"
                in persistent.payloads[target_composite_key].decode("latin-1"))
        assert effect_key not in persistent.payloads
        assert all(pkg.name != "ini.package" for pkg in persistent.packages)
        persistent_batch = swapper.plan_batch(
            cat, [(target, source), (second, source)],
            effect_mode=swapper.EFFECT_MODE_PERSISTENT)
        assert not persistent_batch.conflicts

        # 整套外观武技：替换默认技能特效，不复制 card<ID>；记录原始块供专用回滚。
        style_plan = swapper.plan_swap(
            cat, target, source, effect_mode=swapper.EFFECT_MODE_STYLE)
        assert style_plan.style_id == "2005"
        assert effect_key in style_plan.payloads
        style_text = style_plan.payloads[effect_key].decode("utf-8")
        style_blocks = effectplan.effect_blocks(style_text)
        assert 'Name="CS_em_jdmz01"' in style_blocks["CS_em_jdmz01"]
        assert "light_move_1380a_ys" in style_blocks["CS_em_jdmz01"]
        assert "light_move_1395" in style_blocks["card649"]
        assert style_plan.effect_patches
        assert style_plan.effect_patches[0]["style"] == "2005"
        assert "CS_em_jdmz01" in style_plan.effect_patches[0]["originals"]
        assert any(src == "style:2005" for _dst, src in style_plan.replacements)

        # 允许“同一物品 → 同一物品”，只应用整套外观、不写模型条目。
        same_item = swapper.plan_swap(
            cat, source, source, effect_mode=swapper.EFFECT_MODE_STYLE)
        assert same_item.style_id == "2005"
        assert effect_key in same_item.payloads
        assert not any("part_waist" in dst for dst, _src in same_item.replacements)

        # 同一风格批量应用不冲突；没有外观映射的项会被明确记录。
        style_batch = swapper.plan_batch(
            cat, [(target, source), (second, source)],
            effect_mode=swapper.EFFECT_MODE_STYLE)
        assert not style_batch.conflicts
        assert style_batch.style_ids == ["2005"]
        no_style = swapper.plan_swap(
            cat, target, second, effect_mode=swapper.EFFECT_MODE_STYLE)
        assert no_style.style_id == ""
        assert any("没有已知外观武技映射" in msg for msg in no_style.unresolved)

        # 目标目录没有 composite.ini 时，外观仍可替换，但常驻特效无法附加；
        # 计划里要留下明确原因，界面据此提示用户。
        plain = swapper.ArtItem(
            key="card:602", name="无 composite 腰饰", qname="602",
            category="饰品", subcategory="风物志", detail_type="腰部",
            parts=[swapper.ModelPart(
                "Waist",
                r"res\obj\part\part_waist_3_00\part_waist_3_00.xmod",
                r"res\obj\part\part_waist_3_00\part_waist_3_00.xmod")])
        plain_plan = swapper.plan_swap(
            cat, plain, source, effect_mode=swapper.EFFECT_MODE_PERSISTENT)
        assert any("无法附加特效" in msg for msg in plain_plan.unresolved)
        clear_asset_index(res)
        print("waist effect swap OK")


def test_card_exclusive_effects() -> None:
    """卡牌专属特效：MainSkillID / FemaleSkillID / effect_id 指向的块要显示。"""
    xml = (
        "<Effect>\n"
        '\t<EffectItem Name="fwz_weapon_1697" ActionEndDelete="true">\n'
        '\t\t<SubEffect Type="1" Model="fwz_weapon_1697"/>\n'
        "\t</EffectItem>\n"
        '\t<EffectItem Name="fwz_cloth_267">\n'
        '\t\t<SubEffect Type="1" Model="light_move_267"/>\n'
        "\t</EffectItem>\n"
        '\t<EffectItem Name="fwz_weapon_386">\n'
        '\t\t<SubEffect Type="1" Model="fwz_weapon_386"/>\n'
        "\t</EffectItem>\n"
        "</Effect>\n"
    )
    named = effectplan.parse_effect_item_models(xml)
    assert named["fwz_weapon_1697"] == ["fwz_weapon_1697"]
    assert named["fwz_cloth_267"] == ["light_move_267"]
    # 原有 card<ID> 解析结果保持不变
    assert effectplan.parse_card_effect_models(xml) == {}

    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        write_package(res / "gui_special.package", [
            WriteEntry(r"res\gui\special\card\1697.png", b"CARD-1697"),
            WriteEntry(r"res\gui\special\card\267.png", b"CARD-267"),
            WriteEntry(r"res\gui\special\card\386.png", b"CARD-386"),
            WriteEntry(r"res\gui\special\card\999.png", b"CARD-999"),
        ])
        # 覆盖层里的旧 actioneffect.xml 不应遮蔽原始包里的新特效块。
        write_package(res / "ini.package", [
            WriteEntry(effectplan.ACTION_EFFECT_PATH, xml.encode("utf-8")),
        ])
        write_package(res / "lypack_override.package", [
            WriteEntry(effectplan.ACTION_EFFECT_PATH, b"<Effect></Effect>"),
        ])
        clear_asset_index(res)
        assert appearance.read_base_asset(
            res, effectplan.ACTION_EFFECT_PATH) == xml.encode("utf-8")

        card = {
            "1697": {
                "MainType": "1", "ItemType": "102", "SubType": "1",
                "Name": "星河剑",
                "MainSkillID": "fwz_weapon_1697",
                "FemaleSkillID": "fwz_weapon_1697",
            },
            "267": {
                "MainType": "2", "ItemType": "180", "SubType": "1",
                "Name": "鬼面修罗衣", "effect_id": "fwz_cloth_267",
            },
            "386": {
                "MainType": "1", "ItemType": "101", "SubType": "1",
                "Name": "归觐刀法",
                "MainSkillID": "fwz_wepaon_386",
                "FemaleSkillID": "fwz_wepaon_386",
            },
            "999": {
                "MainType": "1", "ItemType": "102", "SubType": "1",
                "Name": "缺少特效块",
                "MainSkillID": "fwz_missing_999",
                "FemaleSkillID": "fwz_missing_999",
            },
        }
        items, _unresolved = catalog_mod._build_card_items(
            res, card, {}, {},
            action_effects=effectplan.parse_card_effect_models(xml),
            effect_item_models=effectplan.parse_effect_item_models(xml))
        by_key = {item.key: item for item in items}
        sword = by_key["card:1697"]
        assert sword.exclusive_effects == ["fwz_weapon_1697"]
        assert sword.action_effects == []
        assert sword.effect_label == "fwz_weapon_1697"
        assert sword.matches("fwz_weapon_1697")
        cloth = by_key["card:267"]
        assert cloth.effect_label == "light_move_267"
        typo = by_key["card:386"]
        assert typo.effect_label == "fwz_weapon_386"
        missing = by_key["card:999"]
        assert missing.exclusive_effects == []
        assert missing.effect_label == ""
        clear_asset_index(res)
    print("card exclusive effects OK")


def test_identity_whitelist() -> None:
    """attire_origin.ini 白名单：只保留当前可用身份装，并覆盖分类。"""
    text = (
        "[school_emei]\n"
        "k=1\n"
        "r=emei01\n"
        "r=emei06\n"
        "[shijia_murong]\n"
        "k=7\n"
        "r=cloth_origin_2701\n"
    )
    sections = catalog_mod.parse_r_sections(text)
    meta = catalog_mod.parse_ini(text)
    lookup = catalog_mod.build_identity_whitelist(sections, meta)
    assert lookup["emei06"] == "宗派"
    assert lookup["cloth_origin_2701"] == "世家"

    keep = swapper.ArtItem(
        key="emei06", name="锦云裳", category="服装", subcategory="身份装",
        identity_group="玩法", source_section="emei06")
    hide = swapper.ArtItem(
        key="s_emei_1_g", name="清音装", category="服装", subcategory="身份装",
        identity_group="宗派", source_section="s_emei_1_g")
    shijia = swapper.ArtItem(
        key="b_origin_mrsj_1_1", name="慕容门客", category="服装",
        subcategory="身份装", identity_group="玩法",
        source_section="cloth_origin_2701")
    items, hidden = catalog_mod.filter_identity_items(
        [keep, hide, shijia], lookup)
    assert hidden == 1
    assert [item.key for item in items] == ["emei06", "b_origin_mrsj_1_1"]
    assert keep.identity_group == "宗派"
    assert shijia.identity_group == "世家"
    print("identity whitelist OK")


def test_special_identity_category() -> None:
    """商店在售身份装归入“特殊身份装”，普通成长线和星垂城校服不误收。"""
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        res.mkdir()
        write_package(res / "share.package", [
            WriteEntry(r"res\share\trade\shop.ini", (
                "[shop_test]\n"
                "0=yihuagong02,1,3,0,0,1,6,2930,0\n"
                "0=newem01,1,3,0,0,1,13,14471,0\n"
                "0=wudang09,1,3,0,0,1,1,0,0\n"
                "0=guildlevel01,1,3,0,0,1,0,0,0\n"
                "0=sh_gs_01,1,3,0,0,1,0,0,0\n"
            ).encode("utf-8")),
            WriteEntry(r"res\share\trade\shopsingle.ini", (
                "[Shop_nightcity_005]\n"
                "0=0;item_test\n"
            ).encode("utf-8")),
            WriteEntry(r"res\share\trade\shopsingleconfig.ini", (
                "[item_test]\n"
                "r=cloth_nightwar_001;;;;FIN_PropPoint,5400;113133;1\n"
            ).encode("utf-8")),
            WriteEntry(r"res\share\sweetemploy\shop\shopitem.ini", (
                "[sweetemploy_1_a]\n"
                "yz=100000\n"
            ).encode("utf-8")),
            WriteEntry(r"res\share\task\origin\origin_marry_item.ini", (
                "[origin_marry_item]\n"
                "r=marry_g_03\n"
            ).encode("utf-8")),
            WriteEntry(r"res\share\rule\attributemall\attributemall.ini", (
                "[1]\n"
                "ItemID=dh_origin_9_y\n"
            ).encode("utf-8")),
        ])
        clear_asset_index(res)

        def make(key: str, section: str = "") -> swapper.ArtItem:
            model = rf"res\obj\char\g_{key}\g_{key}.xmod"
            return swapper.ArtItem(
                key=key, name=key, qname=key, category="服装",
                subcategory=catalog_mod.SUB_IDENTITY,
                source_section=section or key, model=model,
                parts=[swapper.ModelPart("Suit", model, model)])

        special = [
            make("yihuagong02"),
            make("nightwar_sf_black", "cloth_nightwar_001"),
            make("sweetemploy_1_a"),
            make("marry_g_03"),
            make("dh_origin_9", "dh_origin_9_y"),
        ]
        normal = [
            make("newem01"),
            make("wudang09"),
            make("guildlevel01"),
            make("sh_gs_01"),
        ]
        items = special + normal
        changed = catalog_mod.mark_special_identity_items(res, items)
        assert changed == len(special), changed
        for item in special:
            assert item.subcategory == catalog_mod.SUB_IDENTITY_SPECIAL, item.key
            assert item.type_label == catalog_mod.SUB_IDENTITY_SPECIAL
            assert item.matches("特殊身份装"), item.key
        for item in normal:
            assert item.subcategory == catalog_mod.SUB_IDENTITY, item.key

        # 普通身份装 ↔ 特殊身份装：同性别可换；小体型与成人装拒绝。
        adult = make("normal_adult")
        small = make("s_qyg_1_g")
        small.parts = [swapper.ModelPart("NewSuit", "", small.model)]
        small._rebuild_search()
        assert swapper.validate_pair(adult, special[0], "female") == ""
        assert "体型" in swapper.validate_pair(adult, small, "female")
        card = swapper.ArtItem(
            key="card", name="风物志", category="服装",
            subcategory=catalog_mod.SUB_CARD_CLOTHING, model=adult.model,
            parts=[swapper.ModelPart("Cloth", adult.model, adult.model)])
        assert "结构" in swapper.validate_pair(special[0], card, "female")
        clear_asset_index(res)
    print("special identity category OK")


def test_identity_grouping() -> None:
    """身份装二级分组：段名 -> 门派名，星垂城三套补进宗派。"""
    attire = (
        "[school_shaolin]\n"
        "k=1\n"
        "r=shaolin01\n"
        "[school_junzi]\n"
        "k=1\n"
        "r=junzi01\n"
        "[newschool_gumu]\n"
        "k=3\n"
        "r=gumu01\n"
    )
    sections = catalog_mod.parse_r_sections(attire)
    meta = catalog_mod.parse_ini(attire)
    labels = {
        "school_shaolin": "少林",
        "school_junzi": "君子堂",
        "school_junzitang": "君子堂",
        "newschool_gumu": "西山古墓",
    }
    rules = catalog_mod.build_identity_rules(sections, meta, labels)
    assert rules["school_shaolin"].subgroup == "少林"
    assert rules["junzi01"].subgroup == "君子堂"
    assert rules["newschool_gumu"].group == "隐世"

    fashion = catalog_mod.parse_r_sections(
        "[school_shaolin]\n"
        "r=newsl01\n"
        "r=newsl02\n"
        "r=newsl03\n"
        "r=newsl10\n"
        "r=shaolin01\n"
        "[school_junzitang]\n"
        "r=newjz01\n"
        "r=newjz02\n"
        "r=newjz03\n"
    )
    added = catalog_mod.add_star_city_rules(rules, fashion, labels)
    assert set(added) == {
        "newsl01", "newsl02", "newsl03",
        "newjz01", "newjz02", "newjz03",
    }
    assert rules["newsl01"].subgroup == "少林"
    assert rules["newjz02"].subgroup == "君子堂"
    assert rules["newjz02"].order == rules["school_junzi"].order
    assert "newsl10" not in rules
    assert catalog_mod._star_city_display_name("newsl01") == "星垂城低级弟子"
    assert catalog_mod._star_city_display_name("newwd03") == "星垂城高级弟子"
    assert catalog_mod._star_city_display_name("newsl10") == ""

    item = catalog_mod.ArtItem(
        key="newsl01", name="星垂城低级弟子", category="服装",
        subcategory="身份装", identity_group="宗派")
    kept, hidden = catalog_mod.filter_identity_items([item], rules)
    assert hidden == 0 and kept == [item]
    assert item.identity_subgroup == "少林"
    assert item.identity_order == rules["newsl01"].order

    # 界面排序：同一门派连续，三档按 低->中->高。
    items = [
        catalog_mod.ArtItem(key="wd2", name="星垂城中级弟子", category="服装",
                            subcategory="身份装", identity_group="宗派",
                            identity_subgroup="武当", identity_order=1,
                            identity_tier=2),
        catalog_mod.ArtItem(key="sl1", name="星垂城低级弟子", category="服装",
                            subcategory="身份装", identity_group="宗派",
                            identity_subgroup="少林", identity_order=0,
                            identity_tier=1),
        catalog_mod.ArtItem(key="sl3", name="星垂城高级弟子", category="服装",
                            subcategory="身份装", identity_group="宗派",
                            identity_subgroup="少林", identity_order=0,
                            identity_tier=3),
        catalog_mod.ArtItem(key="sl2", name="星垂城中级弟子", category="服装",
                            subcategory="身份装", identity_group="宗派",
                            identity_subgroup="少林", identity_order=0,
                            identity_tier=2),
    ]
    cat = swapper.Catalog(
        res_dir=Path("."), data_dir=Path("."), items=items)
    got = cat.filter("", category="服装", subcategory="身份装")
    assert [it.key for it in got] == ["sl1", "sl2", "sl3", "wd2"]
    assert got[0].type_label == "身份装·宗派·少林"
    print("identity grouping OK")


def test_cache_cleanup() -> None:
    """清理缓存只删除缓存目录，返回删除数量与释放空间。"""
    from ly.core.cache import cache_stats, clear_cache, cache_root

    root = cache_root()
    assert root.is_dir()
    assert any(root.rglob("*.cache")), "前面的测试应已经写入缓存"
    files, size = cache_stats()
    assert files > 0 and size > 0
    removed, freed = clear_cache()
    assert removed > 0 and freed > 0
    assert not any(root.rglob("*")), "清理后缓存目录应为空"
    print("cache cleanup OK")


def test_validate_res_dir() -> None:
    """早期校验要明确报出缺少哪个包，而不是只给一条笼统警告。"""
    errors, warnings = swapper.validate_res_dir(DEMO_RES)
    assert not errors, errors
    with tempfile.TemporaryDirectory() as td:
        empty = Path(td)
        errors, _ = swapper.validate_res_dir(empty)
        assert any("obj_char.package" in e for e in errors), errors
    print("validate res dir OK")


def test_gameproc() -> None:
    """进程检测不能把当前进程自己误判成游戏。"""
    if os.name != "nt":
        print("gameproc skipped (non-Windows)")
        return
    from ly.core import gameproc

    original = gameproc.GAME_EXE_NAMES
    try:
        gameproc.GAME_EXE_NAMES = frozenset({Path(sys.executable).name.lower()})
        current = f"PID {os.getpid()}"
        assert all(current not in hit for hit in gameproc.find_game_processes())
        assert all(current not in hit
                   for hit in gameproc.find_game_processes(
                       Path(sys.executable).parent))
    finally:
        gameproc.GAME_EXE_NAMES = original
    print("gameproc OK")


def test_links() -> None:
    """发布链接：固定资源名、加速线路、前缀斜杠兼容。"""
    from ly import links

    assert links.ASSET_NAME.endswith(".zip")
    assert links.releases_url().endswith("/releases/latest")
    asset = links.latest_asset_url()
    assert asset.endswith("/releases/latest/download/" + links.ASSET_NAME)
    bust = links.latest_asset_url(cache_bust=True)
    assert bust.startswith(asset) and "?t=" in bust

    assert (links.accelerated_url("https://ghfast.top/", asset)
            == "https://ghfast.top/" + asset)
    assert (links.accelerated_url("https://ghfast.top", asset)
            == "https://ghfast.top/" + asset)

    routes = links.proxy_links(asset)
    assert len(routes) == len(links.ACCELERATORS) >= 2
    assert len({acc.prefix for acc in links.ACCELERATORS}) == len(links.ACCELERATORS)
    for (name, url), acc in zip(routes, links.ACCELERATORS):
        assert name == acc.name
        assert url == acc.prefix.rstrip("/") + "/" + asset
    assert links.is_configured() == (
        bool(links.OWNER) and bool(links.REPO)
        and not links.OWNER.startswith("YOUR_"))
    print("links OK")


def test_updater() -> None:
    """版本检查：解析、比较、线路回退与失败兜底。"""
    from ly import links, updater

    version_url = links.latest_version_url()
    assert version_url.endswith(
        "/releases/latest/download/" + links.VERSION_ASSET_NAME)
    version_bust = links.latest_version_url(cache_bust=True)
    assert version_bust.startswith(version_url) and "?t=" in version_bust

    assert updater.parse_version("\ufeff v2.1.3 \r\n") == (2, 1, 3)
    assert updater.parse_version("2.1") == (2, 1)
    for bad in ("", "v", "2.1.x", "2.1.3-beta", "not a version"):
        assert updater.parse_version(bad) is None, bad

    assert updater.is_newer("2.1.3", "2.1.2")
    assert updater.is_newer("2.1.10", "2.1.9")
    assert updater.is_newer("v2.2", "2.1.9")
    assert not updater.is_newer("2.1.2", "2.1.2")
    assert not updater.is_newer("2.1.2", "2.1.2.0")
    assert not updater.is_newer("2.1.1", "2.1.2")
    assert not updater.is_newer("bad", "2.1.2")
    assert not updater.is_newer("2.1.3", "bad")

    urls = updater.version_urls()
    assert urls[0].startswith("https://github.com/")
    assert len(urls) == 1 + len(links.ACCELERATORS)
    for url, acc in zip(urls[1:], links.ACCELERATORS):
        assert url.startswith(acc.prefix.rstrip("/") + "/")

    class _FakeResp:
        def __init__(self, data: bytes) -> None:
            self._data = data

        def read(self, n: int = -1) -> bytes:
            return self._data[:n]

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    original = updater.urllib.request.urlopen
    calls: list[str] = []

    def fake_urlopen(request, timeout=0):
        calls.append(request.full_url)
        if len(calls) == 1:
            raise OSError("blocked")
        if len(calls) == 2:
            return _FakeResp(b"<html>proxy error</html>")
        return _FakeResp(b"\xef\xbb\xbf2.1.3\r\n")

    try:
        updater.urllib.request.urlopen = fake_urlopen
        got = updater.fetch_latest_version(
            ["https://example.invalid/1", "https://example.invalid/2",
             "https://example.invalid/3"], timeout=0.1)
        assert got == "2.1.3", got
        assert calls == ["https://example.invalid/1",
                         "https://example.invalid/2",
                         "https://example.invalid/3"], calls

        def fail_urlopen(request, timeout=0):
            raise OSError("offline")

        updater.urllib.request.urlopen = fail_urlopen
        assert updater.fetch_latest_version(
            ["https://example.invalid/1", "https://example.invalid/2"],
            timeout=0.1) is None
    finally:
        updater.urllib.request.urlopen = original
    print("updater OK")


def test_changelog() -> None:
    """更新日志、客户简版与版本号必须一致。"""
    import importlib.util
    import re

    from ly.changelog import PENDING, RELEASES
    from ly.version import APP_VERSION

    assert RELEASES, "更新日志不能为空"
    assert RELEASES[0].version == APP_VERSION, (RELEASES[0].version, APP_VERSION)
    # 客户版只讲新增 / 修复，不允许出现文件名、扩展名、路径或内部字段。
    internal_detail = re.compile(
        r"\.(?:ini|xml|package|patch|xmod|dds|png|jpe?g|py|json)\b"
        r"|\\|%[A-Z]+%|_[a-z0-9]",
        re.IGNORECASE,
    )
    for release in RELEASES:
        assert release.version and release.date, release
        assert release.notes, f"{release.version} 缺少客户版更新说明"
        assert release.sections, f"{release.version} 没有任何内部条目"
        for title, items in release.notes + release.sections:
            assert title and items, (release.version, title)
        for title, items in release.notes:
            for item in items:
                assert not internal_detail.search(item), (
                    "客户版更新说明不应包含文件名 / 字段名", release.version, item)
    for change in PENDING:
        assert change.date and change.notes and change.sections, change

    spec = importlib.util.spec_from_file_location(
        "make_changelog", ROOT / "tools" / "make_changelog.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    customer = (ROOT / "更新说明.md").read_text(encoding="utf-8")
    assert customer == mod.render_customer(), (
        "更新说明.md 已过期，请运行 tools/make_changelog.py")
    internal = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert internal == mod.render_internal(), (
        "CHANGELOG.md 已过期，请运行 tools/make_changelog.py")
    print("changelog OK")


def test_iniedit_patch() -> None:
    """ini 行补丁必须保留原编码 / CRLF，并且只改目标行。"""
    raw = "[s]\r\nA=old\r\nB=keep\r\n".encode("gb18030")
    patches = [{"section": "s", "key": "A",
                "original": "old", "applied": "new"}]
    out = iniedit.apply_patches(raw, patches)
    assert iniedit.read_value(out, "s", "A") == "new"
    assert out.split(b"\r\n")[2] == b"B=keep", out
    assert patches[0]["original_line"] == "A=old"
    assert patches[0]["applied_line"] == "A=new"
    assert iniedit.revert_patches(out, patches) == raw

    bom_raw = b"\xef\xbb\xbf[s]\nA=1\n"
    bom_patch = [{"section": "s", "key": "A",
                  "original": "1", "applied": "2"}]
    bom_out = iniedit.apply_patches(bom_raw, bom_patch)
    assert bom_out == b"\xef\xbb\xbf[s]\nA=2\n"
    assert iniedit.revert_patches(bom_out, bom_patch) == bom_raw

    try:
        iniedit.apply_patches(
            out, [{"section": "s", "key": "A",
                   "original": "old", "applied": "x"}])
    except iniedit.IniPatchError:
        pass
    else:
        raise AssertionError("当前值不匹配时必须拒绝写入")
    print("iniedit patch OK")


def test_transaction_recovery() -> None:
    """崩溃日志存在时，下次启动必须把旧包改名回来。"""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        pkg = root / "obj_char.package"
        old = root / ("obj_char.package" + transaction.OLD_SUFFIX)
        new = root / ("obj_char.package" + transaction.NEW_SUFFIX)
        pkg.write_bytes(b"NEW")
        old.write_bytes(b"OLD")
        new.write_bytes(b"NEW")
        import json
        (root / transaction.JOURNAL_NAME).write_text(json.dumps({
            "schema": 1,
            "phase": "replacing",
            "items": [{
                "package": str(pkg),
                "new": str(new),
                "old": str(old),
                "status": "replaced",
            }],
        }), encoding="utf-8")
        messages = transaction.recover_pending(root)
        assert messages
        assert pkg.read_bytes() == b"OLD"
        assert not old.exists() and not new.exists()
        assert not (root / transaction.JOURNAL_NAME).exists()
    print("transaction recovery OK")


def main() -> None:
    if not DEMO_RES.exists():
        raise SystemExit("请先运行 python tools/make_demo.py")
    test_dds()
    test_dds_odd_size()
    test_dds_preview()
    test_index_cache_and_direct_read()
    test_catalog_cache()
    test_swap()
    test_batch_swap()
    test_overlay_swap_and_restore()
    test_overlay_restore_keeps_other_records()
    test_overlay_style_lines_merge()
    test_model_role_mapping()
    test_cross_named_textures()
    test_identity_all_parts()
    test_shared_dir_parts()
    test_xmod_texture_names_preserved()
    test_xmod_additions_and_restore()
    test_overlay_additions_and_restore()
    test_overlay_packages_ini_safety()
    test_restore_in_res()
    test_style_effect_restore()
    test_style_conflict_scope()
    test_default_effect_mode()
    test_batch_conflict()
    test_backup()
    test_restore_groups_and_safety()
    test_backupmeta_stale_and_rebase()
    test_history()
    test_history_pending_and_drop()
    test_restore_record()
    test_restore_package_scope()
    test_restore_blocks_stale()
    test_swap_filters()
    test_ride_mounts()
    test_card_icon()
    test_missing_model_items()
    test_day_limited_removed()
    test_card_overrides_equipment_duplicate()
    test_zhenpai_marker_data()
    test_wudao_catalog_hidden()
    test_weapon_model_mapping()
    test_accessories()
    test_card_effect_xml()
    test_style_effect_xml()
    test_style_sword_2021()
    test_style_action_override()
    test_style_plan_keeps_default_effect_blocks()
    test_style_batch_merges_different_styles()
    test_merge_style_patches()
    test_dynamic_style_discovery()
    test_appearance_card_resolver()
    test_appearance_card_filter()
    test_waist_effect_swap()
    test_card_exclusive_effects()
    test_identity_whitelist()
    test_identity_grouping()
    test_special_identity_category()
    test_iniedit_patch()
    test_transaction_recovery()
    test_cache_cleanup()
    test_validate_res_dir()
    test_gameproc()
    test_links()
    test_updater()
    test_changelog()
    shutil.rmtree(_CACHE_TMP, ignore_errors=True)
    shutil.rmtree(_META_TMP, ignore_errors=True)
    print("ALL FEATURE TESTS PASSED")


if __name__ == "__main__":
    main()
