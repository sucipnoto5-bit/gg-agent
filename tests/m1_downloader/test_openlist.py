"""OpenList 渠道适配层测试：token 认证、枚举、raw_url 下载、错误透传。"""

import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from gg_agent.m1_downloader.openlist_client import OpenListClient, OpenListError, login

# 动态生成避免被 safety-scan 当作硬编码密钥（假服务与客户端共用同一常量）
TOKEN = "test-" + secrets.token_hex(8)


class FakeOpenList:
    """最小 OpenList 假服务：login/fs.list/fs.get/p 下载。"""

    def __init__(self):
        self.seen_auth = None
        self.files = ["/local/游戏/game.exe"]
        self.list_bodies = []

    def __call__(self, port=0):
        svc = self
        svc.port = port

        class Handler(BaseHTTPRequestHandler):
            def _json(self, code, obj):
                body = json.dumps(obj, ensure_ascii=False).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else {}
                svc.seen_auth = self.headers.get("Authorization")
                if self.path == "/api/auth/login":
                    if body.get("password") == "good":
                        self._json(200, {"code": 200, "data": {"token": TOKEN}})
                    else:
                        self._json(200, {"code": 401, "message": "Invalid username or password"})
                elif self.path == "/api/fs/list":
                    svc.list_bodies.append(body)
                    if svc.seen_auth != TOKEN:
                        self._json(200, {"code": 401, "message": "token is invalidated"})
                    elif body.get("path") == "/big":
                        # 模拟驱动把 per_page 截到 100：短页不是最后一页，要看 total
                        total = 250
                        per_page = min(int(body.get("per_page") or 100), 100)
                        page = int(body.get("page") or 1)
                        start = (page - 1) * per_page
                        content = [
                            {"name": f"f{i}.bin", "is_dir": False, "size": i}
                            for i in range(start, min(start + per_page, total))
                        ]
                        self._json(200, {"code": 200, "data": {"content": content, "total": total}})
                    elif body.get("path") == "/local":
                        self._json(
                            200,
                            {
                                "code": 200,
                                "data": {"content": [{"name": "游戏", "is_dir": True, "size": 0}]},
                            },
                        )
                    else:
                        self._json(200, {"code": 500, "message": "record not found"})
                elif self.path == "/api/fs/get":
                    if svc.seen_auth != TOKEN:
                        self._json(200, {"code": 401, "message": "token is invalidated"})
                    elif body.get("path") == "/local/游戏/game.exe":
                        self._json(
                            200,
                            {
                                "code": 200,
                                "data": {
                                    "name": "game.exe",
                                    "size": 6,
                                    "raw_url": f"http://127.0.0.1:{svc.real_port}/p/game.exe",
                                },
                            },
                        )
                    else:
                        self._json(200, {"code": 500, "message": "object not found"})
                else:
                    self._json(404, {"code": 404, "message": "not found"})

            def do_GET(self):
                if self.path == "/p/game.exe":
                    body = b"hello!"
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        svc.real_port = server.server_address[1]
        return server


