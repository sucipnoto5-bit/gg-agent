"""三路降级链的保底两路（D7）：直链续传下载 + 监控目录。

aria2 没装时标准库实现 Range 续传；aria2 在真机上可替换同一接口。
文案红线：只登自己的账号、下自己有权利的文件（driver.USER_NOTICE）。
"""

from __future__ import annotations

import contextlib
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from gg_agent.core.cancel import check_cancel
from gg_agent.core.safety import sha256_file


def safe_filename(url: str) -> str:
    name = urllib.parse.unquote(urllib.parse.urlparse(url).path.rstrip("/").split("/")[-1])
    name = name.replace("\\", "/").split("/")[-1].strip()
    return name if name not in ("", ".", "..") else "download.bin"


def encode_non_ascii_url(url: str) -> str:
    """直链 URL 里的非 ASCII 字符百分号编码（UTF-8）。

    真实中转/网盘的 raw_url 常带未编码的中文文件名，urllib 只收 ASCII
    URL、直接报 UnicodeEncodeError。这里只编码非 ASCII 字符，ASCII 结构
    （?、&、=、已编码的 %XX）一律原样保留，不重排已有转义。
    """
    return "".join(urllib.parse.quote(ch) if ord(ch) > 127 else ch for ch in url)


def health_check(url: str, timeout: float = 10) -> dict:
    """HEAD 探活，失败降级小字节 GET。"""
    url = encode_non_ascii_url(url)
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


_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _is_local_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return host in ("127.0.0.1", "localhost", "::1")


def direct_download(
    url: str,
    dest: str | Path,
    *,
    expected_sha256: str | None = None,
    timeout: float = 60,
    on_progress=None,
    should_cancel=None,
) -> Path:
    """直链下载：.part 续传（Range），完成后 SHA256 校验再落名。

    on_progress(已下字节, 总字节|None) 每块回调；服务器没给长度时总字节为
    None，GUI 显示已下量而不是编一个百分比。回调抛错不能杀下载。

    should_cancel 每块查一次（issue #57）：命中抛 JobCancelled，.part
    原样保留——取消不是删除，重试时 Range 续传接着下。落名前再查一次，
    免得用户点了取消文件却已经落名，状态和磁盘对不上。
    """
    check_cancel(should_cancel)
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    headers = {"Range": f"bytes={have}-"} if have else {}
    target_url = encode_non_ascii_url(url)
    req = urllib.request.Request(target_url, headers=headers)
    try:
        if _is_local_url(target_url):
            resp = _LOCAL_OPENER.open(req, timeout=timeout)
        else:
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
                check_cancel(should_cancel)  # 在 suppress 外面：取消必须真停
                out.write(chunk)
                done += len(chunk)
                if on_progress:
                    with contextlib.suppress(Exception):  # 进度回调不能杀正事
                        on_progress(done, total)
    check_cancel(should_cancel)
    if expected_sha256 and sha256_file(part) != expected_sha256:
        raise ValueError("SHA256 校验失败，保留 .part 供排查")
    part.replace(dest)
    return dest


# 下载工具的「还没下完」标记。只认 .part 会把暂停/限速中的
# Chrome、qBittorrent、MEGA 下载误判成新包（issue #37 评论）。
# .aria2 是 aria2 的同名控制文件：本体是最终名，控制文件在 = 没下完，
# aria2 完成时自删，所以它既是临时后缀、也是同名文件的未完成信号。
_TEMP_SUFFIXES = (
    ".part",
    ".partial",
    ".crdownload",
    ".download",
    ".opdownload",
    ".tmp",
    ".temp",
    ".!qb",
    ".bc!",
    ".mega",
    ".aria2",
)

# 可解压形态的后缀快路，和 m2 的入口判定对齐：常规包 + 分卷首/尾卷。
# 后缀不在表里的（图种、拼包、改名包）稳定后交给 m2 的 probe 认，
# 认不出（unknown / 普通 PE）就不报，免得 .txt、存档、截图也弹提示。
_ARCHIVE_SUFFIXES = (
    ".zip",
    ".7z",
    ".rar",
    ".iso",
    ".tar",
    ".tgz",
    ".tar.gz",
    ".gz",
    ".bz2",
    ".xz",
    ".zst",
    ".cab",
    ".apk",
    ".xp3",
)
_VOLUME_SUFFIX = re.compile(r"\.(?:\d{3}|r\d{2}|z\d{2})$")
# probe 会扫内嵌签名窗口；超大未知类型文件不值得为一次提示扫上百 MB，
# 这种文件用户手动去解压页选，入口判定不受影响。
_PROBE_MAX_BYTES = 256 << 20


def _is_temp_name(name: str) -> bool:
    return name.lower().endswith(_TEMP_SUFFIXES)


