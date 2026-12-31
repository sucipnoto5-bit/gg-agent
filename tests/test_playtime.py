"""时长记账单元（issue #184）：会话开关、对账、聚合、探活线程。"""

import subprocess
import threading

import pytest

from gg_agent.agent.tools import Workspace
from gg_agent.core import db, playtime
from gg_agent.server import SidecarApp

T0 = "2026-12-29T10:00:00+00:00"
T90 = "2026-12-29T11:30:00+00:00"
T20 = "2026-12-29T10:20:00+00:00"


@pytest.fixture()
def conn(tmp_path):
    with db.connect(tmp_path / "ws.db") as c:
        yield c


def test_open_close_seconds(conn, monkeypatch):
    clock = iter([T0, T90])
    monkeypatch.setattr(playtime, "timestamp", lambda: next(clock))
    sid = playtime.open_session(conn, "games/a")
    conn.commit()
    # 未收尾不计入累计
    assert playtime.total_seconds(conn, "games/a") == 0
    playtime.close_session(conn, sid)
    conn.commit()
    assert playtime.total_seconds(conn, "games/a") == 5400


def test_touch_writes_inflight_seconds(conn, monkeypatch):
    """探活心跳同步写 seconds：游戏列表的累计游玩在玩的过程中就会走。"""
    monkeypatch.setattr(playtime, "timestamp", lambda: T0)
    sid = playtime.open_session(conn, "games/a")
    conn.commit()
    monkeypatch.setattr(playtime, "timestamp", lambda: T20)
    playtime.touch(conn, sid)
    conn.commit()
    # 此前 seconds 到关闭才落，界面要等退出才动——真实计时验证抓的缺陷
    assert playtime.total_seconds(conn, "games/a") == 1200
    row = conn.execute(
        "SELECT seconds, ended_at FROM playtime_sessions WHERE id=?", (sid,)
    ).fetchone()
    assert row["seconds"] == 1200 and row["ended_at"] is None


def test_reconcile_closes_open_sessions_with_estimated_seconds(conn, monkeypatch, tmp_path):
    clock = iter([T0])
    monkeypatch.setattr(playtime, "timestamp", lambda: next(clock))
    sid = playtime.open_session(conn, "games/a")
    conn.commit()
    monkeypatch.setattr(playtime, "timestamp", lambda: T20)
    playtime.touch(conn, sid)  # 最后一次确认在 10:20
    conn.commit()
    # 模拟侧车重启：对账把开放会话按 last_seen - started_at 收尾（估 20 分钟）
    assert playtime.reconcile(conn, tmp_path / "ws.db") == 1
    conn.commit()
    assert playtime.total_seconds(conn, "games/a") == 1200
    row = conn.execute("SELECT ended_at FROM playtime_sessions WHERE id=?", (sid,)).fetchone()
    assert row["ended_at"] == T20  # ended_at = 最后确认点，不是收尾时刻


def test_open_session_reconciles_same_game_first(conn, monkeypatch):
    monkeypatch.setattr(playtime, "timestamp", lambda: T0)
    playtime.open_session(conn, "games/a")
    conn.commit()
    monkeypatch.setattr(playtime, "timestamp", lambda: T20)
    playtime.touch(conn, 1)
    conn.commit()
    playtime.open_session(conn, "games/a")  # 第二次启动：先对账旧行再开新行
    conn.commit()
    open_rows = conn.execute(
        "SELECT COUNT(*) AS n FROM playtime_sessions WHERE ended_at IS NULL"
    ).fetchone()
    assert open_rows["n"] == 1
    assert playtime.total_seconds(conn, "games/a") == 1200


def test_refresh_does_not_stop_playing(tmp_path, monkeypatch):
    app = SidecarApp(Workspace(tmp_path), pan_cmd=[])
    monkeypatch.setattr(playtime, "timestamp", lambda: T0)
    with db.connect(app.ws.db_path) as c:
        sid = playtime.open_session(c, "games/a")
        c.commit()
    app.games()
    app.games()
    monkeypatch.setattr(playtime, "timestamp", lambda: T90)
    with db.connect(app.ws.db_path) as c:
        playtime.close_session(c, sid)
        assert playtime.total_seconds(c, "games/a") == 5400


