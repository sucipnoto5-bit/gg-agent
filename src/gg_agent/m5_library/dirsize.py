"""目录逻辑字节数。开发版可选 Rust，未构建或扫描失败时整目录重算。"""

from __future__ import annotations

import ctypes
import os
import stat
import sys
from functools import cache
from pathlib import Path


def _plain_dir(info: os.stat_result) -> bool:
    return stat.S_ISDIR(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def scan_dir(path: Path) -> bool:
    try:
        return _plain_dir(path.lstat())
    except OSError:
        # 不存在、不是目录、读不了（权限/长路径）都算「扫不了」
        return False


def python_dir_size(root: Path, *, exclude_dot: bool = False) -> int:
    if not scan_dir(root):
        return 0
    pending = [root]
    total = 0
    while pending:
        try:
            entries = os.scandir(pending.pop())
        except OSError:
            # 目录中途消失、权限不够：这一层跳过，不拖垮整个报告
            continue
        with entries:
            for entry in entries:
                if exclude_dot and entry.name.startswith("."):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    total += info.st_size
                elif _plain_dir(info):
                    pending.append(Path(entry.path))
    return total


def native_path(path: str) -> str:
    r"""Windows 超 240 字符的路径加 \\?\ 前缀（绕过 MAX_PATH，不依赖注册表），
    其余平台原样。和 library.normalize_path 同一口径。"""
    if sys.platform == "win32" and len(path) > 240 and not path.startswith("\\\\?\\"):
        return "\\\\?\\" + path
    return path


@cache
def _load_native():
    # 只认源码树的 release 产物，不从工作区、当前目录或 PATH 搜索动态库。
    source = Path(__file__).resolve().parents[2]
    if source.name != "src" or getattr(sys, "frozen", False):
        return None
    crate = source.parent / "native" / "dirsize"
    if not (crate / "Cargo.toml").is_file():
        return None
    name = {"win32": "gga_dirsize.dll", "darwin": "libgga_dirsize.dylib"}.get(
        sys.platform, "libgga_dirsize.so"
    )
    try:
        fn = ctypes.CDLL(str(crate / "target" / "release" / name)).gga_dir_size_v1
    except (OSError, AttributeError):
        return None
    fn.argtypes = [ctypes.c_char_p, ctypes.c_uint8]
    fn.restype = ctypes.c_int64
    return fn


def dir_size(root: Path, *, exclude_dot: bool = False) -> int:
    if os.environ.get("GG_AGENT_RUST_SCAN") == "1":
        fn = _load_native()
        if fn is not None:
            path = native_path(str(root))
            if "\0" not in path:
                try:
                    size = fn(path.encode("utf-8"), exclude_dot)
                except UnicodeEncodeError:
                    pass
                else:
                    if size >= 0:
                        return size
    return python_dir_size(root, exclude_dot=exclude_dot)
