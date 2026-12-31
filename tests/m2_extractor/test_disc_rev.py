"""#39 判定层：多碟/BIN·CUE/MDF·MDS/.rev 版本门。

样本是真造的：pycdlib 生成 ISO9660/Joliet 镜像，再按 MODE1/2352
包扇区成 BIN/MDF，剥回来必须与原 ISO 逐字节一致，且 pycdlib 能
重新打开读出文件。unrar 版本门用假 unrar 脚本（banner + 调用日志），
断言硬门时子进程参数不含 .rev 路径、没跑 x/t。
"""

import io
import os
import stat
import struct

import pytest

from gg_agent.m2_extractor.detect import probe
from gg_agent.m2_extractor.disc import (
    ToolVersion,
    disc_siblings,
    find_rev_files,
    group_discs,
    judge_bin_cue,
    judge_mdf_mds,
    judge_rev,
    parse_disc_name,
    parse_unrar_banner,
    plan_disc_merge,
    strip_sectors,
)
from gg_agent.m2_extractor.nested import check_volumes
from gg_agent.m2_extractor.scheduler import Scheduler, UnrarBackend, rebuild_missing_from_rev


def make_iso(tmp_path):
    pycdlib = pytest.importorskip("pycdlib")
    iso = pycdlib.PyCdlib()
    iso.new(interchange_level=3, joliet=3, vol_ident="DISC1")
    text = ("スクリプト" * 200).encode()
    iso.add_fp(io.BytesIO(text), len(text), "/SCRIPT.TXT;1", joliet_path="/台本.txt")
    path = tmp_path / "game.iso"
    iso.write(str(path))
    iso.close()
    return path, text


def wrap_mode1_2352(iso_bytes: bytes) -> bytes:
    out = bytearray()
    for i in range(0, len(iso_bytes), 2048):
        sector = bytearray(2352)
        sector[16 : 16 + 2048] = iso_bytes[i : i + 2048].ljust(2048, b"\x00")
        out += sector
    return bytes(out)


# -- 多碟 -------------------------------------------------------------------


def test_parse_disc_names():
    assert parse_disc_name("Game Disc1.iso")[:2] == ("game", 1)
    assert parse_disc_name("Game_Disc_2.iso")[:2] == ("game", 2)
    assert parse_disc_name("[CD3] Game.iso")[:2] == ("game", 3)
    assert parse_disc_name("游戏 第2碟.iso")[:2] == ("游戏", 2)
    assert parse_disc_name("游戏 第二碟.iso")[:2] == ("游戏", 2)
    assert parse_disc_name("Game Disc 1 of 3.iso") == ("game", 1, 3)
    assert parse_disc_name("CD Projekt game.iso") is None
    assert parse_disc_name("game.iso") is None


def test_group_discs_missing_and_duplicates(tmp_path):
    names = ["Game Disc1.iso", "Game Disc3.iso", "Game Disc3.bin", "Other CD1.iso"]
    paths = []
    for n in names:
        p = tmp_path / n
        p.write_bytes(b"x")
        paths.append(p)
    sets = {s.base: s for s in group_discs(paths)}
    assert sets["game"].present == [1, 3]
    assert sets["game"].missing == [2]
    assert sets["game"].duplicates == [3]
    assert not sets["game"].complete
    sib = disc_siblings(tmp_path / "Game Disc1.iso")
    assert sib is not None and sib.missing == [2]


def test_plan_disc_merge_conflicts(tmp_path):
    for disc, files in ((1, ["game.exe", "data/a.dat"]), (2, ["game.exe", "data/b.dat"])):
        root = tmp_path / f"disc{disc}"
        for rel in files:
            f = root / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b"x")
    plan = plan_disc_merge([tmp_path / "disc1", tmp_path / "disc2"])
    assert plan["conflicts"] == {"game.exe": [1, 2]}
    assert not plan["safe_to_overlay"]


