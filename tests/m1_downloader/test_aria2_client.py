"""aria2 接入测试：路由回退 + RPC 多连接下载（有 aria2c 才跑真用例）。"""

import shutil
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from gg_agent.core.cancel import JobCancelled
from gg_agent.m1_downloader import aria2_client
from gg_agent.m1_downloader.aria2_client import Aria2Error, download_url

ARIA2 = shutil.which("aria2c")
needs_aria2 = pytest.mark.skipif(not ARIA2, reason="没装 aria2c，跳过而不是假绿")

CONTENT = b"aria2-acceptance-" * 1024  # 17 KB，多连接也够分


class FileServer:
    """本地 HTTP 文件服务：多线程，支持 GET。"""

    def __init__(self, payload: bytes):
        self.payload_bytes = payload

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(self.server.payload_bytes)))
                self.end_headers()
                self.wfile.write(self.server.payload_bytes)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.payload_bytes = payload
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/blob.bin"

    def start(self):
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()


def test_download_url_falls_back_without_aria2(tmp_path, monkeypatch):
    """没装 aria2c 时走标准库直链，行为不变（全平台可跑）。"""
    monkeypatch.setattr(aria2_client, "aria2_available", lambda: False)
    svc = FileServer(CONTENT)
    svc.start()
    try:
        dest = tmp_path / "out.bin"
        path = download_url(svc.url, dest)
        assert path.read_bytes() == CONTENT
    finally:
        svc.stop()


def test_download_url_rejects_bad_sha256(tmp_path, monkeypatch):
    """SHA256 不匹配如实抛 ValueError，坏文件留在原地供排查。"""
    monkeypatch.setattr(aria2_client, "aria2_available", lambda: False)
    svc = FileServer(CONTENT)
    svc.start()
    try:
        dest = tmp_path / "out.bin"
        with pytest.raises(ValueError, match="SHA256"):
            download_url(svc.url, dest, expected_sha256="0" * 64)
        assert (tmp_path / "out.bin.part").read_bytes() == CONTENT  # 坏文件保留 .part
    finally:
        svc.stop()


@needs_aria2
def test_download_via_aria2_rpc(tmp_path):
    """装了 aria2c：RPC 会话多连接下载，内容一致（真机/真网络项）。"""
    svc = FileServer(CONTENT)
    svc.start()
    try:
        dest = tmp_path / "out.bin"
        path = download_url(svc.url, dest)
        assert path.read_bytes() == CONTENT
        assert not (tmp_path / "out.bin.aria2").exists()  # 控制文件自删=下完
    finally:
        svc.stop()


@needs_aria2
def test_download_torrent_smoke(tmp_path):
    """magnet/种子入口存在且会启动会话；真种子数据流由真机种子项验证。"""
    phases = []
    with pytest.raises(Aria2Error):
        # 无效磁力链接：aria2 会一直等 DHT/peer，直到超时——这里用短超时验证链路
        aria2_client.download_torrent(
            "magnet:?xt=urn:btih:0000000000000000000000000000000000000000",
            tmp_path / "bt",
            on_phase=phases.append,
            timeout=5,
        )
    # magnet 的会话从元数据阶段开始（#185）：还没拿到 peers 就超时，
    # 阶段停在 metadata，不会谎报成 content
    assert phases and phases[0] == "metadata"


def test_bt_options_stop_seeding():
    """seed-ratio=0 / seed-time=0 双保险（#185）：下完即停播，不做种。"""
    opts = aria2_client._bt_options()
    assert opts["seed-ratio"] == "0"
    assert opts["seed-time"] == "0"


def test_download_torrent_rejects_bad_source(tmp_path, monkeypatch):
    """三类坏输入（缺 btih / 非 .torrent URL / 本地文件不存在）入口即拒。"""
    monkeypatch.setattr(aria2_client, "aria2_available", lambda: True)
    with pytest.raises(Aria2Error, match="btih"):
        aria2_client.download_torrent("magnet:?tr=no-hash-here", tmp_path)
    with pytest.raises(Aria2Error, match=r"\.torrent"):
        aria2_client.download_torrent("https://example.com/blob.zip", tmp_path)
    with pytest.raises(Aria2Error, match="不存在"):
        aria2_client.download_torrent(str(tmp_path / "missing.torrent"), tmp_path)


class _FakeProc:
    """Popen 替身：进程一直活着，wait 立刻返回。"""

    def __init__(self):
        self.returncode = None

    def poll(self):
        return None

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        pass

    def kill(self):
        pass


def test_rpc_call_bypasses_system_proxy():
    """aria2 RPC 只打本机回环（真机 e2e 抓到代理环境变量把 127.0.0.1
    送进系统代理回 502）：opener 里不许有任何代理 handler。"""
    proxy_handlers = [
        h
        for h in aria2_client._LOOPBACK_OPENER.handlers
        if isinstance(h, urllib.request.ProxyHandler)
    ]
    # 显式 ProxyHandler({}) 顶掉默认代理 handler 后，空表不注册任何
    # 代理方法，add_handler 直接不收——opener 永远直连
    assert proxy_handlers == []


def test_rpc_add_honours_cancel_during_submit(tmp_path, monkeypatch):
    """RPC 未就绪的重试窗口同样响应取消：抛 JobCancelled，不干等 30 秒
    落成 failed（真机 e2e 抓到：种子任务取消卡到提交超时变 failed）。"""
    monkeypatch.setattr(aria2_client, "aria2_available", lambda: True)
    conf = tmp_path / "a.conf"
    conf.write_text("rpc-secret=s\n", encoding="utf-8")
    monkeypatch.setattr(
        aria2_client, "_spawn", lambda dest_dir, extra_conf: (_FakeProc(), 1, "s", conf)
    )
    attempted = []

    def refused(port, secret, method, params):
        attempted.append(method)  # 第一轮提交动作先发生，第二轮才取消
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(aria2_client, "_rpc_call", refused)
    with pytest.raises(JobCancelled):
        aria2_client.download_torrent(
            "magnet:?xt=urn:btih:" + "0" * 40,
            tmp_path / "bt",
            should_cancel=lambda: len(attempted) >= 1,
            timeout=60,
        )
    assert attempted[0] == "aria2.addUri"  # 提交动作先发生，第二轮被取消截停
    assert "aria2.forceShutdown" in attempted  # 收尾也走了 RPC（异常被 suppress）
    assert conf.read_text(encoding="utf-8") != "rpc-secret=s\n"  # 收尾抹了 secret
