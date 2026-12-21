"""造结构真实的 PE 文件给静态解析测试。

不是 b"MZ" + 零填充那种糊弄货：DOS 头、COFF、可选头（PE32/PE32+）、
数据目录、节表、导入描述符表和 DLL 名字符串都按规范摆，解析器走的
每一步偏移换算都被真走一遍。代码节是空的，所以它不能真运行——
体检只读结构，这条边界测试和文档里都写明。
"""

from __future__ import annotations

import struct
from pathlib import Path

_SECTION_VA = 0x1000


def make_pe(
    path: Path,
    *,
    bits: int = 32,
    imports: tuple[str, ...] = ("KERNEL32.dll", "USER32.dll"),
    delay_imports: tuple[str, ...] = (),
    execution_level: str | None = None,
    dotnet: bool = False,
    dll: bool = False,
) -> Path:
    pe32plus = bits == 64
    machine = 0x8664 if pe32plus else 0x014C
    opt_size = 240 if pe32plus else 224
    headers_size = 64 + 4 + 20 + opt_size + 40
    raw_ptr = (headers_size + 0x1FF) & ~0x1FF

    # 节内容：导入表 | 延迟导入表 | 名字符串 | 清单 XML
    import_table_size = (len(imports) + 1) * 20 if imports else 0
    delay_offset = import_table_size
    delay_table_size = (len(delay_imports) + 1) * 32 if delay_imports else 0
    strings_offset = delay_offset + delay_table_size
    strings = b""
    name_rvas = {}
    for name in (*imports, *delay_imports):
        if name not in name_rvas:
            name_rvas[name] = _SECTION_VA + strings_offset + len(strings)
            strings += name.encode("ascii") + b"\x00"
    section = b""
    for name in imports:
        section += struct.pack("<IIIII", _SECTION_VA, 0, 0, name_rvas[name], _SECTION_VA)
    if imports:
        section += b"\x00" * 20
    for name in delay_imports:
        # attrs bit0=1：字段是 RVA（现代链接器的写法）
        section += struct.pack("<8I", 1, name_rvas[name], 0, _SECTION_VA, _SECTION_VA, 0, 0, 0)
    if delay_imports:
        section += b"\x00" * 32
    section += strings
    if execution_level:
        section += (
            b'<?xml version="1.0"?><assembly><trustInfo><security>'
            b'<requestedPrivileges><requestedExecutionLevel level="'
            + execution_level.encode()
            + b'" uiAccess="false"/></requestedPrivileges></security></trustInfo></assembly>'
        )
    section = section.ljust((len(section) + 0x1FF) & ~0x1FF or 0x200, b"\x00")

    dos = bytearray(64)
    dos[:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, 64)
    characteristics = 0x2000 | 0x0002 if dll else 0x0002
    coff = struct.pack("<HHIIIHH", machine, 1, 0x5E000000, 0, 0, opt_size, characteristics)

    opt = bytearray(opt_size)
    struct.pack_into("<H", opt, 0, 0x20B if pe32plus else 0x10B)
    if pe32plus:
        struct.pack_into("<Q", opt, 24, 0x140000000)
    else:
        struct.pack_into("<I", opt, 24, 0x400000)
    struct.pack_into("<H", opt, 68, 2)  # subsystem: Windows GUI
    dirs_off = 112 if pe32plus else 96
    struct.pack_into("<I", opt, dirs_off - 4, 16)
    if imports:
        struct.pack_into("<II", opt, dirs_off + 1 * 8, _SECTION_VA, import_table_size)
    if delay_imports:
        struct.pack_into(
            "<II", opt, dirs_off + 13 * 8, _SECTION_VA + delay_offset, delay_table_size
        )
    if dotnet:
        struct.pack_into("<II", opt, dirs_off + 14 * 8, _SECTION_VA + 0x100, 72)

    section_header = struct.pack(
        "<8sIIIIIIHHI",
        b".rdata\x00\x00",
        len(section),
        _SECTION_VA,
        len(section),
        raw_ptr,
        0,
        0,
        0,
        0,
        0x40000040,
    )
    blob = bytes(dos) + b"PE\x00\x00" + coff + bytes(opt) + section_header
    blob = blob.ljust(raw_ptr, b"\x00") + section
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(blob)
    return path
