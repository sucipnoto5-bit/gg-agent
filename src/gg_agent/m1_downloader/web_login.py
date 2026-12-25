"""网页登录 + 自动回调：拉起本机浏览器登录网盘官网，从浏览器里自动取回登录态。

思路：不逆向各家扫码接口，而是开一个独立的浏览器资料目录，让用户在熟悉的
官网页面里完成登录（扫码/短信/账号密码都行），后台用 DevTools 协议轮询
Cookie / localStorage，拿到登录凭证后自动回填到引擎或 OpenList，并关掉浏览器。
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

# 每个网盘的网页登录入口与「登录成功」的判定条件。
WEB_LOGIN_SPECS: dict[str, dict] = {
    "baidu": {
        "label": "网页登录（推荐）",
        "hint": "打开百度网盘官网，扫码或账号登录后自动回传登录态",
        "url": "https://pan.baidu.com/",
        "kind": "cookie",
        "cookie_domains": ["baidu.com"],
        "need_all": ["BDUSS"],
        "apply": "token",
    },
    "quark": {
        "label": "网页登录（推荐）",
        "hint": "打开夸克网盘官网，登录后自动回传 Cookie",
        "url": "https://pan.quark.cn/",
        "kind": "cookie",
        "cookie_domains": ["quark.cn"],
        "need_any": [["__puus", "__pus"]],
        "apply": "token",
    },
    "pan123": {
        "label": "网页登录（推荐）",
        "hint": "打开 123 云盘官网，登录后自动回传 authorToken",
        "url": "https://www.123pan.com/",
        "kind": "storage",
        "cookie_domains": ["123pan.com"],
        "apply": "token123",
    },
    "uc": {
        "label": "网页登录（推荐）",
        "hint": "打开 UC 网盘网页版，登录后自动回传 Cookie",
        "url": "https://drive.uc.cn/",
        "kind": "cookie",
        "cookie_domains": ["uc.cn"],
        "need_any": [["__puus", "__pus"]],
        "apply": "form",
    },
    "115": {
        "label": "网页登录（推荐）",
        "hint": "打开 115 官网登录页（115生活与115网盘同一账号体系），"
        "扫码或账号登录后自动回传 Cookie",
        "url": "https://115.com/?mode=at",
        "kind": "cookie",
        "cookie_domains": ["115.com"],
        "need_all": ["UID", "CID", "SEID"],
        "apply": "form",
    },
    "aliyun": {
        "label": "网页登录（推荐）",
        "hint": "打开阿里云盘网页版，登录后自动取回 refresh_token",
        "url": "https://www.alipan.com/",
        "kind": "storage",
        "apply": "aliyun",
    },
}

SESSION_TIMEOUT = 300.0


class WebLoginError(RuntimeError):
    pass


# ----------------------------------------------------------------------
# 极简 WebSocket / CDP 客户端（只依赖标准库，避免额外打包体积）
# ----------------------------------------------------------------------
class _WS:
    def __init__(self, url: str, timeout: float = 10.0):
        p = urllib.parse.urlparse(url)
        host = p.hostname or "127.0.0.1"
        port = p.port or 80
        path = p.path or "/"
        if p.query:
            path += "?" + p.query
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise WebLoginError("DevTools WebSocket 握手失败")
            buf += chunk
        head, self._buf = buf.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise WebLoginError(f"DevTools WebSocket 握手被拒：{head[:80]!r}")

    def _send_frame(self, opcode: int, data: bytes) -> None:
        header = bytearray([0x80 | opcode])
        n = len(data)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", n)
        mask = os.urandom(4)
        header += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.sock.sendall(bytes(header) + masked)

    def send_text(self, text: str) -> None:
        self._send_frame(1, text.encode("utf-8"))

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise WebLoginError("DevTools 连接已关闭")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def recv_text(self, timeout: float = 10.0) -> str:
        self.sock.settimeout(timeout)
        while True:
            b1, b2 = self._read_exact(2)
            opcode = b1 & 0x0F
            ln = b2 & 0x7F
            if ln == 126:
                ln = struct.unpack(">H", self._read_exact(2))[0]
            elif ln == 127:
                ln = struct.unpack(">Q", self._read_exact(8))[0]
            masked = bool(b2 & 0x80)
            mask = self._read_exact(4) if masked else None
            payload = self._read_exact(ln)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 9:  # ping -> pong
                self._send_frame(10, payload)
                continue
            if opcode == 8:
                raise WebLoginError("DevTools 连接已关闭")
            if opcode in (1, 2):
                return payload.decode("utf-8", "replace")

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.sock.close()


class _CDP:
    def __init__(self, ws_url: str, timeout: float = 10.0):
        self.ws = _WS(ws_url, timeout)
        self._id = 0

    def call(self, method: str, params: dict | None = None, timeout: float = 10.0) -> dict:
        self._id += 1
        mid = self._id
        self.ws.send_text(json.dumps({"id": mid, "method": method, "params": params or {}}))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            msg = json.loads(self.ws.recv_text(timeout=max(1.0, deadline - time.monotonic())))
            if msg.get("id") == mid:
                if "error" in msg:
                    raise WebLoginError(str(msg["error"].get("message") or msg["error"]))
                return msg.get("result") or {}
        raise WebLoginError(f"DevTools 调用超时：{method}")

    def close(self) -> None:
        self.ws.close()


_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_json(url: str, timeout: float = 2.0) -> dict:
    # 本机 DevTools 端口同样不能走系统代理
    with _LOCAL_OPENER.open(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def find_browser() -> str | None:
    env = os.environ.get("GG_AGENT_BROWSER_EXE", "").strip()
    cands = [
        env,
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
    ]
    for c in cands:
        if c and Path(c).is_file():
            return c
    return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _cookie_matches(domain: str, targets: list[str]) -> bool:
    d = domain.lstrip(".").lower()
    return any(d == t or d.endswith("." + t) for t in targets)


def _build_cookie_header(cookies: list[dict], domains: list[str]) -> str:
    picked: dict[str, str] = {}
    for c in cookies:
        if not _cookie_matches(str(c.get("domain") or ""), domains):
            continue
        name = str(c.get("name") or "")
        if not name:
            continue
        picked[name] = str(c.get("value") or "")
    return "; ".join(f"{k}={v}" for k, v in picked.items())


_JS_DUMP_STORAGE = """(() => {
  try {
    const out = {};
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i);
      out[k] = localStorage.getItem(k);
    }
    out["__cookie__"] = document.cookie || "";
    return JSON.stringify(out);
  } catch (e) { return "{}"; }
})()"""


def _search_refresh_token(obj) -> str:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() == "refresh_token" and isinstance(v, str) and len(v) >= 16:
                return v
        for v in obj.values():
            found = _search_refresh_token(v)
            if found:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = _search_refresh_token(v)
            if found:
                return found
    return ""


def _extract_from_storage(dump: dict, provider: str) -> dict:
    if provider == "aliyun":
        for v in dump.values():
            if not isinstance(v, str) or not v:
                continue
            with contextlib.suppress(Exception):
                found = _search_refresh_token(json.loads(v))
                if found:
                    return {"refresh_token": found}
            # 有些字段直接存 refresh_token 字符串
            if len(v) >= 40 and v.isprintable() and v.startswith("ey"):
                return {"refresh_token": v}
        return {}
    if provider == "pan123":
        for k, v in dump.items():
            if not isinstance(v, str) or not v:
                continue
            if "token" in k.lower() and len(v) >= 16:
                return {"token": v}
        for v in dump.values():
            if isinstance(v, str) and len(v) > 40 and v.count(".") == 2 and v.startswith("ey"):
                return {"token": v}
        return {}
    return {}


def _credential_from_browser(spec: dict, provider: str, cookies: list[dict], storage: dict) -> dict:
    kind = spec.get("kind")
    if kind == "cookie":
        domains = spec.get("cookie_domains") or []
        names = {
            str(c.get("name") or "")
            for c in cookies
            if _cookie_matches(str(c.get("domain") or ""), domains)
        }
        for req in spec.get("need_all") or []:
            if req not in names:
                return {}
        for group in spec.get("need_any") or []:
            if not any(n in names for n in group):
                return {}
        header = _build_cookie_header(cookies, domains)
        if not header:
            return {}
        return {"cookie": header, "token": header}
    if kind == "storage":
        return _extract_from_storage(storage, provider)
    return {}


def _eval_on_page(port: int, preferred_urls: list[str], js: str, timeout: float = 8.0):
    ws = _pick_page_ws(port, preferred_urls)
    if not ws:
        return None
    cdp = _CDP(ws, timeout=timeout)
    try:
        r = cdp.call(
            "Runtime.evaluate",
            {"expression": js, "returnByValue": True, "awaitPromise": True},
            timeout=timeout,
        )
        return (r.get("result") or {}).get("value")
    finally:
        cdp.close()


def _real_click(
    port: int, preferred_urls: list[str], js_find_rect: str, timeout: float = 8.0
) -> bool:
    """用 CDP 发真实鼠标点击（带用户手势，window.open 弹窗才不会被拦）。"""
    ws = _pick_page_ws(port, preferred_urls)
    if not ws:
        return False
    cdp = _CDP(ws, timeout=timeout)
    try:
        r = cdp.call(
            "Runtime.evaluate",
            {"expression": js_find_rect, "returnByValue": True},
            timeout=timeout,
        )
        raw = (r.get("result") or {}).get("value")
        if not raw:
            return False
        rect = json.loads(raw)
        x, y = float(rect["x"]), float(rect["y"])
        for typ in ("mouseMoved", "mousePressed", "mouseReleased"):
            params = {"type": typ, "x": x, "y": y, "button": "left", "clickCount": 1}
            cdp.call("Input.dispatchMouseEvent", params, timeout=timeout)
            time.sleep(0.08)
        return True
    except Exception:
        return False
    finally:
        cdp.close()


_JS_SELECT_DRIVER_OPEN = """(() => {
  const el = document.querySelector('.driver-select .ant-select-selector');
  if (!el) return '';
  const r = el.getBoundingClientRect();
  return JSON.stringify({x: r.left + r.width / 2, y: r.top + r.height / 2});
})()"""

_JS_SELECT_DRIVER_FILTER = """(() => {
  const inp = document.querySelector('.driver-select input');
  if (!inp) return false;
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
  setter.call(inp, %s);
  inp.dispatchEvent(new Event('input', {bubbles: true}));
  return true;
})()"""

_JS_OPTION_RECT = """(() => {
  const opts = Array.from(document.querySelectorAll('.ant-select-item-option'));
  const hit = opts.find(e => (e.innerText || '').indexOf(%s) >= 0) || opts[0];
  if (!hit) return '';
  const r = hit.getBoundingClientRect();
  return JSON.stringify({x: r.left + r.width / 2, y: r.top + r.height / 2});
})()"""

_JS_DISMISS_BANNER_AND_SCROLL = r"""(() => {
  const btns = Array.from(document.querySelectorAll('button'));
  const ok = btns.find(b => (b.innerText || '').trim() === '我知道了');
  if (ok) ok.click();
  const target = btns.find(b => {
    const t = (b.innerText || '').replace(/\s+/g, ' ').trim();
    return t === '获取 Token' || t.indexOf('获取 Token') === 0 || t.indexOf('获取Token') === 0;
  });
  if (target) target.scrollIntoView({block: 'center'});
  return !!target;
})()"""

_JS_GET_TOKEN_RECT = r"""(() => {
  const btns = Array.from(document.querySelectorAll('button'));
  const hit = btns.find(b => {
    const t = (b.innerText || '').replace(/\s+/g, ' ').trim();
    return t === '获取 Token' || t.indexOf('获取 Token') === 0 || t.indexOf('获取Token') === 0;
  });
  if (!hit) return '';
  const r = hit.getBoundingClientRect();
  return JSON.stringify({x: r.left + r.width / 2, y: r.top + r.height / 2});
})()"""

_JS_READ_OAUTH_TOKENS = """(() => {
  const tas = Array.from(document.querySelectorAll('textarea'));
  const vals = tas.map(t => (t.value || '').trim());
  return JSON.stringify(vals);
})()"""


def _pick_page_ws(port: int, preferred_urls: list[str]) -> str:
    try:
        targets = _http_json(f"http://127.0.0.1:{port}/json/list", timeout=2)
    except Exception:
        return ""
    pages = [t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
    for t in pages:
        u = str(t.get("url") or "")
        if any(x in u for x in preferred_urls):
            return str(t["webSocketDebuggerUrl"])
    for t in pages:
        if str(t.get("url") or "").startswith(("http://", "https://")):
            return str(t["webSocketDebuggerUrl"])
    return ""


class WebLoginSession:
    def __init__(self, provider: str, apply_cb):
        spec = WEB_LOGIN_SPECS[provider]
        self.provider = provider
        self.spec = spec
        self.apply_cb = apply_cb
        self.id = os.urandom(8).hex()
        self.state = "starting"
        self.message = ""
        self.account: dict = {}
        self.created_at = time.time()
        self._cancelled = False
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._profile = ""
        self._tmpdir: tempfile.TemporaryDirectory | None = None
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"weblogin-{provider}")

    # ---- 对外接口 ----
    def start(self) -> None:
        self._thread.start()

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "session": self.id,
                "provider": self.provider,
                "state": self.state,
                "message": self.message,
                "account": self.account,
            }

    def cancel(self) -> None:
        self._cancelled = True
        with self._lock:
            if self.state in ("starting", "waiting"):
                self.state = "cancelled"
                self.message = "已取消网页登录"
        self._cleanup()

    # ---- 内部 ----
    def _set(self, state: str, message: str = "", account: dict | None = None) -> None:
        with self._lock:
            self.state = state
            self.message = message
            if account is not None:
                self.account = account

    def _cleanup(self) -> None:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            # 先优雅关闭让浏览器写出配置并释放 profile 文件锁，未退出再收进程树。
            with contextlib.suppress(Exception):
                proc.terminate()
            with contextlib.suppress(Exception):
                proc.wait(timeout=4)
            if proc.poll() is None and sys.platform == "win32":
                # Edge/Chrome 会拉起一串子进程，必须连同进程树一起收掉，否则会留在后台
                with contextlib.suppress(Exception):
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=8,
                        check=False,
                    )
            if proc.poll() is None:
                with contextlib.suppress(Exception):
                    proc.kill()
        tmpdir = self._tmpdir
        self._tmpdir = None
        if tmpdir is not None:
            # 临时 profile 含登录 Cookie，清进隔离区反而留凭证残留；用标准库临时目录自清理。
            with contextlib.suppress(Exception):
                tmpdir.cleanup()

    def _launch(self) -> int:
        exe = find_browser()
        if not exe:
            raise WebLoginError("未找到可用的浏览器（Edge / Chrome），请安装后重试")
        port = _free_port()
        self._tmpdir = tempfile.TemporaryDirectory(prefix="gg-weblogin-")
        self._profile = self._tmpdir.name
        args = [
            exe,
            f"--remote-debugging-port={port}",
            f"--user-data-dir={self._profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-sync",
            "--disable-extensions",
            "--no-service-autorun",
            "--disable-background-networking",
            "--disable-features=msEdgeFirstRunExperience,msEdgeSyncPromo,EdgeSyncPromo,Translate",
            "--window-size=1220,960",
            str(self.spec["url"]),
        ]
        kwargs: dict = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        self._proc = subprocess.Popen(
            args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs
        )
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            if self._cancelled:
                raise WebLoginError("已取消")
            if self._proc.poll() is not None:
                raise WebLoginError(f"浏览器启动后退出（code={self._proc.returncode}）")
            try:
                info = _http_json(f"http://127.0.0.1:{port}/json/version", timeout=1.5)
                if info.get("webSocketDebuggerUrl"):
                    return port
            except Exception:
                time.sleep(0.35)
        raise WebLoginError("等待浏览器调试端口超时")

    def _prepare_oauth_tool(self, port: int) -> None:
        """自动在 OpenList 授权页选好网盘并点「获取 Token」，之后用户只需完成授权。"""
        urls = ["api.oplist.org"]
        flt = str(self.spec.get("filter") or "")

        def wait_js(js: str, timeout: float = 12.0) -> bool:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline and not self._cancelled:
                if _eval_on_page(port, urls, js):
                    return True
                time.sleep(0.5)
            return False

        # 等页面渲染出网盘下拉框
        if not wait_js("!!document.querySelector('.driver-select')"):
            return
        if not _real_click(port, urls, _JS_SELECT_DRIVER_OPEN):
            return
        time.sleep(0.5)
        wait_js("document.querySelectorAll('.ant-select-item-option').length > 0", 6)
        _eval_on_page(port, urls, _JS_SELECT_DRIVER_FILTER % json.dumps(flt))
        time.sleep(0.8)
        # 等过滤后的选项出现再点
        wait_js(
            "Array.from(document.querySelectorAll('.ant-select-item-option')).some("
            f"e => (e.innerText || '').indexOf({json.dumps(flt)}) >= 0)",
            6,
        )
        opt_js = _JS_OPTION_RECT % json.dumps(flt)
        if not _real_click(port, urls, opt_js):
            return
        time.sleep(0.7)
        # 打开「使用 OpenList 提供的参数」（Dropbox/Google 这类不支持内置参数的不做自动）
        _eval_on_page(
            port,
            urls,
            "(() => { const e = document.querySelector('.ant-switch'); "
            "if (e && !e.disabled && e.getAttribute('aria-checked') === 'false') e.click(); "
            "return true; })()",
        )
        time.sleep(0.6)
        if not wait_js(
            "Array.from(document.querySelectorAll('button')).some("
            "b => (b.innerText || '').replace(/\\s+/g, ' ').trim().indexOf('获取 Token') === 0)"
        ):
            return
        # 按钮在首屏下方，先滚动到可见再真实点击（带用户手势，弹窗不被拦）
        _eval_on_page(port, urls, _JS_DISMISS_BANNER_AND_SCROLL)
        time.sleep(0.6)
        for _ in range(3):
            _real_click(port, urls, _JS_GET_TOKEN_RECT)
            time.sleep(1.5)
            try:
                targets = _http_json(f"http://127.0.0.1:{port}/json/list", timeout=2)
            except Exception:
                targets = []
            pages = [str(t.get("url") or "") for t in targets if t.get("type") == "page"]
            # 已经跳去网盘授权页（或已在新窗口打开）就算成功
            if pages and not all("api.oplist.org" in u for u in pages):
                return
            _eval_on_page(port, urls, _JS_DISMISS_BANNER_AND_SCROLL)
            time.sleep(0.4)

    def _read_oauth_refresh_token(self, port: int) -> str:
        raw = _eval_on_page(port, ["api.oplist.org"], _JS_READ_OAUTH_TOKENS)
        if not raw:
            return ""
        try:
            vals = json.loads(raw)
        except Exception:
            return ""
        if not isinstance(vals, list):
            return ""
        # 授权页有「访问令牌」「刷新令牌」两个框：第二个是 refresh_token
        if len(vals) >= 2 and isinstance(vals[1], str) and len(vals[1]) >= 16:
            return vals[1]
        return ""

    def _run(self) -> None:
        try:
            port = self._launch()
            self._set(
                "waiting",
                "已打开浏览器，请在弹出的网页中完成登录（扫码/账号密码均可），登录成功后会自动回传",
            )
            browser_ws = _http_json(f"http://127.0.0.1:{port}/json/version", timeout=3).get(
                "webSocketDebuggerUrl"
            )
            browser_cdp = _CDP(str(browser_ws), timeout=8) if browser_ws else None
            last_err = ""
            if self.spec.get("kind") == "oauth_tool":
                self._set(
                    "waiting",
                    "已打开授权页面，请在浏览器里完成网盘登录/授权，完成后会自动回传",
                )
                self._prepare_oauth_tool(port)
            deadline = time.monotonic() + SESSION_TIMEOUT
            while time.monotonic() < deadline and not self._cancelled:
                time.sleep(1.5)
                if self._cancelled:
                    break
                try:
                    if self.spec.get("kind") == "oauth_tool":
                        rt = self._read_oauth_refresh_token(port)
                        if rt:
                            try:
                                account = self.apply_cb(self.provider, {"refresh_token": rt}) or {}
                            except Exception as e:
                                last_err = str(e)
                                continue
                            self._set(
                                "confirmed",
                                "授权成功，已自动回传 refresh_token 并校验登录态",
                                account if isinstance(account, dict) else {},
                            )
                            break
                        continue
                    cookies: list[dict] = []
                    if browser_cdp is not None:
                        try:
                            cookies = (browser_cdp.call("Storage.getCookies", timeout=6) or {}).get(
                                "cookies"
                            ) or []
                        except Exception:
                            page_ws = _pick_page_ws(port, [self.spec["url"]])
                            if page_ws:
                                page_cdp = _CDP(page_ws, timeout=6)
                                try:
                                    cookies = (
                                        page_cdp.call("Network.getAllCookies", timeout=6) or {}
                                    ).get("cookies") or []
                                finally:
                                    page_cdp.close()
                    storage: dict = {}
                    if self.spec.get("kind") == "storage":
                        page_ws = _pick_page_ws(port, [self.spec["url"]])
                        if page_ws:
                            page_cdp = _CDP(page_ws, timeout=6)
                            try:
                                r = page_cdp.call(
                                    "Runtime.evaluate",
                                    {
                                        "expression": _JS_DUMP_STORAGE,
                                        "returnByValue": True,
                                        "awaitPromise": True,
                                    },
                                    timeout=6,
                                )
                                raw = ((r.get("result") or {}).get("value")) or "{}"
                                with contextlib.suppress(Exception):
                                    storage = json.loads(raw)
                            finally:
                                page_cdp.close()
                    cred = _credential_from_browser(self.spec, self.provider, cookies, storage)
                    if cred:
                        try:
                            account = self.apply_cb(self.provider, cred) or {}
                        except Exception as e:
                            last_err = str(e)
                            continue
                        self._set(
                            "confirmed",
                            "登录成功，已自动回传并校验登录态",
                            account if isinstance(account, dict) else {},
                        )
                        break
                except Exception as e:
                    last_err = str(e)
            else:
                if not self._cancelled:
                    self._set(
                        "expired",
                        f"等待网页登录超时{('：' + last_err) if last_err else ''}",
                    )
            with self._lock:
                if self._cancelled and self.state not in ("confirmed",):
                    self.state = "cancelled"
            if self.state == "confirmed":
                # 给页面一点时间落 Cookie，再关浏览器
                time.sleep(0.8)
            if browser_cdp is not None:
                browser_cdp.close()
        except WebLoginError as e:
            if not self._cancelled:
                self._set("failed", str(e))
        except Exception as e:  # pragma: no cover - 兜底
            if not self._cancelled:
                self._set("failed", f"网页登录异常：{e}")
        finally:
            self._cleanup()
