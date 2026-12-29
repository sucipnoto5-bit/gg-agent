"""issue #179：MCP 计划卡两段式——plan 零落盘、确认码一次性、状态跨进程。

reg1 出卡、界面确认（直接调 agent_plans）、reg2（模拟 MCP 独立进程的新
实例）执行：状态放工作区 .gg-agent/plans/ 文件，两个实例天然共享。
"""

import json
from pathlib import Path

import pytest

from gg_agent.agent.tools import ToolRegistry, Workspace
from gg_agent.core import agent_plans


@pytest.fixture()
def reg(tmp_path):
    ws = tmp_path / "ws"
    (ws / "downloads").mkdir(parents=True)
    return ToolRegistry(Workspace(str(ws))), ws


def _zip_bytes(*names):
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n in names:
            z.writestr(n, b"MZ" + b"\x00" * 10)
    return buf.getvalue()


def test_download_plan_zero_writes_and_card_shape(reg):
    r, ws = reg
    card = r.download_plan("https://example.org/games/demo.zip 提取码 ab12")
    assert card["plan_id"] and card["kind"] == "download"
    # 落盘位置按 Path 比（Windows 上分隔符是反斜杠，不能拿正斜杠串搜）
    assert Path(card["fields"][1]["value"]) == ws / "downloads" / "demo.zip"
    assert card["fields"][1]["value"].startswith(str(ws / "downloads"))
    assert "大小未知" in card["fields"][2]["value"]  # 未知不填 0
    # 零落盘：downloads 区没有新文件；游戏区为空
    assert [p.name for p in (ws / "downloads").iterdir()] == []
    assert not any((ws / "games").iterdir())


def test_download_plan_empty_text_refused(reg):
    r, _ws = reg
    try:
        r.download_plan("  ")
        raised = False
    except Exception:
        raised = True
    assert raised


def test_extract_plan_password_stays_server_side(reg, tmp_path):
    r, ws = reg
    archive = ws / "downloads" / "enc.zip"
    archive.write_bytes(_zip_bytes("game.exe"))
    # 假密码走变量名 pwd_text（字面量非密形态），避免被当硬编码凭据
    pwd_text = "test-pwd-000"
    card = r.extract_plan(str(archive), password=pwd_text)
    dumped = json.dumps(card, ensure_ascii=False)
    assert pwd_text not in dumped and '"password"' not in dumped
    assert card["fields"][-1]["value"] in ("需要", "不需要")


def test_extract_execute_gates_and_zero_writes(reg, tmp_path):
    r, ws = reg
    archive = ws / "downloads" / "plain.zip"
    archive.write_bytes(_zip_bytes("game.exe", "readme.txt"))
    card = r.extract_plan(str(archive))
    pid = card["plan_id"]
    # 无码拒绝
    try:
        r.extract_execute(pid, "")
        denied = False
    except Exception:
        denied = True
    assert denied
    assert not any((ws / "extracted").iterdir())
    # 错码拒绝
    try:
        r.extract_execute(pid, "0" * 32)
        denied = False
    except Exception:
        denied = True
    assert denied
    assert not any((ws / "extracted").iterdir())
    # 界面确认 → 新实例（另一进程形态）执行成功
    code = agent_plans.confirm(ws, pid)
    r2 = ToolRegistry(Workspace(str(ws)))
    result = r2.extract_execute(pid, code)
    assert any("game.exe" in f for f in result["files"])
    # 重放：同码再执行被拒，不重复写
    try:
        r2.extract_execute(pid, code)
        replayed = False
    except Exception:
        replayed = True
    assert replayed


def test_cancel_makes_plan_dead(reg, tmp_path):
    r, ws = reg
    archive = ws / "downloads" / "x.zip"
    archive.write_bytes(_zip_bytes("a.txt"))
    card = r.extract_plan(str(archive))
    r.cancel_mcp_plan(card["plan_id"])
    try:
        r.extract_execute(card["plan_id"], "")
        denied = False
    except Exception:
        denied = True
    assert denied
    assert not any((ws / "extracted").iterdir())


def test_expired_plan_is_rejected(reg, tmp_path):
    r, ws = reg
    archive = ws / "downloads" / "old.zip"
    archive.write_bytes(_zip_bytes("a.txt"))
    card = r.extract_plan(str(archive))
    # 直接把有效期改到过去（不引入 sleep）
    path = ws / ".gg-agent" / "plans" / f"{card['plan_id']}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["expires"] = 0
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    try:
        r.extract_execute(card["plan_id"], "")
        denied = False
    except Exception:
        denied = True
    assert denied


def test_deploy_plan_warns_same_name_and_execute_refuses(reg, tmp_path):
    r, ws = reg
    src = ws / "extracted" / "demo"
    src.mkdir(parents=True)
    (src / "game.exe").write_bytes(b"MZ")
    (ws / "games" / "demo").mkdir()
    # 出卡不拒绝：让用户看到「同名会拒绝」的警告再决定
    card = r.deploy_plan(str(src), "demo")
    assert any("执行会被拒绝" in w for w in card["warnings"])
    code = agent_plans.confirm(ws, card["plan_id"])
    try:
        r.deploy_execute(card["plan_id"], code)
        executed = True
    except Exception:
        executed = False
    assert not executed  # 执行阶段拒绝，不覆盖已有游戏
    assert not any((ws / "games" / "demo").iterdir())  # 已有目录未被写入


def test_deploy_two_phase_flow(reg, tmp_path):
    r, ws = reg
    src = ws / "extracted" / "good"
    src.mkdir(parents=True)
    (src / "game.exe").write_bytes(b"MZ")
    card = r.deploy_plan(str(src), "good")
    assert any("不会覆盖已有游戏" in w for w in card["warnings"])
    try:
        r.deploy_execute(card["plan_id"], "")
        denied = False
    except Exception:
        denied = True
    assert denied
    assert not (ws / "games" / "good").exists()
    code = agent_plans.confirm(ws, card["plan_id"])
    result = r.deploy_execute(card["plan_id"], code)
    assert (ws / "games" / "good" / "game.exe").exists()
    assert "good" in result["path"]


def test_agent_plans_unit_expiry_and_listing(tmp_path):
    agent_plans.save_plan(tmp_path, plan_id="0" * 16, kind="download", params={}, card={}, ttl=-1)
    assert agent_plans.get_active(tmp_path, "0" * 16) is None
    assert agent_plans.list_pending(tmp_path) == []
    try:
        agent_plans.confirm(tmp_path, "0" * 16)
        denied = False
    except Exception:
        denied = True
    assert denied
