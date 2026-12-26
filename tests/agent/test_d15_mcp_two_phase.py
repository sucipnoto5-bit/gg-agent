"""#179：内置 MCP 的 download/extract/deploy 两段式（计划卡 + 确认 token）。

参考 cleanup_plan/cleanup_execute 的测试写法（tests/agent/test_d8.py）。
"""

import zipfile

import pytest

from gg_agent.agent.tools import ConfirmationRequired, ToolRegistry, Workspace


def _ws_and_archive(tmp_path):
    ws = Workspace(tmp_path / "ws")
    arc = tmp_path / "g.zip"
    with zipfile.ZipFile(arc, "w") as z:
        z.writestr("game.exe", b"MZ")
    return ws, arc


def test_extract_deploy_plan_and_confirmed_execute(tmp_path):
    ws, arc = _ws_and_archive(tmp_path)
    reg = ToolRegistry(ws)

    # 计划卡：目标路径、动作、影响面
    plan = reg.extract_plan(str(arc))
    assert plan["action"] == "extract"
    assert plan["target"] == str(ws.root / "extracted" / "g")
    assert plan["impact"] and any("不删除源包" in i for i in plan["impact"])
    assert plan["plan_id"]

    # 未确认 execute：明确拒绝，且不落盘
    with pytest.raises(ConfirmationRequired):
        reg.extract_execute(plan)
    assert not (ws.root / "extracted" / "g").exists()

    # 确认后执行
    token = reg.issue_confirmation(plan["plan_id"])
    out = reg.extract_execute(plan, token)
    assert (ws.root / "extracted" / "g" / "game.exe").exists()
    assert out["dest"]

    # token 一次性
    plan2 = reg.extract_plan(str(arc))
    token2 = reg.issue_confirmation(plan2["plan_id"])
    reg.extract_execute(plan2, token2)
    with pytest.raises(ConfirmationRequired):
        reg.extract_execute(plan2, token2)

    # deploy 同款：先计划（重名冲突计划阶段就报），确认后入库
    src = ws.root / "extracted" / "g"
    dep_plan = reg.deploy_plan(str(src), "MyGame")
    assert dep_plan["action"] == "deploy"
    assert dep_plan["target"] == str(ws.root / "games" / "MyGame")
    with pytest.raises(ConfirmationRequired):
        reg.deploy_execute(dep_plan)
    assert not (ws.root / "games" / "MyGame").exists()
    token3 = reg.issue_confirmation(dep_plan["plan_id"])
    out = reg.deploy_execute(dep_plan, token3)
    assert out["path"] == str(ws.root / "games" / "MyGame")

    # 重名：计划阶段就拒绝，不进计划仓
    with pytest.raises(ConfirmationRequired):
        reg.deploy_plan(str(src), "MyGame")
    with pytest.raises(ConfirmationRequired):
        reg.deploy_plan(str(src), "../../evil")


def test_two_phase_plan_hash_tamper(tmp_path):
    ws, arc = _ws_and_archive(tmp_path)
    reg = ToolRegistry(ws)
    plan = reg.extract_plan(str(arc))
    tampered = {**plan, "target": str(ws.root / "games")}  # 改影响面保留 id
    with pytest.raises(ConfirmationRequired):
        reg.extract_execute(tampered, "")
    assert not (ws.root / "extracted" / "g").exists()

    # 伪造 token 也过不了
    token = reg.issue_confirmation(plan["plan_id"])
    forged = {**plan, "plan_id": "0" * 16}
    with pytest.raises(ConfirmationRequired):
        reg.extract_execute(forged, token)
    # 伪造 token 在真计划上的哈希校验同样拒绝
    with pytest.raises(ConfirmationRequired):
        reg.extract_execute({**plan, "action": "deploy"}, token)


def test_download_plan_and_unconfirmed_gate(tmp_path):
    ws, _arc = _ws_and_archive(tmp_path)
    reg = ToolRegistry(ws)
    plan = reg.download_plan("https://example.com/g.zip")
    assert plan["action"] == "download"
    assert plan["target"] == str(ws.root / "downloads")
    assert plan["params"] == {"text": "https://example.com/g.zip"}
    with pytest.raises(ConfirmationRequired):
        reg.download_execute(plan)
    assert not any((ws.root / "downloads").iterdir())


def test_plan_store_expiry(tmp_path):
    ws, _arc = _ws_and_archive(tmp_path)
    reg = ToolRegistry(ws)
    plan = reg.download_plan("x")
    entry = reg._plans.pop(plan["plan_id"])
    reg._plans[plan["plan_id"]] = {**entry, "created_at": entry["created_at"] - 99999}
    token = reg.issue_confirmation(plan["plan_id"])
    with pytest.raises(ConfirmationRequired):
        reg.download_execute(plan, token)
