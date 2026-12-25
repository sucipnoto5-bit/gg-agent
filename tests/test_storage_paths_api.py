"""存储位置可见（issue #148 后端半）：真 HTTP 过路由。

storage 要带工作区与各区实际路径、所在盘余量；workspaces/check
只预检不切换不创建；open-location 只认白名单区（真子进程用
假 xdg-open 记日志，不真开文件管理器）。
"""

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from gg_agent.m5_library.library import storage_report
from gg_agent.server import _open_folder_command, make_server

TOK = "s" * 24


class Client:
    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"

    def call(self, method, path, body=None):
        headers = {"Content-Type": "application/json", "X-GG-Token": TOK}
        data = json.dumps(body).encode() if body is not None else None
        if method == "POST" and data is None:
            data = b"{}"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)


@pytest.fixture()
def sidecar(tmp_path, monkeypatch):
    # 假打开器：跨平台用 Python 子进程记参数（Windows CreateProcess 会优先命中
    # 系统目录的真 explorer，单靠改 PATH 里的 xdg-open 拦不住，也不该真弹窗）。
    import sys

    fake = tmp_path / "fake_opener.py"
    fake.write_text(
        "import sys\nopen(sys.argv[1], 'a', encoding='utf-8').write(sys.argv[2] + '\\n')\n"
    )
    log = tmp_path / "open.log"
    monkeypatch.setattr(
        "gg_agent.server._open_folder_command",
        lambda p: [sys.executable, str(fake), str(log), str(p)],
    )
    root = tmp_path / "ws"
    (root / "downloads").mkdir(parents=True)
    (root / "downloads" / "game.zip").write_bytes(b"x" * 1234)
    (root / "games" / "某游戏").mkdir(parents=True)
    (root / "games" / "某游戏" / "game.exe").write_bytes(b"y" * 100)
    server, _app = make_server(
        port=0, token=TOK, workspace=root, workspace_config=tmp_path / "recent.json"
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield Client(server.server_address[1]), root, log
    server.shutdown()


def test_storage_report_paths(tmp_path):
    (tmp_path / "downloads").mkdir()
    (tmp_path / "downloads" / "a.bin").write_bytes(b"x" * 10)
    report = storage_report(tmp_path)
    assert report["workspace"] == str(tmp_path)
    assert report["zone_paths"]["downloads"] == str(tmp_path / "downloads")
    assert report["zone_paths"][".quarantine"] == str(tmp_path / ".quarantine")
    assert report["disk"]["free_bytes"] > 0
    assert report["zones"]["downloads"] == 10


def test_storage_api_and_check(sidecar, tmp_path):
    client, root, _log = sidecar
    status, body = client.call("GET", "/api/library/storage")
    assert status == 200
    assert body["workspace"] == str(root)
    assert body["zone_paths"]["games"] == str(root / "games")
    assert body["disk"]["total_bytes"] >= body["disk"]["free_bytes"] > 0

    target = tmp_path / "elsewhere"
    target.mkdir()
    status, body = client.call("POST", "/api/workspaces/check", {"path": str(target)})
    assert status == 200
    assert body["exists"] and body["is_dir"] and not body["is_current"]
    assert body["will_move_existing_files"] is False
    assert body["enough_for_current"] is True
    assert "不会自动移动" in body["detail"]

    missing = tmp_path / "not-there"
    status, body = client.call("POST", "/api/workspaces/check", {"path": str(missing)})
    assert status == 200 and body["exists"] is False
    assert not missing.exists()  # 预检不创建

    status, _ = client.call("POST", "/api/workspaces/check", {"path": "relative/path"})
    assert status == 422


def test_open_location_whitelist(sidecar):
    client, root, log = sidecar
    status, body = client.call("POST", "/api/library/open-location", {"zone": "games"})
    assert status == 200 and body["path"] == str(root / "games")
    # 任意路径不接受
    status, _ = client.call("POST", "/api/library/open-location", {"zone": "/etc"})
    assert status == 422
    status, _ = client.call("POST", "/api/library/open-location", {"zone": "../"})
    assert status == 422
    import time

    for _ in range(50):
        if log.exists() and str(root / "games") in log.read_text():
            break
        time.sleep(0.1)
    assert str(root / "games") in log.read_text()


def test_open_folder_command_platforms():
    p = Path("/tmp/ws/games")
    assert _open_folder_command(p, "win32") == ["explorer", str(p)]
    assert _open_folder_command(p, "darwin") == ["open", str(p)]
    assert _open_folder_command(p, "linux") == ["xdg-open", str(p)]
