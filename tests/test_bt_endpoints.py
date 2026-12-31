"""磁力/种子端点接线测试（#185）：路由、source 落库、取消、重试。

aria2 真实数据流在 tests/m1_downloader/test_aria2_client.py 与真机 e2e；
这里把 server.download_torrent 换成桩，专验 /api/downloads 的 BT 路由
与 /api/jobs 的取消/重试语义。
"""

from __future__ import annotations

import time

import pytest

from gg_agent.agent.tools import Workspace
from gg_agent.core.cancel import JobCancelled
from gg_agent.server import ApiError, SidecarApp

MAGNET = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"
TORRENT_URL = "https://example.com/pkg.torrent"


def _app(tmp_path):
    return SidecarApp(Workspace(tmp_path / "ws"))


def _wait_job(app, job_id, want=("done", "failed", "cancelled"), seconds=10.0):
    deadline = time.time() + seconds
    while time.time() < deadline:
        job = app.job(job_id)
        if job["status"] in want:
            return job
        time.sleep(0.05)
    raise AssertionError(f"任务 {job_id} 10 秒没落地：{app.job(job_id)}")


def _fake_torrent(calls, finish=True):
    """桩 download_torrent：记录来源；finish=True 立即落一个文件，False 等取消。"""

    def fake(
        source, dest_dir, *, on_progress=None, on_phase=None, timeout=None, should_cancel=None
    ):
        calls.append(source)
        if not finish:
            deadline = time.time() + 15
            while time.time() < deadline:
                if should_cancel is not None and should_cancel():
                    raise JobCancelled()
                time.sleep(0.02)
            raise AssertionError("桩任务 15 秒未被取消")
        out = dest_dir / "payload.bin"
        out.write_bytes(b"bt")
        return [out]

    return fake


def test_detect_torrent_url_separate_from_direct(tmp_path):
    """.torrent URL 归 torrent 通道，不再混进 direct；磁力识别不受影响。"""
    app = _app(tmp_path)
    found = app.detect_links(f"种子 {TORRENT_URL} 下载")
    assert found["torrent"] == [TORRENT_URL]
    assert found["direct"] == []
    assert found["magnet"] == []
    found = app.detect_links("magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567")
    assert found["magnet"] and found["torrent"] == []


def test_detect_local_torrent_file(tmp_path):
    """本机存在的 .torrent 路径进 torrent 通道；不存在的路径不算数。"""
    app = _app(tmp_path)
    local = tmp_path / "自备.torrent"
    local.write_bytes(b"d8:announce0:e")
    found = app.detect_links(str(local))
    assert found["torrent"] == [str(local)]
    found = app.detect_links(str(tmp_path / "没有.torrent"))
    assert found["torrent"] == []


def test_detect_magnet_with_torrent_ending_not_local_file(tmp_path):
    """回归（真机 e2e 抓到）：magnet 的 xs=/ws= 参数以 .torrent 结尾，
    不得误判成「本地种子路径」——ENAMETOOLONG 之前就该按磁力走。"""
    app = _app(tmp_path)
    text = (
        "magnet:?xt=urn:btih:08ada5a7a6183aae1e09d831df6748d566095a10&dn=Sintel"
        "&xs=https%3A%2F%2Fwebtorrent.io%2Ftorrents%2Fsintel.torrent"
    )
    found = app.detect_links(text)
    assert found["magnet"] and found["torrent"] == []
    # 超长的 .torrent 结尾字符串也不许抛 OSError，按不存在处理
    found = app.detect_links("x" * 300 + ".torrent")
    assert found["torrent"] == []


def test_magnet_job_route_and_source_stored(tmp_path, monkeypatch):
    """磁力入队走 download job：route=magnet，链接落 params 供重试。"""
    app = _app(tmp_path)
    calls: list[str] = []
    monkeypatch.setattr("gg_agent.server.download_torrent", _fake_torrent(calls))
    job = app.download_job({"text": MAGNET})
    assert job["kind"] == "download" and job["route"] == "magnet"
    done = _wait_job(app, job["id"])
    assert done["status"] == "done"
    assert calls == [MAGNET]
    assert done["result"]["route"] == "magnet"
    assert done["result"]["files"] == ["downloads/payload.bin"]


def test_torrent_url_routes_torrent_label(tmp_path, monkeypatch):
    """.torrent URL 走 torrent 路线，标签「种子下载」，不进直链。"""
    app = _app(tmp_path)
    calls: list[str] = []
    monkeypatch.setattr("gg_agent.server.download_torrent", _fake_torrent(calls))
    job = app.download_job({"text": TORRENT_URL})
    assert job["route"] == "torrent" and job["label"] == "种子下载"
    assert calls == []  # 直链探活不会被触发
    _wait_job(app, job["id"])
    assert calls == [TORRENT_URL]


def test_bt_job_without_aria2_is_501(tmp_path, monkeypatch):
    """没装 aria2c：入队前如实 501，不造一个注定失败的任务行。"""
    app = _app(tmp_path)
    monkeypatch.setattr("gg_agent.server.aria2_available", lambda: False)
    with pytest.raises(ApiError) as e:
        app.download_job({"text": MAGNET})
    assert e.value.status == 501
    assert e.value.code == "aria2_not_configured"
    assert app.jobs()["total"] == 0


def test_bt_cancel_then_retry_reuses_source(tmp_path, monkeypatch):
    """取消 → 已取消；重试复用原链接新建任务（retry_of 指回旧任务）。"""
    app = _app(tmp_path)
    calls: list[str] = []
    monkeypatch.setattr("gg_agent.server.download_torrent", _fake_torrent(calls, finish=False))
    job = app.download_job({"text": MAGNET})
    _wait_job(app, job["id"], want=("running",))
    app.cancel_job(job["id"])
    cancelled = _wait_job(app, job["id"], want=("cancelled",))
    assert "保留在下载区" in cancelled["message"]

    monkeypatch.setattr("gg_agent.server.download_torrent", _fake_torrent(calls, finish=True))
    retry = app.retry_job(job["id"], {})
    assert retry["retry_of"] == job["id"] and retry["route"] == "magnet"
    _wait_job(app, retry["id"])
    assert calls == [MAGNET, MAGNET]  # 取消的与重试的都指向同一链接


def test_retry_old_magnet_row_without_source(tmp_path):
    """旧版本（#124）没存 source 的任务行：明说不能重试，不静默失败。"""
    app = _app(tmp_path)
    job = app._new_job("download", "磁力下载", params={"route": "magnet"})
    app._update_job(job, status="failed", error={"code": "job_failed", "message": "x"})
    with pytest.raises(ApiError) as e:
        app.retry_job(job["id"], {})
    assert e.value.code == "retry_unsupported"


def test_retry_rejects_running_job(tmp_path, monkeypatch):
    """BT 任务与其它任务同规矩：running 不能重试。"""
    app = _app(tmp_path)
    calls: list[str] = []
    monkeypatch.setattr("gg_agent.server.download_torrent", _fake_torrent(calls, finish=False))
    job = app.download_job({"text": MAGNET})
    _wait_job(app, job["id"], want=("running",))
    with pytest.raises(ApiError) as e:
        app.retry_job(job["id"], {})
    assert e.value.code == "job_not_retryable"
    app.cancel_job(job["id"])
    _wait_job(app, job["id"], want=("cancelled",))
