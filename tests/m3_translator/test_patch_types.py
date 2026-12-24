"""issue #38 第 1 项：补丁类型标注层 + 排序 + 发行版兼容检查。"""

from gg_agent.m3_translator.find_cn import (
    PatchResource,
    check_patch_compatibility,
    quality_key,
    search_localization,
)
from gg_agent.m3_translator.patch_types import (
    AnnotationSource,
    EditionKind,
    PatchAnnotation,
    PatchType,
    annotate_from_text,
    detect_patch_type,
)


def test_detect_human_ai_machine_unknown():
    assert detect_patch_type("人工汉化补丁 v1.2")[0] is PatchType.HUMAN
    assert detect_patch_type("AI润色版，机翻底稿")[0] is PatchType.AI_POLISHED
    assert detect_patch_type("AI机翻润色")[0] is PatchType.AI_POLISHED
    assert detect_patch_type("纯机翻，慎下")[0] is PatchType.MACHINE
    assert detect_patch_type("机器翻译未校对")[0] is PatchType.MACHINE
    assert detect_patch_type("汉化补丁")[0] is PatchType.UNKNOWN  # 没明说不猜


def test_detect_negation_not_machine():
    assert detect_patch_type("非机翻，汉化组制作")[0] is PatchType.HUMAN
    assert detect_patch_type("不是机翻")[0] is PatchType.HUMAN


def test_annotate_text_type_and_editions():
    a = annotate_from_text("人工汉化，适用于 Steam版/DL版 链接：https://pan.quark.cn/s/x")
    assert a.patch_type is PatchType.HUMAN
    assert a.editions == (EditionKind.STEAM, EditionKind.DOWNLOAD)
    assert a.source is AnnotationSource.DECLARED
    assert a.confidence == 0.8  # D4 封顶：文案声明不封满分
    assert "人工汉化" in a.evidence


def test_annotate_nothing_is_unknown_no_fake_source():
    a = annotate_from_text("好游戏推荐")
    assert a.patch_type is PatchType.UNKNOWN
    assert a.editions == ()
    assert a.source is AnnotationSource.UNKNOWN
    assert a.confidence == 0.0
    assert not a.is_ai


def test_ai_patch_must_be_labeled():
    a = annotate_from_text("纯机翻")
    d = a.to_dict()
    assert d["patch_type"] == "machine"
    assert d["patch_type_label"] == "纯机翻"
    assert d["is_ai"] is True


def test_annotation_sanitizes_garbage():
    a = PatchAnnotation(patch_type="瞎写", editions=["steam", "steam", "火星版"], confidence=9)
    assert a.patch_type is PatchType.UNKNOWN
    assert a.editions == (EditionKind.STEAM,)
    assert a.confidence == 0.8  # source 非 manual，9 也封顶 0.8，不自封满分
    b = PatchAnnotation.from_dict({"patch_type": "human", "editions": ["dl"], "source": "manual"})
    assert b.patch_type is PatchType.HUMAN
    assert b.editions == (EditionKind.DOWNLOAD,)
    assert b.source is AnnotationSource.MANUAL


def test_quality_type_first_unknown_not_human():
    human = PatchResource(
        "人工", urls=["x"], downloads=1, annotation=annotate_from_text("人工汉化")
    )
    ai = PatchResource(
        "AI", urls=["x"], downloads=9999, verified=True, annotation=annotate_from_text("AI润色")
    )
    unknown = PatchResource("未知", urls=["x"], downloads=9999, verified=True)
    machine = PatchResource(
        "机翻", urls=["x"], downloads=9999, verified=True, annotation=annotate_from_text("纯机翻")
    )
    ranked = sorted([machine, unknown, ai, human], key=quality_key, reverse=True)
    assert [r.name for r in ranked] == ["人工", "AI", "未知", "机翻"]


def test_quality_edition_mismatch_sinks():
    steam_patch = PatchResource(
        "S", urls=["x"], downloads=9999, annotation=annotate_from_text("人工汉化 Steam版")
    )
    dl_patch = PatchResource(
        "D", urls=["x"], downloads=1, annotation=annotate_from_text("人工汉化 DL版")
    )
    ranked = sorted(
        [steam_patch, dl_patch],
        key=lambda r: quality_key(r, game_edition="download"),
        reverse=True,
    )
    assert [r.name for r in ranked] == ["D", "S"]


