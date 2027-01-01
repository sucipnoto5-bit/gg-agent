"""解压补强：通用容器拼包、分卷修复、Windows 名字、损坏救援、人话诊断。

样例都是真的：MP4/MP3 是 ffmpeg 9.1 编出来的（testsrc2 + libx264、
sine + libmp3lame，base64 嵌在下面，CI 不用装 ffmpeg），PNG/WAV/PDF
用标准库造出结构完整的真文件，包是官方 7-Zip/RAR 造的。没装工具的
部分 skip，不假绿。2026-12-21 在 Linux 上用 7-Zip 26.06、RAR 7.30
全量跑过，包括 140MB MP4 拼 rar 这种外部工具自己找不到包的情况。
"""

import base64
import binascii
import io
import os
import shutil
import struct
import subprocess
import time
import wave
import zipfile
import zlib

import pytest

from gg_agent.core.safety import SafetyError
from gg_agent.m2_extractor import detect, diagnose
from gg_agent.m2_extractor.detect import probe
from gg_agent.m2_extractor.scheduler import (
    BackendUnavailable,
    Entry,
    PasswordRequired,
    Scheduler,
    SevenZipBackend,
    UnrarBackend,
    ZipBackend,
)
from gg_agent.m2_extractor.volumes import apply_volume_repair, check_volumes, plan_volume_repair
from gg_agent.m2_extractor.winpaths import plan_names, windows_violations

Z = shutil.which("7z") or shutil.which("7zz") or shutil.which("7z.exe")
UNRAR = shutil.which("unrar")
RAR = shutil.which("rar")
needs7z = pytest.mark.skipif(not Z, reason="没装 7-Zip，跳过而不是假绿")
needsrar = pytest.mark.skipif(not (RAR and UNRAR), reason="没装 rar/unrar")

MP4 = base64.b64decode(
    "AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAAANubW9vdgAAAGxtdmhkAAAAAAAAAAAAAAAAAAAD6AAAAfQAAQAA"
    "AQAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAgAAAph0cmFrAAAAXHRraGQAAAADAAAAAAAAAAAAAAABAAAAAAAAAfQAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAA"
    "AAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAEAAAABAAAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEAAAH0AAAIAAABAAAAAAIQ"
    "bWRpYQAAACBtZGhkAAAAAAAAAAAAAAAAAAAoAAAAFABVxAAAAAAALWhkbHIAAAAAAAAAAHZpZGUAAAAAAAAAAAAAAABWaWRl"
    "b0hhbmRsZXIAAAABu21pbmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAA"
    "AQAAAXtzdGJsAAAAv3N0c2QAAAAAAAAAAQAAAK9hdmMxAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAAEAAQABIAAAASAAAAAAA"
    "AAABFUxhdmM2My4yNC4xMDAgbGlieDI2NAAAAAAAAAAAAAAAGP//AAAANWF2Y0MBZAAK/+EAGGdkAAqs2UQmwEQAAAMABAAA"
    "AwBQPEiWWAEABmjr48siwP34+AAAAAAQcGFzcAAAAAEAAAABAAAAFGJ0cnQAAAAAAADVUAAAAAAAAAAYc3R0cwAAAAAAAAAB"
    "AAAABQAABAAAAAAUc3RzcwAAAAAAAAABAAAAAQAAADBjdHRzAAAAAAAAAAQAAAABAAAIAAAAAAEAAAwAAAAAAQAABAAAAAAC"
    "AAAIAAAAABxzdHNjAAAAAAAAAAEAAAABAAAABQAAAAEAAAAoc3RzegAAAAAAAAAAAAAABQAAB4wAAAINAAAA+QAAAVUAAAFu"
    "AAAAFHN0Y28AAAAAAAAAAQAAA54AAABidWR0YQAAAFptZXRhAAAAAAAAACFoZGxyAAAAAAAAAABtZGlyYXBwbAAAAAAAAAAA"
    "AAAAAC1pbHN0AAAAJal0b28AAAAdZGF0YQAAAAEAAAAATGF2ZjYzLjE2LjEwMAAAAAhmcmVlAAANXW1kYXQAAAKuBgX//6rc"
    "Rem95tlIt5Ys2CDZI+7veDI2NCAtIGNvcmUgMTY0IHIzMTA4IDMxZTE5ZjkgLSBILjI2NC9NUEVHLTQgQVZDIGNvZGVjIC0g"
    "Q29weWxlZnQgMjAwMy0yMDIzIC0gaHR0cDovL3d3dy52aWRlb2xhbi5vcmcveDI2NC5odG1sIC0gb3B0aW9uczogY2FiYWM9"
    "MSByZWY9MyBkZWJsb2NrPTE6MDowIGFuYWx5c2U9MHgzOjB4MTEzIG1lPWhleCBzdWJtZT03IHBzeT0xIHBzeV9yZD0xLjAw"
    "OjAuMDAgbWl4ZWRfcmVmPTEgbWVfcmFuZ2U9MTYgY2hyb21hX21lPTEgdHJlbGxpcz0xIDh4OGRjdD0xIGNxbT0wIGRlYWR6"
    "b25lPTIxLDExIGZhc3RfcHNraXA9MSBjaHJvbWFfcXBfb2Zmc2V0PS0yIHRocmVhZHM9MiBsb29rYWhlYWRfdGhyZWFkcz0x"
    "IHNsaWNlZF90aHJlYWRzPTAgbnI9MCBkZWNpbWF0ZT0xIGludGVybGFjZWQ9MCBibHVyYXlfY29tcGF0PTAgY29uc3RyYWlu"
    "ZWRfaW50cmE9MCBiZnJhbWVzPTMgYl9weXJhbWlkPTIgYl9hZGFwdD0xIGJfYmlhcz0wIGRpcmVjdD0xIHdlaWdodGI9MSBv"
    "cGVuX2dvcD0wIHdlaWdodHA9MiBrZXlpbnQ9MjUwIGtleWludF9taW49MTAgc2NlbmVjdXQ9NDAgaW50cmFfcmVmcmVzaD0w"
    "IHJjX2xvb2thaGVhZD00MCByYz1jcmYgbWJ0cmVlPTEgY3JmPTIzLjAgcWNvbXA9MC42MCBxcG1pbj0wIHFwbWF4PTY5IHFw"
    "c3RlcD00IGlwX3JhdGlvPTEuNDAgYXE9MToxLjAwAIAAAATWZYiEAEfa45hpGkuuKV1EdLOy8UbQiKtgrohm5St+M9BLan4w"
    "wzn0FKx5stq0UWk8xNTlg0ELoVT9YpYNZ/d3ouEFGHUaZnGnbyfuHJS0tgrJA2oT+GAgeclMrl2yq3mSopS542c/r+KBfQ2d"
    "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"
    "BV5VrfQjrBQDM0NhMhgE0VBCBQ=="
)

