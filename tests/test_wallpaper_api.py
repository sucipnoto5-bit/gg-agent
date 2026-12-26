"""外部壁纸磁盘仓库：流式上传落盘、HTTP Range 播放、软删除进隔离区。"""

import io
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from gg_agent.agent.tools import Workspace
from gg_agent.core.crypto import FakeCrypto
from gg_agent.server import make_server
from gg_agent.wallpaper_store import (
    MAX_UPLOAD_BYTES,
    RangeError,
    WallpaperError,
    WallpaperStore,
    parse_range,
)


def _http(port, method, path, body=None, headers=None, token="tok"):
    hdrs = {"Content-Type": "application/json"}
    if token is not None:
        hdrs["X-GG-Token"] = token
    hdrs.update(headers or {})
    data = (
        body
        if isinstance(body, bytes)
        else (json.dumps(body).encode() if body is not None else None)
    )
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", method=method, data=data, headers=hdrs
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read()
            ctype = r.headers.get("Content-Type", "")
            out = json.loads(raw) if "application/json" in ctype else raw
            return r.status, dict(r.headers), out
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, dict(e.headers), json.loads(raw) if raw else {}


@pytest.mark.parametrize(
    "header,size,expected",
    [
        (None, 100, None),
        ("bytes=0-9", 100, (0, 9)),
        ("bytes=90-", 100, (90, 99)),
        ("bytes=-10", 100, (90, 99)),
        ("bytes=-500", 100, (0, 99)),
        ("bytes=10-9999", 100, (10, 99)),
    ],
)
def test_parse_range_valid(header, size, expected):
    assert parse_range(header, size) == expected


@pytest.mark.parametrize(
    "header", ["bytes=100-", "bytes=50-20", "bytes=-0", "bytes=-", "items=0-1"]
)
def test_parse_range_invalid(header):
    with pytest.raises(RangeError):
        parse_range(header, 100)


def test_store_rejects_oversize_without_reading_stream(tmp_path):
    store = WallpaperStore(tmp_path / ".wallpapers", tmp_path / ".quarantine")
    with pytest.raises(WallpaperError) as ei:
        store.save_stream(io.BytesIO(b"x"), MAX_UPLOAD_BYTES + 1, name="big.mp4", kind="video")
    assert ei.value.code == "body_too_large"


def test_store_short_stream_cleans_partial_into_quarantine(tmp_path):
    store = WallpaperStore(tmp_path / ".wallpapers", tmp_path / ".quarantine")
    with pytest.raises(WallpaperError):
        store.save_stream(io.BytesIO(b"tiny"), 100, name="cut.mp4", kind="video")
    assert list((tmp_path / ".wallpapers").glob("*.part")) == []
    assert list((tmp_path / ".wallpapers").glob("*.mp4")) == []


def test_store_sanitizes_traversal_name(tmp_path):
    store = WallpaperStore(tmp_path / ".wallpapers", tmp_path / ".quarantine")
    item = store.save_stream(io.BytesIO(b"data"), 4, name="../../evil.mp4", kind="video")
    assert item["name"] == "evil.mp4"
    found = store.file_path(item["id"])
    assert found is not None
    assert found[0].resolve().parent == (tmp_path / ".wallpapers").resolve()


