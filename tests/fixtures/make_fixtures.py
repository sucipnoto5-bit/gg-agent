"""合成 fixture 生成器（spike-4）：六类样本，CI 可跑，不含真实游戏内容。

加密分卷用标准库做不了真 RAR 加密，这里生成"分卷命名+魔数头"的样本验
分卷完整性与识别，真加密 RAR 待 Windows 真机用 7-Zip 造（人工清单）。
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path


def _zip(entries: dict[str, bytes], **kw) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, **kw) as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


def make_all(dest: str | Path) -> dict[str, Path]:
    """在 dest 下生成六类样本，返回 名称->路径。"""
    d = Path(dest)
    d.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}
    inner = _zip({"game.exe": b"MZ" + b"\x00" * 100, "data/readme.txt": "説明".encode()})
    mid = _zip({"inner.zip": inner, "note.txt": b"hi"})
    out["nested"] = d / "nested.zip"
    out["nested"].write_bytes(_zip({"mid.zip": mid}))
    out["disguised"] = d / "photo.jpg"  # zip 魔数、jpg 后缀
    out["disguised"].write_bytes(_zip({"a.txt": b"real zip"}))
    # CP932 文件名：用 cp932 字节名写 zip（zipfile 接受 bytes 名需手动构造 ZipInfo）
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        info = zipfile.ZipInfo("dummy")
        info.filename = "日本語ファイル.txt".encode("cp932").decode("cp437")
        z.writestr(info, b"cp932")
    out["cp932"] = d / "cp932.zip"
    out["cp932"].write_bytes(buf.getvalue())
    # 分卷：RAR 魔数头 + part1/part3（故意缺 part2）
    for n in (1, 3):
        p = d / f"game.part{n}.rar"
        p.write_bytes(b"Rar!\x1a\x07\x01\x00" + b"\x00" * 64)
    out["volume"] = d / "game.part1.rar"
    out["traversal"] = d / "traversal.zip"
    out["traversal"].write_bytes(_zip({"../evil.txt": b"x", "ok.txt": b"y"}))
    out["zipbomb"] = d / "zipbomb.zip"  # 高压缩比，解压预算应拦
    out["zipbomb"].write_bytes(_zip({"big.bin": b"\x00" * (20 << 20)}))
    out["sfx"] = d / "setup.exe"  # 真自解压：PE 头后面拼着 zip
    stub = bytearray(0x80)
    stub[:2] = b"MZ"
    stub[0x3C:0x40] = (0x80).to_bytes(4, "little")
    out["sfx"].write_bytes(bytes(stub) + b"PE\x00\x00" + b"\x00" * 400 + inner)
    out["plain_exe"] = d / "game.exe"  # 普通 exe，不该被当成包
    out["plain_exe"].write_bytes(bytes(stub) + b"PE\x00\x00" + b"\x00" * 400)
    out["unknown"] = d / "mystery.bin"
    out["unknown"].write_bytes(b"\x01\x02\x03\x04" * 16)
    return out
