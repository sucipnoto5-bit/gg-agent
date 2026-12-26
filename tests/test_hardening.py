"""加固轮边界测试：safety/下载/MCP/编排/平台。"""

import io
import json
import os
import stat
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from gg_agent.agent.mcp_server import handle, serve
from gg_agent.agent.tools import ConfirmationRequired, ToolRegistry, Workspace, run_pipeline
from gg_agent.core import safety
from gg_agent.core.crypto import CryptoUnavailable, LinuxSecretServiceCrypto, default_crypto
from gg_agent.m1_downloader.fallback import DirectoryWatcher, direct_download, safe_filename


def test_rollback_and_quarantine_restore(tmp_path):
    f = tmp_path / "save.dat"
    f.write_bytes(b"original")
    bak = safety.guarded_write(f, b"new", tmp_path / "backups")
    safety.rollback(bak)
    assert f.read_bytes() == b"original"
    r = safety.recycle(f, tmp_path / "q", kind="network")
    assert not f.exists() and r.location.exists()
    f.write_bytes(b"squatter")
    with pytest.raises(safety.SafetyError):
        safety.restore(r)  # 原处有文件拒绝覆盖
    safety.recycle(f, tmp_path / "q2")
    assert safety.restore(r).read_bytes() == b"original"


def test_guarded_write_bad_hash_keeps_original(tmp_path):
    f = tmp_path / "a"
    f.write_bytes(b"keep")
    with pytest.raises(safety.SafetyError):
        safety.guarded_write(f, b"x", tmp_path / "b", expected_sha256="0" * 64)
    assert f.read_bytes() == b"keep"


def test_archive_entry_limits():
    for entries in [
        [("a", 10, True)],
        [("/abs", 1, False)],
        [("a/../../b", 1, False)],
        [("big", 10**9, False)],
    ]:
        with pytest.raises(safety.SafetyError):
            safety.validate_archive_entries(entries, max_total_bytes=1000)


class _Range(BaseHTTPRequestHandler):
    data = os.urandom(50000)

    def log_message(self, *a):
        pass

    def do_GET(self):
        rng = self.headers.get("Range", "")
        start = int(rng.split("=")[1].split("-")[0]) if rng else 0
        if start >= len(self.data):
            self.send_response(416)
            self.end_headers()
            return
        body = self.data[start:]
        self.send_response(206 if start else 200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture()
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Range)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/game.7z"
    srv.shutdown()


def test_resume_and_hash(server, tmp_path):
    import hashlib

    dest = tmp_path / "game.7z"
    (tmp_path / "game.7z.part").write_bytes(_Range.data[:12345])  # 中断残留
    digest = hashlib.sha256(_Range.data).hexdigest()
    assert direct_download(server, dest, expected_sha256=digest).read_bytes() == _Range.data
    (tmp_path / "game.7z.part").write_bytes(_Range.data)  # 已完整 -> 416 不算失败
    assert direct_download(server, dest, expected_sha256=digest).exists()
    with pytest.raises(ValueError):
        direct_download(server, tmp_path / "x", expected_sha256="0" * 64)


def test_safe_filename_and_watcher(tmp_path):
    assert safe_filename("https://x/a/%2e%2e%2fevil?k=1") == "evil"
    assert safe_filename("https://x/") == "download.bin"
    w = DirectoryWatcher(tmp_path, stable_seconds=1)
    (tmp_path / "a.zip").write_bytes(b"x")
    assert w.poll(now=100.0) == [] and w.poll(now=102.0)


def _ws_with_game(tmp_path):
    ws = Workspace(tmp_path / "ws")
    arc = tmp_path / "g.zip"
    with zipfile.ZipFile(arc, "w") as z:
        z.writestr("game.exe", b"MZ")
    return ws, arc


def test_confirmation_token_one_time_and_tamper(tmp_path):
    ws, arc = _ws_with_game(tmp_path)
    reg = ToolRegistry(ws)
    reg.extract_local(str(arc))
    plan = reg.cleanup_plan()
    token = reg.issue_confirmation(plan["plan_id"])
    tampered = {**plan, "items": plan["items"] + [{"path": "/etc/hosts", "size": 1, "zone": "x"}]}
    with pytest.raises(ConfirmationRequired):
        reg.cleanup_execute(tampered, token)  # 改 items 保留 id 也不行
    assert reg.cleanup_execute(plan, token)["quarantined"]
    with pytest.raises(ConfirmationRequired):
        reg.cleanup_execute(plan, token)  # 一次性


def test_deploy_traversal_rejected(tmp_path):
    ws, arc = _ws_with_game(tmp_path)
    reg = ToolRegistry(ws)
    ex = reg.extract_local(str(arc))
    plan = reg.action_plan("deploy", {"extracted": ex["dest"], "game_name": "../../evil"})
    with pytest.raises(ConfirmationRequired):
        reg.deploy(
            ex["dest"],
            "../../evil",
            plan=plan,
            confirmation_token=reg.issue_confirmation(plan["plan_id"]),
        )
    assert run_pipeline(ws, str(tmp_path / "missing.zip"), "X")["ok"] is False


def test_mcp_malformed_and_unknown(tmp_path):
    ws, _ = _ws_with_game(tmp_path)
    reg = ToolRegistry(ws)
    assert handle(reg, {"method": "nope", "id": 1})["error"]["code"] == -32601
    bad = {"method": "tools/call", "id": 2, "params": {"name": "rm_rf", "arguments": {}}}
    assert handle(reg, bad)["error"]["code"] == -32602
    out = io.StringIO()
    serve(
        reg,
        stdin=io.StringIO("not json\n" + json.dumps({"method": "ping", "id": 3}) + "\n"),
        stdout=out,
    )
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    assert lines[0]["error"]["code"] == -32700 and lines[1]["id"] == 3  # 坏行不杀 server


@pytest.mark.skipif(sys.platform != "linux", reason="假 secret-tool 是 sh 脚本，仅 Linux 可执行")
def test_linux_crypto_secret_service(tmp_path):
    # 用假 secret-tool 验协议形状；真钥匙串待 Linux 桌面真机
    store = tmp_path / "store"
    fake = tmp_path / "secret-tool"
    fake.write_text(f'#!/bin/sh\nif [ "$1" = store ]; then cat > {store}; else cat {store}; fi\n')
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    c = LinuxSecretServiceCrypto(exe=str(fake))
    ref = c.encrypt(b"hunter2")
    assert b"hunter2" not in ref and c.decrypt(ref) == b"hunter2"
    with pytest.raises(CryptoUnavailable):
        LinuxSecretServiceCrypto(exe="").encrypt(b"x") if False else _no_exe()


def _no_exe():
    c = LinuxSecretServiceCrypto()
    c.exe = None
    return c.encrypt(b"x")


def test_default_crypto_matches_platform():
    import sys

    if sys.platform == "win32":
        assert type(default_crypto()).__name__ == "DpapiCrypto"
    elif sys.platform.startswith("linux"):
        assert type(default_crypto()).__name__ == "LinuxSecretServiceCrypto"
    else:
        # macOS 等暂无凭证后端：必须拒绝，不能悄悄降级成明文存储。
        with pytest.raises(CryptoUnavailable):
            default_crypto()
