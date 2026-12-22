"""监控目录完成判定（issue #37 五个洞）的真实文件系统场景。

模拟手动下载落盘：临时后缀改名、启动基线、同名换版、类型过滤、
写入中途删除/改名竞态、aria2 控制文件。时间用 poll(now=) 注入，
文件本身是真文件，mtime 用 os.utime 真改。
"""

import os
import zipfile

from gg_agent.m1_downloader.fallback import DirectoryWatcher


def _zip(path, payload=b"x" * 64):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("game.exe", payload)
    return path


def _remove(path):
    """模拟文件消失：移出监控顶层（仓库红线禁测试里真删文件）。"""
    gone = path.parent / "_removed"
    gone.mkdir(exist_ok=True)
    path.rename(gone / path.name)


_BUMPED: dict = {}


def _bump_mtime(path, delta=10):
    """把 mtime 往后推 delta 秒，且保证同一路径每次推到的值严格递增。

    只做「当前 mtime + delta」在 Windows 上会撞键：系统时钟 tick 约
    15ms，两次改写落在同一 tick 时 stat 到的 mtime 相同，+10s 后还是
    相同；同大小换版的判定键 (路径, 大小, mtime_ns) 与上一版一模
    一样，watcher 判已报、永不重报（CI 实挂）。记住上次推到的值，
    下次至少再往后 delta 秒，键必然不同。
    """
    st = path.stat()
    target = max(st.st_mtime_ns, _BUMPED.get(path, 0)) + delta * 1_000_000_000
    os.utime(path, ns=(st.st_atime_ns, target))
    _BUMPED[path] = target


def test_temp_suffixes_not_ready_until_renamed(tmp_path):
    w = DirectoryWatcher(tmp_path, stable_seconds=5)
    for name in (
        "a.zip.part",
        "b.zip.crdownload",
        "c.zip.download",
        "d.zip.tmp",
        "e.zip.!qB",
        "f.zip.mega",
        "g.zip.partial",
    ):
        _zip(tmp_path / name)
    assert w.poll(now=100.0) == []
    assert w.poll(now=200.0) == []  # 稳再久，临时后缀也不报

    # Chrome 下完改名：改名后还要稳一个窗口才报
    (tmp_path / "b.zip.crdownload").rename(tmp_path / "b.zip")
    assert w.poll(now=201.0) == []
    assert [p.name for p in w.poll(now=207.0)] == ["b.zip"]
    assert w.poll(now=300.0) == []


def test_aria2_control_file_blocks_until_removed(tmp_path):
    w = DirectoryWatcher(tmp_path, stable_seconds=5)
    _zip(tmp_path / "game.zip")
    (tmp_path / "game.zip.aria2").write_bytes(b"control")
    assert w.poll(now=100.0) == []
    assert w.poll(now=200.0) == []  # 本体大小不变也不报，控制文件在=没下完

    _remove(tmp_path / "game.zip.aria2")
    assert w.poll(now=201.0) == []  # 控制文件刚删，重新稳一个窗口
    assert [p.name for p in w.poll(now=207.0)] == ["game.zip"]


def test_baseline_existing_files_not_reported(tmp_path):
    _zip(tmp_path / "old.zip")
    _zip(tmp_path / "older.7z")
    w = DirectoryWatcher(tmp_path, stable_seconds=5)  # 启动建基线
    assert w.poll(now=100.0) == []
    assert w.poll(now=200.0) == []

    _zip(tmp_path / "new.zip")  # 基线之后新增才报
    assert w.poll(now=201.0) == []
    assert [p.name for p in w.poll(now=207.0)] == ["new.zip"]


def test_same_name_new_version_reported_again(tmp_path):
    w = DirectoryWatcher(tmp_path, stable_seconds=5)
    _zip(tmp_path / "patch.zip", b"v1" * 32)
    assert w.poll(now=100.0) == []
    assert [p.name for p in w.poll(now=106.0)] == ["patch.zip"]
    assert w.poll(now=200.0) == []

    # 同名换版：大小变了
    _zip(tmp_path / "patch.zip", b"v2-longer" * 64)
    _bump_mtime(tmp_path / "patch.zip")
    assert w.poll(now=201.0) == []
    assert [p.name for p in w.poll(now=207.0)] == ["patch.zip"]

    # 同大小不同内容：靠 mtime 区分
    size = (tmp_path / "patch.zip").stat().st_size
    data = bytearray((tmp_path / "patch.zip").read_bytes())
    data[-20] ^= 0xFF
    (tmp_path / "patch.zip").write_bytes(bytes(data))
    assert (tmp_path / "patch.zip").stat().st_size == size
    _bump_mtime(tmp_path / "patch.zip")
    assert w.poll(now=301.0) == []
    assert [p.name for p in w.poll(now=307.0)] == ["patch.zip"]


