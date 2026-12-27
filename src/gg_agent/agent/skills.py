"""技能（skills/）上下文前缀构建（P1-1）。

本模块是 acp.py 接线的现成依赖：session 首条 prompt 前调用
``build_skills_prefix(workspace_root)``，把已启用技能文本作为上下文前缀
拼进 session/prompt（复用 build_handoff_prompt 的包装方式，不新增端点）。

技能只编排、不赋权：SKILL.md 只是提示词材料，不改变任何工具的权限模型；
破坏性工具仍走 *_plan + confirmation_token 两段门（core.safety 强制）。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

# 内置技能清单（与本目录下的子目录一一对应）。
SKILL_NAMES = [
    "translate-with-gga",
    "archive-to-library",
    "safe-cleanup",
    "save-inspect",
]

_REQUIRED_SECTIONS = (
    "name",
    "description",
    "prerequisites",
    "workflow",
    "safety_rules",
    "failure_modes",
    "acceptance",
)

# SKILL.md 里会被反引号引用、但不属于 MCP 工具名的标识符（scripts/check_skills.py 用）。
NON_TOOL_IDS = {"confirmation_token"}


def skills_root() -> Path:
    """技能目录：环境变量可覆盖（桌面包/测试用），默认仓库根 skills/。"""
    override = os.environ.get("GG_AGENT_SKILLS_DIR")
    if override:
        return Path(override)
    # 本文件位于 <仓库根>/src/gg_agent/agent/skills.py，仓库根回退三层。
    return Path(__file__).resolve().parents[3] / "skills"


def _parse_frontmatter(text: str) -> dict:
    """解析 SKILL.md 的 YAML frontmatter（只取顶层 key；list 项以 "- " 开头）。"""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("缺少 frontmatter 起始 ---")
    meta: dict[str, list[str] | str] = {}
    current: str | None = None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith(("  ", "- ")):
            if current is None:
                raise ValueError(f"列表项出现在未知的键下: {line.strip()}")
            item = line.strip()
            if item.startswith("- "):
                value = meta.get(current, [])
                if not isinstance(value, list):
                    raise ValueError(f"键 {current} 同时有标量与列表值")
                value.append(item[2:].strip().strip('"'))
                meta[current] = value
            else:
                meta[current] = item.strip().strip('"')
            continue
        key, _, value = line.partition(":")
        current = key.strip()
        if value.strip():
            meta[current] = value.strip().strip('"')
        else:
            meta[current] = []
    return meta


def load_skill(name: str, root: Path | None = None) -> dict:
    """读一份 SKILL.md，返回 {name, description, text}；缺失/结构缺段抛异常。"""
    base = root or skills_root()
    path = base / name / "SKILL.md"
    raw = path.read_text(encoding="utf-8")
    meta = _parse_frontmatter(raw)
    missing = [s for s in _REQUIRED_SECTIONS if s not in meta]
    if missing:
        raise ValueError(f"技能 {name} 缺少必需段落: {', '.join(missing)}")
    return {
        "name": str(meta["name"]),
        "description": str(meta["description"]),
        "text": raw,
    }


def load_enabled_names(workspace_root: Path) -> list[str]:
    """读取 <workspace>/.gg-agent/skills.json 的 {"enabled": [...]}；缺省全开。"""
    cfg = Path(workspace_root) / ".gg-agent" / "skills.json"
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return list(SKILL_NAMES)
    enabled = data.get("enabled", SKILL_NAMES)
    return [n for n in SKILL_NAMES if n in enabled]


def build_skills_prefix(workspace_root: Path) -> str:
    """把已启用技能拼成一条上下文前缀；未启用任何技能时返回空串。

    acp.py 接线（方案 3）：在 AgentSessionManager.prompt() 首条 prompt 时
    ``wire_text = prefix + wire_text``（与 handoff 包装可叠加）。
    """
    root = skills_root()
    parts: list[str] = []
    for name in load_enabled_names(workspace_root):
        try:
            skill = load_skill(name, root)
        except (OSError, ValueError):
            continue  # 单份技能损坏不阻塞会话
        parts.append(f"----- 技能剧本：{skill['name']} -----\n{skill['text'].strip()}")
    if not parts:
        return ""
    return (
        "【技能剧本 · 按剧本编排工具调用】\n"
        "以下是当前工作区已启用的任务剧本：告诉你「什么场景按什么顺序调用哪些工具、"
        "何时停下来等用户确认」。技能只编排，不赋权：破坏性工具必须先调对应 *_plan，"
        "由用户在本地确认后拿一次性 confirmation_token，你拿不到 token 就明说并等待。\n\n"
        + "\n\n".join(parts)
        + "\n\n—— 技能剧本结束 ——"
    )
