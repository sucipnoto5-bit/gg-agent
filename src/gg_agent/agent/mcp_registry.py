"""注册可由桌面 Agent 会话挂载的 MCP 工具（#101 / #198 第 2 片）。

默认策略：
- gg-agent（自研工具）：默认开，写操作走 #179 确认门。
- gg-fetch（网页抓取，只读联网）：默认开。
- gg-filesystem（限工作区文件）：默认关——读也限工作区，写
  （fs_write）还要过 #179 计划卡+一次性 token；用户在面板显式
  打开才挂载。
- gg-browser（浏览器控制，第三方 Playwright MCP）：预制清单条目，
  默认关、未安装——只给安装说明，不假装已装；装好并在面板打开
  后才挂载（command/args 见条目）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# id -> (默认启用, 可切换, 已随包安装)
_POLICIES = {
    "gg-agent": (True, True, True),
    "gg-fetch": (True, True, True),
    "gg-filesystem": (False, True, True),
    "gg-browser": (False, True, False),
}


def _config_path(workspace_root: str | Path) -> Path:
    return Path(workspace_root) / ".gg-agent" / "mcp.json"


def load_toggles(workspace_root: str | Path) -> dict[str, bool]:
    try:
        data = json.loads(_config_path(workspace_root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        server_id: value
        for server_id, value in data.items()
        if server_id in _POLICIES and isinstance(value, bool)
    }


def save_toggle(workspace_root: str | Path, server_id: str, enabled: bool) -> dict:
    policy = _POLICIES.get(server_id)
    if policy is None or not policy[1]:
        raise ValueError(f"不可切换的会话 MCP：{server_id}")
    if enabled and not policy[2]:
        raise ValueError(f"{server_id} 尚未安装，不能启用；先按面板里的安装说明装好再打开")
    toggles = load_toggles(workspace_root)
    toggles[server_id] = enabled
    path = _config_path(workspace_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(toggles), encoding="utf-8")
    return list_servers(workspace_root)


def _builtin_args(subcommand: str, root: str, *, with_root: bool = True) -> list[str]:
    args = [subcommand, root] if with_root else [subcommand]
    if not getattr(sys, "frozen", False):
        args = ["-m", "gg_agent", *args]
    return args


def list_servers(workspace_root: str | Path) -> dict:
    root = str(Path(workspace_root))
    toggles = load_toggles(workspace_root)
    entries = [
        {
            "id": "gg-agent",
            "name": "GG-Agent 工具",
            "description": "搜资源/下载/解压/部署/清理/游戏库/隔离区/存档/转区/翻译状态",
            "command": sys.executable,
            "args": _builtin_args("mcp", root),
            "builtin": True,
            "installed": True,
            "license": "MIT（自研）",
            "note": "开关对新会话生效。写操作走计划卡确认门。",
        },
        {
            "id": "gg-fetch",
            "name": "网页抓取 fetch",
            "description": "抓取公开网页转纯文本（只读联网，限 2MB）",
            "command": sys.executable,
            "args": _builtin_args("mcp-fetch", root, with_root=False),
            "builtin": True,
            "installed": True,
            "license": "MIT（自研）",
            "note": "默认开；只读，不写工作区。",
        },
        {
            "id": "gg-filesystem",
            "name": "工作区文件系统 fs",
            "description": "列/读/搜工作区文件；写文件须过计划卡确认门",
            "command": sys.executable,
            "args": _builtin_args("mcp-fs", root),
            "builtin": True,
            "installed": True,
            "license": "MIT（自研）",
            "note": "默认关；路径限工作区内，fs_write 还要用户确认 token。",
        },
        {
            "id": "gg-browser",
            "name": "浏览器控制（Playwright MCP）",
            "description": "让 Agent 操作浏览器：打开页面、点击、填表、截图",
            "command": "npx",
            "args": ["-y", "@playwright/mcp@latest"],
            "builtin": False,
            "installed": False,
            "license": "Apache-2.0（第三方，Microsoft）",
            "note": (
                "预制清单，未随包安装、默认关。安装：装好 Node.js 后运行 "
                "npx -y @playwright/mcp@latest --help 验证可用，再回面板打开；"
                "未装好前不会挂载给 Agent。"
            ),
        },
    ]
    for entry in entries:
        default_enabled = _POLICIES[entry["id"]][0]
        entry["default_enabled"] = default_enabled
        entry["enabled"] = bool(entry["installed"] and toggles.get(entry["id"], default_enabled))
    return {"servers": entries}


def build_acp_mcp_servers(workspace_root: str | Path) -> list[dict]:
    """ACP session/new 的 mcpServers（stdio 形态），只含已启用且已安装项。"""
    return [
        {"name": s["id"], "command": s["command"], "args": s["args"], "env": []}
        for s in list_servers(workspace_root)["servers"]
        if s["enabled"] and s["installed"]
    ]
