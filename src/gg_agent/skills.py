"""Skill 四件套发现（#198 第 4 片）。

随安装分发：仓库 skills/（打包时 --add-data 进侧车 _internal/skills）。
发现顺序：环境变量 GG_AGENT_SKILLS_DIR → 工作区 .gg-agent/skills
（用户自备/覆盖）→ 包旁 skills/（打包后 _internal/skills 或仓库根
skills/）。同名后到者不覆盖先到者（用户覆盖优先）。
Agent 经 MCP list_skills/read_skill 发现与读取。
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

_FRONTMATTER = re.compile(r"^---\n(.*?)\n---\n", re.DOTALL)


def _candidate_dirs(workspace_root: str | Path | None = None) -> list[Path]:
    dirs: list[Path] = []
    env = os.environ.get("GG_AGENT_SKILLS_DIR")
    if env:
        dirs.append(Path(env))
    if workspace_root is not None:
        dirs.append(Path(workspace_root) / ".gg-agent" / "skills")
    here = Path(__file__).resolve()
    dirs.append(here.parent / "skills")  # 包内（若打包进包）
    dirs.append(here.parents[2] / "skills")  # 仓库根 skills/（src 布局）
    dirs.append(here.parent.parent / "skills")  # _internal/skills（PyInstaller）
    return dirs


def _parse_skill(path: Path) -> dict | None:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    match = _FRONTMATTER.match(text)
    if not match:
        return None
    meta: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            meta[key.strip()] = value.strip()
    if not meta.get("name") or not meta.get("description"):
        return None
    return {
        "name": meta["name"],
        "description": meta["description"],
        "path": str(path),
        "content": text[match.end() :].strip(),
    }


def discover_skills(workspace_root: str | Path | None = None) -> list[dict]:
    """按 manifest（若有）+ 目录扫描发现；返回不含 content 的清单。"""
    found: dict[str, dict] = {}
    for base in _candidate_dirs(workspace_root):
        if not base.is_dir():
            continue
        entries: list[Path] = []
        manifest = base / "manifest.json"
        if manifest.is_file():
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
                entries = [base / item["path"] for item in data.get("skills", [])]
            except (OSError, ValueError, KeyError, TypeError):
                entries = []
        if not entries:
            entries = sorted(base.glob("*/SKILL.md"))
        for path in entries:
            skill = _parse_skill(path)
            if skill and skill["name"] not in found:
                found[skill["name"]] = skill
    return [
        {"name": s["name"], "description": s["description"], "path": s["path"]}
        for s in found.values()
    ]


def read_skill(name: str, workspace_root: str | Path | None = None) -> dict:
    for base in _candidate_dirs(workspace_root):
        if not base.is_dir():
            continue
        for path in sorted(base.glob("*/SKILL.md")):
            skill = _parse_skill(path)
            if skill and skill["name"] == name:
                return skill
    raise ValueError(f"没有这个 Skill：{name}（先 list_skills 看清单）")
