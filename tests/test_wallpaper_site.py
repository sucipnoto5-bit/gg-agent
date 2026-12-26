"""网页类 Wallpaper Engine 壁纸（type=web）：整目录站点导入、能力路径静态服务、安全校验与卸载。"""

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
    MAX_SITE_BYTES,
    SITE_CSP,
    WallpaperError,
    WallpaperStore,
    normalize_site_rel,
)


def _http(port, method, path, body=None, headers=None, token="tok"):
    hdrs = {"Content-Type": "application/json"}
    if token is not None:
        hdrs["X-GG-Token"] = token
    hdrs.update(headers or {})
    data = (
        body
        if isinstance(body, (bytes, bytearray))
        else (json.dumps(body).encode() if body is not None else None)
    )
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", method=method, data=data, headers=hdrs
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read()
            ctype = r.headers.get("Content-Type", "")
            out = json.loads(raw) if "application/json" in ctype and raw else raw
            return r.status, dict(r.headers), out
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, dict(e.headers), (json.loads(raw) if raw else {})


def _begin(port, token, name="完美壁纸"):
    code, _, data = _http(port, "POST", "/api/wallpapers/site/begin", {"name": name}, token=token)
    assert code == 201, data
    return data["id"], data["site_key"]


def _put(port, token, wid, key, rel, blob, token_override=None):
    q = urllib.parse.urlencode({"key": key, "path": rel})
    return _http(
        port,
        "POST",
        f"/api/wallpapers/site/{wid}/file?{q}",
        blob,
        headers={"Content-Type": "application/octet-stream"},
        token=token if token_override is None else token_override,
    )


def test_normalize_site_rel_allows_web_assets_and_blocks_traversal():
    assert normalize_site_rel("index.html") == "index.html"
    assert normalize_site_rel("js/main.js") == "js/main.js"
    assert normalize_site_rel("map/1 拷贝.png") == "map/1 拷贝.png"
    assert normalize_site_rel("video/1-test.webm") == "video/1-test.webm"
    assert normalize_site_rel("project.json") == "project.json"
    for bad in (
        "../evil.js",
        "js/../../evil.js",
        "/etc/passwd.js",
        "C:/windows/a.js",
        "js\\main.js",
        ".idea/workspace.xml",
        "a/.hidden/x.js",
        "js/a.exe",
        "js/a.test",
        "js/a.old",
        "js/trailing./a.js",
        "a//b.js",
        "x" * 500 + ".js",
        "",
        None,
    ):
        assert normalize_site_rel(bad) is None, bad


def test_site_store_begin_save_commit_and_guards(tmp_path):
    store = WallpaperStore(tmp_path / ".wallpapers", tmp_path / ".quarantine")
    started = store.begin_site("../../完美壁纸")
    wid, key = started["id"], started["site_key"]
    assert started["name"] == "完美壁纸"

    import io

    store.save_site_file(wid, key, "index.html", io.BytesIO(b"<h1>hi</h1>"), 11)
    store.save_site_file(wid, key, "js\\main.js".replace("\\", "/"), io.BytesIO(b"1"), 1)
    with pytest.raises(WallpaperError) as e:
        store.save_site_file(wid, key, "../escape.js", io.BytesIO(b"x"), 1)
    assert e.value.code == "invalid_site_path"
    with pytest.raises(WallpaperError) as e:
        store.save_site_file(wid, "0" * 32, "a.js", io.BytesIO(b"x"), 1)
    assert e.value.code == "site_not_found"

    with pytest.raises(WallpaperError) as e:
        store.commit_site(wid, key, entry="missing.html")
    assert e.value.code == "missing_entry"

    item = store.commit_site(
        wid, key, name="完美壁纸", entry="index.html", poster="data:image/jpeg;base64,AAA"
    )
    assert item["kind"] == "web" and item["entry"] == "index.html"
    assert item["site_key"] == key and item["files"] == 2 and item["size"] == 12
    assert store.list()[0]["id"] == wid
    # 提交后会话关闭，再传文件被拒
    with pytest.raises(WallpaperError) as e:
        store.save_site_file(wid, key, "late.js", io.BytesIO(b"x"), 1)
    assert e.value.code == "site_not_found"
    # 站点定位：正确 key 可读，错误 key/穿越/非白名单都不给
    found = store.site_file_path(wid, key, "js/main.js")
    assert found and found[0].read_bytes() == b"1" and found[2].startswith("text/javascript")
    assert store.site_file_path(wid, "f" * 32, "index.html") is None
    assert store.site_file_path(wid, key, "../index.html") is None
    # 站点文件不通过普通媒体端点暴露
    assert store.file_path(wid) is None