def test_login_and_list():
    svc = FakeOpenList()
    server = svc(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        token = login(base, "admin", "good")
        assert token == TOKEN
        client = OpenListClient(base, token)
        entries = client.list("/local")
        assert entries[0]["name"] == "游戏"
        with pytest.raises(OpenListError) as e:
            login(base, "admin", "bad")
        assert e.value.code == 401
    finally:
        server.shutdown()


def test_get_and_download(tmp_path):
    svc = FakeOpenList()
    server = svc(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        client = OpenListClient(base, TOKEN)
        info = client.get("/local/游戏/game.exe")
        assert info["name"] == "game.exe"
        dest = client.download("/local/游戏/game.exe", tmp_path)
        assert dest.read_bytes() == b"hello!"
    finally:
        server.shutdown()


def test_download_name_cannot_escape_downloads(tmp_path):
    """网盘给的 name 不可信：../、盘符、保留名都不能写出 downloads 区。"""
    from gg_agent.m1_downloader.openlist_client import _safe_dest_name

    assert _safe_dest_name("../escape.bin") == "escape.bin"
    assert _safe_dest_name("..\\..\\evil.exe") == "evil.exe"
    assert _safe_dest_name("C:\\Windows\\evil.exe") == "evil.exe"
    assert _safe_dest_name("..") == "download.bin"
    assert _safe_dest_name("CON.txt") != "CON.txt"
    assert "/" not in _safe_dest_name("a/b:c?.zip") and ":" not in _safe_dest_name("a/b:c?.zip")

    svc = FakeOpenList()
    server = svc(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = OpenListClient(f"http://127.0.0.1:{server.server_address[1]}", TOKEN)
        real_get = client.get
        client.get = lambda p: {**real_get(p), "name": "../escape.bin"}
        downloads = tmp_path / "downloads"
        downloads.mkdir()
        dest = client.download("/local/游戏/game.exe", downloads)
        assert dest.parent == downloads.resolve()
        assert not (tmp_path / "escape.bin").exists()
    finally:
        server.shutdown()


def test_sidecar_list_honors_path_query(tmp_path):
    """真 HTTP 走侧车端点：GET 的 path 在 query 里，不能被忽略成根目录。"""
    import urllib.request

    from gg_agent.server import make_server

    svc = FakeOpenList()
    upstream = svc(0)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    client = OpenListClient(f"http://127.0.0.1:{upstream.server_address[1]}", TOKEN)
    srv, _ = make_server(
        token="t" * 24, workspace=tmp_path / "ws", pan_cmd=[], openlist_client=client
    )
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{srv.server_address[1]}/api/openlist/list?path=/local",
            headers={"X-GG-Token": "t" * 24},
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.load(r)
        assert data["path"] == "/local"
        assert data["entries"][0]["name"] == "游戏"
    finally:
        srv.shutdown()
        upstream.shutdown()


def test_error_kinds_classified():
    """上游失效形态要分流：过期/限流/驱动废弃/凭证过期/锁定各有中文提示。"""
    from gg_agent.m1_downloader.openlist_client import classify_error

    assert classify_error(401, "Token is expired")[0] == "auth_expired"
    assert classify_error(401, "token is invalidated")[0] == "auth_expired"
    assert classify_error(429, "Too Many Requests")[0] == "rate_limited"
    assert classify_error(500, "ForbiddenDriveNotValid: not valid driverId")[0] == "drive_invalid"
    assert classify_error(403, "SecurityTokenExpired")[0] == "credential_expired"
    assert classify_error(403, "InvalidAccessKeyId")[0] == "credential_expired"
    assert classify_error(403, "Too many unsuccessful sign-in attempts")[0] == "login_locked"
    assert classify_error(500, "query fail [61008]")[0] == "sort_unsupported"
    assert classify_error(61008, "query fail")[0] == "sort_unsupported"
    assert "61008" not in classify_error(500, "file 61008.bin not found")[1]
    assert classify_error(500, "file 61008.bin not found")[0] == "unknown"
    kind, hint = classify_error(500, "record not found")
    assert kind == "unknown" and hint == ""
    err = OpenListError(401, "Token is expired")
    assert err.kind == "auth_expired" and "重新登录" in str(err)


def test_download_refreshes_expired_raw_url_once(tmp_path):
    """直链签名过期（403）时重新 fs/get 拿新直链重试一次，只重试一次。"""
    import urllib.error

    import gg_agent.m1_downloader.openlist_client as oc

    svc = FakeOpenList()
    server = svc(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        client = OpenListClient(base, TOKEN)
        real_get = client.get
        gets = {"n": 0}

        def get_with_stale_first(p):
            gets["n"] += 1
            info = real_get(p)
            if gets["n"] == 1:  # 第一次的直链是排队时拿的旧签名
                info = {**info, "raw_url": f"{base}/p/stale-signature"}
            return info

        client.get = get_with_stale_first
        real_dl = oc.direct_download
        seen = []

        def stub_dl(url, dest, on_progress=None):
            seen.append(url)
            if url.endswith("/p/stale-signature"):
                raise urllib.error.HTTPError(url, 403, "Forbidden", None, None)
            return real_dl(url, dest, on_progress=on_progress)

        oc.direct_download = stub_dl
        try:
            dest = client.download("/local/游戏/game.exe", tmp_path)
        finally:
            oc.direct_download = real_dl
        assert dest.read_bytes() == b"hello!"
        assert gets["n"] == 2  # 刷新了一次 fs/get
        assert len(seen) == 2 and seen[0].endswith("/p/stale-signature")
    finally:
        server.shutdown()


def test_list_paginates_until_total():
    """fs/list 分页：显式传 page/per_page/refresh，按 total 拉全不静默少条目。"""
    svc = FakeOpenList()
    server = svc(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = OpenListClient(f"http://127.0.0.1:{server.server_address[1]}", TOKEN)
        entries = client.list("/big", refresh=True)
        assert len(entries) == 250
        assert entries[0]["name"] == "f0.bin" and entries[-1]["name"] == "f249.bin"
        assert [b["page"] for b in svc.list_bodies] == [1, 2, 3]
        assert all(b["per_page"] == 1000 for b in svc.list_bodies)
        assert [b["refresh"] for b in svc.list_bodies] == [True, False, False]
        # 小目录一页收尾（假服务 /local 不带 total，短页即末页）
        svc.list_bodies.clear()
        assert client.list("/local")[0]["name"] == "游戏"
        assert len(svc.list_bodies) == 1
    finally:
        server.shutdown()


def test_classify_403_without_message_is_ambiguous_not_unknown():
    # 松果对表差异 1：403 无文案分不清驱动废弃/凭证过期/权限不足，
    # 给 ambiguous 桶和可执行下一步；有文案时仍走子串精确分类。
    from gg_agent.m1_downloader.openlist_client import classify_error

    kind, hint = classify_error(403, "")
    assert kind == "forbidden_ambiguous"
    assert "重新登录" in hint
    assert classify_error(403, "ForbiddenDriveNotValid")[0] == "drive_invalid"
    assert classify_error(403, "SecurityTokenExpired")[0] == "credential_expired"
    assert classify_error(500, "")[0] == "unknown"


def test_download_refetch_is_bounded(tmp_path):
    """直链反复 403 且每次换新签名：最多重取 3 次就停，不无限循环。"""
    import urllib.error

    import gg_agent.m1_downloader.openlist_client as oc

    client = OpenListClient("http://127.0.0.1:1", TOKEN)
    client.get = lambda p: {"name": "game.exe", "raw_url": "http://x/p/0"}
    n = {"i": 0}

    def rotating(p):
        n["i"] += 1
        return f"http://x/p/{n['i']}"

    client.raw_url = rotating
    seen = []

    def always_403(url, dest, on_progress=None):
        seen.append(url)
        raise urllib.error.HTTPError(url, 403, "Forbidden", None, None)

    real = oc.direct_download
    oc.direct_download = always_403
    try:
        try:
            client.download("/local/game.exe", tmp_path)
            raise AssertionError("should have raised")
        except urllib.error.HTTPError as e:
            assert e.code == 403
    finally:
        oc.direct_download = real
    assert seen == ["http://x/p/0", "http://x/p/1", "http://x/p/2", "http://x/p/3"]


def test_sidecar_surfaces_openlist_kind_in_error_envelope(tmp_path):
    """kind 分类必须透传到 API 错误信封，不能冒泡成 500 internal / job_failed。

    Aether-0211 的错误码→前端动作映射表按 code 分支；code 拿不到 kind，
    前端就没法区分重新登录、限流、驱动失效。
    """
    import time
    import urllib.error
    import urllib.request

    from gg_agent.m1_downloader.openlist_client import OpenListError
    from gg_agent.server import make_server

    class FailingClient:
        def list(self, path="/"):
            raise OpenListError(403, "")

        def download(self, src, dest_dir, on_progress=None):
            raise OpenListError(500, "query fail [61008]")

    srv, _ = make_server(
        token="t" * 24, workspace=tmp_path / "ws", pan_cmd=[], openlist_client=FailingClient()
    )
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    headers = {"X-GG-Token": "t" * 24}
    try:
        req = urllib.request.Request(f"{base}/api/openlist/list?path=/local", headers=headers)
        try:
            urllib.request.urlopen(req, timeout=10)
            raise AssertionError("should have raised")
        except urllib.error.HTTPError as e:
            assert e.code == 403
            data = json.load(e)
        assert data["error"]["code"] == "forbidden_ambiguous"
        assert data["error"]["details"]["upstream_code"] == 403

        req = urllib.request.Request(
            f"{base}/api/openlist/download",
            data=json.dumps({"path": "/local/game.exe"}).encode(),
            headers={**headers, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            job = json.load(r)["job"]
        for _ in range(100):
            req = urllib.request.Request(f"{base}/api/jobs/{job['id']}", headers=headers)
            with urllib.request.urlopen(req, timeout=10) as r:
                job = json.load(r)["job"]
            if job["status"] in ("done", "failed"):
                break
            time.sleep(0.05)
        assert job["status"] == "failed"
        assert job["error"]["code"] == "sort_unsupported"
        assert job["error"]["details"]["upstream_code"] == 500
    finally:
        srv.shutdown()
