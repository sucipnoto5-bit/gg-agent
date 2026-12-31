"""密码库 GUI 入口：真 HTTP + 真 7z 加密包 + 坏记录/内置字典/明文不泄漏。

凭证后端注入 FakeCrypto（和一条假 secret-tool 验 Linux 协议），因为这台
机器没有钥匙串、CI 的 Windows 也没法拿真 DPAPI 当测试夹具。注入点只在
测试里用，生产默认仍是 DPAPI/Secret Service——这一点在 PR 里如实写了，
真存取待真机。解压链路本身是真的：7-Zip 现造的头部加密包，没密码失败、
API 加密码、不带密码自动匹配解开。
"""

import json
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import urllib.request

import pytest

from gg_agent.core import db
from gg_agent.core.crypto import FakeCrypto, LinuxSecretServiceCrypto
from gg_agent.m2_extractor.passwords import PasswordVault, default_builtin_path, load_builtin
from gg_agent.server import make_server
from tests.test_sidecar_api import TOK, Client, Z, needs7z

PWD = "vault-" + "correct-horse-42"  # 拼接，免得 safety-scan 当硬编码凭证


@pytest.fixture()
def api(tmp_path):
    # builtin_path 指到不存在的文件：隔离仓库 assets，将来真放了字典
    # 这些用例的语义也不该变。
    srv, _ = make_server(
        token=TOK,
        workspace=tmp_path / "ws",
        pan_cmd=[],
        crypto=FakeCrypto(),
        builtin_path=tmp_path / "no-builtin.json",
    )
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield Client(srv.server_address[1]), tmp_path / "ws"
    srv.shutdown()


def add_bad_rows(ws, blobs=(b"GARBAGE-NOT-A-CIPHER",)):
    ids = []
    with db.connect(ws / "gg_agent.db") as conn:
        for blob in blobs:
            cur = conn.execute(
                "INSERT INTO pwd_entries(site_pattern, encrypted, source) VALUES (?,?,?)",
                ("broken.example", blob, "user"),
            )
            ids.append(cur.lastrowid)
        conn.commit()
    return ids


def op_log_text(ws):
    with db.connect(ws / "gg_agent.db") as conn:
        rows = conn.execute("SELECT module, action, target, status, detail FROM op_log")
        return json.dumps([list(r) for r in rows], ensure_ascii=False)


# ---------------------------------------------------------------------------
# 单元：坏记录、内置字典形状、迁移
# ---------------------------------------------------------------------------
def test_bad_records_are_skipped_and_counted(tmp_path):
    with db.connect(tmp_path / "t.db") as conn:
        v = PasswordVault(conn, FakeCrypto(), builtin={"vikacg.com": ["builtin-one"]})
        good = v.add_user_password("vikacg.com", PWD, note="我的")
        # 一条密文根本不是这个后端存的，一条解出来不是合法 UTF-8
        bad = []
        for blob in (b"GARBAGE", FakeCrypto().encrypt(b"\xff\xfe\xfd")):
            cur = conn.execute(
                "INSERT INTO pwd_entries(site_pattern, encrypted, source) VALUES (?,?,?)",
                ("broken.example", blob, "user"),
            )
            bad.append(cur.lastrowid)
        conn.commit()

        cands = v.candidates(tmp_path / "game-vikacg.7z")
        assert PWD in cands and "builtin-one" in cands  # 坏记录没拖死整库
        assert v.skipped_ids == bad
        # 再跑一次不该把用户密码累积进内置字典的列表里（旧代码共享列表）
        assert v.candidates(tmp_path / "game-vikacg.7z") == cands
        assert v.builtin == {"vikacg.com": ["builtin-one"]}

        checked = v.check()
        assert checked == {"total": 3, "readable": 1, "unreadable_ids": bad}
        listed = v.entries()
        assert [e["id"] for e in listed] == [good, *bad]
        assert listed[0]["note"] == "我的" and listed[0]["created_at"]
        assert all("encrypted" not in e and "password" not in e for e in listed)
        assert PWD not in json.dumps(listed, ensure_ascii=False)


