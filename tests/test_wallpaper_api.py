"""外部壁纸磁盘仓库：流式上传落盘、HTTP Range 播放、软删除进隔离区。"""

import io
import json
import threading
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

        # 删除：只从仓库移出并软删除到 .quarantine，磁盘文件仍在隔离区可恢复
        media_file = next((tmp_path / ".wallpapers").glob("*.mp4"))
        code, _, out = _http(port, "POST", "/api/wallpapers/delete", {"id": wid}, token=token)
        assert code == 200 and out == {"ok": True, "id": wid}
        assert not media_file.exists()
        quarantined = [
            f for f in (tmp_path / ".quarantine").rglob("*.mp4.*") if not f.name.endswith(".meta")
        ]
        assert len(quarantined) == 1 and quarantined[0].read_bytes() == blob
        code, _, listing = _http(port, "GET", "/api/wallpapers", token=token)
        assert listing["items"] == []
        code, _, err = _http(port, "POST", "/api/wallpapers/delete", {"id": wid}, token=token)
        assert code == 404 and err["error"]["code"] == "not_found"
    finally:
        server.shutdown()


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
