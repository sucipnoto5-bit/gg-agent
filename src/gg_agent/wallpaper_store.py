"""外部导入壁纸的磁盘仓库：流式落盘、HTTP Range 读取、软删除进隔离区。

只管理工作区 `.wallpapers/` 下的导入壁纸；内置壁纸是前端静态资源，根本不进入
这个仓库，因此「删除壁纸」永远碰不到内置壁纸。删除走 core.safety.recycle 移入
工作区 `.quarantine`（同盘 rename，瞬时完成且可恢复），不真删用户文件。
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import shutil
import threading
import time
from pathlib import Path

from gg_agent.core.safety import recycle

# 单个壁纸上传上限 16 GB：只为挡住异常请求，远大于 1 GB 的 4K 长视频可正常导入。
MAX_UPLOAD_BYTES = 16 * 1024**3
CHUNK_BYTES = 4 * 1024**2
MAX_POSTER_CHARS = 900_000

ALLOWED_EXTS: dict[str, set[str]] = {
    "image": {"png", "jpg", "jpeg", "webp", "avif", "bmp"},
    "animated": {"gif", "webp"},
    "video": {"mp4", "webm", "mov", "m4v"},
}
DEFAULT_EXT = {"image": "jpg", "animated": "gif", "video": "mp4"}
MIME_BY_EXT = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "avif": "image/avif",
    "bmp": "image/bmp",
    "gif": "image/gif",
    "mp4": "video/mp4",
    "webm": "video/webm",
    "mov": "video/quicktime",
    "m4v": "video/mp4",
}
_ID_RE = re.compile(r"^[0-9a-f]{16}$")
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


class WallpaperError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class RangeError(Exception):
    pass


def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """解析单段 HTTP Range，返回闭区间 (start, end)；无 Range 返回 None（全文）。"""
    if not header:
        return None
    m = _RANGE_RE.fullmatch(header.strip())
    if not m or size <= 0:
        raise RangeError(header)
    start_s, end_s = m.group(1), m.group(2)
    if not start_s and not end_s:
        raise RangeError(header)
    if not start_s:  # bytes=-N：末尾 N 字节
        suffix = int(end_s)
        if suffix <= 0:
            raise RangeError(header)
        start, end = max(0, size - suffix), size - 1
    else:
        start = int(start_s)
        if start >= size:
            raise RangeError(header)
        end = int(end_s) if end_s else size - 1
        if end < start:
            raise RangeError(header)
        end = min(end, size - 1)
    return start, end


class WallpaperStore:
    def __init__(self, root: str | Path, quarantine_dir: str | Path):
        self.root = Path(root)
        self.quarantine_dir = Path(quarantine_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.index_path = self.root / "index.json"
        self._lock = threading.RLock()

    def _load(self) -> list[dict]:
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        return [x for x in data if isinstance(x, dict) and _ID_RE.match(str(x.get("id", "")))]

    def _save(self, items: list[dict]) -> None:
        tmp = self.root / "index.json.tmp"
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.index_path)

    def list(self) -> list[dict]:
        with self._lock:
            return [dict(item) for item in self._load()]

    def _find(self, wid: str) -> tuple[list[dict], int] | None:
        if not _ID_RE.match(wid or ""):
            return None
        items = self._load()
        for i, item in enumerate(items):
            if item.get("id") == wid:
                return items, i
        return None

    def save_stream(
        self,
        stream,
        length: int,
        *,
        name: str,
        kind: str,
        width: int = 0,
        height: int = 0,
    ) -> dict:
        if kind not in ALLOWED_EXTS:
            raise WallpaperError(422, "invalid_filter", "壁纸类型只能是 image/animated/video")
        if not isinstance(length, int) or length <= 0:
            raise WallpaperError(422, "invalid_filter", "壁纸文件不能为空")
        if length > MAX_UPLOAD_BYTES:
            raise WallpaperError(413, "body_too_large", "单个壁纸文件不能超过 16 GB")
        free = shutil.disk_usage(self.root).free
        if length > max(0, free - 64 * 1024**2):
            raise WallpaperError(422, "disk_full", "磁盘剩余空间不足，放不下这个壁纸文件")

        clean_name = Path(name or "").name.strip()[:120] or "我的壁纸"
        ext = Path(clean_name).suffix.lower().lstrip(".")
        if ext not in ALLOWED_EXTS[kind]:
            ext = DEFAULT_EXT[kind]
        wid = secrets.token_hex(8)
        part = self.root / f"{wid}.part"
        final = self.root / f"{wid}.{ext}"

        remaining = length
        try:
            with open(part, "wb") as out:
                while remaining > 0:
                    chunk = stream.read(min(CHUNK_BYTES, remaining))
                    if not chunk:
                        raise WallpaperError(422, "invalid_filter", "文件没传完整，请重新导入一次")
                    out.write(chunk)
                    remaining -= len(chunk)
            os.replace(part, final)
        except Exception:
            if part.is_file():
                with contextlib.suppress(Exception):
                    recycle(part, self.quarantine_dir, max_recycle_bytes=MAX_UPLOAD_BYTES)
            raise

        item = {
            "id": wid,
            "name": clean_name,
            "kind": kind,
            "ext": ext,
            "mime": MIME_BY_EXT[ext],
            "size": length,
            "poster": "",
            "width": max(0, int(width or 0)),
            "height": max(0, int(height or 0)),
            "created_at": round(time.time(), 3),
        }
        with self._lock:
            items = self._load()
            items.append(item)
            self._save(items)
        return dict(item)

    def set_meta(
        self,
        wid: str,
        *,
        poster: str = "",
        width: int | None = None,
        height: int | None = None,
    ) -> dict | None:
        if not isinstance(poster, str) or len(poster) > MAX_POSTER_CHARS:
            raise WallpaperError(422, "invalid_filter", "缩略图数据太大或格式不对")
        if poster and not poster.startswith("data:image/"):
            raise WallpaperError(422, "invalid_filter", "缩略图必须是图片 data URL")
        with self._lock:
            found = self._find(wid)
            if not found:
                return None
            items, idx = found
            item = items[idx]
            item["poster"] = poster
            if isinstance(width, int) and width >= 0:
                item["width"] = width
            if isinstance(height, int) and height >= 0:
                item["height"] = height
            self._save(items)
            return dict(item)

    def delete(self, wid: str) -> bool:
        """把外部导入壁纸从仓库移出（文件软删除进隔离区），内置壁纸不在此仓库。"""
        with self._lock:
            found = self._find(wid)
            if not found:
                return False
            items, idx = found
            path, _ = self.file_path(wid)
            if path is not None and path.is_file():
                recycle(path, self.quarantine_dir, max_recycle_bytes=MAX_UPLOAD_BYTES)
            items.pop(idx)
            self._save(items)
            return True

    def file_path(self, wid: str) -> tuple[Path, dict] | None:
        found = self._find(wid)
        if not found:
            return None
        item = found[0][found[1]]
        ext = str(item.get("ext", ""))
        if ext not in MIME_BY_EXT:
            return None
        p = self.root / f"{wid}.{ext}"
        resolved = p.resolve()
        if resolved.parent != self.root.resolve() or p.is_symlink() or not resolved.is_file():
            return None
        return resolved, item
