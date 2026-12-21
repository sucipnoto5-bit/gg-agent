"""包的各种长相：图种、自解压、安装包、裸分卷、重叠 APK、密码抽取。

能用标准库造的都在这儿造，CI 上真跑；要真 7-Zip/unrar/rar 的用 skip
守着，没装工具不假绿。2026-12-21 在 Linux 上另外拿官方样例验过一轮
（7-Zip 自己的安装包和 7z.sfx、NSIS 3.11、Inno 6.0.5/6.7.0），
记录在 docs/archive-formats.md，那些二进制不进仓库。
"""

import base64
import binascii
import io
import os
import shutil
import struct
import subprocess
import zipfile

import pytest

from gg_agent.core.safety import SafetyError
from gg_agent.m2_extractor.detect import probe
from gg_agent.m2_extractor.nested import check_volumes, extract_nested
from gg_agent.m2_extractor.password_harvest import harvest_passwords, passwords_from_text
from gg_agent.m2_extractor.scheduler import PasswordRequired, Scheduler, ZipBackend

Z = shutil.which("7z") or shutil.which("7zz") or shutil.which("7z.exe")
UNRAR = shutil.which("unrar")
RAR = shutil.which("rar")
needs7z = pytest.mark.skipif(not Z, reason="没装 7-Zip，跳过而不是假绿")
needsrar = pytest.mark.skipif(not (RAR and UNRAR), reason="没装 rar/unrar")
PWD = "secret123"

# 一张真 JPEG（24x16 噪点，PIL 生成）。图种测试要的是真图片头加真熵数据，
# 拿 b"\xff\xd8\xff" + 零填充糊弄，误报那半边就没意义了。
JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAQDAwMDAgQDAwMEBAQFBgoGBgUFBgwICQcKDgwPDg4MDQ0PERYTDxAV"
    "EQ0NExoTFRcYGRkZDxIbHRsYHRYYGRj/2wBDAQQEBAYFBgsGBgsYEA0QGBgYGBgYGBgYGBgYGBgYGBgYGBgYGBgY"
    "GBgYGBgYGBgYGBgYGBgYGBgYGBgYGBgYGBj/wAARCAAQABgDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAA"
    "AAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAk"
    "M2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKT"
    "lJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QA"
    "HwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdh"
    "cRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hp"
    "anN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk"
    "5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDMiVB4USDSJ7K5sknlPkalK13H5QZmn2JJt/eHgIFYktHtRS8Z"
    "kO3c69qOtrr1vqjvodzE0s99ZLqEUjXUEZjKbfNYESSARxo5Eikhgw2soSRYLbw1rhm1fQ/L1JtSGn6XNLbW7SXl"
    "o5XDx+VCsW8P5cajAyGbftCl43eJbpf7b0zWdPsbYadO5YyTxxuL+3mO+Jo/3qBZP3021miI5Uk4ylczqRq1P3Hv"
    "812nq7NpaaO3vLlSSSd5e6ou9uepVdeanGlaDvL3mrxdnZ8zvK75ZSlu029FblLV/pcuv3tvp+lWstqk1g1tA7JJ"
    "AkdyJnmXy22Iowtusiq4zFISuQymiub8T+Ho9YvdGfULCPTtYtQ0P9oz7LpGj327SPIGLs+wXBJdNoaQt2O0FfRZ"
    "Rh/9n/2OolG70cfa9rPm5ktVr1vu3dnTRyXM50oywNGTTu2otTtd3V+aTautd3fV+S//2Q=="
)


def make_zip(entries=None, comment=b""):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in (entries or {"game.exe": b"MZ" + os.urandom(4000)}).items():
            z.writestr(name, data)
        z.comment = comment
    return buf.getvalue()


def pe_stub(payload=b""):
    """结构上成立的 PE：DOS 头指到 PE 签名，后面跟节数据大小的填充。"""
    head = bytearray(0x80)
    head[:2] = b"MZ"
    struct.pack_into("<I", head, 0x3C, 0x80)
    coff = b"PE\x00\x00" + struct.pack("<HHIIIHH", 0x8664, 1, 0, 0, 0, 240, 0x22)
    return bytes(head) + coff + os.urandom(6000) + payload


@pytest.fixture()
def src(tmp_path):
    s = tmp_path / "src"
    (s / "data").mkdir(parents=True)
    (s / "game.exe").write_bytes(pe_stub())
    (s / "data" / "script.txt").write_text("こんにちは" * 500, encoding="utf-8")
    (s / "日本語ファイル.txt").write_text("jp", encoding="utf-8")
    return s


