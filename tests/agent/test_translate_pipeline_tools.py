"""整包翻译流水线的 Agent 工具：预览只读、计划卡+一次性 token 门、
start→status 生命周期、取消、回滚。

全部离线：翻译后端经 pipeline_translator 注入假实现，绝不真调网络。
"""

from __future__ import annotations

import threading
import time

import pytest

from gg_agent.agent.tools import ConfirmationRequired, ToolRegistry, Workspace
from gg_agent.core import db
from gg_agent.m3_translator import pipeline as renpy_pipeline

SCRIPT = 'define e = Character("Eileen")\nlabel start:\n    e "Hello [player]!"\n    return\n'

TEMPLATE = """translate template start_1:

    # e "Hello [player]!"
    e ""

translate template strings:

    old "Start"
    new ""
"""

ZH = {"Hello [player]!": "你好，[player]！", "Start": "开始"}

TERMINAL = ("completed", "failed", "cancelled", "interrupted", "rolled_back")

PARAMS = {
    "game": "games/demo",
    "template": "template",
    "target": "zh_hans",
    "backend": "ollama",
}


def make_game(ws, name="demo", count=0):
    game = ws.root / "games" / name
    if count:
        body = "".join(f'    old "Menu {i}"\n    new ""\n' for i in range(count))
        text = "translate template strings:\n\n" + body
    else:
        text = TEMPLATE
    source = game / "game/tl/template/script.rpy"
    source.parent.mkdir(parents=True)
    source.write_text(text, encoding="utf-8")
    (game / "game/script.rpy").write_text(SCRIPT, encoding="utf-8")
    return game


def menu_zh(text):
    return "菜单" + text.split()[1]


def static_translator(zh_of, calls):
    """假后端工厂：同步整批翻译并记录见过的条目 id（顺带断言目标/后端）。"""

    def translator(target, backend):
        assert (target, backend) == ("zh_hans", "ollama")

        def batch_fn(batch):
            calls.extend(unit.id for unit in batch)
            return {unit.id: zh_of(unit.text) for unit in batch}

        return batch_fn

    return translator


def gated_translator(zh_of, calls, gate):
    """假后端工厂：每批都卡在门上，让取消确定性地落在批次边界。"""

    def translator(target, backend):
        assert (target, backend) == ("zh_hans", "ollama")

        def batch_fn(batch):
            calls.extend(unit.id for unit in batch)
            assert gate.wait(timeout=30), "测试门没在期限内放行"
            return {unit.id: zh_of(unit.text) for unit in batch}

        return batch_fn

    return translator