def test_wallpaper_http_upload_range_meta_and_soft_delete(tmp_path):
    server, token = make_server(0, workspace=Workspace(tmp_path), crypto=FakeCrypto())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        code, _, body = _http(port, "GET", "/api/wallpapers", token=None)
        assert code == 401, body
        code, _, body = _http(port, "GET", "/api/wallpapers", token=token)
        assert code == 200 and body == {"items": []}

        # 2MB+ 非 JSON 二进制：走流式落盘，不受 1MB JSON MAX_BODY_BYTES 限制
        blob = bytes(i % 251 for i in range(2 * 1024 * 1024 + 123))
        q = urllib.parse.urlencode(
            {"name": "超清 4K 视频.mp4", "kind": "video", "width": 3840, "height": 2160}
        )
        code, _, data = _http(
            port,
            "POST",
            f"/api/wallpapers/upload?{q}",
            body=blob,
            headers={"Content-Type": "video/mp4"},
            token=token,
        )
        assert code == 201, data
        item = data["item"]
        wid = item["id"]
        assert item["mime"] == "video/mp4" and item["size"] == len(blob) and item["width"] == 3840

        code, _, listing = _http(port, "GET", "/api/wallpapers", token=token)
        assert code == 200 and [x["id"] for x in listing["items"]] == [wid]

        # 媒体读取：token 头、?token= 查询参数（供 <video>/CSS url() 使用）、HEAD
        code, hdrs, raw = _http(port, "GET", f"/api/wallpapers/{wid}/file", token=token)
        assert code == 200 and raw == blob and hdrs.get("Accept-Ranges") == "bytes"
        code, _, raw = _http(port, "GET", f"/api/wallpapers/{wid}/file?token={token}", token=None)
        assert code == 200 and raw == blob
        code, _, _ = _http(port, "GET", f"/api/wallpapers/{wid}/file?token=wrong", token=None)
        assert code == 401
        code, hdrs, raw = _http(port, "HEAD", f"/api/wallpapers/{wid}/file", token=token)
        assert code == 200 and raw == b"" and int(hdrs.get("Content-Length")) == len(blob)

        # Range 分段：开头区间、尾部区间、越界 416
        code, hdrs, raw = _http(
            port,
            "GET",
            f"/api/wallpapers/{wid}/file",
            headers={"Range": "bytes=100-199"},
            token=token,
        )
        assert code == 206 and raw == blob[100:200]
        assert hdrs.get("Content-Range") == f"bytes 100-199/{len(blob)}"
        code, _, raw = _http(
            port,
            "GET",
            f"/api/wallpapers/{wid}/file",
            headers={"Range": "bytes=-64"},
            token=token,
        )
        assert code == 206 and raw == blob[-64:]
        code, hdrs, _ = _http(
            port,
            "GET",
            f"/api/wallpapers/{wid}/file",
            headers={"Range": f"bytes={len(blob) + 50}-"},
            token=token,
        )
        assert code == 416 and hdrs.get("Content-Range") == f"bytes */{len(blob)}"

        # 缩略图元数据
        code, _, meta = _http(
            port,
            "POST",
            "/api/wallpapers/meta",
            {"id": wid, "poster": "data:image/webp;base64,AAAA"},
            token=token,
        )
        assert code == 200 and meta["item"]["poster"].startswith("data:image/webp")
        code, _, _ = _http(
            port,
            "POST",
            "/api/wallpapers/meta",
            {"id": wid, "poster": "javascript:alert(1)"},
            token=token,
        )
        assert code == 422

        # 删除（默认后台任务）：返回 202 + job，轮询任务到 done，文件软删除到 .quarantine
        media_file = next((tmp_path / ".wallpapers").glob("*.mp4"))
        code, _, out = _http(port, "POST", "/api/wallpapers/delete", {"id": wid}, token=token)
        assert code == 202 and out["job"]["wallpaper_id"] == wid
        job_id = out["job"]["id"]
        final_job = _wait_job(port, job_id, token)
        assert final_job["status"] == "done" and final_job["progress"] == 100
        assert not media_file.exists()
        quarantined = [
            f for f in (tmp_path / ".quarantine").rglob("*.mp4.*") if not f.name.endswith(".meta")
        ]
        assert len(quarantined) == 1 and quarantined[0].read_bytes() == blob
        code, _, listing = _http(port, "GET", "/api/wallpapers", token=token)
        assert listing["items"] == []

        # 重复删除已完成卸载的壁纸：幂等返回已完成任务，不再报占用错也不重复搬文件
        code, _, again = _http(port, "POST", "/api/wallpapers/delete", {"id": wid}, token=token)
        assert code == 202 and again["job"]["id"] == job_id and again["job"]["status"] == "done"
        code, _, jobs_list = _http(port, "GET", "/api/wallpapers/jobs", token=token)
        assert code == 200 and any(j["id"] == job_id for j in jobs_list["jobs"])
        code, _, err = _http(port, "GET", "/api/wallpapers/jobs/0000000000000000", token=token)
        assert code == 404 and err["error"]["code"] == "not_found"
    finally:
        server.shutdown()


