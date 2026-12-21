"""PE（Windows .exe/.dll）静态解析：位数、导入表、管理员清单。

纯标准库、只读字节，不执行、不加载目标文件，Linux 上也能看清一个
Windows 游戏主程序的底细。转区选工具（Locale Emulator 只认 32 位）、
缺运行库提示（导入表里写着它要哪些 DLL）、管理员需求（清单里的
requestedExecutionLevel）都靠这一层，之前项目里这三样全是空白。

边界写明：

- 导入表只说「程序声明要哪些 DLL」，系统里实际装没装 VC++/DirectX
  是注册表和 System32 的事，静态解析看不到，调用方不许假装查过。
- 清单是按 XML 文本在文件里搜 requestedExecutionLevel，不是完整
  的资源目录解析；被加壳/压缩过的程序搜不到，搜不到只代表
  「没看见」，不代表「不需要管理员」。
- 坏文件（截断、改名冒充、加壳改头）一律抛 PeError 或在结果里记
  import_errors，绝不崩调用方——体检的输入本来就是来路不明的文件。
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

MACHINE_NAMES = {
    0x014C: ("x86", 32),
    0x8664: ("x64", 64),
    0xAA64: ("arm64", 64),
    0x01C0: ("arm", 32),
    0x0200: ("ia64", 64),
}

# 数据目录下标（PE 规范固定序）
_DIR_IMPORT = 1
_DIR_DELAY_IMPORT = 13
_DIR_CLR = 14

_MAX_IMPORTS = 512  # 正常游戏几十个；坏文件里的假表不能让解析跑飞
_MAX_NAME = 512
_MANIFEST_SCAN_CAP = 256 * 1024 * 1024


class PeError(Exception):
    """不是能认的 PE。code 给调用方分支，message 给人看。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class PeInfo:
    machine: int
    arch: str  # x86/x64/arm64/unknown(0x....)
    bits: int | None  # 32/64；机器类型认不出就是 None，不猜
    is_dll: bool
    is_dotnet: bool
    subsystem: int | None
    timestamp: int
    imports: list[str] = field(default_factory=list)  # 原样大小写，声明顺序
    delay_imports: list[str] = field(default_factory=list)
    import_errors: list[str] = field(default_factory=list)
    execution_level: str | None = None  # asInvoker/requireAdministrator/highestAvailable
    manifest_scanned: bool = True

    def all_imports(self) -> list[str]:
        """普通 + 延迟导入去重（小写键，保留先出现的写法）。"""
        seen: dict[str, str] = {}
        for name in self.imports + self.delay_imports:
            seen.setdefault(name.lower(), name)
        return list(seen.values())


class _Reader:
    def __init__(self, path: Path):
        self.path = path
        self.size = path.stat().st_size
        self._f = path.open("rb")

    def close(self):
        self._f.close()

    def read_at(self, offset: int, n: int) -> bytes:
        if offset < 0 or offset >= self.size or n <= 0:
            return b""
        self._f.seek(offset)
        return self._f.read(min(n, self.size - offset))

    def unpack(self, fmt: str, offset: int):
        data = self.read_at(offset, struct.calcsize(fmt))
        if len(data) < struct.calcsize(fmt):
            raise PeError("truncated", f"文件在偏移 {offset} 处就断了，像是没下完或解压坏了")
        return struct.unpack(fmt, data)

    def cstring(self, offset: int) -> str | None:
        raw = self.read_at(offset, _MAX_NAME)
        end = raw.find(b"\x00")
        if end <= 0:
            return None
        try:
            text = raw[:end].decode("ascii")
        except UnicodeDecodeError:
            return None
        # DLL 名不该有路径分隔和控制字符；有就是表读歪了，宁可丢
        if any(c in text for c in '\\/<>:"|?*') or not text.isprintable():
            return None
        return text


def _rva_to_offset(rva: int, sections: list[tuple[int, int, int, int]], size: int) -> int | None:
    for vaddr, vsize, raw_ptr, raw_size in sections:
        span = max(vsize, raw_size)
        if vaddr <= rva < vaddr + span:
            offset = raw_ptr + (rva - vaddr)
            return offset if offset < size else None
    # 头部区域 RVA 和文件偏移重合（少数链接器把导入表塞头里）
    if sections and rva < min(s[0] for s in sections if s[0]) and rva < size:
        return rva
    return None


def _read_imports(r: _Reader, rva: int, sections, info_errors: list[str]) -> list[str]:
    out = []
    base = _rva_to_offset(rva, sections, r.size)
    if base is None:
        info_errors.append("导入表指向文件外，程序可能加了壳或坏了")
        return out
    for i in range(_MAX_IMPORTS):
        raw = r.read_at(base + i * 20, 20)
        if len(raw) < 20:
            info_errors.append("导入表没读完文件就断了")
            break
        lookup, _ts, _fwd, name_rva, first_thunk = struct.unpack("<IIIII", raw)
        if not any((lookup, name_rva, first_thunk)):
            break  # 全零描述符 = 表尾
        name_off = _rva_to_offset(name_rva, sections, r.size)
        name = r.cstring(name_off) if name_off is not None else None
        if name:
            out.append(name)
        else:
            info_errors.append(f"第 {i + 1} 个导入项的 DLL 名读不出来")
    else:
        info_errors.append(f"导入项超过 {_MAX_IMPORTS} 个还没到表尾，按坏表处理截断")
    return out


