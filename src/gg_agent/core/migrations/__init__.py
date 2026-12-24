"""编号迁移：每个 PR 只加一个 NNN_*.py，apply_all 按序应用并更新 schema_version。

发现机制用**显式注册表**而非 pkgutil 扫描：PyInstaller 冻结包里
pkgutil.iter_modules 扫不到包内模块（2026-12-24 真机发现：安装版因此
跳过全部迁移，jobs 表缺失导致侧车启动即崩，前端报"无法连接本地服务"）。
新增迁移文件后必须同步在 MIGRATIONS 里注册——
tests/test_migrations_registry.py 守护两边一致。
"""

import importlib
import sqlite3

# 显式注册表：与目录内 NNN_*.py 一一对应、按编号排序。
# 001 基础 schema 内置在 core/db.py 的 _SCHEMA_V1，由 connect() 直接执行。
MIGRATIONS = (
    "002_op_log_operation_id",
    "003_download_tasks",
    "004_pwd_entries_note",
    "005_installed_games_meta",
    "006_jobs",
    "007_locale_launch",
    "008_save_locations",
    "009_translate_layer",
)


def apply_all(conn: sqlite3.Connection) -> None:
    for name in MIGRATIONS:
        mod = importlib.import_module(f"{__name__}.{name}")
        mod.apply(conn)
        conn.execute(
            "INSERT INTO schema_meta(key,value) VALUES('schema_version',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(mod.VERSION),),
        )
