"""#198 第 3 片提示词包：默认加载、用户覆盖、回退、占位符、API。"""

import json
import threading
import urllib.error
import urllib.request

import pytest

from gg_agent import prompt_pack
from gg_agent.m3_translator.builtin import build_prompt
from gg_agent.m3_translator.realtime import build_luna_config


def test_defaults_are_chinese_galgame_prompts():
    prompts = {p["name"]: p for p in prompt_pack.list_prompts()}
    assert set(prompts) == {"agent_system", "translate", "translate_realtime"}
    assert all(p["source"] == "default" for p in prompts.values())
    assert "计划卡" in prompts["agent_system"]["text"]
    assert "{source_lang}" in prompts["translate"]["text"]
    assert "galgame" in prompts["translate"]["text"]
    assert "{srclang}" in prompts["translate_realtime"]["text"]


def test_override_save_and_fallback(tmp_path):
    saved = prompt_pack.save_prompt(tmp_path, "translate", "自定义模板 {source_lang}")
    assert saved["source"] == "override" and saved["text"] == "自定义模板 {source_lang}"
    assert (tmp_path / ".gg-agent" / "prompts" / "translate.md").exists()
    loaded = prompt_pack.load_prompt("translate", tmp_path)
    assert loaded["text"] == "自定义模板 {source_lang}"
    assert loaded["default_text"] != loaded["text"]
    # 空保存 = 回退默认
    restored = prompt_pack.save_prompt(tmp_path, "translate", "  ")
    assert restored["source"] == "default"
    assert not (tmp_path / ".gg-agent" / "prompts" / "translate.md").exists()
    # 覆盖文件损坏/为空也回退，不崩
    path = prompt_pack.override_path(tmp_path, "agent_system")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")
    assert prompt_pack.load_prompt("agent_system", tmp_path)["source"] == "default"
    with pytest.raises(ValueError):
        prompt_pack.load_prompt("nope", tmp_path)


def test_render_known_and_unknown_placeholders():
    out = prompt_pack.render("translate", source_lang="日文", target_lang="中文")
    assert "日文" in out and "中文" in out and "{source_lang}" not in out
    # 未知占位符（游戏标签）原样保留
    assert "{name}" in prompt_pack.render("translate", source_lang="ja", target_lang="zh")


def test_build_prompt_uses_pack_and_custom_template():
    out = build_prompt("こんにちは", "日文", "中文", [], {"アリス": "爱丽丝"})
    assert "galgame" in out and "爱丽丝" in out and "こんにちは" in out
    custom = build_prompt("x", "ja", "zh", [], {}, template="译 {source_lang}->{target_lang}")
    assert custom.startswith("译 ja->zh")


def test_luna_config_uses_realtime_prompt():
    cfg = build_luna_config("renpy")
    args = cfg["translatorsetting_entry"]["args"]
    assert "{srclang}" in args["自定义promt"] and "galgame" in args["自定义promt"]
    custom = build_luna_config("renpy", prompt_template="我的模板 {srclang}")
    assert custom["translatorsetting_entry"]["args"]["自定义promt"] == "我的模板 {srclang}"


def test_prompts_api_roundtrip(tmp_path):
    from gg_agent.server import make_server

    srv, _ = make_server(token="t" * 24, workspace=tmp_path / "ws", pan_cmd=[])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def call(method, path, body=None):
        req = urllib.request.Request(
            base + path,
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={"Content-Type": "application/json", "X-GG-Token": "t" * 24},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    try:
        code, data = call("GET", "/api/prompts")
        assert code == 200 and len(data["prompts"]) == 3
        code, data = call("POST", "/api/prompts", {"name": "agent_system", "text": "我的系统提示"})
        assert code == 200 and data["prompt"]["source"] == "override"
        code, data = call("GET", "/api/prompts")
        agent = next(p for p in data["prompts"] if p["name"] == "agent_system")
        assert agent["text"] == "我的系统提示"
        code, data = call("POST", "/api/prompts", {"name": "agent_system", "text": ""})
        assert code == 200 and data["prompt"]["source"] == "default"
        code, data = call("POST", "/api/prompts", {"name": "nope", "text": "x"})
        assert code == 422 and data["error"]["code"] == "invalid_prompt"
    finally:
        srv.shutdown()
