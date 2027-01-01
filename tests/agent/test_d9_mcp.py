"""自写 MCP 测试客户端：真子进程 stdio 端到端。"""

import json
import subprocess
import sys
from pathlib import Path

from gg_agent.agent.tools import ToolRegistry, Workspace
from gg_agent.core import agent_plans
from tests.fixtures.make_fixtures import make_all


def _confirmed(c, ws_root, action, params):
    """#179：先出计划卡，用户在本地确认面（此处同工作区
    Registry）确认发 token，再带 plan+token 执行。"""
    reg = ToolRegistry(Workspace(ws_root))
    plan = reg.action_plan(action, params)
    token = reg.issue_confirmation(plan["plan_id"])
    return {**params, "plan": plan, "confirmation_token": token}


RENPY_TEMPLATE = """translate template start_1:

    # e "Hello [player]!"
    # e "Welcome!" nointeract
    e ""
    e "" nointeract

translate template strings:

    old "Start"
    new ""
"""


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
    ws = tmp_path / "ws"
    # 计划卡要求压缩包在工作区内：把分卷样本拷进 downloads/
    (ws / "downloads").mkdir(parents=True)
    archive_src = Path(fx["nested"])
    archive = ws / "downloads" / archive_src.name
    archive.write_bytes(archive_src.read_bytes())
    c = Client(ws)
    try:
        assert c.call("initialize")["result"]["serverInfo"]["name"] == "gg-agent"
        names = [t["name"] for t in c.call("tools/list")["result"]["tools"]]
        assert {
            "search_resources",
            "download_plan",
            "extract_plan",
            "deploy_plan",
            "download_execute",
            "extract_execute",
            "deploy_execute",
            "cleanup_plan",
            "cleanup_execute",
        } <= set(names)
        # 两段式：没有确认码，extract_execute 不能落盘
        ep = json.loads(c.tool("extract_plan", archive=str(archive))["content"][0]["text"])
        assert ep["plan_id"] and ep["kind"] == "extract"
        assert '"password"' not in json.dumps(ep)  # 密码键不出卡面
        denied = c.tool("extract_execute", plan_id=ep["plan_id"], confirmation_code="")
        assert denied.get("isError")  # 外部 agent 没有界面确认码，解不了
        # 零落盘：工作区四区启动即建，断言「目录内没有新文件」
        assert not any((ws / "extracted").iterdir())
        assert not any((ws / "games").iterdir())
        assert [p.name for p in (ws / "downloads").iterdir()] == [archive.name]
        # 用户在界面确认（另一侧进程写状态）→ MCP 进程执行
        code = agent_plans.confirm(ws, ep["plan_id"])
        ex = json.loads(
            c.tool("extract_execute", plan_id=ep["plan_id"], confirmation_code=code)["content"][0][
                "text"
            ]
        )
        assert any("game.exe" in f for f in ex["files"])
        replay = c.tool("extract_execute", plan_id=ep["plan_id"], confirmation_code=code)
        assert replay.get("isError")  # 一次性：同码重放被拒
        # 入库同样两段式
        dp = json.loads(
            c.tool("deploy_plan", extracted=ex["dest"], game_name="McpGame")["content"][0]["text"]
        )
        code2 = agent_plans.confirm(ws, dp["plan_id"])
        dep = json.loads(
            c.tool("deploy_execute", plan_id=dp["plan_id"], confirmation_code=code2)["content"][0][
                "text"
            ]
        )
        assert "McpGame" in dep["path"]
        plan = json.loads(c.tool("cleanup_plan")["content"][0]["text"])
        denied = c.tool("cleanup_execute", plan=plan, confirmation_token="forged")
        assert denied.get("isError")  # 外部 agent 伪造 token 删不了
        assert (ws / "games" / "McpGame").exists()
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
        assert len(tools) == 27
        # 描述不再是 "GG-Agent <name>" 占位
        for t in tools.values():
            assert not t["description"].startswith("GG-Agent ")
        lib = tools["library_games"]
        assert "只读" in lib["description"] and "read-only" in lib["description"]
        assert lib["annotations"]["readOnlyHint"] is True
        assert lib["annotations"]["openWorldHint"] is False
        # #179 两段式：plan 只读，execute 破坏性且要确认码
        dp = tools["download_plan"]
        assert dp["annotations"]["readOnlyHint"] is True
        assert dp["annotations"]["openWorldHint"] is True
        assert dp["inputSchema"]["properties"]["text"]["description"]
        ep = tools["extract_plan"]
        assert ep["annotations"]["readOnlyHint"] is True
        assert ep["inputSchema"]["properties"]["password"]["description"]
        dx = tools["download_execute"]
        assert dx["annotations"]["destructiveHint"] is True
        assert dx["inputSchema"]["properties"]["confirmation_code"]["description"]
        ex = tools["extract_execute"]
        assert ex["annotations"]["destructiveHint"] is True
        cx = tools["cleanup_execute"]
        assert cx["annotations"]["destructiveHint"] is True
        assert cx["inputSchema"]["properties"]["confirmation_token"]["description"]
        lp = tools["localize_preview"]
        assert lp["annotations"]["readOnlyHint"] is True
        la = tools["localize_apply"]
        assert la["annotations"]["destructiveHint"] is True  # #179 写操作走确认门
        assert la["inputSchema"]["properties"]["translations"]["description"]
        up = tools["unity_localize_preview"]
        assert up["annotations"]["readOnlyHint"] is True
        ua = tools["unity_localize_apply"]
        assert ua["annotations"]["destructiveHint"] is True
        assert ua["inputSchema"]["properties"]["translations"]["description"]
        # 整包翻译五件套：预览/状态只读，启动/取消/回滚都要确认 token
        tp = tools["translate_pipeline_preview"]
        assert tp["annotations"]["readOnlyHint"] is True
        assert tp["inputSchema"]["properties"]["game"]["description"]
        ts = tools["translate_pipeline_status"]
        assert ts["annotations"]["readOnlyHint"] is True
        tst = tools["translate_pipeline_start"]
        assert tst["annotations"]["destructiveHint"] is True
        assert tst["inputSchema"]["properties"]["plan"]["description"]
        assert tst["inputSchema"]["properties"]["confirmation_token"]["description"]
        tc = tools["translate_pipeline_cancel"]
        assert tc["annotations"]["destructiveHint"] is True
        assert tc["inputSchema"]["properties"]["confirmation_token"]["description"]
        tr = tools["translate_pipeline_rollback"]
        assert tr["annotations"]["destructiveHint"] is True
        assert tr["inputSchema"]["properties"]["confirmation_token"]["description"]
    finally:
        c.p.terminate()


