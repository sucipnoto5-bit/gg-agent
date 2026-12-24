"""守护迁移注册表与目录一致：新增迁移文件必须同步注册进 MIGRATIONS。

PyInstaller 冻结包里 pkgutil 扫不到包内模块，迁移发现已改为显式注册表
（2026-12-24 真机发现：安装版因此跳过全部迁移，jobs 表缺失导致侧车
启动即崩）。本测试确保"加了文件忘了注册"的 PR 在 CI 就被拦下。
"""

import pkgutil
from pathlib import Path

from gg_agent.core import migrations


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