def run7z(src, out, *opts):
    subprocess.run([Z, "a", "-bso0", "-y", *opts, str(out), "."], cwd=src, check=True,
                   capture_output=True)  # fmt: skip
    return out


# -- 图种 -------------------------------------------------------------------


def test_jpeg_plus_zip(tmp_path):
    arc = tmp_path / "cover.jpg"
    arc.write_bytes(JPEG + make_zip())
    det = probe(arc)
    assert (det.format, det.container, det.offset) == ("zip", "jpeg", len(JPEG))
    r = Scheduler().extract(arc, tmp_path / "out")
    assert r.backend == "zip-stdlib" and [p.name for p in r.files] == ["game.exe"]
    plan = Scheduler().inspect(arc)
    assert plan["container"] == "jpeg" and plan["total_bytes"] > 4000


@needs7z
def test_image_plus_7z_and_sfx(src, tmp_path):
    seven = run7z(src, tmp_path / "g.7z").read_bytes()
    pic = tmp_path / "pic.jpg"
    pic.write_bytes(JPEG + seven)
    assert (probe(pic).format, probe(pic).container) == ("7z", "jpeg")
    assert {p.name for p in Scheduler().extract(pic, tmp_path / "o1").files} >= {"game.exe"}
    sfx = tmp_path / "setup.exe"
    sfx.write_bytes(pe_stub() + seven)
    assert (probe(sfx).format, probe(sfx).container) == ("7z", "sfx")
    assert Scheduler().extract(sfx, tmp_path / "o2").files


@needsrar
def test_jpeg_plus_rar(src, tmp_path):
    rar = tmp_path / "g.rar"
    subprocess.run([RAR, "a", "-r", "-idq", str(rar), "."], cwd=src, check=True)
    pic = tmp_path / "pic.jpg"
    pic.write_bytes(JPEG + rar.read_bytes())
    assert (probe(pic).format, probe(pic).container) == ("rar5", "jpeg")
    r = Scheduler().extract(pic, tmp_path / "out")
    assert r.backend == "unrar" and any(p.name == "game.exe" for p in r.files)


def test_no_false_positives(tmp_path):
    """图片本体、随机数据、埋了假签名的文件，都不该被认成包。"""
    plain = tmp_path / "a.jpg"
    plain.write_bytes(JPEG)
    assert probe(plain).format == "unknown" and probe(plain).container == "jpeg"
    r = Scheduler().extract(plain, tmp_path / "o")
    assert "图片" in r.degraded

    decoy = tmp_path / "b.jpg"
    decoy.write_bytes(
        JPEG
        + b"7z\xbc\xaf\x27\x1c\x00\x04"
        + os.urandom(64)  # 头 CRC 对不上
        + b"Rar!\x1a\x07\x01\x00"
        + os.urandom(64)
        + b"PK\x03\x04"
        + os.urandom(200)
        + b"PK\x05\x06"
        + os.urandom(18)  # 尾巴里的假 EOCD
    )
    assert probe(decoy).format == "unknown"

    for i in range(4):
        rnd = tmp_path / f"r{i}.bin"
        rnd.write_bytes(os.urandom(300000))
        assert probe(rnd).format == "unknown"


# -- PE：普通 exe / Inno / NSIS ----------------------------------------------


def test_plain_exe_is_not_an_archive(tmp_path):
    """以前 MZ 一律算 sfx，7-Zip 会把 .text/.rdata 当条目解出来。"""
    exe = tmp_path / "game.exe"
    exe.write_bytes(pe_stub())
    assert probe(exe).format == "pe"
    r = Scheduler().extract(exe, tmp_path / "out")
    assert not r.files and "普通可执行文件" in r.degraded
    assert Scheduler().inspect(exe)["degraded"]


def test_inno_and_nsis_markers(tmp_path):
    inno = tmp_path / "setup_inno.exe"
    inno.write_bytes(pe_stub(b"Inno Setup Setup Data (6.7.0)\x00" + os.urandom(4000)))
    det = probe(inno)
    assert det.format == "inno" and "6.7.0" in det.detail
    assert "innoextract" in Scheduler().extract(inno, tmp_path / "o1").degraded

    nsis = tmp_path / "setup_nsis.exe"
    nsis.write_bytes(pe_stub(b"\xef\xbe\xad\xdeNullsoftInst" + os.urandom(4000)))
    assert probe(nsis).format == "nsis"  # 真包解压靠 7-Zip，见 docs 里的实测


