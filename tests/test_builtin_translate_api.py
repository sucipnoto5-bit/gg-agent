"""#36 内置翻译层侧车端点真 HTTP：配置(key 密文只写不读)/翻译/缓存/降级。"""

import json
import threading
import urllib.error
import urllib.request

from gg_agent.agent.tools import Workspace
from gg_agent.core.crypto import FakeCrypto
from gg_agent.server import make_server
from tests.m3_translator.test_builtin_translate import MockLLM
from tests.test_api_error_contract import assert_error


def call(port, token, method, path, body=None):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-GG-Token": token, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def test_translate_endpoints(tmp_path):
    mock = MockLLM(replies=["你好，世界"])
    server, token = make_server(0, workspace=Workspace(tmp_path), crypto=FakeCrypto())
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        code, data = call(port, token, "GET", "/api/translate/backends")
        assert code == 200
        kinds = {b["kind"]: b for b in data["backends"]}
        assert kinds["microsoft_free"]["unofficial"] is True
        assert all(not b["enabled"] for b in data["backends"])
        # 没启用后端翻译 -> 409 人话，不假装
        code, err = call(port, token, "POST", "/api/translate", {"text": "こんにちは"})
        assert_error(code, err, "no_backend_enabled")
        # 配置 openai_compatible 指向 mock + 存 key
        code, data = call(
            port,
            token,
            "POST",
            "/api/translate/backends",
            {
                "backends": [
                    {
                        "kind": "openai_compatible",
                        "enabled": True,
                        "base_url": mock.base,
                        "model": "mock-model",
                        "api_key": "sk-secret-123",
                        "priority": 10,
                    }
                ],
                "glossary": {"世界": "世界"},
            },
        )
        assert code == 200
        saved = {b["kind"]: b for b in data["backends"]}["openai_compatible"]
        assert saved["has_key"] is True and "api_key" not in saved
        assert "sk-secret-123" not in json.dumps(data)
        # P0-2：openai_compatible 支持术语表/上下文（能力字段透传）
        assert saved["supports_glossary"] is True and saved["supports_context"] is True
        # key 落库是密文
        import sqlite3

        conn = sqlite3.connect(tmp_path / "gg_agent.db")
        row = conn.execute(
            "SELECT encrypted_key FROM translate_backends WHERE kind='openai_compatible'"
        ).fetchone()
        assert row[0] and b"sk-secret-123" not in row[0]
        code, out = call(
            port, token, "POST", "/api/translate", {"text": "こんにちは、世界", "source_lang": "ja"}
        )
        assert code == 200 and out["translation"] == "你好，世界"
        assert mock.requests[0]["auth"] == "Bearer sk-secret-123"
        code, out2 = call(
            port, token, "POST", "/api/translate", {"text": "こんにちは、世界", "source_lang": "ja"}
        )
        assert out2["cached"] is True and len(mock.requests) == 1
        # P0-2：支持术语表/上下文的后端 ignored 为空数组（字段透传证明）
        assert out2["attempts"][0]["ignored"] == []
        code, st = call(port, token, "GET", "/api/translate/clipboard/status")
        assert code == 200 and "available" in st
    finally:
        server.shutdown()
        mock.close()


def test_free_backend_capability_flags_over_api(tmp_path):
    """P0-2：免费端点在 /api/translate/backends 显式声明能力为 False。

    ignored 的单元级行为（glossary/context 静默失效）已在
    test_builtin_translate.py 覆盖；此处验证能力字段经 API 透传。
    """
    server, token = make_server(0, workspace=Workspace(tmp_path), crypto=FakeCrypto())
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        code, data = call(port, token, "GET", "/api/translate/backends")
        assert code == 200
        kinds = {b["kind"]: b for b in data["backends"]}
        for free in ("microsoft_free", "google_free"):
            assert kinds[free]["supports_glossary"] is False
            assert kinds[free]["supports_context"] is False
            assert kinds[free]["unofficial"] is True
        assert kinds["openai_compatible"]["supports_glossary"] is True
    finally:
        server.shutdown()


def test_parallel_translate_requests_merge_context_without_loss(tmp_path):
    """#128 回归：并行翻译不得互相覆盖共享上下文（锁只护合并，网络在锁外）。

    mock 后端用 Barrier 强制两请求真重叠；第三句的 prompt 必须同时带上
    前两句原文，整表覆盖实现只会剩一句。
    """
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    prompts = []
    barrier = threading.Barrier(2)

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            prompt = body["messages"][-1]["content"]
            prompts.append(prompt)
            text = prompt.rsplit("待翻译文本：\n", 1)[-1]
            if text in ("甲句", "乙句"):
                barrier.wait(timeout=10)  # 两请求都到齐才回，强制重叠
                time.sleep(0.05)
            payload = json.dumps({"choices": [{"message": {"content": f"译-{text}"}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    mock = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    server, token = make_server(0, workspace=Workspace(tmp_path), crypto=FakeCrypto())
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        code, _ = call(
            port,
            token,
            "POST",
            "/api/translate/backends",
            {
                "backends": [
                    {
                        "kind": "openai_compatible",
                        "enabled": True,
                        "base_url": f"http://127.0.0.1:{mock.server_address[1]}/v1",
                        "model": "mock-model",
                        "priority": 10,
                    }
                ]
            },
        )
        assert code == 200
        results = {}

        def ask(text):
            results[text] = call(port, token, "POST", "/api/translate", {"text": text})

        threads = [threading.Thread(target=ask, args=(t,)) for t in ("甲句", "乙句")]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)
        assert results["甲句"][1]["translation"] == "译-甲句"
        assert results["乙句"][1]["translation"] == "译-乙句"
        code, out = call(port, token, "POST", "/api/translate", {"text": "丙句"})
        assert code == 200 and out["translation"] == "译-丙句"
        third_prompt = prompts[-1]
        assert "原文：甲句" in third_prompt and "原文：乙句" in third_prompt
    finally:
        server.shutdown()
        mock.shutdown()
