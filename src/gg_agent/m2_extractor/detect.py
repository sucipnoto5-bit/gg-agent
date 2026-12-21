"""格式探测：不信任后缀，也不只看文件头。

资源站的包经常长得不像包：图片后面拼着 zip/rar/7z（图种）、自解压 exe、
NSIS/Inno 安装包、裸 .001 分卷。只读文件头会把图种判成 unknown，更糟的
是把普通 exe 判成 sfx——7-Zip 真能把 PE 当包打开，列出 .text/.rdata，
于是"解压成功"出一堆节数据（2026-12-21 用官方 7z.exe 实测）。

所以这里分三步：文件头命中已知魔数就直接定；头是图片/未知/MZ 时扫内嵌
签名，但每个候选都要过结构校验（7z/rar 查头 CRC、zip 从 EOCD 反推偏移
并核对中央目录），随机数据里凑巧出现的签名过不了这一关；MZ 还要再分
SFX / NSIS / Inno / 普通 PE，后两者绝不交给 7z 当包解。

扫描窗口有上限：内嵌包的起点在现实里都在前几 MB（图片本体、SFX stub），
为它读完几个 GB 的游戏数据不值。zip 例外，EOCD 在文件尾，定位与大小无关。
"""

from __future__ import annotations

import binascii
import struct
from dataclasses import dataclass
from pathlib import Path

# (格式, 偏移, 魔数)。sfx 不在这里：MZ 只是"可能是 PE"，见 _probe_pe。
_SIGNATURES: list[tuple[str, int, bytes]] = [
    ("zip", 0, b"PK\x03\x04"),
    ("zip", 0, b"PK\x05\x06"),
    ("zip", 0, b"PK\x07\x08"),
    ("rar", 0, b"Rar!\x1a\x07\x00"),
    ("rar5", 0, b"Rar!\x1a\x07\x01\x00"),
    ("7z", 0, b"7z\xbc\xaf\x27\x1c"),
    ("gzip", 0, b"\x1f\x8b"),
    ("bzip2", 0, b"BZh"),
    ("xz", 0, b"\xfd7zXZ\x00"),
    ("zstd", 0, b"\x28\xb5\x2f\xfd"),
    ("tar", 257, b"ustar"),
    ("iso", 32769, b"CD001"),
    ("iso", 34817, b"NSR02"),  # 纯 UDF：VRS 在扇区 16..，NSR 在 17
    ("iso", 34817, b"NSR03"),
    # BIN/CUE 的 MODE1/2352：扇区 16 的数据区在 16*2352+16，CD001 在 +1。
    # 认出来只为给出人话降级，扇区剥离还没做（见 docs/archive-formats.md）。
    ("bin", 37649, b"CD001"),
    ("cab", 0, b"MSCF"),
    ("xp3", 0, b"XP3\r\n \n\x1a\x8b\x67\x01"),
]

_HEAD = 40960
_SCAN_LIMIT = 128 << 20  # 内嵌签名只找前 128MB，理由见模块 docstring
_CHUNK = 8 << 20

_IMAGE_HEADS = [
    ("jpeg", b"\xff\xd8\xff"),
    ("png", b"\x89PNG\r\n\x1a\n"),
    ("gif", b"GIF8"),
    ("bmp", b"BM"),
    ("webp", b"RIFF"),  # 再查 WEBP，见 _image_kind
]

_NSIS_MARKER = b"\xef\xbe\xad\xdeNullsoftInst"
_INNO_MARKER = b"Inno Setup Setup Data"


@dataclass(frozen=True)
class Detection:
    """探测结果。format 是内层包的格式，container 说明它藏在什么里面。

    container 取值：None（就是包本体）、"sfx"、"jpeg"/"png"/…（图种）、
    "prefix"（未知前缀）。offset 是内层包在文件里的起点，0 表示没藏。
    detail 给人看，比如 Inno 的版本号。
    """

    format: str
    offset: int = 0
    container: str | None = None
    detail: str = ""

    @property
    def embedded(self) -> bool:
        return self.offset > 0


def detect_format(path: str | Path) -> str:
    """只问格式的旧入口。图种/自解压回内层格式，普通 exe 回 "pe"。"""
    return probe(path).format


