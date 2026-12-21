"""启动前体检 + PE 静态解析：真目录样例，不 mock 文件系统。

PE 样例按规范造结构（tests/fixtures/pe_factory.py），游戏目录按
论坛里真实的故障形态摆：中文+方括号路径、改名的 Unity exe、缺
RGSS DLL、杀软掏走的汉化 DLL、只读目录。查不了的真机项断言它
如实说查不了（verified=False），不许假绿。
"""

import hashlib
import os
import sys
from types import SimpleNamespace

import pytest

from gg_agent.m5_library.pe_inspect import PeError, inspect_pe
from gg_agent.m5_library.prelaunch import prelaunch_check
from tests.fixtures.pe_factory import make_pe

CLEAN = r"D:\Games\clean-game"
posix_only = pytest.mark.skipif(
    sys.platform == "win32", reason="权限位/非法名是 POSIX 才能造的样例"
)


def by_id(report, cid):
    matches = [c for c in report["checks"] if c["id"] == cid]
    assert len(matches) == 1, [c["id"] for c in report["checks"]]
    return matches[0]


def put(path, data=b"x" * 64):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def unity_game(root, exe="CleanGame.exe", bits=64, **pe_kw):
    stem = exe[:-4]
    make_pe(root / exe, bits=bits, imports=("KERNEL32.dll", "UnityPlayer.dll"), **pe_kw)
    put(root / "UnityPlayer.dll")
    put(root / "GameAssembly.dll")
    put(root / f"{stem}_Data" / "globalgamemanagers")
    put(root / f"{stem}_Data" / "resources.assets")
    return root


# -- PE 解析 ----------------------------------------------------------------


def test_pe32_imports_delay_and_admin(tmp_path):
    p = make_pe(
        tmp_path / "game.exe",
        bits=32,
        imports=("KERNEL32.dll", "MSVCR120.dll", "patch.dll"),
        delay_imports=("WINMM.dll",),
        execution_level="requireAdministrator",
    )
    info = inspect_pe(p)
    assert (info.bits, info.arch) == (32, "x86")
    assert info.imports == ["KERNEL32.dll", "MSVCR120.dll", "patch.dll"]
    assert info.delay_imports == ["WINMM.dll"]
    assert info.execution_level == "requireAdministrator"
    assert not info.is_dotnet and not info.import_errors


def test_pe64_dotnet_and_dll(tmp_path):
    info = inspect_pe(make_pe(tmp_path / "a.exe", bits=64, dotnet=True))
    assert (info.bits, info.arch, info.is_dotnet) == (64, "x64", True)
    assert inspect_pe(make_pe(tmp_path / "b.dll", bits=64, dll=True)).is_dll


@pytest.mark.parametrize(
    "data,code",
    [
        (b"", "empty"),
        (b"this is a text file renamed to exe" * 4, "not_pe"),
        (b"MZ" + b"\x00" * 200, "not_pe"),
    ],
)
def test_pe_rejects_garbage(tmp_path, data, code):
    p = put(tmp_path / "bad.exe", data)
    with pytest.raises(PeError) as e:
        inspect_pe(p)
    assert e.value.code == code


def test_pe_truncated_optional_header(tmp_path):
    p = make_pe(tmp_path / "g.exe", bits=32)
    p.write_bytes(p.read_bytes()[:120])
    with pytest.raises(PeError) as e:
        inspect_pe(p)
    assert e.value.code in ("truncated", "not_pe")


# -- 体检：干净样例与硬伤 ----------------------------------------------------


def test_clean_unity_game_has_no_blockers(tmp_path):
    report = prelaunch_check(unity_game(tmp_path / "clean"), target_path=CLEAN)
    assert report["blockers"] == [] and report["engine"] == "unity"
    assert report["main_exe"] == "CleanGame.exe" and report["bits"] == 64
    for cid in (
        "path_non_ascii",
        "path_windows_illegal",
        "path_length",
        "location",
        "engine_files",
        "missing_dlls",
        "runtime_dlls",
        "locale_hint",
    ):
        assert by_id(report, cid)["severity"] == "ok", by_id(report, cid)
    # Unity 存档不在目录里：如实提示 AppData，不报成缺文件
    save = by_id(report, "save_dir")
    assert save["severity"] == "info" and "LocalLow" in save["message"]
    assert report["manual_checks"] and report["read_only"]


