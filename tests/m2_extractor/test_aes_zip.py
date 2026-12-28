"""WinZip AES 加密的 zip：没有 7-Zip 时如实说缺后端（issue #220）。

标准库只会传统的 ZipCrypto，py7zr 只解 7z。AES 条目在清单里读得出、
一读内容标准库就抛「压缩方法不支持」。以前这个错被兜底成
extract_failed，建议「先重新下载」；密码写在分享文案里时，验证密码那步
还会把正确的密码判成「没有能开的」。现在清单条目就带着 AES 标记，计划
和解压两处都认得它。

两种样本：手工标记的 zip（把普通 zip 的压缩方法改成 99、加密位置上，
不依赖 7-Zip，哪台机器都能跑）；7-Zip 现造的真包（复用
test_real_tools 的 make7z，needs_7z 守卫）。
"""

import secrets
import struct
import zipfile
from pathlib import Path

import pytest

from gg_agent.agent.tools import Workspace
from gg_agent.core.safety import SafetyError
from gg_agent.m2_extractor.nested import extract_nested
from gg_agent.m2_extractor.scheduler import Scheduler, ZipBackend
from gg_agent.server import ApiError, SidecarApp
from tests.m2_extractor.test_real_tools import PWD, Z, make7z

needs_7z = pytest.mark.skipif(not Z, reason="没装 7-Zip，造不出真 AES 包，跳过而不是假绿")

AES_METHOD = 99  # WinZip AES 借压缩方法字段表示加密，固定是 99


def make_secret() -> str:
    """用例自己的口令每次现生成，不写死成字面量。"""
    return "pw-" + secrets.token_hex(6)


def make_aes_marked_zip(path: Path) -> Path:
    """外观和 WinZip AES 条目一致的 zip：清单可读，读内容抛 NotImplementedError。

    本地文件头的加密位在 +6、压缩方法在 +8；中央目录的分别在 +8、+10。
    """
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("game/data.txt", "payload")
    data = bytearray(path.read_bytes())
    eocd = data.rfind(b"PK\x05\x06")
    central = struct.unpack_from("<I", data, eocd + 16)[0]
    for flags_at, method_at in ((6, 8), (central + 8, central + 10)):
        flags = struct.unpack_from("<H", data, flags_at)[0] | 1
        struct.pack_into("<H", data, flags_at, flags)
        struct.pack_into("<H", data, method_at, AES_METHOD)
    path.write_bytes(bytes(data))
    return path


def make_plain_zip(path: Path) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("game/data.txt", "payload")
    return path


def make_real_zip(tmp_path: Path, *opts: str) -> Path:
    """7-Zip 现造的加密 zip，里面一个 data.txt。"""
    src = tmp_path / "src"
    src.mkdir()
    (src / "data.txt").write_text("payload", encoding="utf-8")
    return make7z(src, tmp_path / "sample.zip", *opts)


@pytest.fixture()
def marked(tmp_path) -> Path:
    return make_aes_marked_zip(tmp_path / "aes.zip")


@pytest.fixture()
def no_7z() -> Scheduler:
    """只带标准库后端：等同「这台机器没装 7-Zip」。"""
    return Scheduler(backends=[ZipBackend()])


# -- 标记本身 ------------------------------------------------------------------


def test_marked_zip_metadata(marked):
    """夹具只模拟清单标记，不需要读取成员内容。"""
    with zipfile.ZipFile(marked) as z:
        info = z.infolist()[0]
        assert (info.compress_type, bool(info.flag_bits & 1)) == (AES_METHOD, True)


@pytest.fixture()
def metadata_only(marked, monkeypatch):
    def unexpected_open(*args, **kwargs):
        pytest.fail("缺后端时不应打开 ZIP 成员")

    monkeypatch.setattr(zipfile.ZipFile, "open", unexpected_open)


def test_listing_marks_aes_entries(marked, tmp_path):
    entries = ZipBackend().list(marked)
    assert [(e.name, e.encrypted, e.aes) for e in entries] == [("game/data.txt", True, True)]
    plain = ZipBackend().list(make_plain_zip(tmp_path / "plain.zip"))
    assert [(e.encrypted, e.aes) for e in plain] == [(False, False)]


