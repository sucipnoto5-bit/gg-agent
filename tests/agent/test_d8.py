import pytest

from gg_agent.agent.tools import ConfirmationRequired, ToolRegistry, Workspace, run_pipeline
from tests.fixtures.make_fixtures import make_all


def test_pipeline_local_package(tmp_path):
    fx = make_all(tmp_path / "fx")
    r = run_pipeline(Workspace(tmp_path / "ws"), str(fx["nested"]), "TestGame")
    assert r["ok"] and (tmp_path / "ws" / "games" / "TestGame").exists()
    assert any(p.name == "game.exe" for p in (tmp_path / "ws" / "games").rglob("*"))


def test_cleanup_confirmation_gate(tmp_path):
    ws = Workspace(tmp_path / "ws")
    (ws.root / "downloads" / "junk.zip").write_bytes(b"x")
    (ws.root / "games" / "keep.txt").write_bytes(b"y")
    reg = ToolRegistry(ws)
    plan = reg.cleanup_plan()
    with pytest.raises(ConfirmationRequired):
        reg.cleanup_execute(plan)  # 没 token 执行不了
    token = reg.issue_confirmation(plan["plan_id"])
    out = reg.cleanup_execute(plan, token)
    assert len(out["quarantined"]) == 1
    assert (ws.root / "games" / "keep.txt").exists()  # 游戏区不动
    with pytest.raises(ConfirmationRequired):
        reg.cleanup_execute(plan, token)  # token 一次性


def test_deploy_refuses_overwrite(tmp_path):
    ws = Workspace(tmp_path / "ws")
    src = tmp_path / "src"
    src.mkdir()
    (src / "a").write_text("1")
    reg = ToolRegistry(ws)
    reg.deploy(str(src), "G")
    with pytest.raises(ConfirmationRequired):
        reg.deploy(str(src), "G")
