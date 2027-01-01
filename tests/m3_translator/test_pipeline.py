"""#240 T1 整包机翻流水线：全量/部分失败/断点续翻/取消/回滚/抽检。

全部离线：翻译后端用假实现注入，绝不真调网络；进度走迁移 012 的工作区库。
"""

from __future__ import annotations

import hashlib

import pytest

from gg_agent.core import db
from gg_agent.m3_translator.pipeline import (
    PipelineError,
    TranslatePipeline,
    find_project,
    iter_batches,
    list_templates,
    load_status,
    reconcile_interrupted,
    rollback_patch,
    run_id_for,
    sample_units,
    validate_target,
)
from gg_agent.m3_translator.renpy_patch import TextUnit, load_template

SCRIPT = 'define e = Character("Eileen")\nlabel start:\n    e "Hello [player]!"\n    return\n'

DIALOGUE_TEMPLATE = """# game/script.rpy:3
translate template start_5432abcd:

    # e "Hello [player]!"
    # "Welcome!"
    e ""
    ""

translate template strings:

    # game/screens.rpy:20
    old "Start"
    new ""

    old "Preferences"
    new "Preferences"
"""

ZH = {
    "Hello [player]!": "你好，[player]！",
    "Welcome!": "欢迎！",
    "Start": "开始",
    "Preferences": "设置",
}

WELCOME_ID = "start_5432abcd:1"


def make_dialogue_game(root):
    source = root / "game/tl/template/script.rpy"
    source.parent.mkdir(parents=True)
    source.write_text(DIALOGUE_TEMPLATE, encoding="utf-8")
    (root / "game/script.rpy").write_text(SCRIPT, encoding="utf-8")
    return root


def make_menu_game(root, count=30):
    """30 条字符串条目 → 两个批次（24+6），供断点续翻/取消测试用。"""
    body = "".join(f'    old "Menu {i}"\n    new ""\n' for i in range(count))
    source = root / "game/tl/template/script.rpy"
    source.parent.mkdir(parents=True)
    source.write_text("translate template strings:\n\n" + body, encoding="utf-8")
    (root / "game/script.rpy").write_text(SCRIPT, encoding="utf-8")
    return root


def zh_menu(text):
    return "菜单" + text.split()[1]


def recording_backend(zh_of, calls, *, fail_texts=frozenset(), crash_texts=frozenset()):
    """假后端：记录见过哪些条目；fail_texts 漏译（单条失败），crash_texts 整批抛错。"""

    def translate(batch):
        calls.extend(unit.id for unit in batch)
        if any(unit.text in crash_texts for unit in batch):
            raise RuntimeError("后端连接断了")
        return {unit.id: zh_of(unit.text) for unit in batch if unit.text not in fail_texts}

    return translate


def make_pipeline(game, translate, tmp_path, **kw):
    return TranslatePipeline(
        game=game,
        template="template",
        target="zh_hans",
        translate_batch=translate,
        db_path=tmp_path / "gg_agent.db",
        backups_dir=tmp_path / "backups",
        **kw,
    )


