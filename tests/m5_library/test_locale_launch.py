"""转区启动（#35 二期）：假工具脚本模拟 LEProc/LRProc/ntleas。

Linux 验的是探测、profile 解析、命令拼装、降级链与失败分类；
真游戏转区效果归 Windows 真机（#40），这里不假装验过。
"""

import os
import stat
import sys

import pytest

from gg_agent.core import db
from gg_agent.m5_library.locale_launch import (
    build_launch_plan,
    classify_failure,
    detect_locale_tools,
    execute_plan,
    get_launch_profile,
    parse_profiles,
    record_launch_outcome,
    save_launch_profile,
)
from gg_agent.m5_library.prelaunch import prelaunch_check
from tests.fixtures.pe_factory import make_pe

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="假工具是 POSIX 脚本")

LE_GUID_JA = "11111111-1111-1111-1111-111111111111"
LE_GUID_TW = "22222222-2222-2222-2222-222222222222"
LR_GUID_JA = "33333333-3333-3333-3333-333333333333"


def fake_tool(path, exit_code=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "log = os.environ.get('FAKE_TOOL_LOG')\n"
        "if log:\n"
        "    with open(log, 'a', encoding='utf-8') as f:\n"
        "        f.write(json.dumps(sys.argv) + '\\n')\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def make_le(root, *, parameter="", exit_code=0, companions=True):
    fake_tool(root / "LEProc.exe", exit_code)
    if companions:
        for name in ("LocaleEmulator.dll", "LoaderDll.dll", "LECommonLibrary.dll", "LEGUI.exe"):
            (root / name).write_bytes(b"x")
    (root / "LEConfig.xml").write_text(
        f"""<LEConfig><Profiles>
        <Profile Name="Run in Japanese" Guid="{LE_GUID_JA}">
          <Parameter>{parameter}</Parameter><Location>ja-JP</Location>
          <Timezone>Tokyo Standard Time</Timezone><RunAsAdmin>false</RunAsAdmin>
        </Profile>
        <Profile Name="Run in Taiwan" Guid="{LE_GUID_TW}">
          <Parameter></Parameter><Location>zh-TW</Location>
          <Timezone>Taipei Standard Time</Timezone><RunAsAdmin>false</RunAsAdmin>
        </Profile>
        </Profiles></LEConfig>""",
        encoding="utf-8",
    )
    return root


def make_lr(root, *, exit_code=0, with_profile=True):
    fake_tool(root / "LRProc.exe", exit_code)
    for name in ("LRHookx32.dll", "LRHookx64.dll", "LREditor.exe"):
        (root / name).write_bytes(b"x")
    if with_profile:
        (root / "LRConfig.xml").write_text(
            f"""<LRConfig><Profiles>
            <Profile Name="Run in Japanese" Guid="{LR_GUID_JA}">
              <Parameter></Parameter><Location>ja-JP</Location>
              <CodePage>932</CodePage><LCID>1041</LCID>
              <Timezone>Tokyo Standard Time</Timezone><RunAsAdmin>false</RunAsAdmin>
            </Profile></Profiles></LRConfig>""",
            encoding="utf-8",
        )
    return root


def make_ntleas(root, *, exit_code=0):
    fake_tool(root / "x86" / "ntleas.exe", exit_code)
    fake_tool(root / "x64" / "ntleas.exe", exit_code)
    (root / "ntleasWin.exe").write_bytes(b"x")
    return root


def detect(tmp_path, **kw):
    return detect_locale_tools(search_dirs=[tmp_path], environ={}, which=lambda _: None, **kw)


def plan(tmp_path, **kw):
    kw.setdefault("exe_path", str(tmp_path / "game" / "Game.exe"))
    kw.setdefault("bits", 32)
    kw.setdefault("tools", detect(tmp_path)["tools"])
    return build_launch_plan(**kw)


# -- 探测 --------------------------------------------------------------------
def test_detect_finds_tools_profiles_and_companions(tmp_path):
    make_le(tmp_path / "Locale Emulator")
    make_lr(tmp_path / "Locale Remulator")
    make_ntleas(tmp_path / "ntleas")
    tools = {t["id"]: t for t in detect(tmp_path)["tools"]}
    assert all(t["found"] for t in tools.values())
    assert tools["le"]["companions"]["missing_critical"] == []
    assert [p["location"] for p in tools["le"]["profiles"]] == ["ja-JP", "zh-TW"]
    assert tools["lr"]["profiles"][0]["guid"] == LR_GUID_JA
    assert set(tools["ntleas"]["paths_by_bits"]) == {"32", "64"}
    assert tools["le"]["runtime"]["requirement"] == ".NET Framework"
    if sys.platform == "win32":
        # Windows 上真读注册表，状态是实测的 ok/missing
        assert tools["lr"]["runtime"]["status"] in ("ok", "missing")
    else:
        assert tools["lr"]["runtime"]["verified"] is False  # Linux 查不了，不假绿


def test_detect_missing_tools_gives_official_guidance_not_silent_download(tmp_path):
    tools = {t["id"]: t for t in detect(tmp_path)["tools"]}
    assert not any(t["found"] for t in tools.values())
    assert "不随包分发" in tools["le"]["download_guidance"]
    assert "github.com/xupefei/Locale-Emulator" in tools["le"]["download_guidance"]
    assert "哈希" in tools["lr"]["download_guidance"]
    assert "没有可核实的官方下载源" in tools["ntleas"]["download_guidance"]


def test_detect_configured_path_and_invalid_configured(tmp_path):
    le = make_le(tmp_path / "custom")
    result = detect_locale_tools(
        configured={"le": str(le), "lr": str(tmp_path / "nope")},
        environ={},
        which=lambda _: None,
    )
    tools = {t["id"]: t for t in result["tools"]}
    assert tools["le"]["found"] and tools["le"]["source"] == "configured"
    assert tools["lr"]["configured_invalid"].endswith("nope")


def test_parse_profiles_rejects_doctype_and_bad_xml(tmp_path):
    evil = tmp_path / "LEConfig.xml"
    evil.write_text('<!DOCTYPE x [<!ENTITY a "b">]><LEConfig/>', encoding="utf-8")
    profiles, error = parse_profiles(evil)
    assert profiles == [] and "ENTITY" in error
    evil.write_text("<LEConfig><Profiles>", encoding="utf-8")
    profiles, error = parse_profiles(evil)
    assert profiles == [] and "XML" in error


# -- 命令拼装与降级链 ---------------------------------------------------------
def test_plan_32bit_le_runas_with_args(tmp_path):
    make_le(tmp_path / "Locale Emulator")
    p = plan(tmp_path, variant="raw", args=["-windowed"])
    assert p["mode"] == "locale" and p["region"] == "ja-JP"
    assert p["selected_tool"] == "le"
    assert p["command"][1:] == ["-runas", LE_GUID_JA, p["exe"], "-windowed"]
    # 降级链顺序 LE→LR→Ntleas，没装的环如实 skipped
    assert [a["tool"] for a in p["attempts"]] == ["le", "lr", "ntleas"]
    assert p["attempts"][1]["reason_code"] == "not_installed"


def test_plan_le_profile_parameter_overrides_cli_args_explicitly(tmp_path):
    make_le(tmp_path / "Locale Emulator", parameter="-datapath=savedata")
    p = plan(tmp_path, variant="raw", args=["-windowed"])
    attempt = p["attempts"][0]
    assert "-windowed" not in p["command"]  # 传了也会被 LE 吞，不如明说
    assert any("覆盖命令行参数" in w and "-windowed" in w for w in attempt["warnings"])


def test_plan_64bit_skips_le_to_lr(tmp_path):
    make_le(tmp_path / "Locale Emulator")
    make_lr(tmp_path / "Locale Remulator")
    p = plan(tmp_path, bits=64, variant="raw")
    assert p["attempts"][0]["tool"] == "lr" and p["selected_tool"] == "lr"
    assert p["command"][1] == LR_GUID_JA
    le = next(a for a in p["attempts"] if a["tool"] == "le")
    assert le["reason_code"] == "bits_64" and "不代表没装上" in le["message"]


def test_plan_lr_without_profile_falls_to_ntleas(tmp_path):
    make_lr(tmp_path / "Locale Remulator", with_profile=False)
    make_ntleas(tmp_path / "ntleas")
    p = plan(tmp_path, bits=64, variant="raw", args=["-windowed"])
    lr = next(a for a in p["attempts"] if a["tool"] == "lr")
    assert lr["reason_code"] == "profile_missing" and "不能编造" in lr["message"]
    assert p["selected_tool"] == "ntleas"
    assert p["command"][1:] == [p["exe"], "C932", "L1041", "FMS Gothic", "A-windowed"]
    assert "x64" in p["command"][0]


def test_plan_traditional_chinese_defaults_to_taiwan_region(tmp_path):
    make_le(tmp_path / "Locale Emulator")
    p = plan(tmp_path, variant="patched_cht", mode="locale")
    assert p["region"] == "zh-TW" and p["timezone"] == "Taipei Standard Time"
    assert p["command"][2] == LE_GUID_TW
    # auto 模式下补丁版先不转（C2），但区域仍按繁中记
    auto = plan(tmp_path, variant="patched_cht")
    assert auto["mode"] == "direct" and auto["region"] == "zh-TW"


def test_plan_patched_direct_and_raw_locale_defaults(tmp_path):
    make_le(tmp_path / "Locale Emulator")
    assert plan(tmp_path, variant="patched_chs")["selected_tool"] == "direct"
    assert plan(tmp_path, variant="raw")["selected_tool"] == "le"
    assert plan(tmp_path, variant="unknown")["mode"] == "direct"


def test_plan_all_tools_missing_gives_system_locale_hint_only(tmp_path):
    p = plan(tmp_path, variant="raw")
    assert p["selected_tool"] is None and p["command"] is None
    assert "绝不自动改" in p["system_locale_hint"]
    assert all(a["status"] == "skipped" for a in p["attempts"])
    assert p["garbled_hints"]  # C7 三型提示随计划给


def test_plan_mixed_chain_prefers_lr(tmp_path):
    make_le(tmp_path / "Locale Emulator")
    make_lr(tmp_path / "Locale Remulator")
    p = plan(tmp_path, bits=32, variant="raw", mixed_chain=True)
    assert p["attempts"][0]["tool"] == "lr" and p["selected_tool"] == "lr"
    assert any("混合" in w or "64 位子进程" in w for w in p["warnings"])


def test_plan_le_companion_missing_skips_with_antivirus_guidance(tmp_path):
    make_le(tmp_path / "Locale Emulator", companions=False)
    make_lr(tmp_path / "Locale Remulator")
    p = plan(tmp_path, variant="raw")
    le = p["attempts"][0]
    assert le["reason_code"] == "companion_missing"
    assert "白名单" in le["message"] and "不要全关杀软" in le["message"]
    assert p["selected_tool"] == "lr"


def test_plan_preferred_and_excluded_tools(tmp_path):
    make_le(tmp_path / "Locale Emulator")
    make_lr(tmp_path / "Locale Remulator")
    p = plan(tmp_path, variant="raw", preferred_tool="lr")
    assert p["attempts"][0]["tool"] == "lr"
    p2 = plan(tmp_path, variant="raw", exclude_tools=["le"])
    assert p2["attempts"][0]["reason_code"] == "excluded"
    assert p2["selected_tool"] == "lr"


# -- 失败分类 -----------------------------------------------------------------
@pytest.mark.parametrize(
    "text,kind",
    [
        ("Enum parse error in profile", "profile_parse_error"),
        ("0xc0000135 DLL not found", "runtime_missing"),
        ("Time Zone Not Found", "timezone_invalid"),
        ("LocaleEmulator.dll quarantined", "antivirus_blocked"),
        ("0xc000007b bad image", "bits_mismatch"),
        ("Access is denied", "permission_denied"),
        ("something else entirely", "unknown"),
    ],
)
def test_classify_failure(text, kind):
    result = classify_failure(text)
    assert result["kind"] == kind and result["message"] and result["suggestion"]


# -- 真执行降级（假工具）-------------------------------------------------------
@posix_only
def test_execute_falls_back_when_le_fails(tmp_path, monkeypatch):
    log = tmp_path / "calls.log"
    monkeypatch.setenv("FAKE_TOOL_LOG", str(log))
    make_le(tmp_path / "Locale Emulator", exit_code=3)
    make_lr(tmp_path / "Locale Remulator", exit_code=0)
    game = tmp_path / "game"
    game.mkdir()
    p = plan(tmp_path, variant="raw")
    result = execute_plan(p, cwd=str(game), wait_seconds=5)
    assert result["launched"] and result["tool"] == "lr"
    assert [t["tool"] for t in result["tried"]] == ["le", "lr"]
    assert result["tried"][0]["exit_code"] == 3
    calls = log.read_text(encoding="utf-8")
    assert "LEProc.exe" in calls and "LRProc.exe" in calls and "-runas" in calls


@posix_only
def test_execute_all_fail_reports_hint(tmp_path):
    make_le(tmp_path / "Locale Emulator", exit_code=1)
    game = tmp_path / "game"
    game.mkdir()
    result = execute_plan(plan(tmp_path, variant="raw"), cwd=str(game), wait_seconds=5)
    assert not result["launched"] and result["tried"][0]["status"] == "failed"


# -- 每游戏记忆 ---------------------------------------------------------------
def test_launch_profile_memory_roundtrip(tmp_path):
    with db.connect(tmp_path / "gg.db") as conn:
        saved = save_launch_profile(
            conn,
            "games/g",
            {
                "mode": "locale",
                "variant": "patched_cht",
                "region": "zh-TW",
                "tool": "lr",
                "args": ["-windowed"],
                "run_as_admin": True,
            },
        )
        assert saved["region"] == "zh-TW" and saved["args"] == ["-windowed"]
        assert saved["run_as_admin"] is True
        record_launch_outcome(conn, "games/g", "lr", "success")
        loaded = get_launch_profile(conn, "games/g")
        assert loaded["last_tool"] == "lr" and loaded["last_outcome"] == "success"
        # 部分更新不丢其它字段
        save_launch_profile(conn, "games/g", {"region": "ja-JP"})
        loaded = get_launch_profile(conn, "games/g")
        assert loaded["region"] == "ja-JP" and loaded["tool"] == "lr"
        with pytest.raises(ValueError):
            save_launch_profile(conn, "games/g", {"region": "xx-YY"})
        with pytest.raises(ValueError):
            save_launch_profile(conn, "games/g", {"evil": 1})


# -- 体检补全（C3/C6/C7）-------------------------------------------------------
def test_prelaunch_locale_checks_completed(tmp_path):
    root = tmp_path / "my game"
    make_pe(root / "Game.exe", bits=32)
    (root / "data.xp3").write_bytes(b"x" * 64)
    report = prelaunch_check(root, username="小明")
    checks = {c["id"]: c for c in report["checks"]}
    assert checks["path_spaces"]["severity"] == "warning"
    assert checks["username_non_ascii"]["severity"] == "warning"
    assert "存档" in checks["username_non_ascii"]["message"]
    assert checks["locale_runtime"]["verified"] is False
    assert ".NET Framework 4.8" in checks["locale_runtime"]["message"]
    assert "三型" in checks["locale_garbled_types"]["message"]
    assert "有进程无窗口" in checks["launch_failure_shapes"]["message"]
    assert "右键没有 LE 选项不代表没装上" in checks["locale_hint"]["message"]
    assert os.path.basename(str(root)) == "my game"
