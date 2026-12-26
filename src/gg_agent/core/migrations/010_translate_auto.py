"""迁移 010：自动中文化编排结论落库（issue #103）。

translate_auto 一游戏一行：game_name 主键即查询路径，
status 记 matched/not_found/ambiguous/degraded/rate_limited，
cn/route/detail 记判定结论与所选路线（builtin/luna_ws）。
写入走 server 侧 _persist_auto_enable 的 UPSERT，读侧暂无端点。
"""

import sqlite3

VERSION = 10


def apply(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS translate_auto (
            game_name   TEXT PRIMARY KEY,
            vndb_id     TEXT NOT NULL DEFAULT '',
            status      TEXT NOT NULL,
            cn          INTEGER NOT NULL DEFAULT 0,
            route       TEXT NOT NULL DEFAULT '',
            detail      TEXT NOT NULL DEFAULT '',
            updated_at  TEXT DEFAULT (datetime('now'))
        )
        """
    )
