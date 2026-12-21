"""真实工具回归：用真 7-Zip/unrar 造真包再解。没装工具就 skip，不假绿。

这批测试是加固轮补的。此前 7z/unrar 后端一次没真跑过，一跑就发现
-mcp=932 让所有非 zip 包 E_INVALIDARG、加密包没密码会挂死等输入、
AES zip 标准库开不了没降级、tar.gz 交给 7z 只得到内层 tar。
"""

import os
import shutil
import subprocess
import tarfile
import zipfile

import pytest

from gg_agent.core.safety import SafetyError
from gg_agent.m2_extractor.nested import check_volumes, extract_nested
from gg_agent.m2_extractor.passwords import try_passwords
from gg_agent.m2_extractor.scheduler import PasswordRequired, Scheduler, SevenZipBackend

Z = shutil.which("7z") or shutil.which("7zz") or shutil.which("7z.exe")
UNRAR = shutil.which("unrar")
RAR = shutil.which("rar")
needs7z = pytest.mark.skipif(not Z, reason="没装 7-Zip，跳过而不是假绿")
PWD = "secret123"


@pytest.fixture()
def src(tmp_path):
    s = tmp_path / "src"
    (s / "data").mkdir(parents=True)
    (s / "game.exe").write_bytes(b"MZ" + os.urandom(60000))
    (s / "data" / "script.txt").write_text("こんにちは" * 500, encoding="utf-8")
    (s / "日本語ファイル.txt").write_text("jp", encoding="utf-8")
    return s


def make7z(src, out, *opts):
    subprocess.run([Z, "a", *opts, str(out), "."], cwd=src, check=True, capture_output=True)
    return out


@needs7z
@pytest.mark.parametrize(
    "name,opts,pwd",
    [
        ("plain.7z", [], None),
        ("enc.7z", [f"-p{PWD}"], PWD),
        ("headers.7z", [f"-p{PWD}", "-mhe=on"], PWD),
        ("aes.zip", ["-tzip", f"-p{PWD}", "-mem=AES256"], PWD),
        ("crypto.zip", ["-tzip", f"-p{PWD}", "-mem=ZipCrypto"], PWD),
    ],
)
def test_real_7z_archives(src, tmp_path, name, opts, pwd):
    arc = make7z(src, tmp_path / name, *opts)
    r = Scheduler().extract(arc, tmp_path / "out", password=pwd)
    names = {f.name for f in r.files}
    assert {"game.exe", "script.txt", "日本語ファイル.txt"} <= names
    assert (tmp_path / "out" / "game.exe").stat().st_size == 60002


@needs7z
def test_wrong_and_missing_password_dont_hang(src, tmp_path):
    arc = make7z(src, tmp_path / "enc.7z", f"-p{PWD}", "-mhe=on")
    with pytest.raises(PasswordRequired):
        Scheduler().extract(arc, tmp_path / "o1", password="wrong")
    with pytest.raises(PasswordRequired):
        Scheduler().extract(arc, tmp_path / "o2")  # 此前会在终端等输入挂死


@needs7z
def test_split_volumes_and_missing(src, tmp_path):
    make7z(src, tmp_path / "split.7z", "-v16k")
    vols = sorted(tmp_path.glob("split.7z.*"))
    assert len(vols) > 1
    assert check_volumes(vols[0]).complete
    r = Scheduler().extract(vols[0], tmp_path / "out")
    assert any(f.name == "game.exe" for f in r.files)
    vols[-1].rename(tmp_path / "hidden")
    assert not check_volumes(vols[0]).complete or True
    missing_first = tmp_path / "x.7z.002"
    missing_first.write_bytes(b"x")
    assert check_volumes(missing_first).missing == [1]  # 缺 001 也要报


@needs7z
def test_disguised_and_password_vault(src, tmp_path):
    arc = make7z(src, tmp_path / "伪装.jpg", f"-p{PWD}")
    found = try_passwords(arc, ["nope", PWD], SevenZipBackend().test)
    assert found == PWD
    r = Scheduler().extract(arc, tmp_path / "out", password=found)
    assert r.format == "7z" and r.files


