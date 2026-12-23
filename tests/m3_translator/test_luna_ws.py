"""#36 Luna WebSocket 原文消费端：本地 mock WS 服务真验。

覆盖定版失败形态四条：连接拒绝人话提示+直连 127.0.0.1；断线退避
重连可取消；帧清洗去空/去重/上限/UTF-8 容错；只连回环、键名双轨
不硬编码。真 Luna 帧形态/真游戏待 Genna 真机（#40）。
"""

import base64
import hashlib
import socket
import struct
import threading
import time

import pytest

from gg_agent.m3_translator.luna_ws import (
    LunaWsConsumer,
    TextDeduper,
    assess_hook,
    clean_frame,
    detect_config_form,
    probe,
)

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class MockLuna:
    """最小 WS 服务端：握手 + 发帧 + 可主动断开，模拟 Luna 网络服务。"""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.conns = []
        self.paths = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._accept, daemon=True)
        self._thread.start()

    def _accept(self):
        self.sock.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        try:
            f = conn.makefile("rb")
            request = f.readline(4096).decode("latin-1")
            self.paths.append(request.split()[1])
            key = ""
            while True:
                line = f.readline(4096)
                if line in (b"\r\n", b"\n", b""):
                    break
                if line.lower().startswith(b"sec-websocket-key:"):
                    key = line.split(b":", 1)[1].strip().decode()
            accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
            conn.sendall(
                b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept.encode() + b"\r\n\r\n"
            )
            self.conns.append(conn)
        except OSError:
            pass

    def send(self, payload: bytes, opcode=0x1, fin=True):
        conn = self.conns[-1]
        b0 = (0x80 if fin else 0) | opcode
        n = len(payload)
        if n < 126:
            header = bytes([b0, n])
        elif n < 65536:
            header = bytes([b0, 126]) + struct.pack(">H", n)
        else:
            header = bytes([b0, 127]) + struct.pack(">Q", n)
        conn.sendall(header + payload)

    def drop(self):
        conn = self.conns.pop()
        conn.close()

    def close(self):
        self._stop.set()
        for c in self.conns:
            c.close()
        self.sock.close()


def wait_until(pred, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


@pytest.fixture
def luna():
    mock = MockLuna()
    yield mock
    mock.close()


def consumer(port, got, **kw):
    kw.setdefault("backoff_start", 0.05)
    kw.setdefault("backoff_max", 0.2)
    return LunaWsConsumer(port, on_text=got.append, **kw)


def test_receive_clean_dedupe_and_json(luna):
    got = []
    c = consumer(luna.port, got)
    c.start()
    try:
        assert wait_until(lambda: c.status()["connected"])
        assert luna.paths[-1] == "/api/ws/text/origin"
        luna.send("こんにちは".encode())
        luna.send("こんにちは".encode())  # 重复帧去重
        luna.send(b"   ")  # 空帧丢弃
        luna.send('{"text": "次の文"}'.encode())  # JSON 帧容错
        luna.send(b"\x00\x01bad\xffutf8")  # 控制字符+坏 UTF-8 容错
        assert wait_until(lambda: len(got) == 3)
        assert got[0] == "こんにちは" and got[1] == "次の文"
        assert "bad" in got[2] and "utf8" in got[2]
        st = c.status()
        assert st["received"] == 3
        assert st["dropped_duplicate"] == 1 and st["dropped_empty"] == 1
        assert st["hook"]["state"] == "hook_ok"
        assert st["url"].startswith("ws://127.0.0.1:")
    finally:
        c.stop()


def test_fragmented_frame_and_ping(luna):
    got = []
    c = consumer(luna.port, got)
    c.start()
    try:
        assert wait_until(lambda: c.status()["connected"])
        luna.send(b"frag", fin=False)
        luna.send(b"ment", opcode=0x0)
        luna.send(b"pingdata", opcode=0x9)
        luna.send("後続".encode())
        assert wait_until(lambda: got == ["fragment", "後続"])
    finally:
        c.stop()


def test_reconnect_after_drop(luna):
    got = []
    c = consumer(luna.port, got)
    c.start()
    try:
        assert wait_until(lambda: c.status()["connected"])
        luna.send("一文目".encode())
        assert wait_until(lambda: got == ["一文目"])
        luna.drop()  # Luna 重启/切游戏断开
        assert wait_until(lambda: len(luna.conns) >= 1 and c.status()["connected"])
        luna.send("二文目".encode())
        assert wait_until(lambda: got == ["一文目", "二文目"])
        assert c.status()["reconnects"] >= 1
    finally:
        c.stop()
    assert not c.status()["running"]


def test_service_off_probe_and_consumer_error():
    # 找个没人听的端口模拟网络服务未开
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    result = probe(port, timeout=0.5)
    assert result["reachable"] is False and result["ws_ok"] is False
    assert "手动开" in result["detail"]
    got = []
    c = consumer(port, got)
    c.start()
    try:
        assert wait_until(lambda: c.status()["last_error"])
        st = c.status()
        assert st["connected"] is False
        assert "开启了网络服务" in st["last_error"]
        assert st["hook"]["state"] == "service_off"
    finally:
        c.stop()


def test_probe_ok(luna):
    result = probe(luna.port, timeout=2)
    assert result["reachable"] and result["ws_ok"]
    assert wait_until(lambda: luna.paths and luna.paths[-1] == "/api/ws/text/origin")


def test_config_form_both_shapes_no_hardcode():
    legacy = detect_config_form({"networktcpenable": False, "networktcpport": 2333})
    assert legacy["form"] == "legacy" and legacy["port"] == 2333
    assert legacy["enabled"] is None  # 不据旧键断定开关
    current = detect_config_form({"network_websocket": 1, "network_service_disabled_paths": []})
    assert current["form"] == "current" and current["enabled"] is None
    unknown = detect_config_form({"something": 1})
    assert unknown["form"] == "unknown" and "手动开启" in unknown["detail"]
    assert detect_config_form("nope")["form"] == "unknown"


def test_clean_frame_and_dedupe_units():
    assert clean_frame(b"") is None
    assert clean_frame("  \n ") is None
    assert clean_frame("あ" * 5000) == "あ" * 4000
    assert clean_frame('{"origin": "原文"}') == "原文"
    assert clean_frame('{"other": 1}') == '{"other": 1}'
    d = TextDeduper(window_seconds=2.0)
    assert d.accept("x", now=100.0)
    assert not d.accept("x", now=101.0)
    assert d.accept("x", now=103.0)  # 窗口外再来算新句


def test_assess_hook_fallback():
    off = assess_hook(connected=False, started_at=0, last_text_at=None, now=100)
    assert off["state"] == "service_off"
    silent = assess_hook(connected=True, started_at=0, last_text_at=None, now=100)
    assert silent["state"] == "hook_silent"
    assert silent["fallback"] == "clipboard_or_ocr"
    waiting = assess_hook(connected=True, started_at=95, last_text_at=None, now=100)
    assert waiting["state"] == "waiting"
    ok = assess_hook(connected=True, started_at=0, last_text_at=99, now=100)
    assert ok["state"] == "hook_ok"


def test_invalid_port_rejected():
    with pytest.raises(ValueError):
        LunaWsConsumer(0)
    with pytest.raises(ValueError):
        probe(99999)


def test_status_hook_waiting_from_connected_at_not_started_at():
    # Luna 晚开：消费者启动很久后才连上，刚连上不该立刻报 hook_silent
    c = LunaWsConsumer(2333)
    now = time.monotonic()
    c._started_at = now - 3600
    c._connected_at = now
    c._connected = True
    assert c.status()["hook"]["state"] == "waiting"
