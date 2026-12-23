"""stdio MCP server（D9）：JSON-RPC 2.0，一行一条。

cleanup 只暴露计划+执行已确认计划，确认 token 必须来自本地 CLI，
外部 agent 没有直接删的通道。商业客户端实测待人工，协议层用自写客户端验。
"""

from __future__ import annotations

import json
import sys

from gg_agent.agent.tools import ToolRegistry

SCHEMAS = {
    "search_resources": {
        "type": "object",
        "properties": {"title": {"type": "string"}},
        "required": ["title"],
    },
    "download": {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    },
    "extract": {
        "type": "object",
        "properties": {"archive": {"type": "string"}},
        "required": ["archive"],
    },
    "deploy": {
        "type": "object",
        "properties": {"extracted": {"type": "string"}, "game_name": {"type": "string"}},
        "required": ["extracted", "game_name"],
    },
    "cleanup_plan": {"type": "object", "properties": {}},
    "cleanup_execute": {
        "type": "object",
        "properties": {"plan": {"type": "object"}, "confirmation_token": {"type": "string"}},
        "required": ["plan", "confirmation_token"],
    },
    "library_games": {"type": "object", "properties": {}},
    "quarantine_list": {"type": "object", "properties": {}},
    "save_locations": {
        "type": "object",
        "properties": {"game_name": {"type": "string"}},
        "required": ["game_name"],
    },
    "save_backup": {
        "type": "object",
        "properties": {"game_name": {"type": "string"}, "label": {"type": "string"}},
        "required": ["game_name"],
    },
    "locale_tools": {"type": "object", "properties": {}},
    "translate_status": {"type": "object", "properties": {}},
}


def handle(reg: ToolRegistry, msg: dict) -> dict | None:
    method, rid = msg.get("method"), msg.get("id")
    if rid is None:
        return None  # notification
    try:
        if method == "initialize":
            result = {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "gg-agent", "version": "0.1.0.dev0"},
            }
        elif method == "tools/list":
            result = {
                "tools": [
                    {
                        "name": t["name"],
                        "description": f"GG-Agent {t['name']}"
                        + ("（破坏性，需确认 token）" if t["destructive"] else ""),
                        "inputSchema": SCHEMAS[t["name"]],
                    }
                    for t in reg.list_tools()
                ]
            }
        elif method == "tools/call":
            p = msg.get("params", {})
            if p.get("name") not in reg.tools:
                return {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {"code": -32602, "message": f"unknown tool {p.get('name')}"},
                }
            out = reg.call(p["name"], **p.get("arguments", {}))
            result = {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}]}
        elif method == "ping":
            result = {}
        else:
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32601, "message": f"unknown method {method}"},
            }
    except Exception as e:
        return {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "isError": True,
                "content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}],
            },
        }
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def serve(reg: ToolRegistry, stdin=None, stdout=None) -> None:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    # JSON-RPC 按协议就是 UTF-8。Windows runner 的管道默认 cp1252，
    # 工具描述里的中文一写就 UnicodeEncodeError 杀掉 server（CI 红因之一，
    # Linux 上用 PYTHONIOENCODING=cp1252 复现过）。真流才 reconfigure，
    # 测试注入的 StringIO 没这方法就跳过。
    for stream in (stdin, stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    for line in stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            reply = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "parse error"},
            }
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()
            continue
        reply = (
            handle(reg, msg)
            if isinstance(msg, dict)
            else {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "invalid request"},
            }
        )
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()
