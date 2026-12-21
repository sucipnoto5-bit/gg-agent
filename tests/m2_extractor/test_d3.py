import pytest

from gg_agent.core.safety import SafetyError
from gg_agent.m2_extractor.detect import detect_format
from gg_agent.m2_extractor.scheduler import Scheduler
from tests.fixtures.make_fixtures import make_all


@pytest.fixture(scope="module")
def fx(tmp_path_factory):
    return make_all(tmp_path_factory.mktemp("fx"))


def test_detect_disguised_and_formats(fx):
    assert detect_format(fx["disguised"]) == "zip"  # .jpg 后缀不信任
    assert detect_format(fx["volume"]) == "rar5"
    # 自解压报内层格式；以前 MZ 一律算 sfx，普通 exe 会被 7-Zip 解成节数据
    assert detect_format(fx["sfx"]) == "zip"
    assert detect_format(fx["plain_exe"]) == "pe"
    assert detect_format(fx["unknown"]) == "unknown"


def test_extract_zip_and_cp932(fx, tmp_path):
    s = Scheduler()
    r = s.extract(fx["disguised"], tmp_path / "out")
    assert (tmp_path / "out" / "a.txt").read_bytes() == b"real zip"
    assert r.backend == "zip-stdlib"
    r2 = s.extract(fx["cp932"], tmp_path / "out2")
    assert any("日本語" in p.name for p in r2.files)


def test_traversal_and_bomb_blocked(fx, tmp_path):
    s = Scheduler()
    with pytest.raises(SafetyError):
        s.extract(fx["traversal"], tmp_path / "o")
    with pytest.raises(SafetyError):
        s.extract(fx["zipbomb"], tmp_path / "o2", budget=1 << 20)
    assert not (tmp_path / "evil.txt").exists()


def test_unknown_degrades(fx, tmp_path):
    r = Scheduler().extract(fx["unknown"], tmp_path / "o")
    assert r.degraded and not r.files
