"""Unity/XUnity 判定与安装：构造真实目录形状样本，不 mock 文件系统。

样本按论坛里真实的故障形态摆：Mono/IL2CPP 特征、两者残留冲突、
32 位游戏、已有 BepInEx 5/6、ReiPatcher/MelonLoader 叠装、
来历不明 winhttp.dll、下错包/包装目录/路径穿越 zip。
真游戏出中文与 Doorstop 加载是 Windows 真机项，这里只验判定与落盘。
"""

import zipfile

import pytest

from gg_agent.m3_translator.xunity import (
    XunityError,
    build_xunity_config,
    inspect_unity_game,
    install_xunity_packages,
    merge_xunity_config,
    plan_xunity_install,
    uninstall_xunity,
)
from tests.fixtures.pe_factory import make_pe


def put(path, data=b"x" * 32):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def mono_game(root, bits=64):
    make_pe(root / "Game.exe", bits=bits, imports=("KERNEL32.dll", "UnityPlayer.dll"))
    put(root / "UnityPlayer.dll")
    put(root / "Game_Data" / "globalgamemanagers")
    put(root / "Game_Data" / "Managed" / "Assembly-CSharp.dll")
    put(root / "Game_Data" / "Managed" / "UnityEngine.dll")
    return root


def il2cpp_game(root, bits=64):
    make_pe(root / "Game.exe", bits=bits, imports=("KERNEL32.dll", "UnityPlayer.dll"))
    put(root / "UnityPlayer.dll")
    put(root / "GameAssembly.dll")
    put(root / "Game_Data" / "globalgamemanagers")
    put(root / "Game_Data" / "il2cpp_data" / "Metadata" / "global-metadata.dat")
    return root


def make_zip(path, entries):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


def bepinex_zip(path, *, wrapper=""):
    p = f"{wrapper}/" if wrapper else ""
    return make_zip(
        path,
        {
            f"{p}winhttp.dll": b"doorstop",
            f"{p}doorstop_config.ini": b"[General]\nenabled=true\n",
            f"{p}BepInEx/core/BepInEx.dll": b"core",
        },
    )


def xunity_zip(path, *, il2cpp=False):
    return make_zip(
        path,
        {
            "BepInEx/plugins/XUnity.AutoTranslator/XUnity.AutoTranslator.Plugin.Core.dll": b"p",
            "BepInEx/plugins/XUnity.AutoTranslator/XUnity.AutoTranslator.Plugin.BepInEx.dll": b"p2",
            "BepInEx/core/XUnity.Common.dll": b"common",
        },
    )


# -- 判定 -------------------------------------------------------------------


def test_mono_game_plan_picks_bepinex5_and_mono_xunity(tmp_path):
    plan = plan_xunity_install(mono_game(tmp_path / "g"))
    assert plan["status"] == "ready"
    assert plan["inspection"]["backend"] == "mono"
    assert plan["inspection"]["arch"] == "x64"
    patterns = [p["asset_pattern"] for p in plan["packages"]]
    assert patterns[0] == "BepInEx_win_x64_5.x.zip"
    assert patterns[1] == "XUnity.AutoTranslator-BepInEx-{VERSION}.zip"
    assert "Language=zh-CN" in plan["config_preview"]


def test_il2cpp_32bit_plan_picks_bepinex6_il2cpp_x86(tmp_path):
    plan = plan_xunity_install(il2cpp_game(tmp_path / "g", bits=32))
    assert plan["status"] == "ready"
    assert plan["inspection"]["backend"] == "il2cpp"
    assert plan["inspection"]["arch"] == "x86"
    patterns = [p["asset_pattern"] for p in plan["packages"]]
    assert "Unity.IL2CPP-win-x86" in patterns[0]
    assert patterns[1] == "XUnity.AutoTranslator-BepInEx-IL2CPP-{VERSION}.zip"


def test_both_backends_is_conflict_not_a_guess(tmp_path):
    root = il2cpp_game(tmp_path / "g")
    put(root / "Game_Data" / "Managed" / "Assembly-CSharp.dll")  # 旧 Mono 版残留
    plan = plan_xunity_install(root)
    assert plan["status"] == "blocked"
    assert plan["inspection"]["backend"] == "conflict"
    assert plan["packages"] == []


