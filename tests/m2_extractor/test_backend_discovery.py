"""外部后端的可执行文件发现（issue #219）。

以前在构造函数里 shutil.which 一次就定死：侧车起来之后才装 7-Zip
的用户，重启应用前永远 backend_missing，提示却写「装完不用重启」。
现在 exe 是惰性属性：显式传入优先，否则 PATH + 平台默认安装目录，
正缓存到文件消失为止，负缓存 60 秒。

这里的用例全部打桩（monkeypatch shutil.which / 造假可执行文件），
不依赖真 7-Zip，Windows CI 和没有装工具的本机都要能跑。
"""

import os
import stat
import sys

import pytest

from gg_agent.m2_extractor import scheduler as sched
from gg_agent.m2_extractor.scheduler import (
    _DISCOVERY_RETRY_SECONDS,
    Scheduler,
    SevenZipBackend,
    UnrarBackend,
    discover_exe,
)


@pytest.fixture(autouse=True)
def _isolated_cache():
    """发现缓存的键是全局的：每个用例前后都清空，互不串味。"""
    sched._discovered.clear()
    sched._next_scan_at.clear()
    yield
    sched._discovered.clear()
    sched._next_scan_at.clear()


def make_exe(tmp_path, rel: str) -> str:
    """只用来发现路径，不实际执行。"""
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.touch()
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(p)


# -- 显式路径优先 -----------------------------------------------------------


def test_explicit_exe_wins_over_discovery(tmp_path, monkeypatch):
    monkeypatch.setattr(sched.shutil, "which", lambda name: None)
    exe = make_exe(tmp_path, "tools/7z.exe")
    assert SevenZipBackend(exe=exe).exe == exe
    assert UnrarBackend(exe=exe).exe == exe


# -- 随包内置最优先（零外置依赖，Sato 2026-12-30 拍板）----------------------


def test_bundled_dir_wins_over_path_and_system(tmp_path, monkeypatch):
    """assets/bin 里带了 7z.exe 就用它：系统装没装、PATH 有没有都不影响。"""
    bundled = make_exe(tmp_path, "bundle/7z.exe")
    bundle_dir = str(tmp_path / "bundle")
    monkeypatch.setattr(sched, "_bundled_dirs", lambda: (bundle_dir,))
    # PATH 与默认目录里都有别的副本：随包的必须赢
    monkeypatch.setattr(sched.shutil, "which", lambda name: "C:/Program Files/7-Zip/7z.exe")
    found = discover_exe("7zip-bundled", ("7z", "7zz", "7z.exe"), (r"%ProgramFiles%\7-Zip",))
    assert found == bundled


def test_unrar_bundled_dir_wins(tmp_path, monkeypatch):
    bundled = make_exe(tmp_path, "bundle/UnRAR.exe")
    monkeypatch.setattr(sched, "_bundled_dirs", lambda: (str(tmp_path / "bundle"),))
    monkeypatch.setattr(sched.shutil, "which", lambda name: None)
    monkeypatch.setattr(sched, "_UNRAR_DEFAULT_DIRS", ())
    found = discover_exe("unrar-bundled", ("unrar", "UnRAR.exe"), ())
    assert found == bundled


def test_bundled_dirs_cover_frozen_and_dev_layouts():
    """frozen（侧车同目录/_internal/MEIPASS）与开发态（仓库 assets/bin）都在候选里。"""
    dirs = sched._bundled_dirs()
    assert any(d.endswith(os.path.join("assets", "bin")) for d in dirs)
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(sys.executable)
        assert exe_dir in dirs
        assert os.path.join(exe_dir, "_internal") in dirs


# -- 惰性发现：同一个实例，先缺后装 -----------------------------------------


def test_backend_recovers_without_reconstruction(tmp_path, monkeypatch):
    """侧车起来之后才装 7-Zip：同一个 Scheduler、同一个后端实例，下个任务就能发现。"""
    monkeypatch.setattr(sched.shutil, "which", lambda name: None)
    monkeypatch.setattr(sched, "_SEVENZIP_DEFAULT_DIRS", ())
    # 本仓库 vendor 了真 7z.exe，「还没装」前提需打桩
    monkeypatch.setattr(sched, "_bundled_dirs", lambda: ())
    sched._discovered["7zip"] = None
    sched._next_scan_at["7zip"] = 1 << 30  # 负缓存还在生效期
    backend = SevenZipBackend()
    sched_ = Scheduler(backends=[backend])
    assert sched_.candidates("7z") == []

    exe = make_exe(tmp_path, "bin/7z")
    monkeypatch.setattr(
        sched.shutil, "which", lambda name: exe if name in ("7z", "7zz", "7z.exe") else None
    )
    sched._next_scan_at["7zip"] = 0  # 负缓存过期（真实环境是等 60 秒）
    assert backend.exe == exe
    assert backend.available
    assert [b.name for b in sched_.candidates("7z")] == ["7zip"]


def test_negative_ttl_blocks_rescan_but_expires(monkeypatch):
    calls = {"n": 0}

    def fake_which(name):
        calls["n"] += 1
        return None

    monkeypatch.setattr(sched.shutil, "which", fake_which)
    assert discover_exe("k", ("7z",)) is None
    assert calls["n"] == len(("7z",))
    assert discover_exe("k", ("7z",)) is None
    assert calls["n"] == len(("7z",))  # 60 秒内不再扫
    sched._next_scan_at["k"] = 0
    assert discover_exe("k", ("7z",)) is None
    assert calls["n"] == len(("7z",)) * 2  # 过期后重新扫了一遍
    assert sched._next_scan_at["k"] > 0


