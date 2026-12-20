"""魔数检测：不信任后缀。签名为公开文件格式常量，自写表。"""

from __future__ import annotations

from pathlib import Path

# (格式, 偏移, 魔数)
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
    ("xp3", 0, b"XP3\r\n \n\x1a\x8b\x67\x01"),
    ("sfx", 0, b"MZ"),
]


def detect_format(path: str | Path) -> str:
    """读文件头判格式，未知返回 unknown（不硬猜）。"""
    with open(path, "rb") as fh:
        head = fh.read(34816)
    for fmt, off, magic in _SIGNATURES:
        if head[off : off + len(magic)] == magic:
            return fmt
    return "unknown"
