"""issue #53：隔离区内部文件不进文件列表/清理计划/垃圾候选，
存储统计两处隔离区对齐，解压成功后空暂存壳不再进隔离区。"""

import zipfile

import pytest

from gg_agent.agent.tools import Workspace
from gg_agent.m2_extractor.scheduler import Scheduler
from gg_agent.m5_library.library import junk_candidates, storage_report
from gg_agent.server import ApiError, SidecarApp


def _seed(root):
    q = root / "extracted" / ".quarantine" / "2026-12-21"
    q.mkdir(parents=True)
    (q / ".staging-x.meta").write_bytes(b"x" * 135)
    (q / "官网.url").write_text("junk")
    game = root / "extracted" / "海风来信"
    game.mkdir()
    (game / "Game.exe").write_bytes(b"y" * 10)
    return q


def test_files_cleanup_junk_exclude_quarantine(tmp_path):
    ws = Workspace(tmp_path)
    _seed(tmp_path)
    app = SidecarApp(ws)
    paths = [f["path"] for f in app.files("extracted")]
    assert paths == ["extracted/海风来信/Game.exe"]
    plan = app.cleanup_plan({})
    assert all(".quarantine" not in i["path"] for i in plan["items"])
    with pytest.raises(ApiError):
        app.cleanup_plan(
            {"paths": ["extracted/.quarantine/2026-12-21/.staging-x.meta"]}
        )
    assert junk_candidates(tmp_path) == []
    assert app.junk() == []


def test_storage_counts_both_quarantines_once(tmp_path):
    Workspace(tmp_path)
    q = _seed(tmp_path)
    root_q = tmp_path / ".quarantine"
    root_q.mkdir(exist_ok=True)
    (root_q / "old.bin").write_bytes(b"z" * 5)
    zones = storage_report(tmp_path)["zones"]
    expected_q = sum(f.stat().st_size for f in q.rglob("*") if f.is_file()) + 5
    assert zones[".quarantine"] == expected_q
    assert zones["extracted"] == 10  # 区内隔离区不重复计入 extracted


def test_successful_extract_leaves_no_quarantine_shell(tmp_path):
    arc = tmp_path / "game.zip"
    with zipfile.ZipFile(arc, "w") as z:
        z.writestr("Game.exe", b"MZ")
        z.writestr("data.txt", "hello")
    dest = tmp_path / "extracted" / "game"
    result = Scheduler().extract(arc, dest)
    assert result.backend != "none"
    assert (dest / "Game.exe").exists()
    assert not (tmp_path / "extracted" / ".quarantine").exists()
    assert not list((tmp_path / "extracted").glob(".staging-*"))
