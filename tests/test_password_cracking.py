"""密码破解优化测试：字典攻击 + 共享库指纹查询 + _vault_password 接线。"""

import json
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from gg_agent.agent.tools import Workspace
from gg_agent.m2_extractor.passwords import (
    default_builtin_path,
    dictionary_candidates,
    load_builtin,
    shared_db_candidates,
)
from gg_agent.server import SidecarApp

SEVENZ = shutil.which("7z") or shutil.which("7za")
needs_7z = pytest.mark.skipif(not SEVENZ, reason="没装 7-Zip，跳过而不是假绿")


def test_dictionary_candidates_dedupe_and_comments(tmp_path):
    (tmp_path / "a.txt").write_text("# 注释行\nfoo\nbar\n", encoding="utf-8")
    (tmp_path / "b.txt").write_text("bar\nbaz\n", encoding="utf-8")
    assert dictionary_candidates([tmp_path]) == ["foo", "bar", "baz"]


def test_dictionary_candidates_limit_and_missing_dir(tmp_path):
    (tmp_path / "big.txt").write_text("\n".join(f"p{i}" for i in range(100)), encoding="utf-8")
    assert len(dictionary_candidates([tmp_path], limit=3)) == 3
    assert dictionary_candidates([tmp_path / "不存在"]) == []


def test_shared_db_json_and_dead_endpoint(tmp_path):
    payload_file = tmp_path / "blob.bin"
    payload_file.write_bytes(b"hello")
    payload = str(payload_file)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"password": "s3cret"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{httpd.server_address[1]}/q?md5={{md5}}"
        got = shared_db_candidates(payload, [url])
        assert got == ["s3cret"]
        # 端点下线：静默跳过，不给解压添乱
        dead = "http://127.0.0.1:1/q?md5={md5}"
        assert shared_db_candidates(payload, [dead]) == []
    finally:
        httpd.shutdown()


def test_builtin_json_has_curated_passwords():
    data = load_builtin(default_builtin_path())
    generic = data.get("*", [])
    assert "唯ai雪莉酒" in generic  # 站点共享密码进内置字典是 Sato 拍板的落地
    assert "0daydown" in generic


@needs_7z
def test_vault_password_uses_dictionary(tmp_path):
    """加密 zip + 字典命中：_vault_password 走 dict 来源找到密码。"""
    ws = Workspace(tmp_path / "ws")
    app = SidecarApp(ws, pan_cmd=[])
    secret = tmp_path / "data.txt"
    secret.write_text("game data", encoding="utf-8")
    arc = tmp_path / "enc.zip"
    subprocess.run(
        [SEVENZ, "a", "-tzip", "-psecret123", str(arc), str(secret)],
        check=True,
        capture_output=True,
    )
    dict_dir = ws.root / "pwd_dict"
    dict_dir.mkdir(parents=True)
    (dict_dir / "mine.txt").write_text("wrongpass\nsecret123\n", encoding="utf-8")
    found, source, skipped = app._vault_password(arc, "zip")
    assert found == "secret123"
    assert source == "dict"
    assert skipped == []
