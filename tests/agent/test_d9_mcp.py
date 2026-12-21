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
