"""卸载外部关联目录 HTTP 链路：扫描 → 计划 → 隔离区 → 外部恢复，以及 AI 分析入口。"""

from __future__ import annotations

import contextlib
import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from gg_agent.core import safety
from gg_agent.server import make_server

TOK = "t" * 24
MOCK = Path(__file__).parent / "agent" / "mock_acp_agent.py"


class Client:
    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"

    def call(self, method, path, body=None):
        headers = {"Content-Type": "application/json", "X-GG-Token": TOK}
        data = json.dumps(body).encode() if body is not None else None
        if method == "POST" and data is None:
            data = b"{}"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def get(self, path):
        return self.call("GET", path)

    def post(self, path, body=None):
        return self.call("POST", path, body if body is not None else {})


def _write(path: Path, name: str = "data.bin", data: bytes = b"x") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / name).write_bytes(data)
    return path


def _seed_game(ws: Path, name: str = "DemoGame") -> Path:
    game = ws / "games" / name
    (game / "save").mkdir(parents=True, exist_ok=True)
    (game / "game.exe").write_bytes(b"MZ" + b"\0" * 100)
    (game / "save" / "slot.dat").write_bytes(b"slot")
    return game


@pytest.fixture()
def env(tmp_path, monkeypatch):
    profile = tmp_path / "profile"
    for rel in (
        ("AppData", "Roaming"),
        ("AppData", "Local"),
        ("Documents",),
        ("Saved Games",),
        ("ProgramData",),
    ):
        (profile.joinpath(*rel)).mkdir(parents=True, exist_ok=True)
    for key, value in (
        ("HOME", str(profile)),
        ("USERPROFILE", str(profile)),
        ("APPDATA", str(profile / "AppData" / "Roaming")),
        ("LOCALAPPDATA", str(profile / "AppData" / "Local")),
        ("PROGRAMDATA", str(profile / "ProgramData")),
    ):
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("ONEDRIVE", raising=False)
    monkeypatch.delenv("OneDrive", raising=False)
    return tmp_path / "ws", tmp_path, profile


@contextlib.contextmanager
def running_server(tmp_path: Path, agent_env: dict | None = None):
    srv, _ = make_server(
        token=TOK,
        workspace=tmp_path / "ws",
        pan_cmd=[],
        agent_env=agent_env,
    )
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield Client(srv.server_address[1])
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture()
def api(env):
    ws, tmp_path, profile = env
    with running_server(tmp_path) as client:
        yield client, ws, tmp_path, profile


