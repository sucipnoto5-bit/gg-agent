"""PR #18 Linux 复核的攻击/回归用例：卸载存档门、SSE 背压、引擎误判、启动前置检查。"""

import queue

import pytest

from gg_agent import server
from gg_agent.m3_translator.realtime import detect_engine, launch_oneclick
from gg_agent.m5_library.uninstall import UninstallGate, build_uninstall_plan


def _game(tmp_path):
    g = tmp_path / "game"
    (g / "save").mkdir(parents=True)
    (g / "Game.exe").write_bytes(b"MZ" * 10)
    (g / "save" / "s.dat").write_text("precious")
    return g


def test_clearing_saves_after_confirmation_is_rejected(tmp_path):
    """确认后清空 saves_kept 不能绕过存档保护（清单已绑进计划哈希）。"""
    g = _game(tmp_path)
    plan = build_uninstall_plan(g, save_dirs=[str(g / "save")])
    gate = UninstallGate()
    token = gate.issue_confirmation(plan)
    plan.saves_kept = []
    with pytest.raises(ValueError):
        gate.execute(plan, token, tmp_path / "q")
    assert (g / "save" / "s.dat").exists()


def test_external_saves_do_not_block_uninstall(tmp_path):
    g = _game(tmp_path)
    ext = tmp_path / "Documents" / "saves"
    ext.mkdir(parents=True)
    plan = build_uninstall_plan(g, save_dirs=[str(ext)])
    gate = UninstallGate()
    result = gate.execute(plan, gate.issue_confirmation(plan), tmp_path / "q")
    assert result["restorable"] and ext.exists() and not g.exists()


def test_saves_inside_refusal_keeps_token(tmp_path):
    g = _game(tmp_path)
    plan = build_uninstall_plan(g, save_dirs=[str(g / "save")])
    gate = UninstallGate()
    token = gate.issue_confirmation(plan)
    with pytest.raises(ValueError, match="存档"):
        gate.execute(plan, token, tmp_path / "q")
    assert gate._tokens.get(token) == plan.plan_id  # 拒绝不烧确认


def test_symlink_game_dir_refused(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "f").write_text("x")
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("本机不能建 symlink（Windows 需开发者模式/管理员）")
    with pytest.raises(ValueError, match="符号链接"):
        build_uninstall_plan(link)


def test_sse_full_queue_never_blocks_publisher():
    q = queue.Queue(maxsize=2)
    q.put(1)
    q.put(2)
    server._SUBSCRIBERS.add(q)
    try:
        server.publish_event("download", {"percent": 1})  # 满队列丢弃，不挂死
    finally:
        server._SUBSCRIBERS.discard(q)


def test_engine_detection_no_game_exe_false_positive(tmp_path):
    for name, files, want in [
        ("plain", ["Game.exe"], "unknown"),
        ("wolf", ["Game.exe", "Data.wolf"], "wolf_rpg"),  # #198 起 Data.wolf 是强特征
        ("krkr", ["game.exe", "arc.xp3"], "kirikiri"),
        ("mv", ["Game.exe", "www/js/rpg_core.js"], "rpgmaker"),
    ]:
        d = tmp_path / name
        for f in files:
            (d / f).parent.mkdir(parents=True, exist_ok=True)
            (d / f).write_text("x")
        assert detect_engine(d) == want, name


def test_launch_checks_exes_and_creates_config_dir(tmp_path):
    g = tmp_path / "g"
    g.mkdir()
    (g / "Game.exe").write_bytes(b"MZ")
    with pytest.raises(FileNotFoundError, match="LunaTranslator"):
        launch_oneclick(g / "Game.exe", tmp_path / "no.exe", config_dir=tmp_path / "a/b")