def test_inspect_reports_disc_set(tmp_path):
    (tmp_path / "Game Disc1.iso").write_bytes(b"\x00" * 40000)
    (tmp_path / "Game Disc3.iso").write_bytes(b"\x00" * 40000)
    plan = Scheduler(backends=[]).inspect(tmp_path / "Game Disc1.iso")
    assert plan["disc_set"]["missing"] == [2]


# -- BIN/CUE ----------------------------------------------------------------


def test_bin_cue_strip_roundtrip(tmp_path):
    iso_path, text = make_iso(tmp_path)
    bin_path = tmp_path / "game.bin"
    bin_path.write_bytes(wrap_mode1_2352(iso_path.read_bytes()))
    cue = tmp_path / "game.cue"
    cue.write_text('FILE "game.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n')
    assert probe(bin_path).format == "bin"
    j = judge_bin_cue(cue)
    assert j.extractable, j.problems
    out = strip_sectors(j, tmp_path / "back.iso")
    assert out.read_bytes() == iso_path.read_bytes()
    pycdlib = pytest.importorskip("pycdlib")
    iso = pycdlib.PyCdlib()
    iso.open(str(out))
    buf = io.BytesIO()
    iso.get_file_from_iso_fp(buf, joliet_path="/台本.txt")
    iso.close()
    assert buf.getvalue() == text


def test_bin_cue_problems_named(tmp_path):
    cue = tmp_path / "game.cue"
    cue.write_text('FILE "nope.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n')
    j = judge_bin_cue(cue)
    assert not j.extractable and "不在" in j.problems[0]

    (tmp_path / "game.bin").write_bytes(b"\x00" * 1000)  # 不是扇区整数倍
    cue.write_text('FILE "game.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n')
    j = judge_bin_cue(cue)
    assert not j.extractable and "整数倍" in j.problems[0]

    # 多音轨：判定可剥数据轨，音轨明说不提取
    iso_path, _ = make_iso(tmp_path)
    (tmp_path / "game.bin").write_bytes(wrap_mode1_2352(iso_path.read_bytes()))
    cue.write_text(
        'FILE "game.bin" BINARY\n'
        "  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n"
        "  TRACK 02 AUDIO\n    INDEX 01 10:00:00\n"
    )
    j = judge_bin_cue(cue)
    assert j.extractable and any("音轨" in w for w in j.warnings)


def test_scheduler_bin_degraded_carries_judgment(tmp_path):
    iso_path, _ = make_iso(tmp_path)
    bin_path = tmp_path / "game.bin"
    bin_path.write_bytes(wrap_mode1_2352(iso_path.read_bytes()))
    (tmp_path / "game.cue").write_text(
        'FILE "game.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n'
    )
    r = Scheduler(backends=[]).extract(bin_path, tmp_path / "out")
    assert "判定可剥扇区转 ISO" in r.degraded


# -- MDF/MDS ----------------------------------------------------------------


def make_mds(mdf_sectors: int, mode=0xAA, sector_field=2352, sub=0) -> bytes:
    raw = bytearray(0x58 + 0x18 + 4 * 0x50 + 8)
    raw[:16] = b"MEDIA DESCRIPTOR"
    raw[0x10:0x12] = bytes([1, 5])
    struct.pack_into("<H", raw, 0x14, 1)  # sessions
    struct.pack_into("<I", raw, 0x50, 0x58)  # session offset
    s = 0x58
    struct.pack_into("<i", raw, s, -150)
    raw[s + 0x0A] = 4  # data blocks (3 lead-in + 1 track)
    raw[s + 0x0B] = 3
    struct.pack_into("<HH", raw, s + 0x0C, 1, 1)
    struct.pack_into("<I", raw, s + 0x14, 0x70)  # tracks offset
    for i, point in enumerate((0xA0, 0xA1, 0xA2)):
        raw[0x70 + i * 0x50 + 4] = point
    t = 0x70 + 3 * 0x50
    raw[t] = mode
    raw[t + 1] = sub
    raw[t + 4] = 1  # track 1
    index_off = 0x70 + 4 * 0x50
    struct.pack_into("<I", raw, t + 0x0C, index_off)
    struct.pack_into("<H", raw, t + 0x10, sector_field)
    struct.pack_into("<Q", raw, t + 0x28, 0)  # start offset in MDF
    struct.pack_into("<II", raw, index_off, 0, mdf_sectors)
    return bytes(raw)