def test_site_abort_moves_partial_upload_to_quarantine(tmp_path):
    store = WallpaperStore(tmp_path / ".wallpapers", tmp_path / ".quarantine")
    started = store.begin_site("半截壁纸")
    wid, key = started["id"], started["site_key"]
    import io

    store.save_site_file(wid, key, "index.html", io.BytesIO(b"<html>"), 6)
    assert store.abort_site(wid, key) is True
    assert not (tmp_path / ".wallpapers" / "sites" / wid).exists()
    assert store.list() == []
    q = tmp_path / ".quarantine"
    assert q.exists() and any(q.rglob("*"))
    with pytest.raises(WallpaperError) as e:
        store.abort_site(wid, key)
    assert e.value.code == "site_not_found"


def test_site_size_limit_guard(tmp_path, monkeypatch):
    monkeypatch.setattr("gg_agent.wallpaper_store.MAX_SITE_BYTES", 8)
    store = WallpaperStore(tmp_path / ".wallpapers", tmp_path / ".quarantine")
    started = store.begin_site("大站点")
    wid, key = started["id"], started["site_key"]
    import io

    store.save_site_file(wid, key, "a.js", io.BytesIO(b"12345"), 5)
    with pytest.raises(WallpaperError) as e:
        store.save_site_file(wid, key, "b.js", io.BytesIO(b"1234"), 4)
    assert e.value.code == "site_too_large"
    # 覆盖同名文件按差值计算，不会重复累计
    store.save_site_file(wid, key, "a.js", io.BytesIO(b"123456"), 6)
    assert (
        sum(
            p.stat().st_size
            for p in (tmp_path / ".wallpapers" / "sites" / wid).rglob("*")
            if p.is_file()
        )
        == 6
    )
    assert MAX_SITE_BYTES == 16 * 1024**3