def test_deleted_and_redownloaded_same_name_reported(tmp_path):
    w = DirectoryWatcher(tmp_path, stable_seconds=5)
    _zip(tmp_path / "game.zip")
    w.poll(now=100.0)
    assert w.poll(now=106.0)
    _remove(tmp_path / "game.zip")
    assert w.poll(now=110.0) == []  # 消失后状态清理
    _zip(tmp_path / "game.zip")
    assert w.poll(now=111.0) == []
    assert [p.name for p in w.poll(now=117.0)] == ["game.zip"]


def test_type_filter(tmp_path):
    w = DirectoryWatcher(tmp_path, stable_seconds=5)
    (tmp_path / "readme.txt").write_text("hello")
    (tmp_path / "save.dat").write_bytes(b"\x00" * 128)
    (tmp_path / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    (tmp_path / "game.exe").write_bytes(b"MZ" + b"\x00" * 256)  # 普通 PE 不是包
    _zip(tmp_path / "game.zip")
    _zip(tmp_path / "vol.7z.001")
    (tmp_path / "empty.zip").write_bytes(b"")  # 0 字节不报
    assert w.poll(now=100.0) == []
    assert [p.name for p in w.poll(now=106.0)] == ["game.zip", "vol.7z.001"]
    assert w.poll(now=200.0) == []  # 被拒的也不反复报


def test_disguised_archive_reported(tmp_path):
    # 图种：图片尾巴拼 zip，m2 probe 能认，监控也该报
    w = DirectoryWatcher(tmp_path, stable_seconds=5)
    _zip(tmp_path / "inner.zip")
    payload = (tmp_path / "inner.zip").read_bytes()
    _remove(tmp_path / "inner.zip")
    (tmp_path / "cover.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 32 + payload)
    assert w.poll(now=100.0) == []
    assert [p.name for p in w.poll(now=106.0)] == ["cover.jpg"]


def test_top_level_only_by_default(tmp_path):
    sub = tmp_path / "sub"
    sub.mkdir()
    w = DirectoryWatcher(tmp_path, stable_seconds=5)
    _zip(sub / "nested.zip")
    assert w.poll(now=100.0) == []
    assert w.poll(now=200.0) == []

    w2 = DirectoryWatcher(tmp_path, stable_seconds=5, recursive=True, baseline=False)
    assert w2.poll(now=100.0) == []
    assert [p.name for p in w2.poll(now=106.0)] == ["nested.zip"]


def test_disappearing_mid_write_does_not_crash_or_report(tmp_path):
    w = DirectoryWatcher(tmp_path, stable_seconds=5)
    _zip(tmp_path / "gone.zip")
    _zip(tmp_path / "kept.zip")
    assert w.poll(now=100.0) == []
    _remove(tmp_path / "gone.zip")  # 稳定窗口内被删
    assert [p.name for p in w.poll(now=106.0)] == ["kept.zip"]

    # 写一半改名走、目录整个没了，都不崩
    _zip(tmp_path / "half.zip.part")
    w.poll(now=110.0)
    (tmp_path / "half.zip.part").rename(tmp_path / "elsewhere.bin")
    assert w.poll(now=120.0) == []
    assert DirectoryWatcher(tmp_path / "nope", stable_seconds=1).poll(now=1.0) == []


def test_growing_file_resets_stability(tmp_path):
    w = DirectoryWatcher(tmp_path, stable_seconds=5)
    p = tmp_path / "slow.zip"
    p.write_bytes(b"x" * 100)
    assert w.poll(now=100.0) == []
    with open(p, "ab") as f:  # 还在写：大小变，计时重置
        f.write(b"y" * 100)
    assert w.poll(now=104.0) == []
    assert w.poll(now=108.0) == []  # 距上次变化才 4 秒
    assert [x.name for x in w.poll(now=110.0)] == ["slow.zip"]


def test_symlink_not_reported(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    _zip(outside / "real.zip")
    watch = tmp_path / "watch"
    watch.mkdir()
    try:
        (watch / "link.zip").symlink_to(outside / "real.zip")
    except OSError:
        import pytest

        pytest.skip("本机无建符号链接权限（Windows 非管理员常见）")
    w = DirectoryWatcher(watch, stable_seconds=5)
    assert w.poll(now=100.0) == []
    assert w.poll(now=200.0) == []
