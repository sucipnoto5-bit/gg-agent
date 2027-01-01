"""#240 E 线侧车端点真 HTTP：每游戏术语表读写、降级链配置面、
拒答检出触发的后端切换整链路。

全部离线：mock 后端起在本机回环（127.0.0.1），不真调外网。
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request

from gg_agent.agent.tools import Workspace
from gg_agent.core.crypto import FakeCrypto
from gg_agent.server import make_server
from tests.m3_translator.test_builtin_translate import MockLLM  # 复用 m3 的假后端
from tests.test_api_error_contract import assert_error

SCRIPT = 'define e = Character("Eileen")\nlabel start:\n    e "Hello [player]!"\n    return\n'

TEMPLATE = """# game/script.rpy:3
translate template start_5432abcd:

    # e "Hello [player]!"
    # "Welcome!"
    e ""
    ""

translate template strings:

    # game/screens.rpy:20
    old "Start"
    new ""

    old "Preferences"
    new "Preferences"
"""

ZH = {
    "Hello [player]!": "你好，[player]！",
    "Welcome!": "欢迎！",
    "Start": "开始",
    "Preferences": "设置",
}

REFUSAL = "I'm sorry, but I cannot assist with that request."

TERMINAL = ("completed", "failed", "cancelled", "interrupted", "rolled_back")


def call(port, token, method, path, body=None):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-GG-Token": token, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def make_game(root, name="demo"):
    game = root / "games" / name
    source = game / "game/tl/template/script.rpy"
    source.parent.mkdir(parents=True)
    source.write_text(TEMPLATE, encoding="utf-8")
    (game / "game/script.rpy").write_text(SCRIPT, encoding="utf-8")
    return game


def wait_terminal(port, token, deadline=20.0):
    end = time.time() + deadline
    last = {}
    while time.time() < end:
        code, last = call(port, token, "GET", "/api/translate/pipeline/status")
        if code == 200 and last["status"] in TERMINAL:
            return last
        time.sleep(0.05)
    raise AssertionError(f"流水线没在期限内收尾：{last}")


def subscribe_until_frame(port, token, marker, deadline=15.0):
    """订阅 /events，等出现含 marker 的 SSE 帧为止（测试后台线程）。"""
    frames = []
    got = threading.Event()

    def reader():
        req = urllib.request.Request(f"http://127.0.0.1:{port}/events")
        req.add_header("X-GG-Token", token)
        try:
            with urllib.request.urlopen(req, timeout=deadline) as resp:
                buf = b""
                while not got.is_set():
                    chunk = resp.read1(4096) if hasattr(resp, "read1") else resp.read(1)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n\n" in buf:
                        frame, buf = buf.split(b"\n\n", 1)
                        if marker.encode() in frame:
                            frames.append(frame)
                            got.set()
                            return
        except (urllib.error.URLError, OSError):
            pass  # 服务器关停时的读错误不必上报，靠 deadline 断言兜底

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    return got, frames


def test_glossary_endpoints_over_http(tmp_path):
    ws = Workspace(tmp_path)
    game = make_game(ws.root)
    server, token = make_server(0, workspace=ws, crypto=FakeCrypto())
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        code, data = call(port, token, "GET", "/api/translate/glossary?game=games/demo")
        assert code == 200 and data["glossary"] == {} and data["exists"] is False
        # PUT 写入并规整空白
        code, data = call(
            port,
            token,
            "PUT",
            "/api/translate/glossary",
            {"game": "games/demo", "glossary": {"勇者": "勇者大人", " x ": " y "}},
        )
        assert code == 200 and data["glossary"] == {"勇者": "勇者大人", "x": "y"}
        assert (game / "glossary.json").is_file()
        code, data = call(port, token, "GET", "/api/translate/glossary?game=games/demo")
        assert code == 200 and data["exists"] is True and data["glossary"]["勇者"] == "勇者大人"
        # 非法输入如实 422，不假装保存成功
        code, err = call(port, token, "PUT", "/api/translate/glossary", {"game": "games/demo"})
        assert_error(code, err, "invalid_glossary")
        code, err = call(
            port,
            token,
            "PUT",
            "/api/translate/glossary",
            {"game": "games/demo", "glossary": {"a": " "}},
        )
        assert_error(code, err, "invalid_glossary")
        code, err = call(
            port,
            token,
            "PUT",
            "/api/translate/glossary",
            {"game": "../escape", "glossary": {}},
        )
        assert_error(code, err, "path_outside_workspace")
        code, err = call(port, token, "GET", "/api/translate/glossary?game=games/missing")
        assert code == 404 and err["error"]["code"] == "not_found"
        # 清空 = 写入空对象，不删文件
        code, data = call(
            port, token, "PUT", "/api/translate/glossary", {"game": "games/demo", "glossary": {}}
        )
        assert code == 200 and data["glossary"] == {}
        assert (game / "glossary.json").is_file()
    finally:
        server.shutdown()


def test_chain_config_in_backends_surface(tmp_path):
    server, token = make_server(0, workspace=Workspace(tmp_path), crypto=FakeCrypto())
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        code, data = call(port, token, "GET", "/api/translate/backends")
        assert code == 200 and data["chain"] == {"refusal_threshold": 3, "retry_invalid": False}
        code, data = call(
            port,
            token,
            "POST",
            "/api/translate/backends",
            {"backends": [], "chain": {"refusal_threshold": 5, "retry_invalid": True}},
        )
        assert code == 200 and data["chain"] == {"refusal_threshold": 5, "retry_invalid": True}
        code, err = call(
            port,
            token,
            "POST",
            "/api/translate/backends",
            {"backends": [], "chain": {"refusal_threshold": 99}},
        )
        assert_error(code, err, "invalid_chain")
        code, err = call(
            port, token, "POST", "/api/translate/backends", {"backends": [], "chain": "x"}
        )
        assert_error(code, err, "invalid_chain")
    finally:
        server.shutdown()


def test_pipeline_switches_backend_after_refusals(tmp_path):
    """主后端整批拒答 → 减半重试仍拒 → 切下一个后端翻完 → SSE 见切换事件。"""
    ws = Workspace(tmp_path)
    make_game(ws.root)
    refused = MockLLM(replies=[REFUSAL] * 64)
    translated = MockLLM(replies=list(ZH.values()))  # 与模板条目顺序一致
    server, token = make_server(0, workspace=ws, crypto=FakeCrypto())
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    got_switch, frames = subscribe_until_frame(port, token, "backend_switch")
    try:
        code, _ = call(
            port,
            token,
            "POST",
            "/api/translate/backends",
            {
                "backends": [
                    {
                        "kind": "ollama",
                        "enabled": True,
                        "base_url": refused.base,
                        "model": "mock",
                        "priority": 10,
                    },
                    {
                        "kind": "openai_compatible",
                        "enabled": True,
                        "base_url": translated.base,
                        "model": "mock",
                        "priority": 20,
                    },
                ],
                "chain": {"refusal_threshold": 1},
            },
        )
        assert code == 200
        code, data = call(
            port,
            token,
            "POST",
            "/api/translate/pipeline/start",
            {"game": "games/demo", "backend": "ollama"},
        )
        assert code == 202, data
        final = wait_terminal(port, token)
        assert final["status"] == "completed" and final["translated"] == 4
        # 主后端：4 条首翻 + 减半重试 4 条；切过去的后端只翻剩余 4 条
        assert len(refused.requests) == 8 and len(translated.requests) == 4
        assert got_switch.wait(15), "SSE 没收到 backend_switch 事件"
        frame = frames[0].decode("utf-8")
        assert '"from": "ollama"' in frame and '"to": "openai_compatible"' in frame
        patch = ws.root / "games/demo/game/tl/gga_zh_hans/localization.rpy"
        assert '    new "设置"' in patch.read_text(encoding="utf-8")
    finally:
        server.shutdown()
        refused.close()
        translated.close()


def test_pipeline_start_rejects_invalid_glossary(tmp_path):
    ws = Workspace(tmp_path)
    make_game(ws.root)
    (ws.root / "games/demo/glossary.json").write_text("{broken", encoding="utf-8")
    server, token = make_server(0, workspace=ws, crypto=FakeCrypto())
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        code, err = call(
            port,
            token,
            "POST",
            "/api/translate/pipeline/start",
            {"game": "games/demo", "backend": "ollama"},
        )
        assert_error(code, err, "invalid_glossary")
        status = call(port, token, "GET", "/api/translate/pipeline/status")[1]
        assert status["error"]["code"] == "pipeline_not_found"  # 没带病开跑
    finally:
        server.shutdown()