def _read_delay_imports(r: _Reader, rva: int, sections, image_base: int, errors) -> list[str]:
    out = []
    base = _rva_to_offset(rva, sections, r.size)
    if base is None:
        errors.append("延迟导入表指向文件外")
        return out
    for i in range(_MAX_IMPORTS):
        raw = r.read_at(base + i * 32, 32)
        if len(raw) < 32:
            break
        attrs, name_field = struct.unpack("<II", raw[:8])
        if not any(struct.unpack("<8I", raw)):
            break
        # attrs bit0=1 表示字段是 RVA，否则是 VA（老链接器），要减 image base
        name_rva = name_field if attrs & 1 else name_field - image_base
        name_off = _rva_to_offset(name_rva, sections, r.size) if name_rva > 0 else None
        name = r.cstring(name_off) if name_off is not None else None
        if name:
            out.append(name)
    return out


_LEVEL_RE = re.compile(
    rb"requestedExecutionLevel[^>]{0,200}?level\s*=\s*[\"']([A-Za-z]+)[\"']", re.DOTALL
)


def _scan_execution_level(r: _Reader) -> tuple[str | None, bool]:
    """分块搜清单 XML。返回 (level 或 None, 是否扫完了整个文件)。"""
    if r.size > _MANIFEST_SCAN_CAP:
        return None, False
    overlap = 512  # 块边界别把标签切成两半
    pos, tail = 0, b""
    while pos < r.size:
        chunk = tail + r.read_at(pos, 1 << 20)
        m = _LEVEL_RE.search(chunk)
        if m:
            return m.group(1).decode("ascii", "replace"), True
        tail = chunk[-overlap:]
        pos += 1 << 20
    return None, True


def inspect_pe(path: str | Path) -> PeInfo:
    """解析一个 PE 文件。认不出来抛 PeError，导入表局部坏记在结果里。"""
    p = Path(path)
    r = _Reader(p)
    try:
        if r.size == 0:
            raise PeError("empty", "文件是 0 字节，像是解压没完成或被杀软掏空了")
        if r.size < 64 or r.read_at(0, 2) != b"MZ":
            raise PeError("not_pe", "开头没有 MZ 标记，这不是 Windows 程序（可能改错了扩展名）")
        (pe_off,) = r.unpack("<I", 0x3C)
        if pe_off <= 0 or pe_off + 24 > r.size or r.read_at(pe_off, 4) != b"PE\x00\x00":
            raise PeError("not_pe", "有 MZ 头但找不到 PE 头，可能是远古 DOS 程序或文件坏了")
        machine, n_sections, timestamp, _sym, _nsym, opt_size, characteristics = r.unpack(
            "<HHIIIHH", pe_off + 4
        )
        opt = pe_off + 24
        if opt_size < 2 or opt + opt_size > r.size:
            raise PeError("truncated", "可选头超出文件范围，文件像是被截断了")
        (magic,) = r.unpack("<H", opt)
        if magic not in (0x10B, 0x20B):
            raise PeError("not_pe", f"可选头魔数 0x{magic:x} 不认识，不是标准 PE32/PE32+")
        pe32plus = magic == 0x20B
        image_base = r.unpack("<Q" if pe32plus else "<I", opt + 24)[0]
        subsystem_off = opt + 68
        subsystem = r.unpack("<H", subsystem_off)[0] if opt_size >= 70 else None
        dirs_off = opt + (112 if pe32plus else 96)
        n_dirs = r.unpack("<I", dirs_off - 4)[0] if opt_size >= (112 if pe32plus else 96) else 0
        directories = []
        for i in range(min(n_dirs, 16)):
            if dirs_off + i * 8 + 8 > opt + opt_size:
                break
            directories.append(r.unpack("<II", dirs_off + i * 8))  # (rva, size)

        sections = []
        sec_off = opt + opt_size
        for i in range(min(n_sections, 96)):
            raw = r.read_at(sec_off + i * 40, 40)
            if len(raw) < 40:
                break
            vsize, vaddr, raw_size, raw_ptr = struct.unpack("<IIII", raw[8:24])
            sections.append((vaddr, vsize, raw_ptr, raw_size))

        arch, bits = MACHINE_NAMES.get(machine, (f"unknown(0x{machine:04x})", None))
        if bits is None and magic == 0x20B:
            bits = 64  # PE32+ 本身就是 64 位布局，机器名不认得位数也确定
        info = PeInfo(
            machine=machine,
            arch=arch,
            bits=bits,
            is_dll=bool(characteristics & 0x2000),
            is_dotnet=len(directories) > _DIR_CLR and directories[_DIR_CLR][0] != 0,
            subsystem=subsystem,
            timestamp=timestamp,
        )
        if len(directories) > _DIR_IMPORT and directories[_DIR_IMPORT][0]:
            info.imports = _read_imports(
                r, directories[_DIR_IMPORT][0], sections, info.import_errors
            )
        if len(directories) > _DIR_DELAY_IMPORT and directories[_DIR_DELAY_IMPORT][0]:
            info.delay_imports = _read_delay_imports(
                r, directories[_DIR_DELAY_IMPORT][0], sections, image_base, info.import_errors
            )
        info.execution_level, info.manifest_scanned = _scan_execution_level(r)
        return info
    finally:
        r.close()