def test_retry_window_is_one_minute():
    assert _DISCOVERY_RETRY_SECONDS == 60.0


# -- 默认安装目录 ------------------------------------------------------------


def test_default_install_found_while_path_miss_cached(tmp_path, monkeypatch):
    monkeypatch.setattr(sched.shutil, "which", lambda name: None)
    monkeypatch.setattr(sched, "_bundled_dirs", lambda: ())  # 同上：隔离随包副本
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    dirs = (sched._SEVENZIP_DEFAULT_DIRS[0],) if os.name == "nt" else ("$ProgramFiles/7-Zip",)
    monkeypatch.setattr(sched, "_SEVENZIP_DEFAULT_DIRS", dirs)
    backend = SevenZipBackend()
    assert not backend.available
    deadline = sched._next_scan_at["7zip"]
    assert not backend.available
    assert sched._next_scan_at["7zip"] == deadline
    exe = make_exe(tmp_path, "7-Zip/7z.exe")
    assert backend.exe == exe


def test_default_dirs_are_checked_when_path_misses(tmp_path, monkeypatch):
    exe = make_exe(tmp_path, "Program/7-Zip/7z")
    monkeypatch.setattr(sched.shutil, "which", lambda name: None)
    monkeypatch.setenv("GGA_FAKE_ROOT", str(tmp_path))
    prefix = "%GGA_FAKE_ROOT%" if os.name == "nt" else "$GGA_FAKE_ROOT"
    found = discover_exe("k", ("7z",), (os.path.join(prefix, "Program", "7-Zip"),))
    assert found == exe


def test_default_dirs_that_do_not_exist_are_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(sched.shutil, "which", lambda name: None)
    monkeypatch.setenv("GGA_FAKE_ROOT", str(tmp_path / "nope"))
    prefix = "%GGA_FAKE_ROOT%" if os.name == "nt" else "$GGA_FAKE_ROOT"
    assert discover_exe("k", ("7z",), (os.path.join(prefix, "7-Zip"),)) is None


def test_relative_default_dir_is_ignored(tmp_path, monkeypatch):
    make_exe(tmp_path, "tools/7z.exe")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sched.shutil, "which", lambda name: None)
    monkeypatch.setattr(sched, "_bundled_dirs", lambda: ())  # 随包也不给：验证相对目录被拒
    assert discover_exe("k", ("7z.exe",), ("tools",)) is None


@pytest.mark.skipif(os.name == "nt", reason="Windows 没有 POSIX 执行位")
def test_no_longer_executable_invalidates_cache(tmp_path, monkeypatch):
    exe = make_exe(tmp_path, "bin/7z")
    monkeypatch.setattr(sched.shutil, "which", lambda name: None)
    dirs = (str(tmp_path / "bin"),)
    assert discover_exe("k", ("7z",), dirs) == exe
    os.chmod(exe, stat.S_IRUSR)
    assert discover_exe("k", ("7z",), dirs) is None


def test_windows_default_dirs_are_declared():
    """官方安装器不改 PATH，装在 Program Files / LocalAppData 下；这是文档。"""
    assert any("%ProgramFiles%" in d and d.endswith("7-Zip") for d in sched._SEVENZIP_DEFAULT_DIRS)
    assert any("%ProgramFiles%" in d and d.endswith("WinRAR") for d in sched._UNRAR_DEFAULT_DIRS)


# -- 缓存的生命周期 ----------------------------------------------------------


def test_positive_cache_survives_while_the_file_exists(tmp_path, monkeypatch):
    exe = make_exe(tmp_path, "bin/7z")
    monkeypatch.setattr(sched.shutil, "which", lambda name: exe)
    assert discover_exe("k", ("7z",)) == exe
    monkeypatch.setattr(sched.shutil, "which", lambda name: None)  # 之后再问也不重扫
    assert discover_exe("k", ("7z",)) == exe


def test_positive_cache_goes_stale_when_the_file_disappears(tmp_path, monkeypatch):
    exe = make_exe(tmp_path, "bin/7z")
    monkeypatch.setattr(sched.shutil, "which", lambda name: exe)
    assert discover_exe("k", ("7z",)) == exe
    os.rename(exe, tmp_path / "removed-7z")  # 原路径消失后应重新查找
    monkeypatch.setattr(sched.shutil, "which", lambda name: None)
    assert discover_exe("k", ("7z",)) is None


# -- unrar 版本探测随惰性发现重探 -------------------------------------------


def test_unrar_version_reprobes_when_exe_appears_later(tmp_path, monkeypatch):
    monkeypatch.setattr(sched, "_UNRAR_DEFAULT_DIRS", ())
    # 本仓库 vendor 了真 UnRAR.exe，「还没装」前提需打桩
    monkeypatch.setattr(sched, "_bundled_dirs", lambda: ())
    monkeypatch.setattr(sched.shutil, "which", lambda name: None)
    backend = UnrarBackend()
    assert backend.version() is None  # 还没装：按未知处理

    exe = make_exe(tmp_path, "bin/UnRAR.exe")

    def probe(argv, **kwargs):
        assert argv == [exe]
        return sched.subprocess.CompletedProcess(argv, 0, b"UNRAR 7.30 x64 freeware\n", b"")

    monkeypatch.setattr(sched.subprocess, "run", probe)
    monkeypatch.setattr(sched.shutil, "which", lambda name: exe)
    sched._next_scan_at["unrar"] = 0
    version = backend.version()
    assert version is not None and (version.major, version.minor) == (7, 30)
