"""监控目录接侧车（issue #37）：downloads 区新包落稳 → SSE watch 事件。

走真 HTTP + 真 SSE 订阅，不拿直调冒充链路；只提示不自动解压，
所以断言里没有解压任务被创建。
"""

import json
import threading
import time
import urllib.request
import zipfile

from gg_agent.server import make_server

TOK = "test-token-watch"


def test_watch_event_over_sse(tmp_path):
    ws = tmp_path / "ws"
    server, _ = make_server(
        workspace=ws,
        token=TOK,
        watch_stable_seconds=0.3,
        watch_interval=0.1,
    )
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    events: list[dict] = []
    stop = threading.Event()

    def subscribe():
        req = urllib.request.Request(f"http://127.0.0.1:{port}/events", headers={"X-GG-Token": TOK})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                for raw in resp:
                    if stop.is_set():
                        return
                    line = raw.decode().strip()
                    if line.startswith("data: "):
                        events.append(json.loads(line[6:]))
        except Exception:
            pass

    sub = threading.Thread(target=subscribe, daemon=True)
    sub.start()
    try:
        time.sleep(0.3)  # 等订阅建好、基线建好
        # 启动前已有的旧包不该报；这里基线后放新包才报
        with zipfile.ZipFile(ws / "downloads" / "manual.zip", "w") as z:
            z.writestr("game.exe", b"MZ")
        deadline = time.time() + 8
        watch = []
        while time.time() < deadline:
            watch = [e for e in events if e["kind"] == "watch"]
            if watch:
                break
            time.sleep(0.1)
        assert watch, f"没收到 watch 事件，收到的是 {events}"
        assert watch[0]["data"]["path"] == "downloads/manual.zip"
        assert watch[0]["data"]["name"] == "manual.zip"
        assert watch[0]["data"]["size"] > 0
        # 只提示不自动解压：没有任务被创建
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/jobs", headers={"X-GG-Token": TOK}
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert json.loads(resp.read())["jobs"] == []
        # status 如实标监控已接线
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/status", headers={"X-GG-Token": TOK}
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            status = json.loads(resp.read())
        assert status["capabilities"]["watch_downloads"]["configured"] is True
    finally:
        stop.set()
        server.shutdown()
        server.server_close()