def test_mcp_renpy_localize_tools(tmp_path):
    """模型自己翻译：preview 取条目 → apply 校验后落盘，不覆盖、不越界。"""
    ws = tmp_path / "ws"
    tl = ws / "games" / "demo" / "game" / "tl" / "template"
    tl.mkdir(parents=True)
    (tl / "script.rpy").write_text(RENPY_TEMPLATE, encoding="utf-8")
    c = Client(ws)
    try:
        preview = json.loads(
            c.tool("localize_preview", project="games/demo", template="template")["content"][0][
                "text"
            ]
        )
        assert [u["text"] for u in preview["units"]] == ["Hello [player]!", "Welcome!", "Start"]
        assert [u["speaker"] for u in preview["units"]] == ["e", "e", None]
        translations = {
            preview["units"][0]["id"]: "你好，[player]！",
            preview["units"][1]["id"]: "欢迎！",
            preview["units"][2]["id"]: "开始",
        }
        bad = c.tool(
            "localize_apply",
            **_confirmed(
                c,
                ws,
                "localize_apply",
                {
                    "project": "games/demo",
                    "template": "template",
                    "target": "zh_hans",
                    "translations": {"x": "y"},
                },
            ),
        )
        assert bad.get("isError") and "缺少" in bad["content"][0]["text"]
        applied = json.loads(
            c.tool(
                "localize_apply",
                **_confirmed(
                    c,
                    ws,
                    "localize_apply",
                    {
                        "project": "games/demo",
                        "template": "template",
                        "target": "zh_hans",
                        "translations": translations,
                    },
                ),
            )["content"][0]["text"]
        )
        assert applied["language"] == "gga_zh_hans" and applied["units"] == 3
        text = Path(applied["patch"]).read_text(encoding="utf-8")
        assert '    e "你好，[player]！"' in text
        assert '    e "欢迎！" nointeract' in text
        assert '    new "开始"' in text
        again = c.tool(
            "localize_apply",
            **_confirmed(
                c,
                ws,
                "localize_apply",
                {
                    "project": "games/demo",
                    "template": "template",
                    "target": "zh_hans",
                    "translations": translations,
                },
            ),
        )
        assert again.get("isError") and "拒绝覆盖" in again["content"][0]["text"]
        outside = c.tool("localize_preview", project=str(tmp_path), template="template")
        assert outside.get("isError") and "工作区" in outside["content"][0]["text"]
    finally:
        c.p.terminate()


def test_mcp_tool_errors_are_humanized(tmp_path):
    c = Client(tmp_path / "ws")
    try:
        # 文件不存在：不外露 FileNotFoundError 类名，给下一步
        r = c.tool("extract_plan", archive=str(tmp_path / "nope.zip"))
        assert r.get("isError")
        text = r["content"][0]["text"]
        assert "FileNotFoundError" not in text
        assert "不存在" in text
        # 破坏性工具缺确认：说清确认从哪来
        r = c.tool("cleanup_execute", plan={"plan_id": "x"}, confirmation_token="")
        assert r.get("isError")
        text = r["content"][0]["text"]
        assert "ConfirmationRequired" not in text
        assert "cleanup_plan" in text
    finally:
        c.p.terminate()
