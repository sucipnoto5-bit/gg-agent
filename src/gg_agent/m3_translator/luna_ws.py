"""LunaTranslator WebSocket 原文消费端（issue #36）。

定版口径（#36 评论 7956087402 / 7977277682）：
- 端点 ws://127.0.0.1:<port>/api/ws/text/origin，默认端口 2333，
  网络服务默认关，用户在 Luna 设置里手动开启；GG-Agent 只探测+消费。
- 开关/端口配置键名未确认：networktcpenable 判断为旧版残留，
  **不硬编码、不预写**任何键。detect_config_form 只读识别两种形态
  供提示文案，绝不写 Luna 配置。
- 失败形态四条：连接拒绝给人话提示且直连 127.0.0.1（避 IPv6 ::1）；
  断线带退避自动重连且可取消；帧清洗去空/短窗口去重/长度上限/
  UTF-8 容错；只连本机回环，不监听任何端口。
- HOOK 判定：窗口内收到原文 = HOOK 通；连通但超时无文 = 建议
  降级剪贴板/OCR；连不上 = 网络服务未开/端口不对，先引导开启。

零依赖：标准库 socket 手写 WS 客户端（握手校验、帧解析、ping/pong、
分片组装、掩码发送）。帧形态（纯文本还是 JSON）未经真机确认，
两种都容错解析，真机样本回来再收紧（#40）。
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import socket
import struct
import threading
import time
import unicodedata
from collections import deque

DEFAULT_PORT = 2333
ORIGIN_PATH = "/api/ws/text/origin"
TRANS_PATH = "/api/ws/text/trans"
MAX_TEXT_CHARS = 4000
MAX_FRAME_BYTES = 1 << 20
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def clean_frame(raw: bytes | str) -> str | None:
    """清洗一帧原文：UTF-8 容错、去控制字符、去空、长度上限。

    JSON 帧容错：dict 里 text/origin/content 任一字符串键取其值；
    解析不出就按纯文本处理（真机帧形态未确认，不假装知道）。
    返回 None 表示这帧没有可用文本（空串/纯空白/纯控制字符）。
    """
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    stripped = text.strip()
    if stripped.startswith("{"):
        with contextlib.suppress(ValueError):
            obj = json.loads(stripped)
            if isinstance(obj, dict):
                for key in ("text", "origin", "content"):
                    if isinstance(obj.get(key), str):
                        text = obj[key]
                        break
    # 控制字符（Cc/Cf）去掉，保留换行与制表；替换字符是解码坏字节的痕迹，一并去
    text = "".join(
        ch
        for ch in text
        if ch in "\n\t" or (unicodedata.category(ch) not in ("Cc", "Cf") and ch != "\ufffd")
    )
    text = text.strip()
    if not text:
        return None
    return text[:MAX_TEXT_CHARS]


class TextDeduper:
    """短窗口去重：HOOK/OCR 抖动会连发同一帧，窗口内重复丢弃。"""

    def __init__(self, window_seconds: float = 2.0, max_entries: int = 64):
        self.window = window_seconds
        self._seen: deque[tuple[float, str]] = deque(maxlen=max_entries)

    def accept(self, text: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        while self._seen and now - self._seen[0][0] > self.window:
            self._seen.popleft()
        if any(t == text for _, t in self._seen):
            return False
        self._seen.append((now, text))
        return True


def detect_config_form(config: dict) -> dict:
    """只读识别 Luna 配置里网络服务键的形态（双轨，不写、不硬编码）。

    两种已知形态：
    - legacy：networktcpenable / networktcpport（旧文档残留，
      当前上游 main 查无此键，只在旧版本可能出现）
    - current：network_websocket / network_service_disabled_paths
      （当前 defaultconfig 实见，但语义未确认，不能当开关读）
    返回形态与提示；enabled 一律 None 表示「不能靠配置断定，
    以端口探测为准」——这正是双轨定案。
    """
    if not isinstance(config, dict):
        return {
            "form": "unknown",
            "enabled": None,
            "port": None,
            "detail": "配置不是对象，无法识别；以端口探测为准",
        }
    legacy = [k for k in ("networktcpenable", "networktcpport") if k in config]
    current = [k for k in ("network_websocket", "network_service_disabled_paths") if k in config]
    if legacy and not current:
        port = config.get("networktcpport")
        return {
            "form": "legacy",
            "enabled": None,
            "port": port if isinstance(port, int) and 0 < port < 65536 else None,
            "detail": "见到旧版键 networktcpenable/networktcpport；该键疑似旧版残留，"
            "不据此预写或断定开关状态，以端口探测为准",
        }
    if current:
        return {
            "form": "current",
            "enabled": None,
            "port": None,
            "detail": "见到当前版键 network_websocket 等；语义未确认，"
            "不硬编码、不预写，以端口探测为准",
        }
    return {
        "form": "unknown",
        "enabled": None,
        "port": None,
        "detail": "配置里没有已知网络服务键；请在 Luna 设置里手动开启网络服务，GG-Agent 只做探测",
    }


def assess_hook(
    *,
    connected: bool,
    started_at: float | None,
    last_text_at: float | None,
    now: float | None = None,
    window_seconds: float = 15.0,
) -> dict:
    """HOOK 成败判定与降级建议（纯逻辑，时钟可注入）。

    - 没连上：service_off，引导手动开启网络服务/核对端口
    - 连上且窗口内有原文：hook_ok
    - 连上但启动后超过窗口仍无原文：hook_silent，建议降级剪贴板/OCR
    - 连上、窗口未满：waiting
    """
    now = time.monotonic() if now is None else now
    if not connected:
        return {
            "state": "service_off",
            "fallback": None,
            "detail": "连不上 Luna 网络服务：请在 Luna 设置里开启网络服务"
            f"（默认端口 {DEFAULT_PORT}），或核对端口是否一致",
        }
    if last_text_at is not None and now - last_text_at <= window_seconds:
        return {"state": "hook_ok", "fallback": None, "detail": "已收到 HOOK 原文流，翻译通道正常"}
    if started_at is not None and now - started_at > window_seconds:
        return {
            "state": "hook_silent",
            "fallback": "clipboard_or_ocr",
            "detail": "连通但长时间没有原文，HOOK 可能没挂上或选错文本流；"
            "建议在 Luna 里切换到剪贴板或 OCR 模式兜底",
        }
    return {"state": "waiting", "fallback": None, "detail": "已连通，等待第一句原文"}


class LunaWsError(Exception):
    """连接/握手/帧层错误，消息是人话，可直接给用户看。"""


def _handshake(sock: socket.socket, port: int, path: str) -> object:
    key = base64.b64encode(os.urandom(16)).decode()
    req = (
        f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
        "Upgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
    )
    sock.sendall(req.encode())
    f = sock.makefile("rb")
    status = f.readline(4096).decode("latin-1").strip()
    headers = {}
    while True:
        line = f.readline(4096)
        if line in (b"\r\n", b"\n", b""):
            break
        name, _, value = line.decode("latin-1").partition(":")
        headers[name.strip().lower()] = value.strip()
    if "101" not in status:
        raise LunaWsError(
            f"Luna 网络服务拒绝了 WebSocket 升级（{status or '无响应'}）；"
            "可能端口上不是 Luna，或该路径被禁用"
        )
    expect = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode()).digest()).decode()
    if headers.get("sec-websocket-accept") != expect:
        raise LunaWsError("WebSocket 握手校验失败，端口上可能不是 Luna 网络服务")
    return f


def _send_frame(sock: socket.socket, opcode: int, payload: bytes = b"") -> None:
    mask = os.urandom(4)
    header = bytes([0x80 | opcode])
    n = len(payload)
    if n < 126:
        header += bytes([0x80 | n])
    elif n < 65536:
        header += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        header += bytes([0x80 | 127]) + struct.pack(">Q", n)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    sock.sendall(header + mask + masked)


def _read_exact(f, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = f.read(n - len(buf))
        if not chunk:
            raise LunaWsError("连接已断开")
        buf += chunk
    return buf


def _read_frame(f) -> tuple[bool, int, bytes]:
    b0, b1 = _read_exact(f, 2)
    fin = bool(b0 & 0x80)
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    length = b1 & 0x7F
    if length == 126:
        length = struct.unpack(">H", _read_exact(f, 2))[0]
    elif length == 127:
        length = struct.unpack(">Q", _read_exact(f, 8))[0]
    if length > MAX_FRAME_BYTES:
        raise LunaWsError(f"帧过大（{length} 字节），断开以免吃爆内存")
    mask = _read_exact(f, 4) if masked else None
    payload = _read_exact(f, length) if length else b""
    if mask:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return fin, opcode, payload


def probe(port: int = DEFAULT_PORT, *, path: str = ORIGIN_PATH, timeout: float = 2.0) -> dict:
    """探测 Luna 网络服务：TCP + WS 握手。只连 127.0.0.1。"""
    _check_port(port)
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            _handshake(sock, port, path)
            with contextlib.suppress(OSError):
                _send_frame(sock, 0x8)
        return {
            "reachable": True,
            "ws_ok": True,
            "port": port,
            "path": path,
            "detail": "Luna 网络服务已开启，原文端点可连",
        }
    except ConnectionRefusedError:
        return {
            "reachable": False,
            "ws_ok": False,
            "port": port,
            "path": path,
            "detail": f"127.0.0.1:{port} 连接被拒绝：Luna 没开、网络服务没启用"
            "（默认关，需在 Luna 设置里手动开），或端口不对",
        }
    except TimeoutError:
        return {
            "reachable": False,
            "ws_ok": False,
            "port": port,
            "path": path,
            "detail": f"连 127.0.0.1:{port} 超时：Luna 可能没启动、网络服务没启用"
            "（默认关，需在 Luna 设置里手动开）、端口不对，或被防火墙拦",
        }
    except LunaWsError as e:
        return {"reachable": True, "ws_ok": False, "port": port, "path": path, "detail": str(e)}
    except OSError as e:
        return {
            "reachable": False,
            "ws_ok": False,
            "port": port,
            "path": path,
            "detail": f"连接失败：{e}",
        }


def _check_port(port: int) -> None:
    if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
        raise ValueError("port 必须是 1-65535 的整数")


class LunaWsConsumer:
    """原文流消费端：后台线程、退避重连、可取消、清洗去重、状态可查。

    on_text(text) 在消费线程回调（清洗去重后）；回调抛错不拖死消费。
    """

    def __init__(
        self,
        port: int = DEFAULT_PORT,
        *,
        path: str = ORIGIN_PATH,
        on_text=None,
        backoff_start: float = 0.5,
        backoff_max: float = 10.0,
        connect_timeout: float = 2.0,
        dedupe_window: float = 2.0,
        buffer_size: int = 100,
    ):
        _check_port(port)
        self.port = port
        self.path = path
        self._on_text = on_text
        self._backoff_start = backoff_start
        self._backoff_max = backoff_max
        self._connect_timeout = connect_timeout
        self._deduper = TextDeduper(dedupe_window)
        self._buffer: deque[dict] = deque(maxlen=buffer_size)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._sock: socket.socket | None = None
        self._lock = threading.Lock()
        self._connected = False
        self._started_at: float | None = None
        self._connected_at: float | None = None
        self._last_text_at: float | None = None
        self._last_error: str | None = None
        self._reconnects = 0
        self._ever_connected = False
        self._connected_once = False
        self._received = 0
        self._dropped_empty = 0
        self._dropped_duplicate = 0

    def start(self) -> dict:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return self.status()
            self._stop.clear()
            self._started_at = time.monotonic()
            self._thread = threading.Thread(target=self._run, name="luna-ws-consumer", daemon=True)
            self._thread.start()
        return self.status()

    def stop(self) -> dict:
        self._stop.set()
        sock, self._sock = self._sock, None
        if sock is not None:
            with contextlib.suppress(OSError):
                _send_frame(sock, 0x8)
            with contextlib.suppress(OSError):
                sock.close()
        if self._thread:
            self._thread.join(timeout=3)
        with self._lock:
            self._connected = False
        return self.status()

    def status(self) -> dict:
        with self._lock:
            connected = self._connected
            started = self._connected_at or self._started_at
            last_text = self._last_text_at
            out = {
                "running": bool(self._thread and self._thread.is_alive()),
                "connected": connected,
                "url": f"ws://127.0.0.1:{self.port}{self.path}",
                "port": self.port,
                "reconnects": self._reconnects,
                "received": self._received,
                "dropped_empty": self._dropped_empty,
                "dropped_duplicate": self._dropped_duplicate,
                "last_error": self._last_error,
                "recent": list(self._buffer)[-20:],
            }
        out["hook"] = assess_hook(connected=connected, started_at=started, last_text_at=last_text)
        return out

    def _run(self) -> None:
        backoff = self._backoff_start
        while not self._stop.is_set():
            try:
                self._connect_and_read()
                backoff = self._backoff_start
            except (OSError, LunaWsError) as e:
                with self._lock:
                    self._connected = False
                    self._last_error = (
                        f"连不上 Luna 网络服务（127.0.0.1:{self.port}）："
                        "请确认 Luna 已启动且在设置里开启了网络服务"
                        if isinstance(e, (ConnectionRefusedError, TimeoutError))
                        else str(e) or type(e).__name__
                    )
            if self._stop.is_set():
                break
            if self._connected_once:
                # 本轮连上过（哪怕后来掉线）：退避从头算，别让 Luna 重启后等满 10s
                backoff = self._backoff_start
                self._connected_once = False
            self._stop.wait(backoff)
            backoff = min(backoff * 2, self._backoff_max)

    def _connect_and_read(self) -> None:
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=self._connect_timeout)
        self._sock = sock
        try:
            sock.settimeout(1.0)
            f = _handshake(sock, self.port, self.path)
            with self._lock:
                if self._ever_connected:
                    self._reconnects += 1
                self._ever_connected = True
                self._connected = True
                self._connected_at = time.monotonic()
                self._connected_once = True
                self._last_error = None
            fragments: list[bytes] = []
            while not self._stop.is_set():
                try:
                    fin, opcode, payload = _read_frame(f)
                except TimeoutError:
                    continue  # 读超时只是查 stop 标志，不是断线
                if opcode == 0x9:  # ping -> pong
                    _send_frame(sock, 0xA, payload)
                    continue
                if opcode == 0x8:  # close
                    raise LunaWsError("Luna 关闭了原文流连接，将自动重连")
                if opcode in (0x1, 0x2):
                    fragments = [payload]
                elif opcode == 0x0:
                    fragments.append(payload)
                else:
                    continue
                if fin and fragments:
                    self._handle(b"".join(fragments))
                    fragments = []
        finally:
            with self._lock:
                self._connected = False
            with contextlib.suppress(OSError):
                sock.close()
            if self._sock is sock:
                self._sock = None

    def _handle(self, raw: bytes) -> None:
        text = clean_frame(raw)
        if text is None:
            with self._lock:
                self._dropped_empty += 1
            return
        if not self._deduper.accept(text):
            with self._lock:
                self._dropped_duplicate += 1
            return
        now = time.monotonic()
        with self._lock:
            self._received += 1
            self._last_text_at = now
            self._buffer.append({"text": text, "at": time.time()})
        if self._on_text is not None:
            with contextlib.suppress(Exception):
                self._on_text(text)
