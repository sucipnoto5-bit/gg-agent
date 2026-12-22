"""aria2 RPC 接入：直链多连接下载 + BT/磁力（#37 第二、三项）。

架构定位：aria2 是直链保底引擎——装了就走多连接（默认 8 连接），没装
自动退回标准库单连接（direct_download），调用方行为不变。

RPC 会话按次起停：每次下载拉起一个 aria2c --enable-rpc 进程（随机端口
+ 随机 secret），JSON-RPC addUri 后轮询 tellStatus 直到完成/失败，结束
后 shutdown 收进程。密钥与端口都随机，不与常驻实例冲突。

BT/磁力（第三项）：magnet: 链接与 .torrent URL 走 download_torrent，
aria2 内置 BT/DHT 支持，seed-ratio=0 下完不播种。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import secrets
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from gg_agent.m1_downloader.fallback import direct_download


class Aria2Error(RuntimeError):
    """aria2 下载失败：errorMessage 如实透传，不吞不猜。"""


def aria2_available() -> bool:
    """aria2c 在 PATH 上才算可用；不在就退标准库直链，行为不变。"""
    return shutil.which("aria2c") is not None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("gbk", errors="replace")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _url_filename(url: str) -> str:
    name = urllib.parse.urlparse(url).path.rsplit("/", 1)[-1]
    return urllib.parse.unquote(name) or "download.bin"


def download_url(
    url: str,
    dest: str | Path,
    *,
    expected_sha256: str | None = None,
    on_progress=None,
    timeout: float = 600,
) -> Path:
    """URL 下载统一入口：有 aria2 走多连接，没有走标准库单连接。

    两边行为对齐：完成即落最终名；expected_sha256 不匹配抛 ValueError
    并保留已下载文件供排查。
    """
    if aria2_available():
        dest = Path(dest)
        return download(
            url,
            dest.parent,
            filename=dest.name,
            expected_sha256=expected_sha256,
            on_progress=on_progress,
            timeout=timeout,
        )
    return direct_download(
        url, dest, expected_sha256=expected_sha256, on_progress=on_progress, timeout=timeout
    )


def download(
    url: str,
    dest_dir: str | Path,
    *,
    filename: str | None = None,
    expected_sha256: str | None = None,
    connections: int = 8,
    on_progress=None,
    timeout: float = 600,
) -> Path:
    """直链多连接下载：RPC 会话按次起停，完成即落最终名。"""
    if not aria2_available():
        raise Aria2Error("aria2c 不在 PATH 上")
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = filename or _url_filename(url)

    exe = shutil.which("aria2c")
    port = _free_port()
    secret = secrets.token_hex(16)
    proc = subprocess.Popen(
        [
            exe,
            "--enable-rpc",
            f"--rpc-listen-port={port}",
            f"--rpc-secret={secret}",
            "--dir",
            str(dest_dir),
            "--continue=true",
            "--allow-overwrite=true",
            "--auto-file-renaming=false",
            "--file-allocation=none",
            "--quiet",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        gid = _rpc_add(proc, port, secret, url, out, connections, timeout, bt=False)
        _wait_done(proc, port, secret, gid, on_progress, timeout)
        path = dest_dir / out
        if not path.exists():
            raise Aria2Error(f"aria2 报完成但产物缺失：{path}")
        if expected_sha256 and _sha256_file(path) != expected_sha256:
            raise ValueError("SHA256 校验失败，保留已下载文件供排查")
        return path
    finally:
        _shutdown(proc, port, secret)


def download_torrent(
    torrent: str,
    dest_dir: str | Path,
    *,
    on_progress=None,
    timeout: float = 3600,
) -> list[Path]:
    """BT/磁力下载：magnet:?xt=… 或 .torrent 的 URL/本地路径。

    aria2 内置 BT/DHT；seed-ratio=0 下完不播种。返回落盘的文件列表。
    """
    if not aria2_available():
        raise Aria2Error("aria2c 不在 PATH 上")
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    exe = shutil.which("aria2c")
    port = _free_port()
    secret = secrets.token_hex(16)
    proc = subprocess.Popen(
        [
            exe,
            "--enable-rpc",
            f"--rpc-listen-port={port}",
            f"--rpc-secret={secret}",
            "--dir",
            str(dest_dir),
            "--seed-ratio=0",
            "--file-allocation=none",
            "--quiet",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        gid = _rpc_add(proc, port, secret, torrent, "", 0, timeout, bt=True)
        files = _wait_bt(proc, port, secret, gid, on_progress, timeout)
        return [dest_dir / f for f in files]
    finally:
        _shutdown(proc, port, secret)


def _rpc_add(proc, port, secret, url, out, connections, timeout, bt=False):
    """等 RPC 就绪后 addUri，返回 gid。连接被拒等下一轮，进程死了如实报错。"""
    deadline = time.time() + 30
    last = ""
    while time.time() < deadline:
        if proc.poll() is not None:
            raise Aria2Error(f"aria2c 启动后立刻退出 rc={proc.returncode}")
        try:
            if bt:
                result = _rpc_call(port, secret, "aria2.addUri", [[url], {"seed-ratio": "0"}])
            else:
                options = {
                    "out": out,
                    "max-connection-per-server": str(connections),
                    "split": str(connections),
                    "continue": "true",
                    "allow-overwrite": "true",
                    "auto-file-renaming": "false",
                    "file-allocation": "none",
                }
                result = _rpc_call(port, secret, "aria2.addUri", [[url], options])
            return result["gid"]
        except urllib.error.URLError:
            last = "RPC 未就绪"  # 连接被拒：aria2c 的 RPC 还没起来，等下一轮
        time.sleep(0.3)
    raise Aria2Error(f"aria2 RPC 30 秒未就绪：{last}")


def _wait_done(proc, port, secret, gid, on_progress, timeout):
    deadline = time.time() + timeout
    last_call = 0.0
    while time.time() < deadline:
        if proc.poll() is not None:
            raise Aria2Error(f"aria2c 进程意外退出 rc={proc.returncode}")
        try:
            st = _rpc_call(port, secret, "aria2.tellStatus", [gid])
        except (urllib.error.URLError, Aria2Error):
            time.sleep(0.5)  # 单次查询失败不终止，下一轮再问
            continue
        status = st.get("status")
        if on_progress:
            total = int(st.get("totalLength") or 0)
            done = int(st.get("completedLength") or 0)
            if time.time() - last_call >= 0.5:
                last_call = time.time()
                with contextlib.suppress(Exception):  # 进度回调不能杀正事
                    on_progress(done, total or None)
        if status == "complete":
            return st.get("files", [{}])[0].get("path") or ""
        if status == "error":
            raise Aria2Error(st.get("errorMessage") or "aria2 下载失败")
        time.sleep(0.5)
    raise Aria2Error(f"aria2 下载超时（{timeout}s）")


def _wait_bt(proc, port, secret, gid, on_progress, timeout):
    deadline = time.time() + timeout
    last_call = 0.0
    while time.time() < deadline:
        if proc.poll() is not None:
            raise Aria2Error(f"aria2c 进程意外退出 rc={proc.returncode}")
        try:
            st = _rpc_call(port, secret, "aria2.tellStatus", [gid])
        except (urllib.error.URLError, Aria2Error):
            time.sleep(0.5)
            continue
        status = st.get("status")
        if on_progress:
            total = int(st.get("totalLength") or 0)
            done = int(st.get("completedLength") or 0)
            if time.time() - last_call >= 0.5:
                last_call = time.time()
                with contextlib.suppress(Exception):
                    on_progress(done, total or None)
        # BT 的「完成」看状态：seeder 不足时 status 会长期 active，交给
        # 调用方的 timeout 兜底，这里不猜。
        if status == "complete":
            return [f["path"] for f in st.get("files", []) if f.get("path")]
        time.sleep(0.5)
    raise Aria2Error(f"BT 下载超时（{timeout}s）")


def _rpc_call(port: int, secret: str, method: str, params: list) -> dict:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/jsonrpc",
        data=json.dumps(
            {"jsonrpc": "2.0", "id": "gg", "method": method, "params": [f"token:{secret}"] + params}
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.load(resp)
    if "error" in data:
        raise Aria2Error(data["error"].get("message", "aria2 RPC 错误"))
    return data.get("result") or {}


def _shutdown(proc: subprocess.Popen, port: int, secret: str) -> None:
    """礼貌收尾：RPC shutdown → 等退出 → 超时强杀。"""
    with contextlib.suppress(Exception):
        _rpc_call(port, secret, "aria2.shutdown", [])
    with contextlib.suppress(Exception):
        proc.wait(timeout=5)
    if proc.poll() is None:
        proc.terminate()
