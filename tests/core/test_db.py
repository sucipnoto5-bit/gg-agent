"""core.db 模块测试（Day1）。

验证 schema 初始化、op_log append-only 写入、WAL/外键约束。
破坏性测试只在 tmp_path 中进行（CONTRIBUTING 红线）。
"""

from __future__ import annotations

import sqlite3

import pytest

from gg_agent.core import db


def test_schema_init_creates_all_tables(tmp_path):
    """schema v1 应建出全部核心表。"""
    db_path = tmp_path / "test.db"
    with db.connect(db_path) as conn:
        tables = {
            r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    expected = {
        "games",
        "download_links",
        "pwd_entries",
        "installed_games",
        "op_log",
        "translate_projects",
        "translate_units",
        "schema_meta",
    }
    assert expected.issubset(tables), f"缺表: {expected - tables}"


def test_schema_version_is_recorded(tmp_path):
    """schema_meta 应记录版本号。"""
    with db.connect(tmp_path / "v.db") as conn:
        assert db.get_schema_version(conn) >= db.SCHEMA_VERSION  # 迁移会推进版本


def test_init_schema_idempotent(tmp_path):
    """重复初始化不应报错（幂等）。"""
    p = tmp_path / "idem.db"
    with db.connect(p) as conn1:
        db.log_op(conn1, "core", "x", status="success")
    with db.connect(p) as conn2:  # 二次初始化
        assert db.get_schema_version(conn2) >= db.SCHEMA_VERSION  # 迁移会推进版本
        cnt = conn2.execute("SELECT COUNT(*) FROM op_log").fetchone()[0]
    assert cnt == 1  # 历史数据保留，未被重复初始化清掉


def test_op_log_append_only(tmp_path):
    """log_op 只 INSERT，多次写入行数递增。"""
    with db.connect(tmp_path / "log.db") as conn:
        id1 = db.log_op(conn, "m2", "extract", target="a.zip", status="started")
        id2 = db.log_op(
            conn, "m2", "extract", target="a.zip", status="success", backup_path="bak/a.zip.bak"
        )
        assert id2 > id1
        rows = conn.execute(
            "SELECT module, action, status, backup_path FROM op_log ORDER BY id"
        ).fetchall()
    assert len(rows) == 2
    assert dict(rows[0])["status"] == "started"
    assert dict(rows[1])["status"] == "success"
    assert dict(rows[1])["backup_path"] == "bak/a.zip.bak"


def test_op_log_safety_flags(tmp_path):
    """SAFETY 标记应能落库（红线审计用）。"""
    with db.connect(tmp_path / "s.db") as conn:
        db.log_op(
            conn, "core", "delete", target="x", status="success", safety_flags="SAFETY,recycle"
        )
        row = conn.execute("SELECT safety_flags FROM op_log").fetchone()
    assert "SAFETY" in row["safety_flags"]


def test_wal_mode_enabled(tmp_path):
    """连接应开 WAL（并发读+单写）。"""
    with db.connect(tmp_path / "w.db") as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode.lower() == "wal"


def test_foreign_keys_enforced(tmp_path):
    """外键约束应生效：download_links 引用不存在的 game_id 应失败。"""
    with db.connect(tmp_path / "f.db") as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO download_links(game_id, netdisk_type, url) VALUES (999, 'quark', 'http://x')"
        )


def test_translate_units_unique_constraint(tmp_path):
    """同一 project+scope+group+unit 三元组应唯一（IR 全序）。"""
    with db.connect(tmp_path / "u.db") as conn:
        conn.execute("INSERT INTO translate_projects(id, route) VALUES (1, 'B_writeback')")
        conn.execute(
            "INSERT INTO translate_units(project_id, scope, group_ordinal, unit_ordinal, src_text) "
            "VALUES (1, 'scene1', 0, 0, 'こんにちは')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO translate_units(project_id, scope, group_ordinal, unit_ordinal, "
                "src_text) VALUES (1, 'scene1', 0, 0, '重复')"
            )


def test_games_translation_status_default(tmp_path):
    """games.translation_status 默认应为 'none'。"""
    with db.connect(tmp_path / "g.db") as conn:
        conn.execute("INSERT INTO games(title_jp) VALUES ('天気の魔法')")
        row = conn.execute("SELECT translation_status FROM games").fetchone()
    assert row["translation_status"] == "none"
