"""P0-3 存档只读解析测试：合成存档、硬限制降级、只读与禁止反序列化断言。"""

from __future__ import annotations

import ast
import base64
import hashlib
import json
import random
import zlib
from pathlib import Path

import pytest

from gg_agent.m4_gamedata import save_inspect
from gg_agent.m4_gamedata.save_inspect import (
    MAX_ARRAY_ELEMENTS,
    MAX_FILE_SIZE,
    MAX_JSON_DEPTH,
    MAX_STRING_LENGTH,
    inspect_save_file,
    inspect_save_location,
)

SAMPLE = {
    "gold": 12345,
    "hp": 99.5,
    "name": "hero",
    "party": ["alice", "bob"],
    "actor": {"level": 10, "items": ["sword", "shield"]},
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_rpgmaker_json_fields_and_file_untouched(tmp_path: Path) -> None:
    save = tmp_path / "save1.json"
    _write_json(save, SAMPLE)
    before = _sha256(save)

    result = inspect_save_file(save)

    assert result["format"] == "rpgmaker_mv_mz_json"
    assert result["truncated"] is False
    assert result["warnings"] == []
    assert result["size"] == save.stat().st_size
    assert result["sha256"] == before
    assert result["fields"]["gold"] == 12345
    assert result["fields"]["name"] == "hero"
    assert result["fields"]["actor.level"] == 10
    assert result["fields"]["party[0]"] == "alice"
    assert _sha256(save) == before  # 原文件字节不变


def test_rpgsave_base64_zlib(tmp_path: Path) -> None:
    save = tmp_path / "profile.rpgsave"
    save.write_bytes(base64.b64encode(zlib.compress(json.dumps(SAMPLE).encode())))
    before = _sha256(save)

    result = inspect_save_file(save)

    assert result["format"] == "rpgmaker_mv_mz_json"
    assert result["fields"]["gold"] == 12345
    assert result["fields"]["actor.level"] == 10
    assert _sha256(save) == before


def test_es3_json(tmp_path: Path) -> None:
    save = tmp_path / "es3.dat"
    _write_json(save, {"coins": 42, "player": {"hp": 7}})
    result = inspect_save_file(save)
    assert result["format"] == "es3_json"
    assert result["fields"]["coins"] == 42
    assert result["fields"]["player.hp"] == 7


def test_unknown_binary_degrades_safely(tmp_path: Path) -> None:
    rng = random.Random(7)
    save = tmp_path / "game.save"
    save.write_bytes(b"\x8a\x1b\x8d\x81" + bytes(rng.randrange(256) for _ in range(256)))
    before = _sha256(save)

    result = inspect_save_file(save)

    assert result["format"] == "unknown_binary"
    assert result["fields"] == {"signature_hex": save.read_bytes()[:16].hex()}
    assert any("renpy_save" in w for w in result["warnings"])
    assert result["sha256"] == before
    assert _sha256(save) == before


def test_random_binary_no_deserialization(tmp_path: Path) -> None:
    rng = random.Random(1)
    save = tmp_path / "blob.bin"
    save.write_bytes(bytes(rng.randrange(256) for _ in range(1024)))
    result = inspect_save_file(save)
    assert result["format"] == "unknown_binary"
    assert result["truncated"] is False
    assert result["fields"] == {"signature_hex": result["fields"]["signature_hex"]}


def test_deep_json_truncated(tmp_path: Path) -> None:
    save = tmp_path / "save9.json"
    deep: dict = {"leaf": 1}
    for _ in range(MAX_JSON_DEPTH + 10):
        deep = {"n": deep}
    save.write_text(json.dumps(deep), encoding="utf-8")

    result = inspect_save_file(save)

    assert result["format"] == "rpgmaker_mv_mz_json"
    assert result["truncated"] is True
    assert any("depth" in w for w in result["warnings"])


def test_oversized_file_truncated(tmp_path: Path) -> None:
    save = tmp_path / "save_huge.json"
    payload = b'{"gold":1,"pad":"' + b"x" * (MAX_FILE_SIZE) + b'"}'
    save.write_bytes(payload)

    result = inspect_save_file(save)

    assert result["truncated"] is True
    assert result["size"] > MAX_FILE_SIZE
    assert any("exceeds" in w for w in result["warnings"])


def test_long_string_and_big_array_truncated(tmp_path: Path) -> None:
    save = tmp_path / "save2.json"
    data = {"note": "x" * (MAX_STRING_LENGTH + 1), "arr": list(range(MAX_ARRAY_ELEMENTS + 1))}
    _write_json(save, data)

    result = inspect_save_file(save)

    assert result["truncated"] is True
    assert result["fields"]["note"] == "x" * MAX_STRING_LENGTH
    assert len({k.split("[")[0] for k in result["fields"] if k.startswith("arr")}) == 1
    assert len(result["fields"].get("note", "")) == MAX_STRING_LENGTH


def test_missing_file_no_crash(tmp_path: Path) -> None:
    result = inspect_save_file(tmp_path / "nope.json")
    assert result["sha256"] == ""
    assert any("does not exist" in w for w in result["warnings"])


def test_inspect_location_directory(tmp_path: Path) -> None:
    _write_json(tmp_path / "save1.json", SAMPLE)
    _write_json(tmp_path / "save2.json", {"gold": 5})
    (tmp_path / "junk.dat").write_bytes(b"\x00\x01\x02")

    summary = inspect_save_location(tmp_path)

    assert set(summary["files"]) == {"save1.json", "save2.json", "junk.dat"}
    assert summary["files"]["save1.json"]["fields"]["gold"] == 12345
    assert summary["files"]["junk.dat"]["format"] == "unknown_binary"
    assert summary["truncated"] is False


def _module_source() -> str:
    return Path(save_inspect.__file__).read_text(encoding="utf-8")


def test_source_has_no_forbidden_deserialization() -> None:
    src = _module_source()
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = getattr(func, "attr", getattr(func, "id", ""))
            mod = (
                func.value.id
                if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
                else ""
            )
            # 禁止 pickle.loads / marshal.loads / eval / exec；json.loads 允许
            assert not (mod in {"pickle", "marshal"} and name == "loads"), "forbidden module use"
            if mod == "":
                assert name not in {"eval", "exec", "compile"}, f"forbidden call: {name}"
            if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                assert func.value.id not in {"pickle", "marshal"}, "forbidden module use"
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            mods = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
            )
            assert not any(m.split(".")[0] in {"pickle", "marshal"} for m in mods)


