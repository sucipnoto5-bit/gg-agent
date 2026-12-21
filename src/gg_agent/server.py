"""侧车 HTTP 服务（ADR-0002：本地 HTTP）。标准库实现，不引 FastAPI。

理由：骨架期接口少，标准库够用且免 uv.lock 冲突；接口面稳定后再评估框架。
只绑 127.0.0.1，token 握手（X-GG-Token），token 由启动方经环境变量传入。
Tauri spawn 那半边待 Windows 真机。
"""

from __future__ import annotations

import json
import os
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from gg_agent import __version__


def make_server(port: int = 0, token: str | None = None) -> tuple[ThreadingHTTPServer, str]:
    """建服务，返回 (server, token)。port=0 随机端口，避免冲突。"""
    token = token or os.environ.get("GG_AGENT_TOKEN") or secrets.token_hex(16)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # 不往 stderr 打请求行，避免日志带敏感路径
            pass

        def _send(self, code: int, obj: dict) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            if not secrets.compare_digest(self.headers.get("X-GG-Token") or "", token):
                return self._send(401, {"error": "unauthorized"})
            if self.path == "/health":
                return self._send(200, {"ok": True, "version": __version__})
            if self.path == "/version":
                return self._send(200, {"version": __version__})
            return self._send(404, {"error": "not found"})

    return ThreadingHTTPServer(("127.0.0.1", port), Handler), token


def main() -> int:
    server, _ = make_server(port=int(os.environ.get("GG_AGENT_PORT", "0")))
    print(f"GG_AGENT_PORT={server.server_address[1]}", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
