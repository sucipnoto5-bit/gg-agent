"""Day 13 卸载流程红线测试：二次确认门、计划篡改拒绝、零真删。"""

import pytest

from gg_agent.m5_library.uninstall import UninstallGate, build_uninstall_plan


@pytest.fixture()
def game(tmp_path):
    d = tmp_path / "游戏" / "当铺人生2"
    d.mkdir(parents=True)
    (d / "Game.exe").write_bytes(b"MZ" * 100)
    (d / "data.bin").write_bytes(b"\x01" * 1000)
    return d


def test_plan_lists_scope_and_saves(game, tmp_path):
    saves = tmp_path / "saves"
    saves.mkdir()
    plan = build_uninstall_plan(game, save_dirs=[str(saves)])
    assert plan.file_count == 2 and plan.size_bytes == 100 * 2 + 1000
    assert plan.saves_kept == [str(saves.resolve())]  # 计划里存 resolve 后的路径
    assert plan.plan_id


def test_uninstall_requires_token(game, tmp_path):
    gate = UninstallGate()
    plan = build_uninstall_plan(game)
    with pytest.raises(ValueError, match="token"):
        gate.execute(plan, "wrong-token", tmp_path / "q")


def test_uninstall_tampered_plan_rejected(game, tmp_path):
    gate = UninstallGate()
    plan = build_uninstall_plan(game)
    token = gate.issue_confirmation(plan)
    # 篡改：确认后把删除范围换成另一个目录
    other = tmp_path / "别的游戏"
    other.mkdir()
    plan.game_dir = other
    with pytest.raises(ValueError, match="不一致"):
        gate.execute(plan, token, tmp_path / "q")


def test_uninstall_zero_true_delete(game, tmp_path):
    """红线：卸载后原目录必须为空且内容完整进入隔离区（零真删）。"""
    gate = UninstallGate()
    plan = build_uninstall_plan(game)
    token = gate.issue_confirmation(plan)
    result = gate.execute(plan, token, tmp_path / "q")
    assert not plan.game_dir.exists()  # 原处移除（移动而非删除）
    quarantined = result["quarantined_to"]
    assert (tmp_path / "q").exists()
    # 隔离区里有完整副本，可复原
    restored = list((tmp_path / "q").rglob("Game.exe"))
    assert restored and quarantined
    assert result["restorable"] is True


def test_uninstall_with_saves_in_scope_refused(game, tmp_path):
    """存档目录在删除面内：拒绝自动删，要求用户先自行确认。

    原用例把存档放在游戏目录外也要求拒绝，那其实是 bug：外部存档不在删除面。
    """
    gate = UninstallGate()
    saves = game / "save"
    saves.mkdir()
    plan = build_uninstall_plan(game, save_dirs=[str(saves)])
    token = gate.issue_confirmation(plan)
    with pytest.raises(ValueError, match="存档"):
        gate.execute(plan, token, tmp_path / "q")
