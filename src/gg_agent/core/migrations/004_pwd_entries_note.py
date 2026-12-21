"""迁移 004：pwd_entries 补 note（GUI 密码库给人认的备注）。

只加一列可空文本：created_at v1 就有了，不重复。密码长度之类的列故意
不加——列表不解密就该真的不知道明文的任何属性，存个长度等于在密文
旁边漏一小块明文信息。
"""

import sqlite3

VERSION = 4


def apply(conn: sqlite3.Connection) -> None:
    cols = [r[1] for r in conn.execute("PRAGMA table_info(pwd_entries)")]
    if cols and "note" not in cols:
        conn.execute("ALTER TABLE pwd_entries ADD COLUMN note TEXT")
