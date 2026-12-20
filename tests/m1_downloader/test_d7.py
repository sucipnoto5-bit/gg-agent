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