def test_bin_image_recognised(tmp_path):
    data = bytearray(200000)
    data[37649:37654] = b"CD001"  # MODE1/2352 扇区 16 的数据区
    img = tmp_path / "game.bin"
    img.write_bytes(bytes(data))
    assert probe(img).format == "bin"
    assert "ISO" in Scheduler().extract(img, tmp_path / "o").degraded


@needs7z
def test_real_iso(tmp_path):
    pycdlib = pytest.importorskip("pycdlib")
    iso = pycdlib.PyCdlib()
    iso.new(interchange_level=3, joliet=3, rock_ridge="1.12", vol_ident="GALGAME")
    iso.add_directory("/DATA", joliet_path="/data", rr_name="data")
    exe = pe_stub()
    iso.add_fp(io.BytesIO(exe), len(exe), "/GAME.EXE;1", joliet_path="/game.exe",
               rr_name="game.exe")  # fmt: skip
    text = ("こんにちは" * 100).encode()
    iso.add_fp(io.BytesIO(text), len(text), "/DATA/SCRIPT.TXT;1",
               joliet_path="/data/日本語スクリプト.txt", rr_name="script.txt")  # fmt: skip
    path = tmp_path / "game.iso"
    iso.write(str(path))
    iso.close()
    assert probe(path).format == "iso"
    r = Scheduler().extract(path, tmp_path / "out")
    # Joliet 名要保住，不能退回 8.3 的 GAME.EXE / SCRIPT.TXT
    assert {p.name for p in r.files} == {"game.exe", "日本語スクリプト.txt"}


# -- 分卷 -------------------------------------------------------------------


def split_bytes(data, tmp_path, stem, size=8192):
    paths = []
    for i in range(0, len(data), size):
        p = tmp_path / f"{stem}.{i // size + 1:03d}"
        p.write_bytes(data[i : i + size])
        paths.append(p)
    return paths


def test_bare_001_zip_without_external_tools(tmp_path):
    data = make_zip({"game.exe": os.urandom(60000), "a.txt": b"hi"})
    vols = split_bytes(data, tmp_path, "game")
    assert len(vols) > 2
    report = check_volumes(vols[0])
    assert report.kind == "split" and report.complete
    # 点中间那一卷也要能解：归一到第一卷，各卷拼成流喂标准库
    r = Scheduler(backends=[ZipBackend()]).extract(vols[2], tmp_path / "out")
    assert {p.name for p in r.files} == {"game.exe", "a.txt"}


def test_missing_and_truncated_volumes(tmp_path):
    data = make_zip({"game.exe": os.urandom(60000)})
    vols = split_bytes(data, tmp_path, "game")
    vols[1].rename(tmp_path / "hidden")
    report = check_volumes(vols[0])
    assert report.missing == [2]
    r = Scheduler().extract(vols[0], tmp_path / "out")
    assert not r.files and "缺第 [2] 卷" in r.degraded
    assert Scheduler().inspect(vols[0])["degraded"]

    (tmp_path / "hidden").rename(vols[1])
    vols[-1].rename(tmp_path / "tail")  # 编号没缺，但每卷一样大
    report = check_volumes(vols[0])
    assert report.complete and report.suspect_truncated
    r = Scheduler(backends=[ZipBackend()]).extract(vols[0], tmp_path / "out2")
    assert "最后一卷多半还没下完" in r.degraded


def test_volume_naming_families(tmp_path):
    for name in ("old.rar", "old.r00", "old.r01"):
        (tmp_path / name).write_bytes(b"x" * 100)
    report = check_volumes(tmp_path / "old.r00")
    assert (report.kind, report.present) == ("old-rar", [1, 2, 3])
    assert report.first.name == "old.rar"

    for name in ("z.z01", "z.z02"):
        (tmp_path / name).write_bytes(b"x" * 100)
    assert check_volumes(tmp_path / "z.z01").missing == [3]  # 没 .zip 尾卷
    (tmp_path / "z.zip").write_bytes(b"y" * 40)
    report = check_volumes(tmp_path / "z.z01")
    assert report.complete and report.paths[-1].name == "z.zip"

    (tmp_path / "single.rar").write_bytes(b"x")
    (tmp_path / "single.zip").write_bytes(b"x")
    assert check_volumes(tmp_path / "single.rar") is None
    assert check_volumes(tmp_path / "single.zip") is None