def test_open_another_game_keeps_first_running(conn, monkeypatch):
    monkeypatch.setattr(playtime, "timestamp", lambda: T0)
    first = playtime.open_session(conn, "games/a")
    monkeypatch.setattr(playtime, "timestamp", lambda: T20)
    second = playtime.open_session(conn, "games/b")
    monkeypatch.setattr(playtime, "timestamp", lambda: T90)
    playtime.close_session(conn, first)
    playtime.close_session(conn, second)
    assert playtime.total_seconds(conn, "games/a") == 5400
    assert playtime.total_seconds(conn, "games/b") == 4200


def test_restart_closes_only_once_at_last_heartbeat(tmp_path, monkeypatch):
    ws = Workspace(tmp_path)
    monkeypatch.setattr(playtime, "timestamp", lambda: T0)
    with db.connect(ws.db_path) as c:
        sid = playtime.open_session(c, "games/a")
        monkeypatch.setattr(playtime, "timestamp", lambda: T20)
        playtime.touch(c, sid)
        c.commit()
    db.close_connections(ws.db_path)
    monkeypatch.setattr(playtime, "timestamp", lambda: T90)
    for _ in range(2):
        SidecarApp(ws, pan_cmd=[])
        with db.connect(ws.db_path) as c:
            assert playtime.total_seconds(c, "games/a") == 1200


class GameProcess:
    def __init__(self, pid):
        self.pid = pid
        self.exited = threading.Event()

    def wait(self, timeout):
        if not self.exited.wait(timeout):
            raise subprocess.TimeoutExpired("game", timeout)
        return 0


def test_watch_counts_overlapping_instances_once(tmp_path, monkeypatch):
    ws = Workspace(tmp_path)
    monkeypatch.setattr(playtime, "timestamp", lambda: T0)
    first, second = GameProcess(101), GameProcess(102)
    t1 = playtime.watch(ws.db_path, "games/a", first)
    t2 = playtime.watch(ws.db_path, "games/a", second)
    try:
        monkeypatch.setattr(playtime, "timestamp", lambda: T20)
        first.exited.set()
        t1.join(timeout=5)
        assert not t1.is_alive()
        SidecarApp(ws, pan_cmd=[]).games()
        with db.connect(ws.db_path) as c:
            # 刷新不结算：会话还开着；已玩的 20 分钟实时可见（in-flight seconds）
            assert playtime.total_seconds(c, "games/a") == 1200
            assert (
                c.execute("SELECT 1 FROM playtime_sessions WHERE ended_at IS NULL").fetchone()
                is not None
            )
        monkeypatch.setattr(playtime, "timestamp", lambda: T90)
    finally:
        first.exited.set()
        second.exited.set()
        t2.join(timeout=5)
    assert not t2.is_alive()
    with db.connect(ws.db_path) as c:
        assert playtime.total_seconds(c, "games/a") == 5400


def test_workspace_switch_keeps_original_db(tmp_path, monkeypatch):
    ws = Workspace(tmp_path / "a")
    app = SidecarApp(ws, pan_cmd=[])
    monkeypatch.setattr(playtime, "timestamp", lambda: T0)
    proc = GameProcess(103)
    (tmp_path / "b").mkdir()
    thread = playtime.watch(ws.db_path, "games/a", proc)
    try:
        app.open_workspace({"path": str(tmp_path / "b")})
        with db.connect(app.ws.db_path) as c:
            playtime.open_session(c, "games/a")
            c.commit()
        monkeypatch.setattr(playtime, "timestamp", lambda: T20)
    finally:
        proc.exited.set()
        thread.join(timeout=5)
    assert not thread.is_alive()
    with db.connect(ws.db_path) as c:
        assert playtime.total_seconds(c, "games/a") == 1200
    with db.connect(app.ws.db_path) as c:
        assert playtime.total_seconds(c, "games/a") == 0
