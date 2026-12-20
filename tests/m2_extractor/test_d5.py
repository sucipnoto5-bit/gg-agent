import sys

import pytest

from gg_agent.core import db
from gg_agent.core.crypto import CryptoUnavailable, DpapiCrypto, FakeCrypto
from gg_agent.m2_extractor.nested import extract_nested
from gg_agent.m2_extractor.passwords import PasswordVault, try_passwords
from gg_agent.m2_extractor.scheduler import Scheduler, ZipBackend
from tests.fixtures.make_fixtures import make_all


def test_vault_encrypted_and_ordered(tmp_path):
    with db.connect(tmp_path / "t.db") as conn:
        v = PasswordVault(
            conn, FakeCrypto(), builtin={"other.com": ["zzz"], "vikacg.com": ["viko"]}
        )
        v.add_user_password("vikacg.com", "mine")
        raw = conn.execute("SELECT encrypted FROM pwd_entries").fetchone()[0]
        assert b"mine" not in raw  # 不存明文
        cands = v.candidates(tmp_path / "game-vikacg.zip")
        assert cands.index("viko") < cands.index("zzz") and "mine" in cands


def test_try_passwords_and_m2_loop(tmp_path):
    fx = make_all(tmp_path / "fx")
    backend = ZipBackend()
    assert try_passwords(fx["nested"], ["x"], backend.test) == ""
    assert try_passwords(fx["unknown"], ["x", "y"], backend.test) is None
    # M2 闭环（合成）：识别→嵌套→CP932，密码回调注入
    r = extract_nested(fx["nested"], tmp_path / "out", password_for=lambda p: None)
    assert any(p.name == "game.exe" for p in r.files)
    r2 = Scheduler().extract(fx["cp932"], tmp_path / "o2")
    assert any("日本語" in p.name for p in r2.files)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 上 DPAPI 应可用，待真机")
def test_dpapi_refuses_plaintext_off_windows():
    with pytest.raises(CryptoUnavailable):
        DpapiCrypto().encrypt(b"secret")
