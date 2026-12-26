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
    import argparse
    from pathlib import Path

    from gg_agent.agent.tools import Workspace, run_pipeline

    parser = argparse.ArgumentParser(prog="gg-agent pipeline")
    parser.add_argument("root")
    parser.add_argument("source")
    parser.add_argument("game")
    parser.add_argument("--renpy-localize", nargs=3, metavar=("TEMPLATE", "TARGET", "MODEL"))
    parser.add_argument("--guidance", default="")
    options = parser.parse_args(args)
    result = run_pipeline(Workspace(options.root), options.source, options.game)
    if options.renpy_localize and result["ok"]:
        from gg_agent.core.safety import SafetyError
        from gg_agent.m3_translator.renpy_cli import apply_patch
        from gg_agent.m3_translator.renpy_patch import LocalizationError

        template, target, model = options.renpy_localize
        try:
            result["localization"] = apply_patch(
                Path(result["deploy"]["path"]),
                template,
                target,
                model=model,
                guidance=options.guidance,
            )
        except (LocalizationError, OSError, SafetyError, UnicodeError) as exc:
            result.update(ok=False, stage="localization", error=str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 2 if result.get("stage") == "localization" else 0


@register("mcp", "启动 stdio MCP server：mcp <root>")
def _mcp(args: list[str]) -> int:
    from gg_agent.agent.mcp_server import serve
    from gg_agent.agent.tools import ToolRegistry, Workspace

    serve(ToolRegistry(Workspace(args[0])))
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


@register("renpy-localize", "预览 Ren'Py 文本或为已生成的模板制作独立语言包")
def _renpy_localize(args: list[str]) -> int:
    from gg_agent.m3_translator.renpy_cli import run

    return run(args)