def probe(path: str | Path) -> Detection:
    p = Path(path)
    with open(p, "rb") as fh:
        head = fh.read(_HEAD)
        size = p.stat().st_size
        for fmt, off, magic in _SIGNATURES:
            if head[off : off + len(magic)] == magic:
                return Detection(fmt)
        if head[:2] == b"MZ":
            return _probe_pe(fh, head, size)
        image = _image_kind(head)
        found = _scan_embedded(fh, size)
        if found:
            fmt, off = found
            return Detection(fmt, off, image or "prefix")
        return Detection("unknown", container=image)


def _image_kind(head: bytes) -> str | None:
    for kind, magic in _IMAGE_HEADS:
        if head[: len(magic)] == magic:
            if kind == "webp" and head[8:12] != b"WEBP":
                continue
            return kind
    return None


# -- PE：SFX / NSIS / Inno / 普通 exe ---------------------------------------


def _probe_pe(fh, head: bytes, size: int) -> Detection:
    is_pe = False
    if len(head) >= 0x40:
        (lfanew,) = struct.unpack_from("<I", head, 0x3C)
        if 0 < lfanew < size:
            fh.seek(lfanew)
            is_pe = fh.read(4) == b"PE\x00\x00"
    markers = _find_markers(fh, size, (_NSIS_MARKER, _INNO_MARKER))
    found = _scan_embedded(fh, size)
    # 安装包标记在内嵌包之前出现时以标记为准：NSIS/Inno 的数据区里
    # 可能原样存着一个 7z，那不是这个 exe 的解压方式。
    for marker, fmt in ((_NSIS_MARKER, "nsis"), (_INNO_MARKER, "inno")):
        off = markers.get(marker)
        if off is not None and (not found or off < found[1]):
            detail = _inno_version(fh, off) if fmt == "inno" else ""
            return Detection(fmt, detail=detail)
    if found:
        fmt, off = found
        return Detection(fmt, off, "sfx")
    if is_pe:
        return Detection("pe", detail="普通可执行文件，里面没有压缩包")
    return Detection("unknown")


def _inno_version(fh, off: int) -> str:
    fh.seek(off)
    text = fh.read(64).split(b"\x00")[0]
    return text.decode("ascii", "replace").strip()


def _find_markers(fh, size: int, markers: tuple[bytes, ...]) -> dict[bytes, int]:
    out: dict[bytes, int] = {}
    for base, chunk in _chunks(fh, size):
        for m in markers:
            if m not in out and (i := chunk.find(m)) >= 0:
                out[m] = base + i
        if len(out) == len(markers):
            break
    return out


# -- 内嵌扫描：候选必须过结构校验 ------------------------------------------

_EMBEDDED = [
    ("7z", b"7z\xbc\xaf\x27\x1c"),
    ("rar5", b"Rar!\x1a\x07\x01\x00"),
    ("rar", b"Rar!\x1a\x07\x00"),
]


def _chunks(fh, size: int):
    """分块读扫描窗口，块间重叠 64 字节免得签名被切在边界上。"""
    limit = min(size, _SCAN_LIMIT)
    base, carry = 0, b""
    while base < limit:
        fh.seek(base)
        chunk = fh.read(min(_CHUNK, limit - base))
        if not chunk:
            return
        yield base - len(carry), carry + chunk
        carry = chunk[-64:]
        base += len(chunk)


def _scan_embedded(fh, size: int) -> tuple[str, int] | None:
    """找最早的、结构校验能过的内嵌包。zip 走 EOCD，不扫签名。"""
    candidates: list[tuple[int, str]] = []
    if (z := _zip_offset(fh, size)) is not None and z > 0:
        candidates.append((z, "zip"))
    validators = {"7z": _valid_7z, "rar": _valid_rar4, "rar5": _valid_rar5}
    for base, chunk in _chunks(fh, size):
        for fmt, magic in _EMBEDDED:
            start = 0
            while (i := chunk.find(magic, start)) >= 0:
                off = base + i
                # offset 0 的情况文件头那步已经定了，这里只要内嵌的
                if off > 0 and validators[fmt](chunk[i : i + 512]):
                    candidates.append((off, fmt))
                    break
                start = i + 1
        # 块内已经有候选、且它比下一块起点还早，就没必要继续读了
        if candidates and min(c[0] for c in candidates) < base + len(chunk) - 64:
            break
    if not candidates:
        return None
    off, fmt = min(candidates)
    return fmt, off


def _valid_7z(d: bytes) -> bool:
    """7z 签名头：6 魔数 + 2 版本 + 4 StartHeaderCRC + 20 字节头。"""
    if len(d) < 32 or d[6] != 0:
        return False
    (crc,) = struct.unpack_from("<I", d, 8)
    return binascii.crc32(d[12:32]) & 0xFFFFFFFF == crc


