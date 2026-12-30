import os
import sys
from pathlib import Path

import pytest

from gg_agent.agent.tools import Workspace
from gg_agent.core import db
from gg_agent.m5_library import dirsize, library


@pytest.fixture(params=["python", "rust"])
def backend(request, monkeypatch):
    if request.param == "python":
        monkeypatch.delenv("GG_AGENT_RUST_SCAN", raising=False)
        monkeypatch.setattr(dirsize, "_load_native", lambda: pytest.fail("默认不能加载动态库"))
    else:
        if os.getenv("GG_AGENT_RUST_SCAN") != "1":
            pytest.skip("设置 GG_AGENT_RUST_SCAN=1 运行原生差分用例")
        assert dirsize._load_native() is not None, "请先构建 native/dirsize 的 release 库"
        monkeypatch.setattr(
            dirsize, "python_dir_size", lambda *a, **kw: pytest.fail("不应静默回退")
        )


def put(path: Path, size: int):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(size))


def test_native_path_prefixes_only_long_windows_paths():
    short = r"C:\games\game"
    long = "C:\\" + "目录" * 120
    assert len(long) > 240
    mp = pytest.MonkeyPatch()
    with mp.context() as m:
        # 模拟 Windows：超长才加前缀，已带前缀的不重复加
        m.setattr(dirsize.sys, "platform", "win32")
        assert dirsize.native_path(short) == short
        assert dirsize.native_path(long).startswith("\\\\?\\")
        assert dirsize.native_path("\\\\?\\" + long) == "\\\\?\\" + long
    # 非 Windows 一律原样，不加前缀（Windows 本机平台就是 win32，前缀照加）
    if sys.platform != "win32":
        assert dirsize.native_path(long) == long


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="Windows 的 chmod 不锁目录、root 无视权限位，权限跳过场景只在 Unix 非 root 可验",
)
def test_unreadable_subdir_is_skipped_not_fatal(tmp_path, backend):
    # 目录中途读不了（权限）只跳过那一层，不拖垮整个报告；跑完恢复权限
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "hidden.bin").write_bytes(bytes(500))
    put(tmp_path / "open.bin", 70)
    locked.chmod(0o000)
    try:
        # 锁住的目录整层不可见：里面那 500 字节不计入，跳过而非失败
        assert dirsize.dir_size(tmp_path) == 70
    finally:
        locked.chmod(0o755)


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="Windows 的 chmod 不锁目录、root 无视权限位，权限跳过场景只在 Unix 非 root 可验",
)
def test_scan_library_skips_unreadable_game_dir(tmp_path, backend):
    # 单个游戏目录读不了只跳过它，其余照常登记
    ws = Workspace(tmp_path / "ws")
    good = ws.root / "games" / "GoodGame"
    put(good / "game.exe", 10)
    bad = ws.root / "games" / "BadGame"
    put(bad / "game.exe", 22)
    bad.chmod(0o000)
    with db.connect(ws.db_path) as conn:
        try:
            got = library.scan_library(conn, ws.root / "games")
            assert [g["name"] for g in got] == ["GoodGame"]
            assert got[0]["size_bytes"] == 10
        finally:
            bad.chmod(0o755)


def test_relative_dot_filter_and_empty_directory(tmp_path, backend):
    root = tmp_path / ".工作区"
    root.mkdir()
    assert dirsize.dir_size(root) == 0
    put(root / "a", 10)
    put(root / ".hidden", 20)
    put(root / "sub/.cache/b", 30)
    put(root / "sub/c", 40)
    assert dirsize.dir_size(root) == 100
    assert dirsize.dir_size(root, exclude_dot=True) == 50


def test_storage_quarantine_and_registration(tmp_path, backend):
    ws = Workspace(tmp_path / "ws")
    root = ws.root
    put(root / ".quarantine/.meta", 1)
    for i, zone in enumerate(("downloads", "extracted", "games", "backups"), 2):
        put(root / zone / ".quarantine/.staging/data", i)
    put(root / "downloads/a", 10)
    put(root / "extracted/b", 20)
    put(root / "extracted/sub/.quarantine/x", 1000)
    put(root / "games/A/game.exe", 10)
    put(root / "games/A/.cache/x", 90)
    put(root / "games/B/readme", 20)
    put(root / "backups/c", 40)
    report = library.storage_report(root)
    assert report["zones"] == {
        "downloads": 10,
        "extracted": 20,
        "games": 30,
        "backups": 40,
        ".quarantine": 15,
    }
    assert report["total_bytes"] == 115
    assert [(g["name"], g["size_bytes"]) for g in report["games"]] == [("A", 100), ("B", 20)]
    with db.connect(ws.db_path) as conn:
        games = library.scan_library(conn, root / "games")
        assert [(g["name"], g["size_bytes"]) for g in games] == [("A", 100)]
        assert conn.execute("SELECT size_mb FROM installed_games").fetchone()[0] == 100 / 1e6