def _looks_extractable(p: Path, size: int) -> bool:
    name = p.name.lower()
    if name.endswith(_ARCHIVE_SUFFIXES) or _VOLUME_SUFFIX.search(name):
        return True
    if size > _PROBE_MAX_BYTES:
        return False
    # 延迟导入：m2 形态识别不依赖 m1，但别让下载模块的导入面无谓变宽。
    from gg_agent.m2_extractor.detect import probe

    try:
        return probe(p).format not in ("unknown", "pe")
    except OSError:
        return False  # 探测中途文件没了/读不了，这轮不报，下轮重判


class DirectoryWatcher:
    """监控目录：新包落稳后入队。轮询实现，无第三方依赖。

    完成判定是四件事叠加，单靠任何一件都会误报（issue #37）：
    临时后缀黑名单（含同名 .aria2 控制文件）、启动基线（已有文件
    不当新文件报）、(路径, 大小, mtime) 判定键（同名换版能重报）、
    大小+mtime 稳定窗口。只报可解压形态，默认只看顶层——「扔进
    downloads 区」的用户心智就是顶层，子目录递归要显式开。
    """

    def __init__(
        self,
        root: str | Path,
        stable_seconds: float = 10.0,
        *,
        recursive: bool = False,
        baseline: bool = True,
    ):
        self.root = Path(root)
        self.stable = stable_seconds
        self.recursive = recursive
        self._lock = threading.Lock()
        # _seen: 路径 -> ((大小, mtime_ns), 首次见到这个版本的时刻)
        self._seen: dict[Path, tuple[tuple[int, int], float]] = {}
        # _done/_rejected 记判定键而不是路径：同名换版是新键，能重报。
        self._done: set[tuple[Path, int, int]] = set()
        self._rejected: set[tuple[Path, int, int]] = set()
        if baseline:
            # 启动基线：现在已经躺在目录里的都算旧文件。侧车重启后
            # 不会把整个 downloads 区重新弹一遍；基线之后新增/换版才报。
            for p, size, mtime_ns in self._scan():
                if size > 0 and not _is_temp_name(p.name):
                    self._done.add((p, size, mtime_ns))

    def _scan(self) -> list[tuple[Path, int, int]]:
        """列出当前文件 (路径, 大小, mtime_ns)。逐项容错：

        列目录和 stat 之间文件被删/被下载工具改名是常态，任何一项
        抛 OSError 只跳过它自己，不能杀掉整轮 poll。符号链接跳过——
        指向区外的链接报出去，解压入口的四区校验也会拒。
        """
        out: list[tuple[Path, int, int]] = []
        stack = [self.root]
        while stack:
            current = stack.pop()
            try:
                with os.scandir(current) as it:
                    entries = list(it)
            except OSError:
                continue
            for entry in entries:
                try:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if self.recursive:
                            stack.append(Path(entry.path))
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                out.append((Path(entry.path), st.st_size, st.st_mtime_ns))
        return out

    def poll(self, now: float | None = None) -> list[Path]:
        now = time.time() if now is None else now
        with self._lock:
            if not self.root.is_dir():
                # 目录暂时不在（未建/盘没挂上）不清理状态，免得它
                # 回来时把旧文件全当新文件重报。
                return []
            entries = self._scan()
            present = {p for p, _, _ in entries}
            # 清掉已消失路径的状态：长跑不泄漏，删掉再下同名也能重报。
            self._seen = {p: v for p, v in self._seen.items() if p in present}
            self._done = {k for k in self._done if k[0] in present}
            self._rejected = {k for k in self._rejected if k[0] in present}

            ready: list[Path] = []
            for p, size, mtime_ns in entries:
                if size == 0 or _is_temp_name(p.name):
                    continue
                key = (p, size, mtime_ns)
                if key in self._done or key in self._rejected:
                    continue
                if p.with_name(f"{p.name}.aria2") in present:
                    # aria2 还在下：重置稳定计时，控制文件删掉后
                    # 还要再稳一个窗口才报，不抢跑。
                    self._seen[p] = ((size, mtime_ns), now)
                    continue
                prev = self._seen.get(p)
                if prev is None or prev[0] != (size, mtime_ns):
                    self._seen[p] = ((size, mtime_ns), now)
                elif now - prev[1] >= self.stable:
                    self._seen.pop(p, None)
                    if _looks_extractable(p, size):
                        self._done.add(key)
                        ready.append(p)
                    else:
                        self._rejected.add(key)
            return sorted(ready)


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
        from gg_agent.m1_downloader.aria2_client import download_url

        return {"route": "direct", "path": str(download_url(url, dest)), "errors": errors}
    if watcher is not None:
        return {"route": "watch", "ready": [str(p) for p in watcher.poll()], "errors": errors}
    return {"route": "none", "errors": errors + ["无可用路线，请手动下载到监控目录"]}
