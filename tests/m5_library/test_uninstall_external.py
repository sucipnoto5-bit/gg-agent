"""外部关联目录/隐藏目录/其他盘/手动路径与 AI 候选解析回归。"""

from __future__ import annotations

from pathlib import Path

import pytest

from gg_agent.core import safety
from gg_agent.core.safety import RecycleResult, SafetyError
from gg_agent.m5_library import save_backup
from gg_agent.m5_library import uninstall as uninstall_mod
from gg_agent.m5_library.uninstall import (
    UninstallGate,
    _dedupe_paths,
    build_uninstall_plan,
    parse_ai_uninstall_candidates,
    uninstall_scan,
    validate_manual_external_dir,
)


def _write(path: Path, name: str = "data.bin") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / name).write_bytes(b"x")
    return path


def _fake_profile(monkeypatch, tmp_path: Path) -> tuple[Path, Path, Path]:
    profile = tmp_path / "profile"
    for rel in (
        ("Documents",),
        ("Documents", "My Games"),
        ("AppData", "Roaming"),
        ("AppData", "Local"),
        ("AppData", "Local", "Temp"),
        ("Saved Games",),
        ("ProgramData",),
    ):
        (profile.joinpath(*rel)).mkdir(parents=True, exist_ok=True)
    fake_windows = tmp_path / "FakeWindows"
    fake_pf = tmp_path / "FakeProgramFiles"
    fake_pf86 = tmp_path / "FakeProgramFilesX86"
    for p in (fake_windows, fake_pf, fake_pf86):
        p.mkdir(parents=True, exist_ok=True)
    for key, value in (
        ("HOME", str(profile)),
        ("USERPROFILE", str(profile)),
        ("APPDATA", str(profile / "AppData" / "Roaming")),
        ("LOCALAPPDATA", str(profile / "AppData" / "Local")),
        ("PROGRAMDATA", str(profile / "ProgramData")),
        ("WINDIR", str(fake_windows)),
        ("PROGRAMFILES", str(fake_pf)),
        ("PROGRAMFILES(X86)", str(fake_pf86)),
    ):
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("ONEDRIVE", raising=False)
    monkeypatch.delenv("OneDrive", raising=False)
    return profile, fake_windows, fake_pf


def test_validate_manual_external_dir_accepts_and_rejects(monkeypatch, tmp_path):
    profile, fake_windows, fake_pf = _fake_profile(monkeypatch, tmp_path)
    ws = tmp_path / "ws"
    game = _write(ws / "games" / "DemoGame", "game.exe")
    (game / "save").mkdir()
    ext = _write(tmp_path / "Shared" / "DemoData")
    assert validate_manual_external_dir(ext, game, ws) == ext.resolve()

    bad = [
        "relative/path",
        str(tmp_path / "missing-dir"),
        str(tmp_path / "a-file.txt"),
        str(game),
        str(game / "save"),
        str(ws),
        str(tmp_path),  # 工作区祖先
        str(profile),
        str(profile / "Documents"),
        str(profile / "Documents" / "My Games"),
        str(profile / "AppData" / "Local" / "Temp"),
        str(profile / "Saved Games"),
        str(profile / "ProgramData"),
        str(fake_windows),
        str(fake_windows / "GameData"),
        str(fake_pf),
        str(fake_pf / "GameData"),
        str(Path(tmp_path.anchor)),
    ]
    (tmp_path / "a-file.txt").write_text("x", encoding="utf-8")
    for value in bad:
        with pytest.raises(ValueError, match=""):
            validate_manual_external_dir(value, game, ws)
    with pytest.raises(ValueError, match=".."):
        validate_manual_external_dir(
            str(tmp_path / "Shared" / ".." / "Shared" / "DemoData"), game, ws
        )

    try:
        real_link = tmp_path / "Shared" / "DemoLink"
        real_link.symlink_to(ext, target_is_directory=True)
        ancestor_link = tmp_path / "Alias"
        ancestor_link.symlink_to(tmp_path / "Shared", target_is_directory=True)
    except OSError:
        return  # Windows 无权限时跳过链接断言
    with pytest.raises(ValueError, match="链接"):
        validate_manual_external_dir(real_link, game, ws)
    with pytest.raises(ValueError, match="链接"):
        validate_manual_external_dir(ancestor_link / "DemoData", game, ws)


