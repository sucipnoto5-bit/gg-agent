"""迁移 009：内置翻译层（issue #36）。

translate_backends 一后端一行：kind 唯一，encrypted_key 存
core.crypto 密文（DPAPI/Secret Service），绝不存明文，接口只写不读。
translate_cache 原文哈希缓存；translate_glossary 术语表。
"""

import sqlite3

VERSION = 9


def apply(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS translate_backends (
            kind          TEXT PRIMARY KEY,
            enabled       INTEGER NOT NULL DEFAULT 0,
            base_url      TEXT NOT NULL DEFAULT '',
            model         TEXT NOT NULL DEFAULT '',
            encrypted_key BLOB,
            priority      INTEGER NOT NULL DEFAULT 100,
            updated_at    TEXT DEFAULT (datetime('now'))
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS translate_cache (
            cache_key   TEXT PRIMARY KEY,
            source_lang TEXT NOT NULL,
            target_lang TEXT NOT NULL,
            backend     TEXT NOT NULL,
            src_text    TEXT NOT NULL,
            tgt_text    TEXT NOT NULL,
            created_at  TEXT DEFAULT (datetime('now'))
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS translate_glossary (
            src_term TEXT PRIMARY KEY,
            tgt_term TEXT NOT NULL,
            note     TEXT,
            updated_at TEXT DEFAULT (datetime('now'))
        )
        """
    )