def test_site_http_flow_static_service_range_csp_and_delete(tmp_path):
    server, token = make_server(0, workspace=Workspace(tmp_path), crypto=FakeCrypto())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        # 控制端点需要 X-GG-Token
        code, _, _ = _http(port, "POST", "/api/wallpapers/site/begin", {"name": "x"}, token=None)
        assert code == 401

        wid, key = _begin(port, token)
        index_src = b"<html><body>ok</body></html>"
        project = json.dumps(
            {
                "workshopid": "1",
                "general": {
                    "properties": {
                        "wallpapermode": {"type": "combo", "value": 1, "options": []},
                        "videomodel": {"type": "combo", "value": 3},
                        "note": {"type": "textinput"},
                        "image": {"type": "file"},
                        "AuthorInformation": {"type": "text", "text": "<b>desc</b>"},
                    }
                },
            }
        ).encode()
        code, _, data = _put(port, token, wid, key, "index.html", index_src)
        assert code == 201, data
        code, _, data = _put(port, token, wid, key, "project.json", project)
        assert code == 201 and data["file"]["files"] == 2
        assert data["file"]["bytes"] == len(index_src) + len(project)
        video = bytes(range(256)) * 40  # 10240 bytes
        code, _, data = _put(port, token, wid, key, "video/1-test.webm", video)
        assert code == 201, data
        # 路径穿越/非白名单被拒，且不落盘
        code, _, data = _put(port, token, wid, key, "../evil.js", b"x")
        assert code == 422 and data["error"]["code"] == "invalid_site_path"
        code, _, data = _put(port, token, wid, key, "tool.exe", b"MZ")
        assert code == 422 and data["error"]["code"] == "invalid_site_path"
        # 错误 key 不能上传
        code, _, data = _put(port, token, wid, "0" * 32, "a.js", b"x")
        assert code == 404 and data["error"]["code"] == "site_not_found"

        code, _, data = _put(port, token, wid, key, "map/1 拷贝.png", b"png")
        assert code == 201, data
        poster = "data:image/jpeg;base64,AAAA"
        code, _, data = _http(
            port,
            "POST",
            f"/api/wallpapers/site/{wid}/commit",
            {
                "key": key,
                "name": "完美壁纸",
                "entry": "index.html",
                "poster": poster,
                "width": 1920,
                "height": 1080,
            },
            token=token,
        )
        assert code == 201, data
        item = data["item"]
        assert item["kind"] == "web" and item["entry"] == "index.html" and item["poster"] == poster
        code, _, listing = _http(port, "GET", "/api/wallpapers", token=token)
        assert [x["kind"] for x in listing["items"]] == ["web"]

        # 能力路径：iframe 不带 token 也能取站点资源；HTML 会注入 Wallpaper Engine 宿主属性桥
        base = f"/api/wallpapers/{wid}/site/{key}"
        code, hdrs, raw = _http(port, "GET", f"{base}/index.html", token=None)
        assert code == 200 and raw.startswith(b"<html><script>") and raw.endswith(index_src[6:])
        injected = raw.decode()
        assert "wallpaperPropertyListener" in injected and "applyUserProperties" in injected
        assert '"wallpapermode": 1' in injected and '"videomodel": 3' in injected
        # file/directory/textinput 缺省值补成空串（真实 WE 行为）；纯展示 text 不塞进去
        assert '"image": ""' in injected and '"note": ""' in injected
        assert "AuthorInformation" not in injected
        index_served = raw
        assert hdrs.get("Content-Type", "").startswith("text/html")
        assert hdrs.get("Content-Security-Policy") == SITE_CSP
        assert hdrs.get("X-Content-Type-Options") == "nosniff"
        assert hdrs.get("Cache-Control") == "no-store"
        code, _, raw = _http(port, "GET", f"{base}/project.json", token=None)
        assert code == 200 and raw["workshopid"] == "1" and raw["general"]["properties"]
        code, hdrs, raw = _http(port, "GET", f"{base}/video/1-test.webm", token=None)
        assert code == 200 and raw == video and "video/webm" in hdrs.get("Content-Type", "")
        # Range 206 支持 <video> 拖动与循环
        code, hdrs, raw = _http(
            port, "GET", f"{base}/video/1-test.webm", headers={"Range": "bytes=100-199"}, token=None
        )
        assert code == 206 and raw == video[100:200]
        assert hdrs.get("Content-Range") == f"bytes 100-199/{len(video)}"
        code, hdrs, raw = _http(
            port, "GET", f"{base}/video/1-test.webm", headers={"Range": "bytes=999999-"}, token=None
        )
        assert code == 416
        code, hdrs, raw = _http(port, "HEAD", f"{base}/index.html", token=None)
        assert code == 200 and raw == b"" and hdrs.get("Content-Length") == str(len(index_served))
        # 中文文件名 URL 编码与子目录都可取
        code, _, raw = _http(
            port, "GET", f"{base}/{urllib.parse.quote('map/1 拷贝.png')}", token=None
        )
        assert code == 200 and raw == b"png"

        # 安全：错误 key / 穿越 / 隐藏目录 / 其他壁纸的 key 都 404
        code, _, _ = _http(
            port, "GET", f"/api/wallpapers/{wid}/site/{'a' * 32}/index.html", token=None
        )
        assert code == 404
        code, _, _ = _http(port, "GET", f"{base}/%2e%2e/%2e%2e/index.html", token=None)
        assert code == 404
        code, _, _ = _http(port, "GET", f"{base}/.idea/workspace.xml", token=None)
        assert code == 404
        # 非 GET/HEAD 不能借能力路径绕过 token
        code, _, _ = _http(port, "POST", f"{base}/index.html", b"x", token=None)
        assert code == 401
        # 普通媒体端点不暴露站点目录
        code, _, _ = _http(port, "GET", f"/api/wallpapers/{wid}/file", token=token)
        assert code == 404

        # 删除走后台任务：目录整体移进隔离区，索引移除
        code, _, data = _http(port, "POST", "/api/wallpapers/delete", {"id": wid}, token=token)
        assert code == 202, data
        job_id = data["job"]["id"]
        deadline = time.time() + 15
        while time.time() < deadline:
            code, _, data = _http(port, "GET", f"/api/wallpapers/jobs/{job_id}", token=token)
            if data["job"]["status"] in ("done", "error"):
                break
            time.sleep(0.05)
        assert data["job"]["status"] == "done", data
        assert not (tmp_path / ".wallpapers" / "sites" / wid).exists()
        code, _, listing = _http(port, "GET", "/api/wallpapers", token=token)
        assert listing["items"] == []
        # 删除后站点资源不可再访问
        code, _, _ = _http(port, "GET", f"{base}/index.html", token=None)
        assert code == 404
        assert any((tmp_path / ".quarantine").rglob("index.html"))
    finally:
        server.shutdown()


def test_site_abort_http_closes_session(tmp_path):
    server, token = make_server(0, workspace=Workspace(tmp_path), crypto=FakeCrypto())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        wid, key = _begin(port, token, "失败回滚")
        code, _, _ = _put(port, token, wid, key, "index.html", b"<html>")
        assert code == 201
        code, _, data = _http(
            port, "POST", f"/api/wallpapers/site/{wid}/abort", {"key": key}, token=token
        )
        assert code == 200 and data == {"ok": True}
        assert not (tmp_path / ".wallpapers" / "sites" / wid).exists()
        code, _, listing = _http(port, "GET", "/api/wallpapers", token=token)
        assert listing["items"] == []
        # 已中止会话不能提交
        code, _, data = _http(
            port,
            "POST",
            f"/api/wallpapers/site/{wid}/commit",
            {"key": key, "entry": "index.html"},
            token=token,
        )
        assert code == 404 and data["error"]["code"] == "site_not_found"
    finally:
        server.shutdown()
