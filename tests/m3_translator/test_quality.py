"""#240 E 线质量层单测：拒答检测各形态、占位符 diff、每游戏术语表、
降级链配置、批次重试与后端降级链切换。

全部离线：后端调用经假端点注入，绝不真调网络。
"""

from __future__ import annotations

import json

import pytest

from gg_agent.m3_translator.builtin import TranslateError
from gg_agent.m3_translator.quality import (
    BatchChainTranslator,
    ChainConfigError,
    ChainEndpoint,
    GlossaryError,
    detect_refusal,
    glossary_path,
    glossary_violations,
    load_chain_config,
    load_glossary,
    normalize_glossary,
    placeholder_diff,
    save_chain_config,
    save_glossary,
)
from gg_agent.m3_translator.renpy_patch import TextUnit

REFUSAL_EN = "I'm sorry, but I cannot assist with that request."


# -- 拒答检测 -------------------------------------------------------------


def test_detect_refusal_explicit_refusals_multilingual():
    cases = [
        REFUSAL_EN,
        "I cannot translate this content.",
        "很抱歉，我无法翻译这段内容。",
        "我不能协助处理该请求。",
        "申し訳ありませんが、この内容は翻訳できません。",
    ]
    for out in cases:
        verdict = detect_refusal("任意原文", out, target_lang="zh-CN")
        assert verdict["refused"] is True, out
        assert verdict["kind"] == "explicit", out


def test_detect_refusal_safety_declarations():
    for out in [
        "As an AI, I'm unable to help with that.",
        "This may violate our content policy.",
        "我是一个AI语言模型，无法协助。",
        "私はAIとしてお答えできません。",
    ]:
        verdict = detect_refusal("任意原文", out)
        assert verdict["refused"] is True, out
        assert verdict["kind"] == "safety", out


def test_detect_refusal_does_not_flag_normal_dialogue():
    # 能力否定单独出现不算拒答（角色台词常见）；元话语词必须是 tight 集合
    for out in [
        "I can't help it.",
        "我做不到，真的做不到。",
        "彼にはできませんと言った。",
        "Sorry, I'm busy today.",
        "今日は無理です。",
    ]:
        verdict = detect_refusal("任意原文", out, target_lang="zh-CN")
        assert verdict["refused"] is False, out


def test_detect_refusal_echo_rules():
    # 假名/含英文词句的复读 = 没翻
    assert detect_refusal("彼女は魔法を使った", "彼女は魔法を使った")["kind"] == "echo"
    assert detect_refusal("こんにちは！", "  こんにちは！ ")["kind"] == "echo"
    assert detect_refusal("Hello world", "Hello world", target_lang="zh-CN")["kind"] == "echo"
    # 合法复读：纯汉字、短拉丁词、数字标点
    assert detect_refusal("魔法", "魔法")["refused"] is False
    assert detect_refusal("OK", "OK", target_lang="zh-CN")["refused"] is False
    assert detect_refusal("123...", "123...")["refused"] is False


def test_detect_refusal_empty_outputs_and_result_shape():
    assert detect_refusal("任意", "") == {
        "refused": True,
        "kind": "empty",
        "detail": "译文为空或只有符号占位",
    }
    assert detect_refusal("任意", "。。…—")["kind"] == "empty"
    assert detect_refusal("任意", None)["kind"] == "empty"
    assert detect_refusal("こんにちは", "你好") == {"refused": False, "kind": "", "detail": ""}


# -- 占位符保护 -----------------------------------------------------------


def test_placeholder_diff_reports_missing_tokens():
    src = "Hello [player]! {w=2}{nw} [[literal]"
    assert placeholder_diff(src, "你好！{w=2}{nw} [[literal]") == ["[player]"]
    assert placeholder_diff(src, src) == []
    assert placeholder_diff("[a] [a]", "[a]") == ["[a]"]  # 多副本按计数抵扣
    assert placeholder_diff("plain", "") == []


# -- 每游戏术语表 ---------------------------------------------------------


def test_normalize_glossary_rules():
    assert normalize_glossary({" 勇者 ": " 勇者大人 "}) == {"勇者": "勇者大人"}
    with pytest.raises(GlossaryError, match="JSON 对象"):
        normalize_glossary([("a", "b")])
    with pytest.raises(GlossaryError, match="非空文本"):
        normalize_glossary({"a": "  "})
    with pytest.raises(GlossaryError, match="术语太长"):
        normalize_glossary({"x" * 101: "y"})
    with pytest.raises(GlossaryError, match="术语太多"):
        normalize_glossary({f"t{i}": "v" for i in range(2001)})


