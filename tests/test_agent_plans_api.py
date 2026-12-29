"""issue #179：界面侧的计划卡 API——列表 / 确认签发码 / 取消，真 HTTP。

计划由 ToolRegistry（模拟 MCP 进程）直接出卡，界面经 HTTP 确认与取消，
验证跨进程共享与错误码口径（404 plan_not_found / 409 plan_already_executed）。
HTTP 客户端复用 test_quarantine_api 的既有 Client（同一 token、同一形态）。
"""

import threading

import pytest

from gg_agent.agent.tools import ToolRegistry, Workspace
from gg_agent.server import make_server
from tests.test_quarantine_api import TOK, Client


@pytest.fixture()
def api(tmp_path):
    srv, _ = make_server(token=TOK, workspace=tmp_path / "ws", pan_cmd=[])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    client = Client(srv.server_address[1])
    ws = tmp_path / "ws"
    registry = ToolRegistry(Workspace(str(ws)))
    yield client, ws, registry
    srv.shutdown()


def test_list_empty(api):
    c, _ws, _reg = api
    code, data = c.get("/api/agent/mcp-plans")
    assert code == 200 and data["plans"] == []


def test_confirm_issues_code_and_lists_card(api):
    c, _ws, reg = api
    card = reg.download_plan("https://example.org/demo.zip")
    code, data = c.get("/api/agent/mcp-plans")
    assert code == 200 and len(data["plans"]) == 1
    only = data["plans"][0]
    assert only["plan_id"] == card["plan_id"] and only["kind"] == "download"
    assert only["summary"] == card["summary"]
    # 确认：签发一次性码
    code, data = c.post("/api/agent/mcp-plans/confirm", {"plan_id": card["plan_id"]})
    assert code == 200 and data["confirmation_code"]
    # 已确认状态回传给界面
    _, data = c.get("/api/agent/mcp-plans")
    assert data["plans"][0]["confirmed"] is True


def test_confirm_unknown_plan_is_404(api):
    c, _ws, _reg = api
    code, data = c.post("/api/agent/mcp-plans/confirm", {"plan_id": "f" * 16})
    assert code == 404 and data["error"]["code"] == "plan_not_found"


def test_cancel_then_confirm_is_404_and_list_clears(api):
    c, _ws, reg = api
    card = reg.download_plan("https://example.org/x.zip")
    code, data = c.post("/api/agent/mcp-plans/cancel", {"plan_id": card["plan_id"]})
    assert code == 200 and data["cancelled"] is True
    code, data = c.post("/api/agent/mcp-plans/confirm", {"plan_id": card["plan_id"]})
    assert code == 404 and data["error"]["code"] == "plan_not_found"
    code, data = c.get("/api/agent/mcp-plans")
    assert data["plans"] == []


def test_executed_plan_confirm_is_409(api):
    c, ws, reg = api
    archive = ws / "downloads" / "a.zip"
    archive.write_bytes(b"PK\x05\x06" + b"\x00" * 18)  # 空包魔数，inspect 可读
    card = reg.extract_plan(str(archive))
    code, payload = c.post("/api/agent/mcp-plans/confirm", {"plan_id": card["plan_id"]})
    assert code == 200
    code = payload["confirmation_code"]
    # 经注册表执行（与 MCP 进程同一读取路径）
    reg.extract_execute(card["plan_id"], code)
    code, data = c.post("/api/agent/mcp-plans/confirm", {"plan_id": card["plan_id"]})
    assert code == 409 and data["error"]["code"] == "plan_already_executed"
    code, data = c.get("/api/agent/mcp-plans")
    assert data["plans"] == []
