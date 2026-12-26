import sys
import unicodedata

import pytest

from gg_agent.m3_translator import unity_localization as ul


def _game(tmp_path):
    aa = tmp_path / "Demo_Data" / "StreamingAssets" / "aa" / "StandaloneWindows64"
    aa.mkdir(parents=True)
    (aa / "localization-string-tables-english_assets_all.bundle").write_bytes(b"x")
    korean = unicodedata.normalize("NFD", "localization-string-tables-한국어_assets_all.bundle")
    (aa / korean).write_bytes(b"x")
    return tmp_path


def test_bundle_path_maps_locale_and_normalizes_korean(tmp_path):
    game = _game(tmp_path)
    assert ul._bundle_path(game, "en").name == (
        "localization-string-tables-english_assets_all.bundle"
    )
    korean = unicodedata.normalize("NFC", ul._bundle_path(game, "ko").name)
    assert korean.endswith("한국어_assets_all.bundle")
    with pytest.raises(ul.UnityLocalizationError, match="不支持的语言"):
        ul._bundle_path(game, "fr")
    with pytest.raises(ul.UnityLocalizationError, match="找不到"):
        ul._bundle_path(game, "zh-CN")


def test_validate_text_keeps_placeholders_and_tags():
    ul.validate_text("Hello {ProtagonistName}", "Hola {ProtagonistName}")
    ul.validate_text("{A} meets {B}", "{B} conoce a {A}")  # 占位符可换序
    with pytest.raises(ul.UnityLocalizationError, match="占位符"):
        ul.validate_text("Hello {ProtagonistName}", "Hola")
    ul.validate_text("<link=Key_A>go</link>", "<link=Key_A>ir</link>")
    with pytest.raises(ul.UnityLocalizationError, match="标签"):
        ul.validate_text("<link=Key_A>go</link>", "ir")
    with pytest.raises(ul.UnityLocalizationError, match="空"):
        ul.validate_text("Hi", "  ")


def test_missing_unitypy_and_bad_arguments_have_clear_errors(tmp_path, monkeypatch):
    game = _game(tmp_path)
    monkeypatch.setitem(sys.modules, "UnityPy", None)
    with pytest.raises(ul.UnityLocalizationError, match="UnityPy"):
        ul.preview(game, "en")
    with pytest.raises(ul.UnityLocalizationError, match="translations"):
        ul.apply(game, "en", "UI", {})
    with pytest.raises(ul.UnityLocalizationError, match="offset"):
        ul.preview(game, "en", offset=-1)
    with pytest.raises(ul.UnityLocalizationError, match="limit"):
        ul.preview(game, "en", limit=0)
