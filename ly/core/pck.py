"""
PCK0 资源包格式（九阴真经 / Age of Wushu）

结构（小端，以 2026-12 实测客户端为例）：
    偏移 0   : char[4]  "PCK0"
    偏移 4   : uint16   version（合法范围 0x0F..0x40F；本客户端为 0x0F）
    偏移 6   : uint8[version-2] payload：
                 [0..2]  uint16 flags（bit2 表示索引区被流加密）
                 [2..4]  uint16 key（低字节/高字节是解密函数的两个入参）
                 [4..8]  uint32 条目数量
                 [8..12] uint32 数据区起始偏移（也就是索引区结束偏移）
                 [12..]  填充，末字节固定为 0

    偏移 4+version : count 条索引记录：
        uint16   rec_len        = 28 + 文件名长度
        uint64   offset         数据区绝对偏移
        uint32   size           解压后大小
        uint32   packed_size    压缩后大小
        uint8[9] timestamp      年(u16) / 月 / 日 / 时 / 分 / 秒 / 0 / 0
        char[]   name           文件名（GBK，可能含 \\0 分隔的补丁目标名）
        uint8    0              结尾

    数据区：每个条目是一段 zlib 流（compress2 格式）。

索引加密（flags & 4）：整段索引被流加密。解密函数位于客户端
``bin64\\fxpackage.dll``（本版本 RVA 0xD0A0，随客户端更新可能变化），
本模块按需把该 DLL 加载进自己的进程后直接调用，不注入游戏进程。
需要换地址时可用环境变量 ``LYPACK_FXPACKAGE_RVA``（如 ``0xD0A0``），
需要换 DLL 时可用 ``LYPACK_FXPACKAGE_DLL``。
"""

from __future__ import annotations

import ctypes
import mmap
import os
import struct
import threading
import zlib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Sequence

MAGIC = b"PCK0"
ENTRY_OVERHEAD = 28
DEFAULT_NAME_FIELD = 0x000F
DEFAULT_VERSION = 0x000F
BASE_HEADER = 4 + DEFAULT_VERSION  # 兼容旧接口：版本 0x0F 的头部长度
DEFAULT_TIME = bytes([0xDC, 0x07, 0x07, 0x1F, 0x06, 0x38, 0x23, 0x00, 0x00])

# 索引区加密标志（flags 的第 3 位）
INDEX_FLAG_ENCRYPTED = 0x0004
DEFAULT_DECRYPT_RVA = 0xD0A0
_VERSION_MIN = 0x0F
_VERSION_MAX = 0x40F

ENCODING = "gbk"


class PckError(Exception):
    """资源包格式或读写错误。"""


def decompress_entry(blob: bytes, name: str = "") -> bytes:
    """解压一个条目。少数包使用裸 deflate，做一次兜底。"""
    if not blob:
        return b""
    try:
        return zlib.decompress(blob)
    except zlib.error:
        try:
            return zlib.decompress(blob, -15)
        except zlib.error as exc:
            label = f"：{name}" if name else ""
            raise PckError(f"解压失败{label} ({exc})") from exc


# --------------------------------------------------------------------------- #
# 索引解密（调用客户端自带的 fxpackage.dll）
# --------------------------------------------------------------------------- #
_DECRYPTOR_LOCK = threading.Lock()
_DECRYPTOR_CACHE: dict[tuple[str, int], "_IndexDecryptor"] = {}
# 本次进程里最后一次成功找到的 fxpackage.dll。用户先打开真实 res、再打开复制到
# 临时目录的副本时，副本旁边没有 bin64，可以用这个路径继续解密。
_LAST_FXPACKAGE_DLL: Path | None = None


def _remember_dll(path: Path) -> Path:
    global _LAST_FXPACKAGE_DLL
    _LAST_FXPACKAGE_DLL = path
    return path


