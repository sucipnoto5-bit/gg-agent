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
    assert [k["id"] for k in empty] == [
        "codex",
        "claude",
        "gemini",
        "dsh",
        "codebuddy",
        "atomcode",
        "opencode",
    ]
    assert not any(k["available"] for k in empty)
    assert all(k["install_hint"] for k in empty)
    # 每个内核都带一键安装命令与登录方式，界面靠它们弹安装/登录引导
    assert all(isinstance(k["install"], list) for k in empty)
    assert all(k["login"]["kind"] in {"browser", "manual", "api_key", "none"} for k in empty)
    assert next(k for k in empty if k["id"] == "codex")["install"] == [
        ["npm", "install", "-g", "@agentclientprotocol/codex-acp"]
    ]
    assert next(k for k in empty if k["id"] == "codex")["login"]["command"] == ["codex", "login"]
    assert next(k for k in empty if k["id"] == "claude")["login"]["kind"] == "browser"
    assert next(k for k in empty if k["id"] == "dsh")["login"]["kind"] == "api_key"
    assert next(k for k in empty if k["id"] == "opencode")["command"] == ["opencode", "acp"]
    assert next(k for k in empty if k["id"] == "opencode")["install"] == [
        ["npm", "install", "-g", "opencode-ai"]
    ]
    atomcode = next(k for k in empty if k["id"] == "atomcode")
    assert atomcode["command"] == ["atomcode", "acp", "--no-telemetry"]
    # DSH 走它自带的标准 ACP v1 服务端（dsh --profile acp），不是适配器
    dsh = next(k for k in empty if k["id"] == "dsh")
    assert dsh["command"] == ["dsh", "--profile", "acp"] and dsh["title"] == "DeepSeek Harness"
    # CodeBuddy CLI 自带 `--acp` stdio 入口
    codebuddy = next(k for k in empty if k["id"] == "codebuddy")
    assert codebuddy["command"] == ["codebuddy", "--acp"]
    assert codebuddy["title"] == "CodeBuddy"
    found = discover_kernels(
        {}, which=lambda name: "C:/npm/codebuddy.CMD" if name == "codebuddy" else None
    )
    assert next(k for k in found if k["id"] == "codebuddy")["available"]


def test_acp_child_env_drops_host_injected_codebuddy_vars():
    """宿主注入的 WorkBuddy 内部 CODEBUDDY_* 变量不能透传给内核，用户配置项保留。"""
    from gg_agent.agent.acp import _child_env

    env = _child_env(
        {
            "CODEBUDDY_FORCE_LITE_WB_BUNDLE": "1",
            "CODEBUDDY_CURRENT_MODEL_ID": "deepseek-v4.1-flash",
            "CODEBUDDY_API_KEY": "user-key",
            "KEEP_ME": "yes",
        }
    )
    assert "CODEBUDDY_FORCE_LITE_WB_BUNDLE" not in env
    assert "CODEBUDDY_CURRENT_MODEL_ID" not in env
    assert env["CODEBUDDY_API_KEY"] == "user-key"
    assert env["KEEP_ME"] == "yes"
    assert env["PYTHONIOENCODING"] == "utf-8"


def test_create_spawns_resolved_binary_path(tmp_path, monkeypatch):
    """Windows 上 npm 内核是 .CMD 包装器：必须用解析后的完整路径启动。"""
    import gg_agent.agent.acp as acp

    captured = {}

    class FakeClient:
        def __init__(self, command, **kwargs):
            captured["command"] = command

        def request(self, method, params, timeout=0):
            if method == "initialize":
                return {"agentInfo": {"name": "fake"}}
            if method == "session/new":
                return {"sessionId": "s1"}
            return {}

        def close(self):
            pass

    monkeypatch.setattr(acp, "AcpClient", FakeClient)
    monkeypatch.setattr(
        acp,
        "discover_kernels",
        lambda env=None: [
            {
                "id": "custom",
                "title": "自定义 ACP 内核",
                "command": ["fake-kernel", "--acp"],
                "available": True,
                "path": r"C:\tools\fake-kernel.CMD",
                "install_hint": "",
            }
        ],
    )
    manager = AgentSessionManager(tmp_path, env={})
    session = manager.create()
    assert session.status == "idle"
    assert captured["command"] == [r"C:\tools\fake-kernel.CMD", "--acp"]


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


