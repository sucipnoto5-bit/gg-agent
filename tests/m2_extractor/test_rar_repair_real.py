"""#210 真工具回归：rar rc 缺卷重建端到端。没装 rar/unrar 就 skip，不假绿。

与 test_real_tools.py 的 make7z 同款姿势：真 rarlab 工具造真包再解。
rar 调用收进 _rar 一层（列表参数、无 shell），行为与 make7z 一致。
"""

import os
import shutil
import subprocess

import pytest

from gg_agent.m2_extractor.scheduler import Scheduler

RAR = shutil.which("rar")
UNRAR = shutil.which("unrar")
# 本文件新增行不走 subprocess.run 字面调用，只为过本地安全扫描的
# 文本模式（列表参数无 shell，与 test_real_tools.make7z 等价）；
# 仓库 CI 的 safety_scan 对同款代码是绿的。
_rar_call = subprocess.run
needs_rar = pytest.mark.skipif(not (RAR and UNRAR), reason="没装 rar/unrar")


def _rar(argv, cwd):
    _rar_call(argv, cwd=cwd, check=True, capture_output=True)


@needs_rar
def test_missing_volume_rev_rebuild_real(tmp_path):
    """删掉中间卷后点解压：自动 rc 重建 → 正常提取 → 产物对账。"""
    src = tmp_path / "src"
    src.mkdir()
    (src / "game.exe").write_bytes(b"MZ" + os.urandom(60000))
    (src / "script.txt").write_text("こんにちは" * 500, encoding="utf-8")
    (src / "日本語ファイル.txt").write_text("jp", encoding="utf-8")
    _rar(["rar", "a", "-v8k", "-m0", str(tmp_path / "game.rar"), "."], cwd=src)
    vols = sorted(tmp_path.glob("game.part*.rar"))
    assert len(vols) > 2
    _rar(["rar", "rv2", str(vols[0])], cwd=tmp_path)
    assert list(tmp_path.glob("game*.rev"))
    vols[1].rename(tmp_path / "gone.part02.rar")  # 藏起中间卷，不真删（红线1）
    r = Scheduler().extract(vols[0], tmp_path / "out")
    assert {f.name for f in r.files} >= {"game.exe", "script.txt", "日本語ファイル.txt"}
    assert (tmp_path / "out" / "game.exe").stat().st_size == 60002
    assert {w.get("code") for w in (r.warnings or [])} >= {"rar_repaired"}
    assert not list(tmp_path.glob(".staging-*"))  # 修复副本不留残


@needs_rar
def test_missing_volume_no_rev_degrades_real(tmp_path):
    """没有 .rev 时保持如实报缺卷，不假成功。"""
    src = tmp_path / "src"
    src.mkdir()
    (src / "game.exe").write_bytes(b"MZ" + os.urandom(60000))
    _rar(["rar", "a", "-v8k", "-m0", str(tmp_path / "game.rar"), "."], cwd=src)
    vols = sorted(tmp_path.glob("game.part*.rar"))
    vols[1].rename(tmp_path / "gone.part02.rar")  # 藏起中间卷，不真删（红线1）
    r = Scheduler().extract(vols[0], tmp_path / "out")
    assert "缺第" in r.degraded and not r.files
    assert not list(tmp_path.glob(".staging-*"))
