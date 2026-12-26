"""issue #59：隔离区列表/恢复/过期清理，真 HTTP + 真文件系统。

条目都用 core.safety.recycle 真造（真 .meta、真移动），过期靠改 .meta
的 ts 并同步 utime，不 mock 文件系统、不直调 SidecarApp 冒充链路。
"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from gg_agent.core import safety
from gg_agent.server import make_server

TOK = "t" * 24
DAY = 86400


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
    yield Client(srv.server_address[1]), tmp_path / "ws"
    srv.shutdown()


def seed(ws: Path, original_rel: str, content=b"data", *, qroot=".quarantine", age_days=0):
    """在原处造真文件/目录，再用 recycle 真移进隔离区，按 age 改 .meta 时间。"""
    original = ws / original_rel
    if isinstance(content, dict):
        original.mkdir(parents=True)
        for name, data in content.items():
            target = original / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    else:
        original.parent.mkdir(parents=True, exist_ok=True)
        original.write_bytes(content)
    result = safety.recycle(original, ws / qroot)
    meta = result.location.parent / (result.location.name + ".meta")
    ts = time.time() - age_days * DAY
    lines = [
        f"ts={ts}" if line.startswith("ts=") else line
        for line in meta.read_text(encoding="utf-8").splitlines()
    ]
    meta.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.utime(result.location, (ts, ts))
    os.utime(meta, (ts, ts))
    return result.location, meta, original


def rel(ws: Path, path: Path) -> str:
    return path.relative_to(ws).as_posix()


def op_log(ws: Path, action: str) -> list[dict]:
    conn = sqlite3.connect(ws / "gg_agent.db")
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT action, target, status, detail FROM op_log WHERE action=? ORDER BY id",
            (action,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def confirm_restore(c: Client, plan_id: str) -> str:
    code, conf = c.post("/api/quarantine/restore/confirm", {"plan_id": plan_id, "confirmed": True})
    assert code == 200, conf
    return conf["confirmation_token"]


def confirm_purge(c: Client, plan_id: str) -> str:
    code, conf = c.post(
        "/api/quarantine/purge/confirm",
        {"plan_id": plan_id, "confirmed": True, "acknowledge_permanent": True},
    )
    assert code == 200, conf
    return conf["confirmation_token"]


def test_list_and_restore_happy_path_and_token_replay(api):
    c, ws = api
    loc, _meta, original = seed(ws, "downloads/game.zip", b"zip-bytes")
    loc2, _m2, _o2 = seed(
        ws, "extracted/foo.txt", b"foo", qroot="extracted/.quarantine", age_days=1
    )

    code, listing = c.get("/api/quarantine")
    assert code == 200, listing
    assert listing["retain_days"] == 30 and listing["expired_count"] == 0
    by_path = {e["path"]: e for e in listing["entries"]}
    entry = by_path[rel(ws, loc)]
    assert entry["id"] == entry["path"] and entry["zone"] == ".quarantine"
    assert entry["quarantine"] == ".quarantine"
    assert entry["original"] == "downloads/game.zip"
    assert entry["name"] == "game.zip" and entry["size"] == len(b"zip-bytes")
    assert entry["reason"] == "quarantine-default" and entry["ts"] > 0
    assert entry["expired"] is False and entry["restorable"] is True
    assert entry["conflict"] is False and entry["original_exists"] is False
    assert by_path[rel(ws, loc2)]["zone"] == "extracted"
    assert listing["total_bytes"] >= len(b"zip-bytes") + len(b"foo")

    code, plan = c.post("/api/quarantine/restore/plan", {"path": entry["path"]})
    assert code == 200 and plan["conflict"] is False, plan
    # 没显式确认拿不到 token；错 token 执行不了且条目还在
    assert c.post("/api/quarantine/restore/confirm", {"plan_id": plan["plan_id"]})[0] == 422
    token = confirm_restore(c, plan["plan_id"])
    code, data = c.post(
        "/api/quarantine/restore",
        {"plan_id": plan["plan_id"], "confirmation_token": "forged"},
    )
    assert code == 403 and loc.exists() and not original.exists()

    code, done = c.post(
        "/api/quarantine/restore",
        {"plan_id": plan["plan_id"], "confirmation_token": token},
    )
    assert code == 200 and done["restored"] == "downloads/game.zip", done
    assert original.read_bytes() == b"zip-bytes" and not loc.exists()
    # 同一计划+token 重放：409，文件不被二次动
    code, data = c.post(
        "/api/quarantine/restore",
        {"plan_id": plan["plan_id"], "confirmation_token": token},
    )
    assert code == 409 and data["error"]["code"] == "plan_already_executed"
    assert original.read_bytes() == b"zip-bytes"
    rows = op_log(ws, "quarantine_restore")
    assert [r["status"] for r in rows] == ["started", "success"]


def test_restore_conflict_refuses_overwrite(api):
    c, ws = api
    loc, _meta, original = seed(ws, "downloads/game.zip", b"quarantined")
    original.write_bytes(b"new occupant")

    code, plan = c.post("/api/quarantine/restore/plan", {"path": rel(ws, loc)})
    assert code == 200 and plan["conflict"] is True, plan
    token = confirm_restore(c, plan["plan_id"])
    code, data = c.post(
        "/api/quarantine/restore",
        {"plan_id": plan["plan_id"], "confirmation_token": token},
    )
    assert code == 409, data
    assert data["error"]["code"] == "restore_conflict"
    assert data["error"]["message"] == "原处已有文件，拒绝覆盖"  # SafetyError 原样返回
    assert original.read_bytes() == b"new occupant" and loc.exists()
    assert [r["status"] for r in op_log(ws, "quarantine_restore")] == ["started", "failed"]

    # 处理掉原处文件后重新计划+确认，恢复照常走通
    original.rename(ws / "downloads" / "occupant.zip")
    code, plan2 = c.post("/api/quarantine/restore/plan", {"path": rel(ws, loc)})
    token2 = confirm_restore(c, plan2["plan_id"])
    code, done = c.post(
        "/api/quarantine/restore",
        {"plan_id": plan2["plan_id"], "confirmation_token": token2},
    )
    assert code == 200 and original.read_bytes() == b"quarantined", done


def test_purge_only_expired_with_second_confirmation_and_op_log(api):
    c, ws = api
    old_loc, old_meta, _ = seed(ws, "downloads/old.zip", b"old", age_days=31)
    fresh_loc, fresh_meta, _ = seed(ws, "downloads/fresh.zip", b"fresh", age_days=1)
    game_loc, game_meta, _ = seed(
        ws,
        "games/OldGame",
        {"Game.exe": b"MZ" * 100, "data/save.dat": b"s"},
        age_days=40,
    )
    # 孤儿 .meta：本体已恢复走，只剩 meta；过期的清、未过期的留
    orphan_old = ws / ".quarantine" / "2020-01-01" / "gone.12345678.meta"
    orphan_old.parent.mkdir(parents=True, exist_ok=True)
    orphan_old.write_text("original=/x\nreason=quarantine-default\nts=1\n", encoding="utf-8")
    old_ts = time.time() - 31 * DAY
    os.utime(orphan_old, (old_ts, old_ts))
    orphan_fresh = ws / ".quarantine" / "2020-01-02" / "gone.87654321.meta"
    orphan_fresh.parent.mkdir(parents=True, exist_ok=True)
    orphan_fresh.write_text("original=/x\nreason=quarantine-default\nts=1\n", encoding="utf-8")

    code, listing = c.get("/api/quarantine")
    assert code == 200 and listing["expired_count"] == 2, listing
    assert listing["orphan_meta"]["count"] == 2
    assert {e["path"] for e in listing["entries"] if e["expired"]} == {
        rel(ws, old_loc),
        rel(ws, game_loc),
    }
    game_entry = next(e for e in listing["entries"] if e["path"] == rel(ws, game_loc))
    assert game_entry["is_dir"] is True and game_entry["original"] == "games/OldGame"

    # 保留期不能被请求改小
    code, data = c.post("/api/quarantine/purge/plan", {"retain_days": 0})
    assert code == 422 and data["error"]["code"] == "retain_days_fixed"

    # 手动删除：未过期条目点名删除（像回收站一样），走同一套计划 → 确认 → 执行
    code, single = c.post("/api/quarantine/purge/plan", {"paths": [rel(ws, fresh_loc)]})
    assert code == 200, single
    assert [i["path"] for i in single["items"]] == [rel(ws, fresh_loc)]
    assert "不可恢复" in single["detail"]
    token_single = confirm_purge(c, single["plan_id"])
    code, done_single = c.post(
        "/api/quarantine/purge", {"plan_id": single["plan_id"], "confirmation_token": token_single}
    )
    assert code == 200 and done_single["purged"] == [rel(ws, fresh_loc)], done_single
    assert not fresh_loc.exists() and not fresh_meta.exists()

    code, plan = c.post("/api/quarantine/purge/plan", {})
    assert code == 200, plan
    assert {i["path"] for i in plan["items"]} == {
        rel(ws, old_loc),
        rel(ws, game_loc),
        rel(ws, orphan_old),
    }
    # 二次确认：只 confirmed 不够，必须显式认下真删不可恢复
    code, data = c.post(
        "/api/quarantine/purge/confirm", {"plan_id": plan["plan_id"], "confirmed": True}
    )
    assert code == 422 and data["error"]["code"] == "permanent_ack_required"
    token = confirm_purge(c, plan["plan_id"])
    code, data = c.post(
        "/api/quarantine/purge", {"plan_id": plan["plan_id"], "confirmation_token": "forged"}
    )
    assert code == 403 and old_loc.exists() and game_loc.exists()

    code, done = c.post(
        "/api/quarantine/purge", {"plan_id": plan["plan_id"], "confirmation_token": token}
    )
    assert code == 200, done
    assert set(done["purged"]) == {rel(ws, old_loc), rel(ws, game_loc), rel(ws, orphan_old)}
    assert done["skipped"] == [] and done["failed"] == [] and done["purged_bytes"] > 0
    assert not old_loc.exists() and not old_meta.exists()
    assert not game_loc.exists() and not game_meta.exists()
    assert not orphan_old.exists()
    # 未过期的孤儿 .meta 没动
    assert orphan_fresh.exists()
    # 重放同一计划+token：409
    code, data = c.post(
        "/api/quarantine/purge", {"plan_id": plan["plan_id"], "confirmation_token": token}
    )
    assert code == 409 and orphan_fresh.exists()
    rows = op_log(ws, "quarantine_purge")
    assert [r["status"] for r in rows] == ["started", "success", "started", "success"]
    assert rel(ws, old_loc) in rows[-1]["detail"]

    # 再计划：没有过期条目，执行是空操作，未过期的孤儿 .meta 仍在
    code, plan2 = c.post("/api/quarantine/purge/plan", {})
    assert code == 200 and plan2["items"] == []
    token2 = confirm_purge(c, plan2["plan_id"])
    code, done2 = c.post(
        "/api/quarantine/purge", {"plan_id": plan2["plan_id"], "confirmation_token": token2}
    )
    assert code == 200 and done2["purged"] == [] and orphan_fresh.exists()


def test_purge_all_entries_by_paths(api):
    """清空隔离区：把所有条目的 path 一起传给 purge plan，未过期的也一并删。"""
    c, ws = api
    old_loc, old_meta, _ = seed(ws, "downloads/old.zip", b"old", age_days=40)
    fresh_loc, fresh_meta, _ = seed(ws, "downloads/fresh.zip", b"fresh", age_days=1)
    code, listing = c.get("/api/quarantine")
    paths = [e["path"] for e in listing["entries"]]
    assert set(paths) == {rel(ws, old_loc), rel(ws, fresh_loc)}
    code, plan = c.post("/api/quarantine/purge/plan", {"paths": paths})
    assert code == 200 and {i["path"] for i in plan["items"]} == set(paths)
    token = confirm_purge(c, plan["plan_id"])
    code, done = c.post(
        "/api/quarantine/purge", {"plan_id": plan["plan_id"], "confirmation_token": token}
    )
    assert code == 200 and set(done["purged"]) == set(paths), done
    assert not old_loc.exists() and not fresh_loc.exists()
    assert not old_meta.exists() and not fresh_meta.exists()


def test_purge_all_flag_empties_quarantine_including_orphan_metas(api):
    """清空隔离区：all: true 把未过期条目和孤儿 .meta 一起删；all 与 paths 不能同时给。"""
    c, ws = api
    fresh_loc, fresh_meta, _ = seed(ws, "downloads/fresh.zip", b"fresh", age_days=1)
    orphan = ws / ".quarantine" / "2020-01-02" / "gone.87654321.meta"
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_text("original=/x\nreason=quarantine-default\nts=1\n", encoding="utf-8")
    code, data = c.post("/api/quarantine/purge/plan", {"all": True, "paths": [rel(ws, fresh_loc)]})
    assert code == 422 and data["error"]["code"] == "invalid_args"
    code, data = c.post("/api/quarantine/purge/plan", {"all": "yes"})
    assert code == 422 and data["error"]["code"] == "invalid_args"
    code, plan = c.post("/api/quarantine/purge/plan", {"all": True})
    assert code == 200, plan
    assert {i["path"] for i in plan["items"]} == {rel(ws, fresh_loc), rel(ws, orphan)}
    token = confirm_purge(c, plan["plan_id"])
    code, done = c.post(
        "/api/quarantine/purge", {"plan_id": plan["plan_id"], "confirmation_token": token}
    )
    assert code == 200 and set(done["purged"]) == {rel(ws, fresh_loc), rel(ws, orphan)}, done
    assert not fresh_loc.exists() and not fresh_meta.exists() and not orphan.exists()


def test_purge_token_expires(tmp_path):
    srv, _ = make_server(
        token=TOK, workspace=tmp_path / "ws", pan_cmd=[], quarantine_token_ttl_seconds=0.05
    )
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = Client(srv.server_address[1])
        ws = tmp_path / "ws"
        loc, _meta, _orig = seed(ws, "downloads/old.zip", b"old", age_days=31)
        code, plan = c.post("/api/quarantine/purge/plan", {})
        assert code == 200
        token = confirm_purge(c, plan["plan_id"])
        time.sleep(0.15)
        code, data = c.post(
            "/api/quarantine/purge",
            {"plan_id": plan["plan_id"], "confirmation_token": token},
        )
        assert code == 403 and data["error"]["code"] == "confirmation_invalid"
        assert "过期" in data["error"]["message"] and loc.exists()
    finally:
        srv.shutdown()


def test_purge_skips_entry_changed_after_plan(api):
    c, ws = api
    loc, _meta, _orig = seed(ws, "downloads/old.zip", b"old", age_days=31)
    code, plan = c.post("/api/quarantine/purge/plan", {})
    token = confirm_purge(c, plan["plan_id"])
    with open(loc, "ab") as fh:  # 计划后条目被改，旧确认不能删新内容
        fh.write(b"-changed")
    code, done = c.post(
        "/api/quarantine/purge", {"plan_id": plan["plan_id"], "confirmation_token": token}
    )
    assert code == 200 and done["purged"] == [] and loc.exists(), done
    assert len(done["skipped"]) == 1 and "已变化" in done["skipped"][0]["reason"]
    # 重新计划+确认后照常清掉
    code, plan2 = c.post("/api/quarantine/purge/plan", {})
    token2 = confirm_purge(c, plan2["plan_id"])
    code, done2 = c.post(
        "/api/quarantine/purge", {"plan_id": plan2["plan_id"], "confirmation_token": token2}
    )
    assert code == 200 and done2["purged"] and not loc.exists()


def test_traversal_paths_rejected(api):
    c, ws = api
    loc, _meta, original = seed(ws, "downloads/game.zip", b"zip")
    evil_paths = [
        "../secret.txt",
        ".quarantine/../../downloads/game.zip",
        ".quarantine/2026-01-01/../../downloads/game.zip",
        "/etc/passwd",
        "C:\\Windows\\win.ini",
        "downloads/game.zip",  # 不在隔离区内
        "games/.quarantine/../../downloads/game.zip",
        ".quarantine",  # 隔离区根本身不是条目
        ".quarantine/2026-01-01",  # 日期层本身不是条目
        "",
        123,
    ]
    for evil in evil_paths:
        code, data = c.post("/api/quarantine/restore/plan", {"path": evil})
        assert code in (404, 422), (evil, data)
        code, data = c.post("/api/quarantine/purge/plan", {"paths": [evil]})
        assert code in (404, 422), (evil, data)
    assert loc.exists() and not original.exists()


def test_symlink_escape_never_followed(api, tmp_path):
    c, ws = api
    outside = tmp_path / "outside"
    outside.mkdir()
    precious = outside / "precious.txt"
    precious.write_bytes(b"precious")
    try:
        # 日期层是链接：指向区外目录，里面的文件不进列表、不能计划
        dated_link = ws / "extracted" / ".quarantine" / "2020-01-01"
        dated_link.parent.mkdir(parents=True, exist_ok=True)
        dated_link.symlink_to(outside, target_is_directory=True)
        # 整个隔离区根是链接：整根跳过并警告
        (ws / "games" / ".quarantine").symlink_to(outside, target_is_directory=True)
        # 条目本身是链接：purge 只删链接，目标不动
        link_entry = ws / ".quarantine" / "2020-01-02" / "link.12345678"
        link_entry.parent.mkdir(parents=True, exist_ok=True)
        link_entry.symlink_to(precious)
    except OSError:
        pytest.skip("本机不能建 symlink")
    old_ts = time.time() - 31 * DAY
    meta = link_entry.parent / (link_entry.name + ".meta")
    meta.write_text(
        f"original={ws / 'downloads' / 'link.txt'}\nreason=quarantine-default\nts={old_ts}\n",
        encoding="utf-8",
    )
    os.utime(meta, (old_ts, old_ts))

    code, listing = c.get("/api/quarantine")
    assert code == 200, listing
    paths = [e["path"] for e in listing["entries"]]
    assert not any("precious" in p for p in paths), paths
    assert any("games" in w for w in listing["warnings"]), listing["warnings"]
    link_dict = next(e for e in listing["entries"] if e["path"] == rel(ws, link_entry))
    assert link_dict["is_link"] is True and link_dict["expired"] is True

    for evil in (
        "extracted/.quarantine/2020-01-01/precious.txt",
        "games/.quarantine/precious.txt",
    ):
        assert c.post("/api/quarantine/restore/plan", {"path": evil})[0] in (404, 422)
        assert c.post("/api/quarantine/purge/plan", {"paths": [evil]})[0] in (404, 422)
    assert precious.read_bytes() == b"precious"

    code, plan = c.post("/api/quarantine/purge/plan", {})
    assert code == 200
    assert [i["path"] for i in plan["items"]] == [rel(ws, link_entry)]
    token = confirm_purge(c, plan["plan_id"])
    code, done = c.post(
        "/api/quarantine/purge", {"plan_id": plan["plan_id"], "confirmation_token": token}
    )
    assert code == 200 and done["purged"] == [rel(ws, link_entry)], done
    assert not os.path.lexists(link_entry)
    assert precious.read_bytes() == b"precious"  # 链接目标毫发无损


def test_meta_original_outside_workspace_refused(api, tmp_path):
    c, ws = api
    loc, meta, _orig = seed(ws, "downloads/game.zip", b"zip")
    outside_target = tmp_path / "outside-target.txt"
    lines = [
        f"original={outside_target}" if line.startswith("original=") else line
        for line in meta.read_text(encoding="utf-8").splitlines()
    ]
    meta.write_text("\n".join(lines) + "\n", encoding="utf-8")

    code, listing = c.get("/api/quarantine")
    entry = next(e for e in listing["entries"] if e["path"] == rel(ws, loc))
    assert entry["restorable"] is False
    assert "不在工作区" in entry["restore_blocked_reason"]
    code, data = c.post("/api/quarantine/restore/plan", {"path": rel(ws, loc)})
    assert code == 422 and data["error"]["code"] == "safety_error"
    assert loc.exists() and not outside_target.exists()


def test_restore_target_ancestor_symlink_refused(api):
    c, ws = api
    loc, _meta, _orig = seed(ws, "downloads/sub/game.zip", b"zip")
    (ws / "downloads" / "sub").rename(ws / "downloads" / "sub-real")
    try:
        (ws / "downloads" / "sub").symlink_to(ws / "games", target_is_directory=True)
    except OSError:
        pytest.skip("本机不能建 symlink")
    code, listing = c.get("/api/quarantine")
    entry = next(e for e in listing["entries"] if e["path"] == rel(ws, loc))
    assert entry["restorable"] is False
    assert "符号链接" in entry["restore_blocked_reason"]
    code, data = c.post("/api/quarantine/restore/plan", {"path": rel(ws, loc)})
    assert code == 422 and data["error"]["code"] == "safety_error"
    assert loc.exists() and not (ws / "games" / "game.zip").exists()


def test_entry_without_meta_listed_not_restorable_but_purgeable_when_expired(api):
    c, ws = api
    entry = ws / ".quarantine" / "2020-01-01" / "orphan.bin.12345678"
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_bytes(b"orphan")
    old_ts = time.time() - 31 * DAY
    os.utime(entry, (old_ts, old_ts))

    code, listing = c.get("/api/quarantine")
    item = next(e for e in listing["entries"] if e["path"] == rel(ws, entry))
    assert item["original"] is None and item["restorable"] is False and item["expired"] is True
    assert c.post("/api/quarantine/restore/plan", {"path": rel(ws, entry)})[0] == 422

    code, plan = c.post("/api/quarantine/purge/plan", {})
    token = confirm_purge(c, plan["plan_id"])
    code, done = c.post(
        "/api/quarantine/purge", {"plan_id": plan["plan_id"], "confirmation_token": token}
    )
    assert code == 200 and done["purged"] == [rel(ws, entry)] and not entry.exists()


def test_safety_restore_broken_symlink_at_original_is_conflict(tmp_path):
    src = tmp_path / "f.txt"
    src.write_bytes(b"x")
    result = safety.recycle(src, tmp_path / "q")
    try:
        src.symlink_to(tmp_path / "nowhere")
    except OSError:
        pytest.skip("本机不能建 symlink")
    with pytest.raises(safety.RestoreConflict):
        safety.restore(result)
    assert result.location.exists()


def test_safety_scan_allows_only_core_safety_true_delete(tmp_path):
    """safety_scan 放行 core/safety 的真删，其余文件写删除调用仍被拦。"""
    repo = Path(__file__).resolve().parent.parent
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(repo / "scripts" / "safety_scan.py", root / "scripts" / "safety_scan.py")
    delete_call = "p." + "unlink" + "()\n"
    safety_file = root / "src" / "gg_agent" / "core" / "safety.py"
    safety_file.parent.mkdir(parents=True)
    safety_file.write_text(delete_call, encoding="utf-8")
    ok = subprocess.run(
        [sys.executable, str(root / "scripts" / "safety_scan.py")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert ok.returncode == 0, ok.stdout + ok.stderr
    other = root / "src" / "gg_agent" / "other.py"
    other.write_text(delete_call, encoding="utf-8")
    bad = subprocess.run(
        [sys.executable, str(root / "scripts" / "safety_scan.py")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert bad.returncode == 1 and "other.py" in bad.stdout