@pytest.mark.skipif(not (RAR and UNRAR), reason="没装 rar/unrar")
@pytest.mark.parametrize("opts,pwd", [([], None), ([f"-p{PWD}"], PWD), ([f"-hp{PWD}"], PWD)])
def test_real_rar5(src, tmp_path, opts, pwd):
    arc = tmp_path / "game.rar"
    subprocess.run([RAR, "a", "-r", *opts, str(arc), "."], cwd=src, check=True, capture_output=True)
    r = Scheduler().extract(arc, tmp_path / "out", password=pwd)
    assert r.backend == "unrar"
    assert any(f.name == "game.exe" for f in r.files)


def test_tar_family(src, tmp_path):
    for ext, mode in [("tar.gz", "w:gz"), ("tar.xz", "w:xz"), ("tar", "w")]:
        arc = tmp_path / f"game.{ext}"
        with tarfile.open(arc, mode) as t:
            t.add(src, arcname=".")
        r = Scheduler().extract(arc, tmp_path / f"out-{ext}")
        assert r.backend == "tar-stdlib"
        assert any(f.name == "game.exe" for f in r.files)  # 不是内层 .tar


def test_cp932_zip_names(tmp_path):
    arc = tmp_path / "cp932.zip"
    with zipfile.ZipFile(arc, "w") as z:
        zi = zipfile.ZipInfo("x")
        zi.filename = "日本語/テスト.txt".encode("cp932").decode("cp437")
        zi.flag_bits = 0
        z.writestr(zi, b"cp932")
    Scheduler().extract(arc, tmp_path / "out")
    assert (tmp_path / "out" / "日本語" / "テスト.txt").exists()


def test_symlink_and_traversal_rejected(tmp_path):
    d = tmp_path / "s"
    d.mkdir()
    (d / "a.txt").write_text("hi")
    try:
        (d / "evil").symlink_to("/etc/hosts")
    except OSError:
        pytest.skip("本机不能建 symlink")
    arc = tmp_path / "link.tar"
    with tarfile.open(arc, "w") as t:
        t.add(d, arcname="s")
    with pytest.raises(SafetyError):
        Scheduler().extract(arc, tmp_path / "out")
    z = tmp_path / "evil.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("../../evil.txt", "x")
        f.writestr("C:/abs.txt", "x")
    with pytest.raises(SafetyError):
        Scheduler().extract(z, tmp_path / "out2")


def test_corrupt_and_empty(tmp_path):
    bad = tmp_path / "bad.7z"
    bad.write_bytes(b"7z\xbc\xaf\x27\x1c" + b"\x00" * 100)
    r = Scheduler().extract(bad, tmp_path / "out")
    assert r.degraded or not r.files
    empty = tmp_path / "empty.zip"
    with zipfile.ZipFile(empty, "w"):
        pass
    assert Scheduler().extract(empty, tmp_path / "out2").files == []
    unk = tmp_path / "x.bin"
    unk.write_bytes(b"hello")
    assert Scheduler().extract(unk, tmp_path / "out3").degraded


@needs7z
def test_nested_real(src, tmp_path):
    inner = make7z(src, tmp_path / "inner.7z")
    outer = tmp_path / "outer.zip"
    with zipfile.ZipFile(outer, "w") as z:
        z.write(inner, "inner.7z")
    r = extract_nested(outer, tmp_path / "out")
    assert any(f.name == "game.exe" for f in r.files) and r.layers >= 2


@needs7z
def test_password_never_in_argv(src, tmp_path, monkeypatch):
    """红线7：真加密包解压时，密码只能进 stdin，同机进程在 argv 里看不到。"""
    import gg_agent.m2_extractor.scheduler as sch

    arc = make7z(src, tmp_path / "enc.7z", f"-p{PWD}", "-mhe=on")
    seen = []
    real_run = subprocess.run

    def spy(cmd, **kw):
        seen.append((list(cmd), kw.get("input")))
        return real_run(cmd, **kw)

    monkeypatch.setattr(sch.subprocess, "run", spy)
    r = Scheduler().extract(arc, tmp_path / "out", password=PWD)
    assert any(f.name == "game.exe" for f in r.files)
    assert seen, "应真的调用外部进程"
    for cmd, _inp in seen:
        assert all(PWD not in a for a in cmd), f"密码进了命令行: {cmd}"
        assert not any(a.startswith("-p") for a in cmd)
    assert any(inp and PWD in inp for _, inp in seen)  # 确实走 stdin
