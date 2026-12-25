"""桌面壳双击启动时 pan-engine 配置回退（扫码登录不出码回归）。"""

from __future__ import annotations

import json

from gg_agent import server


def test_pan_cmd_from_env_reads_settings_json(monkeypatch, tmp_path):
    cfg_dir = tmp_path / "gg-agent"
    cfg_dir.mkdir()
    (cfg_dir / "settings.json").write_text(
        json.dumps({"pan_engine_cmd": "E:/gg-tools/pan-engine.exe --data E:/gg-tools/pan-data"}),
        encoding="utf-8",
    )
    monkeypatch.delenv("GG_AGENT_PAN_ENGINE", raising=False)
    monkeypatch.setattr(server, "default_config_path", lambda: cfg_dir / "workspaces.json")

    assert server._pan_cmd_from_env() == [
        "E:/gg-tools/pan-engine.exe",
        "--data",
        "E:/gg-tools/pan-data",
    ]


def test_pan_cmd_env_wins_over_settings(monkeypatch, tmp_path):
    cfg_dir = tmp_path / "gg-agent"
    cfg_dir.mkdir()
    (cfg_dir / "settings.json").write_text(
        json.dumps({"pan_engine_cmd": "from-settings.exe"}), encoding="utf-8"
    )
    monkeypatch.setenv("GG_AGENT_PAN_ENGINE", "from-env.exe --data /tmp")
    monkeypatch.setattr(server, "default_config_path", lambda: cfg_dir / "workspaces.json")

    assert server._pan_cmd_from_env() == ["from-env.exe", "--data", "/tmp"]