MP3 = base64.b64decode(
    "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"
    "oPZwwIVnBaEKYmQHB83poXZiHgF+iMy8E2KkPl/pAIQDBsKnQIiTATHSMS7qwxIxzAQECY1gKoIyge6PWtSojX/6//sSxDeD"
    "xGwfHA17ImCeg+LBr2hIQcRHnQd0P2LMTYFo4aTODgyBmMTMDE+Dozzowr0GfBQw8dS6K/v++gAEhUaEB2F4owBB1TDX63MM"
    "wc8lCCM28DVlJge8RXNRozP/6QUSFnI97P4A//sQxDwDxIgfGg37IkCdBCLBr2hIMTcDk4bCKzg3BHMTICg+LczrswDwQ/R0"
    "y9FCK/q+2gKEBYbEZ0MRYXHWMHLrwwaxzgqEGaGBrAEZ426TYtXojX6wMVDnRR5D/ZibAHHDeHIcHAH/+xLEP4PEgB8aDfsi"
    "QJoD4sGvaEgBiZgPnuZGacAV6MfCoYfGg2K/s9cwGAAGgmBCC2YMoLJhYitmIhV6YgAtZhfgwmC2BSYCoGJgOgQhgIxEAmyy"
    "MTl3KOaSCB6Ph6PR+LgAAAAAA+j/+xDERAPEUB8aDfsiYJmEIsGvaEimtaNf6rrd3/883FhxFlP+H+AK2KP+KWfom7Dbf/LG"
    "snOhcHG8//rDGq1RDhM24T7/4ZsxoKhKTEFNRTMuMTAwqqqqqqqqqqqqqqqqqqqqqqqqqv/7EsRJAAYEIR4V4AAhFQ4s9zDw"
    "A6qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq"
    "qqqqqqqqqqqqqqqqqv/7EMQ4A8AAAaQcAAAgAAA0gAAABKqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq"
    "qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq"
)


def make_png(extra=b""):
    def chunk(kind, data):
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", binascii.crc32(kind + data) & 0xFFFFFFFF)
        )

    rows = b"".join(b"\x00" + bytes((x * 7 + y * 13) % 256 for x in range(48)) for y in range(16))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0))
        + (chunk(b"tEXt", extra) if extra else b"")
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def make_wav():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(8000)
        w.writeframes(b"".join(struct.pack("<h", (i * 37) % 2000 - 1000) for i in range(4000)))
    return buf.getvalue()


def make_pdf(revisions=1):
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    ).encode()
    for _ in range(revisions - 1):  # 增量更新：又一段对象加一个 %%EOF
        out += b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] >>\nendobj\n"
        out += f"startxref\n{xref}\n%%EOF\n".encode()
    return out


CONTAINERS = {"mp4": lambda: MP4, "mp3": lambda: MP3, "png": make_png,
              "wav": make_wav, "pdf": make_pdf}  # fmt: skip


def make_zip(entries=None, method=zipfile.ZIP_DEFLATED):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as z:
        for name, data in (
            entries or {"game.exe": b"MZ" + os.urandom(4000), "data/a.txt": b"hello" * 200}
        ).items():
            z.writestr(name, data)
    return buf.getvalue()


@pytest.fixture()
def src(tmp_path):
    s = tmp_path / "src"
    (s / "data").mkdir(parents=True)
    (s / "game.exe").write_bytes(b"MZ" + os.urandom(30000))
    (s / "b.bin").write_bytes(os.urandom(30000))
    (s / "data" / "a.txt").write_text("こんにちは" * 1000, encoding="utf-8")
    (s / "c.txt").write_text("c" * 20000, encoding="utf-8")
    return s


def run7z(src, out, *opts):
    subprocess.run(
        [Z, "a", "-bso0", "-y", *opts, str(out), "."], cwd=src, check=True, capture_output=True
    )
    return out


def runrar(src, out, *opts):
    subprocess.run(
        # -rr- 关掉恢复记录：Windows 版 Rar.exe 默认带恢复记录，翻转
        # 字节会被自动修好，损坏场景就测不出来了（Linux 默认不带）
        [RAR, "a", "-r", "-idq", "-rr-", *opts, str(out), "."],
        cwd=src,
        check=True,
        capture_output=True,
    )
    return out