def _valid_rar4(d: bytes) -> bool:
    """RAR4 主头：CRC 是 HEAD_TYPE..头尾 的 CRC32 低 16 位，类型固定 0x73。"""
    if len(d) < 14:
        return False
    crc, typ, _flags, size = struct.unpack_from("<HBHH", d, 7)
    if typ != 0x73 or not 13 <= size <= 512 or len(d) < 7 + size:
        return False
    return binascii.crc32(d[9 : 7 + size]) & 0xFFFF == crc


def _vint(d: bytes, p: int) -> tuple[int, int] | None:
    value = shift = 0
    while p < len(d) and shift < 64:
        b = d[p]
        p += 1
        value |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            return value, p
    return None


def _valid_rar5(d: bytes) -> bool:
    """RAR5 主头：4 字节 CRC32 盖住 HeaderSize 字段加整个头，类型 1。"""
    if len(d) < 14:
        return False
    (crc,) = struct.unpack_from("<I", d, 8)
    got = _vint(d, 12)
    if not got:
        return False
    size, p = got
    if not 3 <= size <= 512 or len(d) < p + size:
        return False
    typ = _vint(d, p)
    if not typ or typ[0] != 1:
        return False
    return binascii.crc32(d[12 : p + size]) & 0xFFFFFFFF == crc


def _zip_offset(fh, size: int) -> int | None:
    """从文件尾的 EOCD 反推 zip 起点。

    拼接包（图种、zip SFX）的中央目录偏移还是按 zip 本体记的，所以
    起点 = EOCD 位置 - 中央目录大小 - 中央目录偏移。反推完还要核对
    起点真是本地头、中央目录处真是 PK0102，免得尾巴里的假 EOCD 骗人。
    ZIP64 的 EOCD64 定位记录在 EOCD 前面，同样能反推，一并处理。
    """
    tail_len = min(size, 22 + 65535 + 20)
    fh.seek(size - tail_len)
    tail = fh.read(tail_len)
    base = size - tail_len
    pos = len(tail)
    while (i := tail.rfind(b"PK\x05\x06", 0, pos)) >= 0:
        pos = i
        if i + 22 > len(tail):
            continue
        fields = struct.unpack_from("<HHHHIIH", tail, i + 4)
        _disk, _cd_disk, _n_disk, n, cd_size, cd_off, comment_len = fields
        if i + 22 + comment_len != len(tail):
            continue  # EOCD 后面只该有注释，对不上就是假的
        if cd_off == 0xFFFFFFFF or cd_size == 0xFFFFFFFF:
            got = _zip64_cd(fh, base + i)
            if not got:
                continue
            cd_size, cd_off, cd_end = got
        else:
            cd_end = base + i
        start = cd_end - cd_size - cd_off
        if n == 0:
            return start if start >= 0 else None
        if start < 0:
            continue
        fh.seek(start)
        if fh.read(4) not in (b"PK\x03\x04", b"PK\x07\x08"):
            continue
        fh.seek(start + cd_off)
        if fh.read(4) != b"PK\x01\x02":
            continue
        return start
    return None


def _zip64_cd(fh, eocd_pos: int) -> tuple[int, int, int] | None:
    """EOCD 前 20 字节是定位记录，顺着它读 EOCD64 的中央目录大小/偏移。

    定位记录里的 EOCD64 偏移也是按 zip 本体记的，但 EOCD64 就贴在
    定位记录前面，大小从它自己头里读，不用信那个偏移。第三个返回值
    是中央目录的尾巴（EOCD64 的起点），反推起点要用它，不能用 EOCD。
    """
    if eocd_pos < 20:
        return None
    fh.seek(eocd_pos - 20)
    if fh.read(4) != b"PK\x06\x07":
        return None
    end = eocd_pos - 20
    start = max(0, end - 4096)
    fh.seek(start)
    window = fh.read(end - start)
    pos = len(window)
    while (i := window.rfind(b"PK\x06\x06", 0, pos)) >= 0:
        pos = i
        if i + 56 > len(window):
            continue
        (rec_size,) = struct.unpack_from("<Q", window, i + 4)
        if start + i + rec_size + 12 != end:
            continue  # 真 EOCD64 的尾巴正好贴着定位记录
        cd_size, cd_off = struct.unpack_from("<QQ", window, i + 40)
        return cd_size, cd_off, start + i
    return None
