"""时长记账单元（issue #184）：会话开关、对账、聚合、探活线程。"""

import os

import pytest

from gg_agent.core import db, playtime

T0 = "2026-12-29T10:00:00+00:00"
T90 = "2026-12-29T11:30:00+00:00"
T20 = "2026-12-29T10:20:00+00:00"


@pytest.fixture()
def conn(tmp_path):
    with db.connect(tmp_path / "ws.db") as c:
        yield c


def test_open_close_seconds(conn, monkeypatch):
    clock = iter([T0, T90])
    monkeypatch.setattr(playtime, "_now", lambda: next(clock))
    sid = playtime.open_session(conn, "games/a")
    conn.commit()
    # 未收尾不计入累计
    assert playtime.total_seconds(conn, "games/a") == 0
    playtime.close_session(conn, sid)
    conn.commit()
    assert playtime.total_seconds(conn, "games/a") == 5400


def test_reconcile_closes_open_sessions_with_estimated_seconds(conn, monkeypatch):
    clock = iter([T0])
    monkeypatch.setattr(playtime, "_now", lambda: next(clock))
    sid = playtime.open_session(conn, "games/a")
    conn.commit()
    monkeypatch.setattr(playtime, "_now", lambda: T20)
    playtime.touch(conn, sid)  # 最后一次确认在 10:20
    conn.commit()
    # 模拟侧车重启：对账把开放会话按 last_seen - started_at 收尾（估 20 分钟）
    assert playtime.reconcile(conn) == 1
    conn.commit()
    assert playtime.total_seconds(conn, "games/a") == 1200
    row = conn.execute("SELECT ended_at FROM playtime_sessions WHERE id=?", (sid,)).fetchone()
    assert row["ended_at"] == T20  # ended_at = 最后确认点，不是收尾时刻


def test_open_session_reconciles_same_game_first(conn, monkeypatch):
    monkeypatch.setattr(playtime, "_now", lambda: T0)
    playtime.open_session(conn, "games/a")
    conn.commit()
    monkeypatch.setattr(playtime, "_now", lambda: T20)
    playtime.touch(conn, 1)
    conn.commit()
    playtime.open_session(conn, "games/a")  # 第二次启动：先对账旧行再开新行
    conn.commit()
    open_rows = conn.execute(
        "SELECT COUNT(*) AS n FROM playtime_sessions WHERE ended_at IS NULL"
    ).fetchone()
    assert open_rows["n"] == 1
    assert playtime.total_seconds(conn, "games/a") == 1200


def test_watch_closes_when_process_dies(tmp_path):
    # 探活线程用自己的 db 文件：db.connect 的连接缓存不能跨线程复用
    watch_db = tmp_path / "watch.db"
    with db.connect(watch_db) as c:
        sid = playtime.open_session(c, "games/b")
        c.commit()
    t = playtime.watch(
        sid,
        lambda: db.connect(watch_db),
        12345,
        poll=0.01,
        alive=lambda p: False,
    )
    t.join(timeout=5)
    assert not t.is_alive()
    with db.connect(watch_db) as c:
        row = c.execute(
            "SELECT ended_at, seconds FROM playtime_sessions WHERE id=?", (sid,)
        ).fetchone()
    assert row["ended_at"] is not None
    assert row["seconds"] >= 0


def test_pid_alive_shapes():
    assert playtime.pid_alive(None) is False
    assert playtime.pid_alive(-1) is False
    assert playtime.pid_alive(os.getpid()) is True  # 当前进程必活
    assert playtime.pid_alive(2**31 - 1) is False  # 不存在的 pid
