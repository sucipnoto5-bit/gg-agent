"""红线测试（SAFETY）：回滚、隔离区复原、网络盘拒绝回收站、穿越/炸弹拦截。"""

import hashlib
import threading
import urllib.error
import urllib.request

import pytest

from gg_agent.core import db, safety


def test_guarded_write_and_rollback(tmp_path):
    f = tmp_path / "save.dat"
    f.write_bytes(b"original")
    bak = safety.guarded_write(f, b"new data", tmp_path / "bak")
    assert f.read_bytes() == b"new data" and bak is not None
    safety.rollback(bak)
    assert f.read_bytes() == b"original"


def test_bad_checksum_keeps_original(tmp_path):
    f = tmp_path / "save.dat"
    f.write_bytes(b"original")
    with pytest.raises(safety.SafetyError):
        safety.guarded_write(
            f, b"evil", tmp_path / "bak", expected_sha256=hashlib.sha256(b"other").hexdigest()
        )
    assert f.read_bytes() == b"original"


def test_recycle_quarantine_restore(tmp_path):
    f = tmp_path / "game" / "junk.txt"
    f.parent.mkdir()
    f.write_text("ad")
    r = safety.recycle(f, tmp_path / "q")
    assert not f.exists() and r.location.exists()
    safety.restore(r)
    assert f.read_text() == "ad"


@pytest.mark.parametrize("kind", ["network", "removable", "unknown"])
def test_network_drive_never_recycle_bin(tmp_path, kind):
    f = tmp_path / "big.iso"
    f.write_bytes(b"x" * 10)
    r = safety.recycle(f, tmp_path / "q", kind=kind)
    assert r.method == "quarantine" and r.location.exists()


def test_archive_validation():
    safety.validate_archive_entries([("a/b.txt", 10, False)], max_total_bytes=100)
    for bad in [
        ("../evil", 1, False),
        ("/abs", 1, False),
        ("C:/x", 1, False),
        ("link", 1, True),
        ("big", 10**9, False),
    ]:
        with pytest.raises(safety.SafetyError):
            safety.validate_archive_entries([bad], max_total_bytes=1000)


def test_migration_operation_id(tmp_path):
    with db.connect(tmp_path / "t.db") as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(op_log)")]
        assert "operation_id" in cols
        assert db.get_schema_version(conn) >= 2
        db.log_op(conn, "core", "x", status="started", operation_id="op1")
        db.log_op(conn, "core", "x", status="success", operation_id="op1")
        n = conn.execute("SELECT COUNT(*) FROM op_log WHERE operation_id='op1'").fetchone()[0]
        assert n == 2


def test_sidecar_health_and_token():
    from gg_agent.server import make_server

    server, token = make_server()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    req = urllib.request.Request(f"http://127.0.0.1:{port}/health", headers={"X-GG-Token": token})
    import json

    with urllib.request.urlopen(req, timeout=5) as r:
        assert json.load(r)["ok"] is True
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5)
    server.shutdown()


def test_redact():
    assert safety.redact("pwd=hunter2 ok", ["hunter2"]) == "pwd=*** ok"
