"""Day 14 SSE 进度推送测试：订阅/广播/心跳/token 门。"""

import json
import threading
import time
import urllib.request

from gg_agent.server import make_server, publish_event


def _get(url, token=None, timeout=5):
    headers = {"X-GG-Token": token} if token else {}
    req = urllib.request.Request(url, headers=headers)
    return urllib.request.urlopen(req, timeout=timeout)


def test_sse_stream_receives_published_events():
    server, token = make_server()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        chunks = []
        got_response = threading.Event()

        def reader():
            with _get(f"http://127.0.0.1:{port}/events", token) as resp:
                got_response.set()
                # 读到 download 事件为止（SSE 按 \n\n 分帧；监控目录等
                # 其它 kind 的事件可能先到，不是这条测试要验的）
                buf = b""
                while len(chunks) < 1:
                    chunk = resp.read1(4096) if hasattr(resp, "read1") else resp.read(1)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n\n" in buf:
                        frame, buf = buf.split(b"\n\n", 1)
                        if b"data: " in frame and b'"kind": "download"' in frame:
                            chunks.append(frame)

        t = threading.Thread(target=reader, daemon=True)
        t.start()
        got_response.wait(5)
        time.sleep(0.5)  # 等订阅注册完成
        publish_event("download", {"name": "当铺人生2", "percent": 50})
        t.join(timeout=5)
        assert chunks, "SSE 客户端没收到事件"
        line = chunks[0].split(b"data: ")[-1].split(b"\n")[0]
        evt = json.loads(line)
        assert evt["kind"] == "download" and evt["data"]["percent"] == 50
    finally:
        server.shutdown()


def test_sse_requires_token():
    server, _ = make_server()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        try:
            _get(f"http://127.0.0.1:{port}/events").read()
            raise AssertionError("无 token 应 401")
        except urllib.error.HTTPError as e:
            assert e.code == 401
    finally:
        server.shutdown()
