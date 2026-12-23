"""内置 MCP 注册表（issue #101）：安装即带常用 MCP，Agent 会话时挂载。

设计：
- 独立模块，不依赖 #96 ACP 客户端；#96 接入点只有一个：
  ``build_acp_mcp_servers(workspace_root)`` 返回 ACP ``session/new`` 的
  ``mcpServers`` 数组（stdio 形态：name/command/args/env）。
  冲突点：#96 若已在 session/new 里硬编码 gg-agent 自有 MCP，
  合并时改走本函数，避免重复挂载。
- 自研 server（gg-agent / gg-fetch / gg-filesystem）随包交付、默认开；
  Playwright MCP 是第三方（Microsoft，Apache-2.0，npm @playwright/mcp），
  默认关，首次启用需 npx 下载包并可能下载浏览器，界面必须标注。
- 开关配置落工作区 ``.gg-agent/mcp.json``，只存 enabled 布尔，不存密钥。
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class BundledMcp:
    id: str
    name: str
    description: str
    command: str
    args: tuple[str, ...] = ()
    env: dict = field(default_factory=dict)
    default_enabled: bool = True
    builtin: bool = True
    license: str = "MIT（自研）"
    note: str = ""

    def to_dict(self, enabled: bool) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "command": self.command,
            "args": list(self.args),
            "default_enabled": self.default_enabled,
            "enabled": enabled,
            "builtin": self.builtin,
            "license": self.license,
            "note": self.note,
        }


def _python() -> str:
    return sys.executable or "python"


def bundled_servers(workspace_root: str | Path) -> list[BundledMcp]:
    root = str(Path(workspace_root))
    py = _python()
    return [
        BundledMcp(
            id="gg-agent",
            name="GG-Agent 工具",
            description="搜资源/下载/解压/部署/清理/游戏库/隔离区/存档/转区/翻译状态",
            command=py,
            args=("-m", "gg_agent", "mcp", root),
        ),
        BundledMcp(
            id="gg-fetch",
            name="网页抓取",
            description="抓取公开网页并转纯文本（自研轻量实现，限大小）",
            command=py,
            args=("-m", "gg_agent", "mcp-fetch"),
        ),
        BundledMcp(
            id="gg-filesystem",
            name="文件系统（限工作区）",
            description="列目录/读文件/写文件/搜索，路径钉死在工作区内",
            command=py,
            args=("-m", "gg_agent", "mcp-fs", root),
        ),
        BundledMcp(
            id="playwright",
            name="浏览器控制（Playwright）",
            description="真实浏览器导航/点击/填表/截图，Microsoft 官方 MCP",
            command="npx",
            args=("-y", "@playwright/mcp@latest"),
            default_enabled=False,
            builtin=False,
            license="Apache-2.0（Microsoft @playwright/mcp）",
            note="首次启用需联网下载 npm 包（约 19MB）并可能下载浏览器；需 Node 18+",
        ),
    ]


def _config_path(workspace_root: str | Path) -> Path:
    return Path(workspace_root) / ".gg-agent" / "mcp.json"


def load_toggles(workspace_root: str | Path) -> dict[str, bool]:
    path = _config_path(workspace_root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: bool(v) for k, v in data.items() if isinstance(v, bool)}


def save_toggle(workspace_root: str | Path, server_id: str, enabled: bool) -> dict:
    known = {s.id for s in bundled_servers(workspace_root)}
    if server_id not in known:
        raise ValueError(f"未知 MCP server：{server_id}")
    toggles = load_toggles(workspace_root)
    toggles[server_id] = bool(enabled)
    path = _config_path(workspace_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(toggles, ensure_ascii=False, indent=2), encoding="utf-8")
    return list_servers(workspace_root)


def is_enabled(server: BundledMcp, toggles: dict[str, bool]) -> bool:
    return toggles.get(server.id, server.default_enabled)


def list_servers(workspace_root: str | Path) -> dict:
    toggles = load_toggles(workspace_root)
    return {"servers": [s.to_dict(is_enabled(s, toggles)) for s in bundled_servers(workspace_root)]}


def build_acp_mcp_servers(workspace_root: str | Path) -> list[dict]:
    """ACP session/new 的 mcpServers（stdio 形态），只含已启用项。"""
    toggles = load_toggles(workspace_root)
    out = []
    for s in bundled_servers(workspace_root):
        if not is_enabled(s, toggles):
            continue
        out.append(
            {
                "name": s.id,
                "command": s.command,
                "args": list(s.args),
                "env": [{"name": k, "value": v} for k, v in s.env.items()],
            }
        )
    return out
