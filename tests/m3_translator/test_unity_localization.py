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
        ul.apply(game, "en", "UI", {}, backup_dir=tmp_path / "backups")
    with pytest.raises(ul.UnityLocalizationError, match="offset"):
        ul.preview(game, "en", offset=-1)
    with pytest.raises(ul.UnityLocalizationError, match="limit"):
        ul.preview(game, "en", limit=0)


# ---- P0-1：写回护栏（写前哈希/备份/失败回滚） ----

import types


class _FakeObj:
    def __init__(self, data):
        self.data = data
        self.type = types.SimpleNamespace(name="MonoBehaviour")

    def read_typetree(self):
        return self.data

    def save_typetree(self, data):
        self.data = data


class _FakeFile:
    def __init__(self, harness):
        self._harness = harness

    def save(self, packer="lz4"):
        return b"new-bundle-bytes:" + str(self._harness.save_count).encode()


class _FakeEnv:
    def __init__(self, harness):
        self.objects = [_FakeObj(harness.data)]
        self.file = _FakeFile(harness)


class _FakeUnityPyHarness:
    """fake UnityPy：load() 返回捕获当前 data 的 env；file.save() 可预测。"""

    def __init__(self):
        self.data = {
            "m_Name": "UI_en",
            "m_TableData": [{"m_Id": "1", "m_Localized": "Hello"}],
        }
        self.save_count = 0

    def load(self, path):
        return _FakeEnv(self)

    def file_save(self):
        self.save_count += 1
        return _FakeFile(self).save()


def _install_fake_unitypy(monkeypatch):
    harness = _FakeUnityPyHarness()
    fake = types.ModuleType("UnityPy")
    fake.load = harness.load
    monkeypatch.setitem(sys.modules, "UnityPy", fake)
    return harness


def _setup_apply_game(tmp_path):
    aa = tmp_path / "Demo_Data" / "StreamingAssets" / "aa" / "StandaloneWindows64"
    aa.mkdir(parents=True)
    bundle = aa / "localization-string-tables-english_assets_all.bundle"
    bundle.write_bytes(b"original-bundle-bytes")
    return tmp_path, bundle


def test_apply_guarded_write_records_before_hash_and_backup(tmp_path, monkeypatch):
    """P0-1：sha256_before 等于写前真实哈希；备份 .bak 哈希一致；无 tmp 残留。"""
    game, bundle = _setup_apply_game(tmp_path)
    before = ul.hashlib.sha256(bundle.read_bytes()).hexdigest()
    harness = _install_fake_unitypy(monkeypatch)
    backups = tmp_path / "backups"

    out = ul.apply(game, "en", "UI", {"1": "Hola"}, backup_dir=backups)

    assert out["sha256_before"] == before
    assert out["sha256_before"] != out["sha256_after"]
    assert out["backup_path"]
    bak = list(backups.rglob("*"))
    assert any(b.name.endswith(".bak") or b.is_file() for b in bak)
    assert any(
        ul.hashlib.sha256(b.read_bytes()).hexdigest() == before
        for b in bak
        if b.is_file()
    )
    # bundle 内容已是新 payload，无临时文件残留
    assert bundle.read_bytes() == b"new-bundle-bytes:0"
    assert not list(bundle.parent.glob("*.gga.tmp"))


def test_apply_rolls_back_when_reload_validation_fails(tmp_path, monkeypatch):
    """P0-1：重载校验失败抛异常，且原 bundle 字节完全恢复、备份可用。"""
    game, bundle = _setup_apply_game(tmp_path)
    original = bundle.read_bytes()
    before = ul.hashlib.sha256(original).hexdigest()
    harness = _install_fake_unitypy(monkeypatch)
    backups = tmp_path / "backups"

    # 重载校验（第二次 _tables）返回空表：触发「表不见了」路径
    calls = {"n": 0}
    real_tables = ul._tables

    def fake_tables(env):
        calls["n"] += 1
        if calls["n"] >= 2:
            return {}
        return real_tables(env)

    monkeypatch.setattr(ul, "_tables", fake_tables)
    with pytest.raises(ul.UnityLocalizationError, match="已回滚"):
        ul.apply(game, "en", "UI", {"1": "Hola"}, backup_dir=backups)

    assert bundle.read_bytes() == original
    assert ul.hashlib.sha256(bundle.read_bytes()).hexdigest() == before
    assert any(
        ul.hashlib.sha256(b.read_bytes()).hexdigest() == before
        for b in backups.rglob("*")
        if b.is_file()
    )


def test_apply_rolls_back_when_translation_mismatch(tmp_path, monkeypatch):
    """P0-1：重载后译文不一致同样回滚。"""
    game, bundle = _setup_apply_game(tmp_path)
    original = bundle.read_bytes()
    harness = _install_fake_unitypy(monkeypatch)
    backups = tmp_path / "backups"

    calls = {"n": 0}
    real_tables = ul._tables

    def fake_tables(env):
        calls["n"] += 1
        if calls["n"] >= 2:
            data = {"m_TableData": [{"m_Id": "1", "m_Localized": "WRONG"}]}
            return {"UI_en": (_FakeObj(data), data)}
        return real_tables(env)

    monkeypatch.setattr(ul, "_tables", fake_tables)
    with pytest.raises(ul.UnityLocalizationError, match="已回滚"):
        ul.apply(game, "en", "UI", {"1": "Hola"}, backup_dir=backups)

    assert bundle.read_bytes() == original