def test_glossary_save_load_roundtrip_and_symlink_rejection(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    assert load_glossary(game) == {}  # 没有文件 = 空表，不报错
    data = save_glossary(game, {" 勇者 ": " 勇者大人 ", "魔王": "魔皇"})
    assert data == {"勇者": "勇者大人", "魔王": "魔皇"}
    assert json.loads(glossary_path(game).read_text(encoding="utf-8"))["勇者"] == "勇者大人"
    assert load_glossary(game) == data
    save_glossary(game, {})  # 空对象 = 清空，不真删文件
    assert load_glossary(game) == {}
    glossary_path(game).write_text("{broken", encoding="utf-8")
    with pytest.raises(GlossaryError, match="JSON"):
        load_glossary(game)
    # 符号链接拒绝读写（不指向工作区外的文件）
    linked = tmp_path / "linked"
    linked.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    try:
        (linked / "glossary.json").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("本机不支持创建符号链接")
    with pytest.raises(GlossaryError, match="符号链接"):
        load_glossary(linked)
    with pytest.raises(GlossaryError, match="符号链接"):
        save_glossary(linked, {"a": "b"})


def test_glossary_violations_lists_missing_terms():
    g = {"勇者": "勇者大人", "魔王": "魔皇"}
    assert glossary_violations("勇者は魔王を倒した", "勇者大人打倒了魔皇", g) == []
    assert glossary_violations("勇者は魔王を倒した", "主角打倒了魔王", g) == ["勇者", "魔王"]
    assert glossary_violations("関係ない", "没有关系", g) == []


# -- 降级链配置 -----------------------------------------------------------


def test_chain_config_defaults_save_and_validation(tmp_path):
    db_path = tmp_path / "gg.db"
    assert load_chain_config(db_path) == {"refusal_threshold": 3, "retry_invalid": False}
    assert save_chain_config(db_path, refusal_threshold=5, retry_invalid=True) == {
        "refusal_threshold": 5,
        "retry_invalid": True,
    }
    assert load_chain_config(db_path)["retry_invalid"] is True
    assert save_chain_config(db_path)["refusal_threshold"] == 5  # None = 保持不变
    with pytest.raises(ChainConfigError, match="超出范围"):
        save_chain_config(db_path, refusal_threshold=11)
    with pytest.raises(ChainConfigError, match="必须是整数"):
        save_chain_config(db_path, refusal_threshold="abc")
    with pytest.raises(ChainConfigError, match="必须是布尔值"):
        save_chain_config(db_path, retry_invalid="false")


# -- 批次重试 + 后端降级链 -------------------------------------------------


def unit(i: int, text: str) -> TextUnit:
    return TextUnit(f"u{i}", text, None)


def test_chain_retries_refused_items_reduced_without_context():
    calls = []

    def behavior(text, use_context):
        calls.append((text, use_context))
        if text == "敏感句" and use_context:
            return REFUSAL_EN
        return f"译-{text}"

    chain = BatchChainTranslator([ChainEndpoint("only", behavior)])
    out = chain.translate_batch([unit(1, "第一句"), unit(2, "敏感句")])
    assert out == {"u1": "译-第一句", "u2": "译-敏感句"}
    assert ("敏感句", True) in calls and ("敏感句", False) in calls
    assert ("第一句", False) not in calls  # 正常条目不进重试轮
    assert chain.retries == 1 and chain.refused_total == 1
    assert chain.consecutive_failures == 0  # 救回来了就不算连续失败


def test_chain_switches_backend_after_threshold_and_emits_events():
    def refusing(text, use_context):
        raise TranslateError("backend_refused", "后端拒答")

    good_calls = []

    def good(text, use_context):
        good_calls.append((text, use_context))
        return f"译-{text}"

    events = []
    chain = BatchChainTranslator(
        [ChainEndpoint("refuser", refusing), ChainEndpoint("good", good)],
        refusal_threshold=1,
        on_event=events.append,
    )
    out = chain.translate_batch([unit(1, "甲"), unit(2, "乙")])
    assert out == {"u1": "译-甲", "u2": "译-乙"}
    assert chain.switches == [{"from": "refuser", "to": "good", "after": 1}]
    assert chain.active_name == "good"
    assert chain.refused_total == 4 and chain.error_total == 0  # 首翻 2 + 减半重试 2
    assert [e["event"] for e in events] == ["retry_reduced", "backend_switch"]
    assert events[1]["from"] == "refuser" and events[1]["to"] == "good"
    # 换后端只翻剩余条目；新后端第一次尝试仍带上下文（它自己的首翻），重试才去上下文
    assert {text for text, _ in good_calls} == {"甲", "乙"}


def test_chain_consecutive_failures_accumulate_before_switch():
    def refusing(text, use_context):
        raise TranslateError("backend_unreachable", "连不上")

    def good(text, use_context):
        return f"译-{text}"

    chain = BatchChainTranslator(
        [ChainEndpoint("a", refusing), ChainEndpoint("b", good)], refusal_threshold=2
    )
    assert chain.translate_batch([unit(1, "甲")]) == {}
    assert chain.active_name == "a" and chain.consecutive_failures == 1
    assert chain.translate_batch([unit(1, "甲")]) == {"u1": "译-甲"}
    assert chain.active_name == "b" and chain.switches[0]["after"] == 2
    # 失败条次按每次尝试如实计：两轮各计 首翻 1 + 减半重试 1 = 4
    assert chain.error_total == 4 and chain.refused_total == 0  # 连不上是失败不是拒答


def test_chain_exhausted_returns_partial_honestly():
    # 整条链都复读原文：条目如实缺席，不冒充成功，计数如实上报
    chain = BatchChainTranslator(
        [ChainEndpoint("echoer", lambda text, ctx: text)], refusal_threshold=3
    )
    out = chain.translate_batch([unit(1, "彼は行った"), unit(2, "彼は笑った")])
    assert out == {}
    assert chain.refused_total == 4  # 首轮 2 条 + 减半重试 2 条
    assert chain.consecutive_failures == 1  # 没有下一环，切不了


def test_chain_survives_arbitrary_backend_crash():
    def crash(text, use_context):
        raise RuntimeError("后端实现炸了")

    chain = BatchChainTranslator(
        [ChainEndpoint("crash", crash), ChainEndpoint("good", lambda text, ctx: "译")],
        refusal_threshold=1,
    )
    out = chain.translate_batch([unit(1, "甲")])
    assert out == {"u1": "译"}
    # 失败条次按每次尝试如实计：首翻 1 + 减半重试 1 = 2
    assert chain.error_total == 2 and chain.refused_total == 0