@needs7z
def test_split_7z_listing_has_no_ghost_entries(src, tmp_path):
    run7z(src, tmp_path / "split.7z", "-v16k")
    vols = sorted(tmp_path.glob("split.7z.*"))
    plan = Scheduler().inspect(vols[0])
    names = {e["name"] for e in plan["entries"]}
    assert "split.7z" not in names  # 以前包自己也算一条，预算重复计
    assert plan["total_bytes"] == sum(e["size"] for e in plan["entries"] if not e["is_dir"])


@needsrar
def test_old_rar_naming_extracts(src, tmp_path):
    out = tmp_path / "vols"
    out.mkdir()
    subprocess.run([RAR, "a", "-r", "-idq", "-v4k", str(out / "old.rar"), "."], cwd=src,
                   check=True)  # fmt: skip
    parts = sorted(out.glob("old.part*.rar"))
    assert len(parts) > 1
    parts[0].rename(out / "old.rar")
    for i, p in enumerate(parts[1:]):
        p.rename(out / f"old.r{i:02d}")
    r = Scheduler().extract(out / "old.r00", tmp_path / "out")
    assert any(p.name == "game.exe" for p in r.files)


# -- issue #27：重叠条目 ------------------------------------------------------


def overlapped_zip() -> bytes:
    """B 的本地记录原样埋在 A 的数据里，两边 CRC 都对，只有区间重叠。

    这就是 #27 那个 APK 的几何关系：标准库 list 一切正常，解到 A 时
    算出"数据盖住了下一个条目"，报 Overlapped entries (possible zip bomb)。
    """

    def local(name, data):
        n = name.encode()
        head = struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, 0, 0, 0, 0,
                           binascii.crc32(data) & 0xFFFFFFFF, len(data), len(data),
                           len(n), 0)  # fmt: skip
        return head + n + data

    def central(name, data, off):
        n = name.encode()
        head = struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 20, 20, 0, 0, 0, 0,
                           binascii.crc32(data) & 0xFFFFFFFF, len(data), len(data),
                           len(n), 0, 0, 0, 0, 0, off)  # fmt: skip
        return head + n

    b_data = b'<manifest package="game"/>'
    b_rec = local("AndroidManifest.xml", b_data)
    a_data = b"\x7fELF" + b"x" * 2000 + b_rec + b"y" * 2000
    a_rec = local("lib/arm64-v8a/libapkvsource.so", a_data)
    b_off = len(a_rec) - len(a_data) + 2004
    cd = central("lib/arm64-v8a/libapkvsource.so", a_data, 0) + central(
        "AndroidManifest.xml", b_data, b_off
    )
    return a_rec + cd + struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, 2, 2, len(cd), len(a_rec), 0)


def test_overlapped_entries_reproduce_27(tmp_path):
    arc = tmp_path / "game.apk"
    arc.write_bytes(overlapped_zip())
    with zipfile.ZipFile(arc) as z:
        assert len(z.namelist()) == 2  # list 没事，这正是它绕过旧降级的原因
        with pytest.raises(zipfile.BadZipFile, match="Overlapped"):
            z.extractall(tmp_path / "stdlib")
    # 没 7-Zip 时降级说明，不崩
    r = Scheduler(backends=[ZipBackend()]).extract(arc, tmp_path / "o1")
    assert "7-Zip" in r.degraded
    assert "Overlapped" in r.diagnosis["detail"]  # 原文进 detail，不塞给用户看的那句


@needs7z
def test_overlapped_apk_falls_back_to_7zip(tmp_path):
    for name in ("game.apk", "game.zip"):  # 后缀只影响顺序，zip 也要能降级
        arc = tmp_path / name
        arc.write_bytes(overlapped_zip())
        r = Scheduler().extract(arc, tmp_path / f"out-{name}")
        assert r.backend == "7zip"
        assert {p.name for p in r.files} == {"libapkvsource.so", "AndroidManifest.xml"}
    # 安全门没因为换后端松掉：预算仍然按清单总大小算
    with pytest.raises(SafetyError):
        Scheduler().extract(tmp_path / "game.apk", tmp_path / "o3", budget=1000)


# -- 密码抽取 -----------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("链接：https://pan.quark.cn/s/abc 提取码：ab12 解压密码：vikacg.com", ["vikacg.com"]),
        ("【解压密码：ｓｅｃｒｅｔ１２３】请勿分享", ["secret123"]),
        ("密码是 www.example-site.net ，解压后运行 game.exe", ["www.example-site.net"]),
        ("解压密码 https://www.foo.com/ 。", ["www.foo.com", "https://www.foo.com/"]),
        ("パスワード：nihon123", ["nihon123"]),
        ("解壓密碼：「twpass88」", ["twpass88"]),
        ("【解压密码bare123】", ["bare123"]),
        ("压缩包密码=Test@2026#", ["Test@2026#"]),
        ("解压密码：我的密码是中文", ["我的密码是中文"]),
        ("没有密码，直接解压。密码错误请重新下载。密码：无", []),
        ("密码库里也没有，提取码/密码：ab12", []),
        ("今天天气不错", []),
    ],
)
def test_password_text_patterns(text, expected):
    assert [c.value for c in passwords_from_text(text, "share-text")] == expected


