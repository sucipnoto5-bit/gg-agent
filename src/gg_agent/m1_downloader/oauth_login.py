"""自带本地回调的 OAuth 登录（Google Drive / OneDrive / Dropbox）。

不走任何第三方换票工具：自己在 127.0.0.1 起临时回调服务，用 PKCE 生成授权链接，
在系统浏览器里打开对应网盘的官方授权页；用户同意后浏览器跳回本地回调，
我们自己用授权码调用官方 token 接口换 refresh_token，再回填给 OpenList。
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import http.server
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

OAUTH_SPECS: dict[str, dict] = {
    "gdrive": {
        "label": "官方网页授权（推荐）",
        "hint": "打开 Google 官方授权页，授权完成后自动本地回调并换回 refresh_token",
        "authorize": "https://accounts.google.com/o/oauth2/v2/auth",
        "token": "https://oauth2.googleapis.com/token",
        "scope": "https://www.googleapis.com/auth/drive",
        "extra_auth": {"access_type": "offline", "prompt": "consent"},
        "needs_secret": True,
        "client_help": "在 Google Cloud Console 创建「桌面应用」OAuth 客户端，"
        "把 Client ID 和 Client Secret 填进来",
    },
    "onedrive": {
        "label": "官方网页授权（推荐）",
        "hint": "打开微软官方授权页，授权完成后自动本地回调并换回 refresh_token",
        "authorize": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        "token": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
        "scope": "offline_access Files.ReadWrite.All User.Read",
        "extra_auth": {"response_mode": "query"},
        "needs_secret": False,
        "client_help": "在 Azure 应用注册创建应用（移动和桌面应用程序，"
        "重定向 URI 填 http://localhost），把 Application (client) ID 填进来",
    },
    "dropbox": {
        "label": "官方网页授权（推荐）",
        "hint": "打开 Dropbox 官方授权页，授权完成后自动本地回调并换回 refresh_token",
        "authorize": "https://www.dropbox.com/oauth2/authorize",
        "token": "https://api.dropboxapi.com/oauth2/token",
        "scope": "",
        "extra_auth": {"token_access_type": "offline"},
        "needs_secret": False,
        "client_help": "在 Dropbox App Console 创建应用（Scoped access），"
        "把 App key 填进来；Redirect URI 填下方回调地址",
    },
}

SESSION_TIMEOUT = 300.0
# 流程收尾后回调服务的宽限期：给迟到的重复回调留出被 accept 并答完的时间
SERVER_GRACE_SECONDS = 1.0


class OAuthLoginError(RuntimeError):
    pass


class _CallbackServer(http.server.ThreadingHTTPServer):
    """本地 OAuth 回调服务：禁用端口复用避免 Windows 上抢占已占用的端口。"""

    allow_reuse_address = False
    daemon_threads = True

    def serve_forever(self, poll_interval: float = 0.5) -> None:
        self._serving = True
        try:
            super().serve_forever(poll_interval)
        finally:
            self._serving = False


def _bind_callback_server(handler, preferred: int = 53682) -> _CallbackServer:
    """构造时就真正占住端口，消除「先测端口、后绑定」的 TOCTOU 竞态。

    固定端口方便 Dropbox 这类要求精确登记回调地址的服务商；被占用再退回随机端口。
    """
    for port in (preferred, 0):
        try:
            return _CallbackServer(("127.0.0.1", port), handler)
        except OSError:
            continue
    raise OAuthLoginError("无法绑定本地 OAuth 回调端口，请稍后重试")


def _pkce_pair() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(os.urandom(48)).decode().rstrip("=")
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    return verifier, challenge


def _http_post_form(url: str, data: dict, timeout: float = 30.0) -> dict:
    body = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")[:400]
        raise OAuthLoginError(f"换 token 失败（HTTP {e.code}）：{raw}") from e
    except urllib.error.URLError as e:
        raise OAuthLoginError(f"换 token 网络失败：{e.reason}") from e


class OAuthLoginSession:
    """本地回调 + PKCE 的 OAuth 授权会话。"""

    def __init__(self, provider: str, apply_cb, client_id: str, client_secret: str = ""):
        spec = OAUTH_SPECS.get(provider)
        if not spec:
            raise OAuthLoginError(f"不支持 OAuth 授权的网盘：{provider}")
        self.provider = provider
        self.spec = spec
        self.apply_cb = apply_cb
        self.client_id = (client_id or "").strip()
        self.client_secret = (client_secret or "").strip()
        if not self.client_id:
            raise OAuthLoginError("请先填写 Client ID（在官方开发者后台创建应用后获取）")
        self.id = os.urandom(8).hex()
        self.state = "starting"
        self.message = ""
        self.account: dict = {}
        self.created_at = time.time()
        self._cancelled = False
        self._lock = threading.Lock()
        self._verifier, self._challenge = _pkce_pair()
        self._state_token = secrets.token_urlsafe(16)
        # 构造期即绑定回调端口：先暴露 redirect_uri 再绑定会让并发发起的
        # 两个授权会话（或占用 53682 的其它进程）互相顶掉端口。
        self._server = _bind_callback_server(self._make_handler())
        self.port = int(self._server.server_address[1])
        self.redirect_uri = f"http://127.0.0.1:{self.port}/callback"
        # 回调结果由 HTTP 线程写入、授权线程消费；只接受首个合法回调，
        # 杜绝并发回调互相覆盖 code/error 或 state 伪造请求污染成功状态。
        self._result: dict | None = None
        self._callback_seen = False
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"oauth-{provider}")

    # ---- 对外接口（与 WebLoginSession 对齐）----
    def start(self) -> None:
        if self._cancelled or self._server is None:
            return
        threading.Thread(target=self._server.serve_forever, daemon=True, name="oauth-cb").start()
        self._thread.start()

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "session": self.id,
                "provider": self.provider,
                "state": self.state,
                "message": self.message,
                "account": self.account,
                "redirectUri": self.redirect_uri,
            }

    def cancel(self) -> None:
        self._cancelled = True
        with self._lock:
            if self.state in ("starting", "waiting"):
                self.state = "cancelled"
                self.message = "已取消授权"
        self._done.set()
        self._stop_server()

    def _record_callback(self, outcome: dict) -> bool:
        """记录首个合法回调结果；返回本次回调是否被采纳。"""
        with self._lock:
            if self._callback_seen or self._cancelled:
                return False
            self._callback_seen = True
            self._result = outcome
        self._done.set()
        return True

    # ---- 内部 ----
    def _set(self, state: str, message: str = "", account: dict | None = None) -> None:
        with self._lock:
            # 已取消的会话不能被迟到的回调/换票结果翻回 confirmed
            if self._cancelled and state != "cancelled":
                return
            self.state = state
            self.message = message
            if account is not None:
                self.account = account

    def _stop_server(self, grace: float = 0.0) -> None:
        """关掉本地回调服务。

        grace>0 时先留一个宽限期再关：流程刚结束就关端口的话，紧跟着的迟到
        回调（浏览器刷新、测试的重放）可能撞上关闭中的 socket，拿到连接被重置
        而不是「授权未完成」页。宽限期里 accept 循环照常工作，把在途请求答完。
        取消走 grace=0，立即关。
        """
        srv = self._server
        self._server = None
        if srv is None:
            return
        if grace > 0:
            time.sleep(grace)
        if getattr(srv, "_serving", False):
            with contextlib.suppress(Exception):
                srv.shutdown()
        with contextlib.suppress(Exception):
            srv.server_close()

    def _build_auth_url(self) -> str:
        spec = self.spec
        params = {
            "client_id": self.client_id,
            "response_type": "code",
            "redirect_uri": self.redirect_uri,
            "scope": spec.get("scope") or "",
            "state": self._state_token,
            "code_challenge": self._challenge,
            "code_challenge_method": "S256",
            **{k: str(v) for k, v in (spec.get("extra_auth") or {}).items()},
        }
        if not params["scope"]:
            params.pop("scope")
        return spec["authorize"] + "?" + urllib.parse.urlencode(params)

    def _make_handler(self):
        session = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path not in ("/callback", "/"):
                    self.send_response(404)
                    self.end_headers()
                    return
                q = urllib.parse.parse_qs(parsed.query)
                err = (q.get("error") or [""])[0]
                desc = (q.get("error_description") or [""])[0]
                st = (q.get("state") or [""])[0]
                code = (q.get("code") or [""])[0]
                if not secrets.compare_digest(st, session._state_token):
                    # 伪造/串台回调直接忽略，不能让它提前终结正在进行的授权
                    outcome = None
                elif err:
                    outcome = {"error": f"授权被拒绝：{err} {desc}".strip()}
                elif code:
                    outcome = {"code": code}
                else:
                    outcome = {"error": "回调里没有拿到授权码 code"}
                accepted = bool(outcome and session._record_callback(outcome))
                ok = accepted and bool(outcome.get("code"))
                html = (
                    "<html><meta charset='utf-8'><body style='font-family:sans-serif;padding:40px'>"
                    + (
                        "<h2>授权完成，可以关闭此页面回到 GG-Agent</h2>"
                        if ok
                        else "<h2>授权未完成，请回到 GG-Agent 查看原因</h2>"
                    )
                    + "</body></html>"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                with contextlib.suppress(Exception):
                    self.wfile.write(html)

            def log_message(self, *args):
                pass

        return Handler

    def _exchange_code(self, code: str) -> str:
        spec = self.spec
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.redirect_uri,
            "client_id": self.client_id,
            "code_verifier": self._verifier,
        }
        if self.client_secret:
            data["client_secret"] = self.client_secret
        elif spec.get("needs_secret"):
            raise OAuthLoginError("该网盘要求 Client Secret，请补填后再授权")
        tok = _http_post_form(spec["token"], data)
        if not isinstance(tok, dict):
            raise OAuthLoginError("token 接口返回格式异常")
        rt = str(tok.get("refresh_token") or "").strip()
        if not rt:
            # 个别服务商二次授权不返回 refresh_token，给出可读原因
            if tok.get("error"):
                desc = str(tok.get("error_description") or "")
                raise OAuthLoginError(f"换 token 失败：{tok.get('error')} {desc}".strip())
            raise OAuthLoginError(
                "token 接口没有返回 refresh_token"
                "（Google 需确认 prompt=consent，Dropbox 需 token_access_type=offline）"
            )
        return rt

    def _run(self) -> None:
        try:
            auth_url = self._build_auth_url()
            self._set(
                "waiting",
                "已打开浏览器官方授权页，请登录并同意授权；完成后会自动本地回调",
            )
            with contextlib.suppress(Exception):
                webbrowser.open(auth_url)
            deadline = time.monotonic() + SESSION_TIMEOUT
            while time.monotonic() < deadline and not self._cancelled:
                self._done.wait(min(0.4, max(0.0, deadline - time.monotonic())))
                with self._lock:
                    outcome = self._result
                    self._result = None
                    self._done.clear()
                if not outcome:
                    continue
                if self._cancelled:
                    return
                code = outcome.get("code")
                if not code:
                    self._set("failed", str(outcome.get("error") or "回调里没有拿到授权码 code"))
                    return
                try:
                    rt = self._exchange_code(code)
                    account = self.apply_cb(self.provider, {"refresh_token": rt}) or {}
                except Exception as e:
                    self._set("failed", f"授权回调处理失败：{e}")
                    return
                self._set(
                    "confirmed",
                    "授权成功，已通过本地回调换回 refresh_token 并校验登录态",
                    account if isinstance(account, dict) else {},
                )
                return
            if not self._cancelled:
                self._set("expired", "等待官方授权超时，请重试")
        except OAuthLoginError as e:
            if not self._cancelled:
                self._set("failed", str(e))
        except Exception as e:  # pragma: no cover
            if not self._cancelled:
                self._set("failed", f"授权流程异常：{e}")
        finally:
            self._stop_server(grace=SERVER_GRACE_SECONDS)
