"""守护迁移注册表与目录一致：新增迁移文件必须同步注册进 MIGRATIONS。

PyInstaller 冻结包里 pkgutil 扫不到包内模块，迁移发现已改为显式注册表
（2026-12-24 真机发现：安装版因此跳过全部迁移，jobs 表缺失导致侧车
启动即崩）。本测试确保"加了文件忘了注册"的 PR 在 CI 就被拦下。
"""

import pkgutil
import threading
from pathlib import Path

from gg_agent.core import db, migrations, safety


def test_registry_matches_directory():
    dir_modules = sorted(
        m.name
        for m in pkgutil.iter_modules([str(Path(migrations.__file__).parent)])
        if m.name[0].isdigit()
    )
    assert list(migrations.MIGRATIONS) == dir_modules, (
        "MIGRATIONS 注册表与 migrations 目录不一致：新增 NNN_*.py 后必须"
        "同步注册进 gg_agent/core/migrations/__init__.py 的 MIGRATIONS 元组"
        "（冻结包里 pkgutil 扫不到，靠注册表发现迁移）。"
    )


def test_registry_is_sorted():
    assert list(migrations.MIGRATIONS) == sorted(migrations.MIGRATIONS), (
        "MIGRATIONS 必须按编号排序：迁移按序应用，乱序会破坏 schema 演进"
    )


def test_schema_fast_path_and_connection_reuse(tmp_path):
    """库结构已是最新时不再重跑全部 schema/迁移，且进程内复用连接。"""
    path = tmp_path / "ws" / "gg.db"
    path.parent.mkdir()
    try:
        with db.connect(path) as conn:
            first = conn
            assert migrations.is_current(conn) is True
            conn.execute("CREATE TABLE IF NOT EXISTS probe(x INT)")
            conn.commit()
        with db.connect(path) as conn:
            assert conn is first
            row = conn.execute(
                "SELECT value FROM schema_meta WHERE key='schema_version'"
            ).fetchone()
            assert row["value"] == str(migrations.LATEST_VERSION)
        # 跨线程复用不会触发 check_same_thread
        seen = []

        def from_thread():
            with db.connect(path) as conn:
                seen.append(conn is first)

        th = threading.Thread(target=from_thread)
        th.start()
        th.join()
        assert seen == [True]

        # 旧库版本会被识别为需要迁移
        with db.connect(path) as conn:
            conn.execute("UPDATE schema_meta SET value='1' WHERE key='schema_version'")
            assert migrations.is_current(conn) is False
            conn.commit()
        db.close_connections(path)
        with db.connect(path) as conn:
            assert migrations.is_current(conn) is True
    finally:
        db.close_connections(path)


def test_connect_rebuilds_after_file_removed(tmp_path):
    """工作区数据库被删后重建，缓存不能继续指向已删除的 inode。"""
    path = tmp_path / "gg.db"
    try:
        with db.connect(path) as conn:
            first = conn
            conn.execute("CREATE TABLE IF NOT EXISTS probe(x INT)")
            conn.commit()
        db.close_connections(path)
        safety.recycle(path, tmp_path / "quarantine")
        with db.connect(path) as conn:
            assert conn is not first
            assert migrations.is_current(conn) is True
            conn.execute("SELECT value FROM schema_meta").fetchone()
    finally:
        db.close_connections(path)