def test_source_has_no_write_file_calls() -> None:
    tree = ast.parse(_module_source())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = getattr(func, "attr", getattr(func, "id", ""))
            assert not name.startswith(("write", "mkdir", "rename", "unlink", "replace")), name
            if name == "open":
                assert len(node.args) == 2, "open() must pass explicit read mode"
                mode = node.args[1]
                assert isinstance(mode, ast.Constant) and mode.value in {"rb", "r"}
            if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                assert func.value.id != "Path" or func.attr in {
                    "is_file",
                    "is_dir",
                    "stat",
                    "iterdir",
                    "suffix",
                    "name",
                }


def test_nonexistent_path_location(tmp_path: Path) -> None:
    summary = inspect_save_location(tmp_path / "missing_dir")
    assert summary["files"] == {}
    assert summary["warnings"]


@pytest.mark.parametrize("fmt_input", ["save3.rpgsave", "SAVE4.rpgsave"])
def test_rpgsave_case_insensitive(tmp_path: Path, fmt_input: str) -> None:
    save = tmp_path / fmt_input
    save.write_bytes(base64.b64encode(zlib.compress(b'{"k":1}')))
    result = inspect_save_file(save)
    assert result["format"] == "rpgmaker_mv_mz_json"
    assert result["fields"]["k"] == 1
