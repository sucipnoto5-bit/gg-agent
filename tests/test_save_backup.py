"""issue #35 存档段：多位置探测/备份打包/三段式恢复，真 HTTP + 真文件。

场景按调研形态造：Ren'Py 双写（game/saves + AppData RenPy 份）、
VirtualStore 影子、OneDrive 重定向的 Documents 候选；恢复验改坏后
回滚、哈希不符拒绝、路径穿越拒绝、导入包未登记目标拒绝。
"""

import json
import shutil
import sqlite3
import threading
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest

from gg_agent.core import db
from gg_agent.core.migrations import apply_all
from gg_agent.m5_library import save_backup
from gg_agent.m5_library.save_backup import SaveLocation
from gg_agent.server import make_server

TOK = "t" * 24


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
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def get(self, path):
        return self.call("GET", path)

    def post(self, path, body=None):
        return self.call("POST", path, body if body is not None else {})


@pytest.fixture()
def api(tmp_path):
    srv, _ = make_server(token=TOK, workspace=tmp_path / "ws", pan_cmd=[])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield Client(srv.server_address[1]), tmp_path / "ws", tmp_path
    srv.shutdown()


def seed_game(ws: Path, name="RenGame") -> Path:
    game = ws / "games" / name
    (game / "game" / "saves").mkdir(parents=True)
    (game / "savedata").mkdir(parents=True)
    (game / "game.exe").write_bytes(b"MZ" + b"\0" * 100)
    (game / "game" / "saves" / "slot1.save").write_bytes(b"renpy-slot-1")
    (game / "savedata" / "global.dat").write_bytes(b"global-data")
    return game


def test_discover_renpy_dual_write_virtualstore_and_onedrive(tmp_path):
    # Ren'Py 双写：游戏内 game/saves + %APPDATA%\RenPy\<save_dir>
    game = tmp_path / "Program Files" / "RenGame"
    (game / "game" / "saves").mkdir(parents=True)
    (game / "game" / "saves" / "a.save").write_bytes(b"in-game")
    roaming = tmp_path / "AppData" / "Roaming"
    (roaming / "RenPy" / "RenGame").mkdir(parents=True)
    (roaming / "RenPy" / "RenGame" / "a.save").write_bytes(b"appdata-newer")
    (roaming / "RenPy" / "OtherGame").mkdir(parents=True)
    (roaming / "RenPy" / "OtherGame" / "x.save").write_bytes(b"not-ours")
    # VirtualStore 影子：Program Files 写不进去时转存的镜像份
    local = tmp_path / "AppData" / "Local"
    mirror_saves = local / "VirtualStore" / "Program Files" / "RenGame" / "game" / "saves"
    mirror_saves.mkdir(parents=True)
    (mirror_saves / "a.save").write_bytes(b"virtualstore-shadow")
    # OneDrive 重定向：Documents 实际在 OneDrive 下，USERPROFILE 下没有
    onedrive_docs = tmp_path / "OneDrive" / "Documents" / "RenGame"
    onedrive_docs.mkdir(parents=True)
    (onedrive_docs / "doc.save").write_bytes(b"documents-save")

    roots = {
        "documents": [tmp_path / "Documents", tmp_path / "OneDrive" / "Documents"],
        "appdata_roaming": roaming,
        "appdata_local": local,
        "locallow": tmp_path / "AppData" / "LocalLow",
    }
    found = save_backup.discover_save_locations(game, "RenGame", roots=roots)
    kinds = {(loc.kind, loc.path.name) for loc in found}
    assert ("in_game", "saves") in kinds
    assert ("renpy_appdata", "RenGame") in kinds
    assert ("virtualstore", "saves") in kinds
    assert ("documents", "RenGame") in kinds
    assert all("OtherGame" not in str(loc.path) for loc in found)
    # 双写两份都在，不擅自选一
    assert len(found) == 4


def test_scan_registers_all_save_dirs_and_migration_backfills(tmp_path):
    ws = tmp_path / "ws"
    seed_game(ws)
    with db.connect(ws / "gg_agent.db") as conn:
        from gg_agent.m5_library.library import scan_library

        got = scan_library(conn, ws / "games")
        assert len(got[0]["save_paths"]) == 2  # game/saves + savedata 全收
        rows = conn.execute("SELECT path,kind,source FROM save_locations").fetchall()
        assert len(rows) == 2 and all(r["source"] == "scan" for r in rows)
        # 旧库只有 save_path 单值时，迁移 007 回填一行
        conn.execute("DELETE FROM save_locations")
        conn.commit()
        apply_all(conn)
        rows = conn.execute("SELECT path FROM save_locations").fetchall()
        assert len(rows) == 1 and rows[0]["path"].endswith("savedata")


