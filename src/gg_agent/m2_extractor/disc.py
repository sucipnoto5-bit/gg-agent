"""光盘镜像与多碟的判定层（issue #39）。

这里只做判定和扇区剥离，不另写一套 ISO 读取：BIN/MDF 剥成 ISO 后
走现有后端（docs/archive-formats.md 的既定路线）。判定要回答的是
用户真正问的几件事：这是第几碟、还缺哪碟、这个镜像能不能转、
不能转是为什么、.rev 恢复卷够不够补、当前 unrar 版本能不能碰它。

UnRAR 版本门（#39 评论定版口径，不擅自改）：
- .rev 硬门 7.23：低于或版本未知，不让 unrar 接触 .rev
  （CVE-2026-14191，缺卷自动恢复也会触发）。
- 一般解压软门 7.30 正式版：低于（含 beta）先 warn 不拒绝；
  升成拒绝等 Sato 拍板。
- UnRAR 本身不支持 ``rc`` 重建，.rev 够数也只能指引 WinRAR/rar。
- 7.30 起总卷 >4096 或缺卷 >1024 时不再自动用 REV 补卷。
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------- 多碟

_CN_NUM = {
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}
_DISC_PATTERNS = [
    # Disc1 / Disk 2 / CD-3 / DVD_4 / [CD2]，可带 of N
    re.compile(
        r"[\[\(【]?(?<![a-z])(?:disc|disk|cd|dvd)[\s._-]*(\d{1,2})(?:\s*(?:of|/)\s*(\d{1,2}))?[\]\)】]?",
        re.I,
    ),
    # 第2碟 / 第 3 盘 / 第二碟
    re.compile(r"第\s*(\d{1,2}|[一二三四五六七八九十])\s*[碟盘]"),
]


@dataclass
class DiscSet:
    base: str
    present: list[int]
    missing: list[int]
    paths: list[Path] = field(default_factory=list)  # 按碟序
    duplicates: list[int] = field(default_factory=list)
    declared_total: int | None = None

    @property
    def complete(self) -> bool:
        return not self.missing and not self.duplicates

    def as_dict(self) -> dict:
        return {
            "base": self.base,
            "present": self.present,
            "missing": self.missing,
            "duplicates": self.duplicates,
            "declared_total": self.declared_total,
            "complete": self.complete,
            "paths": [str(p) for p in self.paths],
        }


def parse_disc_name(name: str) -> tuple[str, int, int | None] | None:
    """(归一化 base, 碟号, 声明总碟数)。认不出碟号回 None。

    base 把碟号段挖掉再压空白/分隔符，这样 ``Game Disc1.iso`` 和
    ``Game_Disc_2.iso`` 能归到一组。只认带数字的形态，``CD Projekt``
    这类不会误判。
    """
    stem = Path(name).stem
    for pat in _DISC_PATTERNS:
        m = pat.search(stem)
        if not m:
            continue
        raw = m.group(1)
        disc = int(raw) if raw.isdigit() else _CN_NUM[raw]
        if disc < 1:
            continue
        total = None
        if m.lastindex and m.lastindex >= 2 and m.group(2):
            total = int(m.group(2))
        base = (stem[: m.start()] + " " + stem[m.end() :]).strip(" ._-[]()【】")
        base = re.sub(r"[\s._-]+", " ", base).strip().lower()
        if base:
            return base, disc, total
    return None


def group_discs(paths: list[str | Path]) -> list[DiscSet]:
    """把一堆文件按多碟组归类。缺碟按 max(现有, 声明总数) 算。"""
    groups: dict[str, dict] = {}
    for raw in paths:
        p = Path(raw)
        got = parse_disc_name(p.name)
        if not got:
            continue
        base, disc, total = got
        g = groups.setdefault(base, {"found": {}, "dups": [], "total": None})
        if disc in g["found"]:
            g["dups"].append(disc)
        else:
            g["found"][disc] = p
        if total:
            g["total"] = max(g["total"] or 0, total)
    out = []
    for base, g in sorted(groups.items()):
        present = sorted(g["found"])
        top = max([*present, g["total"] or 0])
        missing = [n for n in range(1, top + 1) if n not in g["found"]]
        out.append(
            DiscSet(
                base=base,
                present=present,
                missing=missing,
                paths=[g["found"][n] for n in present],
                duplicates=sorted(set(g["dups"])),
                declared_total=g["total"],
            )
        )
    return out


def disc_siblings(path: str | Path) -> DiscSet | None:
    """某个文件所在目录里的同组多碟。不是多碟命名回 None。"""
    p = Path(path)
    got = parse_disc_name(p.name)
    if not got or not p.parent.is_dir():
        return None
    sets = group_discs([s for s in p.parent.iterdir() if s.is_file()])
    return next((s for s in sets if s.base == got[0]), None)


def plan_disc_merge(extracted: list[str | Path]) -> dict:
    """合并提取的冲突判定：各碟解出的目录叠放时，哪些相对路径撞车。

    只判定不搬文件。撞车如实列出（哪几碟都有），不静默覆盖——
    多碟游戏同名文件常常是各碟自己的数据，覆盖了就装不上。
    """
    seen: dict[str, list[int]] = {}
    for i, raw in enumerate(extracted, 1):
        root = Path(raw)
        if not root.is_dir():
            continue
        for f in root.rglob("*"):
            if f.is_file():
                seen.setdefault(f.relative_to(root).as_posix(), []).append(i)
    conflicts = {rel: discs for rel, discs in sorted(seen.items()) if len(discs) > 1}
    return {"files": len(seen), "conflicts": conflicts, "safe_to_overlay": not conflicts}


# ------------------------------------------------------------ BIN / CUE

# CUE 的 TRACK 模式 -> (扇区大小, 数据偏移, 数据大小, 是否数据轨)
_CUE_MODES = {
    "MODE1/2048": (2048, 0, 2048, True),
    "MODE1/2352": (2352, 16, 2048, True),
    "MODE2/2336": (2336, 8, 2328, True),
    "MODE2/2352": (2352, 24, 2048, True),  # 按 Form1 取；Form2 扇区会截断，判定里明说
    "AUDIO": (2352, 0, 2352, False),
    "CDI/2336": (2336, 8, 2328, True),
    "CDI/2352": (2352, 24, 2048, True),
}


@dataclass
class CueTrack:
    number: int
    mode: str
    file: str
    index_sector: int = 0  # INDEX 01 的扇区位置（MSF 换算，75 扇区/秒）


@dataclass
class DiscImageJudgment:
    kind: str  # "bin-cue" | "mdf-mds"
    extractable: bool
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    data_file: str | None = None
    sector_size: int | None = None  # MDF 里的步长（含子通道时更大）
    data_offset: int = 0
    data_size: int = 2048
    start_offset: int = 0  # 数据轨在镜像文件里的字节偏移
    sector_count: int | None = None
    tracks: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "extractable": self.extractable,
            "problems": self.problems,
            "warnings": self.warnings,
            "data_file": self.data_file,
            "sector_size": self.sector_size,
            "data_offset": self.data_offset,
            "data_size": self.data_size,
            "start_offset": self.start_offset,
            "sector_count": self.sector_count,
            "tracks": self.tracks,
        }

    @property
    def summary(self) -> str:
        if self.problems:
            return "；".join(self.problems)
        return f"{self.kind} 可剥扇区转 ISO（扇区 {self.sector_size}，数据 {self.data_size}）"


def _msf_to_sector(msf: str) -> int:
    m, s, f = (int(x) for x in msf.split(":"))
    return (m * 60 + s) * 75 + f


def parse_cue(text: str) -> list[CueTrack]:
    tracks: list[CueTrack] = []
    current_file = ""
    for line in text.splitlines():
        line = line.strip()
        if m := re.match(r'FILE\s+(?:"([^"]+)"|(\S+))', line, re.I):
            current_file = m.group(1) or m.group(2)
        elif m := re.match(r"TRACK\s+(\d+)\s+(\S+)", line, re.I):
            tracks.append(CueTrack(int(m.group(1)), m.group(2).upper(), current_file))
        elif (m := re.match(r"INDEX\s+01\s+(\d+:\d+:\d+)", line, re.I)) and tracks:
            tracks[-1].index_sector = _msf_to_sector(m.group(1))
    return tracks


def judge_bin_cue(cue_path: str | Path) -> DiscImageJudgment:
    """BIN/CUE 判定：数据轨模式、BIN 在不在、大小对不对得上扇区。"""
    cue = Path(cue_path)
    j = DiscImageJudgment(kind="bin-cue", extractable=False)
    try:
        text = cue.read_bytes().decode("utf-8", "replace")
    except OSError as e:
        j.problems.append(f"CUE 读不了：{e}")
        return j
    tracks = parse_cue(text)
    if not tracks:
        j.problems.append("CUE 里没有 TRACK，这不是有效的 BIN/CUE 描述")
        return j
    j.tracks = [
        {"number": t.number, "mode": t.mode, "file": t.file, "index_sector": t.index_sector}
        for t in tracks
    ]
    data = next((t for t in tracks if _CUE_MODES.get(t.mode, (0, 0, 0, False))[3]), None)
    audio = [t for t in tracks if t.mode == "AUDIO"]
    if audio:
        j.warnings.append(f"含 {len(audio)} 条音轨，合并提取只取数据轨，音轨不提取")
    if data is None:
        j.problems.append("CUE 里没有数据轨（只有音轨或未知模式），没有可提取的文件系统")
        return j
    sector, offset, size, _ = _CUE_MODES[data.mode]
    j.sector_size, j.data_offset, j.data_size = sector, offset, size
    if data.mode in ("MODE2/2352", "CDI/2352"):
        j.warnings.append("MODE2 按 Form1（2048）剥离；若含 Form2 扇区会被截断，先挂载核对")
    if data.mode in ("MODE2/2336", "CDI/2336"):
        j.warnings.append("MODE2/2336 剥出的不是标准 ISO 扇区，现有后端可能读不了")
    bin_path = cue.parent / data.file
    if not bin_path.is_file():
        # CUE 里常写原机器的路径或改过名；同名 .bin 在旁边就认它并明说
        alt = cue.with_suffix(".bin")
        if alt.is_file():
            j.warnings.append(f"CUE 指向的 {data.file} 不在，改用同名 {alt.name}")
            bin_path = alt
        else:
            j.problems.append(f"CUE 指向的 BIN 不在：{data.file}（和 CUE 放同一目录再试）")
            return j
    j.data_file = str(bin_path)
    total = bin_path.stat().st_size
    if total % sector:
        j.problems.append(f"BIN 大小 {total} 不是扇区 {sector} 的整数倍，文件可能截断或模式写错")
        return j
    j.start_offset = data.index_sector * sector
    j.sector_count = total // sector - data.index_sector
    if j.sector_count <= 0:
        j.problems.append("数据轨 INDEX 位置超出 BIN 大小")
        return j
    j.extractable = True
    return j


def judge_bin_without_cue(bin_path: str | Path) -> DiscImageJudgment:
    """裸 BIN（没 CUE）：按大小能整除的扇区推断，明说是推断。"""
    p = Path(bin_path)
    j = DiscImageJudgment(kind="bin-cue", extractable=False, data_file=str(p))
    size = p.stat().st_size if p.is_file() else 0
    if size and size % 2352 == 0:
        j.sector_size, j.data_offset, j.data_size = 2352, 16, 2048
        j.sector_count = size // 2352
        j.warnings.append("没有 CUE，按 MODE1/2352 推断剥离；若实际是 MODE2 结果会不对")
        j.extractable = True
    elif size and size % 2048 == 0:
        j.sector_size, j.data_offset, j.data_size = 2048, 0, 2048
        j.sector_count = size // 2048
        j.warnings.append("没有 CUE，大小是 2048 整数倍，可能本来就是 ISO 改了后缀")
        j.extractable = True
    else:
        j.problems.append(f"BIN 大小 {size} 对不上 2352/2048 扇区，又没有 CUE 说明模式")
    return j


# ------------------------------------------------------------ MDF / MDS

# MDS 轨道模式字节 -> (名称, 数据偏移(步长2352时), 数据大小)
_MDS_MODES = {
    0xA9: ("AUDIO", 0, 2352),
    0xAA: ("MODE1", 16, 2048),
    0xAB: ("MODE2", 16, 2336),
    0xAC: ("MODE2_FORM1", 24, 2048),
    0xAD: ("MODE2_FORM2", 24, 2324),
    0xEC: ("MODE2+SUB", 24, 2048),
    0x02: ("DVD", 0, 2048),
}
_STRIDES = (2048, 2336, 2352, 2448, 2324)


def judge_mdf_mds(mds_path: str | Path) -> DiscImageJudgment:
    """MDF/MDS 判定：解析 MDS 头/会话/轨道块，MDF 步长靠大小反推。

    MDS 的 sector_size 字段各家写得不一致（有写数据大小、有写步长），
    不单信它：用索引块的扇区数去除 MDF 大小，落在已知步长里才算数。
    结构偏移对照 PSXSPX 的 MDS 格式文档核过。
    """
    mds = Path(mds_path)
    j = DiscImageJudgment(kind="mdf-mds", extractable=False)
    try:
        raw = mds.read_bytes()
    except OSError as e:
        j.problems.append(f"MDS 读不了：{e}")
        return j
    if len(raw) < 0x58 or raw[:16] != b"MEDIA DESCRIPTOR":
        j.problems.append("不是 MDS 描述文件（缺 MEDIA DESCRIPTOR 签名）")
        return j
    sessions = struct.unpack_from("<H", raw, 0x14)[0]
    session_off = struct.unpack_from("<I", raw, 0x50)[0]
    if sessions < 1 or session_off + 0x18 > len(raw):
        j.problems.append("MDS 会话表损坏（会话数或偏移不对）")
        return j
    block_count = raw[session_off + 0x0A]
    tracks_off = struct.unpack_from("<I", raw, session_off + 0x14)[0]
    tracks = []
    for i in range(block_count):
        off = tracks_off + i * 0x50
        if off + 0x50 > len(raw):
            j.problems.append("MDS 轨道块截断")
            return j
        mode, sub = raw[off], raw[off + 1]
        point = raw[off + 4]
        if point >= 0xA0:
            continue  # lead-in 信息块，不是真轨道
        index_off = struct.unpack_from("<I", raw, off + 0x0C)[0]
        sector_field = struct.unpack_from("<H", raw, off + 0x10)[0]
        start_offset = struct.unpack_from("<Q", raw, off + 0x28)[0]
        sectors = None
        if index_off > 0 and index_off + 8 <= len(raw):
            pregap, main = struct.unpack_from("<II", raw, index_off)
            sectors = pregap + main
        tracks.append(
            {
                "number": point,
                "mode": _MDS_MODES.get(mode, (f"0x{mode:02X}", 0, 0))[0],
                "mode_byte": mode,
                "subchannels": sub,
                "sector_field": sector_field,
                "start_offset": start_offset,
                "sectors": sectors,
            }
        )
    j.tracks = tracks
    data = next((t for t in tracks if t["mode"] != "AUDIO" and t["mode_byte"] in _MDS_MODES), None)
    if data is None:
        j.problems.append("MDS 里没有可识别的数据轨")
        return j
    mdf = mds.with_suffix(".mdf")
    if not mdf.is_file() and mds.parent.is_dir():
        mdf = next((s for s in mds.parent.iterdir() if s.suffix.lower() == ".mdf"), mdf)
    if not mdf.is_file():
        j.problems.append(
            f"MDF 数据文件不在（期望 {mds.with_suffix('.mdf').name}，和 MDS 放同一目录）"
        )
        return j
    j.data_file = str(mdf)
    total = mdf.stat().st_size
    _, offset, size = _MDS_MODES[data["mode_byte"]]
    stride = None
    if data["sectors"]:
        span = total - data["start_offset"]
        if span % data["sectors"] == 0 and span // data["sectors"] in _STRIDES:
            stride = span // data["sectors"]
    if stride is None:
        cands = [s for s in _STRIDES if total % s == 0]
        if len(cands) == 1:
            stride = cands[0]
            j.warnings.append(f"MDS 没给出可信扇区数，步长按 MDF 大小推断为 {stride}")
        elif data["sector_field"] in cands:
            stride = data["sector_field"]
            j.warnings.append(f"步长取 MDS 字段 {stride}（大小也能整除，未经扇区数验证）")
    if stride is None:
        j.problems.append(
            f"MDF 大小 {total} 推不出扇区步长（候选 {_STRIDES}），不敢乱剥，先挂载或转 ISO"
        )
        return j
    j.sector_size = stride
    j.data_size = min(size, stride)
    j.data_offset = offset if stride >= 2352 else 0
    if stride == 2448:
        j.warnings.append("含 96 字节子通道，剥离时跳过子通道")
    j.start_offset = data["start_offset"]
    j.sector_count = data["sectors"] or (total - j.start_offset) // stride
    j.extractable = True
    return j


def strip_sectors(judgment: DiscImageJudgment, dest: str | Path) -> Path:
    """按判定把数据轨剥成 ISO（流式，不整读进内存）。判定不可剥就抛。"""
    if not judgment.extractable or not judgment.data_file or not judgment.sector_size:
        raise ValueError(f"判定不可剥离：{judgment.summary}")
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    remaining = judgment.sector_count
    with open(judgment.data_file, "rb") as src, open(dest, "wb") as out:
        src.seek(judgment.start_offset)
        while remaining is None or remaining > 0:
            sector = src.read(judgment.sector_size)
            if len(sector) < judgment.sector_size:
                break
            out.write(sector[judgment.data_offset : judgment.data_offset + judgment.data_size])
            if remaining is not None:
                remaining -= 1
    return dest


def to_iso(judgment: DiscImageJudgment, staging_dir: str | Path) -> Path:
    """#210：判定可剥时把数据轨剥成 ISO 放进暂存目录，文件名固定。

    供 scheduler 的 BIN/MDF 自动转换用；调用方负责 staging 目录的生命周期
    （调度器的 finally 会把残留移入隔离区，不真删）。
    """
    staging_dir = Path(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)
    return strip_sectors(judgment, staging_dir / "data.iso")


def judge_disc(archive: str | Path) -> DiscImageJudgment:
    """#210：按文件形态选判定器（MDS → mdf_mds；BIN → 找同名 CUE，没有走裸 BIN 推断）。"""
    p = Path(archive)
    if p.suffix.lower() == ".mds":
        return judge_mdf_mds(p)
    cue = p.with_suffix(".cue")
    return judge_bin_cue(cue) if cue.is_file() else judge_bin_without_cue(p)


