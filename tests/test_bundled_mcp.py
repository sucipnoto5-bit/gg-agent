"""#101 内置 MCP：注册表/开关/ACP 组装 + fetch/fs 真子进程全链路。"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from gg_agent.agent.mcp_extra import WorkspaceFs, fetch_url
from gg_agent.agent.mcp_registry import (
    build_acp_mcp_servers,
    list_servers,
    save_toggle,
)
from gg_agent.agent.tools import ToolRegistry, Workspace


def test_registry_defaults(tmp_path: Path):
    # #198 第 2 片默认策略：gg-agent/fetch 默认开，fs 默认关，
    # 浏览器控制预制清单未安装默认关（不假装已装）。
    servers = {item["id"]: item for item in list_servers(tmp_path)["servers"]}
    assert list(servers) == ["gg-agent", "gg-fetch", "gg-filesystem", "gg-browser"]
    assert servers["gg-agent"]["enabled"] is True
    assert servers["gg-fetch"]["enabled"] is True
    assert servers["gg-filesystem"]["enabled"] is False
    assert servers["gg-filesystem"]["default_enabled"] is False
    browser = servers["gg-browser"]
    assert browser["enabled"] is False and browser["installed"] is False
    assert "npx" in browser["note"] and "未随包安装" in browser["note"]
    assert [s["name"] for s in build_acp_mcp_servers(tmp_path)] == ["gg-agent", "gg-fetch"]


def test_toggle_persists_and_acp_shape(tmp_path: Path):
    config = tmp_path / ".gg-agent" / "mcp.json"
    config.parent.mkdir()
    config.write_text('{"playwright":true,"gg-browser":true}', encoding="utf-8")
    acp = build_acp_mcp_servers(tmp_path)
    # 未知 id 忽略；未安装的浏览器控制即使配置写 true 也不挂载
    assert [s["name"] for s in acp] == ["gg-agent", "gg-fetch"]
    assert set(acp[0]) == {"name", "command", "args", "env"}
    with pytest.raises(ValueError):
        save_toggle(tmp_path, "playwright", True)
    with pytest.raises(ValueError):
        save_toggle(tmp_path, "gg-browser", True)  # 未安装不能启用
    # fs 用户显式打开才挂载，关掉即摘
    save_toggle(tmp_path, "gg-filesystem", True)
    assert "gg-filesystem" in [s["name"] for s in build_acp_mcp_servers(tmp_path)]
    save_toggle(tmp_path, "gg-filesystem", False)
    save_toggle(tmp_path, "gg-fetch", False)
    assert not save_toggle(tmp_path, "gg-agent", False)["servers"][0]["enabled"]
    assert build_acp_mcp_servers(tmp_path) == []
    save_toggle(tmp_path, "gg-agent", True)
    assert [s["name"] for s in build_acp_mcp_servers(tmp_path)] == ["gg-agent"]


def test_frozen_mcp_uses_sidecar_subcommand(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    server = build_acp_mcp_servers(tmp_path / "workspace")[0]
    assert server["command"] == sys.executable
    assert server["args"] == ["mcp", str(tmp_path / "workspace")]


def test_fs_confined_to_workspace(tmp_path: Path):
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    fs = WorkspaceFs(tmp_path)
    assert fs.read_file("a.txt")["text"] == "hello"
    assert fs.write_file("sub/b.txt", "x")["bytes"] == 1
    assert fs.search("b.txt")["hits"] == ["sub/b.txt"]
    with pytest.raises(ValueError):
        fs.read_file("../outside.txt")
    with pytest.raises(ValueError):
        fs.write_file("/tmp/evil.txt", "x")


def test_fetch_local_http():
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            body = (
                b"<html><head><style>x</style></head>"
                b"<body><p>hello mcp</p><script>bad</script></body></html>"
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        out = fetch_url(f"http://127.0.0.1:{srv.server_port}/")
        assert "hello mcp" in out["text"] and "bad" not in out["text"]
    finally:
        srv.shutdown()
    with pytest.raises(ValueError):
        fetch_url("file:///etc/passwd")


def _mcp_roundtrip(args: list[str], calls: list[dict]) -> list[dict]:
    proc = subprocess.Popen(
        [sys.executable, "-m", "gg_agent", *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        out = []
        for msg in calls:
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            out.append(json.loads(proc.stdout.readline()))
        return out
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_mcp_subprocess_full_chain(tmp_path: Path):
    (tmp_path / "note.txt").write_text("真子进程", encoding="utf-8")
    replies = _mcp_roundtrip(
        ["mcp-fs", str(tmp_path)],
        [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "fs_read", "arguments": {"path": "note.txt"}},
            },
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "fs_read", "arguments": {"path": "../x"}},
            },
        ],
    )
    assert replies[0]["result"]["serverInfo"]["name"] == "gg-filesystem"
    names = [t["name"] for t in replies[1]["result"]["tools"]]
    assert names == ["fs_list", "fs_read", "fs_plan", "fs_write", "fs_search"]
    assert "真子进程" in replies[2]["result"]["content"][0]["text"]
    assert replies[3]["result"]["isError"] is True


def test_own_tools_expanded(tmp_path: Path):
    ws = Workspace(tmp_path)
    reg = ToolRegistry(ws)
    names = {t["name"] for t in reg.list_tools()}
    assert {
        "library_games",
        "quarantine_list",
        "save_locations",
        "save_backup",
        "locale_tools",
        "translate_status",
        "localize_preview",
        "localize_apply",
        "unity_localize_preview",
        "unity_localize_apply",
    } <= names
    assert reg.call("library_games") == {"games": []}
    assert reg.call("quarantine_list")["entries"] == []
    game = tmp_path / "games" / "demo"
    (game / "savedata").mkdir(parents=True)
    (game / "savedata" / "save1.dat").write_bytes(b"save")
    locs = reg.call("save_locations", game_name="demo")["locations"]
    assert locs and locs[0]["kind"] == "in_game"
    backup = reg.call("save_backup", game_name="demo", label="test")
    assert backup  # 清单摘要非空
    assert list((tmp_path / "backups").glob("*.zip"))
    assert "tools" in reg.call("locale_tools") or reg.call("locale_tools")
    assert reg.call("translate_status")["luna_ws"]["running"] is False


def test_fs_write_requires_confirmation_gate(tmp_path: Path):
    """fs_write 无 token 拒绝、有 token 执行、重复 token 拒绝（真调用）。"""
    from gg_agent.agent.mcp_extra import make_handler

    handle = make_handler("fs", tmp_path)

    def call(name, **args):
        r = handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": args},
            }
        )
        return r["result"]

    denied = call("fs_write", path="note.txt", content="hi")
    assert denied.get("isError") and not (tmp_path / "note.txt").exists()
    plan = json.loads(call("fs_plan", path="note.txt", content="hi")["content"][0]["text"])
    assert "confirmation_token" not in plan
    token = ToolRegistry(Workspace(tmp_path)).issue_confirmation(plan["plan_id"])
    ok = call("fs_write", path="note.txt", content="hi", plan=plan, confirmation_token=token)
    assert not ok.get("isError") and (tmp_path / "note.txt").read_text() == "hi"
    replay = call("fs_write", path="note.txt", content="hi", plan=plan, confirmation_token=token)
    assert replay.get("isError")
    # 内容与计划哈希不一致也拒绝（换内容偷写）
    plan2 = json.loads(call("fs_plan", path="note.txt", content="hi")["content"][0]["text"])
    token2 = ToolRegistry(Workspace(tmp_path)).issue_confirmation(plan2["plan_id"])
    swapped = call(
        "fs_write", path="note.txt", content="evil", plan=plan2, confirmation_token=token2
    )
    assert swapped.get("isError") and (tmp_path / "note.txt").read_text() == "hi"
