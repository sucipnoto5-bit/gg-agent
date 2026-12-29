"""tyrano_ks 与 rpgmaker_json 的提取/写回测试（#200）。"""

from __future__ import annotations

import json

import pytest

from gg_agent.m3_translator import rpgmaker_json, tyrano_ks

# ---- Tyrano .ks ----

def test_ks_extract_cm_and_script(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    (game / "story.ks").write_text(
        "[cm]你好，世界！\n"
        "[iscript]\n"
        'const msg = "开始游戏";\n'
        "const n = 42;\n"
        "[/iscript]\n"
        "[cm]再见。\n",
        encoding="utf-8",
    )
    result = tyrano_ks.extract(game)
    assert result["engine"] == "tyrano"
    ids = [u["id"] for u in result["units"]]
    texts = {u["id"]: u["text"] for u in result["units"]}
    assert any("你好，世界" in t for t in texts.values())
    assert any("开始游戏" in t for t in texts.values())
    assert any("再见" in t for t in texts.values())
    assert len(ids) == len(set(ids))


def test_ks_apply_writes_back_and_backup(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    src = game / "story.ks"
    src.write_text(
        "[cm]你好，世界！\n[iscript]\nconst msg = \"开始游戏\";\n[/iscript]\n",
        encoding="utf-8",
    )
    units = tyrano_ks.extract(game)["units"]
    cm_id = next(u["id"] for u in units if "你好" in u["text"])
    script_id = next(u["id"] for u in units if "开始" in u["text"])
    backups = tmp_path / "backups"
    out = tyrano_ks.apply(game, {cm_id: "Hello, world!", script_id: "Start Game"}, backups)
    assert out["engine"] == "tyrano"
    assert out["files_written"] == 1
    new_text = src.read_text(encoding="utf-8")
    assert "Hello, world!" in new_text
    assert "Start Game" in new_text
    assert "[iscript]" in new_text and "[/iscript]" in new_text  # 块结构保留
    assert any(backups.rglob("*.bak"))  # 有备份（日期子目录里的 .bak）


def test_ks_apply_rejects_placeholder_loss(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    (game / "s.ks").write_text("[cm]{name}加入队伍！\n", encoding="utf-8")
    units = tyrano_ks.extract(game)["units"]
    uid = next(u["id"] for u in units if "加入" in u["text"])
    with pytest.raises(tyrano_ks.TyranoKsError):
        tyrano_ks.apply(game, {uid: "joined the party"}, tmp_path / "b")


# ---- RPG Maker MV/MZ ----

def test_rpgmaker_extract_and_apply(tmp_path):
    game = tmp_path / "game"
    (game / "data").mkdir(parents=True)
    data = {
        "traits": [{"id": 1, "description": "攻击\\C[1]提升\\C[0]"}],
        "switches": ["开关一"],
    }
    (game / "data" / "system.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=0), encoding="utf-8"
    )
    result = rpgmaker_json.extract(game)
    assert result["engine"] == "rpgmaker"
    texts = {u["id"]: u["text"] for u in result["units"]}
    desc_id = next(i for i in texts if "提升" in texts[i])
    # switches 是数组里的字符串，不在 _TEXT_FIELDS 里，不收集
    assert not any("开关一" in t for t in texts.values())

    out = rpgmaker_json.apply(game, {desc_id: "ATK\\C[1]up\\C[0]"}, tmp_path / "b")
    assert out["files_written"] == 1
    new_data = json.loads((game / "data" / "system.json").read_text(encoding="utf-8"))
    assert new_data["traits"][0]["description"] == "ATK\\C[1]up\\C[0]"
    assert new_data["switches"] == ["开关一"]  # 非文本字段不动


def test_rpgmaker_apply_rejects_placeholder_loss(tmp_path):
    game = tmp_path / "game"
    (game / "data").mkdir(parents=True)
    (game / "data" / "system.json").write_text(
        json.dumps({"title": "%1s币"}, ensure_ascii=False), encoding="utf-8"
    )
    units = rpgmaker_json.extract(game)["units"]
    tid = next(u["id"] for u in units if "币" in u["text"])
    with pytest.raises(rpgmaker_json.RpgMakerError):
        rpgmaker_json.apply(game, {tid: "gold"}, tmp_path / "b")