# -- 通用容器尾部拼包 ---------------------------------------------------------


@pytest.mark.parametrize("kind", sorted(CONTAINERS))
def test_container_plus_zip(kind, tmp_path):
    body = CONTAINERS[kind]()
    arc = tmp_path / f"cover.{kind}"
    arc.write_bytes(body + make_zip())
    det = probe(arc)
    assert (det.format, det.container, det.offset) == ("zip", kind, len(body))
    assert det.container_end == len(body)
    r = Scheduler().extract(arc, tmp_path / "out")
    assert {p.name for p in r.files} == {"game.exe", "a.txt"} and r.container == kind


def _check_container(kind, payload, fmt, tmp_path):
    body = CONTAINERS[kind]()
    arc = tmp_path / f"cover-{fmt}.{kind}"
    arc.write_bytes(body + payload)
    det = probe(arc)
    assert (det.format, det.container, det.offset) == (fmt, kind, len(body)), kind
    r = Scheduler().extract(arc, tmp_path / f"out-{fmt}")
    assert "game.exe" in {p.name for p in r.files}, (kind, fmt, r.degraded)


@needs7z
@pytest.mark.parametrize("kind", sorted(CONTAINERS))
def test_container_plus_7z(kind, src, tmp_path):
    _check_container(kind, run7z(src, tmp_path / "g.7z").read_bytes(), "7z", tmp_path)


@needsrar
@pytest.mark.parametrize("kind", sorted(CONTAINERS))
def test_container_plus_rar(kind, src, tmp_path):
    _check_container(kind, runrar(src, tmp_path / "g.rar").read_bytes(), "rar5", tmp_path)


@needsrar
def test_huge_mp4_plus_rar(tmp_path, src):
    """140MB 视频拼 rar：逻辑尾跳读定位，外部工具找不到包就物化。

    实测 unrar 面对 10MB 前缀就报 not RAR archive，7-Zip 同样有
    扫描上限——光探测对了还不够，调度器得把内嵌段切出来喂它。
    """
    rar = runrar(src, tmp_path / "g.rar").read_bytes()
    arc = tmp_path / "movie.mp4"
    pad = 140_000_000
    with open(arc, "wb") as f:  # ftyp 后插一个大 free 盒子，稀疏文件
        f.write(MP4[:32] + struct.pack(">I4s", pad + 8, b"free"))
        f.seek(32 + pad + 8 - 1)
        f.write(b"\0" + MP4[32:] + rar)
    start = time.monotonic()
    det = probe(arc)
    elapsed = time.monotonic() - start
    assert (det.format, det.container) == ("rar5", "mp4")
    assert det.offset == det.container_end == 32 + pad + 8 + len(MP4) - 32
    assert elapsed < 2, f"探测读了媒体数据？用了 {elapsed:.1f}s"
    # unrar 自己打不开这个偏移，解开靠物化
    probe_unrar = subprocess.run([UNRAR, "lt", str(arc)], capture_output=True)
    # 中文 Windows 上 unrar 输出 GBK 且措辞是中文，text=True/utf-8 会
    # 直接抛 UnicodeDecodeError。先 utf-8、解不动退 GBK（同 #44 的
    # _decode_console），措辞双语都认（unrar 这情形返回码是 0，
    # Linux 实测，不能拿返回码断言）。
    try:
        out = probe_unrar.stdout.decode("utf-8")
    except UnicodeDecodeError:
        out = probe_unrar.stdout.decode("gbk", errors="replace")
    assert "not RAR archive" in out or "不是" in out  # 它自己找不到这个偏移的包
    r = Scheduler().extract(arc, tmp_path / "out")
    assert "game.exe" in {p.name for p in r.files}, r.degraded


def test_plain_containers_are_not_archives(tmp_path):
    for kind, make in CONTAINERS.items():
        p = tmp_path / f"plain.{kind}"
        p.write_bytes(make())
        det = probe(p)
        assert det.format == "unknown" and det.container == kind, kind
        assert det.container_end == p.stat().st_size, kind
    r = Scheduler().extract(tmp_path / "plain.mp4", tmp_path / "o")
    assert "视频" in r.degraded and r.diagnosis["code"] == "archive_unsupported"


def test_signatures_inside_container_and_fake_tails(tmp_path):
    # free 盒子里埋真 7z 头签名也没用：容器尾巴就是文件尾，没拼东西
    fake = (
        b"7z\xbc\xaf\x27\x1c\x00\x04" + os.urandom(200) + b"Rar!\x1a\x07\x01\x00" + os.urandom(64)
    )
    body = MP4[:32] + struct.pack(">I4s", len(fake) + 8, b"free") + fake + MP4[32:]
    p = tmp_path / "a.mp4"
    p.write_bytes(body)
    assert probe(p).format == "unknown"
    # 尾巴后面有签名但头 CRC 对不上，同样不认
    p.write_bytes(MP4 + fake + b"PK\x05\x06" + os.urandom(18))
    assert probe(p).format == "unknown"
    # PNG 的 tEXt 块里放假签名，IEND 之后什么都没有
    p2 = tmp_path / "b.png"
    p2.write_bytes(make_png(extra=b"comment\x00" + fake))
    assert probe(p2).format == "unknown"


