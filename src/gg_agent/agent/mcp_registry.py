"""注册可由桌面 Agent 会话挂载的 MCP 工具。"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def _config_path(workspace_root: str | Path) -> Path:
    return Path(workspace_root) / ".gg-agent" / "mcp.json"


def load_toggles(workspace_root: str | Path) -> dict[str, bool]:
    try:
        data = json.loads(_config_path(workspace_root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or not isinstance(data.get("gg-agent"), bool):
        return {}
    return {"gg-agent": data["gg-agent"]}


def save_toggle(workspace_root: str | Path, server_id: str, enabled: bool) -> dict:
    if server_id != "gg-agent":
        raise ValueError(f"不可切换的会话 MCP：{server_id}")
    path = _config_path(workspace_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({server_id: enabled}), encoding="utf-8")
    return list_servers(workspace_root)


def list_servers(workspace_root: str | Path) -> dict:
    root = str(Path(workspace_root))
    args = ["mcp", root]
    if not getattr(sys, "frozen", False):
        args = ["-m", "gg_agent", *args]
    return {
        "servers": [
            {
                "id": "gg-agent",
                "name": "GG-Agent 工具",
                "description": "搜资源/下载/解压/部署/清理/游戏库/隔离区/存档/转区/翻译状态",
                "command": sys.executable,
                "args": args,
                "default_enabled": True,
                "enabled": load_toggles(workspace_root).get("gg-agent", True),
                "builtin": True,
                "license": "MIT（自研）",
                "note": "开关对新会话生效。",
            }
        ]
    }


def build_acp_mcp_servers(workspace_root: str | Path) -> list[dict]:
    """ACP session/new 的 mcpServers（stdio 形态），只含已启用项。"""
    return [
        {"name": s["id"], "command": s["command"], "args": s["args"], "env": []}
        for s in list_servers(workspace_root)["servers"]
        if s["enabled"]
    ]