def resolve_fxpackage_dll(package_path: str | os.PathLike) -> Path | None:
    """按 ``<game>\\res\\xxx.package`` 推断 ``<game>\\bin64\\fxpackage.dll``。

    也可用环境变量 ``LYPACK_FXPACKAGE_DLL`` 显式指定。找不到返回 None，
    由调用方给出“索引已加密”的可操作提示。
    """
    override = os.environ.get("LYPACK_FXPACKAGE_DLL")
    if override:
        candidate = Path(override)
        return _remember_dll(candidate) if candidate.is_file() else None

    package = Path(package_path)
    try:
        package = package.resolve()
    except OSError:
        pass
    candidates: list[Path] = []
    if package.parent.name.lower() == "res":
        candidates.append(package.parent.parent / "bin64" / "fxpackage.dll")
        candidates.append(package.parent.parent / "bin" / "fxpackage.dll")
    candidates.append(package.parent / "fxpackage.dll")
    candidates.append(package.parent.parent / "bin64" / "fxpackage.dll")
    for candidate in candidates:
        try:
            if candidate.is_file():
                return _remember_dll(candidate)
        except OSError:
            continue
    if _LAST_FXPACKAGE_DLL is not None and _LAST_FXPACKAGE_DLL.is_file():
        return _LAST_FXPACKAGE_DLL
    return None


def _decrypt_rva() -> int:
    raw = os.environ.get("LYPACK_FXPACKAGE_RVA")
    if not raw:
        return DEFAULT_DECRYPT_RVA
    try:
        return int(raw, 0)
    except ValueError:
        return DEFAULT_DECRYPT_RVA


class _IndexDecryptor:
    """封装 fxpackage.dll 内的索引解密函数（原地改写缓冲区）。

    实测调用约定：``f(key_hi, key_lo, buf, len)``。DLL 带 Themida 壳，
    但可以在本进程内正常 LoadLibrary 后按 RVA 调用；不需要注入游戏。
    """

    def __init__(self, dll_path: Path, rva: int) -> None:
        self.dll_path = dll_path
        self.rva = rva
        _ensure_x64(dll_path)
        self._handle = _load_library(dll_path)
        proto = ctypes.CFUNCTYPE(
            None, ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_void_p, ctypes.c_size_t)
        self._fn = proto(self._handle + rva)

    def decrypt(self, data: bytes, key_lo: int, key_hi: int) -> bytes:
        # 函数原地改写缓冲区，复制一份再传入，避免污染调用方数据
        buf = ctypes.create_string_buffer(data, len(data))
        self._fn(key_hi, key_lo, ctypes.cast(buf, ctypes.c_void_p), len(data))
        return buf.raw[:len(data)]


def _ensure_x64(dll_path: Path) -> None:
    """解密函数是 x64 代码，32 位的 bin\\fxpackage.dll 会直接崩，先做 PE 校验。"""
    try:
        with dll_path.open("rb") as fh:
            dos = fh.read(0x40)
            if len(dos) < 0x40 or dos[:2] != b"MZ":
                raise PckError(f"不是 PE 文件：{dll_path}")
            (e_lfanew,) = struct.unpack_from("<I", dos, 0x3C)
            fh.seek(e_lfanew)
            nt = fh.read(26)
    except OSError as exc:
        raise PckError(f"无法读取 fxpackage.dll：{exc}") from exc
    if len(nt) < 26 or nt[:4] != b"PE\x00\x00":
        raise PckError(f"PE 头损坏：{dll_path}")
    (magic,) = struct.unpack_from("<H", nt, 24)
    if magic != 0x20B:
        raise PckError(f"需要 x64 的 fxpackage.dll（当前是 32 位）：{dll_path}")


def _load_library(dll_path: Path) -> int:
    import ctypes.wintypes as wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    load = kernel32.LoadLibraryW
    load.argtypes = [wintypes.LPCWSTR]
    load.restype = wintypes.HMODULE
    handle = load(str(dll_path))
    if not handle:
        # 依赖 DLL 不在默认搜索路径时，再试一次“从 DLL 所在目录查找依赖”
        load_ex = kernel32.LoadLibraryExW
        load_ex.argtypes = [wintypes.LPCWSTR, wintypes.HANDLE, wintypes.DWORD]
        load_ex.restype = wintypes.HMODULE
        handle = load_ex(str(dll_path), None, 0x8)  # LOAD_WITH_ALTERED_SEARCH_PATH
    if not handle:
        raise PckError(
            f"加载 fxpackage.dll 失败（错误码 {ctypes.get_last_error()}）：{dll_path}")
    return int(handle)


