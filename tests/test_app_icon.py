"""窗口/任务栏图标一致性回归：icon.ico 必须与界面同款 G 标同源。

背景：2026-12-24 `8047db3` 回滚 `d3000d9` 时把 `icon.ico`/`icon.png`
一并还原成 Tauri 脚手架默认蓝方块图标，导致 exe 标题栏、任务栏与侧栏
G 标不一致。此测试用纯标准库解析 ICO，锁住规范图标来源，防止再次回滚。
"""

import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ICON_DIR = ROOT / "src-tauri" / "icons"
CANONICAL_MARK = ICON_DIR / "128x128@2x.png"


def ico_png_frames(path: Path) -> dict[int, bytes]:
    data = path.read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", data, 0)
    assert (reserved, kind) == (0, 1)
    frames: dict[int, bytes] = {}
    offset = 6
    for _ in range(count):
        w, h, _colors, _reserved, _planes, _bpp, size, image_offset = struct.unpack_from(
            "<BBBBHHII", data, offset
        )
        blob = data[image_offset : image_offset + size]
        assert blob[:8] == b"\x89PNG\r\n\x1a\n"
        frames[w or 256] = blob
        offset += 16
    return frames


def test_ico_uses_canonical_g_mark():
    frames = ico_png_frames(ICON_DIR / "icon.ico")
    assert {16, 24, 32, 48, 64, 256}.issubset(frames)
    assert frames[256] == CANONICAL_MARK.read_bytes()


def test_icon_png_matches_ico_largest_frame():
    frames = ico_png_frames(ICON_DIR / "icon.ico")
    icon_png = (ICON_DIR / "icon.png").read_bytes()
    assert icon_png[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack_from(">II", icon_png, 16) == (512, 512)
    # 两者同源同款 G 标；512 版本与 256 版本各自独立但视觉一致。
    assert len(icon_png) > len(frames[256])