def test_sidecar_agent_endpoints(tmp_path, monkeypatch):
    monkeypatch.setenv("GG_AGENT_CONFIG", str(tmp_path / "preferences" / "workspaces.json"))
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

        def tools_enabled(result):
            status, payload = result
            assert status == 200
            assert [item["id"] for item in payload["servers"]] == [
                "gg-agent",
                "gg-fetch",
                "gg-filesystem",
                "gg-browser",
            ]
            return payload["servers"][0]["enabled"]

        assert tools_enabled(call("GET", "/api/agent/mcp-servers"))
        toggle = "/api/agent/mcp-servers/toggle"
        code, error = call("POST", toggle, {"id": "playwright", "enabled": True})
        assert code == 422 and error["error"]["code"] == "unknown_mcp_server"
        assert not tools_enabled(call("POST", toggle, {"id": "gg-agent", "enabled": False}))
        assert not tools_enabled(call("GET", "/api/agent/mcp-servers"))
        assert tools_enabled(call("POST", toggle, {"id": "gg-agent", "enabled": True}))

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


def test_sidecar_kernel_setup_endpoints(tmp_path, monkeypatch):
    """未安装内核的安装/登录/连接测试端点：未知内核 422，手动登录不跑命令。"""
    monkeypatch.setenv("GG_AGENT_CONFIG", str(tmp_path / "preferences" / "workspaces.json"))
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
        assert code == 200
        custom = kernels["kernels"][0]
        assert custom["id"] == "custom" and custom["install"] == []
        assert custom["login"] == {"kind": "none", "command": [], "hint": ""}
        for bad in ({}, {"id": ""}, {"id": 3}):
            code, err = call("POST", "/api/agent/kernels/install", bad)
            assert code == 422 and err["error"]["code"] == "invalid_kernel"
        code, err = call("POST", "/api/agent/kernels/install", {"id": "nope"})
        assert code == 422 and err["error"]["code"] == "unknown_kernel"
        code, err = call("POST", "/api/agent/kernels/login", {"id": "nope"})
        assert code == 422 and err["error"]["code"] == "unknown_kernel"
        code, err = call("POST", "/api/agent/kernels/test", {"id": "nope"})
        assert code == 422 and err["error"]["code"] == "unknown_kernel"
        # gemini 是手动登录：不跑命令，返回说明
        code, login = call("POST", "/api/agent/kernels/login", {"id": "gemini"})
        assert code == 202 and login["started"] is False and login["manual"] is True
        assert "gemini" in login["hint"]
        # 连接测试：mock_env 下只有 custom 内核，gemini 还没装
        code, result = call("POST", "/api/agent/kernels/test", {"id": "gemini"})
        assert code == 200 and result["ok"] is False and result["login_required"] is False
        assert "还没检测到" in result["message"]
    finally:
        server.shutdown()
        server.server_close()


def test_published_events_carry_timestamps(tmp_path):
    """前端要按事件时间戳算一轮用时：广播负载必须带 ts。"""
    published = []
    manager = AgentSessionManager(
        tmp_path, publish=lambda kind, data: published.append((kind, data)), env=mock_env()
    )
    session = manager.create()
    try:
        manager.prompt(session.id, "你好")
        wait_for(
            lambda: any(
                kind == "agent" and data["event_kind"] == "turn_done" for kind, data in published
            )
        )
        agent_events = [data for kind, data in published if kind == "agent"]
        assert all(isinstance(data.get("ts"), float) for data in agent_events)
        user = next(data for data in agent_events if data["event_kind"] == "user")
        done = next(data for data in agent_events if data["event_kind"] == "turn_done")
        assert done["ts"] >= user["ts"]
    finally:
        manager.close_all()


def test_tool_toggle_reaches_new_acp_sessions(tmp_path):
    from gg_agent.agent.mcp_registry import save_toggle

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manager = AgentSessionManager(workspace, env=mock_env())

    def read_mcp_names():
        session = manager.create()
        assert session.status == "idle"
        try:
            manager.prompt(session.id, "MCP")
            text = wait_for(lambda: session.status == "idle" and session_text(session))
            return [server["name"] for server in json.loads(text.split("mcpServers=", 1)[1])]
        finally:
            manager.close(session.id)

    try:
        # 默认策略：gg-agent+fetch 开，fs 关，浏览器未安装不挂
        assert read_mcp_names() == ["gg-agent", "gg-fetch"]
        save_toggle(workspace, "gg-agent", False)
        save_toggle(workspace, "gg-fetch", False)
        assert read_mcp_names() == []
        save_toggle(workspace, "gg-agent", True)
        assert read_mcp_names() == ["gg-agent"]
    finally:
        manager.close_all()


def test_mcp_servers_env_carries_pythonpath(tmp_path):
    """真机实测 #132：内核在工作区启动 MCP 子进程，包未安装时
    -m gg_agent 找不到模块握手断。env 必须带包所在目录。"""
    from gg_agent.agent.acp import mcp_servers_for

    servers = mcp_servers_for(tmp_path)
    env = {e["name"]: e["value"] for e in servers[0]["env"]}
    assert "PYTHONPATH" in env
    assert (Path(env["PYTHONPATH"].split(os.pathsep)[0]) / "gg_agent").is_dir()


