"""外部导入壁纸的磁盘仓库：流式落盘、HTTP Range 读取、后台进度化软删除。

只管理工作区 `.wallpapers/` 下的导入壁纸；内置壁纸是前端静态资源，根本不进入
这个仓库，因此「删除壁纸」永远碰不到内置壁纸。删除走 core.safety.recycle 移入
工作区 `.quarantine`（同盘移动，可恢复），不真删用户文件。

Windows 占用处理：正在播放的壁纸会被 `<video>` 与侧车流式响应同时持有句柄，
直接 rename 会触发 WinError 32。后台卸载任务会：
1. 先把壁纸标记为卸载中，拒绝新的媒体请求并通知进行中的流立即中断关闭文件；
2. 等活跃流计数归零并留出浏览器关闭 TCP 的宽限时间；
3. 对 WinError 32/5 做退避重试；全部成功后才从 index.json 移除条目。
同一壁纸重复触发卸载幂等返回同一个后台任务，绝不并发重复删除。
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
from collections.abc import Iterator
from pathlib import Path

from gg_agent.core.safety import recycle

# 单个壁纸上传上限 16 GB：只为挡住异常请求，远大于 1 GB 的 4K 长视频可正常导入。
MAX_UPLOAD_BYTES = 16 * 1024**3
CHUNK_BYTES = 4 * 1024**2
MAX_POSTER_CHARS = 900_000
MAX_DELETE_ATTEMPTS = 12
JOB_RETENTION_SECONDS = 30 * 60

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


def _retry_sleep(seconds: float) -> None:
    time.sleep(seconds)


def _is_lock_error(exc: OSError) -> bool:
    winerror = getattr(exc, "winerror", None)
    return isinstance(exc, PermissionError) or winerror in (5, 32, 33)


class WallpaperStore:
    def __init__(self, root: str | Path, quarantine_dir: str | Path):
        self.root = Path(root)
        self.quarantine_dir = Path(quarantine_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.index_path = self.root / "index.json"
        self._lock = threading.RLock()
        self._io_cond = threading.Condition(self._lock)
        self._active_streams: dict[str, int] = {}
        self._deleting: set[str] = set()
        self._jobs: dict[str, dict] = {}
        self._job_by_wall: dict[str, str] = {}

    def _load(self) -> list[dict]:
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        return [x for x in data if isinstance(x, dict) and _ID_RE.match(str(x.get("id", "")))]

    def _save(self, items: list[dict]) -> None:
        # 唯一临时文件名避免并发写冲突；Windows 杀软/索引器短暂占用时做轻量重试
        tmp = self.root / f"index.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(3)}.tmp"
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
        try:
            for attempt in range(6):
                try:
                    os.replace(tmp, self.index_path)
                    return
                except OSError as exc:
                    if not _is_lock_error(exc) or attempt == 5:
                        raise
                    time.sleep(0.05 * (attempt + 1))
        finally:
            with contextlib.suppress(Exception):
                if tmp.exists():
                    recycle(tmp, self.quarantine_dir, max_recycle_bytes=16 * 1024**2)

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
            if wid in self._deleting:
                raise WallpaperError(409, "wallpaper_deleting", "壁纸正在卸载中，请稍候")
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

    # ---------- 流占用追踪：卸载前先让视频流关闭句柄 ----------

    def is_deleting(self, wid: str) -> bool:
        with self._lock:
            return wid in self._deleting

    @contextlib.contextmanager
    def stream_guard(self, wid: str) -> Iterator[None]:
        """媒体流读取期间登记活跃计数；若开始卸载则拒绝新流并让旧流尽快退出。"""
        with self._io_cond:
            if wid in self._deleting:
                raise WallpaperError(409, "wallpaper_deleting", "壁纸正在卸载中")
            self._active_streams[wid] = self._active_streams.get(wid, 0) + 1
        try:
            yield
        finally:
            with self._io_cond:
                left = self._active_streams.get(wid, 1) - 1
                if left <= 0:
                    self._active_streams.pop(wid, None)
                else:
                    self._active_streams[wid] = left
                self._io_cond.notify_all()

    # ---------- 后台卸载任务（幂等 + 进度查询） ----------

    def start_delete(self, wid: str) -> dict:
        if not _ID_RE.match(wid or ""):
            raise WallpaperError(404, "not_found", "壁纸不存在或已被移除")
        with self._lock:
            self._prune_jobs_locked()
            existing_id = self._job_by_wall.get(wid)
            if existing_id and existing_id in self._jobs:
                existing = self._jobs[existing_id]
                if existing["status"] in ("queued", "running", "done"):
                    return dict(existing)
            found = self._find(wid)
            if not found:
                raise WallpaperError(404, "not_found", "壁纸不存在或已被移除")
            item = found[0][found[1]]
            self._deleting.add(wid)
            now = round(time.time(), 3)
            job = {
                "id": secrets.token_hex(8),
                "wallpaper_id": wid,
                "name": item.get("name") or "外部壁纸",
                "status": "queued",
                "progress": 3,
                "stage": "已提交卸载，准备释放壁纸文件占用…",
                "error": None,
                "error_code": None,
                "created_at": now,
                "updated_at": now,
            }
            self._jobs[job["id"]] = job
            self._job_by_wall[wid] = job["id"]
        threading.Thread(
            target=self._run_delete_job,
            args=(job["id"], wid),
            name=f"wallpaper-uninstall-{wid[:6]}",
            daemon=True,
        ).start()
        return dict(job)

    def get_job(self, job_id: str) -> dict | None:
        with self._lock:
            job = self._jobs.get(job_id or "")
            return dict(job) if job else None

    def list_jobs(self) -> list[dict]:
        with self._lock:
            self._prune_jobs_locked()
            jobs = sorted(self._jobs.values(), key=lambda j: j["created_at"])
            return [dict(j) for j in jobs]

    def _prune_jobs_locked(self) -> None:
        now = time.time()
        stale = [
            jid
            for jid, j in self._jobs.items()
            if j["status"] in ("done", "error") and now - j["updated_at"] > JOB_RETENTION_SECONDS
        ]
        for jid in stale:
            wid = self._jobs[jid]["wallpaper_id"]
            self._jobs.pop(jid, None)
            if self._job_by_wall.get(wid) == jid:
                self._job_by_wall.pop(wid, None)

    def _update_job(self, job_id: str, **fields) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.update(fields)
            job["updated_at"] = round(time.time(), 3)

    def _execute_removal(self, wid: str, job_id: str | None = None) -> None:
        """释放句柄 → recycle 进隔离区（带占用重试）→ 从索引移除。失败不丢索引。"""

        def report(progress: int, stage: str) -> None:
            if job_id is not None:
                self._update_job(job_id, progress=progress, stage=stage)

        try:
            if job_id is not None:
                self._update_job(
                    job_id,
                    status="running",
                    progress=12,
                    stage="已停止壁纸播放，正在关闭后台视频流…",
                )
            # 1) 等侧车进行中的流循环（每 512KB 检查一次卸载标记）关闭文件句柄
            deadline = time.monotonic() + 5.0
            with self._io_cond:
                while self._active_streams.get(wid, 0) > 0 and time.monotonic() < deadline:
                    remaining = deadline - time.monotonic()
                    self._io_cond.wait(timeout=min(0.1, max(0.01, remaining)))
                # 宽限时间让浏览器网络栈完成 TCP 关闭（前端此时已卸载 video）
            report(28, "后台视频流已断开，等待系统释放文件句柄…")
            time.sleep(0.2)

            # 2) 移动文件进隔离区；若仍被外部程序/延迟句柄占用（WinError 32/5）做退避重试
            for attempt in range(1, MAX_DELETE_ATTEMPTS + 1):
                found = self.file_path(wid)
                if found is None or not found[0].is_file():
                    break
                path = found[0]
                try:
                    recycle(path, self.quarantine_dir, max_recycle_bytes=MAX_UPLOAD_BYTES)
                    break
                except Exception as exc:
                    # 外部工具已把文件拿走/删除且磁盘上已不存在：视为完成，继续清理索引
                    if not path.exists() and not (isinstance(exc, OSError) and _is_lock_error(exc)):
                        break
                    if not isinstance(exc, OSError) or not _is_lock_error(exc):
                        raise WallpaperError(
                            500, "wallpaper_uninstall_failed", f"壁纸移入隔离区失败：{exc}"
                        ) from exc
                    if attempt == MAX_DELETE_ATTEMPTS:
                        raise WallpaperError(
                            409,
                            "file_in_use",
                            "壁纸文件仍被其他程序占用（已自动重试多次），请关闭正在播放它的窗口后点「重试」。",
                        ) from exc
                    pct = min(82, 32 + attempt * 4)
                    report(
                        pct,
                        "检测到文件被其他程序占用，正在自动重试"
                        f"（第 {attempt}/{MAX_DELETE_ATTEMPTS} 次）…",
                    )
                    _retry_sleep(min(1.5, 0.25 * attempt))

            # 3) 文件已进隔离区（或已不存在），最后从仓库索引移除
            report(90, "文件已移入隔离区，正在更新壁纸仓库…")
            with self._lock:
                found = self._find(wid)
                if found:
                    items, idx = found
                    items.pop(idx)
                    self._save(items)
        finally:
            with self._io_cond:
                self._deleting.discard(wid)
                self._io_cond.notify_all()

    def _run_delete_job(self, job_id: str, wid: str) -> None:
        try:
            self._execute_removal(wid, job_id)
        except WallpaperError as e:
            self._update_job(job_id, status="error", error=e.message, error_code=e.code)
            return
        except Exception as e:
            self._update_job(
                job_id,
                status="error",
                error=f"卸载壁纸时出错：{type(e).__name__}: {e}",
                error_code="wallpaper_uninstall_failed",
            )
            return
        self._update_job(
            job_id,
            status="done",
            progress=100,
            stage="已从壁纸仓库移除（文件已移入隔离区，可恢复）",
            error=None,
            error_code=None,
        )

    def delete(self, wid: str) -> bool:
        """同步卸载接口（保留给内部/测试直接调用）：幂等串行、带句柄释放与占用重试。"""
        if not _ID_RE.match(wid or ""):
            return False
        with self._lock:
            if wid in self._deleting:
                # 已在卸载：等后台完成后返回其移除结果，不并发重复搬文件
                job_id = self._job_by_wall.get(wid)
                deadline = time.monotonic() + 25.0
                while job_id and time.monotonic() < deadline:
                    job = self._jobs.get(job_id)
                    if job and job["status"] in ("done", "error"):
                        return job["status"] == "done"
                    time.sleep(0.05)
                return self._find(wid) is None
            if not self._find(wid):
                return False
            self._deleting.add(wid)
        try:
            self._execute_removal(wid)
        finally:
            with self._lock:
                self._deleting.discard(wid)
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