def _decryptor_for(package_path: Path, dll_path: str | os.PathLike | None) -> _IndexDecryptor:
    resolved = Path(dll_path) if dll_path else resolve_fxpackage_dll(package_path)
    if resolved is None:
        raise PckError(
            "该资源包的索引区已加密，需要客户端自带的 fxpackage.dll：\n"
            "  默认会在 <游戏目录>\\bin64\\fxpackage.dll 查找；\n"
            "  也可设置环境变量 LYPACK_FXPACKAGE_DLL 指向该文件。")
    key = (os.path.normcase(os.path.abspath(str(resolved))), _decrypt_rva())
    with _DECRYPTOR_LOCK:
        decryptor = _DECRYPTOR_CACHE.get(key)
        if decryptor is None:
            decryptor = _IndexDecryptor(Path(key[0]), key[1])
            _DECRYPTOR_CACHE[key] = decryptor
        return decryptor


def _sanity_check_index(blob: bytes) -> None:
    """解密后首条记录必须是可打印路径，否则多半是客户端更新后 RVA 变了。"""
    if len(blob) < 32:
        raise PckError("索引区太短，无法解密")
    head = blob[27:27 + 64].split(b"\x00")[0]
    if not head or not all(0x20 <= c <= 0x7E for c in head) or b"\\" not in head:
        raise PckError(
            "索引解密结果不像文件路径，解密函数 RVA 可能已随客户端更新变化。\n"
            "可用环境变量 LYPACK_FXPACKAGE_RVA 指定新地址（如 0xD0A0）。")


# --------------------------------------------------------------------------- #
# 名称 / 时间 工具
# --------------------------------------------------------------------------- #
def split_raw_name(raw: bytes) -> tuple[str, str | None]:
    """把原始名称拆成 (显示名, 补丁目标名)。

    *.patch 包中条目名可能是 "源路径\\0目标路径"。
    """
    if b"\x00" in raw:
        first, _, rest = raw.partition(b"\x00")
        target = rest.split(b"\x00", 1)[0]
        return _decode(first), _decode(target) if target else None
    return _decode(raw), None


def _decode(b: bytes) -> str:
    if not b:
        return ""
    try:
        return b.decode(ENCODING)
    except UnicodeDecodeError:
        return b.decode(ENCODING, "replace")


def encode_name(name: str) -> bytes:
    """把显示名编码为包内字节（GBK，保留无法编码字符的原始字节行为）。"""
    try:
        return name.encode(ENCODING)
    except UnicodeEncodeError:
        return name.encode(ENCODING, "replace")


def timestamp_to_datetime(raw: bytes) -> datetime | None:
    if len(raw) < 9:
        return None
    year = struct.unpack_from("<H", raw, 0)[0]
    month, day, hour, minute, second = raw[2:7]
    ms = struct.unpack_from("<H", raw, 7)[0]
    try:
        return datetime(year, max(1, month), max(1, day),
                        min(hour, 23), min(minute, 59), min(second, 59), min(ms, 999) * 1000)
    except ValueError:
        return None


