"""AI 代操作 Luna 启动（issue #238）：配置注入 + 程序化启动链路。

apply_luna_config 把 GG-Agent 生成的 Luna 配置真正写进 userconfig；
launch_oneclick 注入后程序化拉起游戏与 Luna。本文件打桩验证，
不依赖真 Luna 安装（Windows CI 与无 Luna 的本机都要能跑）。
"""

import json

import pytest

from gg_agent.m3_translator.realtime import (
    apply_luna_config,
    build_luna_config,
    launch_oneclick,
)


@pytest.fixture()
def luna_userconfig(tmp_path):
    """造一个最小 Luna userconfig 目录（config.json + translatorsetting.json）。"""
    cfg_dir = tmp_path / "userconfig"
    cfg_dir.mkdir()
    (cfg_dir / "config.json").write_text(
        json.dumps({"fanyi": {"chatgpt-3rd-party": {"use": False}}, "fix_translate_rank": False}),
        encoding="utf-8",
    )
    (cfg_dir / "translatorsetting.json").write_text(
        json.dumps(
            {
                "chatgpt-3rd-party": {
                    "args": {"model": "gpt-4o-mini"},
                    "argstype": {"model": {"name": "模型"}},
                }
            }
        ),
        encoding="utf-8",
    )
    # translator 模块源（copyfrom 机制要求 copyed/<uid>.py 存在）
    translator_dir = tmp_path / "translator"
    translator_dir.mkdir()
    (translator_dir / "chatgpt-3rd-party.py").write_text(
        "# luna translator module\n", encoding="utf-8"
    )
    return cfg_dir


def test_apply_injects_fanyi_and_translatorsetting(luna_userconfig):
    cfg = build_luna_config("rpgmaker")
    report = apply_luna_config(luna_userconfig, cfg)

    assert report["injected"] == "ggagent-ollama"
    assert not report["errors"], report["errors"]

    config = json.loads((luna_userconfig / "config.json").read_text(encoding="utf-8"))
    assert "ggagent-ollama" in config["fanyi"]
    assert config["fanyi"]["ggagent-ollama"]["use"] is True
    # 顶层指针指向 GG-Agent 实例
    assert config["fix_translate_rank"] is True
    assert config["fix_translate_rank_rank"] == ["ggagent-ollama"]
    # 原条目不被删（只增不删）
    assert "chatgpt-3rd-party" in config["fanyi"]

    ts = json.loads((luna_userconfig / "translatorsetting.json").read_text(encoding="utf-8"))
    assert "ggagent-ollama" in ts
    # argstype 从模板深拷贝合并
    assert "argstype" in ts["ggagent-ollama"]
    assert ts["chatgpt-3rd-party"]["args"]["model"] == "gpt-4o-mini"  # 原条目保留


def test_apply_copies_translator_module(luna_userconfig):
    cfg = build_luna_config("rpgmaker")
    apply_luna_config(luna_userconfig, cfg)
    copyed = luna_userconfig.parent / "copyed" / "ggagent-ollama.py"
    assert copyed.is_file()
    assert "luna translator module" in copyed.read_text(encoding="utf-8")


def test_apply_backs_up_originals(luna_userconfig):
    cfg = build_luna_config("rpgmaker")
    report = apply_luna_config(luna_userconfig, cfg)
    assert len(report["backup"]) >= 1
    for bak in report["backup"]:
        assert bak.endswith(".ggagent.bak")


def test_apply_is_idempotent(luna_userconfig):
    cfg = build_luna_config("rpgmaker")
    apply_luna_config(luna_userconfig, cfg)
    apply_luna_config(luna_userconfig, cfg)  # 重复调用不炸
    config = json.loads((luna_userconfig / "config.json").read_text(encoding="utf-8"))
    assert config["fanyi"]["ggagent-ollama"]["use"] is True


def test_apply_missing_dir_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        apply_luna_config(tmp_path / "nope", build_luna_config("rpgmaker"))


class FakeProc:
    def __init__(self, pid):
        self.pid = pid


def test_launch_oneclick_injects_then_spawns(tmp_path, luna_userconfig, monkeypatch):
    """注入 Luna 配置 + 程序化拉起游戏与 Luna（打桩 spawner）。"""
    game_dir = tmp_path / "games" / "mygame"
    game_dir.mkdir(parents=True)
    game_exe = game_dir / "Game.exe"
    game_exe.write_bytes(b"MZ" + b"\x00" * 100)
    luna_exe = tmp_path / "LunaTranslator.exe"
    luna_exe.write_bytes(b"MZ" + b"\x00" * 100)

    spawned = []

    def fake_spawner(cmd, cwd=None):
        spawned.append((cmd, cwd))
        return FakeProc(len(spawned) * 1000)

    game, luna, inject = launch_oneclick(
        game_exe,
        luna_exe,
        config_dir=tmp_path / "cache" / "luna-ggagent",
        luna_userconfig=luna_userconfig,
        spawner=fake_spawner,
    )
    # 两个进程都拉起：游戏 + Luna
    assert len(spawned) == 2
    assert inject["injected"] == "ggagent-ollama"
    assert not inject["errors"]
    # 配置真的注入了 userconfig
    config = json.loads((luna_userconfig / "config.json").read_text(encoding="utf-8"))
    assert config["fanyi"]["ggagent-ollama"]["use"] is True


def test_launch_oneclick_without_userconfig_still_spawns(tmp_path, monkeypatch):
    """无 luna_userconfig 时退回旧路径（只写 luna_ggagent.json，不注入）。"""
    game_dir = tmp_path / "games" / "mygame"
    game_dir.mkdir(parents=True)
    game_exe = game_dir / "Game.exe"
    game_exe.write_bytes(b"MZ" + b"\x00" * 100)
    luna_exe = tmp_path / "LunaTranslator.exe"
    luna_exe.write_bytes(b"MZ" + b"\x00" * 100)

    spawned = []

    def fake_spawner(cmd, cwd=None):
        spawned.append(cmd)
        return FakeProc(1)

    game, luna, inject = launch_oneclick(
        game_exe,
        luna_exe,
        config_dir=tmp_path / "cache",
        spawner=fake_spawner,
    )
    assert len(spawned) == 2
    assert inject["injected"] is None  # 没注入
    # 独立配置文件仍写（旧路径兼容）
    assert (tmp_path / "cache" / "luna_ggagent.json").is_file()
