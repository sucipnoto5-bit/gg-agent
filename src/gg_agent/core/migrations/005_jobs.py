"""迁移 005：jobs 任务历史（issue #57）。

以前任务表只在侧车进程内存里，重启即空。现在落 SQLite：状态、进度、
结果、错误、重试来源都持久化，GET /api/jobs 可筛选分页，重启后历史还在。

params_json 只存重试需要的非敏感参数（四区相对路径、直链 URL、部署名）。
密码和提取码绝不进这张表（红线7）：password_required 的任务重试时由
调用方在请求里重新带密码；网盘分享文案含提取码，同样不落库，那类任务
重试要重新贴文案。result/error 是给 GUI 看的快照，不含密码（服务端
构造时就不放，见 server.py 模块头）。
"""

import sqlite3

VERSION = 5


def apply(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS jobs (
            id               TEXT PRIMARY KEY,
            kind             TEXT NOT NULL,   -- extract/download/openlist
            label            TEXT NOT NULL,
            status           TEXT NOT NULL,   -- queued/running/done/failed/cancelled
            progress         REAL,
            message          TEXT NOT NULL DEFAULT '',
            result_json      TEXT,
            error_json       TEXT,
            params_json      TEXT,
            retry_of         TEXT,
            cancel_requested INTEGER NOT NULL DEFAULT 0,
            created_at       REAL NOT NULL,
            updated_at       REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_kind ON jobs(kind, created_at DESC)")
