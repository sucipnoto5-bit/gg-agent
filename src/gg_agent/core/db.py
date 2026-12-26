"""GG-Agent SQLite 数据层 (core/db.py)

schema v1 — Day1 交付物。
所有表遵循 git-workflow.md 的安全约定：
- op_log 是 append-only（只 INSERT，不 UPDATE/DELETE 历史行）
- 密码库/凭证相关字段存的是 core.crypto 加密后的密文（DPAPI），绝不存明文
- WAL 模式开启，支持并发读 + 单写

设计参考 ATT 的 6 表 SQLite 思路，但按 GG-Agent 五模块裁剪。
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 1

# ---------------------------------------------------------------------------
# schema v1 DDL
# ---------------------------------------------------------------------------
_SCHEMA_V1 = """
-- 资源库：游戏条目
CREATE TABLE IF NOT EXISTS games (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    title_jp     TEXT NOT NULL,              -- 日文原名
    title_cn     TEXT,                       -- 中文名（可空）
    version       TEXT,                     -- 版本号（如 v1.3.1）
    engine        TEXT,                     -- 引擎（unity/rpgmaker/kirikiri/renpy/...）
    translation_status TEXT DEFAULT 'none', -- none/existing/ai_realtime/ai_writeback
    rating        REAL,                     -- 汉化质量评分（0-5，可空）
    source_url    TEXT,                     -- 资源来源页（元数据，非本体）
    pwd_hint      TEXT,                     -- 密码提示（指向 pwd_entries，不存明文）
    created_at     TEXT DEFAULT (datetime('now')),
    updated_at     TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_games_title ON games(title_jp, title_cn);
CREATE INDEX IF NOT EXISTS idx_games_translation ON games(translation_status);

-- 下载链接：每个游戏可有多条来源链接（多网盘/多源）
CREATE TABLE IF NOT EXISTS download_links (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id     INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    netdisk_type TEXT NOT NULL,        -- quark/baidu/uc/xunlei/115/feimao/direct
    url         TEXT NOT NULL,
    pwd_code    TEXT,                  -- 提取码（指向 pwd_entries 或直接存非敏感提取码）
    health_status TEXT DEFAULT 'unknown', -- unknown/ok/dead/expired
    last_checked  TEXT,
    created_at    TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_links_game ON download_links(game_id);

-- 密码库（本地加密存储；encrypted 字段存 DPAPI 密文，core.crypto 负责加解密）
CREATE TABLE IF NOT EXISTS pwd_entries (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    site_pattern TEXT NOT NULL,       -- 站点/来源模式（如 diamiu.com / vikacg）
    encrypted    BLOB NOT NULL,       -- DPAPI 加密后的密码密文（绝不存明文）
    source       TEXT,                -- 来源（builtin/user/crowd）
    user_confirmed INTEGER DEFAULT 0, -- 用户是否确认过
    created_at    TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_pwd_pattern ON pwd_entries(site_pattern);

-- 已安装游戏库
CREATE TABLE IF NOT EXISTS installed_games (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    path        TEXT NOT NULL UNIQUE,  -- 安装路径（四区中的游戏区）
    version     TEXT,
    size_mb     REAL,
    save_path   TEXT,                -- 存档位置
    translation_status TEXT,
    installed_at  TEXT DEFAULT (datetime('now')),
    last_played   TEXT
);

-- 操作日志（append-only，安全审计核心；只 INSERT 不删改历史）
CREATE TABLE IF NOT EXISTS op_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT DEFAULT (datetime('now')),
    module      TEXT NOT NULL,        -- m1/m2/m3/m4/m5/core/agent
    action      TEXT NOT NULL,        -- download/extract/translate/modify/delete/deploy/...
    target      TEXT,                -- 操作对象（路径/游戏名，脱敏后）
    backup_path  TEXT,               -- 写操作前的备份路径（四步原则的备份步）
    status      TEXT NOT NULL,       -- started/success/failed/rolled_back
    detail      TEXT,                -- 附加信息（错误栈/结果摘要）
    safety_flags TEXT               -- 安全标记（SAFETY 等，逗号分隔）
);
CREATE INDEX IF NOT EXISTS idx_oplog_ts ON op_log(ts);
CREATE INDEX IF NOT EXISTS idx_oplog_module ON op_log(module, action);

-- 翻译项目（Scope->Group->Unit IR，参考 ATT 设计）
CREATE TABLE IF NOT EXISTS translate_projects (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id     INTEGER REFERENCES games(id),
    route        TEXT NOT NULL,       -- A_existing/B_writeback/C_realtime
    engine_detected TEXT,
    status      TEXT DEFAULT 'pending', -- pending/extracting/translating/reviewing/done
    progress    REAL DEFAULT 0,      -- 0-1
    created_at    TEXT DEFAULT (datetime('now'))
);

-- 翻译单元（IR 全序三元组 scope/group/unit）
CREATE TABLE IF NOT EXISTS translate_units (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id  INTEGER NOT NULL REFERENCES translate_projects(id) ON DELETE CASCADE,
    scope         TEXT NOT NULL,     -- 作用域（如场景/章节标识）
    group_ordinal INTEGER NOT NULL,  -- 组序号
    unit_ordinal  INTEGER NOT NULL,  -- 单元序号
    src_text    TEXT NOT NULL,       -- 原文
    tgt_text    TEXT,                -- 译文（可空=未翻）
    review_flags TEXT,                -- 审校标记（json：长度警告/占位符损坏/未翻等）
    UNIQUE(project_id, scope, group_ordinal, unit_ordinal)
);
CREATE INDEX IF NOT EXISTS idx_units_project ON translate_units(project_id, scope);

-- schema 版本表（迁移用）
CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
INSERT OR IGNORE INTO schema_meta(key, value) VALUES('schema_version', :ver);
"""

# 内置密码字典种子（来自汉化项目实测；只存公开资源站密码，非敏感）
_BUILTIN_PWD_HINTS = [
    "diamiu.com",
    "vikacg.com",
    "1dmgame.com",
    "91acg",
    "acgcbk",
]


def init_schema(conn: sqlite3.Connection) -> None:
    """初始化/迁移数据库 schema。幂等，可重复调用。迁移按编号顺序应用。"""
    conn.executescript(_SCHEMA_V1.replace(":ver", str(SCHEMA_VERSION)))
    from gg_agent.core.migrations import apply_all

    apply_all(conn)
    conn.commit()


# 进程内按工作区复用单个连接：避免每个请求反复打开 WAL 共享内存文件，
# 既省掉每次 schema 检查的开销，也消除 Windows 下并发 open WAL 偶发
# "attempt to write a readonly database" 的环境竞态。
_CONN_LOCK = threading.RLock()
_CONNS: dict[str, tuple[sqlite3.Connection, tuple]] = {}


def _db_key(db_path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(str(db_path)))


def _file_identity(db_path: str | Path) -> tuple | None:
    try:
        st = os.stat(db_path)
        return (st.st_dev, st.st_ino)
    except OSError:
        return None


def close_connections(db_path: str | Path | None = None) -> None:
    """关闭缓存连接（工作区删除、切换或测试清理时调用）。"""
    with _CONN_LOCK:
        keys = [_db_key(db_path)] if db_path is not None else list(_CONNS)
        for key in keys:
            conn, _ = _CONNS.pop(key, (None, None))
            if conn is not None:
                with contextlib.suppress(Exception):
                    conn.close()


@contextmanager
def connect(db_path: str | Path):
    """上下文管理器：复用连接 + 必要时初始化 schema。

    用法:
        with connect("gg_agent.db") as conn:
            conn.execute("INSERT ...")
    """
    key = _db_key(db_path)
    with _CONN_LOCK:
        cached = _CONNS.get(key)
        ident = _file_identity(db_path)
        if cached is None or cached[1] != ident or ident is None:
            if cached is not None:
                with contextlib.suppress(Exception):
                    cached[0].close()
                _CONNS.pop(key, None)
            # 所有访问都由 _CONN_LOCK 串行化，允许跨线程复用同一连接
            conn = sqlite3.connect(str(db_path), timeout=15.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            with contextlib.suppress(sqlite3.OperationalError):
                conn.execute("PRAGMA journal_mode=WAL")  # 并发读 + 单写
            conn.execute("PRAGMA foreign_keys=ON")  # 外键约束
            from gg_agent.core.migrations import is_current

            if not is_current(conn):
                init_schema(conn)
            _CONNS[key] = (conn, _file_identity(db_path))
        else:
            conn = cached[0]
        try:
            yield conn
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                conn.rollback()
            raise


def get_schema_version(conn: sqlite3.Connection) -> int:
    """读取当前 schema 版本（迁移判断用）。"""
    row = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
    return int(row["value"]) if row else 0


# ---------------------------------------------------------------------------
# op_log 快捷写入（append-only，所有破坏性操作必须过这里）
# ---------------------------------------------------------------------------
def log_op(
    conn: sqlite3.Connection,
    module: str,
    action: str,
    *,
    target: str | None = None,
    backup_path: str | None = None,
    status: str = "started",
    detail: str | None = None,
    safety_flags: str | None = None,
    operation_id: str | None = None,
) -> int:
    """写一条操作日志（append-only）。返回日志 id。"""
    cur = conn.execute(
        """INSERT INTO op_log(module, action, target, backup_path, status, detail,
                              safety_flags, operation_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (module, action, target, backup_path, status, detail, safety_flags, operation_id),
    )
    conn.commit()
    return cur.lastrowid


if __name__ == "__main__":
    # 自检：建库 + 验证表结构（用 TemporaryDirectory，退出自动清理，不触发真删红线）
    import tempfile

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = os.path.join(tmpdir, "selftest.db")
        with connect(tmp) as conn:
            tables = [
                r["name"]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
                )
            ]
            print(f"schema v{get_schema_version(conn)} 初始化成功")
            print("表:", tables)
            lid = log_op(conn, "core", "selftest", target="schema", status="success")
            print(f"op_log 写入测试: id={lid}")
            cnt = conn.execute("SELECT COUNT(*) FROM op_log").fetchone()[0]
            print("op_log 行数:", cnt)
        print("DB SELFTEST OK")
