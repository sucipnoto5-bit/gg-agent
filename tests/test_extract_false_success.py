"""解压假成功回归（#198）：解不开/空文件绝不报 done，隔离区不入库。

实测场景：BCJ2 .7z 在没有外部 7-Zip 时，py7zr 列得出清单（plan
一切正常）、解不出内容，旧链路 job=done、files=[]，带 deploy_as
误报 dest 不存在，extracted/.quarantine 还能被 deploy 成游戏。
"""

import binascii
import os
import shutil
import struct
import subprocess
import time
import zipfile

import pytest

from gg_agent.agent.tools import ConfirmationRequired, ToolRegistry, Workspace, run_pipeline
from gg_agent.m2_extractor.scheduler import (
    BackendUnavailable,
    Entry,
    Py7zrBackend,
    Scheduler,
    ZipBackend,
)
from gg_agent.server import ApiError, SidecarApp

Z = shutil.which("7z") or shutil.which("7zz") or shutil.which("7z.exe")


def fake_7z_bytes() -> bytes:
    """过 detect 结构校验的最小 7z 头（真内容由假后端接管）。"""
    start = struct.pack("<QQI", 0, 1, 0)  # NextHeaderOffset/Size/CRC
    crc = binascii.crc32(start) & 0xFFFFFFFF
    return b"7z\xbc\xaf\x27\x1c" + bytes([0, 4]) + struct.pack("<I", crc) + start


class Bcj2LikeBackend:
    """清单列得出、内容解不出：py7zr 遇 BCJ2 的形状。"""

    name = "py7zr"
    formats = {"7z"}
    available = True

    def list(self, archive, password=None, det=None):
        return [Entry("game.exe", 80002), Entry("data/script.txt", 4800)]

    def extract(self, archive, dest, password=None, det=None, names=None, should_cancel=None):
        (dest / "data").mkdir(parents=True, exist_ok=True)
        (dest / "data" / "script.txt").write_text("partial", encoding="utf-8")
        raise BackendUnavailable("py7zr 不支持这个包的压缩滤镜（多半是 BCJ2），交给 7-Zip")

    def test(self, archive, password=None, det=None):
        return False


def make_app(tmp_path, backends=None):
    ws = Workspace(tmp_path)
    app = SidecarApp(ws)
    if backends is not None:
        app.scheduler = Scheduler(backends=backends)
        app.reg.scheduler = app.scheduler
    return ws, app


def wait_job(app, job_id):
    deadline = time.time() + 30
    while time.time() < deadline:
        job = app.job(job_id)
        if job["status"] in ("done", "failed", "cancelled"):
            return job
        time.sleep(0.02)
    raise AssertionError("任务超时没结束")


@pytest.mark.parametrize("deploy_as", [None, "BCJ2Game"])
def test_bcj2_like_failure_is_failed_job_not_done(tmp_path, deploy_as):
    _ws, app = make_app(tmp_path, backends=[Bcj2LikeBackend()])
    (tmp_path / "downloads" / "bcj2game.7z").write_bytes(fake_7z_bytes())
    plan = app.extract_plan({"archive": "downloads/bcj2game.7z"})
    assert plan["degraded"] is None and plan["entries"]  # 清单列得出，plan 不假报
    body = {"archive": "downloads/bcj2game.7z"}
    if deploy_as:
        body["deploy_as"] = deploy_as
    job = wait_job(app, app.extract_job(body)["id"])
    assert job["status"] == "failed", job
    assert job["error"]["code"] == "unsupported_method"
    assert "BCJ2" in job["error"]["message"]
    assert "7-Zip" in job["error"]["details"]["diagnosis"]["suggestion"]
    assert job["error"]["details"]["files"] == []
    assert not list((tmp_path / "games").iterdir())  # 没部署、没入库


def test_empty_archive_is_failed_job_not_done(tmp_path):
    _ws, app = make_app(tmp_path)
    with zipfile.ZipFile(tmp_path / "downloads" / "empty.zip", "w") as z:
        z.writestr("only-dir/", "")
    job = wait_job(
        app,
        app.extract_job({"archive": "downloads/empty.zip", "deploy_as": "EmptyGame"})["id"],
    )
    assert job["status"] == "failed", job
    assert job["error"]["code"] == "extract_empty"
    assert not list((tmp_path / "games").iterdir())