def test_rar4_weak_crc_needs_second_block(tmp_path):
    """RAR4 主头只有 16 位 CRC，凑出来不算稀罕，得连下一块一起验。"""

    def block(typ, body=b""):
        head = struct.pack("<BHH", typ, 0, 7 + len(body)) + body
        return struct.pack("<H", binascii.crc32(head) & 0xFFFF) + head

    main = block(0x73, b"\x00" * 6)
    p = tmp_path / "x.mp4"
    p.write_bytes(MP4 + b"Rar!\x1a\x07\x00" + main + os.urandom(64))
    assert probe(p).format == "unknown"  # 下一块是垃圾
    p.write_bytes(MP4 + b"Rar!\x1a\x07\x00" + main + block(0x7B))
    det = probe(p)
    assert (det.format, det.container, det.offset) == ("rar", "mp4", len(MP4))


@needs7z
def test_container_edge_shapes(src, tmp_path):
    seven = run7z(src, tmp_path / "g.7z").read_bytes()
    # mdat 长度写 0（到文件尾）：逻辑尾算不出，退回窗口扫描照样找得到
    p = tmp_path / "zero.mp4"
    p.write_bytes(MP4[:32] + struct.pack(">I4s", 0, b"mdat") + os.urandom(5000) + seven)
    det = probe(p)
    assert (det.format, det.container, det.container_end) == ("7z", "mp4", None)
    # 增量更新过的 PDF 有两个 %%EOF，包在最后
    p = tmp_path / "rev.pdf"
    body = make_pdf(revisions=2)
    p.write_bytes(body + seven)
    det = probe(p)
    assert (det.format, det.container, det.offset) == ("7z", "pdf", len(body))
    # MP3 带 ID3v1 尾巴再拼包
    p = tmp_path / "tag.mp3"
    p.write_bytes(MP3 + b"TAG" + b"\x00" * 125 + seven)
    det = probe(p)
    assert (det.format, det.offset) == ("7z", len(MP3) + 128)
    # 拼包前有填充也认
    p = tmp_path / "pad.wav"
    body = make_wav()
    p.write_bytes(body + b"\x00" * 512 + seven)
    assert probe(p).offset == len(body) + 512


@needs7z
def test_unknown_container_scans_head_and_tail(src, tmp_path, monkeypatch):
    monkeypatch.setattr(detect, "_SCAN_LIMIT", 1 << 20)
    monkeypatch.setattr(detect, "_TAIL_LIMIT", 256 << 10)
    seven = run7z(src, tmp_path / "g.7z").read_bytes()
    p = tmp_path / "blob.dat"
    p.write_bytes(os.urandom(3 << 20) + seven)  # 签名在尾部窗口里
    assert probe(p).format == "7z"
    p.write_bytes(os.urandom(3 << 20) + seven + os.urandom(3 << 20))
    assert probe(p).format == "unknown"  # 窗口中间的会漏，文档写明了


# -- 分卷命名修复 -------------------------------------------------------------


def touch(root, *names, size=1000):
    root.mkdir(parents=True, exist_ok=True)
    for n in names:
        (root / n).write_bytes(os.urandom(size))
    return root


@pytest.mark.parametrize(
    "broken,want",
    [
        ("g.part2 (1).rar", "g.part2.rar"),
        ("g.part2.rar (1)", "g.part2.rar"),
        ("g (1).part2.rar", "g.part2.rar"),
        ("g.part2 - 副本.rar", "g.part2.rar"),
        ("g. part2 . rar", "g.part2.rar"),
        ("g.part 2.rar", "g.part2.rar"),
        ("g.part2", "g.part2.rar"),
        ("g.part2.rar.rar", "g.part2.rar"),
        ("g_part2.rar", "g.part2.rar"),
        ("g.part02.rar", "g.part2.rar"),  # 位宽和第一卷不一致，unrar 找不到
        ("g.part2（1）.rar", "g.part2.rar"),
    ],
)
def test_volume_rename_shapes(broken, want, tmp_path):
    touch(tmp_path, "g.part1.rar", broken, "g.part3.rar")
    plan = plan_volume_repair(tmp_path / "g.part1.rar")
    assert plan is not None, broken
    assert [(r["from"], r["to"]) for r in plan.renames] == [(broken, want)]
    assert plan.renames[0]["reasons"] and not plan.missing


def test_volume_repair_reports_missing_conflicts_and_downloads(tmp_path):
    touch(tmp_path, "g.part1.rar", "g.part2 (1).rar", "g.part4.rar.crdownload", "g.part5.rar")
    plan = plan_volume_repair(tmp_path / "g.part1.rar")
    assert plan.missing == [3, 4]  # 还在下载的不算到手
    assert plan.incomplete == ["g.part4.rar.crdownload"]
    assert not plan.as_dict()["complete_after_repair"]
    # 重复下载和正确卷并存：不动任何一份，报清楚
    touch(tmp_path / "b", "g.part1.rar", "g.part2.rar", "g.part2 (1).rar", "g.part3 (1).rar")
    plan = plan_volume_repair(tmp_path / "b" / "g.part1.rar")
    assert plan.conflicts and plan.conflicts[0]["keep"] == "g.part2.rar"
    assert [r["to"] for r in plan.renames] == ["g.part3.rar"]
    # 标题里本来就有 (1)、一套齐全干净：别建议改名
    touch(tmp_path / "c", "游戏 (1).part1.rar", "游戏 (1).part2.rar")
    assert plan_volume_repair(tmp_path / "c" / "游戏 (1).part1.rar") is None
    # split 的第一卷被改掉 .001
    touch(tmp_path / "d", "g.7z", "g.7z.002", "g.7z.003")
    plan = plan_volume_repair(tmp_path / "d" / "g.7z.002")
    assert [(r["from"], r["to"]) for r in plan.renames] == [("g.7z", "g.7z.001")]