def test_uninstall_scan_plan_execute_and_external_restore(api):
    c, ws, tmp_path, profile = api
    game = _seed_game(ws)
    ext_roaming = _write(profile / "AppData" / "Roaming" / "Vendor" / "DemoGame", "save.dat")
    ext_hidden = _write(profile / "AppData" / "Local" / ".DemoGame", "hidden.dat")
    ext_saved = _write(profile / "Saved Games" / "DemoGame", "slot.dat")
    ext_program = _write(profile / "ProgramData" / "Vendor" / "DemoGame", "cfg.ini")
    backup_decoy = _write(ws / "backups" / "DemoGame", "keep.dat")
    code, scanned = c.post("/api/library/scan")
    assert code == 200, scanned
    # 工作区里的 backups 既使被登记成存档位置，也不能被当成外部关联目录
    code, located = c.post(
        "/api/library/games/DemoGame/saves/locations", {"path": "backups/DemoGame"}
    )
    assert code == 200, located

    code, scan = c.post("/api/uninstall/scan", {"game": "games/DemoGame"})
    assert code == 200, scan
    by_path = {item["path"]: item for item in scan["candidates"]}
    for ext in (ext_roaming, ext_hidden, ext_saved, ext_program):
        assert str(ext.resolve()) in by_path, ext
        assert by_path[str(ext.resolve())]["absolute_path"] == str(ext.resolve())
    assert by_path[str(ext_hidden.resolve())]["hidden"] is True
    assert str(backup_decoy.resolve()) not in by_path
    assert all(item["absolute_path"] == item["path"] for item in scan["selected"])

    manual = _write(tmp_path / "ManualData" / "DemoGame", "manual.dat")
    code, scan2 = c.post(
        "/api/uninstall/scan",
        {
            "game": "games/DemoGame",
            "manual_paths": [str(manual), str(profile), "relative/path"],
        },
    )
    assert code == 200, scan2
    by_path2 = {item["path"]: item for item in scan2["candidates"]}
    assert by_path2[str(manual.resolve())]["kind"] == "manual"
    rejected_paths = {r["path"] for r in scan2["rejected"]}
    assert str(profile) in rejected_paths and "relative/path" in rejected_paths

    selected = [
        str(ext_roaming.resolve()),
        str(ext_hidden.resolve()),
        str(ext_program.resolve()),
        str(manual.resolve()),
    ]
    code, plan = c.post(
        "/api/uninstall/plan",
        {
            "game": "games/DemoGame",
            "external_paths": selected,
            "manual_paths": [{"path": str(manual), "kind": "manual", "reason": "手动补充"}],
            "include_saves": True,
        },
    )
    assert code == 200, plan
    assert plan["include_saves"] is True
    assert plan["blocked_by_saves"] == ["games/DemoGame/save"]
    assert str(ext_saved.resolve()) not in {i["path"] for i in plan["external_items"]}
    assert {i["path"] for i in plan["external_items"]} == set(selected)
    assert plan["detail"].startswith("游戏目录及")

    code, err = c.post(
        "/api/uninstall/plan",
        {"game": "games/DemoGame", "external_paths": [str(tmp_path / "unknown-dir")]},
    )
    assert code == 422 and err["error"]["code"] == "uninstall_unknown_external"
    code, err = c.post(
        "/api/uninstall/plan",
        {"game": "games/DemoGame", "manual_paths": ["relative/path"]},
    )
    assert code == 422 and err["error"]["code"] == "invalid_external_paths"

    code, receipt = c.post(
        "/api/uninstall/confirm", {"plan_id": plan["plan_id"], "confirmed": True}
    )
    assert code == 200, receipt
    token = receipt["confirmation_token"]
    assert (
        c.post(
            "/api/uninstall/execute",
            {"plan_id": plan["plan_id"], "confirmation_token": "forged"},
        )[0]
        == 403
    )
    code, done = c.post(
        "/api/uninstall/execute",
        {"plan_id": plan["plan_id"], "confirmation_token": token},
    )
    assert code == 200, done
    assert done["restorable"] is True
    assert not game.exists()
    for ext in (ext_roaming, ext_hidden, ext_program, manual):
        assert not ext.exists(), ext
    assert ext_saved.exists()  # 未勾选的外部存档保留
    assert backup_decoy.exists()
    moved_paths = {item["path"] for item in done["external_moved"]}
    assert moved_paths == set(selected)

    code, listing = c.get("/api/quarantine")
    assert code == 200, listing
    ext_entries = [
        entry
        for entry in listing["entries"]
        if entry.get("scope") == "external" and entry.get("original") == str(ext_roaming.resolve())
    ]
    assert len(ext_entries) == 1
    entry = ext_entries[0]
    assert entry["restorable"] is True and entry["conflict"] is False
    assert entry.get("restore_blocked_reason") is None

    code, restore_plan = c.post("/api/quarantine/restore/plan", {"path": entry["path"]})
    assert code == 200, restore_plan
    code, confirm = c.post(
        "/api/quarantine/restore/confirm",
        {"plan_id": restore_plan["plan_id"], "confirmed": True},
    )
    assert code == 200, confirm
    code, restored = c.post(
        "/api/quarantine/restore",
        {
            "plan_id": restore_plan["plan_id"],
            "confirmation_token": confirm["confirmation_token"],
        },
    )
    assert code == 200, restored
    assert restored["restored"] == str(ext_roaming.resolve())
    assert (ext_roaming / "save.dat").read_bytes() == b"x"