def test_inner_failure_fails_job_and_blocks_deploy(tmp_path):
    """外层解出文件、内层 BCJ2 解不开：部分成功也不报 done、不部署。"""
    _ws, app = make_app(tmp_path, backends=[ZipBackend(), Bcj2LikeBackend()])
    with zipfile.ZipFile(tmp_path / "downloads" / "outer.zip", "w") as z:
        z.writestr("game.exe", b"MZ")
        z.writestr("inner.7z", fake_7z_bytes())
    job = wait_job(
        app,
        app.extract_job({"archive": "downloads/outer.zip", "deploy_as": "OuterGame"})["id"],
    )
    assert job["status"] == "failed", job
    assert job["error"]["code"] == "unsupported_method"
    assert any(f.endswith("game.exe") for f in job["error"]["details"]["files"])
    assert not list((tmp_path / "games").iterdir())


def test_quarantine_cannot_be_deployed_as_game(tmp_path):
    ws, app = make_app(tmp_path)
    q = tmp_path / "extracted" / ".quarantine" / "2026-12-27" / ".staging-x" / "py7zr"
    q.mkdir(parents=True)
    (q / "script.txt").write_text("residue", encoding="utf-8")
    with pytest.raises(ApiError) as ei:
        app.deploy({"extracted": "extracted/.quarantine", "game_name": "QuarantineGame"})
    assert ei.value.code == "quarantine_not_deployable"
    reg = ToolRegistry(ws)
    with pytest.raises(ConfirmationRequired):
        reg.deploy(str(tmp_path / "extracted" / ".quarantine"), "QuarantineGame")
    with pytest.raises(ConfirmationRequired):
        reg.deploy_plan(str(tmp_path / "extracted" / ".quarantine"), "QuarantineGame")
    assert not list((tmp_path / "games").iterdir())


def test_empty_or_quarantine_only_dir_cannot_be_deployed(tmp_path):
    ws, _app = make_app(tmp_path)
    reg = ToolRegistry(ws)
    empty = tmp_path / "extracted" / "empty"
    empty.mkdir()
    with pytest.raises(ConfirmationRequired):
        reg.deploy(str(empty), "EmptyGame")
    only_q = tmp_path / "extracted" / "onlyq"
    (only_q / ".quarantine").mkdir(parents=True)
    (only_q / ".quarantine" / "residue.txt").write_text("x", encoding="utf-8")
    with pytest.raises(ConfirmationRequired):
        reg.deploy(str(only_q), "OnlyQGame")
    assert not list((tmp_path / "games").iterdir())


def test_deploy_excludes_nested_quarantine(tmp_path):
    ws, _app = make_app(tmp_path)
    reg = ToolRegistry(ws)
    game = tmp_path / "extracted" / "game"
    (game / ".quarantine").mkdir(parents=True)
    (game / "game.exe").write_bytes(b"MZ")
    (game / ".quarantine" / "inner.7z").write_bytes(b"residue")
    reg.deploy(str(game), "Game")
    deployed = tmp_path / "games" / "Game"
    assert (deployed / "game.exe").exists()
    assert not (deployed / ".quarantine").exists()


def test_run_pipeline_stops_at_failed_extract(tmp_path):
    ws = Workspace(tmp_path / "ws")
    arc = tmp_path / "unknown.bin"
    arc.write_bytes(os.urandom(2048))
    out = run_pipeline(ws, str(arc), "NopeGame")
    assert out["ok"] is False and out["stage"] == "extract"
    assert out["extract"]["ok"] is False and out["extract"]["failures"]
    assert not list((tmp_path / "ws" / "games").iterdir())


@pytest.mark.skipif(not Z, reason="没装 7-Zip，造不出真 BCJ2 包")
def test_real_bcj2_without_external_7zip_fails_honestly(tmp_path):
    pytest.importorskip("py7zr")
    src = tmp_path / "src"
    (src / "data").mkdir(parents=True)
    (src / "game.exe").write_bytes(b"MZ" + os.urandom(80000))
    (src / "data" / "script.txt").write_text("hello " * 800, encoding="utf-8")
    _ws, app = make_app(tmp_path / "ws", backends=[Py7zrBackend()])
    arc = tmp_path / "ws" / "downloads" / "bcj2game.7z"
    subprocess.run(
        [Z, "a", "-bso0", "-y", "-m0=BCJ2", "-m1=LZMA2", str(arc), "."],
        cwd=src,
        check=True,
        capture_output=True,
    )
    job = wait_job(
        app,
        app.extract_job({"archive": "downloads/bcj2game.7z", "deploy_as": "BCJ2Game"})["id"],
    )
    assert job["status"] == "failed", job
    assert job["error"]["code"] == "unsupported_method"
    assert "7-Zip" in job["error"]["message"]
    assert not list((tmp_path / "ws" / "games").iterdir())
    with pytest.raises(ApiError) as ei:
        app.deploy({"extracted": "extracted/.quarantine", "game_name": "QuarantineGame"})
    assert ei.value.code == "quarantine_not_deployable"
