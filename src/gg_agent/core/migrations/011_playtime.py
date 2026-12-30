"""迁移 011：游戏时长会话表（issue #184）。

playtime_sessions 一行 = 一次游玩会话：真启动成功时开一行（ended_at
NULL），探活线程定期推进 last_seen，进程退出或侧车重启对账收尾并写
seconds（秒）。game_path 存工作区相对路径，与 installed_games 的存法
一致，工作区搬家后仍能聚合。
"""

import sqlite3

VERSION = 11


def apply(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS playtime_sessions (id INTEGER PRIMARY KEY AUTOINCREMENT)"
    )
    cols = {r[1] for r in conn.execute("PRAGMA table_info(playtime_sessions)")}
    if "game_path" not in cols:
        conn.execute("ALTER TABLE playtime_sessions ADD COLUMN game_path TEXT NOT NULL")
    if "started_at" not in cols:
        conn.execute("ALTER TABLE playtime_sessions ADD COLUMN started_at TEXT NOT NULL")
    if "last_seen" not in cols:
        conn.execute("ALTER TABLE playtime_sessions ADD COLUMN last_seen TEXT NOT NULL")
    if "ended_at" not in cols:
        conn.execute("ALTER TABLE playtime_sessions ADD COLUMN ended_at TEXT")
    if "seconds" not in cols:
        conn.execute("ALTER TABLE playtime_sessions ADD COLUMN seconds INTEGER")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_playtime_game ON playtime_sessions(game_path)")
