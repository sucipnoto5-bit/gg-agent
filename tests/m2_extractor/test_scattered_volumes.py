import zipfile

from gg_agent.m2_extractor.nested import extract_nested
from gg_agent.m2_extractor.volumes import archive_stem


def test_archive_stem_double_suffix_and_volumes():
    assert archive_stem("game.tar.gz") == "game"
    assert archive_stem("game.tar.xz") == "game"
    assert archive_stem("game.7z.001") == "game"
    assert archive_stem("game.part01.rar") == "game"
    assert archive_stem("北京游戏.zip") == "北京游戏"


def test_scattered_volumes_assembled_from_wrapper(tmp_path):
    payload = tmp_path / "中文说明.txt"
    payload.write_text("hello 中文\n" * 500, encoding="utf-8")
    whole = tmp_path / "whole.zip"
    with zipfile.ZipFile(whole, "w") as z:
        z.write(payload, "中文说明.txt")
    data = whole.read_bytes()
    a = tmp_path / "dl" / "a"
    b = tmp_path / "dl" / "b"
    a.mkdir(parents=True)
    b.mkdir()
    cut = len(data) // 2
    (a / "game.zip.001").write_bytes(data[:cut])
    part2 = tmp_path / "game.zip.002"
    part2.write_bytes(data[cut:])
    with zipfile.ZipFile(b / "wrapper.zip", "w") as z:
        z.write(part2, "game.zip.002")
    r = extract_nested(a / "game.zip.001", tmp_path / "out")
    assert any(p.name == "中文说明.txt" for p in r.files), r.reports
    assert any("找齐拼装" in x for x in r.reports)
    # 原文件未动
    assert (a / "game.zip.001").exists() and (b / "wrapper.zip").exists()
