"""迁移 002：op_log 补 operation_id（断点续跑关联 started/success）。"""

import sqlite3

VERSION = 2


def apply(conn: sqlite3.Connection) -> None:
    cols = [r[1] for r in conn.execute("PRAGMA table_info(op_log)")]
    if "operation_id" not in cols:
        conn.execute("ALTER TABLE op_log ADD COLUMN operation_id TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_oplog_op ON op_log(operation_id)")