def test_renamed_unity_exe_is_a_blocker(tmp_path):
    root = unity_game(tmp_path / "g", exe="Original.exe")
    (root / "Original.exe").rename(root / "汉化版.exe")
    report = prelaunch_check(root, target_path=CLEAN)
    check = by_id(report, "engine_files")
    assert check["severity"] == "error" and "Original_Data" in check["message"]
    assert "engine_files" in report["blockers"]


def test_no_main_exe_only_uninstaller(tmp_path):
    root = tmp_path / "g"
    make_pe(root / "unins000.exe")
    make_pe(root / "Config.exe")
    put(root / "data.xp3")
    report = prelaunch_check(root, target_path=CLEAN)
    check = by_id(report, "main_exe")
    assert check["severity"] == "error" and "杀软" in check["suggestion"]
    assert set(check["evidence"]["auxiliary"]) == {"unins000.exe", "Config.exe"}


def test_auxiliary_exes_never_win_the_pick(tmp_path):
    root = tmp_path / "g"
    make_pe(root / "unins000.exe")
    make_pe(root / "Config.exe")
    make_pe(root / "setup.exe")
    make_pe(root / "Game.exe")
    put(root / "data.xp3")
    report = prelaunch_check(root, target_path=CLEAN)
    assert report["main_exe"] == "Game.exe"
    assert by_id(report, "main_exe")["evidence"]["picked_by"] == "auto"


def test_user_specified_exe_and_bad_exe(tmp_path):
    root = tmp_path / "g"
    make_pe(root / "Game.exe", bits=32)
    make_pe(root / "Game_chs.exe", bits=32)
    put(root / "data.xp3")
    picked = prelaunch_check(root, exe="Game_chs.exe", target_path=CLEAN)
    assert picked["main_exe"] == "Game_chs.exe"
    bad = prelaunch_check(root, exe="../evil.exe", target_path=CLEAN)
    assert by_id(bad, "main_exe")["severity"] == "error"


def test_broken_exe_reports_instead_of_crashing(tmp_path):
    root = tmp_path / "g"
    put(root / "Game.exe", b"MZ" + b"\x00" * 300)
    put(root / "data.xp3")
    report = prelaunch_check(root, target_path=CLEAN)
    assert by_id(report, "exe_bitness")["severity"] == "error"
    assert by_id(report, "runtime_dlls")["verified"] is False
    assert by_id(report, "missing_dlls")["verified"] is False


def test_missing_dir(tmp_path):
    report = prelaunch_check(tmp_path / "nope")
    assert report["overall"] == "error" and report["blockers"] == ["game_dir"]


# -- 路径形状 ----------------------------------------------------------------


def test_chinese_and_bracket_path_warns(tmp_path):
    root = unity_game(tmp_path / "[汉化组] 我的游戏")
    report = prelaunch_check(root)  # 查真实路径，不预演
    assert by_id(report, "path_non_ascii")["severity"] == "warning"
    special = by_id(report, "path_special_chars")
    assert special["severity"] == "warning" and "[" in special["evidence"]["risky"]


@pytest.mark.parametrize(
    "target",
    [r"D:\Games\CON\game", r"D:\Games\bad<name>", "D:\\Games\\trailing.\\game", r"D:\Games\a:b"],
)
def test_windows_illegal_targets_are_errors(tmp_path, target):
    report = prelaunch_check(unity_game(tmp_path / "g"), target_path=target)
    assert by_id(report, "path_windows_illegal")["severity"] == "error"


@posix_only
def test_inner_reserved_file_caught_on_linux(tmp_path):
    root = unity_game(tmp_path / "g")
    put(root / "CON.txt")
    report = prelaunch_check(root, target_path=CLEAN)
    check = by_id(report, "path_windows_illegal")
    assert check["severity"] == "error" and check["evidence"]["inner_files"] == ["CON.txt"]


