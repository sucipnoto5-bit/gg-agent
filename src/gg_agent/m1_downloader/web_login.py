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
    "tianyi": {
        "label": "网页登录（推荐）",
        "hint": "打开天翼云盘官网，用账号密码登录后自动回传并校验登录态",
        "url": "https://cloud.189.cn/web/login.html",
        "kind": "form_fields",
        "cookie_hosts": ["189.cn"],
        "success_url_contains": [
            "cloud.189.cn/web/main",
            "cloud.189.cn/web/index",
            "cloud.189.cn/web/file",
        ],
        "success_cookie_any": ["COOKIE_LOGIN_USER"],
        "fields": {
            "username": [
                "#userName",
                "input[name='userName']",
                "input[name='username']",
                "input[name='account']",
                "input[type='tel']",
                "input[type='text']",
            ],
            "password": ["input[type='password']"],
        },
        "apply": "form",
    },
    "yidong": {
        "label": "网页登录（推荐）",
        "hint": "打开移动云盘官网，登录后自动抓取授权并回传（扫码/短信/账号密码均可）",
        "url": "https://yun.139.com/",
        "kind": "request_header",
        "header_hosts": ["yun.139.com", "139.com", "10086.cn"],
        "apply": "yidong_auth",
    },
    "xunlei": {
        "label": "网页登录（推荐）",
        "hint": "打开迅雷云盘官网，用账号密码登录后自动回传并校验登录态",
        "url": "https://pan.xunlei.com/",
        "kind": "form_fields",
        "cookie_hosts": ["xunlei.com"],
        "success_url_contains": ["pan.xunlei.com/drive"],
        "success_cookie_any": ["sessionid"],
        "fields": {
            "username": [
                "input[name='username']",
                "input[name='account']",
                "input[placeholder*='手机号']",
                "input[placeholder*='账号']",
                "input[type='tel']",
                "input[type='text']",
            ],
            "password": ["input[type='password']"],
        },
        "apply": "form",
    },
    "gdrive": {
        "label": "网页登录（推荐）",
        "hint": "直接打开 Google 官方登录页，授权后自动回传 refresh_token",
        "url": "https://api.oplist.org/",
        "kind": "oauth_tool",
        "oauth_prefix": "googleui",
        "oauth_driver": "googleui_go",
        "apply": "oauth_refresh",
    },
    "onedrive": {
        "label": "网页登录（推荐）",
        "hint": "直接打开微软官方登录页，授权后自动回传 refresh_token",
        "url": "https://api.oplist.org/",
        "kind": "oauth_tool",
        "oauth_prefix": "onedrive",
        "oauth_driver": "onedrive_go",
        "apply": "oauth_refresh",
    },
    "dropbox": {
        "label": "网页登录（推荐）",
        "hint": "直接打开 Dropbox 官方登录页，授权后自动回传 refresh_token",
        "url": "https://api.oplist.org/",
        "kind": "oauth_tool",
        "oauth_prefix": "dropboxs",
        "oauth_driver": "dropboxs_go",
        "apply": "oauth_refresh",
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
        self.events: list[dict] = []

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
            if "method" in msg:
                self.events.append(msg)
        raise WebLoginError(f"DevTools 调用超时：{method}")

    def drain_events(self) -> list[dict]:
        out, self.events = self.events, []
        return out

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


def _eval_on_all_pages(port: int, js: str, timeout: float = 6.0) -> list:
    """在所有打开的浏览器标签页上执行 JS（授权回调可能落在任意标签页）。"""
    try:
        targets = _http_json(f"http://127.0.0.1:{port}/json/list", timeout=2.0) or []
    except Exception:
        return []
    out: list = []
    for t in targets:
        if t.get("type") != "page" or not t.get("webSocketDebuggerUrl"):
            continue
        if not str(t.get("url") or "").startswith(("http://", "https://")):
            continue
        cdp = _CDP(str(t["webSocketDebuggerUrl"]), timeout=timeout)
        try:
            r = cdp.call(
                "Runtime.evaluate",
                {"expression": js, "returnByValue": True},
                timeout=timeout,
            )
            val = (r.get("result") or {}).get("value")
            if val:
                out.append(val)
        except Exception:
            continue
        finally:
            cdp.close()
    return out


def _oauth_authorize_url(prefix: str, driver: str) -> str:
    """纯后台 HTTP 换取官方授权链接，浏览器不必先打开任何中转页面。

    只请求公开的 /requests 接口拿一个 authorize URL，不涉及用户凭据；
    客户端 ID/密钥与回调地址仍由 OpenList 在线 API 服务端持有。
    """
    if not prefix or not driver:
        return ""
    q = urllib.parse.urlencode(
        {
            "client_uid": "",
            "client_key": "",
            "driver_txt": driver,
            "server_use": "true",
        }
    )
    for attempt in range(2):
        for host in ("https://api.oplist.org", "https://api.oplist.org.cn"):
            try:
                req = urllib.request.Request(
                    f"{host}/{prefix}/requests?{q}",
                    headers={"User-Agent": "Mozilla/5.0"},
                )
                with urllib.request.urlopen(req, timeout=8) as r:
                    data = json.loads(r.read().decode("utf-8", "replace"))
                url = str(data.get("text") or "")
                if url.startswith("https://"):
                    return url
            except Exception:
                continue
        if attempt == 0:
            time.sleep(0.6)
    return ""


def _oauth_exchange_code(prefix: str, driver: str, code: str) -> tuple[str, str]:
    """后台用授权码换 refresh_token，浏览器完全不访问回调站点。返回 (token, error)。"""
    if not prefix or not code:
        return "", "缺少授权码"
    q = urllib.parse.urlencode({"code": code, "server_use": "true", "driver_txt": driver})

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: N802
            return None

    opener = urllib.request.build_opener(_NoRedirect)
    last_err = ""
    for host in ("https://api.oplist.org", "https://api.oplist.org.cn"):
        try:
            req = urllib.request.Request(
                f"{host}/{prefix}/callback?{q}",
                headers={"User-Agent": "Mozilla/5.0"},
            )
            try:
                with opener.open(req, timeout=10) as r:
                    body = r.read().decode("utf-8", "replace")
                try:
                    data = json.loads(body)
                except json.JSONDecodeError:
                    data = {}
                rt = str(data.get("refresh_token") or "")
                err = str(data.get("message_err") or "")
                if rt or err:
                    return rt, err
            except urllib.error.HTTPError as e:
                if e.code in (301, 302, 303, 307, 308):
                    loc = str(e.headers.get("Location") or "")
                    data = _decode_callback_hash(loc.split("#", 1)[1] if "#" in loc else "")
                    rt = str(data.get("refresh_token") or "")
                    err = str(data.get("message_err") or "")
                    if rt or err:
                        return rt, err
                else:
                    last_err = f"HTTP {e.code}"
        except Exception as e:
            last_err = str(e)
    return "", last_err or "授权码换票失败"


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


def _decode_callback_hash(hash_text: str) -> dict:
    """解析 api.oplist.org 回调放在 URL hash 里的 base64 JSON。"""
    raw = (hash_text or "").strip()
    if raw.startswith("#"):
        raw = raw[1:]
    if not raw:
        return {}
    with contextlib.suppress(Exception):
        pad = "=" * (-len(raw) % 4)
        text = base64.b64decode(raw + pad).decode("utf-8", "replace")
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    return {}


def _oauth_tool_refresh_token(snapshot: dict) -> tuple[str, str]:
    """从授权页快照里取 refresh_token 或错误文案；返回 (token, error)。"""
    data = _decode_callback_hash(str(snapshot.get("hash") or ""))
    if data:
        if data.get("message_err"):
            return "", str(data["message_err"])
        rt = str(data.get("refresh_token") or "").strip()
        if rt:
            return rt, ""
    # Token 页的令牌框是两个 textarea：第一个 access_token，第二个 refresh_token
    vals = [str(x or "").strip() for x in (snapshot.get("tas") or [])]
    if len(vals) >= 2 and len(vals[1]) >= 16 and vals[1] != vals[0]:
        return vals[1], ""
    return "", ""


def _authorization_basic_token(value: str) -> str:
    """从 Authorization/Cookie 值里取出移动云盘 OpenList 驱动要的 Basic 后内容。"""
    token = (value or "").strip().strip('"').strip("'")
    if token.lower().startswith("authorization:"):
        token = token.split(":", 1)[1].strip()
    if token.lower().startswith("basic "):
        token = token[6:].strip()
    if not token or len(token) < 16:
        return ""
    with contextlib.suppress(Exception):
        pad = "=" * (-len(token) % 4)
        decoded = base64.b64decode(token + pad).decode("utf-8", "replace")
        # 典型形态 pc:<账号>:<token>（至少两个冒号）
        if decoded.count(":") >= 2:
            return token
    return ""


def _yidong_auth_from_events(events: list[dict], hosts: list[str]) -> str:
    for ev in events:
        method = str(ev.get("method") or "")
        if method not in ("Network.requestWillBeSent", "Network.requestWillBeSentExtraInfo"):
            continue
        params = ev.get("params") or {}
        req = params.get("request") or {}
        url = str(req.get("url") or params.get("documentURL") or "")
        if hosts and not any(h in url for h in hosts):
            continue
        headers = req.get("headers") or params.get("headers") or {}
        if not isinstance(headers, dict):
            continue
        for k, v in headers.items():
            if str(k).lower() == "authorization" and isinstance(v, str):
                token = _authorization_basic_token(v)
                if token:
                    return token
    return ""


def _yidong_auth_from_cookies(cookies: list[dict], hosts: list[str]) -> str:
    for c in cookies:
        domain = str(c.get("domain") or "").lower().lstrip(".")
        if hosts and not any(domain == h or domain.endswith("." + h) for h in hosts):
            continue
        if str(c.get("name") or "").lower() == "authorization":
            token = _authorization_basic_token(str(c.get("value") or ""))
            if token:
                return token
    return ""


def _form_snapshot_js(fields: dict) -> str:
    return f"""(() => {{
  const pick = (sels) => {{
    for (const s of (sels || [])) {{
      let el;
      try {{ el = document.querySelector(s); }} catch (e) {{ continue; }}
      if (el && typeof el.value === "string" && el.value.trim()) return el.value.trim();
    }}
    return "";
  }};
  return JSON.stringify({{
    href: location.href,
    user: pick({json.dumps(fields.get("username") or [])}),
    pass: pick({json.dumps(fields.get("password") or [])}),
  }});
}})()"""


class WebLoginSession:
    def __init__(self, provider: str, apply_cb, start_url: str = ""):
        spec = WEB_LOGIN_SPECS[provider]
        self.provider = provider
        self.spec = spec
        self.apply_cb = apply_cb
        self.start_url = start_url
        self.id = os.urandom(8).hex()
        self.state = "starting"
        self.message = ""
        self.account: dict = {}
        self.created_at = time.time()
        self._cancelled = False
        self._started = False
        self._lock = threading.Lock()
        self._cleanup_lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._profile = ""
        self._tmpdir: tempfile.TemporaryDirectory | None = None
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"weblogin-{provider}")

    # ---- 对外接口 ----
    def start(self) -> None:
        with self._lock:
            if self._cancelled or self._started:
                return
            self._started = True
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
            # 已取消的会话不能被迟到的回填/异常翻回 confirmed 或 failed
            if self._cancelled and state != "cancelled":
                return
            self.state = state
            self.message = message
            if account is not None:
                self.account = account

    def _cleanup(self) -> None:
        # 取消线程与工作线程 finally 可能同时收尾：用独立锁保证进程/临时目录只清理一次，
        # 且不占用 snapshot/cancel 状态锁，避免杀浏览器期间轮询被堵住。
        with self._cleanup_lock:
            proc = self._proc
            tmpdir = self._tmpdir
            self._proc = None
            self._tmpdir = None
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
            if tmpdir is not None:
                # 临时 profile 含登录 Cookie，清进隔离区反而留凭证残留；用标准库临时目录自清理。
                with contextlib.suppress(Exception):
                    tmpdir.cleanup()

    def _launch(self, start_url: str = "") -> int:
        if self._cancelled:
            raise WebLoginError("已取消")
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
            str(start_url or self.spec["url"]),
        ]
        kwargs: dict = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        proc = subprocess.Popen(
            args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs
        )
        with self._lock:
            self._proc = proc
            cancelled = self._cancelled
        if cancelled:
            # 取消恰好发生在拉起浏览器期间：交给 _run 的 finally 统一回收进程树
            raise WebLoginError("已取消")
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            if self._cancelled:
                raise WebLoginError("已取消")
            if proc.poll() is not None:
                raise WebLoginError(f"浏览器启动后退出（code={proc.returncode}）")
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

    def _browser_cookies_snapshot(self, port: int, browser_cdp) -> list[dict]:
        if browser_cdp is not None:
            with contextlib.suppress(Exception):
                res = browser_cdp.call("Storage.getCookies", timeout=6) or {}
                return res.get("cookies") or []
        ws = _pick_page_ws(port, [])
        if not ws:
            return []
        cdp = _CDP(ws, timeout=6)
        try:
            return (cdp.call("Network.getAllCookies", timeout=6) or {}).get("cookies") or []
        except Exception:
            return []
        finally:
            cdp.close()

    def _run_oauth_tool(self, port: int, direct: bool = False) -> None:
        """direct=True 时在浏览器里拦截回调请求，浏览器全程不访问 OpenList 站点。"""
        spec = self.spec
        prefix = str(spec.get("oauth_prefix") or "")
        driver = str(spec.get("oauth_driver") or "")
        js_snap = """(() => {
          const tas = Array.from(document.querySelectorAll('textarea'))
            .map(e => (e.value || '').trim());
          return JSON.stringify({href: location.href, hash: location.hash || '', tas});
        })()"""
        local_done_html = (
            "<!doctype html><meta charset='utf-8'><title>授权完成</title>"
            "<body style='font-family:sans-serif;padding:48px'>"
            "<h2>授权完成，可以关闭此页面回到 GG-Agent</h2></body>"
        ).encode()
        local_done_b64 = base64.b64encode(local_done_html).decode()

        def apply_refresh_token(rt: str) -> None:
            try:
                account = self.apply_cb(self.provider, {"refresh_token": rt}) or {}
            except Exception as e:
                self._set("failed", f"授权成功但回填登录态失败：{e}")
                return
            self._set(
                "confirmed",
                "授权成功，已自动回传 refresh_token 并校验登录态",
                account if isinstance(account, dict) else {},
            )

        if direct:
            self._set("waiting", "已打开官方登录页，请登录并同意授权，完成后自动回传")
            cdp: _CDP | None = None
            deadline = time.monotonic() + SESSION_TIMEOUT
            try:
                while time.monotonic() < deadline and not self._cancelled:
                    time.sleep(0.5)
                    if cdp is None:
                        ws = _pick_page_ws(port, [])
                        if ws:
                            cdp = _CDP(ws, timeout=6)
                            with contextlib.suppress(Exception):
                                cdp.call(
                                    "Fetch.enable",
                                    {
                                        "patterns": [
                                            {
                                                "urlPattern": "*api.oplist.org*",
                                                "requestStage": "Request",
                                            },
                                            {
                                                "urlPattern": "*api.oplist.org.cn*",
                                                "requestStage": "Request",
                                            },
                                        ]
                                    },
                                    timeout=6,
                                )
                    if cdp is not None:
                        try:
                            cdp.call(
                                "Runtime.evaluate",
                                {"expression": "1", "returnByValue": True},
                                timeout=2,
                            )
                        except Exception:
                            with contextlib.suppress(Exception):
                                cdp.close()
                            cdp = None
                    for ev in (cdp.drain_events() if cdp is not None else []):
                        if ev.get("method") != "Fetch.requestPaused":
                            continue
                        params = ev.get("params") or {}
                        rid = params.get("requestId") or ""
                        url = str((params.get("request") or {}).get("url") or "")
                        parsed = urllib.parse.urlparse(url)
                        q = urllib.parse.parse_qs(parsed.query)
                        code = (q.get("code") or [""])[0]
                        err = (q.get("error_description") or q.get("error") or [""])[0]
                        # 只截 OAuth 回调；/requests 等授权页自身请求必须放行，
                        # 否则拿授权链接的接口会被本地「授权完成」页顶掉。
                        is_callback = (
                            "api.oplist.org" in url
                            and (parsed.path.rstrip("/").lower().endswith("/callback") or bool(code or err))
                        )
                        if not is_callback:
                            with contextlib.suppress(Exception):
                                cdp.call("Fetch.continueRequest", {"requestId": rid}, timeout=3)
                            continue
                        # 在回调请求发出前直接截下，回一个本地完成页，浏览器不访问中转站点
                        with contextlib.suppress(Exception):
                            cdp.call(
                                "Fetch.fulfillRequest",
                                {
                                    "requestId": rid,
                                    "responseCode": 200,
                                    "responseHeaders": [
                                        {
                                            "name": "Content-Type",
                                            "value": "text/html; charset=utf-8",
                                        },
                                        {
                                            "name": "Cache-Control",
                                            "value": "no-store",
                                        },
                                    ],
                                    "body": local_done_b64,
                                },
                                timeout=5,
                            )
                        if err:
                            self._set("failed", f"授权未完成：{urllib.parse.unquote(err)}")
                            return
                        if not code:
                            continue
                        rt, ex_err = _oauth_exchange_code(prefix, driver, code)
                        if ex_err or not rt:
                            reason = ex_err or "未返回 refresh_token"
                            self._set("failed", f"授权码换票失败：{reason}")
                            return
                        apply_refresh_token(rt)
                        return
                    # 兜底：若回调落在其他标签页或 Fetch 拦截未生效，仍可从页面 hash 读回结果
                    for raw in _eval_on_all_pages(port, js_snap):
                        if not raw:
                            continue
                        with contextlib.suppress(Exception):
                            snap = json.loads(raw)
                        if not isinstance(snap, dict):
                            continue
                        rt, e = _oauth_tool_refresh_token(snap)
                        if e:
                            self._set("failed", f"授权未完成：{e}")
                            return
                        if rt:
                            apply_refresh_token(rt)
                            return
            finally:
                if cdp is not None:
                    cdp.close()
            if not self._cancelled:
                self._set("expired", "等待网页授权超时，请重试")
            return

        # 兜底：后台拿不到授权链接时，退回 OpenList 授权页让页面代跳
        self._set("waiting", "正在打开官方授权页…")
        deadline = time.monotonic() + 20
        last_err = ""
        auth_url = ""
        while time.monotonic() < deadline and not self._cancelled:
            ws = _pick_page_ws(port, ["api.oplist.org"])
            if not ws:
                time.sleep(0.3)
                continue
            cdp = _CDP(ws, timeout=8)
            try:
                req_path = (
                    f"/{prefix}/requests?client_uid=&client_key="
                    f"&driver_txt={urllib.parse.quote(driver)}&server_use=true"
                )
                js = (
                    "(async () => { const r = await fetch("
                    + json.dumps(req_path)
                    + ", {credentials: 'include'}); return await r.text(); })()"
                )
                res = cdp.call(
                    "Runtime.evaluate",
                    {"expression": js, "returnByValue": True, "awaitPromise": True},
                    timeout=10,
                )
                raw = str((res.get("result") or {}).get("value") or "")
                try:
                    data = json.loads(raw) if raw else {}
                except json.JSONDecodeError:
                    data = {}
                url = str(data.get("text") or "")
                if url.startswith("https://"):
                    auth_url = url
                    cdp.call("Page.navigate", {"url": url}, timeout=8)
                    break
                last_err = str(data.get("text") or raw[:120] or "授权页没有返回登录地址")
            except Exception as e:
                last_err = str(e)
            finally:
                cdp.close()
            time.sleep(0.8)
        if not auth_url:
            self._set("failed", f"打开官方授权页失败{('：' + last_err) if last_err else ''}")
            return
        self._set("waiting", "已打开官方授权页，请在浏览器里登录并同意授权，完成后会自动回传")
        deadline = time.monotonic() + SESSION_TIMEOUT
        while time.monotonic() < deadline and not self._cancelled:
            time.sleep(1.0)
            if self._cancelled:
                break
            raw = None
            with contextlib.suppress(Exception):
                raw = _eval_on_page(port, ["api.oplist.org"], js_snap, timeout=6)
            if not raw:
                continue
            try:
                snap = json.loads(raw) if isinstance(raw, str) else {}
            except json.JSONDecodeError:
                snap = {}
            if not isinstance(snap, dict):
                continue
            rt, e = _oauth_tool_refresh_token(snap)
            if e:
                self._set("failed", f"授权未完成：{e}")
                return
            if not rt:
                continue
            apply_refresh_token(rt)
            return
        if not self._cancelled:
            self._set("expired", "等待网页授权超时，请重试")

    def _run_form_fields(self, port: int) -> None:
        spec = self.spec
        hosts = [str(urllib.parse.urlparse(str(spec.get("url") or "")).hostname or "")]
        self._set("waiting", "已打开官网登录页，请用账号密码登录；登录成功后会自动回传")
        browser_ws = _http_json(f"http://127.0.0.1:{port}/json/version", timeout=3).get(
            "webSocketDebuggerUrl"
        )
        browser_cdp = _CDP(str(browser_ws), timeout=8) if browser_ws else None
        js = _form_snapshot_js(spec.get("fields") or {})
        captured_user = ""
        captured_pass = ""
        deadline = time.monotonic() + SESSION_TIMEOUT
        try:
            while time.monotonic() < deadline and not self._cancelled:
                time.sleep(1.2)
                if self._cancelled:
                    break
                snap: dict = {}
                with contextlib.suppress(Exception):
                    raw = _eval_on_page(port, hosts, js, timeout=6)
                    if raw:
                        parsed = json.loads(raw)
                        if isinstance(parsed, dict):
                            snap = parsed
                if not snap:
                    continue
                user = str(snap.get("user") or "").strip()
                pwd = str(snap.get("pass") or "").strip()
                if user:
                    captured_user = user
                if pwd:
                    captured_pass = pwd
                href = str(snap.get("href") or "")
                success = any(x in href for x in (spec.get("success_url_contains") or []))
                if not success:
                    cookies = self._browser_cookies_snapshot(port, browser_cdp)
                    names = {
                        str(c.get("name") or "")
                        for c in cookies
                        if any(
                            str(c.get("domain") or "").lower().lstrip(".").endswith(h)
                            for h in (spec.get("cookie_hosts") or hosts)
                            if h
                        )
                    }
                    success = any(n in names for n in (spec.get("success_cookie_any") or []))
                if not success:
                    continue
                if not captured_user or not captured_pass:
                    self._set(
                        "failed",
                        "网页已经登录，但没有读到账号密码。请重新打开并用官网的「账号密码登录」"
                        "（扫码/短信登录方式无法自动回传这个网盘）",
                    )
                    return
                try:
                    account = (
                        self.apply_cb(
                            self.provider,
                            {"username": captured_user, "password": captured_pass},
                        )
                        or {}
                    )
                except Exception as e:
                    self._set("failed", f"网页已登录，但回填后台失败：{e}")
                    return
                self._set(
                    "confirmed",
                    "登录成功，已自动回传并校验登录态",
                    account if isinstance(account, dict) else {},
                )
                return
            if not self._cancelled:
                self._set("expired", "等待网页登录超时，请重试")
        finally:
            if browser_cdp is not None:
                browser_cdp.close()

    def _run_request_header(self, port: int) -> None:
        spec = self.spec
        hosts = list(spec.get("header_hosts") or [])
        pref = hosts[:1]
        self._set(
            "waiting",
            "已打开官网，请完成登录（扫码/短信/账号密码均可）；进入文件列表后会自动抓取授权并回传",
        )
        browser_ws = _http_json(f"http://127.0.0.1:{port}/json/version", timeout=3).get(
            "webSocketDebuggerUrl"
        )
        browser_cdp = _CDP(str(browser_ws), timeout=8) if browser_ws else None
        page_cdp: _CDP | None = None

        def ensure_page_cdp() -> None:
            nonlocal page_cdp
            if page_cdp is not None:
                return
            ws = _pick_page_ws(port, pref)
            if not ws:
                return
            cdp = _CDP(ws, timeout=6)
            with contextlib.suppress(Exception):
                cdp.call("Network.enable", timeout=6)
            page_cdp = cdp

        def apply_token(token: str) -> bool:
            try:
                account = self.apply_cb(self.provider, {"authorization": token}) or {}
            except Exception as e:
                self._set("failed", f"已抓到授权，但回填后台失败：{e}")
                return True
            self._set(
                "confirmed",
                "登录成功，已自动抓取授权并回传校验登录态",
                account if isinstance(account, dict) else {},
            )
            return True

        deadline = time.monotonic() + SESSION_TIMEOUT
        try:
            ensure_page_cdp()
            while time.monotonic() < deadline and not self._cancelled:
                time.sleep(1.2)
                if self._cancelled:
                    break
                ensure_page_cdp()
                events: list[dict] = []
                if page_cdp is not None:
                    with contextlib.suppress(Exception):
                        page_cdp.call(
                            "Runtime.evaluate",
                            {"expression": "1", "returnByValue": True},
                            timeout=3,
                        )
                    events = page_cdp.drain_events()
                    token = _yidong_auth_from_events(events, hosts)
                    if token and apply_token(token):
                        return
                cookies = self._browser_cookies_snapshot(port, browser_cdp)
                token = _yidong_auth_from_cookies(cookies, hosts)
                if token and apply_token(token):
                    return
            if not self._cancelled:
                self._set(
                    "expired",
                    "等待网页授权超时，请重试（登录后如未自动回传，请进入一次文件列表）",
                )
        finally:
            if page_cdp is not None:
                page_cdp.close()
            if browser_cdp is not None:
                browser_cdp.close()

    def _run(self) -> None:
        try:
            if self._cancelled:
                return
            kind = self.spec.get("kind")
            start_url = self.start_url
            if kind == "oauth_tool" and not start_url:
                start_url = _oauth_authorize_url(
                    str(self.spec.get("oauth_prefix") or ""),
                    str(self.spec.get("oauth_driver") or ""),
                )
                if not start_url:
                    self._set("failed", "暂时拿不到官方授权链接，请稍后重试")
                    return
            port = self._launch(start_url)
            if kind == "oauth_tool":
                self._run_oauth_tool(port, direct=bool(start_url))
                return
            if kind == "form_fields":
                self._run_form_fields(port)
                return
            if kind == "request_header":
                self._run_request_header(port)
                return
            self._set(
                "waiting",
                "已打开浏览器，请在弹出的网页中完成登录（扫码/账号密码均可），登录成功后会自动回传",
            )
            browser_ws = _http_json(f"http://127.0.0.1:{port}/json/version", timeout=3).get(
                "webSocketDebuggerUrl"
            )
            browser_cdp = _CDP(str(browser_ws), timeout=8) if browser_ws else None
            last_err = ""
            deadline = time.monotonic() + SESSION_TIMEOUT
            while time.monotonic() < deadline and not self._cancelled:
                time.sleep(1.5)
                if self._cancelled:
                    break
                try:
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