def test_unity_without_backend_markers_blocks(tmp_path):
    root = tmp_path / "g"
    make_pe(root / "Game.exe", bits=64)
    put(root / "UnityPlayer.dll")
    put(root / "Game_Data" / "globalgamemanagers")
    info = inspect_unity_game(root)
    assert info["is_unity"] and info["backend"] == "unknown"
    assert info["blockers"]


def test_non_unity_is_not_unity(tmp_path):
    root = tmp_path / "g"
    put(root / "data.xp3")
    make_pe(root / "krkr.exe", bits=32)
    assert plan_xunity_install(root)["status"] == "not_unity"


def test_existing_compatible_bepinex_only_needs_xunity(tmp_path):
    root = mono_game(tmp_path / "g")
    put(root / "BepInEx" / "core" / "BepInEx.dll")
    put(root / "winhttp.dll")
    put(root / "doorstop_config.ini", b"[General]\nenabled=true\n")
    plan = plan_xunity_install(root)
    assert plan["status"] == "ready"
    assert [p["name"] for p in plan["packages"]] == ["XUnity.AutoTranslator"]


def test_existing_wrong_generation_bepinex_blocks(tmp_path):
    root = il2cpp_game(tmp_path / "g")
    put(root / "BepInEx" / "core" / "BepInEx.dll")  # BepInEx 5 装在 IL2CPP 游戏上
    put(root / "winhttp.dll")
    plan = plan_xunity_install(root)
    assert plan["status"] == "blocked"
    assert any("不匹配" in b for b in plan["blockers"])


def test_already_installed_xunity(tmp_path):
    root = mono_game(tmp_path / "g")
    put(root / "BepInEx" / "core" / "BepInEx.dll")
    put(root / "winhttp.dll")
    put(
        root
        / "BepInEx"
        / "plugins"
        / "XUnity.AutoTranslator"
        / "XUnity.AutoTranslator.Plugin.Core.dll"
    )
    assert plan_xunity_install(root)["status"] == "already_installed"


@pytest.mark.parametrize(
    "setup,needle",
    [
        (lambda r: put(r / "ReiPatcher" / "ReiPatcher.exe"), "ReiPatcher"),
        (lambda r: put(r / "MelonLoader" / "MelonLoader.dll"), "MelonLoader"),
        (lambda r: put(r / "winhttp.dll"), "winhttp.dll"),
    ],
)
def test_conflicting_loaders_block(tmp_path, setup, needle):
    root = mono_game(tmp_path / "g")
    setup(root)
    plan = plan_xunity_install(root)
    assert plan["status"] == "blocked"
    assert any(needle in b for b in plan["blockers"])


def test_disabled_doorstop_warns(tmp_path):
    root = mono_game(tmp_path / "g")
    put(root / "BepInEx" / "core" / "BepInEx.dll")
    put(root / "winhttp.dll")
    put(root / "doorstop_config.ini", b"[General]\nenabled=false\n")
    plan = plan_xunity_install(root)
    assert plan["status"] == "ready"
    assert any("enabled=false" in w for w in plan["warnings"])


# -- 配置 -------------------------------------------------------------------


def test_config_template_keys():
    cfg = build_xunity_config()
    assert "[Service]" in cfg and "Endpoint=GoogleTranslate" in cfg
    assert "Language=zh-CN" in cfg and "FromLanguage=ja" in cfg


def test_merge_config_preserves_user_settings():
    existing = (
        "[Service]\nEndpoint=DeepLTranslate ;我自己的\nFallbackEndpoint=GoogleTranslate\n"
        "\n[General]\nLanguage=en\nFromLanguage=ja\n"
        "\n[Behaviour]\nMaxCharactersPerTranslation=500\n"
    )
    merged = merge_xunity_config(existing)
    assert "Endpoint=GoogleTranslate ;我自己的" in merged  # 改值保留注释
    assert "FallbackEndpoint=GoogleTranslate" in merged  # 已有 fallback 不动
    assert "Language=zh-CN" in merged
    assert "MaxCharactersPerTranslation=500" in merged  # 其它节原样


def test_merge_config_adds_missing_sections():
    merged = merge_xunity_config("[Behaviour]\nEnableBatching=True\n")
    assert "[Service]" in merged and "[General]" in merged
    assert "EnableBatching=True" in merged


# -- 安装/卸载 ----------------------------------------------------------------


def install(root, tmp_path, **kw):
    return install_xunity_packages(
        root,
        backup_dir=tmp_path / "backups",
        quarantine_dir=tmp_path / "quarantine",
        **kw,
    )


