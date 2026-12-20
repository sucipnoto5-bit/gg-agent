"""迁移 003：download_tasks 任务队列。"""

import sqlite3

VERSION = 3


def apply(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS download_tasks (id TEXT PRIMARY KEY, provider TEXT, "
        "source TEXT, dest TEXT, status TEXT, detail TEXT DEFAULT '', created_at REAL)"
    )