def test_model_selection_switch_and_quota_fallback(tmp_path):
    manager = AgentSessionManager(tmp_path, env=mock_env())
    session = manager.create("custom", model_id="mock-flash")
    try:
        assert session.model_id == "mock-flash"
        assert [m["id"] for m in session.models] == ["mock-default", "mock-quota", "mock-flash"]
        assert session.public()["model_id"] == "mock-flash"

        manager.prompt(session.id, "只查模型")
        wait_for(lambda: "当前模型：mock-flash" in session_text(session))

        # 用户显式切回默认模型（默认模型在限流切换提示词下会 429）
        manager.set_model(session.id, "mock-default")
        assert session.model_id == "mock-default"
        done_before = sum(1 for e in session.public()["events"] if e["kind"] == "turn_done")

        # 触发限流：自动切到 flash 轻量模型并成功收尾，发 model_changed 事件
        manager.prompt(session.id, "测试限流切换")
        wait_for(
            lambda: (
                sum(1 for e in session.public()["events"] if e["kind"] == "turn_done") > done_before
                and session.status == "idle"
            )
        )
        assert session.model_id == "mock-flash"
        kinds = [e["kind"] for e in session.public()["events"]]
        assert "model_changed" in kinds
        assert session_text(session).endswith("收到：测试限流切换")

        # 全模型限流：有界重试后报 turn_failed 且不崩溃会话进程
        fail_before = sum(1 for e in session.public()["events"] if e["kind"] == "turn_failed")
        manager.prompt(session.id, "全模型限流")
        wait_for(
            lambda: (
                sum(1 for e in session.public()["events"] if e["kind"] == "turn_failed")
                > fail_before
            )
        )
        fails = [e for e in session.public()["events"] if e["kind"] == "turn_failed"]
        assert "429" in fails[-1]["data"]["error"]
        assert session.client.alive
    finally:
        manager.close_all()


def test_set_model_rejects_unknown_and_busy(tmp_path):
    manager = AgentSessionManager(tmp_path, env=mock_env())
    session = manager.create()
    try:
        with pytest.raises(Exception, match="内核不支持模型"):
            manager.set_model(session.id, "不存在-model")
        session.status = "running"
        with pytest.raises(Exception, match="还在跑"):
            manager.set_model(session.id, "mock-flash")
    finally:
        session.status = "idle"
        manager.close_all()


def test_model_fallback_via_config_option_and_extract_from_config_options(tmp_path, monkeypatch):
    import gg_agent.agent.acp as acp

    models, current = acp._extract_models(
        {
            "configOptions": [
                {
                    "id": "model",
                    "category": "model",
                    "currentValue": "m1",
                    "options": [{"value": "m1", "name": "M1"}, {"value": "m2", "name": "M2"}],
                }
            ]
        }
    )
    assert current == "m1" and [m["id"] for m in models] == ["m1", "m2"]

    calls = []

    class FakeClient:
        def __init__(self, command, **kwargs):
            pass

        def request(self, method, params, timeout=0):
            calls.append((method, params))
            if method == "initialize":
                return {}
            if method == "session/new":
                return {
                    "sessionId": "s1",
                    "configOptions": [
                        {
                            "id": "model",
                            "category": "model",
                            "currentValue": "m1",
                            "options": [{"value": "m1"}, {"value": "m2"}],
                        }
                    ],
                }
            if method == "session/set_model":
                raise acp.AcpError("ACP session/set_model 失败：Method not found", code=-32601)
            return {}

        @property
        def alive(self):
            return True

        def close(self):
            pass

    monkeypatch.setattr(acp, "AcpClient", FakeClient)
    monkeypatch.setattr(
        acp,
        "discover_kernels",
        lambda env=None: [
            {
                "id": "custom",
                "title": "fake",
                "command": ["fake", "--acp"],
                "available": True,
                "path": "/bin/fake",
                "install_hint": "",
            }
        ],
    )
    manager = AgentSessionManager(tmp_path, env={})
    s = manager.create(model_id="m2")
    assert s.model_id == "m2" and s.models[0]["id"] == "m1"
    assert any(m == "session/set_config_option" for m, _ in calls)

    manager.set_model(s.id, "m1")
    assert s.model_id == "m1"


