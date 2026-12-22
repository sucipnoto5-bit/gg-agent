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


def _mock_server(body: bytes, hits: list):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def test_shared_db_no_endpoints_no_file_read(tmp_path):
    # 端点未配置：不算指纹、不读文件（文件不存在也不该抛）、零请求
    assert shared_db_candidates(tmp_path / "不存在.bin", []) == []


def test_shared_db_rejects_bad_schemes_and_templates(tmp_path):
    payload = tmp_path / "blob.bin"
    payload.write_bytes(b"hello")
    secret = tmp_path / "secret.txt"
    secret.write_text("localfilecontent", encoding="utf-8")
    # file:// 读本地文件、公网 http、模板缺 {md5}：一律不发起
    assert shared_db_candidates(payload, [f"file://{secret}?md5={{md5}}"]) == []
    assert shared_db_candidates(payload, ["http://example.com/q?md5={md5}"]) == []
    assert shared_db_candidates(payload, ["https://example.com/admin"]) == []


def test_shared_db_malicious_responses_rejected(tmp_path):
    payload = tmp_path / "blob.bin"
    payload.write_bytes(b"hello")
    for body in (
        b"x" * 200_000,  # 超大响应
        b'{"password": "a\\u0000b"}',  # NUL
        b'{"password": "a\\nb"}',  # 换行
        json.dumps({"password": "y" * 5000}).encode(),  # 超长候选
    ):
        hits: list = []
        httpd = _mock_server(body, hits)
        try:
            url = f"http://127.0.0.1:{httpd.server_address[1]}/q?md5={{md5}}"
            assert shared_db_candidates(payload, [url]) == []
        finally:
            httpd.shutdown()


def test_shared_db_endpoints_config_shape(tmp_path, monkeypatch):
    from gg_agent.server import _shared_db_endpoints

    monkeypatch.setenv("GG_AGENT_BUILTIN_PWD_DICT", str(tmp_path / "builtin.json"))
    cfg = tmp_path / "endpoints.json"
    for bad in ('"https://x/?md5={md5}"', "42", '{"endpoints": "https://x"}', "[123]"):
        cfg.write_text(bad, encoding="utf-8")
        assert _shared_db_endpoints() == []
    cfg.write_text('["https://x/?md5={md5}"]', encoding="utf-8")
    assert _shared_db_endpoints() == ["https://x/?md5={md5}"]


@needs_7z
def test_vault_password_lazy_no_shared_request_on_dict_hit(tmp_path, monkeypatch):
    """字典命中时不查共享库：配了端点也不发请求（指纹不白披露）。"""
    hits: list = []
    httpd = _mock_server(b'{"password": "sharedpass"}', hits)
    try:
        monkeypatch.setenv("GG_AGENT_BUILTIN_PWD_DICT", str(tmp_path / "builtin.json"))
        (tmp_path / "endpoints.json").write_text(
            json.dumps([f"http://127.0.0.1:{httpd.server_address[1]}/q?md5={{md5}}"]),
            encoding="utf-8",
        )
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
        (dict_dir / "mine.txt").write_text("secret123\n", encoding="utf-8")
        found, source, _skipped = app._vault_password(arc, "zip")
        assert (found, source) == ("secret123", "dict")
        assert hits == []
    finally:
        httpd.shutdown()


def test_dictionary_candidates_gbk_bom_and_huge_line(tmp_path):
    # GBK 行整行跳过（不拿乱码白烧全量 test），BOM 剥掉，超长单行
    # 丢弃后下一行照读（限长读防 GB 级单行撑爆内存）
    (tmp_path / "a.txt").write_bytes(
        b"\xef\xbb\xbfbompw\n" + "密码甲\n".encode("gbk") + b"x" * 100_000 + b"\nafterpw\n"
    )
    assert dictionary_candidates([tmp_path]) == ["bompw", "afterpw"]


def test_shared_db_invalid_endpoints_no_file_read(tmp_path):
    # 端点全不合法：不算指纹、不读文件（文件不存在也不抛）、零请求
    missing = tmp_path / "不存在.bin"
    for tpl in (
        "http://example.com/q?md5={md5}",  # 公网 http
        "https://192.168.1.1/q?md5={md5}",  # 私网字面 IP（SSRF）
        "https://169.254.169.254/latest?md5={md5}",  # 云元数据
        "https://user:pass@example.com/q?md5={md5}",  # userinfo 凭据
        "https://{md5}.example.com/q",  # 指纹进主机名漏 DNS
        "file:///etc/passwd?md5={md5}",
    ):
        assert shared_db_candidates(missing, [tpl]) == [], tpl


def test_vault_password_unencrypted_no_dict_no_shared(tmp_path, monkeypatch):
    """无密码能开的包：不走字典（任意候选会被误报）、不发指纹请求。"""
    import zipfile

    hits: list = []
    httpd = _mock_server(b'{"password": "sharedpass"}', hits)
    try:
        monkeypatch.setenv("GG_AGENT_BUILTIN_PWD_DICT", str(tmp_path / "builtin.json"))
        (tmp_path / "builtin.json").write_text('{"*": ["builtinpw"]}', encoding="utf-8")
        (tmp_path / "endpoints.json").write_text(
            json.dumps([f"http://127.0.0.1:{httpd.server_address[1]}/q?md5={{md5}}"]),
            encoding="utf-8",
        )
        ws = Workspace(tmp_path / "ws")
        app = SidecarApp(ws, pan_cmd=[])
        arc = tmp_path / "plain.zip"
        with zipfile.ZipFile(arc, "w") as z:
            z.writestr("a.txt", "hi")
        dict_dir = ws.root / "pwd_dict"
        dict_dir.mkdir(parents=True)
        (dict_dir / "mine.txt").write_text("somepw\n", encoding="utf-8")
        assert app._vault_password(arc, "zip") == (None, None, [])
        assert hits == []
    finally:
        httpd.shutdown()