def test_multi_location_backup_corrupt_and_restore(api):
    c, ws, tmp = api
    game = seed_game(ws)
    external = tmp / "external" / "RenPy" / "RenGame"
    external.mkdir(parents=True)
    (external / "slot1.save").write_bytes(b"renpy-appdata-copy")
    (external / "persistent").write_bytes(b"persistent-data")

    code, scanned = c.post("/api/library/scan")
    assert code == 200 and len(scanned["games"][0]["save_paths"]) == 2
    code, saves = c.post("/api/library/games/RenGame/saves/locations", {"path": str(external)})
    assert code == 200, saves
    assert len(saves["locations"]) == 3  # 双写外部份 + 目录内两处

    code, backup = c.post("/api/library/games/RenGame/saves/backup", {"label": "通关前"})
    assert code == 201, backup
    assert backup["total_files"] == 4 and len(backup["locations"]) == 3
    archive = ws / backup["backup"]
    assert archive.is_file()
    with zipfile.ZipFile(archive) as zf:
        manifest = json.loads(zf.read("manifest.json"))
    assert manifest["format"] == "gg-agent-save-backup/1"
    assert all(len(f["sha256"]) == 64 for loc in manifest["locations"] for f in loc["files"])

    # 改坏三处 + 塞一个备份里没有的文件
    (game / "game" / "saves" / "slot1.save").write_bytes(b"CORRUPTED!")
    (game / "savedata" / "global.dat").write_bytes(b"broken")
    (external / "slot1.save").write_bytes(b"also-broken")
    (external / "junk.tmp").write_bytes(b"junk")

    code, plan = c.post(
        "/api/library/games/RenGame/saves/restore/plan", {"backup": backup["backup"]}
    )
    assert code == 200, plan
    assert len(plan["items"]) == 3
    # 没确认就执行：拒
    code, err = c.post(
        "/api/library/games/RenGame/saves/restore",
        {"plan_id": plan["plan_id"], "confirmation_token": "nope"},
    )
    assert code == 403 and err["error"]["code"] == "confirmation_invalid"
    code, conf = c.post(
        "/api/library/games/RenGame/saves/restore/confirm",
        {"plan_id": plan["plan_id"], "confirmed": True},
    )
    assert code == 200, conf
    code, done = c.post(
        "/api/library/games/RenGame/saves/restore",
        {"plan_id": plan["plan_id"], "confirmation_token": conf["confirmation_token"]},
    )
    assert code == 200, done
    assert (game / "game" / "saves" / "slot1.save").read_bytes() == b"renpy-slot-1"
    assert (game / "savedata" / "global.dat").read_bytes() == b"global-data"
    assert (external / "slot1.save").read_bytes() == b"renpy-appdata-copy"
    assert not (external / "junk.tmp").exists()  # 精确恢复，旧目录进隔离区
    assert done["pre_restore_snapshot"] and (ws / done["pre_restore_snapshot"]).is_file()
    assert done["quarantined_previous"]
    # token/计划重放拒绝
    code, err = c.post(
        "/api/library/games/RenGame/saves/restore",
        {"plan_id": plan["plan_id"], "confirmation_token": conf["confirmation_token"]},
    )
    assert code == 409 and err["error"]["code"] == "plan_already_executed"
    # 备份列表能看到原备份 + pre-restore 快照
    code, listing = c.get("/api/library/games/RenGame/saves/backups")
    assert code == 200 and len(listing["backups"]) == 2
    assert all(b["valid"] for b in listing["backups"])