def test_long_path_counts_deepest_file(tmp_path):
    root = unity_game(tmp_path / "g")
    put(root / ("deep" * 10) / ("nested" * 10) / "asset.bin")
    report = prelaunch_check(root, target_path="D:\\Games\\" + "v" * 140)
    check = by_id(report, "path_length")
    assert check["severity"] == "error"
    assert check["evidence"]["longest_file_length"] >= 260
    near = prelaunch_check(root, target_path="D:\\Games\\" + "v" * 120)
    assert by_id(near, "path_length")["severity"] == "warning"


@pytest.mark.parametrize(
    "target,severity,needle",
    [
        (r"C:\Windows\System32\game", "error", "系统目录"),
        (r"C:\Program Files\game", "warning", "Program Files"),
        (r"C:\Users\me\Downloads\game", "warning", "下载目录"),
        (r"C:\Users\me\OneDrive\game", "warning", "云同步"),
        (r"\\nas\share\game", "warning", "网络路径"),
        (r"D:\Games\game", "ok", "没毛病"),
    ],
)
def test_location_risks(tmp_path, target, severity, needle):
    report = prelaunch_check(unity_game(tmp_path / "g"), target_path=target)
    check = by_id(report, "location")
    assert check["severity"] == severity and needle in check["message"]


# -- 权限、DLL、运行库 ---------------------------------------------------------


@posix_only
def test_readonly_dir_and_files(tmp_path):
    root = unity_game(tmp_path / "g")
    ini = put(root / "settings.ini")
    ini.chmod(0o444)
    try:
        report = prelaunch_check(root, target_path=CLEAN)
        assert by_id(report, "readonly_files")["severity"] == "warning"
        root.chmod(0o555)
        try:
            report = prelaunch_check(root, target_path=CLEAN)
            assert by_id(report, "write_permission")["severity"] == "error"
        finally:
            root.chmod(0o755)
    finally:
        ini.chmod(0o644)


def test_windows_acl_is_not_faked(tmp_path):
    report = prelaunch_check(unity_game(tmp_path / "g"), target_path=CLEAN, platform="win32")
    check = by_id(report, "write_permission")
    assert check["severity"] == "info" and check["verified"] is False and "ACL" in check["message"]


def test_runtime_requirements_from_imports(tmp_path):
    root = tmp_path / "g"
    make_pe(
        root / "Game.exe",
        bits=32,
        imports=("KERNEL32.dll", "MSVCR120.dll", "MSVCP120.dll", "d3dx9_43.dll"),
    )
    put(root / "data.xp3")
    report = prelaunch_check(root, target_path=CLEAN)
    check = by_id(report, "runtime_dlls")
    assert check["severity"] == "info" and check["verified"] is False
    assert "Visual C++ 2013 x86" in check["message"] and "DirectX" in check["message"]
    assert "不假装查过" in check["message"]
    # 系统 DLL 和运行库都不该混进「被杀软掏走」那栏
    assert by_id(report, "missing_dlls")["severity"] == "ok"


def test_bundled_runtime_is_ok(tmp_path):
    root = tmp_path / "g"
    make_pe(root / "Game.exe", bits=32, imports=("KERNEL32.dll", "MSVCR100.dll"))
    put(root / "msvcr100.dll")
    put(root / "data.xp3")
    report = prelaunch_check(root, target_path=CLEAN)
    assert by_id(report, "runtime_dlls")["severity"] == "ok"


def test_missing_and_misplaced_dlls(tmp_path):
    root = tmp_path / "g"
    make_pe(root / "Game.exe", bits=32, imports=("KERNEL32.dll", "cn_patch.dll", "plugin.dll"))
    put(root / "lib" / "plugin.dll")  # 在子目录，Windows 默认找不到
    put(root / "data.xp3")
    report = prelaunch_check(root, target_path=CLEAN)
    check = by_id(report, "missing_dlls")
    assert check["severity"] == "warning"
    assert check["evidence"]["missing"] == ["cn_patch.dll"]
    assert check["evidence"]["elsewhere"] == {"plugin.dll": ["lib/plugin.dll"]}
    assert "杀软" in check["message"]