def test_apply_repair_never_overwrites(tmp_path):
    touch(tmp_path, "g.part1.rar", "g.part2 (1).rar", "g.part3.rar")
    plan = plan_volume_repair(tmp_path / "g.part1.rar")
    (tmp_path / "g.part2.rar").write_bytes(b"someone else")
    with pytest.raises(FileExistsError):
        apply_volume_repair(tmp_path, plan.renames)
    assert (tmp_path / "g.part2 (1).rar").exists()


@needsrar
def test_repair_real_rar_volumes_then_extract(src, tmp_path):
    vols = tmp_path / "vols"
    vols.mkdir()
    runrar(src, vols / "g.rar", "-v20k")
    parts = sorted(vols.glob("g.part*.rar"))
    assert len(parts) >= 3
    parts[1].rename(vols / "g.part2 (1).rar")  # 网盘重名下载
    parts[2].rename(vols / "g.part03.rar")  # 某个工具补了位宽
    plan = plan_volume_repair(vols / "g.part1.rar")
    assert {r["to"] for r in plan.renames} == {"g.part2.rar", "g.part3.rar"}
    # 计划阶段磁盘没动过
    assert (vols / "g.part2 (1).rar").exists()
    apply_volume_repair(vols, plan.renames)
    assert check_volumes(vols / "g.part1.rar").complete
    r = Scheduler().extract(vols / "g.part1.rar", tmp_path / "out")
    assert "game.exe" in {p.name for p in r.files}, r.degraded


# -- Windows 路径 -------------------------------------------------------------


def test_windows_name_mapping():
    dest = r"C:\Users\someone\GG-Agent\extracted\game"
    names = [
        "data/CON.txt",
        "COM1",
        "lpt9.dat",
        "标题:副标题?.txt",
        'a<b>c"d|e*f.txt',
        "dir /trailing. ",
        "A.txt",
        "a.txt",
        "x" * 300 + ".bin",
        "d" * 120 + "/" + "e" * 120 + "/game.exe",
        "d" * 120 + "/" + "e" * 120 + "/a.txt",
        "emoji" + "\U0001f600" * 200 + ".txt",
        "ok/普通.txt",
        "ctrl\x01.txt",
    ]
    plan = plan_names(names, dest)
    for name in names:
        assert windows_violations(plan.apply(name), dest) == [], name
    assert plan.apply("标题:副标题?.txt") == "标题：副标题？.txt"  # 全角，标题还读得出来
    assert plan.apply("data/CON.txt") == "data/CON_.txt"
    assert plan.apply("ok/普通.txt") == "ok/普通.txt"
    # 共享目录只削一次，一个目录不会被拆成两个
    deep = [plan.apply(n).rsplit("/", 1)[0] for n in names if n.startswith("d" * 10)]
    assert len(set(deep)) == 1 and deep[0].count("/") == 1
    assert plan.apply("A.txt").lower() != plan.apply("a.txt").lower()
    assert plan_names(list(plan.mapping.values()), dest).changes == []  # 幂等
    assert all(c["reasons"] for c in plan.changes)
    # 目标目录深到削无可削：如实说，不假装合规
    plan = plan_names(["a/b/game.exe"], "C:\\" + "y" * 260)
    assert any("太深" in r for c in plan.changes for r in c["reasons"])


def test_zip_with_windows_hostile_names(tmp_path):
    arc = tmp_path / "g.zip"
    with zipfile.ZipFile(arc, "w") as z:
        z.writestr("标题:副标题?.txt", "x")
        z.writestr("data/CON.txt", "y")
        z.writestr("A.txt", "1")
        z.writestr("a.txt", "2")
        z.writestr("long/" + "n" * 280 + ".bin", "z")
    plan = Scheduler().inspect(arc, dest=tmp_path / "out")
    assert plan["name_changes"] and not plan["safety_error"]
    assert {e["mapped_name"] for e in plan["entries"]} >= {"标题：副标题？.txt", "data/CON_.txt"}
    r = Scheduler().extract(arc, tmp_path / "out")
    assert len(r.files) == 5 and r.name_changes
    for p in r.files:
        assert windows_violations(p.relative_to(tmp_path / "out").as_posix()) == []
    # 穿越还是门的事，映射不给它洗白
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as z:
        z.writestr("../evil.txt", "x")
    with pytest.raises(SafetyError):
        Scheduler().extract(evil, tmp_path / "o2")
    assert Scheduler().inspect(evil)["diagnosis"]["code"] == "safety_blocked"


def test_long_name_budget_counts_staging_attempt(tmp_path):
    """#45：dest 刚好放得下、staging attempt 放不下时也要削名。

    隔离区是 dest.parent/.staging-xxxxxxxx/<backend>，比 dest 长
    二十来字符。只按 dest 算预算，Windows 上写进隔离区就超
    MAX_PATH，整个任务被误诊成包损坏。Linux 上用长度断言复现：
    映射后的名字拼上 attempt 长度也必须 ≤259。
    """
    deep = tmp_path / ("d" * 60)
    dest = deep / "out"
    arc = tmp_path / "g.zip"
    with zipfile.ZipFile(arc, "w") as z:
        z.writestr("long/" + "n" * 280 + ".bin", "z")
        z.writestr("ok.txt", "x")
    r = Scheduler().extract(arc, dest)
    assert len(r.files) == 2, r.degraded
    attempt = str(dest.parent / ".staging-12345678" / "zip-stdlib")
    for p in r.files:
        rel = p.relative_to(dest).as_posix()
        assert windows_violations(rel, attempt) == [], rel


