"""CLI 子命令注册表（热点文件规范）：新命令注册进来，不改 main()。"""

from __future__ import annotations

import json

COMMANDS: dict[str, tuple[str, object]] = {}


def register(name: str, help_text: str):
    def deco(fn):
        COMMANDS[name] = (help_text, fn)
        return fn

    return deco


@register("pipeline", "下载/本地包→解压→部署：pipeline <root> <source> <game>")
def _pipeline(args: list[str]) -> int:
    from gg_agent.agent.tools import Workspace, run_pipeline

    root, source, game = args
    print(json.dumps(run_pipeline(Workspace(root), source, game), ensure_ascii=False, indent=2))
    return 0


@register("mcp", "启动 stdio MCP server：mcp <root> [--read-only]")
def _mcp(args: list[str]) -> int:
    from gg_agent.agent.mcp_server import READ_ONLY_TOOLS, serve
    from gg_agent.agent.tools import ToolRegistry, Workspace

    if not args:
        raise SystemExit("用法：gg-agent mcp <root> [--read-only]")
    read_only = "--read-only" in args[1:]
    serve(
        ToolRegistry(Workspace(args[0])),
        allowed_tools=READ_ONLY_TOOLS if read_only else None,
    )
    return 0


@register("mcp-fetch", "启动网页抓取 MCP server（#101 内置）")
def _mcp_fetch(args: list[str]) -> int:
    from gg_agent.agent.mcp_extra import serve_extra

    serve_extra("fetch")
    return 0


@register("mcp-fs", "启动文件系统 MCP server（限工作区）：mcp-fs <root>")
def _mcp_fs(args: list[str]) -> int:
    from gg_agent.agent.mcp_extra import serve_extra

    serve_extra("fs", args[0])
    return 0
