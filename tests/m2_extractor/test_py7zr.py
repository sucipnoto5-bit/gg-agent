"""py7zr 进程内后端：真 7-Zip 造的包，逐个验评估里写的那几条。

包都由官方 7-Zip 造（不是 py7zr 自己造自己解，那只能证明它自洽）。
没装 7-Zip 时退到 py7zr 造包的那几条，CI 上不至于全 skip。
"""

import os
import shutil
import subprocess

import pytest

py7zr = pytest.importorskip("py7zr")

from gg_agent.core.safety import SafetyError  # noqa: E402
from gg_agent.m2_extractor.scheduler import (  # noqa: E402
    PasswordRequired,
    Py7zrBackend,
    Scheduler,
    SevenZipBackend,
)

Z = shutil.which("7z") or shutil.which("7zz") or shutil.which("7z.exe")
needs7z = pytest.mark.skipif(not Z, reason="没装 7-Zip，造不出真包")
PWD = "secret123"


@pytest.fixture()
def src(tmp_path):
    s = tmp_path / "src"
    (s / "data").mkdir(parents=True)
    (s / "game.exe").write_bytes(b"MZ" + os.urandom(80000))
    (s / "data" / "script.txt").write_text("こんにちは" * 800, encoding="utf-8")
    (s / "日本語フォルダ").mkdir()
    (s / "日本語フォルダ" / "テスト_①②.txt").write_text("jp", encoding="utf-8")
    return s


def make(src, out, *opts):
    subprocess.run([Z, "a", "-bso0", "-y", *opts, str(out), "."], cwd=src, check=True,
                   capture_output=True)  # fmt: skip
    return out


@needs7z
@pytest.mark.parametrize(
    "name,opts,pwd",
    [
        ("plain.7z", [], None),
        ("enc.7z", [f"-p{PWD}"], PWD),
        ("mhe.7z", [f"-p{PWD}", "-mhe=on"], PWD),  # 文件名也加密
        ("nonsolid.7z", ["-ms=off", f"-p{PWD}"], PWD),
        ("ppmd.7z", ["-m0=PPMd"], None),
        ("copy.7z", ["-mx=0"], None),
    ],
)
def test_py7zr_opens_real_7zip_archives(src, tmp_path, name, opts, pwd):
    arc = make(src, tmp_path / name, *opts)
    r = Scheduler(backends=[Py7zrBackend()]).extract(arc, tmp_path / "out", password=pwd)
    assert r.backend == "py7zr"
    assert (tmp_path / "out" / "game.exe").stat().st_size == 80002
    # 7z 格式的文件名本来就是 UTF-16，不存在 CP932 问题，日文名原样回来
    assert (tmp_path / "out" / "日本語フォルダ" / "テスト_①②.txt").exists()


@needs7z
def test_encrypted_split_and_wrong_password(src, tmp_path):
    make(src, tmp_path / "s.7z", "-v16k", f"-p{PWD}", "-mhe=on")
    vols = sorted(tmp_path.glob("s.7z.*"))
    assert len(vols) > 1
    s = Scheduler(backends=[Py7zrBackend()])
    assert s.extract(vols[1], tmp_path / "out", password=PWD).files
    plan = s.inspect(vols[0])
    assert plan["needs_password"] and not plan["entries"]
    with pytest.raises(PasswordRequired):
        s.extract(vols[0], tmp_path / "o2", password="nope")
    with pytest.raises(PasswordRequired):
        s.extract(vols[0], tmp_path / "o3")


@needs7z
def test_bcj2_falls_back_to_7zip(src, tmp_path):
    """py7zr 不支持 BCJ2，这是它最大的缺口，降级必须真的接住。"""
    arc = make(src, tmp_path / "bcj2.7z", "-m0=BCJ2", "-m1=LZMA2", f"-p{PWD}")
    only = Scheduler(backends=[Py7zrBackend()]).extract(arc, tmp_path / "o1", password=PWD)
    assert "BCJ2" in only.degraded
    r = Scheduler().extract(arc, tmp_path / "o2", password=PWD)
    assert r.backend == "7zip" and (tmp_path / "o2" / "game.exe").stat().st_size == 80002
    # 密码错的时候 BCJ2 也先报不支持，落到 7-Zip 之后要说清是密码问题
    with pytest.raises(PasswordRequired):
        Scheduler().extract(arc, tmp_path / "o3", password="nope")


@needs7z
def test_py7zr_is_preferred_so_password_stays_off_the_command_line(src, tmp_path, monkeypatch):
    arc = make(src, tmp_path / "enc.7z", f"-p{PWD}", "-mhe=on")
    calls = []
    real = SevenZipBackend._run

    def spy(self, args, **kw):
        calls.append(args)
        return real(self, args, **kw)

    monkeypatch.setattr(SevenZipBackend, "_run", spy)
    r = Scheduler().extract(arc, tmp_path / "out", password=PWD)
    assert r.backend == "py7zr"
    assert calls == []  # 7-Zip 一次都没被叫起来，密码自然没上命令行


@needs7z
def test_symlink_entry_still_blocked_by_our_gate(tmp_path):
    d = tmp_path / "s"
    d.mkdir()
    (d / "a.txt").write_text("hi")
    try:
        (d / "evil_link").symlink_to("/etc/hosts")
    except OSError:
        pytest.skip("本机不能建 symlink")
    arc = tmp_path / "link.7z"
    subprocess.run([Z, "a", "-bso0", "-y", "-snl", str(arc), "."], cwd=d, check=True,
                   capture_output=True)  # fmt: skip
    plan = Scheduler(backends=[Py7zrBackend()]).inspect(arc)
    assert any(e["is_link"] for e in plan["entries"]) and plan["safety_error"]
    with pytest.raises(SafetyError):
        Scheduler(backends=[Py7zrBackend()]).extract(arc, tmp_path / "out")


def test_budget_gate_applies(src, tmp_path):
    arc = tmp_path / "big.7z"
    with py7zr.SevenZipFile(arc, "w") as z:
        z.writestr(b"\x00" * (20 << 20), "big.bin")
    with pytest.raises(SafetyError):
        Scheduler(backends=[Py7zrBackend()]).extract(arc, tmp_path / "out", budget=1 << 20)


def test_py7zr_made_encrypted_archive_round_trip(tmp_path):
    """没 7-Zip 的机器上至少验后端接线：加密、清单、错密码。"""
    arc = tmp_path / "x.7z"
    with py7zr.SevenZipFile(arc, "w", password=PWD) as z:
        z.set_encrypted_header(True)
        z.writestr(b"hello", "data/readme.txt")
    s = Scheduler(backends=[Py7zrBackend()])
    assert s.inspect(arc)["needs_password"]
    assert s.test_password(arc, PWD) and not s.test_password(arc, "nope")
    assert s.extract(arc, tmp_path / "out", password=PWD).files[0].read_bytes() == b"hello"