# -- 计划 ----------------------------------------------------------------------


def test_plan_without_7zip_says_backend_missing(marked, no_7z, metadata_only):
    plan = no_7z.inspect(marked)
    assert plan["diagnosis"]["code"] == "backend_missing"
    assert plan["diagnosis"]["recoverable"] is False
    assert "WinZip AES" in plan["degraded"] and "7-Zip" in plan["diagnosis"]["suggestion"]
    assert "无需重启" in plan["degraded"] and "稍后重新计划" in plan["degraded"]
    assert "重新下载" not in plan["degraded"] and "救援" not in plan["degraded"]
    assert plan["needs_password"] is False
    assert plan["backend"] is None
    assert plan["encrypted"] is True and plan["total_bytes"] == len(b"payload")
    [entry] = plan["entries"]
    assert entry["name"] == entry["mapped_name"] == "game/data.txt"
    assert entry["encrypted"] is True and entry["size"] == plan["total_bytes"]


def test_size_limit_takes_priority_over_missing_backend(marked, metadata_only, tmp_path):
    scheduler = Scheduler(backends=[ZipBackend()], max_total_bytes=1)
    plan = scheduler.inspect(marked)
    assert plan["safety_error"] and plan["degraded"] is None
    assert plan["diagnosis"]["code"] == "safety_blocked"
    with pytest.raises(SafetyError):
        scheduler.extract(marked, tmp_path / "out")


def test_plan_with_7zip_present_is_ordinary(marked, metadata_only):
    """标准库能列清单，但计划应显示能处理内容的后端。"""

    class Fake7z:
        name = "7zip"
        formats = {"zip"}
        available = True

    plan = Scheduler(backends=[ZipBackend(), Fake7z()]).inspect(marked)
    assert plan["degraded"] is None and plan["backend"] == "7zip"
    assert plan["encrypted"] is True
    assert [e["name"] for e in plan["entries"]] == ["game/data.txt"]


# -- 解压 ----------------------------------------------------------------------


def test_extract_without_7zip_stops_at_metadata(marked, no_7z, tmp_path, metadata_only):
    dest = tmp_path / "uncreated" / "out"
    result = no_7z.extract(marked, dest, recover=True)
    assert result.backend == "none"
    assert result.diagnosis == no_7z.inspect(marked)["diagnosis"]
    assert result.diagnosis["code"] == "backend_missing"
    assert result.diagnosis["recoverable"] is False
    assert not dest.parent.exists() and not result.files and result.recovery is None


def test_nested_marked_zip_reports_missing_backend(marked, no_7z, tmp_path, monkeypatch):
    outer = tmp_path / "outer.zip"
    with zipfile.ZipFile(outer, "w") as z:
        z.write(marked, "inner.zip")

    original_open = zipfile.ZipFile.open

    def outer_only(self, member, *args, **kwargs):
        if member.filename != "inner.zip":
            pytest.fail("不应读取内层 ZIP 的成员")
        return original_open(self, member, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "open", outer_only)
    result = extract_nested(outer, tmp_path / "out", scheduler=no_7z)
    [detail] = result.details
    assert detail["archive"] == "inner.zip"
    assert detail["diagnosis"]["code"] == "backend_missing"
    assert not result.files


def test_plain_zip_is_not_affected(tmp_path):
    arc = make_plain_zip(tmp_path / "plain.zip")
    scheduler = Scheduler(backends=[ZipBackend()])
    plan = scheduler.inspect(arc)
    assert plan["degraded"] is None and plan["backend"] == "zip-stdlib"
    assert not plan["encrypted"] and plan["total_bytes"] == len(b"payload")
    result = scheduler.extract(arc, tmp_path / "out")
    assert result.backend == "zip-stdlib"
    assert (tmp_path / "out" / "game" / "data.txt").read_text() == "payload"


# -- 7-Zip 现造的真包 ----------------------------------------------------------


