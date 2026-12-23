"""B3 剪贴板接口：云后端确认门 + 状态字段（真 HTTP，issue #93）。"""

import threading

from gg_agent.agent.tools import Workspace
from gg_agent.core.crypto import FakeCrypto
from gg_agent.server import make_server
from tests.test_builtin_translate_api import call


def _server(tmp_path):
    server, token = make_server(0, workspace=Workspace(tmp_path), crypto=FakeCrypto())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, token, server.server_address[1]


def _enable(port, token, backends):
    code, _ = call(
        port, token, "POST", "/api/translate/backends", {"backends": backends, "glossary": {}}
    )
    assert code == 200


def test_clipboard_status_fields_present_and_not_autostarted(tmp_path):
    server, token, port = _server(tmp_path)
    try:
        code, data = call(port, token, "GET", "/api/translate/clipboard/status")
        assert code == 200
        for key in (
            "running",
            "skipped_total",
            "last_skip_reason",
            "backend_scope",
            "available",
            "queued",
            "dropped_total",
        ):
            assert key in data, key
        assert data["running"] is False
        assert data["skipped_total"] == 0
        assert data["backend_scope"] == "none"
    finally:
        server.shutdown()


def test_clipboard_start_cloud_requires_confirm(tmp_path):
    server, token, port = _server(tmp_path)
    try:
        _enable(
            port,
            token,
            [
                {
                    "kind": "openai_compatible",
                    "enabled": True,
                    "base_url": "https://api.openai.com/v1",
                    "model": "m",
                    "priority": 10,
                }
            ],
        )
        code, err = call(port, token, "POST", "/api/translate/clipboard/start", {})
        assert code == 409
        assert err["error"]["code"] == "clipboard_cloud_confirm_required"
        assert "云端" in str(err["error"])
        code, data = call(port, token, "GET", "/api/translate/clipboard/status")
        assert data["running"] is False and data["backend_scope"] == "cloud"
        # 带 confirm 才放行（Linux 无剪贴板读取方式时 running 可为 False，不假装）
        code, data = call(port, token, "POST", "/api/translate/clipboard/start", {"confirm": True})
        assert code == 200
        call(port, token, "POST", "/api/translate/clipboard/stop", {})
    finally:
        server.shutdown()


def test_clipboard_start_local_backend_starts_without_confirm(tmp_path):
    server, token, port = _server(tmp_path)
    try:
        _enable(
            port,
            token,
            [
                {
                    "kind": "ollama",
                    "enabled": True,
                    "base_url": "http://127.0.0.1:11434/v1",
                    "model": "m",
                    "priority": 10,
                }
            ],
        )
        code, data = call(port, token, "POST", "/api/translate/clipboard/start", {})
        assert code == 200 and data["backend_scope"] == "local"
        code, data = call(port, token, "POST", "/api/translate/clipboard/stop", {})
        assert code == 200 and data["running"] is False
    finally:
        server.shutdown()


def test_clipboard_start_any_cloud_in_chain_requires_confirm(tmp_path):
    server, token, port = _server(tmp_path)
    try:
        _enable(
            port,
            token,
            [
                {
                    "kind": "ollama",
                    "enabled": True,
                    "base_url": "http://127.0.0.1:11434/v1",
                    "model": "m",
                    "priority": 10,
                },
                {"kind": "microsoft_free", "enabled": True, "priority": 20},
            ],
        )
        code, err = call(port, token, "POST", "/api/translate/clipboard/start", {})
        assert code == 409
        assert err["error"]["code"] == "clipboard_cloud_confirm_required"
    finally:
        server.shutdown()
