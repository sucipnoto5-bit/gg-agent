"""自写 MCP 测试客户端：真子进程 stdio 端到端。"""

import json
import subprocess
import sys

from tests.fixtures.make_fixtures import make_all


class Client:
    def __init__(self, root):
        code = (
            "from gg_agent.agent.mcp_server import serve;"
            "from gg_agent.agent.tools import ToolRegistry,Workspace;"
            f"serve(ToolRegistry(Workspace({str(root)!r})))"
        )
        self.p = subprocess.Popen(
            [sys.executable, "-c", code],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",  # 协议编码写死，不跟 Windows 控制台 cp1252 走
        )
        self.n = 0

    def call(self, method, **params):
        self.n += 1
        self.p.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params}) + "\n"
        )
        self.p.stdin.flush()
        return json.loads(self.p.stdout.readline())

    def tool(self, name, **args):
        r = self.call("tools/call", name=name, arguments=args)
        return r["result"]


def test_mcp_end_to_end(tmp_path):
    fx = make_all(tmp_path / "fx")
    c = Client(tmp_path / "ws")
    try:
        assert c.call("initialize")["result"]["serverInfo"]["name"] == "gg-agent"
        names = [t["name"] for t in c.call("tools/list")["result"]["tools"]]
        assert {
            "search_resources",
            "download",
            "extract",
            "deploy",
            "cleanup_plan",
            "cleanup_execute",
        } <= set(names)
        ex = json.loads(c.tool("extract", archive=str(fx["nested"]))["content"][0]["text"])
        assert any("game.exe" in f for f in ex["files"])
        dep = json.loads(
            c.tool("deploy", extracted=ex["dest"], game_name="McpGame")["content"][0]["text"]
        )
        assert "McpGame" in dep["path"]
        plan = json.loads(c.tool("cleanup_plan")["content"][0]["text"])
        denied = c.tool("cleanup_execute", plan=plan, confirmation_token="forged")
        assert denied.get("isError")  # 外部 agent 伪造 token 删不了
        assert (tmp_path / "ws" / "games" / "McpGame").exists()
    finally:
        c.p.terminate()


def test_mcp_initialize_negotiates_protocol_version(tmp_path):
    c = Client(tmp_path / "ws")
    try:
        # 客户端给的版本认识就回同一个
        r = c.call("initialize", protocolVersion="2025-06-18")["result"]
        assert r["protocolVersion"] == "2025-06-18"
        # 不认识的版本回服务端支持的最新实现版
        r = c.call("initialize", protocolVersion="1999-01-01")["result"]
        assert r["protocolVersion"] == "2024-11-05"
        # 没给就回默认
        r = c.call("initialize")["result"]
        assert r["protocolVersion"] == "2024-11-05"
    finally:
        c.p.terminate()


def test_mcp_tools_list_has_descriptions_and_annotations(tmp_path):
    c = Client(tmp_path / "ws")
    try:
        tools = {t["name"]: t for t in c.call("tools/list")["result"]["tools"]}
        assert len(tools) == 14
        # 描述不再是 "GG-Agent <name>" 占位
        for t in tools.values():
            assert not t["description"].startswith("GG-Agent ")
        lib = tools["library_games"]
        assert "只读" in lib["description"] and "read-only" in lib["description"]
        assert lib["annotations"]["readOnlyHint"] is True
        assert lib["annotations"]["openWorldHint"] is False
        dl = tools["download"]
        assert dl["annotations"]["openWorldHint"] is True
        assert dl["inputSchema"]["properties"]["text"]["description"]
        cx = tools["cleanup_execute"]
        assert cx["annotations"]["destructiveHint"] is True
        assert cx["inputSchema"]["properties"]["confirmation_token"]["description"]
        us = tools["uninstall_scan"]
        assert us["annotations"]["readOnlyHint"] is True
        assert "manual_paths" in us["inputSchema"]["properties"]
        ui = tools["uninstall_inspect"]
        assert ui["annotations"]["readOnlyHint"] is True
        assert ui["inputSchema"]["required"] == ["game_name", "path"]
    finally:
        c.p.terminate()


def test_mcp_read_only_filter_hides_write_tools(tmp_path):
    from gg_agent.agent.mcp_server import READ_ONLY_TOOLS, handle
    from gg_agent.agent.tools import ToolRegistry, Workspace

    reg = ToolRegistry(Workspace(tmp_path / "ws"))
    listed = handle(
        reg,
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        READ_ONLY_TOOLS,
    )
    names = {t["name"] for t in listed["result"]["tools"]}
    assert {"uninstall_scan", "uninstall_inspect", "library_games"} <= names
    assert not ({"download", "extract", "deploy", "save_backup", "cleanup_execute"} & names)
    denied = handle(
        reg,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "download", "arguments": {"text": "http://x"}},
        },
        READ_ONLY_TOOLS,
    )
    assert "error" in denied or denied["result"].get("isError")


def test_mcp_uninstall_scan_and_inspect(tmp_path):
    ws = tmp_path / "ws"
    game = ws / "games" / "McpGame"
    game.mkdir(parents=True)
    (game / "game.exe").write_bytes(b"MZ")
    ext = tmp_path / "External" / "McpGame"
    ext.mkdir(parents=True)
    (ext / "slot.dat").write_bytes(b"x")
    c = Client(ws)
    try:
        scan = json.loads(
            c.tool("uninstall_scan", game_name="McpGame", manual_paths=[str(ext)])["content"][0][
                "text"
            ]
        )
        assert any(item["path"] == str(ext.resolve()) for item in scan["candidates"])
        inspected = json.loads(
            c.tool("uninstall_inspect", game_name="McpGame", path=str(ext))["content"][0]["text"]
        )
        assert inspected["entries"][0]["name"] == "slot.dat"
        rejected = json.loads(
            c.tool("uninstall_scan", game_name="McpGame", manual_paths=[str(tmp_path)])["content"][
                0
            ]["text"]
        )
        assert rejected["rejected"]
    finally:
        c.p.terminate()


def test_mcp_tool_errors_are_humanized(tmp_path):
    c = Client(tmp_path / "ws")
    try:
        # 文件不存在：不外露 FileNotFoundError 类名，给下一步
        r = c.tool("extract", archive=str(tmp_path / "nope.zip"))
        assert r.get("isError")
        text = r["content"][0]["text"]
        assert "FileNotFoundError" not in text
        assert "不存在" in text
        # 破坏性工具缺确认：说清确认从哪来
        r = c.tool("cleanup_execute", plan={"plan_id": "x"}, confirmation_token="")
        assert r.get("isError")
        text = r["content"][0]["text"]
        assert "ConfirmationRequired" not in text
        assert "存储与清理页" in text
    finally:
        c.p.terminate()