def test_sidecar_agent_model_endpoints(tmp_path):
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
        code, created = call("POST", "/api/agent/sessions", {"model_id": "mock-flash"})
        assert code == 201 and created["session"]["model_id"] == "mock-flash"
        sid = created["session"]["id"]
        assert len(created["session"]["models"]) == 3

        code, bad = call("POST", f"/api/agent/sessions/{sid}/model", {"model_id": "unknown"})
        assert code == 409 and bad["error"]["code"] == "agent_model_rejected"
        code, _ = call("POST", f"/api/agent/sessions/{sid}/model", {"model_id": 123})
        assert code == 422

        code, ok = call("POST", f"/api/agent/sessions/{sid}/model", {"model_id": "mock-quota"})
        assert code == 200 and ok["session"]["model_id"] == "mock-quota"
        code, _ = call("POST", f"/api/agent/sessions/{sid}/model", {"model_id": "mock-flash"})
        assert code == 200

        code, bad_create = call("POST", "/api/agent/sessions", {"model_id": "nope-model"})
        assert code == 422 and bad_create["error"]["code"] == "invalid_model_id"
    finally:
        server.shutdown()
        server.server_close()


def test_prompt_handoff_wraps_wire_text_but_stores_clean_user_event(tmp_path):
    from gg_agent.agent.acp import build_handoff_prompt

    handoff = "用户：我们刚买了游戏A\n助手：已记住游戏A在D盘"
    text = "现在接着玩第二个游戏"
    wrapped = build_handoff_prompt(text, handoff)
    assert handoff in wrapped and text in wrapped
    assert "不要逐字复述" in wrapped

    manager = AgentSessionManager(tmp_path, env=mock_env())
    session = manager.create()
    try:
        manager.prompt(session.id, text, handoff=handoff)
        wait_for(
            lambda: session.status == "idle" and "现在接着玩第二个游戏" in session_text(session)
        )
        pub = session.public()
        # 内核收到的是包装后的交接文本（mock 回显 收到：wire_text）
        assert "【会话交接 · 背景继承】" in session_text(session)
        assert "已记住游戏A在D盘" in session_text(session)
        # user 事件只存干净原话，并记录交接长度
        users = [e for e in pub["events"] if e["kind"] == "user"]
        assert len(users) == 1
        assert users[0]["data"]["text"] == text
        assert users[0]["data"]["handoff_chars"] == len(handoff)

        # 第二轮不带 handoff：不再重复注入
        before_seq = session.seq
        manager.prompt(session.id, "第二轮不带交接")
        wait_for(
            lambda: any(
                e["kind"] == "turn_done" and e["seq"] > before_seq
                for e in session.public()["events"]
            )
        )
        new_users = [
            e for e in session.public()["events"] if e["kind"] == "user" and e["seq"] > before_seq
        ]
        assert new_users[0]["data"] == {"text": "第二轮不带交接"}
        assert "第二轮不带交接" in session_text(session)
        assert "第二轮不带交接\n\n----- 交接背景结束" not in session_text(session)
    finally:
        manager.close_all()


def test_set_model_falls_back_to_config_option_on_atomcode_unhandled(tmp_path, monkeypatch):
    monkeypatch.setenv("MOCK_CONFIG_ONLY_MODELS", "1")
    manager = AgentSessionManager(tmp_path, env=mock_env())
    session = manager.create()
    try:
        # AtomCode 风格：set_model 返回 -32603 + data="unhandled request"，须回退 set_config_option
        manager.set_model(session.id, "mock-flash")
        assert session.model_id == "mock-flash"
        manager.prompt(session.id, "只查模型")
        wait_for(
            lambda: session.status == "idle" and "当前模型：mock-flash" in session_text(session)
        )

        # 限流自动切换模型也走同一个 _apply_model，同样能在 config-only 内核上生效
        manager.set_model(session.id, "mock-default")
        before_seq = session.seq
        manager.prompt(session.id, "测试限流切换")
        wait_for(
            lambda: any(
                e["kind"] == "turn_done" and e["seq"] > before_seq
                for e in session.public()["events"]
            )
        )
        assert session.model_id == "mock-flash"
        changed = [
            e
            for e in session.public()["events"]
            if e["kind"] == "model_changed" and e["seq"] > before_seq
        ]
        assert changed and changed[-1]["data"]["reason"] == "quota_fallback"
    finally:
        manager.close_all()


def test_sidecar_prompt_handoff_validation(tmp_path):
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
        _, created = call("POST", "/api/agent/sessions", {})
        sid = created["session"]["id"]
        code, _ = call("POST", f"/api/agent/sessions/{sid}/prompt", {"text": "hi", "handoff": 123})
        assert code == 422
        code, _ = call(
            "POST", f"/api/agent/sessions/{sid}/prompt", {"text": "hi", "handoff": "x" * 24001}
        )
        assert code == 422
        code, ok = call(
            "POST",
            f"/api/agent/sessions/{sid}/prompt",
            {"text": "你好", "handoff": "用户：之前的背景"},
        )
        assert code == 202
        users = [e for e in ok["session"]["events"] if e["kind"] == "user"]
        assert users and users[-1]["data"]["text"] == "你好"
        assert users[-1]["data"].get("handoff_chars") == len("用户：之前的背景")
    finally:
        server.shutdown()
        server.server_close()
