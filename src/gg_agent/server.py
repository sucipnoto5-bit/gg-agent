"""侧车 HTTP 服务（ADR-0002：本地 HTTP）。标准库实现，不引 FastAPI。

理由：骨架期接口少，标准库够用且免 uv.lock 冲突；接口面稳定后再评估框架。
只绑 127.0.0.1，token 握手（X-GG-Token），token 由启动方经环境变量传入。
Tauri spawn 那半边待 Windows 真机。
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from gg_agent import __version__

# SSE 订阅者：每个连接一个队列；publish_event 广播进度事件
_SUBSCRIBERS: set[queue.Queue] = set()


def publish_event(kind: str, data: dict) -> None:
    """广播进度事件（下载/解压/翻译）给所有 SSE 订阅者；无订阅者时静默丢弃。"""
    for q in list(_SUBSCRIBERS):
        with contextlib.suppress(queue.Full):  # 慢订阅者丢事件，绝不堵住发布方
            q.put_nowait({"kind": kind, "data": data})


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

        def _sse_stream(self) -> None:
            """SSE 进度流：token 校验后持续推送事件直到客户端断开。"""
            q: queue.Queue = queue.Queue(maxsize=256)
            _SUBSCRIBERS.add(q)
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
                while True:
                    try:
                        evt = q.get(timeout=15)
                        body = json.dumps(evt, ensure_ascii=False)
                        self.wfile.write(f"data: {body}\n\n".encode())
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")  # 心跳防断链
                        self.wfile.flush()
            except (ConnectionError, BrokenPipeError, OSError):
                pass
            finally:
                _SUBSCRIBERS.discard(q)

        def do_GET(self):  # noqa: N802
            if not secrets.compare_digest(self.headers.get("X-GG-Token") or "", token):
                return self._send(401, {"error": "unauthorized"})
            if self.path == "/health":
                return self._send(200, {"ok": True, "version": __version__})
            if self.path == "/version":
                return self._send(200, {"version": __version__})
            if self.path == "/events":
                return self._sse_stream()
            return self._send(404, {"error": "not found"})

    return ThreadingHTTPServer(("127.0.0.1", port), Handler), token


def main() -> int:
    server, _ = make_server(port=int(os.environ.get("GG_AGENT_PORT", "0")))
    print(f"GG_AGENT_PORT={server.server_address[1]}", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
