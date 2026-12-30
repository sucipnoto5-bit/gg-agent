"""游戏时长记账（issue #184）。

会话口径：真启动成功才开一行（ended_at NULL）；探活线程每 15 秒推进
last_seen，进程退出收尾秒数 = last_seen - started_at；侧车重启对账把
遗留开放会话按同一公式收尾（估算值）——异常退出不丢已确认时长。探活
失灵有 12 小时兜底上限，防线程失灵把会话永远开着。

没有 psutil 依赖。探活 POSIX 走 os.kill(pid, 0)；Windows 必须走
OpenProcess + GetExitCodeProcess——Windows 上 os.kill 对非 CTRL 信号
是 TerminateProcess，传 0 会把游戏真杀掉。
"""

import ctypes
import os
import sqlite3
import threading
from datetime import UTC, datetime

POLL_SECONDS = 15.0
MAX_SESSION_SECONDS = 12 * 3600


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _parse(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp)


def pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        STILL_ACTIVE = 0x103
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # 进程在，只是没权限发信号
    return True


def open_session(conn: sqlite3.Connection, game_path: str) -> int:
    """开新会话；遗留的开放会话先对账收尾，绝不开两行。"""
    reconcile(conn)
    now = _now()
    cur = conn.execute(
        "INSERT INTO playtime_sessions(game_path, started_at, last_seen) VALUES(?,?,?)",
        (game_path, now, now),
    )
    return int(cur.lastrowid)


def touch(conn: sqlite3.Connection, session_id: int) -> None:
    conn.execute(
        "UPDATE playtime_sessions SET last_seen=? WHERE id=? AND ended_at IS NULL",
        (_now(), session_id),
    )


def close_session(conn: sqlite3.Connection, session_id: int) -> None:
    row = conn.execute(
        "SELECT started_at FROM playtime_sessions WHERE id=? AND ended_at IS NULL",
        (session_id,),
    ).fetchone()
    if row is None:
        return
    now = _now()
    seconds = max(
        min(int((_parse(now) - _parse(row["started_at"])).total_seconds()), MAX_SESSION_SECONDS),
        0,
    )
    conn.execute(
        "UPDATE playtime_sessions SET ended_at=?, seconds=? WHERE id=? AND ended_at IS NULL",
        (now, seconds, session_id),
    )


def reconcile(conn: sqlite3.Connection) -> int:
    """把开放会话按 last_seen - started_at 收尾（估算值），返回收尾条数。"""
    rows = conn.execute(
        "SELECT id, started_at, last_seen FROM playtime_sessions WHERE ended_at IS NULL"
    ).fetchall()
    for row in rows:
        seconds = max(
            min(
                int((_parse(row["last_seen"]) - _parse(row["started_at"])).total_seconds()),
                MAX_SESSION_SECONDS,
            ),
            0,
        )
        conn.execute(
            "UPDATE playtime_sessions SET ended_at=?, seconds=? WHERE id=? AND ended_at IS NULL",
            (row["last_seen"], seconds, row["id"]),
        )
    return len(rows)


def total_seconds(conn: sqlite3.Connection, game_path: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(seconds),0) FROM playtime_sessions WHERE game_path=?",
        (game_path,),
    ).fetchone()
    return int(row[0])


def watch(
    session_id: int,
    conn_factory,
    pid: int | None = None,
    *,
    poll: float = POLL_SECONDS,
    alive=pid_alive,
    cap: float = MAX_SESSION_SECONDS,
) -> threading.Thread:
    """探活线程（daemon）：每 poll 秒推进 last_seen，进程退出或到兜底
    上限就收尾。alive 可注入（测试用）。"""
    stop = threading.Event()

    def run() -> None:
        elapsed = 0.0
        while not stop.wait(poll):
            elapsed += poll
            if not alive(pid) or elapsed >= cap:
                with conn_factory() as conn:
                    close_session(conn, session_id)
                    conn.commit()
                return
            with conn_factory() as conn:
                touch(conn, session_id)
                conn.commit()

    t = threading.Thread(target=run, name="playtime-watch", daemon=True)
    t.start()
    return t
