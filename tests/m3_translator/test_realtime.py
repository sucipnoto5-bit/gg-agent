"""Day 12 路线C测试：引擎检测、Luna 配置模板、Ollama 调用形态、一键启动。"""

import json
import tempfile
from pathlib import Path

from gg_agent.m3_translator.realtime import (
    build_luna_config,
    detect_engine,
    launch_oneclick,
)


def make_game(tmp_path, files):
    d = Path(tempfile.mkdtemp(dir=tmp_path))
    for name in files:
        (d / name).write_bytes(b"x")
    return d


def test_detect_engine_unity(tmp_path):
    assert detect_engine(make_game(tmp_path, ["UnityPlayer.dll", "Game.exe"])) == "unity"


def test_detect_engine_rpgmaker_and_renpy(tmp_path):
    assert detect_engine(make_game(tmp_path, ["Game.rgss3a", "Game.exe"])) == "rpgmaker"
    renpy_dir = make_game(tmp_path, [])
    (renpy_dir / "patch.rpa").write_bytes(b"x")
    (renpy_dir / "Renpy.exe").write_bytes(b"x")
    assert detect_engine(renpy_dir) == "renpy"
    assert detect_engine(make_game(tmp_path, ["data.xp3", "krkr.exe"])) == "kirikiri"


def test_detect_engine_unknown(tmp_path):
    assert detect_engine(make_game(tmp_path, ["readme.txt"])) == "unknown"


def test_luna_config_template():
    cfg = build_luna_config("unity", ollama_model="qwen2.5:7b")
    assert cfg["engine"] == "unity"
    assert cfg["hook"]["mode"] == "embed"  # Unity 走内嵌
    assert cfg["translate"]["backend"] == "ollama"
    assert cfg["translate"]["source_lang"] == "ja"


def test_luna_config_matches_real_schema():
    """配置片段必须逐键对齐 LunaTranslator 上游 chatgpt-3rd-party schema。"""
    cfg = build_luna_config("rpgmaker", ollama_model="qwen2.5:7b")
    assert cfg["fanyi_entry"]["copyfrom"] == "chatgpt-3rd-party"
    assert cfg["fanyi_entry"]["use"] is True
    args = cfg["translatorsetting_entry"]["args"]
    assert args["API接口地址"] == "http://127.0.0.1:11434/v1/chat/completions"
    assert args["SECRET_KEY"]  # Luna 要求非空
    assert args["model"] == "qwen2.5:7b"
    assert args["流式输出"] is True
    assert "Temperature" in args and "max_tokens" in args and "附带上下文个数" in args
    assert "使用自定义promt" in args and "自定义promt" in args


def test_launch_oneclick_spawns_both(tmp_path, monkeypatch):
    game_dir = make_game(tmp_path, ["Game.rgss3a", "Game.exe"])
    (game_dir / "Game.exe").write_bytes(b"MZ")
    spawned = []
    (tmp_path / "LunaTranslator.exe").write_bytes(b"MZ")

    class FakePopen:
        def __init__(self, args, **kw):
            spawned.append(args)
            self.args = args

    game, luna, _inject = launch_oneclick(
        game_dir / "Game.exe",
        tmp_path / "LunaTranslator.exe",
        config_dir=tmp_path,
        spawner=FakePopen,
    )
    assert game.args[0].endswith("Game.exe")
    assert luna.args[0].endswith("LunaTranslator.exe")
    # 配置文件已生成且内容正确
    cfg = json.loads((tmp_path / "luna_ggagent.json").read_text(encoding="utf-8"))
    assert cfg["engine"] == "rpgmaker"
    assert cfg["hook"]["special_code"] == "LUNA-RPGMAKER"
    assert len(spawned) == 2 and spawned[0] != spawned[1]


def test_luna_entry_is_copy_instance_with_full_args():
    cfg = build_luna_config("unity")
    e = cfg["fanyi_entry"]
    assert e["type"] == "api" and e["copyfrom"] == "chatgpt-3rd-party"
    assert e["is_gpt_like"] is True
    args = cfg["translatorsetting_entry"]["args"]
    assert len(args) == 26  # 上游 defaultconfig 全键，新 uid 不会被 syncconfig 补
    for k in ("top_p", "customparams", "modellistcache", "use_max_completion_tokens"):
        assert k in args