def snapshot(root):
    return {
        str(p.relative_to(root)).replace("\\", "/"): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def wait_terminal(reg, run_id, deadline=15.0):
    end = time.time() + deadline
    last = {}
    while time.time() < end:
        last = reg.translate_pipeline_status(run_id)
        if last["status"] in TERMINAL:
            return last
        time.sleep(0.05)
    raise AssertionError(f"流水线没在期限内收尾：{last.get('status')}")


def wait_calls(calls, count, deadline=10.0):
    """等后端真收到第一批条目（status=running 在进循环前就写了，不能只等状态）。"""
    end = time.time() + deadline
    while time.time() < end:
        if len(calls) >= count:
            return
        time.sleep(0.02)
    raise AssertionError(f"第一批没在期限内提交进后端：{len(calls)}/{count}")


def start_run(reg, **overrides):
    """出计划卡 → 确认 token → 启动（模拟用户在本地确认面放行）。"""
    params = {**PARAMS, **overrides}
    plan = reg.action_plan("translate_pipeline_start", params)
    return reg.translate_pipeline_start(
        **params, plan=plan, confirmation_token=reg.issue_confirmation(plan["plan_id"])
    )


def test_preview_is_read_only_and_reports_batches(tmp_path):
    ws = Workspace(tmp_path / "ws")
    reg = ToolRegistry(ws)
    game = make_game(ws)
    make_game(ws, name="menu", count=30)
    before = snapshot(game)
    out = reg.translate_pipeline_preview("games/demo")
    assert out["engine"] == "renpy"
    assert out["templates"] == [{"template": "template", "units": 2, "batches": 1}]
    assert out["total_units"] == 2 and out["estimated_batches"] == 1
    assert out["backends_enabled"] == []  # 默认配置一个启用的后端都没有
    assert out["warnings"] == []
    assert snapshot(game) == before  # 游戏文件零改动
    with db.connect(ws.db_path) as conn:
        runs = conn.execute("SELECT COUNT(*) AS n FROM translate_pipeline_runs").fetchone()
        units = conn.execute("SELECT COUNT(*) AS n FROM translate_pipeline_units").fetchone()
    assert runs["n"] == 0 and units["n"] == 0  # 只读：流水线表不落一行
    menu_out = reg.translate_pipeline_preview("games/menu")
    assert menu_out["templates"] == [{"template": "template", "units": 30, "batches": 2}]


def test_preview_rejects_out_of_workspace_paths(tmp_path):
    ws = Workspace(tmp_path / "ws")
    reg = ToolRegistry(ws)
    make_game(ws)
    for bad in (
        "",
        "/etc",
        "C:/games/demo",
        "../games/demo",
        "games/../..",
        "downloads/whatever",
        "games/missing",
    ):
        with pytest.raises(renpy_pipeline.PipelineError):
            reg.translate_pipeline_preview(bad)


def test_start_requires_plan_card_and_one_time_token(tmp_path):
    ws = Workspace(tmp_path / "ws")
    make_game(ws)
    calls = []
    reg = ToolRegistry(ws, pipeline_translator=static_translator(lambda t: ZH[t], calls))
    with pytest.raises(ConfirmationRequired):
        reg.translate_pipeline_start(**PARAMS)  # 没有计划卡
    plan = reg.action_plan("translate_pipeline_start", PARAMS)
    assert "confirmation_token" not in plan
    assert "games/demo" in plan["summary"] and "gga_zh_hans" in plan["summary"]
    with pytest.raises(ConfirmationRequired):
        reg.translate_pipeline_start(**PARAMS, plan=plan, confirmation_token="")  # 有卡无 token
    with pytest.raises(ConfirmationRequired):
        reg.translate_pipeline_start(**PARAMS, plan=plan, confirmation_token="forged")
    assert calls == []  # 门没过，后端一次都没被调
    token = reg.issue_confirmation(plan["plan_id"])
    out = reg.translate_pipeline_start(**PARAMS, plan=plan, confirmation_token=token)
    assert out["accepted"] is True and out["run_id"]
    final = wait_terminal(reg, out["run_id"])
    assert final["status"] == "completed" and final["translated"] == 2
    # token 一次性：同 token 重放被拒
    with pytest.raises(ConfirmationRequired):
        reg.translate_pipeline_start(**PARAMS, plan=plan, confirmation_token=token)
    # 补丁已生成且还在游戏里：换新 token 重跑也被拒，先回滚再重做
    fresh = reg.issue_confirmation(plan["plan_id"])
    with pytest.raises(renpy_pipeline.PipelineError, match="已经生成"):
        reg.translate_pipeline_start(**PARAMS, plan=plan, confirmation_token=fresh)


def test_start_status_lifecycle_reports_progress_and_sample(tmp_path):
    ws = Workspace(tmp_path / "ws")
    make_game(ws)
    calls = []
    reg = ToolRegistry(ws, pipeline_translator=static_translator(lambda t: ZH[t], calls))
    out = start_run(reg)
    run_id = out["run_id"]
    assert out["template"] == "template" and out["target"] == "zh_hans"
    final = wait_terminal(reg, run_id)
    assert (final["total"], final["translated"], final["failed"]) == (2, 2, 0)
    assert final["stage"] == "done"
    assert final["sample"]["count"] == 2
    assert all(item["translation"] == ZH[item["source"]] for item in final["sample"]["items"])
    patch = ws.root / "games/demo/game/tl/gga_zh_hans"
    assert (patch / "localization.rpy").is_file()
    # 流水线默认带启动即中文开关（M2 与整包路线同一个产物）
    assert (patch / "000gga_autolang.rpy").is_file()
    assert (ws.root / "games/demo/game/script.rpy").read_text(encoding="utf-8") == SCRIPT
    # 状态默认取最新一条
    assert reg.translate_pipeline_status()["run_id"] == run_id
    with pytest.raises(renpy_pipeline.PipelineError, match="没有这条流水线"):
        reg.translate_pipeline_status("pl_missing")
    with db.connect(ws.db_path) as conn:
        n = conn.execute(
            "SELECT COUNT(*) AS n FROM translate_pipeline_units WHERE run_id=? AND ok=1",
            (run_id,),
        ).fetchone()
    assert n["n"] == 2 and len(calls) == 2


def test_status_without_any_run_reports_not_found(tmp_path):
    ws = Workspace(tmp_path / "ws")
    reg = ToolRegistry(ws)
    with pytest.raises(renpy_pipeline.PipelineError, match="还没有整包翻译流水线记录"):
        reg.translate_pipeline_status()


def test_start_validates_target_and_backend_before_running(tmp_path):
    ws = Workspace(tmp_path / "ws")
    make_game(ws)
    calls = []
    reg = ToolRegistry(ws, pipeline_translator=static_translator(lambda t: ZH[t], calls))
    bad_target = {**PARAMS, "target": "gga_x"}
    plan = reg.action_plan("translate_pipeline_start", bad_target)
    with pytest.raises(renpy_pipeline.PipelineError, match="目标语言"):
        reg.translate_pipeline_start(
            **bad_target,
            plan=plan,
            confirmation_token=reg.issue_confirmation(plan["plan_id"]),
        )
    assert calls == []
    # 默认后端工厂：没启用任何后端时如实拒绝，不起流水线
    plain = ToolRegistry(ws)
    plan = plain.action_plan("translate_pipeline_start", PARAMS)
    with pytest.raises(renpy_pipeline.PipelineError, match="没有启用"):
        plain.translate_pipeline_start(
            **PARAMS,
            plan=plan,
            confirmation_token=plain.issue_confirmation(plan["plan_id"]),
        )


def test_start_auto_detects_single_template(tmp_path):
    ws = Workspace(tmp_path / "ws")
    make_game(ws)
    calls = []
    reg = ToolRegistry(ws, pipeline_translator=static_translator(lambda t: ZH[t], calls))
    out = start_run(reg, template="")
    assert out["template"] == "template"
    assert wait_terminal(reg, out["run_id"])["status"] == "completed"
    # 多模板不给 template：拒绝并让 Agent 先预览
    ws2 = Workspace(tmp_path / "ws2")
    game = make_game(ws2)
    (game / "game/tl/another/script.rpy").parent.mkdir(parents=True)
    (game / "game/tl/another/script.rpy").write_text(TEMPLATE, encoding="utf-8")
    reg2 = ToolRegistry(ws2, pipeline_translator=static_translator(lambda t: ZH[t], calls))
    plan = reg2.action_plan("translate_pipeline_start", {**PARAMS, "template": ""})
    with pytest.raises(renpy_pipeline.PipelineError, match="多个翻译模板"):
        reg2.translate_pipeline_start(
            **{**PARAMS, "template": ""},
            plan=plan,
            confirmation_token=reg2.issue_confirmation(plan["plan_id"]),
        )


def test_cancel_requires_token_and_keeps_progress(tmp_path):
    ws = Workspace(tmp_path / "ws")
    make_game(ws, count=30)  # 两批：24 + 6
    calls = []
    gate = threading.Event()
    reg = ToolRegistry(ws, pipeline_translator=gated_translator(menu_zh, calls, gate))
    run_id = start_run(reg)["run_id"]
    wait_calls(calls, 24)  # 第一批已卡在门里，取消一定落在批次边界
    with pytest.raises(ConfirmationRequired):
        reg.translate_pipeline_cancel(run_id=run_id)  # 无计划卡无 token
    plan = reg.action_plan("translate_pipeline_cancel", {"run_id": run_id})
    with pytest.raises(ConfirmationRequired):
        reg.translate_pipeline_cancel(run_id=run_id, plan=plan, confirmation_token="")
    token = reg.issue_confirmation(plan["plan_id"])
    res = reg.translate_pipeline_cancel(run_id=run_id, plan=plan, confirmation_token=token)
    assert res["cancel_requested"] is True
    gate.set()
    final = wait_terminal(reg, run_id)
    assert final["status"] == "cancelled" and final["translated"] == 24
    assert not (ws.root / "games/demo/game/tl/gga_zh_hans").exists()  # 没写回
    # token 一次性：同 token 再取消被拒（门先于业务检查）
    with pytest.raises(ConfirmationRequired):
        reg.translate_pipeline_cancel(run_id=run_id, plan=plan, confirmation_token=token)
    # 没在跑的流水线：空 run_id 也如实拒绝，不假装取消成功
    empty_plan = reg.action_plan("translate_pipeline_cancel", {"run_id": ""})
    with pytest.raises(renpy_pipeline.PipelineError, match="没有在跑"):
        reg.translate_pipeline_cancel(
            run_id="",
            plan=empty_plan,
            confirmation_token=reg.issue_confirmation(empty_plan["plan_id"]),
        )


def test_rollback_requires_token_moves_patch_to_backups(tmp_path):
    ws = Workspace(tmp_path / "ws")
    make_game(ws)
    calls = []
    reg = ToolRegistry(ws, pipeline_translator=static_translator(lambda t: ZH[t], calls))
    run_id = start_run(reg)["run_id"]
    assert wait_terminal(reg, run_id)["status"] == "completed"
    patch_dir = ws.root / "games/demo/game/tl/gga_zh_hans"
    assert patch_dir.is_dir()
    original = (patch_dir / "localization.rpy").read_bytes()
    with pytest.raises(ConfirmationRequired):
        reg.translate_pipeline_rollback(run_id=run_id)  # 无计划卡无 token
    # run_id 留空 = 回滚最新一条：计划卡按空 id 绑定，执行时解析
    plan = reg.action_plan("translate_pipeline_rollback", {"run_id": ""})
    res = reg.translate_pipeline_rollback(
        run_id="", plan=plan, confirmation_token=reg.issue_confirmation(plan["plan_id"])
    )
    assert res["status"] == "rolled_back" and res["run_id"] == run_id
    assert not patch_dir.exists()
    assert (ws.root / "games/demo/game/script.rpy").read_text(encoding="utf-8") == SCRIPT
    backups = list((ws.root / "backups" / "translate-pipeline").iterdir())
    assert len(backups) == 1 and (backups[0] / "localization.rpy").read_bytes() == original
    # 已回滚过：如实拒绝，不假装成功
    again = reg.action_plan("translate_pipeline_rollback", {"run_id": run_id})
    with pytest.raises(renpy_pipeline.PipelineError, match="没有留在游戏里的补丁"):
        reg.translate_pipeline_rollback(
            run_id=run_id,
            plan=again,
            confirmation_token=reg.issue_confirmation(again["plan_id"]),
        )
    # 回滚后重开同一 run：库里译文还在，不调后端直接重装补丁
    calls.clear()
    out2 = start_run(reg)
    assert out2["run_id"] == run_id
    assert wait_terminal(reg, run_id)["status"] == "completed"
    assert calls == [] and patch_dir.is_dir()


def test_rollback_refuses_while_pipeline_running(tmp_path):
    ws = Workspace(tmp_path / "ws")
    make_game(ws, count=30)
    calls = []
    gate = threading.Event()
    reg = ToolRegistry(ws, pipeline_translator=gated_translator(menu_zh, calls, gate))
    run_id = start_run(reg)["run_id"]
    wait_calls(calls, 24)
    plan = reg.action_plan("translate_pipeline_rollback", {"run_id": run_id})
    with pytest.raises(renpy_pipeline.PipelineError, match="还在跑"):
        reg.translate_pipeline_rollback(
            run_id=run_id,
            plan=plan,
            confirmation_token=reg.issue_confirmation(plan["plan_id"]),
        )
    # 收尾：取消这条流水线，放行门让它在批次边界停住
    cplan = reg.action_plan("translate_pipeline_cancel", {"run_id": run_id})
    reg.translate_pipeline_cancel(
        run_id=run_id,
        plan=cplan,
        confirmation_token=reg.issue_confirmation(cplan["plan_id"]),
    )
    gate.set()
    assert wait_terminal(reg, run_id)["status"] == "cancelled"