def test_install_then_uninstall_restores_directory(tmp_path):
    root = mono_game(tmp_path / "g")
    before = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    manifest = install(
        root,
        tmp_path,
        bepinex_zip=bepinex_zip(tmp_path / "bepinex.zip"),
        xunity_zip=xunity_zip(tmp_path / "xunity.zip"),
    )
    assert (root / "winhttp.dll").is_file()
    cfg = (root / "BepInEx" / "config" / "AutoTranslatorConfig.ini").read_text()
    assert "Language=zh-CN" in cfg
    result = uninstall_xunity(manifest["manifest_path"], quarantine_dir=tmp_path / "quarantine")
    assert result["kept"] == []
    after = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    assert after == before  # 目录与装前一致


def test_install_overwrite_backs_up_and_uninstall_restores(tmp_path):
    root = mono_game(tmp_path / "g")
    put(root / "BepInEx" / "core" / "BepInEx.dll", b"old-core")
    put(root / "winhttp.dll", b"old-doorstop")
    put(root / "doorstop_config.ini", b"[General]\nenabled=true\n")
    manifest = install(root, tmp_path, xunity_zip=xunity_zip(tmp_path / "x.zip"))
    # 已有兼容 BepInEx 时只装 XUnity，不覆盖 core
    assert (root / "BepInEx" / "core" / "BepInEx.dll").read_bytes() == b"old-core"
    uninstall_xunity(manifest["manifest_path"], quarantine_dir=tmp_path / "quarantine")
    assert (root / "BepInEx" / "core" / "BepInEx.dll").read_bytes() == b"old-core"
    assert not (root / "BepInEx" / "plugins").exists()


def test_uninstall_keeps_user_modified_files(tmp_path):
    root = mono_game(tmp_path / "g")
    manifest = install(
        root,
        tmp_path,
        bepinex_zip=bepinex_zip(tmp_path / "b.zip"),
        xunity_zip=xunity_zip(tmp_path / "x.zip"),
    )
    cfg = root / "BepInEx" / "config" / "AutoTranslatorConfig.ini"
    cfg.write_text(cfg.read_text() + "\n[Behaviour]\nMaxCharactersPerTranslation=999\n")
    result = uninstall_xunity(manifest["manifest_path"], quarantine_dir=tmp_path / "quarantine")
    assert cfg.is_file()  # 用户改过的配置保留
    assert any(k["path"].endswith("AutoTranslatorConfig.ini") for k in result["kept"])
    assert not (root / "winhttp.dll").exists()


def test_wrong_package_rejected_before_writing(tmp_path):
    root = mono_game(tmp_path / "g")
    bad = make_zip(tmp_path / "bad.zip", {"readme.txt": b"not bepinex"})
    with pytest.raises(XunityError) as e:
        install(root, tmp_path, bepinex_zip=bad, xunity_zip=xunity_zip(tmp_path / "x.zip"))
    assert e.value.code == "wrong_package"
    assert not (root / "winhttp.dll").exists()
    assert not (root / "BepInEx").exists()


def test_wrapper_folder_zip_is_stripped(tmp_path):
    root = mono_game(tmp_path / "g")
    manifest = install(
        root,
        tmp_path,
        bepinex_zip=bepinex_zip(tmp_path / "b.zip", wrapper="BepInEx_win_x64"),
        xunity_zip=xunity_zip(tmp_path / "x.zip"),
    )
    assert (root / "winhttp.dll").is_file()
    assert not (root / "BepInEx_win_x64").exists()
    assert manifest["backend"] == "mono"


def test_path_traversal_zip_rejected(tmp_path):
    root = mono_game(tmp_path / "g")
    evil = make_zip(
        tmp_path / "evil.zip",
        {
            "winhttp.dll": b"x",
            "doorstop_config.ini": b"x",
            "BepInEx/core/BepInEx.dll": b"x",
            "../evil.dll": b"x",
        },
    )
    with pytest.raises(XunityError) as e:
        install(root, tmp_path, bepinex_zip=evil, xunity_zip=xunity_zip(tmp_path / "x.zip"))
    assert e.value.code == "unsafe_archive"
    assert not (tmp_path / "evil.dll").exists()


def test_missing_package_blocks(tmp_path):
    root = mono_game(tmp_path / "g")
    with pytest.raises(XunityError) as e:
        install(root, tmp_path, xunity_zip=xunity_zip(tmp_path / "x.zip"))
    assert e.value.code == "missing_package"
