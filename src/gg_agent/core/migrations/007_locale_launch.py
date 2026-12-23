"""迁移 007：每游戏转区启动记忆（issue #35 二期）。

每个游戏记住区域、时区、是否管理员、上次用的工具与成功方案，
一键启动不用每次重选。game_key 是四区相对路径（games/<名>），
与侧车 API 的路径口径一致；游戏被挪走后旧记忆自然失效，不误套
到别的游戏上。args 是游戏启动参数（非敏感），不存任何凭证。
"""

import sqlite3

VERSION = 7


def apply(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS launch_profiles (
            game_key     TEXT PRIMARY KEY,  -- 四区相对路径，如 games/my-game
            mode         TEXT,              -- auto/direct/locale
            variant      TEXT,              -- raw/patched_cht/patched_chs/patched/unknown
            region       TEXT,              -- ja-JP/zh-TW/zh-CN/ko-KR
            timezone     TEXT,              -- Windows 时区名，如 Tokyo Standard Time
            tool         TEXT,              -- 用户指定优先工具 le/lr/ntleas
            profile_guid TEXT,              -- LE/LR profile GUID（用户自己配置里的）
            args_json    TEXT,              -- 游戏启动参数 JSON 列表
            run_as_admin INTEGER NOT NULL DEFAULT 0,
            exe          TEXT,              -- 游戏内相对主程序路径
            last_tool    TEXT,              -- 上次实际用的工具
            last_outcome TEXT,              -- success/failure
            updated_at   TEXT
        )
        """
    )
