"""迁移 012：Ren'Py 整包机翻流水线进度（issue #240 T1）。

translate_pipeline_runs 一条流水线一行：run_id 由（游戏路径, 模板语言,
目标语言）决定，同游戏同目标重开即续翻同一行；status 记 running/
completed/failed/cancelled/interrupted/rolled_back，计数器逐批推进，
重启对账把上个进程留下的 running 标成 interrupted。
translate_pipeline_units 存逐条译文：ok=1 才算完成，重跑只补 ok=0 或
缺失的条目，绝不重复翻已完成的。
"""

import sqlite3

VERSION = 12


def apply(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS translate_pipeline_runs (run_id TEXT PRIMARY KEY"
        ", game_path TEXT NOT NULL, game_name TEXT NOT NULL DEFAULT ''"
        ", template TEXT NOT NULL, target TEXT NOT NULL, backend TEXT NOT NULL DEFAULT ''"
        ", status TEXT NOT NULL DEFAULT 'running', stage TEXT NOT NULL DEFAULT 'scan'"
        ", total INTEGER NOT NULL DEFAULT 0, translated INTEGER NOT NULL DEFAULT 0"
        ", failed INTEGER NOT NULL DEFAULT 0, patch TEXT NOT NULL DEFAULT ''"
        ", backup_path TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT ''"
        ", updated_at TEXT DEFAULT (datetime('now')))"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS translate_pipeline_units (run_id TEXT NOT NULL"
        ", unit_id TEXT NOT NULL, source TEXT NOT NULL DEFAULT ''"
        ", speaker TEXT NOT NULL DEFAULT '', translation TEXT NOT NULL DEFAULT ''"
        ", ok INTEGER NOT NULL DEFAULT 1, error TEXT NOT NULL DEFAULT ''"
        ", updated_at TEXT DEFAULT (datetime('now'))"
        ", PRIMARY KEY (run_id, unit_id))"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pipeline_runs_updated"
        " ON translate_pipeline_runs(updated_at)"
    )
