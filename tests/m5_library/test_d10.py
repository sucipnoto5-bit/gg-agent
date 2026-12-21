import os
import sys

from gg_agent.agent.tools import Workspace
from gg_agent.core import db
from gg_agent.m5_library.library import (
    junk_candidates,
    normalize_path,
    scan_library,
    storage_report,
)


def _game(ws, name, size=1000):
    d = ws.root / "games" / name
    (d / "save").mkdir(parents=True)
    (d / "game.exe").write_bytes(b"MZ" + b"\0" * size)
    (d / "save" / "s1.dat").write_bytes(b"s")
    return d


def test_scan_registers_only_real_games(tmp_path):
    ws = Workspace(tmp_path / "ws")
    _game(ws, "GameA")
    _game(ws, "日本語ゲーム", 5000)
    (ws.root / "games" / "empty-dir").mkdir()
    (ws.root / "games" / "residue").mkdir()
    (ws.root / "games" / "residue" / "readme.txt").write_text("x")
    with db.connect(ws.db_path) as conn:
        got = scan_library(conn, ws.root / "games")
        assert {g["name"] for g in got} == {"GameA", "日本語ゲーム"}
        assert all(g["save_path"] for g in got)
        scan_library(conn, ws.root / "games")  # 重扫不重复
        n = conn.execute("SELECT COUNT(*) FROM installed_games").fetchone()[0]
        assert n == 2


def test_storage_and_junk(tmp_path):
    ws = Workspace(tmp_path / "ws")
    d = _game(ws, "Big", 200000)
    _game(ws, "Small", 10)
    (d / "最新地址发布页.txt").write_text("ad")
    (d / "site.url").write_text("x")
    (d / "Thumbs.db").write_bytes(b"x")
    (ws.root / "downloads" / "pack.7z").write_bytes(b"0" * 9999)
    rep = storage_report(ws.root)
    assert rep["zones"]["downloads"] == 9999
    assert rep["games"][0]["name"] == "Big" and rep["total_bytes"] > 200000
    junk = {os.path.basename(j["path"]) for j in junk_candidates(ws.root)}
    assert {"最新地址发布页.txt", "site.url", "Thumbs.db"} <= junk
    assert "game.exe" not in junk  # 只列候选，游戏本体不在内


def test_normalize_path_platform(tmp_path):
    p = normalize_path(tmp_path / "a")
    assert p.is_absolute()
    if sys.platform == "win32":
        long = "C:\\" + "x" * 300
        assert str(normalize_path(long)).startswith("\\\\?\\")


def test_scan_recognizes_engine_save_dirs_and_keeps_known_path(tmp_path):
    # 吉里吉里默认 savedata、老游戏 savefile 等不能漏认（与体检共用名单）
    ws = Workspace(tmp_path / "ws")
    for name, save in [("Kirikiri", "savedata"), ("Old", "SaveFile"), ("Nested", "data/save_data")]:
        d = ws.root / "games" / name
        (d / save).mkdir(parents=True)
        (d / "game.exe").write_bytes(b"MZ" + b"\0" * 100)
    with db.connect(ws.db_path) as conn:
        got = {g["name"]: g["save_path"] for g in scan_library(conn, ws.root / "games")}
        assert got["Kirikiri"].endswith("savedata")
        assert got["Old"].endswith("SaveFile")
        assert got["Nested"].endswith("save_data")
        # 已知/手选存档位置不能被一次没扫到的重扫清掉
        conn.execute(
            "UPDATE installed_games SET save_path=? WHERE name='Kirikiri'",
            ("/manual/saves",),
        )
        conn.commit()
        # 存档目录改名模拟「这次没扫到」，不用真删（红线扫描禁 rmtree）
        (ws.root / "games" / "Kirikiri" / "savedata").rename(
            ws.root / "games" / "Kirikiri" / "moved-away"
        )
        scan_library(conn, ws.root / "games")
        row = conn.execute("SELECT save_path FROM installed_games WHERE name='Kirikiri'").fetchone()
        assert row[0] == "/manual/saves"