def test_mdf_mds_strip_roundtrip(tmp_path):
    iso_path, _ = make_iso(tmp_path)
    mdf_bytes = wrap_mode1_2352(iso_path.read_bytes())
    (tmp_path / "game.mdf").write_bytes(mdf_bytes)
    mds = tmp_path / "game.mds"
    mds.write_bytes(make_mds(len(mdf_bytes) // 2352))
    assert probe(mds).format == "mds"
    j = judge_mdf_mds(mds)
    assert j.extractable, j.problems
    assert j.sector_size == 2352 and j.data_offset == 16
    out = strip_sectors(j, tmp_path / "back.iso")
    assert out.read_bytes() == iso_path.read_bytes()


def test_mdf_mds_with_subchannel_and_missing_mdf(tmp_path):
    iso_path, _ = make_iso(tmp_path)
    raw = wrap_mode1_2352(iso_path.read_bytes())
    with_sub = bytearray()
    for i in range(0, len(raw), 2352):
        with_sub += raw[i : i + 2352] + b"\x00" * 96
    (tmp_path / "game.mdf").write_bytes(bytes(with_sub))
    mds = tmp_path / "game.mds"
    mds.write_bytes(make_mds(len(raw) // 2352, sector_field=2448, sub=8))
    j = judge_mdf_mds(mds)
    assert j.extractable and j.sector_size == 2448
    assert strip_sectors(j, tmp_path / "back.iso").read_bytes() == iso_path.read_bytes()

    (tmp_path / "game.mdf").rename(tmp_path / "game.mdf.bak")
    j = judge_mdf_mds(mds)
    assert not j.extractable and "MDF" in j.problems[0]


# -- BIN/MDF 自动转换（#210）-----------------------------------------------


class FakeIsoBackend:
    """假 ISO 后端：list 回一条目，extract 在 dest 写文件。

    签名与真后端协议一致（archive, password, det / names 关键字）。
    """

    name = "fake-iso"
    formats = {"iso"}
    available = True

    def __init__(self):
        self.extracted_from = None

    def list(self, archive, password=None, det=None):
        from gg_agent.m2_extractor.scheduler import Entry

        return [Entry("SCRIPT.TXT", 400, is_dir=False)]

    def extract(self, archive, dest, password=None, det=None, names=None, should_cancel=None):
        from pathlib import Path

        self.extracted_from = Path(archive)
        (dest / "SCRIPT.TXT").write_bytes(("スクリプト" * 200).encode())


def test_bin_cue_auto_convert_to_iso(tmp_path):
    """#210：判定可剥的 BIN/CUE 自动剥扇区转 ISO 交给可用后端提取。"""
    iso_path, _ = make_iso(tmp_path)
    bin_path = tmp_path / "game.bin"
    bin_path.write_bytes(wrap_mode1_2352(iso_path.read_bytes()))
    (tmp_path / "game.cue").write_text(
        'FILE "game.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n'
    )
    backend = FakeIsoBackend()
    r = Scheduler(backends=[backend]).extract(bin_path, tmp_path / "out")
    assert r.backend == "fake-iso", r.degraded
    assert (tmp_path / "out" / "SCRIPT.TXT").exists()
    assert any(w["code"] == "disc_converted" for w in r.warnings)
    # 喂给后端的是剥出来的 ISO（staging 在提取后会被清理，不直接断言文件存在）
    assert backend.extracted_from.name == "data.iso"


def test_mdf_mds_auto_convert_to_iso(tmp_path):
    """#210：MDF/MDS 同样走自动转换。"""
    iso_path, _ = make_iso(tmp_path)
    mdf_bytes = wrap_mode1_2352(iso_path.read_bytes())
    (tmp_path / "game.mdf").write_bytes(mdf_bytes)
    mds = tmp_path / "game.mds"
    mds.write_bytes(make_mds(len(mdf_bytes) // 2352))
    backend = FakeIsoBackend()
    r = Scheduler(backends=[backend]).extract(mds, tmp_path / "out")
    assert r.backend == "fake-iso", r.degraded
    assert (tmp_path / "out" / "SCRIPT.TXT").exists()
    assert backend.extracted_from.name == "data.iso"


def test_bin_no_iso_backend_degrades_with_guidance(tmp_path):
    """#210：判定可剥但没有可用 ISO 后端时降级话术指明缺什么。"""
    iso_path, _ = make_iso(tmp_path)
    bin_path = tmp_path / "game.bin"
    bin_path.write_bytes(wrap_mode1_2352(iso_path.read_bytes()))
    (tmp_path / "game.cue").write_text(
        'FILE "game.bin" BINARY\n  TRACK 01 MODE1/2352\n    INDEX 01 00:00:00\n'
    )
    r = Scheduler(backends=[]).extract(bin_path, tmp_path / "out")
    assert r.backend == "none"
    assert "判定可剥扇区转 ISO" in r.degraded
    assert "7-Zip" in r.degraded


# -- .rev 版本门 --------------------------------------------------------------


def test_parse_unrar_banner():
    assert parse_unrar_banner("UNRAR 7.30 freeware") == ToolVersion(7, 30)
    assert parse_unrar_banner("RAR 7.23   Copyright") == ToolVersion(7, 23)
    beta = parse_unrar_banner("UNRAR 7.30 beta 2 freeware")
    assert beta is not None and beta < (7, 30) and not beta < (7, 23)
    assert parse_unrar_banner("unrar-nonfree 1:7.2.7-1") is None  # Debian 包号不算
    assert parse_unrar_banner("") is None


def test_judge_rev_table():
    v730, v722 = ToolVersion(7, 30), ToolVersion(7, 22)
    assert judge_rev(missing=0, rev_count=2, version=v730).verdict == "no_missing"
    assert judge_rev(missing=1, rev_count=0, version=v730).verdict == "no_rev"
    blocked = judge_rev(missing=1, rev_count=2, version=v722)
    assert blocked.verdict == "rev_version_blocked" and not blocked.may_run_unrar
    assert not judge_rev(missing=1, rev_count=2, version=None).may_run_unrar
    assert judge_rev(missing=3, rev_count=2, version=v730).verdict == "rev_not_enough"
    enough = judge_rev(missing=2, rev_count=2, version=v730)
    assert enough.verdict == "rev_enough_needs_rar" and enough.may_run_unrar
    assert enough.soft_warn is None
    # 软门：7.23 过硬门但低于 7.30，warn 不拒绝
    soft = judge_rev(missing=1, rev_count=1, version=ToolVersion(7, 23))
    assert soft.may_run_unrar and soft.soft_warn and "7.30" in soft.soft_warn
    limit = judge_rev(missing=2000, rev_count=2000, total_volumes=5000, version=v730)
    assert limit.verdict == "rev_volume_limit"


def fake_unrar(tmp_path, banner: str):
    log = tmp_path / "unrar-calls.log"
    script = tmp_path / "unrar"
    script.write_text(f'#!/bin/sh\necho "$@" >> "{log}"\necho "{banner}"\nexit 0\n')
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script), log


def test_missing_volumes_rev_hard_gate_never_touches_rev(tmp_path):
    exe, log = fake_unrar(tmp_path, "UNRAR 7.22 freeware")
    (tmp_path / "game.part1.rar").write_bytes(b"Rar!\x1a\x07\x01\x00" + b"\x00" * 100)
    (tmp_path / "game.part3.rar").write_bytes(b"\x00" * 100)
    (tmp_path / "game.part1.rev").write_bytes(b"\x00" * 100)
    assert len(find_rev_files(tmp_path / "game.part1.rar")) == 1
    sched = Scheduler(backends=[UnrarBackend(exe=exe)])
    plan = sched.inspect(tmp_path / "game.part1.rar")
    rev = plan["diagnosis"]["rev"]
    assert rev["verdict"] == "rev_version_blocked" and rev["may_run_unrar"] is False
    assert "CVE-2026-14191" in plan["degraded"]
    calls = log.read_text() if log.exists() else ""
    assert ".rev" not in calls  # 只许问 banner，不许拿 .rev 去跑
    assert not any(c.split()[:1] in (["x"], ["t"], ["lt"]) for c in calls.splitlines() if c)
    assert os.path.basename(exe) == "unrar"


def _fake_rar(tmp_path, banner="RAR 7.30 freeware"):
    """rar 桩：问版本答 banner；见到 rc 就把缺的 part2 写进 cwd。"""
    log = tmp_path / "rar-calls.log"
    script = tmp_path / "bin" / "rar"
    script.parent.mkdir(exist_ok=True)
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$@" >> "{log}"\n'
        'if [ "$1" = "rc" ]; then\n'
        # 最后一个参数用 for 取，不用 bash 专属的 ${@: -1}：Ubuntu 的 /bin/sh 是 dash
        "  for last; do :; done\n"
        '  base="$(basename "$last" .part1.rar)"\n'
        '  printf REBUILT > "${base}.part2.rar"\n'
        "  echo Done\n"
        "  exit 0\n"
        "fi\n"
        f'echo "{banner}"\n'
        "exit 0\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script, log


def _rev_set(tmp_path):
    """part1 + part3 + 恢复卷（内容无所谓，完整性只看文件名）。"""
    d = tmp_path / "set"
    d.mkdir()
    (d / "game.part1.rar").write_bytes(b"\x00" * 100)
    (d / "game.part3.rar").write_bytes(b"\x00" * 100)
    (d / "game.part01.rev").write_bytes(b"\x00" * 100)
    return d


@pytest.mark.skipif(os.name == "nt", reason="sh 桩在 Windows 上执行不了")
def test_rebuild_runs_rc_in_staging_copy(tmp_path, monkeypatch):
    tool, log = _fake_rar(tmp_path)
    monkeypatch.setattr("gg_agent.m2_extractor.scheduler.find_rar_tool", lambda: str(tool))
    d = _rev_set(tmp_path)
    vol = check_volumes(d / "game.part1.rar")
    assert vol.missing == [2]
    wd = tmp_path / "wd"
    first = rebuild_missing_from_rev(d / "game.part1.rar", vol, wd)
    assert first == wd / "game.part1.rar"
    assert check_volumes(first).complete
    assert "rc" in log.read_text().split()
    # 源目录一个字节不碰：part2 只出现在副本里，恢复卷也拷进来了
    assert not (d / "game.part2.rar").exists()
    assert (wd / "game.part2.rar").read_bytes() == b"REBUILT"
    assert (wd / "game.part01.rev").exists()


@pytest.mark.skipif(os.name == "nt", reason="sh 桩在 Windows 上执行不了")
def test_rebuild_respects_rev_version_gate(tmp_path, monkeypatch):
    tool, log = _fake_rar(tmp_path, banner="RAR 7.22 freeware")
    monkeypatch.setattr("gg_agent.m2_extractor.scheduler.find_rar_tool", lambda: str(tool))
    d = _rev_set(tmp_path)
    vol = check_volumes(d / "game.part1.rar")
    assert rebuild_missing_from_rev(d / "game.part1.rar", vol, tmp_path / "wd") is None
    assert "rc" not in log.read_text().split()  # 只许问 banner
    assert not (tmp_path / "wd").exists()


def test_missing_volume_no_full_rar_reports_honestly(tmp_path, monkeypatch):
    monkeypatch.setattr("gg_agent.m2_extractor.scheduler.find_rar_tool", lambda: None)
    d = _rev_set(tmp_path)
    r = Scheduler(backends=[]).extract(d / "game.part1.rar", tmp_path / "out")
    assert "缺第" in r.degraded and not r.files
    assert not list(tmp_path.glob(".staging-*"))
