"""#36 侧车端点：luna-ws probe/start/status/stop + 配置形态识别，走真 HTTP。"""

import json
import socket
import urllib.request

from gg_agent.agent.tools import Workspace
from gg_agent.server import make_server
from tests.m3_translator.test_luna_ws import MockLuna, wait_until


def call(port, token, method, path, body=None):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-GG-Token": token, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, json.load(r)


def test_luna_ws_endpoints(tmp_path):
    luna = MockLuna()
    server, token = make_server(0, workspace=Workspace(tmp_path))
    port = server.server_address[1]
    import threading

    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        code, st = call(port, token, "GET", "/api/translate/luna-ws/status")
        assert code == 200 and st["running"] is False
        code, pr = call(port, token, "POST", "/api/translate/luna-ws/probe", {"port": luna.port})
        assert pr["ws_ok"] is True
        code, st = call(port, token, "POST", "/api/translate/luna-ws/start", {"port": luna.port})
        assert st["running"] is True
        assert wait_until(
            lambda: call(port, token, "GET", "/api/translate/luna-ws/status")[1]["connected"]
        )
        luna.send("端点原文".encode())
        assert wait_until(
            lambda: call(port, token, "GET", "/api/translate/luna-ws/status")[1]["received"] == 1
        )
        code, form = call(
            port,
            token,
            "POST",
            "/api/translate/luna-config-form",
            {"config": {"networktcpenable": True, "networktcpport": 2333}},
        )
        assert form["form"] == "legacy" and form["enabled"] is None
        code, st = call(port, token, "POST", "/api/translate/luna-ws/stop", {})
        assert st["running"] is False
        # 未开服务探测给人话，不 500
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        dead = s.getsockname()[1]
        s.close()
        code, pr = call(port, token, "POST", "/api/translate/luna-ws/probe", {"port": dead})
        assert code == 200 and pr["ws_ok"] is False and "手动开" in pr["detail"]
    finally:
        server.shutdown()
        luna.close()