def test_external_restore_rejects_public_system_and_workspace_paths(monkeypatch, tmp_path):
    profile, fake_windows, fake_pf = _fake_profile(monkeypatch, tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()
    ext = _write(tmp_path / "Shared" / "RestoreData")
    assert safety.validate_external_restore_target(ext, ws) == ext.resolve()
    for bad in (
        profile,
        profile / "Documents",
        profile / "AppData" / "Local",
        fake_windows / "GameData",
        fake_pf / "GameData",
        tmp_path,
        ws,
    ):
        with pytest.raises(SafetyError):
            safety.validate_external_restore_target(bad, ws)


def test_discover_game_data_dirs_covers_hidden_two_level_and_other_drive(tmp_path):
    profile = tmp_path / "profile"
    roots = {
        "documents": [profile / "Documents"],
        "appdata_roaming": profile / "AppData" / "Roaming",
        "appdata_local": profile / "AppData" / "Local",
        "locallow": profile / "AppData" / "LocalLow",
        "saved_games": [profile / "Saved Games"],
        "program_data": [profile / "ProgramData"],
        "profile": [profile],
    }
    game = _write(tmp_path / "ws" / "games" / "DemoGame", "game.exe")
    expected = {
        _write(profile / "AppData" / "Roaming" / "Vendor" / "DemoGame"): "appdata_roaming",
        _write(profile / "AppData" / "Local" / "DemoGame"): "appdata_local",
        _write(profile / "AppData" / "LocalLow" / "Vendor" / "DemoGame"): "locallow",
        _write(profile / "Documents" / "DemoGame"): "documents",
        _write(profile / "Documents" / "My Games" / "DemoGame"): "documents",
        _write(profile / "Saved Games" / "DemoGame"): "saved_games",
        _write(profile / "ProgramData" / "Vendor" / "DemoGame"): "program_data",
        _write(profile / ".DemoGame"): "profile",
    }
    drive = tmp_path / "D"
    expected[_write(drive / "Games" / "DemoGame")] = "drive_data"
    expected[_write(drive / "DemoGame")] = "drive_root"
    _write(profile / "Documents" / "OtherGame")
    (profile / "Documents" / "EmptyGame").mkdir(parents=True)
    found = save_backup.discover_game_data_dirs(game, "DemoGame", roots=roots, drive_roots=[drive])
    got = {loc.path: loc.kind for loc in found}
    for path, kind in expected.items():
        assert path.resolve() in got, path
        assert got[path.resolve()] == kind
    assert all("OtherGame" not in str(p) for p in got)
    assert all("EmptyGame" not in str(p) for p in got)


def test_discover_game_data_dirs_supports_unicode_name(tmp_path):
    game = _write(tmp_path / "ws" / "games" / "夏日ゲーム", "game.exe")
    target = _write(tmp_path / "Documents" / "夏日ゲーム")
    roots = {"documents": [tmp_path / "Documents"]}
    found = save_backup.discover_game_data_dirs(game, "夏日ゲーム", roots=roots, drive_roots=[])
    assert target.resolve() in {loc.path for loc in found}


def test_uninstall_scan_merges_manual_and_ignores_workspace(monkeypatch, tmp_path):
    profile, _fake_windows, _fake_pf = _fake_profile(monkeypatch, tmp_path)
    ws = tmp_path / "ws"
    game = _write(ws / "games" / "Zx9UniqueGame", "game.exe")
    inside = _write(game / "save", "slot.dat")
    ext = _write(tmp_path / "External" / "Zx9UniqueGame")
    ws_backup = _write(ws / "backups" / "Zx9UniqueGame")
    result = uninstall_scan(
        game,
        "Zx9UniqueGame",
        registered=[(str(ws_backup), "manual", "manual")],
        manual_dirs=[str(ext), str(profile), str(inside)],
        workspace_root=ws,
    )
    paths = [c["path"] for c in result["candidates"]]
    assert str(ext.resolve()) in paths
    assert str(ws_backup.resolve()) not in paths
    assert str(inside.resolve()) not in paths
    assert any(r["path"] == str(profile) for r in result["rejected"])


def test_dedupe_keeps_deepest_path(tmp_path):
    parent = tmp_path / "Vendor" / "Game"
    child = parent / "save"
    child.mkdir(parents=True)
    deduped = _dedupe_paths(
        [
            {"path": str(parent), "kind": "manual"},
            {"path": str(child), "kind": "manual"},
        ]
    )
    assert [Path(x["path"]) for x in deduped] == [child.resolve()]


def test_parse_ai_uninstall_candidates_accepts_fenced_json_and_rejects_garbage():
    text = (
        '分析完成\n```json\n{"candidates":[{"path":"/x/Game","reason":"存档"}],'
        '"notes":"检查了 AppData"}\n```'
    )
    items, notes = parse_ai_uninstall_candidates(text)
    assert items == [{"path": "/x/Game", "reason": "存档"}]
    assert notes == "检查了 AppData"
    items2, _ = parse_ai_uninstall_candidates('{"paths":["/a","/a","/b"]}')
    assert [i["path"] for i in items2] == ["/a", "/b"]
    fallback, notes3 = parse_ai_uninstall_candidates(
        r'建议清理 "C:\Games\DemoGame" 和 /opt/GameData。'
    )
    assert {i["path"] for i in fallback} == {r"C:\Games\DemoGame", "/opt/GameData"}
    assert notes3 == ""
    with pytest.raises(ValueError):
        parse_ai_uninstall_candidates("没有路径清单")


def test_external_dirs_are_planned_moved_and_restorable(tmp_path):
    ws = tmp_path / "ws"
    game = _write(ws / "games" / "DemoGame", "game.exe")
    (game / "save").mkdir()
    (game / "save" / "slot.dat").write_bytes(b"slot")
    ext = _write(tmp_path / "Shared" / "DemoGameData", "save.dat")
    plan = build_uninstall_plan(
        game,
        save_dirs=[str(game / "save")],
        external_dirs=[{"path": str(ext), "kind": "manual", "reason": "手动补充"}],
        include_saves=True,
        workspace_root=ws,
    )
    assert plan.external_dir_items and plan.external_dir_items[0]["path"] == str(ext.resolve())
    plan_without_ext = build_uninstall_plan(
        game, save_dirs=[str(game / "save")], include_saves=True, workspace_root=ws
    )
    assert plan_without_ext.plan_id != plan.plan_id
    gate = UninstallGate()
    result = gate.execute(plan, gate.issue_confirmation(plan), ws / ".quarantine")
    assert not game.exists() and not ext.exists()
    assert result["external_moved"][0]["path"] == str(ext.resolve())
    assert any(Path(p).is_relative_to(game.resolve()) for p in result["included_saves"])

    scan = safety.scan_quarantine([(ws / ".quarantine", ".quarantine")])
    ext_entries = [e for e in scan.entries if e.scope == "external"]
    assert len(ext_entries) == 1
    entry = ext_entries[0]
    assert entry.original == ext.resolve()
    with pytest.raises(SafetyError):
        safety.validate_restore_target(
            entry.original, ws, ("downloads", "extracted", "games", "backups")
        )
    target = safety.validate_restore_target(
        entry.original,
        ws,
        ("downloads", "extracted", "games", "backups"),
        scope="external",
    )
    safety.restore(RecycleResult(target, entry.location, "quarantine"))
    assert (ext / "save.dat").read_bytes() == b"x"


def test_build_plan_rejects_external_inside_workspace(tmp_path):
    ws = tmp_path / "ws"
    game = _write(ws / "games" / "DemoGame", "game.exe")
    backup_dir = _write(ws / "backups" / "DemoGame")
    with pytest.raises(ValueError, match="外部关联目录"):
        build_uninstall_plan(game, external_dirs=[str(backup_dir)], workspace_root=ws)


def test_uninstall_gate_rolls_back_when_external_move_fails(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    game = _write(ws / "games" / "RollbackGame", "game.exe")
    ext = _write(tmp_path / "External" / "RollbackData", "save.dat")
    plan = build_uninstall_plan(
        game,
        external_dirs=[str(ext)],
        include_saves=True,
        workspace_root=ws,
    )
    real_recycle = uninstall_mod.recycle
    calls = {"n": 0}

    def flaky_recycle(path, quarantine, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("模拟外部目录移动失败")
        return real_recycle(path, quarantine, **kwargs)

    monkeypatch.setattr(uninstall_mod, "recycle", flaky_recycle)
    gate = UninstallGate()
    with pytest.raises(OSError):
        gate.execute(plan, gate.issue_confirmation(plan), ws / ".quarantine")
    assert (game / "game.exe").exists()
    assert (ext / "save.dat").exists()
