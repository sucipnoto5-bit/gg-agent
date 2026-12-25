"""ACP 可插拔内核（issue #56）：mock ACP agent 真子进程全流程。

覆盖：内核发现/降级、握手建会话、流式更新、权限批准与拒绝（不自批）、
fs 工作区边界、MCP 工具暴露形状、取消、侧车 HTTP 端点全链路。
"""

import json
import os
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from gg_agent.agent.acp import AgentSessionManager, discover_kernels
from gg_agent.server import make_server

MOCK = Path(__file__).parent / "mock_acp_agent.py"


def mock_env():
    return {"GG_AGENT_ACP_CMD": f"{sys.executable} {MOCK}"}


def wait_for(fn, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("等待超时")


def session_text(session):
    return "".join(
        e["data"]["update"]["content"]["text"]
        for e in session.public()["events"]
        if e["kind"] == "update"
        and e["data"]["update"].get("sessionUpdate") == "agent_message_chunk"
    )


def test_discover_kernels_custom_and_fallback():
    found = discover_kernels(mock_env())
    assert found[0]["id"] == "custom" and found[0]["available"]
    # PATH 里什么都没有：四内核全不可用，明说降级
    empty = discover_kernels({}, which=lambda _: None)
    assert [k["id"] for k in empty] == ["codex", "claude", "gemini", "dsh"]
    assert not any(k["available"] for k in empty)
    assert all(k["install_hint"] for k in empty)
    # DSH 走它自带的标准 ACP v1 服务端（dsh --profile acp），不是适配器
    dsh = next(k for k in empty if k["id"] == "dsh")
    assert dsh["command"] == ["dsh", "--profile", "acp"] and dsh["title"] == "DeepSeek Harness"


def test_manager_no_kernel_fallback_message(tmp_path):
    manager = AgentSessionManager(tmp_path, env={"PATH": ""})
    info = manager.kernels()
    # 本机可能真装了某个内核；只在确实没有时断言降级文案
    if not info["available"]:
        assert "本地指令" in info["fallback"]
        with pytest.raises(Exception, match="未检测到"):
            manager.create("不存在的内核")


def test_acp_full_flow_permission_and_fs(tmp_path):
    manager = AgentSessionManager(tmp_path, env=mock_env())
    session = manager.create()
    try:
        assert session.status == "idle"
        assert session.kernel_id == "custom"

        # 流式普通对话
        manager.prompt(session.id, "把海风来信装进游戏库")
        wait_for(lambda: session.status == "idle" and "海风来信" in session_text(session))

        # MCP 工具暴露形状：session/new 带 gg-agent mcp server
        manager.prompt(session.id, "MCP")
        wait_for(lambda: "mcpServers=" in session_text(session))
        assert '"name": "gg-agent"' in session_text(session)
        assert '"mcp"' in session_text(session)

        # 权限：Agent 请求后必须等用户，不自批
        manager.prompt(session.id, "权限测试")
        pending = wait_for(lambda: session.public()["pending_permissions"] or None)
        assert pending[0]["tool_call"]["title"].startswith("删除")
        time.sleep(0.3)
        assert session.status == "running"  # 没批就一直等
        manager.resolve_permission(session.id, pending[0]["request_id"], "allow_once")
        wait_for(lambda: session.status == "idle")
        assert "allow_once" in session_text(session)

        # 权限拒绝：option_id=None -> cancelled
        manager.prompt(session.id, "权限测试二")
        pending = wait_for(lambda: session.public()["pending_permissions"] or None)
        manager.resolve_permission(session.id, pending[0]["request_id"], None)
        wait_for(lambda: session.status == "idle")
        assert "cancelled" in session_text(session)

        # fs 越界读被拒；工作区内写成功
        manager.prompt(session.id, "越界读")
        wait_for(lambda: "越界读结果：被拒" in session_text(session))
        (tmp_path / "downloads").mkdir(exist_ok=True)
        manager.prompt(session.id, "写文件")
        wait_for(lambda: "写文件结果：成功" in session_text(session))
        assert (tmp_path / "downloads" / "agent-note.txt").read_text(
            encoding="utf-8"
        ) == "云工到此一游"

        # 事件序号单调递增，可按 after_seq 补齐
        seqs = [e["seq"] for e in session.public()["events"]]
        assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
        tail = session.public(after_seq=seqs[-2])["events"]
        assert [e["seq"] for e in tail] == seqs[-1:]
    finally:
        manager.close_all()


def test_acp_cancel(tmp_path):
    manager = AgentSessionManager(tmp_path, env=mock_env())
    session = manager.create()
    try:
        manager.prompt(session.id, "慢任务")
        wait_for(lambda: "开始慢任务" in session_text(session))
        manager.cancel(session.id)
        wait_for(lambda: session.status == "idle")
        kinds = [e["kind"] for e in session.public()["events"]]
        assert "cancel_requested" in kinds and "turn_done" in kinds
        done = [e for e in session.public()["events"] if e["kind"] == "turn_done"]
        assert done[-1]["data"]["stop_reason"] == "cancelled"
    finally:
        manager.close_all()


def test_sidecar_agent_endpoints(tmp_path):
    server, token = make_server(workspace=tmp_path / "ws", token="t", agent_env=mock_env())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(method, path, body=None):
        req = urllib.request.Request(
            base + path,
            method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"X-GG-Token": token, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    try:
        code, kernels = call("GET", "/api/agent/kernels")
        assert code == 200 and kernels["available"] and kernels["fallback"] is None

        code, created = call("POST", "/api/agent/sessions", {})
        assert code == 201
        sid = created["session"]["id"]
        assert created["session"]["status"] == "idle"

        code, _ = call("POST", f"/api/agent/sessions/{sid}/prompt", {"text": "你好"})
        assert code == 202

        def done():
            _, got = call("GET", f"/api/agent/sessions/{sid}")
            s = got["session"]
            return s if s["status"] == "idle" and s["seq"] > 2 else None

        session = wait_for(done)
        texts = [
            e["data"]["update"]["content"]["text"]
            for e in session["events"]
            if e["kind"] == "update"
        ]
        assert "你好" in "".join(texts)

        # 权限经 HTTP 批准
        call("POST", f"/api/agent/sessions/{sid}/prompt", {"text": "权限"})
        pending = wait_for(
            lambda: (
                call("GET", f"/api/agent/sessions/{sid}")[1]["session"]["pending_permissions"]
                or None
            )
        )
        code, _ = call(
            "POST",
            f"/api/agent/sessions/{sid}/permission",
            {"request_id": pending[0]["request_id"], "option_id": None},
        )
        assert code == 200
        wait_for(done)

        code, _ = call("POST", f"/api/agent/sessions/{sid}/close", {})
        assert code == 200
        code, err = call("GET", "/api/agent/sessions/deadbeef")
        assert code == 404 and err["error"]["code"] == "agent_session_not_found"
    finally:
        server.shutdown()
        server.server_close()


def test_mcp_servers_env_carries_pythonpath(tmp_path):
    """真机实测 #132：内核在工作区启动 MCP 子进程，包未安装时
    -m gg_agent 找不到模块握手断。env 必须带包所在目录。"""
    from gg_agent.agent.acp import mcp_servers_for

    servers = mcp_servers_for(tmp_path)
    env = {e["name"]: e["value"] for e in servers[0]["env"]}
    assert "PYTHONPATH" in env
    assert (Path(env["PYTHONPATH"].split(os.pathsep)[0]) / "gg_agent").is_dir()


def test_mcp_servers_read_only_flag(tmp_path):
    from gg_agent.agent.acp import mcp_servers_for

    servers = mcp_servers_for(tmp_path, read_only=True)
    assert servers[0]["args"][-1] == "--read-only"


def test_acp_analyze_uninstall_is_read_only_and_cleans_session(tmp_path):
    game = tmp_path / "ws" / "games" / "DemoGame"
    game.mkdir(parents=True)
    (game / "game.exe").write_bytes(b"MZ")
    ext = tmp_path / "External" / "DemoGame"
    ext.mkdir(parents=True)
    (ext / "save.dat").write_bytes(b"x")
    env = {**mock_env(), "GG_AGENT_MOCK_AI_PATH": str(ext)}
    manager = AgentSessionManager(tmp_path / "ws", env=env)
    try:
        result = manager.analyze_uninstall("DemoGame", str(game), [])
        assert result["kernel"] == "custom"
        payload = json.loads(result["text"])
        assert payload["candidates"][0]["path"] == str(ext)
        assert manager.sessions == {}
        session = manager.create(read_only=True)
        manager.prompt(session.id, "写文件")
        wait_for(lambda: session.status == "idle" and "写文件结果" in session_text(session))
        assert "失败" in session_text(session)
    finally:
        manager.close_all()
