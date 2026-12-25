"""aria2 接入测试：路由回退 + RPC 多连接下载（有 aria2c 才跑真用例）。"""

import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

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
    """SHA256 不匹配如实抛 ValueError，坏文件留 .part 供排查。"""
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


def test_connections_clamped():
    """连接数超 aria2 上限 16 就压回，负数压到 1。"""
    assert aria2_client._clamp_connections(99) == 16
    assert aria2_client._clamp_connections(0) == 1


def test_filename_sanitized():
    """URL 文件名过 safe_filename：路径穿越与反斜杠都清掉。"""
    name = aria2_client._url_filename("https://example.com/%2e%2e%2fevil.bin")
    assert ".." not in name
    assert "\\" not in name
    assert "/" not in name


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
    """magnet/种子入口存在且会启动会话；真种子数据流由 Muse Linux 真测。"""
    with pytest.raises(Aria2Error):
        # 无效磁力链接：aria2 会一直等 DHT/peer，直到超时——这里用短超时验证链路
        aria2_client.download_torrent(
            "magnet:?xt=urn:btih:0000000000000000000000000000000000000000",
            tmp_path / "bt",
            timeout=5,
        )


def test_download_torrent_rejects_invalid_input(tmp_path):
    import pytest

    from gg_agent.m1_downloader.aria2_client import Aria2Error, download_torrent

    for bad in ["not-a-magnet", "magnet:?dn=x", "https://example.com/file.zip"]:
        with pytest.raises(Aria2Error):
            download_torrent(bad, tmp_path, timeout=5)


class RangeServer:
    """支持 Range 且每连接限速的文件服务：多连接提速的真测台（#169）。"""

    def __init__(self, payload: bytes, rate: int):
        import re
        import time as _time

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                data = self.server.payload_bytes
                m = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
                start = int(m.group(1)) if m else 0
                end = int(m.group(2)) if m and m.group(2) else len(data) - 1
                end = min(end, len(data) - 1)
                body = data[start : end + 1]
                self.server.range_starts.append(start)
                self.send_response(206 if m else 200)
                self.send_header("Content-Length", str(len(body)))
                if m:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                sent, t0 = 0, _time.time()
                while sent < len(body):
                    chunk = body[sent : sent + 65536]
                    try:
                        self.wfile.write(chunk)
                    except BrokenPipeError:
                        return
                    sent += len(chunk)
                    delay = sent / self.server.rate - (_time.time() - t0)
                    if delay > 0:
                        _time.sleep(delay)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.payload_bytes = payload
        self.httpd.rate = rate
        self.httpd.range_starts = []
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/blob.bin"

    def start(self):
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()


def test_speed_defaults():
    """提速默认值（#169）：16 连接、1M 分段、磁力 peer 放宽。"""
    assert aria2_client.DEFAULT_CONNECTIONS == 16
    assert aria2_client.MIN_SPLIT_SIZE == "1M"
    opts = aria2_client._bt_options()
    assert opts["bt-max-peers"] == "100"
    assert opts["min-split-size"] == "1M"
    assert opts["max-connection-per-server"] == "16"


@needs_aria2
def test_cancellable_download_keeps_multi_connection(tmp_path):
    """可取消任务不再强制单连接：限速源下多段并行真提速。"""
    import time

    payload = b"x" * (4 * 1024 * 1024)
    svc = RangeServer(payload, rate=512 * 1024)  # 单连接要 8 秒
    svc.start()
    try:
        t0 = time.time()
        path = aria2_client.download(
            svc.url, tmp_path, filename="blob.bin", should_cancel=lambda: False
        )
        elapsed = time.time() - t0
        assert path.read_bytes() == payload
        assert len(set(svc.httpd.range_starts)) > 1  # 真分段，不是单连接装样子
        assert elapsed < 4  # 多连接并行，远低于单连接 8 秒
    finally:
        svc.stop()


@needs_aria2
def test_cancel_multi_connection_resumes_via_control_file(tmp_path):
    """多连接取消后靠 .aria2 控制文件续传，内容完整不靠 .part 长度猜。"""
    import hashlib

    from gg_agent.core.cancel import JobCancelled

    payload = bytes(range(256)) * (8 * 1024 * 1024 // 256)
    svc = RangeServer(payload, rate=1024 * 1024)
    svc.start()
    try:
        state = {"cancel": False}

        def on_progress(done, total):
            if total and done > total * 0.3:
                state["cancel"] = True

        with pytest.raises(JobCancelled):
            aria2_client.download(
                svc.url,
                tmp_path,
                filename="blob.bin",
                on_progress=on_progress,
                should_cancel=lambda: state["cancel"],
            )
        assert (tmp_path / "blob.bin.part.aria2").exists()  # 位图落盘
        path = download_url(
            svc.url,
            tmp_path / "blob.bin",
            expected_sha256=hashlib.sha256(payload).hexdigest(),
            should_cancel=lambda: False,
        )
        assert path.read_bytes() == payload
    finally:
        svc.stop()