# ------------------------------------------------------------ .rev 判定

REV_HARD_GATE = (7, 23)  # CVE-2026-14191 修复版
REV_SOFT_GATE = (7, 30)  # 已知 UnRAR CVE 全修的最低正式版；warn 不拒绝


@dataclass(frozen=True)
class ToolVersion:
    major: int
    minor: int
    beta: bool = False

    def __lt__(self, other: tuple[int, int]) -> bool:
        # beta 排在同号正式版之前：7.30 beta < 7.30 正式版
        return (self.major, self.minor) < other or ((self.major, self.minor) == other and self.beta)

    def __str__(self) -> str:
        return f"{self.major}.{self.minor:02d}" + (" beta" if self.beta else "")


def parse_unrar_banner(text: str) -> ToolVersion | None:
    """从 banner 首行解析版本。只认工具自报的 RAR 版本号，
    不拿 Debian 包号（1:7.2.7 之类）比——那会把 7.2.7 误判成高于 7.23。"""
    m = re.search(r"\b(?:UNRAR|RAR)\s+(\d+)\.(\d+)(\s+beta)?", text or "", re.I)
    if not m:
        return None
    return ToolVersion(int(m.group(1)), int(m.group(2)), bool(m.group(3)))


def find_rev_files(archive: str | Path) -> list[Path]:
    """同目录下与这个包同族的 .rev 恢复卷。"""
    p = Path(archive)
    if not p.parent.is_dir():
        return []
    stem = re.sub(r"\.part\d+$", "", p.stem, flags=re.I)
    stem = re.sub(r"\.r\d\d$", "", stem, flags=re.I)
    out = []
    for sib in sorted(p.parent.iterdir()):
        if sib.suffix.lower() != ".rev" or not sib.is_file():
            continue
        s = re.sub(r"\.part\d+$", "", sib.stem, flags=re.I)
        if s.lower() == stem.lower():
            out.append(sib)
    return out