def datetime_to_timestamp(dt: datetime) -> bytes:
    return (struct.pack("<H", dt.year)
            + bytes([dt.month, dt.day, dt.hour, dt.minute, dt.second])
            + struct.pack("<H", dt.microsecond // 1000))


def timestamp_hex(raw: bytes) -> str:
    return " ".join(f"{b:02X}" for b in raw)


def parse_timestamp_hex(text: str) -> bytes | None:
    parts = text.split()
    if len(parts) != 9:
        return None
    try:
        return bytes(int(p, 16) for p in parts)
    except ValueError:
        return None


# --------------------------------------------------------------------------- #
# 数据模型
# --------------------------------------------------------------------------- #
@dataclass
class PckEntry:
    index: int
    raw_name: bytes
    offset: int
    size: int
    packed_size: int
    time_raw: bytes
    reserved: int = 0

    @property
    def name(self) -> str:
        return split_raw_name(self.raw_name)[0]

    @property
    def patch_target(self) -> str | None:
        return split_raw_name(self.raw_name)[1]

    @property
    def is_patch(self) -> bool:
        return self.patch_target is not None

    @property
    def time(self) -> datetime | None:
        return timestamp_to_datetime(self.time_raw)

    @property
    def ratio(self) -> float:
        if not self.size:
            return 0.0
        return self.packed_size / self.size * 100.0

    @property
    def suffix(self) -> str:
        name = self.name
        dot = name.rfind(".")
        slash = max(name.rfind("/"), name.rfind("\\"))
        if dot > slash:
            return name[dot:].lower()
        return ""

    def display_time(self) -> str:
        dt = self.time
        return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else "-"

    def display_size(self) -> str:
        return human_size(self.size)

    def display_packed(self) -> str:
        return human_size(self.packed_size)


@dataclass
class PckPackage:
    path: Path
    file_size: int
    name_field: int
    reserved_field: int
    count: int
    header_size: int
    tail: int
    entries: list[PckEntry]
    _fp: object = field(default=None, repr=False)
    _mm: mmap.mmap | None = field(default=None, repr=False)

    @property
    def version(self) -> int:
        """格式版本；旧代码里的 ``name_field`` 实际就是该字段。"""
        return self.name_field

    @property
    def flags(self) -> int:
        return self.reserved_field & 0xFFFF

    @property
    def key(self) -> int:
        return (self.reserved_field >> 16) & 0xFFFF

    @property
    def encrypted_index(self) -> bool:
        return bool(self.flags & INDEX_FLAG_ENCRYPTED)

    # -- 读取 ---------------------------------------------------------------
    def read_raw(self, entry: PckEntry) -> bytes:
        """返回条目在包内的原始压缩流（不解压），用于原样搬运。"""
        if self._mm is None:
            raise PckError("资源包已关闭")
        start = entry.offset
        end = start + entry.packed_size
        if start < 0 or end > self.file_size:
            raise PckError(f"条目数据越界：{entry.name}")
        return bytes(self._mm[start:end])

    def read_entry(self, entry: PckEntry) -> bytes:
        return decompress_entry(self.read_raw(entry), entry.name)

    @staticmethod
    def read_entry_at(path: str | os.PathLike, offset: int,
                      packed_size: int) -> bytes:
        """按索引里的偏移直接读取一个条目，不解析整包索引。

        ``PackageIndex`` 缓存了每个条目的 ``offset`` / ``packed_size``，
        预览图标或读取换装源文件时不必为了一个条目重新打开并解析几 GB 的包。
        """
        if packed_size <= 0:
            return b""
        with open(path, "rb") as fh:
            fh.seek(offset)
            blob = fh.read(packed_size)
        if len(blob) != packed_size:
            raise PckError("条目数据被截断")
        return decompress_entry(blob, "")

    def read_by_name(self, name: str) -> bytes:
        for e in self.entries:
            if e.name == name or e.name.replace("\\", "/") == name.replace("\\", "/"):
                return self.read_entry(e)
        raise KeyError(name)

    def find(self, predicate: Callable[[PckEntry], bool]) -> list[PckEntry]:
        return [e for e in self.entries if predicate(e)]

    def close(self) -> None:
        if self._mm is not None:
            try:
                self._mm.close()
            except Exception:
                pass
            self._mm = None
        if self._fp is not None:
            try:
                self._fp.close()
            except Exception:
                pass
            self._fp = None

    def __enter__(self) -> "PckPackage":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- 打开 ---------------------------------------------------------------
    @classmethod
    def open(cls, path: str | os.PathLike, *, strict: bool = True,
             dll_path: str | os.PathLike | None = None) -> "PckPackage":
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(str(p))
        fp = open(p, "rb")
        size = os.fstat(fp.fileno()).st_size
        if size < 8:
            fp.close()
            raise PckError("文件太小，不是有效的资源包")
        mm = mmap.mmap(fp.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            pkg = cls._parse(p, size, mm, dll_path)
        except Exception:
            mm.close()
            fp.close()
            raise
        pkg._fp = fp
        pkg._mm = mm
        return pkg

    @staticmethod
    def _parse(path: Path, size: int, mm: mmap.mmap,
               dll_path: str | os.PathLike | None = None) -> "PckPackage":
        if mm[:4] != MAGIC:
            raise PckError("不是有效的 PCK0 资源包（文件头不符）")
        version = struct.unpack_from("<H", mm, 4)[0]
        if not _VERSION_MIN <= version <= _VERSION_MAX:
            raise PckError(f"非法版本号：0x{version:X}")
        header_len = 4 + version
        if header_len > size:
            raise PckError("资源包头部被截断")
        reserved_field = struct.unpack_from("<I", mm, 6)[0]
        count = struct.unpack_from("<I", mm, 10)[0]
        data_start = struct.unpack_from("<I", mm, 14)[0]
        tail = mm[header_len - 1]
        flags = reserved_field & 0xFFFF
        # key 位于 flags 之后的第 2、3 字节，按小端拆成两个解密入参
        key_lo = (reserved_field >> 16) & 0xFF
        key_hi = (reserved_field >> 24) & 0xFF
        if count > 50_000_000:
            raise PckError("条目数量异常，文件可能已损坏")
        if not header_len <= data_start <= size:
            raise PckError(f"数据区偏移异常：0x{data_start:X}")

        blob = bytes(mm[header_len:data_start])
        if flags & INDEX_FLAG_ENCRYPTED:
            decryptor = _decryptor_for(path, dll_path)
            blob = decryptor.decrypt(blob, key_lo, key_hi)
            _sanity_check_index(blob)

        pos = 0
        entries: list[PckEntry] = []
        for i in range(count):
            if pos + 2 > len(blob):
                raise PckError("条目表被截断")
            name_size = struct.unpack_from("<H", blob, pos)[0]
            if name_size < ENTRY_OVERHEAD or pos + name_size > len(blob):
                raise PckError(f"第 {i + 1} 个条目长度字段异常：{name_size}")
            offset = struct.unpack_from("<Q", blob, pos + 2)[0]
            usize = struct.unpack_from("<I", blob, pos + 10)[0]
            csize = struct.unpack_from("<I", blob, pos + 14)[0]
            time_raw = blob[pos + 18:pos + 27]
            name_len = name_size - ENTRY_OVERHEAD
            raw_name = blob[pos + 27:pos + 27 + name_len]
            if offset + csize > size:
                raise PckError(f"条目数据越界：{_decode(raw_name)}")
            entries.append(PckEntry(i, raw_name, offset, usize, csize, time_raw))
            pos += name_size
        # 索引区尾部可能带对齐填充，但不应再有非零内容
        if pos < len(blob) and any(blob[pos:]):
            raise PckError("索引区尾部存在未识别数据，文件可能已损坏")
        return PckPackage(path=path, file_size=size, name_field=version,
                          reserved_field=reserved_field, count=count,
                          header_size=data_start, tail=tail, entries=entries)


# --------------------------------------------------------------------------- #
# 写入
# --------------------------------------------------------------------------- #
@dataclass
class WriteEntry:
    name: bytes | str
    data: bytes | None = None
    time_raw: bytes | None = None
    reserved: int = 0
    # 延迟读取（用于大包：压缩时再逐条读取，避免整包驻留内存）
    loader: Callable[[], bytes] | None = None

    def name_bytes(self) -> bytes:
        return self.name.encode(ENCODING) if isinstance(self.name, str) else self.name

    def read(self) -> bytes:
        if self.loader is not None:
            return self.loader()
        return self.data or b""


def _write_zero_padding(fh, size: int) -> None:
    """在文件当前位置写入 ``size`` 个 0。

    头部可能有几 MB 到几十 MB，按 1 MB 分块写，避免为索引预留空间时
    一次性分配过大的 bytes。
    """
    chunk = b"\x00" * (1024 * 1024)
    while size > 0:
        n = min(size, len(chunk))
        fh.write(chunk if n == len(chunk) else chunk[:n])
        size -= n


def write_package(
    dest: str | os.PathLike,
    entries: Sequence[WriteEntry],
    *,
    name_field: int = DEFAULT_NAME_FIELD,
    reserved_field: int = 0,
    tail: int = 0,
    level: int = 6,
    progress: Callable[[int, int, str], None] | None = None,
    stage: Callable[[str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    before_replace: Callable[[], None] | None = None,
) -> int:
    """写入 PCK0 资源包，返回文件字节数。

    在目标同目录临时文件里预留索引区，压缩数据直接顺序写入，最后回填
    索引并原子替换。逐条目处理，避免把整个包同时放进内存。

    ``name_field`` 是格式版本（旧接口沿用该名字）；``reserved_field`` 只作
    兼容保留，写出时固定为 flags=0 / key=0 —— 本工具写回的是明文索引，
    即使源包索引被加密也必须清掉加密标志，否则游戏会按加密索引去解析。
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    version = name_field if _VERSION_MIN <= name_field <= _VERSION_MAX else DEFAULT_VERSION
    header_len = 4 + version
    if version - 2 < 13:
        raise PckError(f"不支持的 PCK0 版本：0x{version:X}")
    names = [e.name_bytes() for e in entries]
    header_size = header_len + sum(ENTRY_OVERHEAD + len(n) for n in names)
    total = len(entries)

    tmp = dest.with_name(dest.name + ".tmp")
    try:
        headers = []
        offset = header_size
        # 单遍写：先在目标文件里预留固定长度的索引区，压缩数据直接跟在
        # 后面写；全部写完再 seek 回开头回填索引。旧实现先写 .tmpdata
        # 再整份复制到 .tmp，大包会多出一整趟读 + 写。
        with open(tmp, "wb") as fh:
            _write_zero_padding(fh, header_size)
            for i, (ent, nb) in enumerate(zip(entries, names)):
                if should_cancel and should_cancel():
                    raise PckError("已取消")
                if progress:
                    # 读取 / 压缩期间进度值只能停在上一条，先把当前文件告诉用户。
                    if i == 0 and stage:
                        # 第一条还没有任何已完成进度，用流动进度避免长时间停在 0%。
                        stage(f"正在压缩：{_decode(nb)}")
                    else:
                        progress(i, total, f"正在压缩：{_decode(nb)}")
                payload = ent.read()
                blob = zlib.compress(payload, level)
                fh.write(blob)
                time_raw = ent.time_raw or DEFAULT_TIME
                if len(time_raw) != 9:
                    time_raw = DEFAULT_TIME
                headers.append((offset, ent, nb, len(payload), len(blob), time_raw))
                offset += len(blob)
                if progress:
                    progress(i + 1, total, _decode(nb))
                del blob, payload

            # 回填索引是纯内存 + 头部写入，很快；仍然给一个 stage，
            # 让界面从逐文件进度切到“收尾”状态。
            if stage:
                stage("正在写入索引…")
            fh.seek(0)
            fh.write(MAGIC)
            fh.write(struct.pack("<H", version))
            payload = struct.pack("<HHII", 0, 0, total, header_size)
            pad = version - 2 - len(payload)
            fh.write(payload + b"\x00" * (pad - 1) + bytes([tail & 0xFF]))
            for offset, ent, nb, usize, csize, time_raw in headers:
                fh.write(struct.pack("<H", ENTRY_OVERHEAD + len(nb)))
                fh.write(struct.pack("<Q", offset))
                fh.write(struct.pack("<I", usize))
                fh.write(struct.pack("<I", csize))
                fh.write(time_raw)
                fh.write(nb)
                fh.write(b"\x00")

        if before_replace:
            before_replace()
        os.replace(tmp, dest)
        return dest.stat().st_size
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def rewrite_package(
    pkg: PckPackage,
    replacements: dict[int, bytes],
    *,
    additions: Sequence[WriteEntry] | None = None,
    remove_names: Iterable[str] | None = None,
    level: int = 6,
    progress: Callable[[int, int, str], None] | None = None,
    stage: Callable[[str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    before_replace: Callable[[], None] | None = None,
    dest: str | os.PathLike | None = None,
    replace: bool = True,
) -> int:
    """只替换 / 新增 / 删除指定条目，其余条目的压缩流原样搬运。

    真实客户端的模型包常达 3GB；逐条解压再压缩会让一次换装耗时十几分钟。
    这里 ``replacements`` 以 ``entry.index`` 为键，未命中的条目直接复制
    ``read_raw()`` 得到的 zlib 流，CPU 开销只与被替换的文件数量有关。

    - ``additions``：武器 `.xmod` 内部引用、但目标目录不存在的贴图，按源文件名追加；
    - ``remove_names``：按记录恢复时，把当年追加的条目删掉；
    - ``dest`` / ``replace``：事务写入时把新包写到指定临时文件，
      由 :class:`ly.core.transaction.PackageTransaction` 统一提交。
    """
    target = Path(dest) if dest is not None else pkg.path
    target.parent.mkdir(parents=True, exist_ok=True)
    version = pkg.version
    header_len = 4 + version
    additions = list(additions or [])
    removed = {(name or "").replace("/", "\\").lower()
               for name in (remove_names or [])}
    kept = [entry for entry in pkg.entries
            if entry.name.replace("/", "\\").lower() not in removed]
    addition_rows = [(entry, entry.name_bytes()) for entry in additions]
    data_start = header_len + sum(
        ENTRY_OVERHEAD + len(entry.raw_name) for entry in kept)
    data_start += sum(ENTRY_OVERHEAD + len(raw) for _entry, raw in addition_rows)
    total = len(kept) + len(addition_rows)

    tmp = target.with_name(target.name + ".tmp") if replace else target
    ok = False
    try:
        headers = []
        offset = data_start
        # 只有被替换 / 新增的条目需要压缩，未命中的条目把原 zlib 流直接
        # 搬过去；索引区先预留，数据直接顺序写入，最后回填索引。这样 3 GB
        # 模型包不必先写一份 .tmpdata 再复制一份到 .tmp。
        with open(tmp, "wb") as fh:
            _write_zero_padding(fh, data_start)
            for done, entry in enumerate(kept, 1):
                if should_cancel and should_cancel():
                    raise PckError("已取消")
                if progress:
                    if done == 1 and stage:
                        stage(f"正在写入：{entry.name}")
                    else:
                        progress(done - 1, total, f"正在写入：{entry.name}")
                payload = replacements.get(entry.index)
                if payload is None:
                    blob = pkg.read_raw(entry)
                    usize = entry.size
                else:
                    blob = zlib.compress(payload, level)
                    usize = len(payload)
                fh.write(blob)
                time_raw = entry.time_raw if len(entry.time_raw) == 9 else DEFAULT_TIME
                headers.append((offset, entry.raw_name, usize, len(blob), time_raw))
                offset += len(blob)
                if progress:
                    progress(done, total, entry.name)
                del blob

            for addition, raw_name in addition_rows:
                if should_cancel and should_cancel():
                    raise PckError("已取消")
                if progress:
                    progress(len(headers), total, f"正在追加：{_decode(raw_name)}")
                payload = addition.read()
                blob = zlib.compress(payload, level)
                fh.write(blob)
                time_raw = (addition.time_raw
                            if addition.time_raw and len(addition.time_raw) == 9
                            else DEFAULT_TIME)
                headers.append((offset, raw_name, len(payload), len(blob), time_raw))
                offset += len(blob)
                if progress:
                    progress(len(headers), total, _decode(raw_name))
                del blob

            if stage:
                stage("正在写入索引…")
            fh.seek(0)
            fh.write(MAGIC)
            fh.write(struct.pack("<H", version))
            payload = struct.pack("<HHII", 0, 0, total, data_start)
            pad = version - 2 - len(payload)
            if pad < 1:
                raise PckError(f"不支持的 PCK0 版本：0x{version:X}")
            fh.write(payload + b"\x00" * (pad - 1) + bytes([pkg.tail & 0xFF]))
            for offset, raw_name, usize, csize, time_raw in headers:
                fh.write(struct.pack("<H", ENTRY_OVERHEAD + len(raw_name)))
                fh.write(struct.pack("<Q", offset))
                fh.write(struct.pack("<I", usize))
                fh.write(struct.pack("<I", csize))
                fh.write(time_raw)
                fh.write(raw_name)
                fh.write(b"\x00")

        if replace:
            if before_replace:
                before_replace()
            os.replace(tmp, target)
        ok = True
        return target.stat().st_size
    finally:
        if not ok or replace:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


# --------------------------------------------------------------------------- #
# 解包
# --------------------------------------------------------------------------- #
def sanitize_relpath(name: str) -> Path:
    """把包内路径转换为安全的相对路径（保留目录层级）。"""
    name = name.replace("\\", "/")
    parts: list[str] = []
    for part in name.split("/"):
        part = part.strip()
        if part in ("", "."):
            continue
        if part == "..":
            part = "__"
        for ch in '<>:"|?*':
            part = part.replace(ch, "_")
        # Windows 不允许结尾的空格与点
        part = part.rstrip(" .")
        if not part:
            continue
        parts.append(part)
    return Path(*parts) if parts else Path("_unnamed")


def extract_all(
    pkg: PckPackage,
    out_dir: str | os.PathLike,
    *,
    progress: Callable[[int, int, str], None] | None = None,
    stage: Callable[[str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    keep_backup: bool = True,
) -> list[Path]:
    """解包全部条目到 out_dir，返回写出的文件列表。"""
    root = Path(out_dir)
    root.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    total = len(pkg.entries)
    timestamps: list[tuple[str, bytes]] = []

    for i, entry in enumerate(pkg.entries):
        if should_cancel and should_cancel():
            raise PckError("已取消")
        target = root / sanitize_relpath(entry.name)
        target.parent.mkdir(parents=True, exist_ok=True)
        if progress:
            if i == 0 and stage:
                # 第一条没有已完成进度，用流动进度避免长时间停在 0%。
                stage(f"正在解压：{entry.name}")
            else:
                progress(i, total, f"正在解压：{entry.name}")
        data = pkg.read_entry(entry)
        with open(target, "wb") as fh:
            fh.write(data)
        written.append(target)
        timestamps.append((entry.name.replace("\\", "/"), entry.time_raw))
        if progress:
            progress(i + 1, total, entry.name)

    if keep_backup:
        # 写 配置.LYS 和复制整个原包（真实客户端可达数 GB）没有细粒度进度，
        # 切换成流动进度，避免进度条停在 100%。
        if stage:
            stage("正在写入配置并备份原包…")
        write_ly_config(root, timestamps)
        try:
            import shutil
            backup = root / (pkg.path.name + ".BAK")
            shutil.copy2(pkg.path, backup)
        except OSError:
            pass
    return written


def extract_one(pkg: PckPackage, entry: PckEntry, target: str | os.PathLike) -> Path:
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = pkg.read_entry(entry)
    with open(target, "wb") as fh:
        fh.write(data)
    return target


def write_ly_config(root: Path, timestamps: Iterable[tuple[str, bytes]]) -> Path:
    """写出与旧版兼容的“配置.LYS”（记录每个文件的 9 字节时间戳）。"""
    out = root / "配置.LYS"
    lines = ["[资源配置]"]
    for name, raw in timestamps:
        lines.append(f"file = {name} = {timestamp_hex(raw)}")
    out.write_text("\r\n".join(lines) + "\r\n", encoding="gbk", errors="replace")
    return out


def read_ly_config(path: str | os.PathLike) -> dict[str, bytes]:
    """读取 配置.LYS，兼容几种常见行格式，返回 {名称: 时间戳}。"""
    result: dict[str, bytes] = {}
    try:
        text = Path(path).read_text(encoding="gbk", errors="replace")
    except OSError:
        return result
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("[") or "=" not in line:
            continue
        if line.lower().startswith("file"):
            _, _, rest = line.partition("=")
            name, sep, ts = rest.rpartition(" = ")
            if not sep:
                name, _, ts = rest.partition(" = ")
            name = name.strip()
            raw = parse_timestamp_hex(ts.strip()) if sep else None
        else:
            name, _, ts = line.partition("=")
            name = name.strip()
            raw = parse_timestamp_hex(ts.strip())
        if name and raw:
            result[name] = raw
    return result


# --------------------------------------------------------------------------- #
# 文件夹 -> 条目
# --------------------------------------------------------------------------- #
def collect_folder(
    root: str | os.PathLike,
    *,
    progress: Callable[[int, int, str], None] | None = None,
) -> list[tuple[str, bytes]]:
    """递归收集文件夹内容，返回 [(posix 相对路径, 数据)]。"""
    root = Path(root)
    files = [p for p in root.rglob("*") if p.is_file()]
    items: list[tuple[str, bytes]] = []
    total = len(files)
    for i, p in enumerate(files):
        rel = p.relative_to(root).as_posix()
        items.append((rel, p.read_bytes()))
        if progress:
            progress(i + 1, total, rel)
    return items


def human_size(n: int | float) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(n)} B"
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"
