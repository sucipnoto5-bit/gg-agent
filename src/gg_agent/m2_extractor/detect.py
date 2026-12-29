"""格式探测：不信任后缀，也不只看文件头。

资源站的包经常长得不像包：图片后面拼着 zip/rar/7z（图种）、自解压 exe、
NSIS/Inno 安装包、裸 .001 分卷。只读文件头会把图种判成 unknown，更糟的
是把普通 exe 判成 sfx——7-Zip 真能把 PE 当包打开，列出 .text/.rdata，
于是"解压成功"出一堆节数据（2026-12-21 用官方 7z.exe 实测）。

所以这里分三步：文件头命中已知魔数就直接定；头是图片/未知/MZ 时扫内嵌
签名，但每个候选都要过结构校验（7z/rar 查头 CRC、zip 从 EOCD 反推偏移
并核对中央目录），随机数据里凑巧出现的签名过不了这一关；MZ 还要再分
SFX / NSIS / Inno / 普通 PE，后两者绝不交给 7z 当包解。

拼包不只有图种。MP4、PNG、MP3、WAV、PDF 后面都能拼一个包，而视频
本体动辄几个 GB——"只扫前 128MB"对图片够用，对视频必然漏掉尾巴上
的 rar/7z（zip 不怕，EOCD 在文件尾）。认得出的容器先算它的逻辑尾：
MP4 顺着盒子长度跳、PNG 顺着块长度跳、WAV 读 RIFF 长度、MP3 顺着
帧长走、PDF 找 %%EOF。跳读只碰每个结构头那几字节，140MB 的 MP4
定位拼包是毫秒级，媒体数据一字节都不读。逻辑尾正好是文件尾，说明
后面没拼东西，同样不用扫。只有认不出容器、或容器自己说不清尾巴
（MP4 的 mdat 长度写 0 表示"到文件尾"）时，才退回扫前 128MB 加
尾部 16MB 的窗口；窗口中间的内嵌包会漏，这条在文档里写明了。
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
    ("mds", 0, b"MEDIA DESCRIPTOR"),  # MDF/MDS 的描述文件，数据在同名 .mdf
    ("cab", 0, b"MSCF"),
    ("xp3", 0, b"XP3\r\n \n\x1a\x8b\x67\x01"),
    # #224：LZH/ARJ/WIM/DMG 格式签名（7-Zip 支持，detect 先认出来）
    ("lzh", 0, b"\x2d\x6c\x68\x2d"),          # -lh0- .. -lh9-（LHA 系列）
    ("lzh", 0, b"\x2d\x4c\x48\x2d"),          # -LH-（大写变体）
    ("arj", 0, b"\x60\xea"),                   # ARJ v2+（\x60\xea 开头）
    # 老 ARJ 的 "RAR!" 前缀与 RAR 冲突，不单独识别；detect 认不出来时
    # 7-Zip 的外部进程仍能解（fmt 走 unknown 降级链，不挡提取）。
    ("wim", 0, b"MSWIM\x00\x00\x00"),         # WIM（Microsoft Windows Imaging）
    ("dmg", 0, b"NDMP"),                      # DMG（Apple Disk Image，koly 块）
]

_HEAD = 40960
_SCAN_LIMIT = 128 << 20  # 认不出容器时的前端窗口，理由见模块 docstring
_TAIL_LIMIT = 16 << 20  # 同上，尾部窗口：小包拼在大文件后面时签名在这儿
_CHUNK = 8 << 20

_NSIS_MARKER = b"\xef\xbe\xad\xdeNullsoftInst"
_INNO_MARKER = b"Inno Setup Setup Data"


@dataclass(frozen=True)
class Detection:
    """探测结果。format 是内层包的格式，container 说明它藏在什么里面。

    container 取值：None（就是包本体）、"sfx"、"jpeg"/"png"/"mp4"/
    "mp3"/"wav"/"pdf"/…（尾部拼包）、"prefix"（未知前缀）。offset 是
    内层包在文件里的起点，0 表示没藏。container_end 是容器自己声称的
    逻辑尾，算不出来是 None。detail 给人看，比如 Inno 的版本号。
    """

    format: str
    offset: int = 0
    container: str | None = None
    detail: str = ""
    container_end: int | None = None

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
        kind, end = _container(fh, head, size)
        found = _scan_embedded(fh, size, end)
        if found:
            fmt, off = found
            return Detection(fmt, off, kind or "prefix", container_end=end)
        return Detection("unknown", container=kind, container_end=end)


# -- 容器识别与逻辑尾 ------------------------------------------------------
#
# 每家只做结构跳读，不碰媒体数据。算不出尾巴就回 None，调用方退回
# 窗口扫描——认出容器和算出尾巴是两件事，混在一起会让"MP4 但 mdat
# 长度写 0"这种文件连容器名都丢掉。


def _container(fh, head: bytes, size: int) -> tuple[str | None, int | None]:
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "png", _png_end(fh, size)
    if head[:3] == b"\xff\xd8\xff":
        return "jpeg", None  # 熵数据里找 EOI 要全量扫，图片走窗口就够
    if head[:4] == b"GIF8":
        return "gif", None
    if head[:2] == b"BM" and len(head) >= 6:
        (declared,) = struct.unpack_from("<I", head, 2)
        return "bmp", declared if 54 <= declared <= size else None
    if head[:4] in (b"RIFF", b"RF64") and len(head) >= 12:
        kind = {b"WAVE": "wav", b"AVI ": "avi", b"WEBP": "webp"}.get(head[8:12])
        if kind:
            (declared,) = struct.unpack_from("<I", head, 4)
            end = 8 + declared + (declared & 1)  # RIFF 块按偶数对齐补一字节
            return kind, end if declared != 0xFFFFFFFF and 12 <= end <= size else None
    if len(head) >= 8 and head[4:8] in (b"ftyp", b"styp", b"moov", b"mdat", b"free", b"skip"):
        # ftyp 的主品牌分 mp4/mov；老 MOV 可能直接以 mdat/moov 开头
        kind = "mov" if head[8:12] == b"qt  " else "mp4"
        return kind, _mp4_end(fh, size)
    if (i := head[:1024].find(b"%PDF-")) >= 0:
        return "pdf", _pdf_end(fh, size, i)
    if head[:3] == b"ID3" or _mp3_frame_len(head[:4]):
        end = _mp3_end(fh, size)
        # 裸帧同步头在随机数据里不罕见，走通三帧以上才认它是 MP3
        return ("mp3", end) if head[:3] == b"ID3" or end else (None, None)
    return None, None


def _png_end(fh, size: int) -> int | None:
    pos = 8
    while pos + 8 <= size:
        fh.seek(pos)
        head = fh.read(8)
        if len(head) < 8:
            return None
        (length,) = struct.unpack_from(">I", head)
        pos += 12 + length  # 长度+类型+数据+CRC
        if head[4:8] == b"IEND":
            return pos if pos <= size else None
        if length > size:
            return None
    return None


def _mp4_end(fh, size: int) -> int | None:
    pos = boxes = 0
    while pos + 8 <= size:
        fh.seek(pos)
        head = fh.read(16)
        if len(head) < 8:
            break
        (box,) = struct.unpack_from(">I", head)
        if not all(0x20 <= c <= 0x7E for c in head[4:8]):
            break  # 盒子类型是四个可打印 ASCII，不是就说明容器到头了，
            # 后面是拼上去的东西（zip/rar 头都过不了这一关）
        if box == 0:
            return None  # "到文件尾"的 mdat，拼包被它吞了，只能窗口扫
        if box == 1:  # 64 位 largesize
            if len(head) < 16:
                return None
            (box,) = struct.unpack_from(">Q", head, 8)
            if box < 16:
                return None
        elif box < 8:
            return None
        pos += box
        boxes += 1
        if pos > size:
            return None  # 盒子声称的长度越过文件尾，容器本身就截断了
    return pos if boxes and pos else None


def _pdf_end(fh, size: int, start: int) -> int | None:
    """%%EOF 之后就是外来数据。先看尾巴：EOF 在文件尾就没拼东西，不用扫。

    增量更新的 PDF 有多个 %%EOF，拼包时取第一个——从那儿往后扫签名，
    中间的修订数据过不了结构校验；取最后一个反而危险，拼上去的包数据
    里凑巧出现 %%EOF 就会把起点推过包头。
    """
    tail = min(size, 4096)
    fh.seek(size - tail)
    data = fh.read(tail)
    if (i := data.rfind(b"%%EOF")) >= 0 and not data[i + 5 :].strip(b"\r\n \t\x00"):
        return size
    for base, chunk in _chunks(fh, start, size):
        if (i := chunk.find(b"%%EOF")) >= 0:
            end = base + i + 5
            # EOF 后面的换行算 PDF 的，包从换行后开始（扫描容忍填充，
            # 这里只是让 container_end 报得准）
            fh.seek(end)
            rest = fh.read(8)
            return end + (len(rest) - len(rest.lstrip(b"\r\n")))
    return None


_MP3_BITRATES = {
    # (版本组, 层) -> 16 个比特率档（kbps），0/15 档非法
    (1, 1): (0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (1, 2): (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (1, 3): (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (2, 1): (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (2, 2): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    (2, 3): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}
_MP3_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def _mp3_frame_len(head: bytes) -> int | None:
    if len(head) < 4:
        return None
    (bits,) = struct.unpack(">I", head)
    if bits >> 21 != 0x7FF:
        return None
    version, layer = (bits >> 19) & 3, 4 - ((bits >> 17) & 3)
    rate_idx, sample_idx, pad = (bits >> 12) & 15, (bits >> 10) & 3, (bits >> 9) & 1
    if version == 1 or layer == 4 or rate_idx in (0, 15) or sample_idx == 3:
        return None
    bitrate = _MP3_BITRATES[(1 if version == 3 else 2, layer)][rate_idx] * 1000
    sample = _MP3_RATES[version][sample_idx]
    if layer == 1:
        return (12 * bitrate // sample + pad) * 4
    coeff = 144 if layer == 2 or version == 3 else 72
    return coeff * bitrate // sample + pad


def _mp3_end(fh, size: int) -> int | None:
    pos = 0
    fh.seek(0)
    head = fh.read(10)
    if head[:3] == b"ID3" and len(head) == 10:
        tag = 0
        for b in head[6:10]:  # synchsafe：每字节只用低 7 位
            if b & 0x80:
                return None
            tag = tag << 7 | b
        pos = 10 + tag + (10 if head[5] & 0x10 else 0)
    frames = 0
    while pos + 4 <= size:
        fh.seek(pos)
        length = _mp3_frame_len(fh.read(4))
        if not length or pos + length > size:
            break
        pos += length
        frames += 1
    if frames < 3:
        return None
    fh.seek(pos)
    if fh.read(3) == b"TAG" and pos + 128 <= size:  # ID3v1 尾巴
        pos += 128
    return pos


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
    for base, chunk in _chunks(fh, 0, min(size, _SCAN_LIMIT)):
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


def _chunks(fh, start: int, end: int):
    """分块读 [start, end)，块间重叠 64 字节免得签名被切在边界上。"""
    base, carry = start, b""
    while base < end:
        fh.seek(base)
        chunk = fh.read(min(_CHUNK, end - base))
        if not chunk:
            return
        yield base - len(carry), carry + chunk
        carry = chunk[-64:]
        base += len(chunk)


def _scan_embedded(fh, size: int, container_end: int | None = None) -> tuple[str, int] | None:
    """找最早的、结构校验能过的内嵌包。zip 走 EOCD，不扫签名。

    容器尾巴已知时只看尾巴之后：容器本体里的签名（视频帧里凑巧的、
    PDF 流里的）连校验都不用过，拼包只可能在后面。尾巴就是文件尾
    说明没拼东西，直接收工——大视频的探测因此只碰几个结构头。
    """
    z = _zip_offset(fh, size)
    if container_end is not None and container_end >= size:
        # EOCD 贴着文件尾的 zip 仍算数：容器长度字段写得不老实的
        # 拼包工具见过，中央目录核对过的不该被长度字段一票否决
        return ("zip", z) if z else None
    if container_end is not None:
        windows = [(container_end, size)]
        candidates = [(z, "zip")] if z and z >= container_end else []
    else:
        windows = [(0, min(size, _SCAN_LIMIT))]
        if size > _SCAN_LIMIT:
            windows.append((max(_SCAN_LIMIT, size - _TAIL_LIMIT), size))
        candidates = [(z, "zip")] if z else []
    validators = {"7z": _valid_7z, "rar": _valid_rar4, "rar5": _valid_rar5}
    for lo, hi in windows:
        if candidates and min(c[0] for c in candidates) < lo:
            break  # 前面的窗口已经找到更早的了
        for base, chunk in _chunks(fh, lo, hi):
            for fmt, magic in _EMBEDDED:
                start = 0
                while (i := chunk.find(magic, start)) >= 0:
                    off = base + i
                    start = i + 1
                    if off <= 0 or off < lo:
                        continue  # offset 0 文件头那步已经定了；carry 不算新发现
                    # 校验单独读一块：签名贴着块尾时 chunk 里剩不下整个头，
                    # 拿残缺数据校验会把真包判成假签名
                    fh.seek(off)
                    if validators[fmt](fh.read(1024)):
                        candidates.append((off, fmt))
                        break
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
    if binascii.crc32(d[12:32]) & 0xFFFFFFFF != crc:
        return False
    # NextHeaderSize 为 0 的包不存在。不核对偏移在不在文件内：
    # 尾部截断的 7z 也得先认出来，救援那步才有话可说
    (_off, header_size) = struct.unpack_from("<QQ", d, 12)
    return 0 < header_size < (1 << 31)


def _valid_rar4(d: bytes) -> bool:
    """RAR4 主头：CRC 是 HEAD_TYPE..头尾 的 CRC32 低 16 位，类型固定 0x73。"""
    if len(d) < 14:
        return False
    crc, typ, _flags, size = struct.unpack_from("<HBHH", d, 7)
    if typ != 0x73 or not 13 <= size <= 512 or len(d) < 7 + size:
        return False
    if binascii.crc32(d[9 : 7 + size]) & 0xFFFF != crc:
        return False
    # 16 位 CRC 只有 65536 种，媒体数据里凑出来不算稀罕。主头后面
    # 还得跟一个 CRC 对得上的已知块（文件头 0x74、注释 0x75 等），
    # 两道一起过才认。空包（只有结束块 0x7B）同样满足。
    nxt = 7 + size
    if len(d) < nxt + 7:
        return False
    crc2, typ2, _f2, size2 = struct.unpack_from("<HBHH", d, nxt)
    if typ2 not in range(0x72, 0x7C) or size2 < 7 or len(d) < nxt + min(size2, 512):
        return False
    return size2 > 512 or binascii.crc32(d[nxt + 2 : nxt + size2]) & 0xFFFF == crc2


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
