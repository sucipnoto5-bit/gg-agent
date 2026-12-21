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
                    if svc.seen_auth != TOKEN:
                        self._json(200, {"code": 401, "message": "token is invalidated"})
                    elif body.get("path") == "/local":
                        self._json(
                            200,
                            {
                                "code": 200,
                                "data": {
                                    "content": [{"name": "游戏", "is_dir": True, "size": 0}]
                                },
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