@needs_7z
def test_real_aes_zip_is_diagnosed_without_7zip(tmp_path):
    arc = make_real_zip(tmp_path, "-tzip", f"-p{PWD}", "-mem=AES256")
    plan = Scheduler(backends=[ZipBackend()]).inspect(arc, PWD)
    assert plan["diagnosis"]["code"] == "backend_missing"


@needs_7z
def test_real_aes_zip_extracts_with_7zip(tmp_path):
    arc = make_real_zip(tmp_path, "-tzip", f"-p{PWD}", "-mem=AES256")
    scheduler = Scheduler()  # 真后端，7-Zip 在 PATH 上
    plan = scheduler.inspect(arc, PWD)
    assert plan["degraded"] is None and plan["backend"] is not None
    result = scheduler.extract(arc, tmp_path / "out", PWD)
    assert result.backend == "7zip"
    assert (tmp_path / "out" / "data.txt").read_text() == "payload"


@needs_7z
def test_zipcrypto_without_7zip_still_extracts(tmp_path):
    """传统加密标准库自己能解：不能被 AES 标记误伤。"""
    arc = make_real_zip(tmp_path, "-tzip", f"-p{PWD}", "-mem=ZipCrypto")
    scheduler = Scheduler(backends=[ZipBackend()])
    plan = scheduler.inspect(arc, PWD)
    assert plan["degraded"] is None and plan["needs_password"] is False
    result = scheduler.extract(arc, tmp_path / "out", PWD)
    assert result.backend == "zip-stdlib"
    assert (tmp_path / "out" / "data.txt").read_text() == "payload"


# -- 侧车流程 ------------------------------------------------------------------


@pytest.fixture()
def app(tmp_path):
    ws = Workspace(tmp_path / "ws")
    app = SidecarApp(ws, pan_cmd=[], builtin_path=tmp_path / "no-builtin.json")
    # 这台机器装没装 7-Zip 不影响用例：把外部后端摘掉，等同没装
    app.scheduler.backends = [b for b in app.scheduler.backends if b.name == "zip-stdlib"]
    return app


def put_marked_in_downloads(app) -> str:
    root = app.ws.root / "downloads"
    root.mkdir(parents=True, exist_ok=True)
    make_aes_marked_zip(root / "aes.zip")
    return "downloads/aes.zip"


def test_sidecar_plan_reports_backend_missing(app):
    rel = put_marked_in_downloads(app)
    plan = app.extract_plan({"archive": rel})
    assert plan["diagnosis"]["code"] == "backend_missing"
    assert plan["needs_password"] is False and plan["encrypted"] is True
    assert plan["total_bytes"] == len(b"payload") and len(plan["entries"]) == 1
    with pytest.raises(ApiError) as exc:
        app.extract_job({"archive": rel})
    assert (exc.value.status, exc.value.code) == (422, "backend_missing")


def test_sidecar_rejects_typed_password_as_backend_missing(app):
    """以前：任务建得起来，跑完说「所有后端都解不开，先重新下载」。"""
    rel = put_marked_in_downloads(app)
    with pytest.raises(ApiError) as e:
        app.extract_job({"archive": rel, "password": make_secret()})
    assert (e.value.status, e.value.code) == (422, "backend_missing")
    assert "WinZip AES" in str(e.value.message)


def test_sidecar_rejects_share_text_password_as_backend_missing(app):
    """以前：分享文案里明明有正确密码，却被判成「没有能开的」。"""
    rel = put_marked_in_downloads(app)
    secret = make_secret()
    with pytest.raises(ApiError) as e:
        app.extract_job({"archive": rel, "share_text": f"资源来自某站。解压密码：{secret}"})
    assert e.value.code == "backend_missing"


def test_sidecar_ordinary_zip_plans_normally(app):
    root = app.ws.root / "downloads"
    root.mkdir(parents=True, exist_ok=True)
    make_plain_zip(root / "plain.zip")
    plan = app.extract_plan({"archive": "downloads/plain.zip"})
    assert plan["degraded"] is None and plan["needs_password"] is False
