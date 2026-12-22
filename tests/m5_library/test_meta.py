"""issue #58 meta/封面纯逻辑：图片头嗅探、文件名规则、字段校验、迁移。

真图片的端到端验证在 tests/test_library_meta_api.py（真 HTTP）；
这里 GIF/WebP/BMP 用按规范构造的文件头验尺寸解析分支。
"""

import struct

import pytest

from gg_agent.core import db
from gg_agent.m5_library import meta


def test_sniff_gif_webp_bmp_headers():
    gif = b"GIF89a" + struct.pack("<HH", 320, 448) + b"\x00" * 20
    info = meta.sniff_image(gif)
    assert (info.format, info.width, info.height) == ("gif", 320, 448)

    # WebP VP8X：宽高各 24 位小端存 (值-1)
    vp8x = (
        b"RIFF"
        + struct.pack("<I", 22)
        + b"WEBP"
        + b"VP8X"
        + struct.pack("<I", 10)
        + b"\x00\x00\x00\x00"
        + (399).to_bytes(3, "little")
        + (559).to_bytes(3, "little")
    )
    info = meta.sniff_image(vp8x)
    assert (info.format, info.width, info.height) == ("webp", 400, 560)

    # WebP VP8L：0x2f 签名后 14+14 位打包宽高-1
    bits = (319) | (447 << 14)
    vp8l = b"RIFF" + struct.pack("<I", 17) + b"WEBP" + b"VP8L" + struct.pack("<I", 5)
    vp8l += b"\x2f" + bits.to_bytes(4, "little")
    info = meta.sniff_image(vp8l)
    assert (info.format, info.width, info.height) == ("webp", 320, 448)

    bmp = b"BM" + b"\x00" * 12 + struct.pack("<Iii", 40, 400, -560) + b"\x00" * 28
    info = meta.sniff_image(bmp)
    assert (info.format, info.width, info.height) == ("bmp", 400, 560)


def test_sniff_rejects_garbage_and_truncated():
    assert meta.sniff_image(b"") is None
    assert meta.sniff_image(b"not an image at all........") is None
    assert meta.sniff_image(b"\x89PNG\r\n\x1a\n" + b"\x00" * 10) is None
    assert meta.sniff_image(b"\xff\xd8\xff\xda" + b"\x00" * 10) is None  # SOS 前无 SOF


def test_cover_rule_groups():
    assert meta.cover_rule_group("cover.png") == 0
    assert meta.cover_rule_group("Cover_01.JPG") == 0
    assert meta.cover_rule_group("jacket.webp") == 1
    assert meta.cover_rule_group("title_bg.png") == 2
    assert meta.cover_rule_group("thumbnail.gif") == 3
    assert meta.cover_rule_group("screenshot.png") is None
    assert meta.cover_rule_group("cover.txt") is None
    assert meta.cover_rule_group("cover") is None
    assert meta.cover_rule_group("mycover.png") is None


def test_validate_patch_cleans_and_rejects():
    out = meta.validate_meta_patch({"tags": [" A ", "a", "B"], "maker": "  "})
    assert out == {"tags": ["A", "B"], "maker": None}
    with pytest.raises(meta.MetaValidationError):
        meta.validate_meta_patch({"release_date": "2023-13-01"})
    with pytest.raises(meta.MetaValidationError):
        meta.validate_meta_patch({"nope": 1})


def test_migration_005_idempotent_and_columns(tmp_path):
    path = tmp_path / "gg.db"
    for _ in range(2):  # 重复 connect 不报错、不重复加列
        with db.connect(path) as conn:
            cols = [r[1] for r in conn.execute("PRAGMA table_info(installed_games)")]
    for col in ("maker", "title", "release_date", "tags", "memo", "cover_path"):
        assert cols.count(col) == 1
