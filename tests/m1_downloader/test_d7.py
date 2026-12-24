import functools
import hashlib
import http.server
import threading

from gg_agent.m1_downloader.fallback import (
    DirectoryWatcher,
    direct_download,
    download_with_fallbacks,
    health_check,
)


def _serve(root):
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def test_direct_and_health(tmp_path):
    src = tmp_path / "srv"
    src.mkdir()
    (src / "g.zip").write_bytes(b"hello game" * 100)
    srv, port = _serve(src)
    try:
        url = f"http://127.0.0.1:{port}/g.zip"
        assert health_check(url)["ok"]
        out = direct_download(
            url,
            tmp_path / "dl" / "g.zip",
            expected_sha256=hashlib.sha256(b"hello game" * 100).hexdigest(),
        )
        assert out.read_bytes() == b"hello game" * 100
        r = download_with_fallbacks(url, tmp_path / "dl2")
        assert r["route"] == "direct"
    finally:
        srv.shutdown()


def test_watcher_stable_files(tmp_path):
    w = DirectoryWatcher(tmp_path, stable_seconds=5)
    (tmp_path / "new.zip").write_bytes(b"x")
    assert w.poll(now=100.0) == []  # 刚见到，还不稳定
    assert w.poll(now=106.0)[0].name == "new.zip"
    assert w.poll(now=200.0) == []  # 不重复入队
    r = download_with_fallbacks("没有链接", tmp_path, watcher=w)
    assert r["route"] == "watch"


def test_encode_non_ascii_url_keeps_ascii_structure():
    from gg_agent.m1_downloader.fallback import encode_non_ascii_url

    ascii_url = "http://127.0.0.1:5966/d/g.zip?a=1&b=%E5"
    assert encode_non_ascii_url(ascii_url) == ascii_url
    encoded = encode_non_ascii_url("http://127.0.0.1:5966/raw/说明.txt?a=1&b=%E5")
    assert encoded.endswith("/%E8%AF%B4%E6%98%8E.txt?a=1&b=%E5")


def test_direct_download_and_health_with_raw_cn_url(tmp_path):
    """真实中转可能返回未编码的中文直链：下载与探活都不能崩（#37 联调实录）。"""
    src = tmp_path / "srv"
    src.mkdir()
    payload = b"raw url with cn name"
    (src / "说明.txt").write_bytes(payload)
    srv, port = _serve(src)
    try:
        raw = f"http://127.0.0.1:{port}/说明.txt"
        assert health_check(raw)["ok"]
        out = direct_download(raw, tmp_path / "dl" / "说明.txt")
        assert out.read_bytes() == payload
    finally:
        srv.shutdown()
