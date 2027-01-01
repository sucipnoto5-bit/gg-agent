"""迁移 013：翻译质量线（#240 E 线）。

translate_pipeline_runs.warnings：质量警告条数（术语漏翻/占位符缺失），
如实进 status 与 SSE 快照；translate_pipeline_units.warning：单条警告
文本（ok=1 也可带警告，比如术语没按固定译法落地）。
translate_chain_config：单行配置——主后端连续多少批拒答/失败后切下一个
（refusal_threshold）、占位符校验失败要不要单条重试（retry_invalid）。
加列前查 PRAGMA table_info：库结构已是最新但 schema_version 被重置时
（测试模拟旧库）重跑迁移不炸。
"""

import sqlite3

VERSION = 13


def apply(conn: sqlite3.Connection) -> None:
    run_cols = [r[1] for r in conn.execute("PRAGMA table_info(translate_pipeline_runs)")]
    if run_cols and "warnings" not in run_cols:
        conn.execute(
            "ALTER TABLE translate_pipeline_runs ADD COLUMN warnings INTEGER NOT NULL DEFAULT 0"
        )
    unit_cols = [r[1] for r in conn.execute("PRAGMA table_info(translate_pipeline_units)")]
    if unit_cols and "warning" not in unit_cols:
        conn.execute(
            "ALTER TABLE translate_pipeline_units ADD COLUMN warning TEXT NOT NULL DEFAULT ''"
        )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS translate_chain_config (id INTEGER PRIMARY KEY CHECK(id=1)"
        ", refusal_threshold INTEGER NOT NULL DEFAULT 3"
        ", retry_invalid INTEGER NOT NULL DEFAULT 0"
        ", updated_at TEXT DEFAULT (datetime('now')))"
    )
    conn.execute(
        "INSERT OR IGNORE INTO translate_chain_config(id,refusal_threshold,retry_invalid)"
        " VALUES(1,3,0)"
    )
