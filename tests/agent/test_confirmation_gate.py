"""#179 确认门：download/extract/deploy/localize_apply/unity apply
先计划卡、后一次性 token；无 token 拒绝、有 token 执行、重复拒绝、
篡改计划拒绝、token 不在 plan 里。MCP 与 API 同一套。"""

import json
import zipfile

import pytest

from gg_agent.agent.mcp_server import handle
from gg_agent.agent.tools import ConfirmationRequired, ToolRegistry, Workspace

RENPY_TEMPLATE = """translate template start_1:

    # e "Hello [player]!"
    e ""

translate template strings:

    old "Start"
    new ""
"""


def _ws(tmp_path):
    ws = Workspace(tmp_path / "ws")
    return ws, ToolRegistry(ws)


def _confirm(reg, plan):
    """模拟用户在本地确认面确认后发放 token（不经 MCP）。"""
    return reg.issue_confirmation(plan["plan_id"])


def test_plan_card_has_no_token_and_binds_params(tmp_path):
    _ws_obj, reg = _ws(tmp_path)
    plan = reg.action_plan("deploy", {"extracted": "extracted/G", "game_name": "G"})
    assert "confirmation_token" not in plan
    assert "G" in plan["summary"]
    other = reg.action_plan("deploy", {"extracted": "extracted/G", "game_name": "H"})
    assert other["plan_id"] != plan["plan_id"]
    with pytest.raises(ValueError):
        reg.action_plan("rm_rf", {})
    with pytest.raises(ValueError):
        reg.action_plan("deploy", {"extracted": "x"})


def test_deploy_gate_no_token_with_token_replay(tmp_path):
    ws, reg = _ws(tmp_path)
    src = ws.root / "extracted" / "G"
    src.mkdir(parents=True)
    (src / "game.exe").write_bytes(b"MZ")
    params = {"extracted": str(src), "game_name": "G"}
    with pytest.raises(ConfirmationRequired):
        reg.deploy(**params)  # 无计划无 token
    plan = reg.action_plan("deploy", params)
    with pytest.raises(ConfirmationRequired):
        reg.deploy(**params, plan=plan)  # 有计划无 token
    with pytest.raises(ConfirmationRequired):
        reg.deploy(**params, plan=plan, confirmation_token="forged")
    assert not (ws.root / "games" / "G").exists()
    token = _confirm(reg, plan)
    out = reg.deploy(**params, plan=plan, confirmation_token=token)
    assert (ws.root / "games" / "G" / "game.exe").exists() and out["path"]
    with pytest.raises(ConfirmationRequired):
        reg.deploy(**params, plan=plan, confirmation_token=token)  # 重复 token


def test_tampered_plan_rejected_even_with_token(tmp_path):
    ws, reg = _ws(tmp_path)
    src = ws.root / "extracted" / "G"
    src.mkdir(parents=True)
    (src / "a").write_text("1")
    plan = reg.action_plan("deploy", {"extracted": str(src), "game_name": "G"})
    token = _confirm(reg, plan)
    evil = {**plan, "params": {"extracted": str(src), "game_name": "Evil"}}
    with pytest.raises(ConfirmationRequired):
        reg.deploy(str(src), "Evil", plan=evil, confirmation_token=token)
    assert not (ws.root / "games" / "Evil").exists()


def test_extract_gate_real_zip(tmp_path):
    ws, reg = _ws(tmp_path)
    arc = ws.root / "downloads" / "game.zip"
    with zipfile.ZipFile(arc, "w") as z:
        z.writestr("game.exe", b"MZ" * 10)
    with pytest.raises(ConfirmationRequired):
        reg.extract(str(arc))
    plan = reg.action_plan("extract", {"archive": str(arc)})
    out = reg.extract(str(arc), plan=plan, confirmation_token=_confirm(reg, plan))
    assert any("game.exe" in f for f in out["files"])


def test_download_gate_rejects_without_token(tmp_path, monkeypatch):
    _ws_obj, reg = _ws(tmp_path)
    called = []
    monkeypatch.setattr(
        "gg_agent.agent.tools.download_with_fallbacks",
        lambda text, dest: called.append(text) or {"route": "direct", "path": "x"},
    )
    with pytest.raises(ConfirmationRequired):
        reg.download("https://example.com/g.zip")
    assert called == []  # 拒绝发生在真下载之前
    plan = reg.action_plan("download", {"text": "https://example.com/g.zip"})
    out = reg.download(
        "https://example.com/g.zip", plan=plan, confirmation_token=_confirm(reg, plan)
    )
    assert out["route"] == "direct" and called == ["https://example.com/g.zip"]


