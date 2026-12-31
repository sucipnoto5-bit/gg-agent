"""直启游戏的时长记账（#184）。

正常退出以子进程结束时间结算；侧车意外退出后只计到最后一次心跳。
启动器可能另起游戏进程，不能把启动器的存活时间算成游玩时长。
"""

import logging
import sqlite3
import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from gg_agent.core import db

POLL_SECONDS = 15.0
MAX_SESSION_SECONDS = 12 * 3600

# 与会话行一起在 db.connect 的进程内锁下读写。同一游戏多开只计一份，
# 最后一个实例退出才结算；不同工作区可能有相同的行号。
_active: dict[tuple[Path, str], tuple[int, set[subprocess.Popen]]] = {}
_log = logging.getLogger(__name__)


def timestamp() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _finish(conn: sqlite3.Connection, sid: int, start: str, end: str) -> None:
    duration = datetime.fromisoformat(end) - datetime.fromisoformat(start)
    seconds = max(0, min(int(duration.total_seconds()), MAX_SESSION_SECONDS))
    conn.execute(
        "UPDATE playtime_sessions SET ended_at=?, seconds=? WHERE id=? AND ended_at IS NULL",
        (end, seconds, sid),
    )


def open_session(conn: sqlite3.Connection, game_path: str, started_at: str | None = None) -> int:
    """仅收尾同游戏遗留的会话；仍有实例在运行时由 watch 复用原会话。"""
    rows = conn.execute(
        "SELECT * FROM playtime_sessions WHERE game_path=? AND ended_at IS NULL",
        (game_path,),
    ).fetchall()
    for row in rows:
        _finish(conn, row["id"], row["started_at"], row["last_seen"])
    now = timestamp()
    cur = conn.execute(
        "INSERT INTO playtime_sessions(game_path, started_at, last_seen) VALUES(?,?,?)",
        (game_path, started_at or now, now),
    )
    return int(cur.lastrowid)


def touch(conn: sqlite3.Connection, session_id: int) -> None:
    """探活心跳：推进 last_seen 的同时写入 seconds——游戏列表 SUM(seconds)
    才能反映玩的过程（不然界面上的「累计游玩」要等退出才出现）。"""
    ts = timestamp()
    row = conn.execute(
        "SELECT started_at FROM playtime_sessions WHERE id=? AND ended_at IS NULL",
        (session_id,),
    ).fetchone()
    if row is None:
        return
    duration = datetime.fromisoformat(ts) - datetime.fromisoformat(row["started_at"])
    seconds = max(0, min(int(duration.total_seconds()), MAX_SESSION_SECONDS))
    conn.execute(
        "UPDATE playtime_sessions SET last_seen=?, seconds=? WHERE id=? AND ended_at IS NULL",
        (ts, seconds, session_id),
    )


def close_session(conn: sqlite3.Connection, session_id: int) -> None:
    row = conn.execute(
        "SELECT started_at FROM playtime_sessions WHERE id=? AND ended_at IS NULL",
        (session_id,),
    ).fetchone()
    if row is not None:
        _finish(conn, session_id, row["started_at"], timestamp())


def reconcile(conn: sqlite3.Connection, db_path: Path) -> int:
    """只在启动或切到工作区时对账，跳过本进程仍在跟踪的游戏。"""
    count = 0
    for row in conn.execute("SELECT * FROM playtime_sessions WHERE ended_at IS NULL").fetchall():
        active = _active.get((db_path, row["game_path"]))
        if active and active[0] == row["id"]:
            continue
        _finish(conn, row["id"], row["started_at"], row["last_seen"])
        count += 1
    return count


def total_seconds(conn: sqlite3.Connection, game_path: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(seconds),0) FROM playtime_sessions WHERE game_path=?",
        (game_path,),
    ).fetchone()
    return int(row[0])


def watch(
    db_path: Path,
    game_path: str,
    proc: subprocess.Popen,
    *,
    started_at: str | None = None,
    poll: float = POLL_SECONDS,
) -> threading.Thread:
    """等待原始子进程，避免 PID 复用或已退出但未回收的进程被判为存活。"""
    key = (db_path, game_path)

    def run() -> None:
        deadline = time.monotonic() + MAX_SESSION_SECONDS
        try:
            while time.monotonic() < deadline:
                try:
                    proc.wait(timeout=min(poll, max(0, deadline - time.monotonic())))
                    break
                except subprocess.TimeoutExpired:
                    pass
                try:
                    with db.connect(db_path) as conn:
                        touch(conn, sid)
                        conn.commit()
                except sqlite3.Error:
                    _log.warning("游玩心跳写入失败，下次心跳重试", exc_info=True)
        finally:
            with db.connect(db_path) as conn:
                processes.discard(proc)
                if not processes:
                    _active.pop(key, None)
                    close_session(conn, sid)
                else:
                    touch(conn, sid)
                conn.commit()

    thread = threading.Thread(target=run, name="playtime-watch", daemon=True)
    with db.connect(db_path) as conn:
        if key not in _active:
            sid = open_session(conn, game_path, started_at)
            conn.commit()
            _active[key] = (sid, set())
        sid, processes = _active[key]
        processes.add(proc)
        try:
            thread.start()
        except RuntimeError:
            processes.discard(proc)
            if not processes:
                _active.pop(key, None)
                close_session(conn, sid)
                conn.commit()
            raise
    return thread