def test_hash_mismatch_rejected_before_touching_targets(api):
    c, ws, _tmp = api
    game = seed_game(ws)
    c.post("/api/library/scan")
    code, backup = c.post("/api/library/games/RenGame/saves/backup")
    assert code == 201, backup
    archive = ws / backup["backup"]
    # 篡改载荷但保留 manifest：哈希对不上
    with zipfile.ZipFile(archive) as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    payload = next(n for n in entries if n.startswith("locations/"))
    entries[payload] = b"X" * len(entries[payload])
    tampered = archive.parent / "tampered.zip"
    with zipfile.ZipFile(tampered, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    before = (game / "game" / "saves" / "slot1.save").read_bytes()
    code, err = c.post(
        "/api/library/games/RenGame/saves/restore/plan",
        {"backup": f"backups/RenGame/{tampered.name}"},
    )
    assert code == 409 and err["error"]["code"] == "backup_hash_mismatch"
    assert (game / "game" / "saves" / "slot1.save").read_bytes() == before


def test_path_traversal_rejected_everywhere(api):
    c, ws, tmp = api
    seed_game(ws)
    c.post("/api/library/scan")
    # 备份路径穿越
    code, err = c.post(
        "/api/library/games/RenGame/saves/restore/plan",
        {"backup": "backups/../../etc/passwd"},
    )
    assert code == 422 and err["error"]["code"] == "path_outside_workspace"
    # 手选位置含 ..
    code, err = c.post(
        "/api/library/games/RenGame/saves/locations",
        {"path": str(tmp / "external" / ".." / "external")},
    )
    assert code == 422 and err["error"]["code"] == "path_outside_workspace"
    # 包内条目穿越：manifest 文件路径 ../evil
    evil_dir = ws / "backups" / "RenGame"
    evil_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "format": "gg-agent-save-backup/1",
        "game": "RenGame",
        "locations": [
            {
                "index": 0,
                "kind": "in_game",
                "source": "scan",
                "original_path": str(ws / "games" / "RenGame" / "savedata"),
                "files": [{"path": "../evil.txt", "size": 4, "sha256": "0" * 64}],
                "empty_dirs": [],
            }
        ],
    }
    with zipfile.ZipFile(evil_dir / "evil.zip", "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr("locations/0/../evil.txt", b"evil")
    code, err = c.post(
        "/api/library/games/RenGame/saves/restore/plan",
        {"backup": "backups/RenGame/evil.zip"},
    )
    assert code == 422 and err["error"]["code"] == "backup_path_traversal"
    assert not (ws / "games" / "RenGame" / "evil.txt").exists()


def test_imported_backup_needs_explicit_remap(api):
    c, ws, tmp = api
    seed_game(ws)
    c.post("/api/library/scan")
    # 另一台机器的备份：original_path 在本机未登记
    foreign = tmp / "foreign" / "saves"
    foreign.mkdir(parents=True)
    (foreign / "slot9.save").write_bytes(b"from-other-pc")
    made = save_backup.create_backup_archive(
        "RenGame",
        "v1.0",
        [SaveLocation(foreign, "in_game", "scan")],
        tmp / "export",
    )
    dest = ws / "backups" / "RenGame" / "imported.zip"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(made["archive"], dest)
    code, err = c.post(
        "/api/library/games/RenGame/saves/restore/plan",
        {"backup": "backups/RenGame/imported.zip"},
    )
    assert code == 422 and err["error"]["code"] == "save_target_unregistered"
    # 显式 remap 到本机位置后三段式恢复成功
    target = ws / "games" / "RenGame" / "savedata"
    code, plan = c.post(
        "/api/library/games/RenGame/saves/restore/plan",
        {"backup": "backups/RenGame/imported.zip", "targets": {"0": str(target)}},
    )
    assert code == 200, plan
    code, conf = c.post(
        "/api/library/games/RenGame/saves/restore/confirm",
        {"plan_id": plan["plan_id"], "confirmed": True},
    )
    code, done = c.post(
        "/api/library/games/RenGame/saves/restore",
        {"plan_id": plan["plan_id"], "confirmation_token": conf["confirmation_token"]},
    )
    assert code == 200, done
    assert (target / "slot9.save").read_bytes() == b"from-other-pc"


def test_backup_without_saves_is_honest_422(api):
    c, ws, _tmp = api
    game = ws / "games" / "NoSave"
    game.mkdir(parents=True)
    (game / "game.exe").write_bytes(b"MZ" + b"\0" * 10)
    c.post("/api/library/scan")
    code, err = c.post("/api/library/games/NoSave/saves/backup")
    assert code == 422 and err["error"]["code"] == "no_save_files"
    conn = sqlite3.connect(ws / "gg_agent.db")
    assert conn.execute("SELECT COUNT(*) FROM save_locations").fetchone()[0] == 0