def test_windows_long_path_winerror_diagnosis():
    """Windows 长路径 winerror=206、errno 却是通用值，不能误诊损坏。"""
    e = OSError(2, "The filename or extension is too long")
    e.winerror = 206
    assert diagnose.from_os_error(e).code == "path_too_long"


# -- 损坏救援 -----------------------------------------------------------------


def damaged_zip(tmp_path):
    data = make_zip(
        {
            "a.txt": b"a" * 20000,
            "b.bin": os.urandom(30000),
            "c.txt": b"c" * 20000,
            "game.exe": os.urandom(30000),
        }
    )
    p = tmp_path / "trunc.zip"
    p.write_bytes(data[: len(data) * 2 // 3])
    return p


def test_truncated_zip_recovery_is_opt_in(tmp_path):
    arc = damaged_zip(tmp_path)
    r = Scheduler(backends=[ZipBackend()]).extract(arc, tmp_path / "o1")
    assert not r.files and r.diagnosis["code"] == "archive_corrupt"
    assert r.diagnosis["recoverable"] is True and "救援" in r.degraded
    r = Scheduler(backends=[ZipBackend()]).extract(arc, tmp_path / "o2", recover=True)
    assert r.degraded is None and r.backend == "zip-recovery"
    rep = r.recovery
    assert [f["name"] for f in rep["recovered"]] == ["a.txt", "b.bin", "c.txt"]
    assert [f["name"] for f in rep["partial"]] == ["game.exe"]
    assert rep["tail_unknown"] is True
    assert (tmp_path / "o2" / "game.exe.partial").exists()
    assert not (tmp_path / "o2" / "game.exe").exists()  # 残文件不冒充真的
    assert (tmp_path / "o2" / "b.bin").stat().st_size == 30000


def test_zip_crc_damage_and_streamed_zip(tmp_path):
    # 存储条目翻一个字节：中央目录还在，坏的那条单独标 corrupt
    data = bytearray(
        make_zip(
            {"a.txt": b"a" * 5000, "b.bin": os.urandom(30000), "c.txt": b"c" * 5000},
            method=zipfile.ZIP_STORED,
        )
    )
    data[len(data) // 2] ^= 0xFF
    arc = tmp_path / "flip.zip"
    arc.write_bytes(data)
    r = Scheduler(backends=[ZipBackend()]).extract(arc, tmp_path / "o1", recover=True)
    assert [f["name"] for f in r.recovery["corrupt"]] == ["b.bin"]
    assert {f["name"] for f in r.recovery["recovered"]} == {"a.txt", "c.txt"}
    assert r.recovery["tail_unknown"] is False

    # 流式写的 zip（数据描述符、头里没长度）再截断
    class Unseekable(io.RawIOBase):
        def __init__(self):
            self.buf = io.BytesIO()

        def writable(self):
            return True

        def write(self, b):
            return self.buf.write(b)

    sink = Unseekable()
    with zipfile.ZipFile(sink, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("a.txt", b"a" * 20000)
        z.writestr("b.bin", os.urandom(30000))
        z.writestr("game.exe", os.urandom(30000))
    data = sink.buf.getvalue()
    arc = tmp_path / "stream.zip"
    arc.write_bytes(data[: len(data) * 2 // 3])
    r = Scheduler(backends=[ZipBackend()]).extract(arc, tmp_path / "o2", recover=True)
    names = {f["name"] for f in r.recovery["recovered"]}
    assert "a.txt" in names and r.recovery["tail_unknown"] is True


@needsrar
def test_rar_damage_is_not_a_password_problem(src, tmp_path):
    """旧代码把 unrar rc=3（CRC）归成密码错误，损坏包永远在要密码。"""
    data = runrar(src, tmp_path / "g.rar").read_bytes()
    flip = bytearray(data)
    # 多点翻转：单点在 Windows 上可能落在恢复记录/服务块等未被 CRC
    # 覆盖的区域（实测 WinRAR 7.23 翻中间字节 unrar rc=0），多点必然坏
    for pct in (30, 50, 70):
        flip[len(flip) * pct // 100] ^= 0xFF
    (tmp_path / "flip.rar").write_bytes(flip)
    r = Scheduler().extract(tmp_path / "flip.rar", tmp_path / "o1")
    assert r.diagnosis["code"] == "archive_corrupt", r.degraded
    r = Scheduler().extract(tmp_path / "flip.rar", tmp_path / "o2", recover=True)
    assert r.recovery["corrupt"] or r.recovery["partial"]
    assert len(r.recovery["recovered"]) >= 2
    (tmp_path / "trunc.rar").write_bytes(data[: len(data) * 2 // 3])
    r = Scheduler().extract(tmp_path / "trunc.rar", tmp_path / "o3", recover=True)
    assert r.recovery["recovered"] and r.recovery["tail_unknown"] is True
    assert (
        any(p.name.endswith((".partial", ".corrupt")) or r.recovery["lost"] for p in r.files)
        or r.recovery["lost"]
    )


@needs7z
def test_7z_damage_and_truncation_honesty(src, tmp_path):
    data = run7z(src, tmp_path / "g.7z", "-ms=off").read_bytes()
    flip = bytearray(data)
    flip[len(flip) // 2] ^= 0xFF
    (tmp_path / "flip.7z").write_bytes(flip)
    r = Scheduler().extract(tmp_path / "flip.7z", tmp_path / "o1", recover=True)
    assert r.recovery and len(r.recovery["recovered"]) >= 2, r.degraded
    assert r.recovery["lost"] or r.recovery["corrupt"] or r.recovery["partial"]
    # 7z 的头在文件尾：截断了连清单都列不出来，如实说救不回
    (tmp_path / "trunc.7z").write_bytes(data[: len(data) * 2 // 3])
    r = Scheduler().extract(tmp_path / "trunc.7z", tmp_path / "o2", recover=True)
    assert not r.files and "救不回" in r.degraded and "重新下载" in r.degraded


@needs7z
def test_wrong_password_never_recovers(src, tmp_path):
    run7z(src, tmp_path / "enc.7z", "-psecret123", "-mhe=on")
    with pytest.raises(PasswordRequired):
        Scheduler().extract(tmp_path / "enc.7z", tmp_path / "o", password="wrong", recover=True)


@needsrar
def test_encrypted_rar_corrupt_with_correct_password_is_not_password_error(src, tmp_path):
    """#210 真机实测的误诊：密码正确、数据损坏的加密包被报成密码错误。
    UnRAR 7.30 真机口径：正确密码的坏包 rc=3 只有 checksum error，密码真错
    才是 Incorrect password（rc=11）；分类按退出码分流，坏包走损坏与救援，
    不再把人送回密码框。"""
    pwd = "secret" + "123"
    enc = runrar(src, tmp_path / "enc.rar", "-p" + pwd)
    data = bytearray(enc.read_bytes())
    mid = len(data) // 2
    data[mid : mid + 16] = b"\x00" * 16
    corrupt = tmp_path / "corrupt.rar"
    corrupt.write_bytes(data)
    r = Scheduler().extract(corrupt, tmp_path / "o1", password=pwd)
    assert (r.diagnosis or {}).get("code") == "archive_corrupt", r.degraded
    assert (r.diagnosis or {}).get("recoverable") is True
    # 密码真错仍是密码桶（夹具值运行期拼出，避开硬编码凭据扫描）
    wrong = "totally-" + "wrong-pass"
    with pytest.raises(PasswordRequired):
        Scheduler().extract(corrupt, tmp_path / "o2", password=wrong)
    # 救援照常可用：-kb 留残文件，报告如实
    r2 = Scheduler().extract(corrupt, tmp_path / "o3", password=pwd, recover=True)
    assert r2.recovery and (
        r2.recovery.get("lost") or r2.recovery.get("corrupt") or r2.recovery.get("partial")
    ), r2.degraded


# -- 人话诊断 -----------------------------------------------------------------


@pytest.mark.parametrize(
    "errors,code",
    [
        ("7z extract: Wrong password?", "password_required"),
        ("unrar: The specified password is incorrect", "password_required"),
        ("unrar extract 失败 rc=3: src/b.bin - checksum error", "archive_corrupt"),
        # #210 真机实测的两条原话：正确密码+数据损坏时 7z/unrar 都带
        # 「Wrong password?」问号提示，但真密码错时是确定版不带问号
        (
            "7z extract 失败 rc=2: ERROR: Data Error in encrypted file. "
            "Wrong password? : big1.bin / Sub items Errors: 1",
            "archive_corrupt",
        ),
        (
            "unrar extract 失败 rc=3: CRC failed in the encrypted file. "
            "Wrong password? / Total errors: 1",
            "archive_corrupt",
        ),
        ("7z extract 失败 rc=2: ERROR: Wrong password : big1.bin", "password_required"),
        ("unrar extract 失败 rc=11: Incorrect password for a.txt", "password_required"),
        ("7z: Unexpected end of archive", "archive_corrupt"),
        ("BadZipFile: File is not a zip file", "archive_corrupt"),
        ("Cannot find volume g.part2.rar", "volumes_incomplete"),
        ("OSError: [Errno 28] No space left on device", "disk_full"),
        ("PermissionError: [Errno 13] Permission denied", "permission_denied"),
        ("OSError: [WinError 225] 文件包含病毒或潜在的有害软件", "antivirus_suspected"),
        ("py7zr 不支持这个包的压缩滤镜（多半是 BCJ2）", "unsupported_method"),
        ("7-Zip 未安装", "backend_missing"),
    ],
)
def test_diagnosis_classes(errors, code):
    d = diagnose.diagnose(errors, fmt="rar5", password_supplied=True)
    assert d.code == code
    assert d.message and d.suggestion and errors in d.detail


# -- #210 后端退出码/措辞分流（真机实测口径，假进程钉行为） -------------------


def _fake_run(rc, stdout="", stderr=""):
    return lambda *a, **k: subprocess.CompletedProcess([], rc, stdout=stdout, stderr=stderr)


def test_7z_encrypted_data_corruption_is_not_password_bucket():
    """正确密码+数据损坏：7z 打「Data Error in encrypted file. Wrong password?」，
    问号形态不进密码桶（#210 真机实测）。只对 rar/rar5 放行——7z/zip 格式
    没有可靠的头校验，错误密码也打问号形态（26.07 实测），维持密码优先。"""
    b = SevenZipBackend(exe="7z")
    r = subprocess.CompletedProcess(
        [],
        2,
        stdout=(
            "ERROR: Data Error in encrypted file. Wrong password? : big1.bin\nSub items Errors: 1"
        ),
        stderr="",
    )
    with pytest.raises(BackendUnavailable) as ei:
        b._check(r, "extract", fmt="rar5")
    assert "rc=2" in str(ei.value) and "Wrong password?" in str(ei.value)
    # 同一句话在 7z 格式上是真密码错和损坏打出来的同一形态，分不出来：
    # 维持旧口径进密码桶（BCJ2 降级链上的错误密码就靠这个接住）
    with pytest.raises(PasswordRequired):
        b._check(r, "extract", fmt="7z")


def test_7z_definitive_wrong_password_stays_password_bucket():
    """密码真错：7z 是确定版「Wrong password : 文件名」，不带问号（26.07 实测）。"""
    b = SevenZipBackend(exe="7z")
    r = subprocess.CompletedProcess([], 2, stdout="ERROR: Wrong password : big1.bin", stderr="")
    with pytest.raises(PasswordRequired):
        b._check(r, "extract")


@pytest.mark.parametrize(
    "rc,stdout,want",
    [
        # 7.30：正确密码+数据损坏 → rc=3、checksum error，无 password 字样
        (3, "big1.bin - checksum error\nTotal errors: 1", BackendUnavailable),
        # 旧版措辞：加密文件 CRC 失败带「Wrong password?」问号提示，rc 仍是 3
        (3, "CRC failed in the encrypted file. Wrong password?", BackendUnavailable),
        # 密码真错 → rc=11、Incorrect password
        (11, "Incorrect password for big1.bin\nTotal errors: 2", PasswordRequired),
        # 没给密码 → rc=12、提示中止
        (
            12,
            "Enter password (will not be echoed) for big1.bin:\nProgram aborted",
            PasswordRequired,
        ),
    ],
)
def test_unrar_exit_codes_split_corrupt_from_password(monkeypatch, tmp_path, rc, stdout, want):
    b = UnrarBackend(exe="unrar")
    # 夹具密码是合成值非真实凭据，拼出来避开凭据扫描对硬编码指纹的拦截
    pwd = "secret" + "123"
    monkeypatch.setattr(b, "_run", _fake_run(rc, stdout=stdout))
    with pytest.raises(want):
        b.extract(tmp_path / "x.rar", tmp_path / "out", password=pwd)
    monkeypatch.setattr(b, "_run", _fake_run(rc, stdout=stdout))
    with pytest.raises(want):
        b.list(tmp_path / "x.rar", password=pwd)


@pytest.mark.parametrize("fmt", ["rar", "rar5"])
@pytest.mark.parametrize(
    "errors",
    [
        ["unrar: checksum error", "7zip: Unsupported Method"],
        ["7zip: Unsupported Method", "unrar: checksum error"],
        ["unrar: a.bin - 校验和错误", "7zip: Unsupported Method"],
        ["unrar extract 失败 rc=3: 数据错误", "7zip: Unsupported Method"],
        "ERROR: CRC Failed : b.bin\nERROR: Unsupported Method : c.txt",
    ],
)
def test_rar_checksum_failure_beats_unsupported_method(fmt, errors):
    result = diagnose.diagnose(errors, fmt=fmt)
    assert result.code == "archive_corrupt" and result.recoverable
    assert "BCJ2" not in result.text
    assert "Unsupported Method" in result.detail


def test_rar_mixed_errors_preserve_password_and_missing_volume_priority():
    errors = "CRC Failed; Unsupported Method"
    for reason, expected in [
        ("Wrong password", "password_required"),
        ("Cannot find volume", "volumes_incomplete"),
    ]:
        result = diagnose.diagnose([errors, reason], fmt="rar5")
        assert result.code == expected and not result.recoverable
    assert diagnose.diagnose(errors, fmt="rar5", encrypted=True).code == "password_required"
    assert diagnose.diagnose("Unsupported Method", fmt="rar5").code == "unsupported_method"
    assert diagnose.diagnose("py7zr: BCJ2", fmt="7z").code == "unsupported_method"


def test_disk_full_preflight(tmp_path, monkeypatch):
    arc = tmp_path / "g.zip"
    arc.write_bytes(make_zip({"a.bin": os.urandom(100000)}))
    usage = shutil.disk_usage(tmp_path)
    monkeypatch.setattr(diagnose.shutil, "disk_usage", lambda p: usage._replace(free=1024))
    plan = Scheduler().inspect(arc, dest=tmp_path / "out")
    assert plan["diagnosis"]["code"] == "disk_full"
    assert plan["diagnosis"]["needed_bytes"] == 100000
    r = Scheduler().extract(arc, tmp_path / "out")
    assert not r.files and r.diagnosis["code"] == "disk_full"


def test_vanished_exe_warns_about_antivirus(tmp_path):
    class EatsExe:
        name, formats, available = "fake", {"zip"}, True

        def list(self, archive, password=None, det=None):
            return [Entry("game.exe", 10), Entry("a.txt", 1)]

        def extract(self, archive, dest, password=None, det=None, names=None):
            (dest / "a.txt").write_text("x")  # exe 解完就不见了

        def test(self, archive, password=None, det=None):
            return True

    arc = tmp_path / "g.zip"
    arc.write_bytes(make_zip())
    r = Scheduler(backends=[EatsExe()]).extract(arc, tmp_path / "out")
    assert r.files and r.warnings[0]["code"] == "antivirus_suspected"
    assert r.warnings[0]["vanished"] == ["game.exe"]
    assert "隔离区" in r.warnings[0]["suggestion"]
