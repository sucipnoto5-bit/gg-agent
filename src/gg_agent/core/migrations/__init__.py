"""编号迁移：每个 PR 只加一个 NNN_*.py，apply_all 按序应用并更新 schema_version。"""

import importlib
import pkgutil
import sqlite3


def apply_all(conn: sqlite3.Connection) -> None:
    mods = sorted(m.name for m in pkgutil.iter_modules(__path__) if m.name[0].isdigit())
    for name in mods:
        mod = importlib.import_module(f"{__name__}.{name}")
        mod.apply(conn)
        conn.execute(
            "INSERT INTO schema_meta(key,value) VALUES('schema_version',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(mod.VERSION),),
        )