def snapshot(root):
    return {
        # 键统一正斜杠：Windows 的 rglob 给反斜杠，前缀断言在哪个平台都成立
        str(p.relative_to(root)).replace("\\", "/"): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_full_run_installs_patch_with_counts(tmp_path):
    game = make_dialogue_game(tmp_path)
    calls = []
    pipe = make_pipeline(game, recording_backend(lambda t: ZH[t], calls), tmp_path)
    status = pipe.run()
    assert status["status"] == "completed" and status["stage"] == "done"
    assert (status["total"], status["translated"], status["failed"]) == (4, 4, 0)
    assert status["patch"] == str(game / "game/tl/gga_zh_hans")
    patch = (game / "game/tl/gga_zh_hans/localization.rpy").read_text(encoding="utf-8")
    assert '    e "你好，[player]！"' in patch
    assert '    new "开始"' in patch and '    new "设置"' in patch
    assert len(calls) == 4 and len(set(calls)) == 4
    assert load_status(tmp_path / "gg_agent.db", pipe.run_id)["status"] == "completed"


def test_pipeline_only_adds_patch_dir_and_never_touches_runtime_files(tmp_path):
    """与 Luna 的分工边界：流水线只新增 game/tl/gga_*/ 目录，原文件一字节不改。"""
    game = make_dialogue_game(tmp_path / "game")  # 与库/备份区分开，快照只看游戏目录
    before = snapshot(game)
    pipe = make_pipeline(game, recording_backend(lambda t: ZH[t], []), tmp_path)
    assert pipe.run()["status"] == "completed"
    after = snapshot(game)
    for path, digest in before.items():
        assert after[path] == digest, path
    added = set(after) - set(before)
    assert added
    assert all(p.startswith("game/tl/gga_zh_hans/") for p in added)


def test_partial_failure_counts_honestly_and_installs_nothing(tmp_path):
    game = make_dialogue_game(tmp_path)
    calls = []
    pipe = make_pipeline(
        game,
        recording_backend(lambda t: ZH[t], calls, fail_texts={"Welcome!"}),
        tmp_path,
    )
    status = pipe.run()
    assert status["status"] == "failed"
    assert (status["translated"], status["failed"]) == (3, 1)
    assert "1 条翻译失败" in status["detail"]
    assert not (game / "game/tl/gga_zh_hans").exists()
    with db.connect(tmp_path / "gg_agent.db") as conn:
        row = conn.execute(
            "SELECT error FROM translate_pipeline_units WHERE run_id=? AND ok=0", (pipe.run_id,)
        ).fetchone()
    assert row is not None and "译文" in row["error"]
    # 重开只补失败那条，已翻好的 3 条不重翻
    resume = make_pipeline(game, recording_backend(lambda t: ZH[t], calls), tmp_path)
    assert resume.run()["status"] == "completed"
    assert len(calls) == 5
    assert calls.count(WELCOME_ID) == 2
    with db.connect(tmp_path / "gg_agent.db") as conn:
        row = conn.execute(
            "SELECT ok,translation FROM translate_pipeline_units WHERE run_id=? AND unit_id=?",
            (pipe.run_id, WELCOME_ID),
        ).fetchone()
    assert row["ok"] == 1 and row["translation"] == "欢迎！"


def test_interrupted_run_resumes_after_restart_without_retranslating(tmp_path):
    """模拟进程重启：残留在库里的 running 对账成 interrupted，重开只补没翻的。"""
    game = make_menu_game(tmp_path)
    db_path = tmp_path / "gg_agent.db"
    calls = []
    crash_texts = frozenset({f"Menu {i}" for i in range(24, 30)})
    first = make_pipeline(
        game, recording_backend(zh_menu, calls, crash_texts=crash_texts), tmp_path
    )
    status = first.run()
    assert status["status"] == "failed"
    assert (status["translated"], status["failed"]) == (24, 6)
    # 假装进程死在写最终状态之前：库里残留 running
    with db.connect(db_path) as conn:
        conn.execute(
            "UPDATE translate_pipeline_runs SET status='running',detail='' WHERE run_id=?",
            (first.run_id,),
        )
        conn.commit()
    assert reconcile_interrupted(db_path) == [first.run_id]
    assert load_status(db_path, first.run_id)["status"] == "interrupted"
    second = make_pipeline(game, recording_backend(zh_menu, calls), tmp_path)
    assert second.run_id == first.run_id  # 同游戏同目标 = 同一条流水线
    plan = load_template(game, "template")
    expected = sorted(u.id for u in plan.units if u.text in crash_texts)
    before = len(calls)
    assert second.run()["status"] == "completed"
    assert sorted(calls[before:]) == expected
    assert second.status()["translated"] == 30
    patch = (game / "game/tl/gga_zh_hans/localization.rpy").read_text(encoding="utf-8")
    assert '    new "菜单24"' in patch


def test_cancel_midway_keeps_progress_and_resume_completes(tmp_path):
    game = make_menu_game(tmp_path)
    calls = []
    pipe = None

    def translate_then_cancel(batch):
        calls.extend(unit.id for unit in batch)
        pipe.cancel()  # 当前批次照常翻完，下一批前停下
        return {unit.id: zh_menu(unit.text) for unit in batch}

    pipe = make_pipeline(game, translate_then_cancel, tmp_path)
    status = pipe.run()
    assert status["status"] == "cancelled"
    assert (status["translated"], status["failed"]) == (24, 0)
    assert not (game / "game/tl/gga_zh_hans").exists()
    before = len(calls)
    resume = make_pipeline(game, recording_backend(zh_menu, calls), tmp_path)
    assert resume.run()["status"] == "completed"
    assert len(calls) - before == 6
    assert (game / "game/tl/gga_zh_hans/localization.rpy").is_file()


def test_rollback_moves_patch_to_backup_and_game_is_restored(tmp_path):
    game = make_dialogue_game(tmp_path / "game")  # 与库/备份区分开，快照只看游戏目录
    calls = []
    before_run = snapshot(game)
    pipe = make_pipeline(game, recording_backend(lambda t: ZH[t], calls), tmp_path)
    assert pipe.run()["status"] == "completed"
    patch_dir = game / "game/tl/gga_zh_hans"
    assert patch_dir.is_dir()
    result = rollback_patch(tmp_path / "gg_agent.db", pipe.run_id, tmp_path / "backups")
    assert result["status"] == "rolled_back"
    assert snapshot(game) == before_run  # 游戏回到打补丁前
    backups = list((tmp_path / "backups" / "translate-pipeline").iterdir())
    assert len(backups) == 1 and (backups[0] / "localization.rpy").is_file()
    row = load_status(tmp_path / "gg_agent.db", pipe.run_id)
    assert row["backup_path"] == str(backups[0])
    with pytest.raises(PipelineError, match="没有留在游戏里的补丁"):
        rollback_patch(tmp_path / "gg_agent.db", pipe.run_id, tmp_path / "backups")
    # 回滚后重开：译文全在缓存里，不调后端直接重装
    calls.clear()
    again = make_pipeline(game, recording_backend(lambda t: ZH[t], calls), tmp_path)
    assert again.run()["status"] == "completed"
    assert calls == []
    assert patch_dir.is_dir()


def test_sample_lists_pairs_and_validates_count(tmp_path):
    game = make_dialogue_game(tmp_path)
    db_path = tmp_path / "gg_agent.db"
    pipe = make_pipeline(game, recording_backend(lambda t: ZH[t], []), tmp_path)
    pipe.run()
    first = sample_units(db_path, pipe.run_id, 3, seed=42)
    assert first["count"] == 3
    for item in first["items"]:
        assert item["translation"] == ZH[item["source"]]
    assert sample_units(db_path, pipe.run_id, 3, seed=42) == first  # 同种子可复现
    assert sample_units(db_path, pipe.run_id, 100)["count"] == 4
    with pytest.raises(PipelineError, match="至少为 1"):
        sample_units(db_path, pipe.run_id, 0)
    with pytest.raises(PipelineError, match="没有这条流水线"):
        sample_units(db_path, "pl_missing", 3)
    # 一条全失败的流水线没有可抽检的内容，如实拒绝
    failing = make_pipeline(make_menu_game(tmp_path / "m2"), lambda batch: {}, tmp_path)
    assert failing.run()["status"] == "failed"
    with pytest.raises(PipelineError, match="还没有翻好的条目"):
        sample_units(db_path, failing.run_id, 3)


def test_target_template_detection_and_run_ids(tmp_path):
    for good in ("zh_hans", "en"):
        assert validate_target(good) == good
    for bad in ("gga_x", "", "ZH_hans", "zh hans", "../x", "zh-hans"):
        with pytest.raises(PipelineError, match="目标语言"):
            validate_target(bad)
    game = make_dialogue_game(tmp_path)
    assert list_templates(game) == ["template"]
    (game / "game/tl/gga_zh_hans").mkdir(parents=True)
    (game / "game/tl/gga_zh_hans/localization.rpy").write_text("补丁", encoding="utf-8")
    (game / "game/tl/empty_lang").mkdir()
    assert list_templates(game) == ["template"]  # gga_ 和没有 .rpy 的目录都不算模板
    assert find_project(tmp_path / "missing") is None
    nested = make_dialogue_game(tmp_path / "outer" / "steam" / "DemoGame")
    assert find_project(tmp_path / "outer") == nested
    assert find_project(nested) == nested
    assert run_id_for(game, "template", "zh_hans") == run_id_for(game, "template", "zh_hans")
    assert run_id_for(game, "template", "zh_hans") != run_id_for(game, "template", "en")


def test_iter_batches_respects_count_and_char_limits():
    units = [TextUnit(f"u{i}", f"菜单{i}", None) for i in range(30)]
    assert [len(batch) for batch in iter_batches(units)] == [24, 6]
    long_pair = [TextUnit(f"l{i}", "x" * 4000, None) for i in range(2)]
    assert [len(batch) for batch in iter_batches(long_pair)] == [1, 1]
    mixed = [
        TextUnit("big", "y" * 7000, None),
        TextUnit("a", "aaa", None),
        TextUnit("b", "bbb", None),
    ]
    assert [[u.id for u in b] for b in iter_batches(mixed)] == [["big"], ["a", "b"]]


def test_existing_target_dir_fails_at_install_honestly(tmp_path):
    game = make_dialogue_game(tmp_path)
    existing = game / "game/tl/gga_zh_hans"
    existing.mkdir(parents=True)
    (existing / "localization.rpy").write_text("用户自己的文件", encoding="utf-8")
    pipe = make_pipeline(game, recording_backend(lambda t: ZH[t], []), tmp_path)
    status = pipe.run()
    assert status["status"] == "failed" and status["stage"] == "install"
    assert "拒绝覆盖" in status["detail"]
    assert (existing / "localization.rpy").read_text(encoding="utf-8") == "用户自己的文件"


def test_scan_failure_reports_honestly(tmp_path):
    game = make_dialogue_game(tmp_path)
    (game / "game/tl/template/script.rpy").write_text(
        'translate template strings:\n\n    jump "other"\n', encoding="utf-8"
    )
    pipe = make_pipeline(game, recording_backend(lambda t: ZH[t], []), tmp_path)
    status = pipe.run()
    assert status["status"] == "failed" and status["stage"] == "scan"
    assert "扫描翻译模板失败" in status["detail"]
    assert not (game / "game/tl/gga_zh_hans").exists()


def test_backend_garbage_response_counts_as_failures(tmp_path):
    """后端整批返回非对象：全部如实记失败，不写回、不冒充成功。"""
    game = make_dialogue_game(tmp_path)
    pipe = make_pipeline(game, lambda batch: "not-a-dict", tmp_path)
    status = pipe.run()
    assert status["status"] == "failed"
    assert (status["translated"], status["failed"]) == (0, 4)
    assert not (game / "game/tl/gga_zh_hans").exists()


# -- 质量线（#240 E 线）：术语表译后校验 + 占位符保护 -----------------------


def test_glossary_violation_warns_but_still_installs(tmp_path):
    """术语漏翻计 warning、不拦写回；续翻时警告计数从库里接上不清零。"""
    game = make_dialogue_game(tmp_path)
    glossary = {"Welcome": "迎接"}
    calls = []
    # 首轮 Preferences 漏译：流水线失败（不写回），Welcome 漏翻计 warning
    pipe = make_pipeline(
        game,
        recording_backend(lambda t: ZH[t], calls, fail_texts={"Preferences"}),
        tmp_path,
        glossary=glossary,
    )
    status = pipe.run()
    assert status["status"] == "failed"
    assert status["warnings"] == 1  # 「Welcome!」的译文里没有固定译法「迎接」
    with db.connect(tmp_path / "gg_agent.db") as conn:
        row = conn.execute(
            "SELECT ok,warning FROM translate_pipeline_units WHERE run_id=? AND unit_id=?",
            (pipe.run_id, WELCOME_ID),
        ).fetchone()
    assert row["ok"] == 1 and "术语表漏翻" in row["warning"] and "Welcome" in row["warning"]
    # 续翻只补失败那条，警告计数从库里接上不清零，最终照常写回
    again = make_pipeline(
        game, recording_backend(lambda t: ZH[t], calls), tmp_path, glossary=glossary
    )
    assert again.run()["status"] == "completed"
    assert again.status()["warnings"] == 1
    assert len(calls) == 5


def test_glossary_followed_exactly_has_no_warning(tmp_path):
    game = make_dialogue_game(tmp_path)

    def backend(batch):
        return {unit.id: ZH[unit.text] for unit in batch}

    pipe = make_pipeline(game, backend, tmp_path, glossary={"Start": "开始"})
    status = pipe.run()
    assert status["status"] == "completed" and status["warnings"] == 0


def test_placeholder_violation_retries_once_then_fails_honestly(tmp_path):
    """占位符丢了：可选单条重试一次，仍坏如实失败并计 warning，绝不写回。"""
    game = make_dialogue_game(tmp_path)
    seen = []

    def backend(batch):
        seen.extend(unit.id for unit in batch)
        out = {}
        for unit in batch:
            value = ZH[unit.text]
            if unit.text == "Hello [player]!":
                value = "你好！"  # [player] 丢了：写回去游戏会炸
            out[unit.id] = value
        return out

    pipe = make_pipeline(game, backend, tmp_path, retry_invalid=True)
    status = pipe.run()
    assert status["status"] == "failed"
    assert (status["translated"], status["failed"], status["warnings"]) == (3, 1, 1)
    player_id = "start_5432abcd:0"
    assert seen.count(player_id) == 2  # 首轮 + 单条重试
    with db.connect(tmp_path / "gg_agent.db") as conn:
        row = conn.execute(
            "SELECT ok,error,warning FROM translate_pipeline_units WHERE run_id=? AND unit_id=?",
            (pipe.run_id, player_id),
        ).fetchone()
    assert row["ok"] == 0 and "占位符" in row["warning"] and "[player]" in row["warning"]
    assert not (game / "game/tl/gga_zh_hans").exists()


def test_placeholder_violation_retry_recovers(tmp_path):
    game = make_dialogue_game(tmp_path)
    tries = {}

    def backend(batch):
        out = {}
        for unit in batch:
            n = tries.get(unit.id, 0)
            tries[unit.id] = n + 1
            value = ZH[unit.text]
            if unit.text == "Hello [player]!" and n == 0:
                value = "你好！"  # 第一次丢占位符，重试给对的
            out[unit.id] = value
        return out

    pipe = make_pipeline(game, backend, tmp_path, retry_invalid=True)
    status = pipe.run()
    assert status["status"] == "completed" and status["warnings"] == 0
    assert tries["start_5432abcd:0"] == 2
    patch = (game / "game/tl/gga_zh_hans/localization.rpy").read_text(encoding="utf-8")
    assert '    e "你好，[player]！"' in patch


def test_placeholder_violation_without_retry_counts_failure(tmp_path):
    """retry_invalid 关（默认）：不重试，直接如实失败并计 warning。"""
    game = make_dialogue_game(tmp_path)
    seen = []

    def backend(batch):
        seen.extend(unit.id for unit in batch)
        return {
            unit.id: ("你好！" if unit.text == "Hello [player]!" else ZH[unit.text])
            for unit in batch
        }

    pipe = make_pipeline(game, backend, tmp_path)  # 默认 retry_invalid=False
    status = pipe.run()
    assert status["status"] == "failed"
    assert (status["translated"], status["failed"], status["warnings"]) == (3, 1, 1)
    assert seen.count("start_5432abcd:0") == 1  # 没有重试
    assert not (game / "game/tl/gga_zh_hans").exists()
