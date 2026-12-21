"""三路降级链的保底两路（D7）：直链续传下载 + 监控目录。

aria2 没装时标准库实现 Range 续传；aria2 在真机上可替换同一接口。
文案红线：只登自己的账号、下自己有权利的文件（driver.USER_NOTICE）。
"""

from __future__ import annotations

import contextlib
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from gg_agent.core.safety import sha256_file


def safe_filename(url: str) -> str:
    name = urllib.parse.unquote(urllib.parse.urlparse(url).path.rstrip("/").split("/")[-1])
    name = name.replace("\\", "/").split("/")[-1].strip()
    return name if name not in ("", ".", "..") else "download.bin"


def health_check(url: str, timeout: float = 10) -> dict:
    """HEAD 探活，失败降级小字节 GET。"""
    for method in ("HEAD", "GET"):
        try:
            req = urllib.request.Request(
                url, method=method, headers={"Range": "bytes=0-0"} if method == "GET" else {}
            )
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return {
                    "ok": True,
                    "status": r.status,
                    "size": int(r.headers.get("Content-Length") or 0),
                }
        except Exception as e:
            last = str(e)
    return {"ok": False, "error": last}


def direct_download(
    url: str,
    dest: str | Path,
    *,
    expected_sha256: str | None = None,
    timeout: float = 60,
    on_progress=None,
) -> Path:
    """直链下载：.part 续传（Range），完成后 SHA256 校验再落名。

    on_progress(已下字节, 总字节|None) 每块回调；服务器没给长度时总字节为
    None，GUI 显示已下量而不是编一个百分比。回调抛错不能杀下载。
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    headers = {"Range": f"bytes={have}-"} if have else {}
    req = urllib.request.Request(url, headers=headers)
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        if e.code != 416:  # .part 已是完整文件时服务器回 416，不该当失败
            raise
        if expected_sha256 and sha256_file(part) != expected_sha256:
            raise ValueError("SHA256 校验失败，保留 .part 供排查") from e
        part.replace(dest)
        return dest
    with resp as r:
        mode = "ab" if have and r.status == 206 else "wb"
        done = have if mode == "ab" else 0
        length = r.headers.get("Content-Length")
        total = done + int(length) if length and str(length).isdigit() else None
        with open(part, mode) as out:
            while chunk := r.read(1 << 18):
                out.write(chunk)
                done += len(chunk)
                if on_progress:
                    with contextlib.suppress(Exception):  # 进度回调不能杀正事
                        on_progress(done, total)
    if expected_sha256 and sha256_file(part) != expected_sha256:
        raise ValueError("SHA256 校验失败，保留 .part 供排查")
    part.replace(dest)
    return dest


class DirectoryWatcher:
    """监控目录降级：新文件稳定（大小不变）后入队。轮询实现，无第三方依赖。"""

    def __init__(self, root: str | Path, stable_seconds: float = 2.0):
        self.root = Path(root)
        self.stable = stable_seconds
        self._seen: dict[Path, tuple[int, float]] = {}
        self._done: set[Path] = set()

    def poll(self, now: float | None = None) -> list[Path]:
        now = now or time.time()
        ready = []
        if not self.root.exists():
            return ready
        for p in self.root.rglob("*"):
            if not p.is_file() or p in self._done or p.suffix == ".part":
                continue
            size = p.stat().st_size
            prev = self._seen.get(p)
            if prev is None or prev[0] != size:
                self._seen[p] = (size, now)
            elif now - prev[1] >= self.stable:
                self._done.add(p)
                ready.append(p)
        return ready


def download_with_fallbacks(
    text: str, save_dir: str | Path, *, pan=None, watcher: DirectoryWatcher | None = None
) -> dict:
    """三路：pan-engine 主路 → 直链 → 监控目录。返回用了哪路和原因。"""
    errors = []
    if pan is not None:
        try:
            shares = pan.detect(text)
            if shares:
                return {"route": "pan-engine", "task": pan.download(shares[0], str(save_dir))}
            errors.append("pan-engine 未识别到分享")
        except Exception as e:
            errors.append(f"pan-engine: {e}")
    url = next((w for w in text.split() if w.startswith(("http://", "https://"))), None)
    if url and health_check(url)["ok"]:
        dest = Path(save_dir) / safe_filename(url)
        return {"route": "direct", "path": str(direct_download(url, dest)), "errors": errors}
    if watcher is not None:
        return {"route": "watch", "ready": [str(p) for p in watcher.poll()], "errors": errors}
    return {"route": "none", "errors": errors + ["无可用路线，请手动下载到监控目录"]}