def test_quarantine_blocks_outside_entry_without_external_scope(api):
    c, ws, tmp_path, _profile = api
    outside = _write(tmp_path / "PlainOutside" / "Foo", "a.txt")
    safety.recycle(outside, ws / ".quarantine")
    code, listing = c.get("/api/quarantine")
    assert code == 200, listing
    entry = next(e for e in listing["entries"] if e.get("original") == str(outside.resolve()))
    assert entry.get("scope") is None
    assert entry["restorable"] is False and entry["restore_blocked_reason"]
    code, err = c.post("/api/quarantine/restore/plan", {"path": entry["path"]})
    assert code == 422 and err["error"]["code"] == "safety_error"


def _mock_env(path: Path | None = None) -> dict:
    env = {"GG_AGENT_ACP_CMD": f"{sys.executable} {MOCK}"}
    if path is not None:
        env["GG_AGENT_MOCK_AI_PATH"] = str(path)
    return env


def test_uninstall_ai_plan_adds_validated_candidates_and_can_uninstall(env):
    ws, tmp_path, _profile = env
    game = _seed_game(ws)
    ai_ext = _write(tmp_path / "AIExternal" / "DemoGame", "ai.dat")
    with running_server(tmp_path, agent_env=_mock_env(ai_ext)) as c:
        code, scanned = c.post("/api/library/scan")
        assert code == 200, scanned
        code, ai = c.post("/api/uninstall/ai-plan", {"game": "games/DemoGame"})
        assert code == 200, ai
        assert ai["kernel"] == "custom"
        assert ai["notes"] == "mock analysis"
        assert len(ai["ai_candidates"]) == 1
        cand = ai["ai_candidates"][0]
        assert cand["path"] == str(ai_ext.resolve())
        assert cand["kind"] == "ai"
        assert cand["reason"].startswith("AI 建议：")
        assert str(ai_ext.resolve()) in {x["path"] for x in ai["candidates"]}

        code, plan = c.post(
            "/api/uninstall/plan",
            {
                "game": "games/DemoGame",
                "external_paths": [cand["path"]],
                "manual_paths": [{"path": cand["path"], "kind": "ai", "reason": cand["reason"]}],
                "include_saves": True,
            },
        )
        assert code == 200, plan
        code, receipt = c.post(
            "/api/uninstall/confirm", {"plan_id": plan["plan_id"], "confirmed": True}
        )
        assert code == 200, receipt
        code, done = c.post(
            "/api/uninstall/execute",
            {"plan_id": plan["plan_id"], "confirmation_token": receipt["confirmation_token"]},
        )
        assert code == 200, done
        assert not game.exists() and not ai_ext.exists()
        assert done["external_moved"][0]["path"] == str(ai_ext.resolve())


def test_uninstall_ai_plan_rejects_unvalidated_ai_paths(env):
    ws, tmp_path, profile = env
    _seed_game(ws)
    with running_server(tmp_path, agent_env=_mock_env(profile)) as c:
        code, ai = c.post("/api/uninstall/ai-plan", {"game": "games/DemoGame"})
        assert code == 200, ai
        assert ai["ai_candidates"] == []
        assert any(r["path"] == str(profile) for r in ai["rejected"])
        assert "没有发现新的可用关联目录" in ai["detail"]


def test_uninstall_ai_plan_without_kernel_returns_503(env):
    ws, tmp_path, _profile = env
    _seed_game(ws)
    missing = tmp_path / "missing-kernel"
    with running_server(tmp_path, agent_env={"GG_AGENT_ACP_CMD": str(missing)}) as c:
        code, err = c.post("/api/uninstall/ai-plan", {"game": "games/DemoGame"})
        assert code == 503, err
        assert err["error"]["code"] == "agent_kernel_unavailable"
