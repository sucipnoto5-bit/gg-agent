"""#260 D1 数值编辑引擎测试：fixture 全离线，合成 JSON 存档。

覆盖：计划卡换算语义、正常修改、字段找不到、类型不符、范围出界、
换算不整除、模板驱动、rpgsave 往返、写后复验失败回滚（逐字节一致）、
op_log、备份还原、解读说明坏定义拒载。
清理只靠 pytest 的 tmp_path，不用 unlink 真删。
"""

from __future__ import annotations

import base64
import hashlib
import json
import zlib
from pathlib import Path

import pytest

from gg_agent.core import db
from gg_agent.m4_gamedata import save_inspect, value_engine
from gg_agent.m4_gamedata.value_engine import ValuesError

SPEC = {
    "game": "测试RPG",
    "wrapper": "plain",
    "fields": [
        {"label": "金币", "path": "gold", "type": "int", "min": 0, "max": 9999999},
        {"label": "HP", "path": "actors[0].hp", "type": "int", "min": 1, "max": 9999},
        {"label": "敏捷", "path": "actors[0].agi", "type": "int", "min": 1, "max": 999},
        {"label": "药水数量", "path": "items.potion", "type": "int", "min": 0, "max": 99},
        {
            "label": "金币(分)",
            "path": "wallet.cents",
            "type": "int",
            "scale": 100,
            "min": 0,
            "max": 100000000,
        },
        {"label": "称号", "path": "title", "type": "str"},
        {"label": "无敌", "path": "flags.invincible", "type": "bool"},
    ],
    "templates": {
        "首充大礼包": {"set": {"金币": 999999, "HP": 9999}},
        "捡点药水": {"add": {"药水数量": 10}},
    },
}

