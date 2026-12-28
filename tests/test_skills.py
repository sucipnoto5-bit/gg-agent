"""#198 第 4 片 Skill 四件套：发现、读取、manifest、打包清单、MCP。"""

import json
from pathlib import Path

import pytest

from gg_agent.agent.mcp_server import handle
from gg_agent.agent.tools import ToolRegistry, Workspace
from gg_agent.skills import discover_skills, read_skill

ROOT = Path(__file__).resolve().parent.parent
EXPECTED = {"translate", "download-extract-library", "computer-control", "troubleshoot"}


def test_discover_bundled_four():
    skills = discover_skills()
    assert {s["name"] for s in skills} >= EXPECTED
    for s in skills:
        assert s["description"] and Path(s["path"]).name == "SKILL.md"


def test_manifest_matches_files():
    manifest = json.loads((ROOT / "skills" / "manifest.json").read_text(encoding="utf-8"))
    assert {item["name"] for item in manifest["skills"]} == EXPECTED
    for item in manifest["skills"]:
        assert (ROOT / "skills" / item["path"]).is_file()


def test_read_skill_content_and_unknown():
    skill = read_skill("computer-control")
    assert "确认门" in skill["content"] and "默认关" in skill["content"]
    assert "计划卡" in read_skill("translate")["content"]
    with pytest.raises(ValueError):
        read_skill("nope")


def test_workspace_override_wins(tmp_path):
    mine = tmp_path / ".gg-agent" / "skills" / "translate"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text(
        "---\nname: translate\ndescription: 我的翻译流程\n---\n\n自定义内容\n",
        encoding="utf-8",
    )
    skills = {s["name"]: s for s in discover_skills(tmp_path)}
    assert skills["translate"]["description"] == "我的翻译流程"
    assert read_skill("translate", tmp_path)["content"] == "自定义内容"


def test_packaging_manifest_includes_skills():
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert '--add-data "skills;skills"' in release
    assert "prompt_data" in release


def test_mcp_list_and_read_skill(tmp_path):
    reg = ToolRegistry(Workspace(tmp_path / "ws"))

    def call(tool, **args):
        r = handle(
            reg,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool, "arguments": args},
            },
        )
        return r["result"]

    listed = json.loads(call("list_skills")["content"][0]["text"])
    assert {s["name"] for s in listed["skills"]} >= EXPECTED
    one = json.loads(call("read_skill", skill_name="troubleshoot")["content"][0]["text"])
    assert "故障排查" in one["content"]
    bad = call("read_skill", skill_name="nope")
    assert bad.get("isError")