def test_compatibility_wrong_edition_blocked_with_reason():
    patch = PatchResource("P", version="1.3", annotation=annotate_from_text("人工汉化 Steam版"))
    compat = check_patch_compatibility(patch, game_version="1.0", game_edition="download")
    assert not compat.ok
    assert any("发行版不同" in r for r in compat.reasons)


def test_compatibility_version_and_unknown_warnings():
    old = PatchResource("P", version="0.9")
    compat = check_patch_compatibility(old, game_version="1.0", game_edition="steam")
    assert not compat.ok
    assert any("低于本体" in r for r in compat.reasons)
    assert any("发行版未确认" in w or "没标注适用发行版" in w for w in compat.warnings)
    assert any("类型未标注" in w for w in compat.warnings)


def test_compatibility_ok_when_all_matches():
    patch = PatchResource("P", version="1.3", annotation=annotate_from_text("人工汉化 DL版"))
    compat = check_patch_compatibility(patch, game_version="1.0", game_edition="download")
    assert compat.ok
    assert compat.reasons == []
    assert compat.warnings == []


def test_search_localization_annotation_priority_and_sort():
    items = [
        {"name": "机翻版", "text": "纯机翻 https://pan.quark.cn/s/a", "downloads": 9999},
        {"name": "人工版", "text": "人工汉化 Steam版 https://pan.quark.cn/s/b"},
        # 显式字段压过文案：文案写机翻但站点字段声明人工（人工纠正）
        {
            "name": "纠正版",
            "text": "机翻 https://pan.quark.cn/s/c",
            "patch_type": "human",
            "editions": ["download"],
            "manual": True,
        },
    ]
    out = search_localization("某游戏", lambda _t: items, game_edition="download")
    assert out[0].name == "纠正版"  # 人工 + 发行版对得上
    assert out[0].annotation.source is AnnotationSource.MANUAL
    assert out[-1].name == "机翻版"
    assert out[-1].patch_type is PatchType.MACHINE
    d = out[0].to_dict()
    assert d["annotation"]["patch_type_label"] == "人工汉化"


def test_edition_parse_recognizes_detect_vocabulary():
    # detect_editions/infer 认的词，parse 也要认，别静默吃成 unknown
    assert EditionKind.parse("DMM版") is EditionKind.DOWNLOAD
    assert EditionKind.parse("通常版") is EditionKind.PACKAGE
    assert EditionKind.parse("限定版") is EditionKind.PACKAGE


def test_confidence_cap_by_source():
    # declared/inferred/unknown 封顶 0.8，manual 才 1.0（D4）
    for source in ("declared", "inferred", "unknown", "瞎写", None):
        a = PatchAnnotation.from_dict({"patch_type": "human", "source": source, "confidence": 1.0})
        assert a.confidence == 0.8, source
    m = PatchAnnotation.from_dict({"patch_type": "human", "source": "manual", "confidence": 1.5})
    assert m.confidence == 1.0
    # 历史数据自报 1.0 不反推人工：source 仍是 declared
    old = PatchAnnotation.from_dict(
        {"patch_type": "human", "source": "declared", "confidence": 1.0}
    )
    assert old.source is AnnotationSource.DECLARED and old.confidence == 0.8


def test_confidence_dirty_values_fall_back_to_zero():
    import math

    for dirty in (math.nan, math.inf, -math.inf, True, False, "0.9", "1", None, [1], {"x": 1}):
        a = PatchAnnotation.from_dict(
            {"patch_type": "human", "source": "manual", "confidence": dirty}
        )
        assert a.confidence == 0.0, dirty
    neg = PatchAnnotation(patch_type="human", source="manual", confidence=-3)
    assert neg.confidence == 0.0


def test_annotation_editions_dirty_shapes():
    assert PatchAnnotation(patch_type="human", editions="steam").editions == (EditionKind.STEAM,)
    assert PatchAnnotation.from_dict({"patch_type": "human", "editions": "dl"}).editions == (
        EditionKind.DOWNLOAD,
    )
    assert PatchAnnotation.from_dict({"patch_type": "human", "editions": 42}).editions == ()
    assert (
        PatchAnnotation.from_dict({"patch_type": "human", "editions": {"steam": 1}}).editions == ()
    )


def test_declared_field_confidence_capped_in_search():
    items = [{"name": "自报版", "text": "https://pan.quark.cn/s/a", "patch_type": "human"}]
    out = search_localization("某游戏", lambda _t: items)
    assert out[0].annotation.source is AnnotationSource.DECLARED
    assert out[0].annotation.confidence == 0.8  # 调用方自报 human 不等于人工确认