SAVE = {
    "gold": 100,
    "actors": [{"hp": 50, "agi": 10}],
    "items": {"potion": 3},
    "wallet": {"cents": 250},
    "title": "新手",
    "flags": {"invincible": False},
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture()
def save_file(tmp_path: Path) -> Path:
    path = tmp_path / "save1.json"
    path.write_text(json.dumps(SAVE, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture()
def backup_dir(tmp_path: Path) -> Path:
    return tmp_path / "backups" / "value-engine"


def test_plan_converts_display_value_via_scale(save_file: Path) -> None:
    resolved = value_engine.plan_changes(save_file, SPEC, [{"label": "金币(分)", "value": 50000}])
    assert len(resolved) == 1
    row = resolved[0]
    assert row["path"] == "wallet.cents"
    assert row["old_stored"] == 250
    assert row["new_stored"] == 500  # 显示值 50000 ÷ scale 100
    assert row["old_display"] == 25000  # 存储值 250 × 100
    assert row["new_display"] == 50000


def test_apply_updates_file_and_backup_is_byte_identical(save_file: Path, backup_dir: Path) -> None:
    before_bytes = save_file.read_bytes()
    before_sha = _sha256(save_file)

    result = value_engine.apply_changes(
        save_file, SPEC, [{"label": "金币", "value": 5000}], backup_dir=backup_dir
    )

    data = json.loads(save_file.read_text(encoding="utf-8"))
    assert data["gold"] == 5000
    assert result["rolled_back"] is False
    assert result["applied"][0]["old_stored"] == 100
    assert result["applied"][0]["new_stored"] == 5000
    assert result["backup"]["sha256_before"] == before_sha
    assert result["backup"]["sha256_after"] == _sha256(save_file)
    backups = list(backup_dir.rglob("*.bak"))
    assert len(backups) == 1
    assert backups[0].read_bytes() == before_bytes  # 备份逐字节等于改前文件


def test_missing_field_reports_all_problems_and_writes_nothing(
    save_file: Path, backup_dir: Path
) -> None:
    before_sha = _sha256(save_file)
    with pytest.raises(ValuesError) as exc:
        value_engine.apply_changes(
            save_file,
            SPEC,
            [{"label": "不存在", "value": 1}, {"label": "也没有", "value": 2}],
            backup_dir=backup_dir,
        )
    assert exc.value.code == "changes_invalid"
    assert "不存在" in exc.value.message and "也没有" in exc.value.message
    assert _sha256(save_file) == before_sha
    assert not backup_dir.exists() or not any(backup_dir.rglob("*.bak"))


def test_type_mismatch_rejected(save_file: Path, backup_dir: Path) -> None:
    save_file.write_text(json.dumps({**SAVE, "gold": "100"}, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValuesError) as exc:
        value_engine.apply_changes(
            save_file, SPEC, [{"label": "金币", "value": 5}], backup_dir=backup_dir
        )
    assert exc.value.code == "type_mismatch"
    assert "int" in exc.value.message and "str" in exc.value.message


def test_bool_stored_as_int_is_type_mismatch(save_file: Path, backup_dir: Path) -> None:
    data = json.loads(json.dumps(SAVE))
    data["flags"]["invincible"] = 1  # 游戏把布尔存成了数字，说明和实际对不上
    save_file.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValuesError) as exc:
        value_engine.apply_changes(
            save_file, SPEC, [{"label": "无敌", "value": True}], backup_dir=backup_dir
        )
    assert exc.value.code == "type_mismatch"


def test_range_violation_rejected(save_file: Path, backup_dir: Path) -> None:
    with pytest.raises(ValuesError) as exc:
        value_engine.apply_changes(
            save_file, SPEC, [{"label": "金币", "value": 99999999}], backup_dir=backup_dir
        )
    assert exc.value.code == "range_violation"


def test_save_structure_mismatch_reports_field_missing(save_file: Path) -> None:
    data = json.loads(json.dumps(SAVE))
    del data["wallet"]  # 实际存档没有解读说明声明的键
    save_file.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValuesError) as exc:
        value_engine.plan_changes(save_file, SPEC, [{"label": "金币(分)", "value": 100}])
    assert exc.value.code == "field_missing"
    assert "wallet.cents" in exc.value.message
    assert "不猜不跳过" in exc.value.message


def test_scale_fraction_rejected_but_add_works(save_file: Path, backup_dir: Path) -> None:
    with pytest.raises(ValuesError) as exc:
        value_engine.apply_changes(
            save_file, SPEC, [{"label": "金币(分)", "value": 12345}], backup_dir=backup_dir
        )
    assert exc.value.code == "scale_mismatch"  # 12345 ÷ 100 不整除，不四舍五入

    result = value_engine.apply_changes(
        save_file, SPEC, [{"label": "药水数量", "value": 2, "op": "add"}], backup_dir=backup_dir
    )
    data = json.loads(save_file.read_text(encoding="utf-8"))
    assert data["items"]["potion"] == 5  # 3 + 2
    assert result["applied"][0]["op"] == "add"


def test_rpgsave_base64_zlib_roundtrip(tmp_path: Path, backup_dir: Path) -> None:
    save = tmp_path / "save1.rpgsave"
    save.write_bytes(base64.b64encode(zlib.compress(json.dumps(SAVE).encode())))
    spec = {**SPEC, "wrapper": "base64_zlib"}

    value_engine.apply_changes(save, spec, [{"label": "HP", "value": 9999}], backup_dir=backup_dir)

    result = save_inspect.inspect_save_file(save)  # 游戏侧解析口径仍认得
    assert result["format"] == "rpgmaker_mv_mz_json"
    assert result["fields"]["actors[0].hp"] == 9999


def test_post_verify_failure_rolls_back_byte_identical(
    save_file: Path, backup_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before_bytes = save_file.read_bytes()
    db_path = tmp_path / "gg_agent.db"

    def bad_dump(data, wrapper):
        # 模拟写盘内容与计划不符（校验机制要用真实字节，不能 mock 掉）
        return json.dumps(SAVE, ensure_ascii=False).encode("utf-8")

    monkeypatch.setattr(value_engine, "dump_save", bad_dump)
    with pytest.raises(ValuesError) as exc:
        value_engine.apply_changes(
            save_file,
            SPEC,
            [{"label": "金币", "value": 5000}],
            backup_dir=backup_dir,
            db_path=db_path,
        )
    assert exc.value.code == "post_verify_failed"
    assert save_file.read_bytes() == before_bytes  # 回滚逐字节还原
    with db.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT status FROM op_log WHERE action='values_apply' ORDER BY id"
        ).fetchall()
    assert [r["status"] for r in rows] == ["started", "rolled_back"]


def test_op_log_records_started_and_success(
    save_file: Path, backup_dir: Path, tmp_path: Path
) -> None:
    db_path = tmp_path / "gg_agent.db"
    result = value_engine.apply_changes(
        save_file,
        SPEC,
        [{"label": "称号", "value": "勇者"}, {"label": "无敌", "value": True}],
        backup_dir=backup_dir,
        db_path=db_path,
    )
    data = json.loads(save_file.read_text(encoding="utf-8"))
    assert data["title"] == "勇者" and data["flags"]["invincible"] is True
    with db.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT module, status, backup_path, operation_id FROM op_log ORDER BY id"
        ).fetchall()
    assert [r["status"] for r in rows] == ["started", "success"]
    assert {r["module"] for r in rows} == {"m4"}
    assert len({r["operation_id"] for r in rows}) == 1
    assert rows[-1]["backup_path"] == result["backup"]["backup_path"]
    assert result["operation_id"] == rows[-1]["operation_id"]


def test_restore_backup_byte_identical_and_refuses_wrong_sha(
    save_file: Path, backup_dir: Path
) -> None:
    original_bytes = save_file.read_bytes()
    original_sha = _sha256(save_file)
    result = value_engine.apply_changes(
        save_file, SPEC, [{"label": "金币", "value": 777}], backup_dir=backup_dir
    )
    assert _sha256(save_file) != original_sha

    restored = value_engine.restore_backup(
        save_file, Path(result["backup"]["backup_path"]), result["backup"]["sha256_before"]
    )
    assert restored["sha256"] == original_sha
    assert save_file.read_bytes() == original_bytes  # 还原逐字节一致


def test_restore_refuses_backup_that_does_not_match_record(
    save_file: Path, backup_dir: Path
) -> None:
    result = value_engine.apply_changes(
        save_file, SPEC, [{"label": "金币", "value": 777}], backup_dir=backup_dir
    )
    fake = "0" * 64
    with pytest.raises(ValuesError) as exc:
        value_engine.restore_backup(save_file, Path(result["backup"]["backup_path"]), fake)
    assert exc.value.code == "backup_mismatch"
    data = json.loads(save_file.read_text(encoding="utf-8"))
    assert data["gold"] == 777  # 拒绝不等于乱动，文件保持修改后状态


def test_template_drives_changes(save_file: Path, backup_dir: Path) -> None:
    changes = value_engine.resolve_template(SPEC, "首充大礼包")
    assert changes == [
        {"label": "金币", "value": 999999, "op": "set"},
        {"label": "HP", "value": 9999, "op": "set"},
    ]
    value_engine.apply_changes(save_file, SPEC, changes, backup_dir=backup_dir)
    data = json.loads(save_file.read_text(encoding="utf-8"))
    assert data["gold"] == 999999 and data["actors"][0]["hp"] == 9999
    with pytest.raises(ValuesError) as exc:
        value_engine.resolve_template(SPEC, "没有这个模板")
    assert exc.value.code == "template_unknown"


def test_load_spec_rejects_bad_definitions() -> None:
    dup = {
        "game": "x",
        "fields": [{"label": "金币", "path": "gold"}, {"label": "金币", "path": "money"}],
    }
    with pytest.raises(ValuesError) as exc:
        value_engine.load_spec(dup)
    assert exc.value.code == "spec_invalid"

    bad_scale = {"game": "x", "fields": [{"label": "金币", "path": "gold", "scale": 0}]}
    with pytest.raises(ValuesError):
        value_engine.load_spec(bad_scale)

    bad_path = {"game": "x", "fields": [{"label": "金币", "path": "a..b"}]}
    with pytest.raises(ValuesError):
        value_engine.load_spec(bad_path)

    inverted = {
        "game": "x",
        "fields": [{"label": "金币", "path": "gold", "min": 100, "max": 1}],
    }
    with pytest.raises(ValuesError):
        value_engine.load_spec(inverted)

    str_with_scale = {
        "game": "x",
        "fields": [{"label": "称号", "path": "title", "type": "str", "scale": 10}],
    }
    with pytest.raises(ValuesError):
        value_engine.load_spec(str_with_scale)


def test_missing_save_file_is_honest_404(tmp_path: Path, backup_dir: Path) -> None:
    with pytest.raises(ValuesError) as exc:
        value_engine.plan_changes(tmp_path / "nope.json", SPEC, [{"label": "金币", "value": 1}])
    assert exc.value.code == "save_missing"
    assert exc.value.status == 404


def test_binary_save_refused_not_blindly_edited(tmp_path: Path, backup_dir: Path) -> None:
    save = tmp_path / "game.save"
    save.write_bytes(b"\x8a\x1b\x8d\x81" + b"\x00" * 64)
    spec = {k: v for k, v in SPEC.items()}
    with pytest.raises(ValuesError) as exc:
        value_engine.apply_changes(
            save, spec, [{"label": "金币", "value": 1}], backup_dir=backup_dir
        )
    assert exc.value.code == "save_unreadable"
    assert save.read_bytes().startswith(b"\x8a\x1b\x8d\x81")  # 二进制一个字节没动


def test_plan_id_changes_when_params_change(save_file: Path) -> None:
    base = {"save": str(save_file), "spec": SPEC, "changes": [{"label": "金币", "value": 1}]}
    other = {"save": str(save_file), "spec": SPEC, "changes": [{"label": "金币", "value": 2}]}
    assert value_engine.plan_id(base) != value_engine.plan_id(other)
    assert value_engine.plan_id(base) == value_engine.plan_id(dict(base))
