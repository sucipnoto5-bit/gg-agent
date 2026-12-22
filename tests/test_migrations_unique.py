"""迁移编号守卫：文件名编号与 VERSION 必须一致且全局唯一。

2026-12-22 曾出现两个 005（installed_games_meta 与 jobs）撞号：
apply_all 按文件名顺序都跑、幂等，所以没丢表，但 schema_version
停在 5，后续迁移无从判断谁已应用。jobs 已改号 006，本测试防复发。
"""

import importlib
import pkgutil

from gg_agent.core import migrations


def test_migration_versions_unique_and_match_filename():
    names = sorted(m.name for m in pkgutil.iter_modules(migrations.__path__) if m.name[0].isdigit())
    assert names, "没有找到编号迁移"
    versions = []
    for name in names:
        mod = importlib.import_module(f"{migrations.__name__}.{name}")
        assert int(name.split("_", 1)[0]) == mod.VERSION, name
        versions.append(mod.VERSION)
    assert len(versions) == len(set(versions)), f"迁移编号撞号: {names}"
    assert versions == sorted(versions)