def _wait_job(port: int, job_id: str, token: str, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        code, _, body = _http(port, "GET", f"/api/wallpapers/jobs/{job_id}", token=token)
        assert code == 200, body
        last = body["job"]
        if last["status"] in ("done", "error"):
            return last
        time.sleep(0.05)
    raise AssertionError(f"壁纸卸载任务超时未完成: {last}")


def test_concurrent_repeated_delete_is_idempotent(tmp_path, monkeypatch):
    import gg_agent.wallpaper_store as wp_mod

    monkeypatch.setattr(wp_mod, "_retry_sleep", lambda _s: None)
    store = WallpaperStore(tmp_path / ".wallpapers", tmp_path / ".quarantine")
    item = store.save_stream(io.BytesIO(b"abc" * 1000), 3000, name="concurrent.mp4", kind="video")
    wid = item["id"]
    results: list[dict] = []
    result_lock = threading.Lock()

    def kick():
        job = store.start_delete(wid)
        with result_lock:
            results.append(job)

    threads = [threading.Thread(target=kick) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    # 12 次并发点击拿到的是同一个任务 id
    assert len({j["id"] for j in results}) == 1
    job_id = results[0]["id"]
    deadline = time.time() + 15
    job = store.get_job(job_id)
    while job and job["status"] not in ("done", "error") and time.time() < deadline:
        time.sleep(0.05)
        job = store.get_job(job_id)
    assert job["status"] == "done" and job["progress"] == 100
    assert store.list() == [] and not store.is_deleting(wid)
    quarantined = [
        f for f in (tmp_path / ".quarantine").rglob("*.mp4.*") if not f.name.endswith(".meta")
    ]
    assert len(quarantined) == 1


def test_winerror_32_retries_then_succeeds_and_keeps_index_on_persistent_lock(
    tmp_path, monkeypatch
):
    import gg_agent.wallpaper_store as wp_mod

    monkeypatch.setattr(wp_mod, "_retry_sleep", lambda _s: None)
    store = WallpaperStore(tmp_path / ".wallpapers", tmp_path / ".quarantine")
    item = store.save_stream(io.BytesIO(b"video-bytes"), 11, name="locked.mp4", kind="video")
    wid = item["id"]
    real_recycle = wp_mod.recycle

    # 前两次抛 WinError 32（模拟句柄尚未释放），第三次成功
    calls = {"n": 0}

    def flaky_recycle(path, qdir, **kwargs):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError(13, "另一个程序正在使用此文件，进程无法访问。", str(path), 32)
        return real_recycle(path, qdir, **kwargs)

    monkeypatch.setattr(wp_mod, "recycle", flaky_recycle)
    job = store.start_delete(wid)
    deadline = time.time() + 10
    cur = store.get_job(job["id"])
    while cur["status"] not in ("done", "error") and time.time() < deadline:
        time.sleep(0.05)
        cur = store.get_job(job["id"])
    assert cur["status"] == "done" and calls["n"] == 3

    # 持续占用（模拟外部播放器一直开着）：重试耗尽后报 file_in_use，仓库索引不丢，之后可重试
    item2 = store.save_stream(io.BytesIO(b"second"), 6, name="locked2.mp4", kind="video")
    wid2 = item2["id"]

    def always_locked(path, qdir, **kwargs):
        raise PermissionError(13, "denied", str(path), 32)

    monkeypatch.setattr(wp_mod, "recycle", always_locked)
    job2 = store.start_delete(wid2)
    deadline = time.time() + 10
    cur2 = store.get_job(job2["id"])
    while cur2["status"] not in ("done", "error") and time.time() < deadline:
        time.sleep(0.05)
        cur2 = store.get_job(job2["id"])
    assert cur2["status"] == "error" and cur2["error_code"] == "file_in_use"
    assert [w["id"] for w in store.list()] == [wid2]  # 失败不能误删仓库记录
    assert store.file_path(wid2) is not None and not store.is_deleting(wid2)

    # 释放占用后重试（start_delete 对 error 任务会创建新任务）→ 成功
    monkeypatch.setattr(wp_mod, "recycle", real_recycle)
    job3 = store.start_delete(wid2)
    assert job3["id"] != job2["id"]
    deadline = time.time() + 10
    cur3 = store.get_job(job3["id"])
    while cur3["status"] not in ("done", "error") and time.time() < deadline:
        time.sleep(0.05)
        cur3 = store.get_job(job3["id"])
    assert cur3["status"] == "done" and store.list() == []


def test_stream_guard_rejects_new_stream_and_signals_active_exit(tmp_path):
    store = WallpaperStore(tmp_path / ".wallpapers", tmp_path / ".quarantine")
    item = store.save_stream(io.BytesIO(b"stream"), 6, name="s.mp4", kind="video")
    wid = item["id"]
    job = store.start_delete(wid)
    assert job["wallpaper_id"] == wid
    # 卸载开始后新的 stream_guard 立即拒绝，避免边删边播再次占住句柄
    with pytest.raises(WallpaperError) as ei, store.stream_guard(wid):
        pass
    assert ei.value.code == "wallpaper_deleting"
    deadline = time.time() + 10
    cur = store.get_job(job["id"])
    while cur["status"] not in ("done", "error") and time.time() < deadline:
        time.sleep(0.05)
        cur = store.get_job(job["id"])
    assert cur["status"] == "done"


def test_builtin_wallpapers_are_not_in_repository(tmp_path):
    # 内置壁纸是前端静态资源，仓库接口看不到也删不了（id 格式不匹配直接 404）
    server, token = make_server(0, workspace=Workspace(tmp_path), crypto=FakeCrypto())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        code, _, err = _http(port, "POST", "/api/wallpapers/delete", {"id": "art"}, token=token)
        assert code == 404 and err["error"]["code"] == "not_found"
        assert not (tmp_path / ".wallpapers" / "art.mp4").exists()
    finally:
        server.shutdown()