def test_links_are_not_followed(tmp_path, backend):
    root = tmp_path / "root"
    put(root / "a", 17)
    put(tmp_path / "outside/b", 500)
    try:
        (root / "alias").symlink_to(root / "a")
        (root / "missing").symlink_to(root / "absent")
        (root / "out").symlink_to(tmp_path / "outside", target_is_directory=True)
        (root / "cycle").symlink_to(root, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"当前环境无法创建符号链接：{exc.errno}")
    assert dirsize.dir_size(root) == 17
    assert dirsize.dir_size(root / "out") == 0


def test_hardlinks_count_each_path(tmp_path, backend):
    put(tmp_path / "data", 17)
    (tmp_path / "second").hardlink_to(tmp_path / "data")
    assert dirsize.dir_size(tmp_path) == 34


@pytest.mark.skipif(os.name != "nt", reason="Windows NTFS 目录联接")
def test_windows_junction(tmp_path, backend):
    import _winapi

    root = tmp_path / "root"
    put(root / "games/A/data", 11)
    outside = tmp_path / "outside"
    put(outside / ".quarantine/out", 500)
    put(outside / "other", 500)
    for link in (root / "downloads", root / "games/B", root / "games/A/out"):
        _winapi.CreateJunction(str(outside), str(link))
        assert link.is_junction()
        assert dirsize.dir_size(link) == 0
    report = library.storage_report(root)
    assert report["total_bytes"] == 11
    assert [game["name"] for game in report["games"]] == ["A"]


def test_long_unicode_path(tmp_path, backend):
    root = tmp_path / "目录 with spaces 🎮"
    while len(str(root)) < 300:
        root /= "日本語 folder"
    if os.name == "nt" and len(str(root)) >= 260:
        # Windows 未启用 LongPathsEnabled 时 >260 的路径 mkdir 会失败（#226）：
        # 用 \\?\ 扩展前缀创建；环境仍不允许就跳过（环境限制，非实现缺陷）。
        try:
            os.makedirs("\\\\?\\" + str(root / "data"), exist_ok=True)
            with open("\\\\?\\" + str(root / "data" / "payload.bin"), "wb") as f:
                f.write(bytes(123))
        except OSError:
            pytest.skip("Windows 长路径未启用，无法创建 >260 的测试目录")
        # 未启用 LongPathsEnabled 时普通 scandir 也遍历不到 >260 路径（#226），
        # dir_size 内部走 normalize_path（\\?\ 前缀）后应能真正统计——真断言。
        assert dirsize.dir_size(tmp_path) == 123
        assert dirsize.dir_size(root) == 123
        assert dirsize.dir_size(library.normalize_path(root)) == 123
        return
    put(root / "data", 123)
    assert dirsize.dir_size(tmp_path) == 123
    assert dirsize.dir_size(root) == 123


@pytest.mark.parametrize("native", [None, lambda path, exclude_dot: -1])
def test_missing_or_failed_native_recounts_in_python(tmp_path, monkeypatch, native):
    put(tmp_path / "file", 31)
    put(tmp_path / ".hidden", 2)
    monkeypatch.setenv("GG_AGENT_RUST_SCAN", "1")
    monkeypatch.setattr(dirsize, "_load_native", lambda: native)
    assert dirsize.dir_size(tmp_path, exclude_dot=True) == 31
    assert dirsize.dir_size(tmp_path) == 33


@pytest.mark.skipif(os.name == "nt", reason="不在 Windows 上分配非稀疏大文件")
def test_logical_size_above_four_gib(tmp_path, backend):
    with (tmp_path / "sparse").open("wb") as f:
        f.seek(2**32)
        f.write(b"x")
    assert dirsize.dir_size(tmp_path) == 2**32 + 1
