"""迁移 007：存档多位置（issue #35 存档段）。

installed_games.save_path 是单值，装不下 Ren'Py 双写（game/saves +
%APPDATA%\\RenPy\\<save_dir>）、VirtualStore 影子份、Documents/AppData
这类多位置形态。新增 save_locations 一游戏多行：path + kind（形态）+
source（scan/probe/manual 来源），旧 save_path 回填一行并继续保留作
兼容字段（列表/旧前端仍读它），新代码以本表为准。
"""

import sqlite3

VERSION = 7


def apply(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS save_locations (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            game_id    INTEGER NOT NULL REFERENCES installed_games(id) ON DELETE CASCADE,
            path       TEXT NOT NULL,
            kind       TEXT NOT NULL DEFAULT 'manual',
            -- in_game/documents/appdata_roaming/appdata_local/locallow/
            -- virtualstore/renpy_appdata/manual
            source     TEXT NOT NULL DEFAULT 'manual',  -- scan/probe/manual
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(game_id, path)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_save_locations_game ON save_locations(game_id)")
    # 旧单值回填：来源记 scan（多半是扫描登记的），已在表里的不重复。
    conn.execute(
        "INSERT OR IGNORE INTO save_locations(game_id, path, kind, source) "
        "SELECT id, save_path, 'in_game', 'scan' FROM installed_games "
        "WHERE save_path IS NOT NULL AND save_path <> ''"
    )
