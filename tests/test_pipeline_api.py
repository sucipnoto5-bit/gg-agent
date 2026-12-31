"""#240 T1 整包翻译流水线侧车端点真 HTTP：start/status/cancel/rollback/sample。

全部离线：翻译后端经 pipeline_translator 注入假实现，绝不真调网络。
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


def make_game(root, name="demo", count=0):
    game = root / "games" / name
    if count:
        body = "".join(f'    old "Menu {i}"\n    new ""\n' for i in range(count))
        text = "translate template strings:\n\n" + body
    else:
        text = TEMPLATE
    source = game / "game/tl/template/script.rpy"
    source.parent.mkdir(parents=True)
    source.write_text(text, encoding="utf-8")
    (game / "game/script.rpy").write_text(SCRIPT, encoding="utf-8")
    return game


def menu_zh(text):
    return "菜单" + text.split()[1]


def injected_translator(zh_of, calls, gate=None, gate_after=24):
    """假后端工厂：前 gate_after 条直接翻，之后等 gate 放行（测取消用）。"""
    lock = threading.Lock()

    def translator(target, backend):
        def batch_fn(batch):
            with lock:
                seen = len(calls)
                calls.extend(unit.id for unit in batch)
                wait = gate is not None and seen >= gate_after
            if wait:
                assert gate.wait(timeout=30), "测试门没在期限内放行"
            return {unit.id: zh_of(unit.text) for unit in batch}

        return batch_fn

    return translator


def wait_terminal(port, token, deadline=20.0):
    end = time.time() + deadline
    last = {}
    while time.time() < end:
        code, last = call(port, token, "GET", "/api/translate/pipeline/status")
        if code == 200 and last["status"] in TERMINAL:
            return last
        time.sleep(0.05)
    raise AssertionError(f"流水线没在期限内收尾：{last}")


def wait_batch_submitted(calls, count, deadline=10.0):
    """等第一批真正提交进后端（calls 在 gate 等待前记录）。

    只等 status=running 不够：那个状态在进循环前就写了，Windows runner
    上线程调度慢时，「取消→放门」可能在 worker 进循环前就跑完，边界
    检查直接看到取消标志，断言 (24, 0) 就挂成 (0, 0)。等 calls 满数才
    证明 worker 已经卡在门里，三个平台时序都确定。
    """
    end = time.time() + deadline
    while time.time() < end:
        if len(calls) >= count:
            return
        time.sleep(0.02)
    raise AssertionError(f"第一批没在期限内提交进后端：{len(calls)}/{count}")


def test_pipeline_lifecycle_over_http(tmp_path):
    ws = Workspace(tmp_path)
    make_game(ws.root)
    calls = []
    server, token = make_server(
        0,
        workspace=ws,
        crypto=FakeCrypto(),
        pipeline_translator=injected_translator(lambda t: ZH[t], calls),
    )
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        code, data = call(
            port, token, "POST", "/api/translate/pipeline/start", {"game": "games/demo"}
        )
        assert code == 202, data
        assert data["accepted"] is True and data["status"] == "running"
        final = wait_terminal(port, token)
        assert final["status"] == "completed" and (final["total"], final["translated"]) == (4, 4)
        assert final["failed"] == 0 and final["stage"] == "done"
        assert final["patch"].endswith("gga_zh_hans")
        patch = ws.root / "games/demo/game/tl/gga_zh_hans/localization.rpy"
        assert '    new "设置"' in patch.read_text(encoding="utf-8")
        # 抽检：原文/译文成对，同种子可复现，count 非法如实拒绝
        code, sample = call(port, token, "GET", "/api/translate/pipeline/sample?count=2&seed=7")
        assert code == 200 and sample["count"] == 2
        for item in sample["items"]:
            assert item["translation"] == ZH[item["source"]]
        repeat = call(port, token, "GET", "/api/translate/pipeline/sample?count=2&seed=7")[1]
        assert repeat == sample
        code, err = call(port, token, "GET", "/api/translate/pipeline/sample?count=abc")
        assert_error(code, err, "invalid_count")
        code, err = call(port, token, "GET", "/api/translate/pipeline/sample?count=0")
        assert_error(code, err, "invalid_count")
        # 回滚：游戏目录还原，补丁进工作区备份区
        code, rolled = call(port, token, "POST", "/api/translate/pipeline/rollback", {})
        assert code == 200 and rolled["status"] == "rolled_back"
        assert not (ws.root / "games/demo/game/tl/gga_zh_hans").exists()
        backups = list((ws.root / "backups" / "translate-pipeline").iterdir())
        assert len(backups) == 1 and (backups[0] / "localization.rpy").is_file()
        # 回滚后重开：译文走缓存，后端一次都不用再调
        calls_before = len(calls)
        code, data = call(
            port, token, "POST", "/api/translate/pipeline/start", {"game": "games/demo"}
        )
        assert code == 202
        assert wait_terminal(port, token)["status"] == "completed"
        assert len(calls) == calls_before
    finally:
        server.shutdown()


def test_pipeline_cancel_then_resume_over_http(tmp_path):
    ws = Workspace(tmp_path)
    make_game(ws.root, count=30)  # 30 条 → 两批（24+6）
    calls = []
    gate = threading.Event()
    server, token = make_server(
        0,
        workspace=ws,
        crypto=FakeCrypto(),
        pipeline_translator=injected_translator(menu_zh, calls, gate=gate, gate_after=0),
    )
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        code, data = call(
            port, token, "POST", "/api/translate/pipeline/start", {"game": "games/demo"}
        )
        assert code == 202, data
        wait_batch_submitted(calls, 24)  # 第一批已提交并被测试门挡住，尚未记账
        code, err = call(
            port, token, "POST", "/api/translate/pipeline/start", {"game": "games/demo"}
        )
        assert_error(code, err, "pipeline_running")
        code, data = call(port, token, "POST", "/api/translate/pipeline/cancel", {})
        assert code == 200 and data["cancel_requested"] is True
        gate.set()  # 当前批次翻完收尾，下一批前停下
        final = wait_terminal(port, token)
        assert final["status"] == "cancelled" and (final["translated"], final["failed"]) == (24, 0)
        assert not (ws.root / "games/demo/game/tl/gga_zh_hans").exists()
        # 重新开始：只补第二批 6 条，24 条已完成的不重翻
        code, data = call(
            port, token, "POST", "/api/translate/pipeline/start", {"game": "games/demo"}
        )
        assert code == 202
        final = wait_terminal(port, token)
        assert final["status"] == "completed" and final["translated"] == 30
        assert len(calls) == 30 and len(set(calls)) == 30
    finally:
        server.shutdown()


def test_pipeline_error_paths_over_http(tmp_path):
    ws = Workspace(tmp_path)
    server, token = make_server(0, workspace=ws, crypto=FakeCrypto())  # 不注入：走生产默认后端
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        code, err = call(port, token, "GET", "/api/translate/pipeline/status")
        assert_error(code, err, "pipeline_not_found")
        code, err = call(port, token, "GET", "/api/translate/pipeline/sample")
        assert_error(code, err, "pipeline_not_found")
        code, err = call(port, token, "POST", "/api/translate/pipeline/rollback", {})
        assert_error(code, err, "pipeline_not_found")
        code, err = call(port, token, "POST", "/api/translate/pipeline/cancel", {})
        assert_error(code, err, "pipeline_not_running")
        (ws.root / "games" / "plain").mkdir(parents=True)
        code, err = call(
            port, token, "POST", "/api/translate/pipeline/start", {"game": "games/plain"}
        )
        assert_error(code, err, "no_translate_template")
        code, err = call(
            port, token, "POST", "/api/translate/pipeline/start", {"game": "../escape"}
        )
        assert_error(code, err, "path_outside_workspace")
        make_game(ws.root)
        code, err = call(
            port,
            token,
            "POST",
            "/api/translate/pipeline/start",
            {"game": "games/demo", "target": "gga_x"},
        )
        assert_error(code, err, "invalid_target")
        extra = ws.root / "games/demo/game/tl/template_en/script.rpy"
        extra.parent.mkdir(parents=True)
        extra.write_text(TEMPLATE, encoding="utf-8")
        code, err = call(
            port, token, "POST", "/api/translate/pipeline/start", {"game": "games/demo"}
        )
        assert_error(code, err, "template_ambiguous")
        # 生产默认后端：不点名 kind 是入参错；点名的后端没启用就 409 指路，不静默换
        code, err = call(
            port,
            token,
            "POST",
            "/api/translate/pipeline/start",
            {"game": "games/demo", "template": "template"},
        )
        assert_error(code, err, "invalid_backend_kind")
        code, err = call(
            port,
            token,
            "POST",
            "/api/translate/pipeline/start",
            {"game": "games/demo", "template": "template", "backend": "ollama"},
        )
        assert_error(code, err, "backend_disabled")
    finally:
        server.shutdown()