@dataclass
class RevJudgment:
    verdict: str
    message: str
    missing: int = 0
    rev_count: int = 0
    may_run_unrar: bool = True  # False = 硬门拦下，不许 unrar 碰 .rev
    soft_warn: str | None = None

    def as_dict(self) -> dict:
        return {
            "verdict": self.verdict,
            "message": self.message,
            "missing": self.missing,
            "rev_count": self.rev_count,
            "may_run_unrar": self.may_run_unrar,
            "soft_warn": self.soft_warn,
        }


def judge_rev(
    *,
    missing: int,
    rev_count: int,
    total_volumes: int = 0,
    version: ToolVersion | None,
) -> RevJudgment:
    """缺卷 × .rev × 版本门的判定表（#39 定版口径）。

    够数也只能指引 WinRAR/rar 的 rc（UnRAR 不支持重建）；版本低于
    硬门或未知时 may_run_unrar=False，调用方不得对缺卷集跑 unrar
    （自动恢复会碰 .rev，CVE-2026-14191）。
    """
    soft = None
    if version is None or version < REV_SOFT_GATE:
        shown = str(version) if version else "未知"
        soft = (
            f"UnRAR 版本 {shown} 低于 7.30，存在已公开的路径/链接类漏洞，"
            "建议从 rarlab 官网升级（先提醒，不拒绝解压）"
        )
    if missing <= 0:
        return RevJudgment("no_missing", "卷齐，不需要恢复卷", 0, rev_count, True, soft)
    if rev_count <= 0:
        return RevJudgment(
            "no_rev",
            f"缺 {missing} 卷，旁边没有 .rev 恢复卷，只能补下缺的卷",
            missing,
            0,
            True,
            soft,
        )
    if version is None or version < REV_HARD_GATE:
        shown = str(version) if version else "未知"
        return RevJudgment(
            "rev_version_blocked",
            f"缺 {missing} 卷，有 {rev_count} 个 .rev，但 UnRAR {shown} 低于 7.23"
            "（或版本未知）：旧版解析 .rev 有已知堆溢出（CVE-2026-14191），"
            "不会让它碰恢复卷。先升级 UnRAR/WinRAR，或补下缺的卷",
            missing,
            rev_count,
            False,
            soft,
        )
    if total_volumes > 4096 or missing > 1024:
        return RevJudgment(
            "rev_volume_limit",
            f"缺 {missing} 卷（总卷 {total_volumes}），超过 7.30 的自动补卷上限"
            "（总卷 4096 / 缺卷 1024），用 WinRAR 手动修复或补下缺卷",
            missing,
            rev_count,
            True,
            soft,
        )
    if rev_count < missing:
        return RevJudgment(
            "rev_not_enough",
            f"缺 {missing} 卷，有 {rev_count} 个 .rev，不够补（N 个恢复卷最多补 N 卷），"
            "还要补下其余缺卷",
            missing,
            rev_count,
            True,
            soft,
        )
    return RevJudgment(
        "rev_enough_needs_rar",
        f"缺 {missing} 卷，有 {rev_count} 个 .rev，够补。但 UnRAR 不能用 .rev 重建，"
        "要用 WinRAR/rar（≥7.23）的修复功能，或补下缺的卷；不会自动恢复",
        missing,
        rev_count,
        True,
        soft,
    )