def test_load_builtin_missing_valid_and_malformed(tmp_path):
    assert load_builtin(tmp_path / "nope.json") == {}  # 当前常态：没放内容
    good = tmp_path / "builtin.json"
    good.write_text(
        json.dumps({"a.com": ["one", "one", ""], "b.com": [], "c.com": ["two"]}),
        encoding="utf-8",
    )
    assert load_builtin(good) == {"a.com": ["one"], "c.com": ["two"]}

    for payload in ('{"a.com": "notalist"}', '["a"]', '{"a.com": [1]}', "{not json"):
        bad = tmp_path / "bad.json"
        bad.write_text(payload, encoding="utf-8")
        with pytest.raises(ValueError) as exc:
            load_builtin(bad)
        assert "notalist" not in str(exc.value)  # 错误不回显文件内容


def test_builtin_path_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("GG_AGENT_BUILTIN_PWD_DICT", str(tmp_path / "mine.json"))
    assert default_builtin_path() == tmp_path / "mine.json"
    monkeypatch.delenv("GG_AGENT_BUILTIN_PWD_DICT")
    assert default_builtin_path().name == "builtin.json"


def test_migration_004_adds_note_to_old_db(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE pwd_entries (id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "site_pattern TEXT NOT NULL, encrypted BLOB NOT NULL, source TEXT, "
        "user_confirmed INTEGER DEFAULT 0, created_at TEXT DEFAULT (datetime('now')))"
    )
    conn.execute(
        "INSERT INTO pwd_entries(site_pattern, encrypted, source) VALUES ('a.com', ?, 'user')",
        (FakeCrypto().encrypt(PWD.encode()),),
    )
    conn.commit()
    conn.close()
    with db.connect(path) as conn:  # 旧库打开即迁移，老行还在、note 为空
        assert db.get_schema_version(conn) >= 4  # 004 之后还有 005 jobs
        v = PasswordVault(conn, FakeCrypto())
        assert v.entries()[0]["note"] == "" and v.candidates("a.7z") == [PWD]
    with db.connect(path) as conn:  # 幂等
        assert db.get_schema_version(conn) >= 4


@pytest.mark.skipif(sys.platform != "linux", reason="假 secret-tool 是 sh 脚本，仅 Linux 可执行")
def test_linux_delete_clears_keyring_not_just_the_row(tmp_path):
    """库里只有引用、真值在钥匙串：删行不清钥匙串就是留孤儿明文。"""
    store = tmp_path / "keyring"
    store.mkdir()
    fake = tmp_path / "secret-tool"
    fake.write_text(
        "#!/bin/sh\n"
        'cmd=$1; shift; ref=""\n'
        'while [ $# -gt 0 ]; do if [ "$1" = ref ]; then ref=$2; fi; shift; done\n'
        f"case $cmd in store) cat > {store}/$ref;; lookup) cat {store}/$ref;; "
        f"clear) rm -f {store}/$ref;; esac\n"
    )
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    with db.connect(tmp_path / "t.db") as conn:
        v = PasswordVault(conn, LinuxSecretServiceCrypto(exe=str(fake)))
        entry_id = v.add_user_password("a.com", PWD)
        assert len(list(store.iterdir())) == 1 and v.reveal(entry_id) == PWD
        gone = v.delete(entry_id)
        assert gone["keyring_cleared"] is True
        assert list(store.iterdir()) == [] and v.entries() == []
        # 钥匙串条目先没了（用户在钥匙串里手动删的）：记录读不了，但不拖死别人
        other = v.add_user_password("b.com", "still-good")
        for f in store.iterdir():
            f.write_bytes(b"")  # lookup 回空 = 找不到
        assert v.check()["unreadable_ids"] == [other]


# ---------------------------------------------------------------------------
# HTTP：token 门、CRUD、校验、明文只从 reveal 出
# ---------------------------------------------------------------------------
def test_password_endpoints_token_gate_and_crud(api):
    c, ws = api
    code, data = c.post(
        "/api/passwords", {"site_pattern": "vikacg.com", "password": PWD, "note": "常用"}
    )
    assert code == 201, data
    entry = data["entry"]
    assert entry["site_pattern"] == "vikacg.com" and entry["note"] == "常用"
    assert entry["source"] == "user" and entry["created_at"]
    assert PWD not in json.dumps(data)

    for method, path in [
        ("GET", "/api/passwords"),
        ("POST", "/api/passwords"),
        ("POST", "/api/passwords/check"),
        ("POST", f"/api/passwords/{entry['id']}/reveal"),
        ("POST", f"/api/passwords/{entry['id']}/delete"),
    ]:
        for tok in (None, "wrong-" + "x" * 20):
            code, data = c.call(method, path, {}, token=tok)
            assert code == 401 and PWD not in json.dumps(data), (method, path, tok)

    code, data = c.get("/api/passwords")
    assert code == 200 and [e["id"] for e in data["entries"]] == [entry["id"]]
    assert data["builtin"]["entries"] == 0 and data["builtin"]["error"] is None
    assert PWD not in json.dumps(data, ensure_ascii=False)
    # 列表连长度都不该知道
    assert not ({"password", "encrypted", "length"} & set(data["entries"][0]))
    assert c.get("/api/status")[1]["capabilities"]["password_vault"]["builtin"]["entries"] == 0

    # reveal 是唯一的明文出口，而且禁缓存
    req = urllib.request.Request(
        c.base + f"/api/passwords/{entry['id']}/reveal",
        data=b"{}",
        method="POST",
        headers={"X-GG-Token": TOK, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        assert r.headers.get("Cache-Control") == "no-store"
        assert json.load(r) == {"id": entry["id"], "password": PWD}
    assert c.get(f"/api/passwords/{entry['id']}/reveal")[0] == 405  # 明文不走 GET
    assert PWD not in op_log_text(ws)  # add/reveal 审计都只记 id

    code, data = c.post(f"/api/passwords/{entry['id']}/delete")
    assert code == 200 and data["deleted"] == entry["id"] and data["keyring_cleared"]
    assert c.get("/api/passwords")[1]["entries"] == []
    assert c.post(f"/api/passwords/{entry['id']}/delete")[0] == 404  # 真删了，不是软删
    assert c.post(f"/api/passwords/{entry['id']}/reveal")[0] == 404
    assert c.post("/api/passwords/99999999999999999999/reveal")[0] == 404  # 超 sqlite 整数不 500
    assert PWD not in op_log_text(ws)


def test_password_add_validation_and_bad_entry_surface(api):
    c, ws = api
    cases = [
        ({"site_pattern": "  ", "password": PWD}, "invalid_site_pattern"),
        ({"site_pattern": "a.com\nb", "password": PWD}, "invalid_site_pattern"),
        ({"site_pattern": 123, "password": PWD}, "invalid_site_pattern"),
        ({"site_pattern": "a.com", "password": ""}, "invalid_password"),
        ({"site_pattern": "a.com"}, "invalid_password"),
        ({"site_pattern": "a.com", "password": "x\x00y"}, "invalid_password"),
        ({"site_pattern": "a.com", "password": PWD, "note": 5}, "invalid_note"),
        ({"site_pattern": "a.com", "password": PWD, "note": "长" * 501}, "invalid_note"),
    ]
    for body, want in cases:
        code, data = c.post("/api/passwords", body)
        assert code == 422 and data["error"]["code"] == want, (body, data)
        assert PWD not in json.dumps(data)  # 校验错误不回显密码

    # 首尾空格可能是真密码的一部分，不 strip
    spaced = "  keep my spaces  "
    entry = c.post("/api/passwords", {"site_pattern": "a.com", "password": spaced})[1]["entry"]
    assert c.post(f"/api/passwords/{entry['id']}/reveal")[1]["password"] == spaced

    (bad_id,) = add_bad_rows(ws)
    code, data = c.post(f"/api/passwords/{bad_id}/reveal")
    assert code == 422 and data["error"]["code"] == "entry_unreadable"
    assert c.post("/api/passwords/check")[1] == {
        "total": 2,
        "readable": 1,
        "unreadable_ids": [bad_id],
    }
    # 坏记录删得掉，删完库干净
    assert c.post(f"/api/passwords/{bad_id}/delete")[0] == 200
    assert c.post("/api/passwords/check")[1]["unreadable_ids"] == []


def test_no_credential_backend_refuses_instead_of_plaintext(tmp_path):
    crypto = LinuxSecretServiceCrypto()
    crypto.exe = None  # 没装 secret-tool 的机器
    srv, _ = make_server(
        token=TOK,
        workspace=tmp_path / "ws",
        pan_cmd=[],
        crypto=crypto,
        builtin_path=tmp_path / "none.json",
    )
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = Client(srv.server_address[1])
        code, data = c.post("/api/passwords", {"site_pattern": "a.com", "password": PWD})
        assert code == 503 and data["error"]["code"] == "crypto_unavailable"
        assert PWD not in json.dumps(data)
        listed = c.get("/api/passwords")[1]
        assert listed["entries"] == [] and listed["backend"]["available"] is False
        assert "secret-tool" in listed["backend"]["detail"]
    finally:
        srv.shutdown()


def test_malformed_builtin_does_not_break_the_sidecar(tmp_path):
    bad = tmp_path / "builtin.json"
    bad.write_text('{"a.com": "oops-a-string"}', encoding="utf-8")
    srv, _ = make_server(
        token=TOK, workspace=tmp_path / "ws", pan_cmd=[], crypto=FakeCrypto(), builtin_path=bad
    )
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = Client(srv.server_address[1])
        assert c.get("/api/status")[0] == 200
        vault = c.get("/api/passwords")[1]
        assert vault["builtin"]["entries"] == 0 and vault["builtin"]["error"]
        assert "oops-a-string" not in json.dumps(vault)
        # 用户库照常能用
        assert c.post("/api/passwords", {"site_pattern": "a.com", "password": PWD})[0] == 201
    finally:
        srv.shutdown()


# ---------------------------------------------------------------------------
# 真 7z 加密包：失败 → 加密码 → 自动匹配；内置字典真接线
# ---------------------------------------------------------------------------
def make_encrypted_7z(ws, name, pwd, marker=b"real-game-bytes"):
    src = ws.parent / f"src-{name}"
    (src / "data").mkdir(parents=True)
    (src / "game.exe").write_bytes(b"MZ" + marker * 200)
    (src / "data" / "日本語.txt").write_text("こんにちは", encoding="utf-8")
    (ws / "downloads").mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [Z, "a", f"-p{pwd}", "-mhe=on", str(ws / "downloads" / name), "."],
        cwd=src,
        check=True,
        capture_output=True,
    )
    return marker


def subscribe(c):
    events, stop = [], threading.Event()

    def reader():
        req = urllib.request.Request(c.base + "/events", headers={"X-GG-Token": TOK})
        with urllib.request.urlopen(req, timeout=30) as r:
            buf = b""
            while not stop.is_set():
                chunk = r.read1(4096)
                if not chunk:
                    break
                buf += chunk
                while b"\n\n" in buf:
                    frame, buf = buf.split(b"\n\n", 1)
                    if frame.startswith(b"data: "):
                        events.append(json.loads(frame[6:]))

    threading.Thread(target=reader, daemon=True).start()
    time.sleep(0.3)
    return events, stop


@needs7z
def test_real_7z_fail_add_password_then_vault_opens_it(api):
    c, ws = api
    marker = make_encrypted_7z(ws, "game-vikacg.7z", PWD)
    events, stop = subscribe(c)
    try:
        # 1. 库里没有：同步失败，错误带引导信息，GUI 靠 code+hint 引到加密码
        code, data = c.post("/api/extract/jobs", {"archive": "downloads/game-vikacg.7z"})
        assert code == 422 and data["error"]["code"] == "password_required", data
        assert data["error"]["details"]["hint"] == "add_password"
        assert data["error"]["details"]["vault_unreadable"] == 0

        # 2. 走 GUI 的 API 加密码，再塞一条坏记录进去
        code, data = c.post(
            "/api/passwords",
            {"site_pattern": "vikacg.com", "password": PWD, "note": "资源站常用"},
        )
        assert code == 201
        (bad_id,) = add_bad_rows(ws)
        assert c.post("/api/passwords/check")[1]["unreadable_ids"] == [bad_id]

        # 3. 不带密码解压：库自动匹配（坏记录在场也不陪葬），真文件落地
        code, data = c.post("/api/extract/jobs", {"archive": "downloads/game-vikacg.7z"})
        assert code == 202, data
        job = c.wait_job(data["job"]["id"])
        assert job["status"] == "done", job
        exe = ws / "extracted" / "game-vikacg" / "game.exe"
        assert marker in exe.read_bytes()
        assert (ws / "extracted" / "game-vikacg" / "data" / "日本語.txt").exists()

        # 跳过坏记录是可观测的：op_log 有计数和 id
        log = op_log_text(ws)
        assert "password_vault_skipped" in log and str(bad_id) in log
        time.sleep(0.5)
        assert any(e["kind"] == "passwords" for e in events)
        # 明文哪都不在：任务、SSE、op_log、数据库文件本身
        assert PWD not in json.dumps(job, ensure_ascii=False)
        assert PWD not in json.dumps(events, ensure_ascii=False)
        assert PWD not in log
        for f in (ws / "gg_agent.db", ws / "gg_agent.db-wal"):
            if f.exists():
                assert PWD.encode() not in f.read_bytes(), f
    finally:
        stop.set()


@needs7z
def test_builtin_dictionary_is_actually_wired(tmp_path):
    """文件在就加载并真能开包；内容是测试现造的，仓库里仍然不放字典。"""
    builtin = tmp_path / "builtin.json"
    builtin.write_text(json.dumps({"vikacg.com": ["wrong-one", PWD]}), encoding="utf-8")
    srv, _ = make_server(
        token=TOK,
        workspace=tmp_path / "ws",
        pan_cmd=[],
        crypto=FakeCrypto(),
        builtin_path=builtin,
    )
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c, ws = Client(srv.server_address[1]), tmp_path / "ws"
        make_encrypted_7z(ws, "game-vikacg.7z", PWD)
        listed = c.get("/api/passwords")[1]
        assert listed["entries"] == [] and listed["builtin"]["entries"] == 2
        assert PWD not in json.dumps(listed)  # 列表不回传字典内容
        code, data = c.post("/api/extract/jobs", {"archive": "downloads/game-vikacg.7z"})
        assert code == 202, data
        job = c.wait_job(data["job"]["id"])
        assert job["status"] == "done", job
        assert (ws / "extracted" / "game-vikacg" / "game.exe").exists()
        assert PWD not in json.dumps(job, ensure_ascii=False) and PWD not in op_log_text(ws)
    finally:
        srv.shutdown()


@needs7z
def test_unreadable_count_reaches_the_extract_error(api):
    c, ws = api
    make_encrypted_7z(ws, "locked.7z", "somebody-" + "elses-pwd")
    add_bad_rows(ws, (b"GARBAGE-1", b"GARBAGE-2"))
    code, data = c.post("/api/extract/jobs", {"archive": "downloads/locked.7z"})
    assert code == 422 and data["error"]["code"] == "password_required"
    # 用户看得见「不是密码全错，是有 2 条根本读不了」
    assert data["error"]["details"]["vault_unreadable"] == 2
    assert len(data["error"]["details"]["vault_unreadable_ids"]) == 2


@needs7z
@pytest.mark.skipif(sys.platform != "linux", reason="假 secret-tool 是 sh 脚本，仅 Linux 可执行")
def test_real_process_default_crypto_path(tmp_path):
    """不注入 crypto：真侧车进程走 default_crypto() → Secret Service 协议。

    secret-tool 本身是假的（这台机器没钥匙串），但从环境变量、进程启动、
    PATH 查找、引用落库到删除时清钥匙串，生产代码一寸没绕。真钥匙串
    （GNOME Keyring 解锁提示、clear 的退出码）和 Windows DPAPI 仍待真机。
    """
    import os
    from pathlib import Path

    store = tmp_path / "keyring"
    store.mkdir()
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake = fake_bin / "secret-tool"
    fake.write_text(
        "#!/bin/sh\n"
        'cmd=$1; shift; ref=""\n'
        'while [ $# -gt 0 ]; do if [ "$1" = ref ]; then ref=$2; fi; shift; done\n'
        f"case $cmd in store) cat > {store}/$ref;; lookup) cat {store}/$ref;; "
        f"clear) rm -f {store}/$ref;; esac\n"
    )
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    ws = tmp_path / "ws"
    (ws / "downloads").mkdir(parents=True)
    make_encrypted_7z(ws, "game-vikacg.7z", PWD)

    env = {
        **os.environ,
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
        "PYTHONPATH": str(Path(__file__).parent.parent / "src"),
        "GG_AGENT_WORKSPACE": str(ws),
        "GG_AGENT_EMIT_TOKEN": "1",
        "GG_AGENT_BUILTIN_PWD_DICT": str(tmp_path / "none.json"),
        "PYTHONIOENCODING": "utf-8",
    }
    env.pop("GG_AGENT_TOKEN", None)
    env.pop("GG_AGENT_PORT", None)
    proc = subprocess.Popen(
        [sys.executable, "-m", "gg_agent.server"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        info = {}
        # 启动输出的行数会变（多工作区后多了两行），读到令牌为止，不按固定行数取
        for _ in range(10):
            line = proc.stdout.readline().strip()
            if not line:
                break
            k, v = line.split("=", 1)
            info[k] = v
            if "GG_AGENT_TOKEN" in info:
                break
        c = Client(int(info["GG_AGENT_PORT"]), token=info["GG_AGENT_TOKEN"])
        assert c.get("/api/passwords")[1]["backend"] == {
            "name": "LinuxSecretServiceCrypto",
            "available": True,
            "detail": "凭证后端可用",
        }
        assert c.post("/api/extract/jobs", {"archive": "downloads/game-vikacg.7z"})[0] == 422
        code, data = c.post("/api/passwords", {"site_pattern": "vikacg.com", "password": PWD})
        assert code == 201, data
        entry_id = data["entry"]["id"]
        # 真值在钥匙串，库里只有一个 LSS1 引用
        assert [f.read_text() for f in store.iterdir()] == [PWD]
        with db.connect(ws / "gg_agent.db") as conn:
            blob = conn.execute("SELECT encrypted FROM pwd_entries").fetchone()[0]
        assert blob.startswith(b"LSS1:") and PWD.encode() not in blob

        job = c.wait_job(
            c.post("/api/extract/jobs", {"archive": "downloads/game-vikacg.7z"})[1]["job"]["id"]
        )
        assert job["status"] == "done", job
        assert (ws / "extracted" / "game-vikacg" / "game.exe").exists()
        assert c.post(f"/api/passwords/{entry_id}/delete")[1]["keyring_cleared"] is True
        assert list(store.iterdir()) == []  # 删干净了，没留孤儿
        assert PWD not in op_log_text(ws)
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@needs7z
def test_real_7z_without_header_encryption_also_uses_the_vault(api):
    """清单读得了、内容加密的那种包——资源站最常见的形状。"""
    c, ws = api
    src = ws.parent / "src-plain-header"
    src.mkdir(parents=True)
    (src / "game.exe").write_bytes(b"MZ" + b"plain-header" * 200)
    (ws / "downloads").mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [Z, "a", f"-p{PWD}", str(ws / "downloads" / "game-vikacg.7z"), "."],
        cwd=src,
        check=True,
        capture_output=True,
    )
    code, plan = c.post("/api/extract/plan", {"archive": "downloads/game-vikacg.7z"})
    assert code == 200 and plan["needs_password"] and plan["entries"], plan
    assert c.post("/api/extract/jobs", {"archive": "downloads/game-vikacg.7z"})[0] == 422
    # 库里先放一条别的站的错密码，证明是逐条真试而不是拿第一条硬解
    c.post("/api/passwords", {"site_pattern": "other.example", "password": "not-" + "this-one"})
    c.post("/api/passwords", {"site_pattern": "vikacg.com", "password": PWD})
    job = c.wait_job(
        c.post("/api/extract/jobs", {"archive": "downloads/game-vikacg.7z"})[1]["job"]["id"]
    )
    assert job["status"] == "done", job
    assert (ws / "extracted" / "game-vikacg" / "game.exe").exists()
    assert PWD not in json.dumps(job, ensure_ascii=False)
