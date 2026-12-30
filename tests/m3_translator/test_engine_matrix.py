"""引擎判定矩阵（#198）：构造样本逐引擎真测 detect_engine。

样本全部是自构造的最小文件布局（无游戏本体）：强特征应判对，
共用扩展名（.arc/.pack/.int/.pfs）无魔数应保持 unknown 不猜。
"""

from __future__ import annotations

import pytest

from gg_agent.m3_translator.realtime import _has_magic, build_luna_config, detect_engine


def make(tmp_path, name, files: dict[str, bytes]):
    d = tmp_path / name
    for rel, data in files.items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return d


CASES = [
    ("unity", {"Game.exe": b"MZ", "UnityPlayer.dll": b"x"}, "unity"),
    ("renpy_rpa", {"game/archive.rpa": b"x"}, "renpy"),
    ("renpy_loose", {"game/script.rpy": b'label start:\n    "hi"\n'}, "renpy"),
    ("kirikiri_xp3", {"game.exe": b"MZ", "data.xp3": b"XP3\r\n"}, "kirikiri"),
    (
        "kirikiri_loose_ks",
        {"data/scenario/first.ks": b"*start", "data/system/Config.tjs": b"x"},
        "kirikiri",
    ),
    ("rpgmaker_mv", {"www/js/rpg_core.js": b"x", "www/data/System.json": b"{}"}, "rpgmaker"),
    ("rpgmaker_mz", {"js/rmmz_core.js": b"x", "data/System.json": b"{}"}, "rpgmaker"),
    ("rpgmaker_vxace", {"Game.exe": b"MZ", "Game.rgss3a": b"x", "Game.ini": b"x"}, "rpgmaker"),
    ("wolf_packed", {"Game.exe": b"MZ", "Data.wolf": b"x"}, "wolf_rpg"),
    (
        "wolf_loose",
        {"Data/BasicData/CommonEvent.dat": b"x", "Data/MapData/Map000.mps": b"x"},
        "wolf_rpg",
    ),
    (
        "tyrano",
        {
            "index.html": b"x",
            "tyrano/tyrano.js": b"x",
            "data/scenario/first.ks": b"#a\nhello[p]",
            "data/system/Config.tjs": b"x",
        },
        "tyranoscript",
    ),
    ("nscripter", {"game.exe": b"MZ", "nscript.dat": b"x", "arc.nsa": b"x"}, "nscripter"),
    ("artemis_root", {"game.exe": b"MZ", "root.pfs": b"pf8"}, "artemis"),
    ("artemis_magic", {"game.exe": b"MZ", "data.pfs": b"pf6xxxx"}, "artemis"),
    ("catsystem_cst", {"game.exe": b"MZ", "scene.cst": b"CatScene"}, "catsystem"),
    ("catsystem_int_magic", {"game.exe": b"MZ", "scene.int": b"KIFxxxx"}, "catsystem"),
    ("majiro_env", {"game.exe": b"MZ", "majiro.env": b"x", "data.arc": b"x"}, "majiro"),
    ("majiro_magic", {"game.exe": b"MZ", "data.arc": b"MajiroArcV3.000"}, "majiro"),
    ("yuris", {"game.exe": b"MZ", "pac/ysbin.ypf": b"YPF\x00"}, "yuris"),
    ("livemaker", {"game.exe": b"MZ", "live.lpb": b"x", "00000001.lsb": b"x"}, "livemaker"),
    ("bgi", {"BGI.exe": b"MZ", "sysprg.arc": b"x", "data01000.arc": b"x"}, "bgi"),
    ("qlie_magic", {"game.exe": b"MZ", "Pack/data.pack": b"FilePackVer3.0"}, "qlie"),
    ("siglus", {"SiglusEngine.exe": b"MZ", "Scene.pck": b"x", "Gameexe.dat": b"x"}, "siglus"),
    ("advhd", {"AdvHD.exe": b"MZ", "Rio.arc": b"x"}, "advhd"),
    # 不猜：共用名/单独 exe 保持 unknown，走 Luna 自动 HOOK
    ("plain_exe", {"Game.exe": b"MZ"}, "unknown"),
    ("bare_arc", {"game.exe": b"MZ", "data.arc": b"x"}, "unknown"),
    ("bare_pack", {"game.exe": b"MZ", "data.pack": b"x"}, "unknown"),
    ("bare_int", {"game.exe": b"MZ", "scene.int": b"x"}, "unknown"),
    ("bare_pfs", {"game.exe": b"MZ", "data.pfs": b"x"}, "unknown"),
    # #199 误判回归：裸后缀/备份残留不判
    ("bare_ws2", {"game.exe": b"MZ", "dummy.ws2": b"hello"}, "unknown"),
    ("bare_cst", {"game.exe": b"MZ", "dummy.cst": b"hello"}, "unknown"),
    ("bare_ypf", {"game.exe": b"MZ", "dummy.ypf": b"hello"}, "unknown"),
    ("root_pfs_bak_only", {"game.exe": b"MZ", "root.pfs.bak": b"pf8"}, "unknown"),
    ("root_pfs_split", {"game.exe": b"MZ", "root.pfs.000": b"pf8"}, "artemis"),
    ("backup_unity_renpy", {"game/archive.rpa": b"x", "backup/UnityPlayer.dll": b"x"}, "renpy"),
    ("backup_cst_only", {"game.exe": b"MZ", "backup/scene.cst": b"CatScene"}, "unknown"),
]


@pytest.mark.parametrize("name,files,want", CASES, ids=[c[0] for c in CASES])
def test_detect_engine_matrix(tmp_path, name, files, want):
    assert detect_engine(make(tmp_path, name, files)) == want


def test_detect_engine_missing_dir(tmp_path):
    assert detect_engine(tmp_path / "nope") == "unknown"


def test_new_engines_fall_back_to_luna_auto_hook():
    # 新判出的引擎还没有专用 Luna 引擎码：如实走 LUNA-AUTO，不冒充专用码
    for engine in ("tyranoscript", "wolf_rpg", "nscripter", "siglus", "advhd"):
        cfg = build_luna_config(engine)
        assert cfg["engine"] == engine
        assert cfg["hook"] == {"mode": "hook", "special_code": "LUNA-AUTO"}


def test_magic_scan_not_truncated_at_32(tmp_path):
    # #199：魔数文件排在 32 个同后缀文件之后也必须被查到，不静默截断
    files = []
    for i in range(40):
        p = tmp_path / f"a{i:02d}.cst"
        p.write_bytes(b"hello")
        files.append(p)
    real = tmp_path / "z.cst"
    real.write_bytes(b"CatScene")
    files.append(real)
    assert _has_magic(files, ".cst", b"CatScene")
