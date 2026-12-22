"""NetDiskDriver 统一接口（三路同接口）+ 任务状态机。"""

from __future__ import annotations

import sqlite3
import time
import uuid
from dataclasses import dataclass
from typing import Protocol

USER_NOTICE = "只登自己的账号、下自己有权利的文件，速度取决于自己的会员。"


@dataclass
class Share:
    provider: str
    id: str
    url: str
    pwd: str = ""


class NetDiskDriver(Protocol):
    name: str

    def detect(self, text: str) -> list[Share]: ...
    def download(self, share: Share, save_dir: str) -> str: ...


TRANSITIONS = {
    "queued": {"downloading", "failed", "cancelled"},
    "downloading": {"done", "failed", "queued", "cancelled"},
    "failed": {"queued"},
    "cancelled": {"queued"},  # 重试复用同一任务行，.part 续传接着下
    "done": set(),
}


class TaskQueue:
    """SQLite 下载任务队列，状态机校验转移。"""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def add(self, source: str, dest: str, provider: str = "direct") -> str:
        tid = uuid.uuid4().hex[:12]
        self.conn.execute(
            "INSERT INTO download_tasks(id,provider,source,dest,status,created_at) "
            "VALUES (?,?,?,?,?,?)",
            (tid, provider, source, dest, "queued", time.time()),
        )
        self.conn.commit()
        return tid

    def transition(self, tid: str, status: str, detail: str = "") -> None:
        row = self.conn.execute("SELECT status FROM download_tasks WHERE id=?", (tid,)).fetchone()
        if row is None:
            raise KeyError(tid)
        if status not in TRANSITIONS[row[0]]:
            raise ValueError(f"非法转移 {row[0]} -> {status}")
        self.conn.execute(
            "UPDATE download_tasks SET status=?,detail=? WHERE id=?", (status, detail, tid)
        )
        self.conn.commit()

    def get(self, tid: str) -> dict:
        row = self.conn.execute("SELECT * FROM download_tasks WHERE id=?", (tid,)).fetchone()
        return dict(row)

    def list(self, limit: int = 100) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM download_tasks ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]
