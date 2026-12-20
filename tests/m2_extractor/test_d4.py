from gg_agent.m2_extractor.nested import check_volumes, extract_nested
from tests.fixtures.make_fixtures import make_all


def test_nested_three_layers(tmp_path):
    fx = make_all(tmp_path / "fx")
    r = extract_nested(fx["nested"], tmp_path / "out")
    names = [p.name for p in r.files]
    assert "game.exe" in names and "readme.txt" in names and r.layers >= 3


def test_missing_volume_reported(tmp_path):
    fx = make_all(tmp_path / "fx")
    vol = check_volumes(fx["volume"])
    assert vol and vol.missing == [2] and not vol.complete
    r = extract_nested(fx["volume"], tmp_path / "out")
    assert any("缺" in x for x in r.reports) and not r.files


def test_depth_limit(tmp_path):
    fx = make_all(tmp_path / "fx")
    r = extract_nested(fx["nested"], tmp_path / "out", max_depth=1)
    assert any("深度" in x for x in r.reports)