def test_admin_manifest_warns_about_luna(tmp_path):
    root = tmp_path / "g"
    make_pe(root / "Game.exe", bits=32, execution_level="requireAdministrator")
    put(root / "data.xp3")
    check = by_id(prelaunch_check(root, target_path=CLEAN), "admin_manifest")
    assert check["severity"] == "warning" and "Luna" in check["message"]


# -- 引擎专项、存档、磁盘、完整性 -------------------------------------------------


def test_rpgmaker_rgss_dll_from_game_ini(tmp_path):
    root = tmp_path / "g"
    make_pe(root / "Game.exe", bits=32)
    put(root / "Game.rgss3a")
    put(root / "Game.ini", b"[Game]\r\nLibrary=RGSS301.dll\r\nScripts=Data\\Scripts.rvdata2\r\n")
    report = prelaunch_check(root, target_path=CLEAN)
    check = by_id(report, "engine_files")
    assert report["engine"] == "rpgmaker" and check["severity"] == "warning"
    assert "RGSS301.dll" in check["message"] and "RTP" in check["message"]
    put(root / "RGSS301.dll")
    assert by_id(prelaunch_check(root, target_path=CLEAN), "engine_files")["severity"] == "ok"


def test_rpgmaker_mv_missing_nw(tmp_path):
    root = tmp_path / "g"
    make_pe(root / "Game.exe", bits=64)
    put(root / "www" / "js" / "rpg_core.js")
    check = by_id(prelaunch_check(root, target_path=CLEAN), "engine_files")
    assert check["severity"] == "warning" and "nw.dll" in check["message"]


@pytest.mark.parametrize("bits,needle", [(32, "Locale Emulator"), (64, "Locale Remulator")])
def test_locale_hint_follows_bitness(tmp_path, bits, needle):
    root = tmp_path / "g"
    make_pe(root / "Game.exe", bits=bits)
    put(root / "data.xp3")
    report = prelaunch_check(root, target_path=CLEAN)
    check = by_id(report, "locale_hint")
    assert needle in check["message"] and check["verified"] is False
    assert report["bits"] == bits


def test_saves_partial_and_zero_files(tmp_path):
    root = tmp_path / "g"
    make_pe(root / "Game.exe", bits=32)
    put(root / "data.xp3")
    put(root / "savedata" / "datasu.kdt")
    put(root / "patch.7z.part")
    put(root / "voice.xp3", b"")
    report = prelaunch_check(root, target_path=CLEAN)
    save = by_id(report, "save_dir")
    assert save["severity"] == "ok" and save["evidence"]["save_dirs"] == ["savedata"]
    bad = by_id(report, "incomplete_files")
    assert bad["severity"] == "warning"
    assert bad["evidence"]["partial"] == ["patch.7z.part"]
    assert bad["evidence"]["zero_byte"] == ["voice.xp3"]


@pytest.mark.parametrize(
    "free,severity",
    [(50 * 1024 * 1024, "error"), (500 * 1024 * 1024, "warning"), (50 * 1024**3, "ok")],
)
def test_disk_space_thresholds(tmp_path, free, severity):
    root = unity_game(tmp_path / "g")
    report = prelaunch_check(
        root, target_path=CLEAN, disk_usage=lambda p: SimpleNamespace(free=free)
    )
    assert by_id(report, "disk_space")["severity"] == severity


def test_check_never_touches_user_files(tmp_path):
    root = unity_game(tmp_path / "[汉化组] 游戏")
    put(root / "savedata" / "a.kdt")
    put(root / "junk.part")

    def snapshot():
        return {
            p.relative_to(root).as_posix(): (
                hashlib.sha256(p.read_bytes()).hexdigest(),
                p.stat().st_mtime_ns,
            )
            for p in sorted(root.rglob("*"))
            if p.is_file()
        }

    os.utime(root / "junk.part", (1_000_000, 1_000_000))
    before = snapshot()
    prelaunch_check(root)
    assert snapshot() == before