def test_harvest_sources_and_order(tmp_path):
    arc = tmp_path / "game.zip"
    arc.write_bytes(
        make_zip(
            {"game.exe": b"MZ", "说明.txt": "解压密码：inner111".encode()},
            comment="解压密码：comment222".encode(),
        )
    )
    (tmp_path / "game.txt").write_text("解压密码：sidecar333", encoding="utf-8")
    (tmp_path / "无关.txt").write_text("解压密码：shouldnotappear", encoding="utf-8")
    got = harvest_passwords(arc, share_text="解压密码：share000")
    assert [(c.value, c.source) for c in got] == [
        ("share000", "share-text"),
        ("comment222", "zip-comment"),
        ("inner111", "inner:说明.txt"),
        ("sidecar333", "sidecar:game.txt"),
    ]
    assert "share000" not in repr(got[0])  # 红线7：repr 进日志也不能漏


def test_harvest_gbk_sidecar(tmp_path):
    arc = tmp_path / "game.zip"
    arc.write_bytes(make_zip())
    (tmp_path / "说明.txt").write_bytes("解压密码：gbkpass1\n".encode("gbk"))
    assert [c.value for c in harvest_passwords(arc)] == ["gbkpass1"]


@needs7z
def test_harvested_password_opens_real_archive(src, tmp_path):
    arc = run7z(src, tmp_path / "enc.7z", f"-p{PWD}", "-mhe=on")
    (tmp_path / "说明.txt").write_text(f"下载说明\n解压密码：{PWD}\n", encoding="utf-8")
    s = Scheduler()
    cands = harvest_passwords(arc, scheduler=s)
    assert cands[0].value == PWD and cands[0].source.startswith("sidecar:")
    assert s.test_password(arc, cands[0].value)
    assert not s.test_password(arc, "wrong")
    assert Scheduler().extract(arc, tmp_path / "out", password=cands[0].value).files


@needsrar
def test_rar_comment_password(src, tmp_path):
    comment = tmp_path / "cmt.txt"
    comment.write_text(f"password: {PWD}\n", encoding="utf-8")
    arc = tmp_path / "enc.rar"
    subprocess.run([RAR, "a", "-r", "-idq", f"-z{comment}", f"-p{PWD}", str(arc), "."],
                   cwd=src, check=True)  # fmt: skip
    got = harvest_passwords(arc, scheduler=Scheduler())
    assert (got[0].value, got[0].source) == (PWD, "rar-comment")


@needs7z
def test_inner_readme_in_7z(src, tmp_path):
    (src / "readme.txt").write_text("内层包解压密码：innerpw9", encoding="utf-8")
    arc = run7z(src, tmp_path / "outer.7z")
    got = harvest_passwords(arc, scheduler=Scheduler())
    assert [(c.value, c.source) for c in got] == [("innerpw9", "inner:readme.txt")]


# -- 嵌套 ---------------------------------------------------------------------


def test_nested_image_and_volumes(tmp_path):
    inner = JPEG + make_zip({"game.exe": pe_stub(), "a.txt": b"hi"})
    (tmp_path / "dl").mkdir()
    vols = split_bytes(make_zip({"cover.jpg": inner}), tmp_path / "dl", "game", size=4096)
    r = extract_nested(vols[0], tmp_path / "out")
    names = {p.name for p in r.files}
    assert {"game.exe", "a.txt"} <= names
    assert not any(n.endswith((".001", ".002", ".jpg")) for n in names)


@needs7z
def test_encrypted_picture_archive(src, tmp_path):
    arc = tmp_path / "pic.jpg"
    arc.write_bytes(JPEG + run7z(src, tmp_path / "e.7z", f"-p{PWD}", "-mhe=on").read_bytes())
    plan = Scheduler().inspect(arc)
    assert plan["needs_password"] and plan["container"] == "jpeg"
    with pytest.raises(PasswordRequired):
        Scheduler().extract(arc, tmp_path / "o1", password="nope")
    assert Scheduler().extract(arc, tmp_path / "o2", password=PWD).files
