"""迁移 005：installed_games 补游戏资料与手选封面列（issue #58）。

只加可空列：maker/title/release_date/tags(JSON 文本)/memo/cover_path。
cover_path 存工作区相对路径（四区文件或 .covers/ 上传件），不存绝对
路径，工作区搬家后仍能解析。资料只存本机库，不联网抓取。
"""

import sqlite3

VERSION = 5

_COLUMNS = {
    "maker": "TEXT",
    "title": "TEXT",
    "release_date": "TEXT",
    "tags": "TEXT",
    "memo": "TEXT",
    "cover_path": "TEXT",
}


def apply(conn: sqlite3.Connection) -> None:
    cols = [r[1] for r in conn.execute("PRAGMA table_info(installed_games)")]
    if not cols:
        return
    for name, kind in _COLUMNS.items():
        if name not in cols:
            conn.execute(f"ALTER TABLE installed_games ADD COLUMN {name} {kind}")