def test_localize_apply_gate_real_template(tmp_path):
    ws, reg = _ws(tmp_path)
    tl = ws.root / "games" / "demo" / "game" / "tl" / "template"
    tl.mkdir(parents=True)
    (tl / "script.rpy").write_text(RENPY_TEMPLATE, encoding="utf-8")
    preview = reg.localize_preview("games/demo", "template")
    translations = {u["id"]: u["text"].replace("Hello", "你好") for u in preview["units"]}
    params = {
        "project": "games/demo",
        "template": "template",
        "target": "zh_hans",
        "translations": translations,
    }
    with pytest.raises(ConfirmationRequired):
        reg.localize_apply(**params)
    plan = reg.action_plan("localize_apply", params)
    out = reg.localize_apply(**params, plan=plan, confirmation_token=_confirm(reg, plan))
    assert out["language"] == "gga_zh_hans"


def test_unity_apply_gate_rejects_without_token(tmp_path):
    _ws_obj, reg = _ws(tmp_path)
    params = {
        "project": "games/demo",
        "locale": "zh-CN",
        "table": "UI",
        "translations": {"1": "开始"},
    }
    with pytest.raises(ConfirmationRequired):
        reg.unity_localize_apply(**params)


def test_token_crosses_processes_via_workspace_store(tmp_path):
    """GUI/API 进程发放、MCP 进程消费：两个 Registry 实例共享工作区。"""
    ws, reg_gui = _ws(tmp_path)
    src = ws.root / "extracted" / "G"
    src.mkdir(parents=True)
    (src / "a").write_text("1")
    params = {"extracted": str(src), "game_name": "G"}
    plan = reg_gui.action_plan("deploy", params)
    token = _confirm(reg_gui, plan)
    reg_mcp = ToolRegistry(Workspace(ws.root))
    out = reg_mcp.deploy(**params, plan=plan, confirmation_token=token)
    assert out["path"]
    with pytest.raises(ConfirmationRequired):
        reg_mcp.deploy(**params, plan=plan, confirmation_token=token)


def test_mcp_surface_gate(tmp_path):
    ws, reg = _ws(tmp_path)
    src = ws.root / "extracted" / "G"
    src.mkdir(parents=True)
    (src / "a").write_text("1")

    def call(name, **args):
        r = handle(
            reg,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": args},
            },
        )
        return r["result"]

    denied = call("deploy", extracted=str(src), game_name="G")
    assert denied.get("isError") and "action_plan" in denied["content"][0]["text"]
    plan = json.loads(
        call("action_plan", action="deploy", params={"extracted": str(src), "game_name": "G"})[
            "content"
        ][0]["text"]
    )
    assert "confirmation_token" not in plan
    token = _confirm(reg, plan)
    ok = call("deploy", extracted=str(src), game_name="G", plan=plan, confirmation_token=token)
    assert not ok.get("isError")
    replay = call("deploy", extracted=str(src), game_name="G", plan=plan, confirmation_token=token)
    assert replay.get("isError")


def test_api_plan_confirm_execute_same_gate(tmp_path):
    """API 面与 MCP 同一套：plan 不含 token，未确认发不了 token，
    无 token 执行 403，确认后执行成功，重放 409。"""
    import threading
    import urllib.error
    import urllib.request

    from gg_agent.server import make_server

    srv, _ = make_server(token="t" * 24, workspace=tmp_path / "ws", pan_cmd=[])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def post(path, body):
        req = urllib.request.Request(
            base + path,
            data=json.dumps(body).encode(),
            method="POST",
            headers={"Content-Type": "application/json", "X-GG-Token": "t" * 24},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    try:
        src = tmp_path / "ws" / "extracted" / "G"
        src.mkdir(parents=True)
        (src / "a").write_text("1")
        code, data = post(
            "/api/actions/plan",
            {"action": "deploy", "params": {"extracted": str(src), "game_name": "G"}},
        )
        assert code == 200, data
        plan = data["plan"]
        assert "confirmation_token" not in plan
        code, _ = post("/api/actions/execute", {"plan_id": plan["plan_id"]})
        assert code == 403  # 无 token
        code, _ = post("/api/actions/confirm", {"plan_id": plan["plan_id"]})
        assert code in (400, 422)  # 未显式 confirmed
        code, data = post("/api/actions/confirm", {"plan_id": plan["plan_id"], "confirmed": True})
        assert code == 200, data
        code, data = post(
            "/api/actions/execute",
            {"plan_id": plan["plan_id"], "confirmation_token": data["confirmation_token"]},
        )
        assert code == 200 and data["action"] == "deploy", data
        assert (tmp_path / "ws" / "games" / "G" / "a").exists()
        code, _ = post(
            "/api/actions/execute",
            {"plan_id": plan["plan_id"], "confirmation_token": "x"},
        )
        assert code == 409  # 重放
    finally:
        srv.shutdown()
