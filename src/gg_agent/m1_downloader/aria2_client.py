"""aria2 RPC 接入：直链多连接下载 + BT/磁力（#37 第二、三项）。

架构定位：aria2 是直链保底引擎——装了就走多连接（默认 8 连接，上限 16），
没装自动退回标准库单连接（direct_download），调用方行为不变。

RPC 会话按次起停：每次下载拉起一个 aria2c --enable-rpc 进程（随机端口；
secret 经 0600 权限的临时 conf 文件传入，不进进程命令行，防同机用户经
ps 读到；--conf-path 同时隔离用户 ~/.aria2 配置）。JSON-RPC addUri 后
轮询 tellStatus 直到完成/失败，结束后 shutdown 收进程（terminate →
wait → kill 全链）。

BT/磁力（第三项）：magnet: 与 .torrent URL 走 addUri（元数据 gid 的
followedBy 会带出内容下载 gid，逐级跟进）；本地 .torrent 走 addTorrent
（base64）。seed-time=0 下完即停播。注意：download_torrent 目前是库
函数，侧车端点未接线（跟进 #39）；#37 提的限速与队列也未实现，验收
口径不含。
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from gg_agent.core.safety import sha256_file
from gg_agent.m1_downloader.fallback import direct_download, safe_filename


class Aria2Error(RuntimeError):
    """aria2 下载失败：errorMessage 如实透传，不吞不猜。"""


def aria2_available() -> bool:
    """aria2c 在 PATH 上才算可用；不在就退标准库直链，行为不变。"""
    return shutil.which("aria2c") is not None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _url_filename(url: str) -> str:
    name = urllib.parse.urlparse(url).path.rsplit("/", 1)[-1]
    return safe_filename(urllib.parse.unquote(name) or "download.bin")


def download_url(
    url: str,
    dest: str | Path,
    *,
    expected_sha256: str | None = None,
    on_progress=None,
    timeout: float | None = None,
    should_cancel=None,
) -> Path:
    """URL 下载统一入口：有 aria2 走多连接，没有走标准库单连接。

    两边完成即落最终名；expected_sha256 不匹配抛 ValueError，坏文件
    保留供排查（标准库留 .part，aria2 留原名，见各自实现）。
    """
    dest = Path(dest)
    # 已有 .part（取消/中断留下的）走标准库 Range 续传：aria2 无控制文件时
    # 对已有 .part 的续传语义不稳（视服务器 Range 实现而定），不冒险。
    if aria2_available() and not dest.with_name(dest.name + ".part").exists():
        return download(
            url,
            dest.parent,
            filename=dest.name,
            expected_sha256=expected_sha256,
            on_progress=on_progress,
            timeout=timeout,
            should_cancel=should_cancel,
        )
    return direct_download(
        url,
        dest,
        expected_sha256=expected_sha256,
        on_progress=on_progress,
        timeout=timeout,
        should_cancel=should_cancel,
    )


def download(
    url: str,
    dest_dir: str | Path,
    *,
    filename: str | None = None,
    expected_sha256: str | None = None,
    connections: int = 8,
    on_progress=None,
    timeout: float | None = None,
    should_cancel=None,
) -> Path:
    """直链多连接下载：RPC 会话按次起停，完成即落最终名。

    timeout 是总时长上限（秒），None 不设上限——语义与标准库路径的
    socket 超时不同，别混着理解。
    """
    if not aria2_available():
        raise Aria2Error("aria2c 不在 PATH 上")
    connections = _clamp_connections(connections)
    if should_cancel is not None:
        # 可取消的任务单连接顺序写 .part：多连接分段写会让 .part 一开始
        # 就是全长（稀疏），取消保留的进度与续传语义都失真。
        connections = 1
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = safe_filename(filename or _url_filename(url))
    part_name = out + ".part"  # 与标准库路径一致：取消保留 .part 续传，完成才落最终名

    proc, port, secret, conf = _spawn(dest_dir, extra_conf=["--continue=true"])
    try:
        gid = _rpc_add(proc, port, secret, url, part_name, connections, bt=False)
        st = _wait_complete(proc, port, secret, gid, on_progress, timeout, should_cancel)
        part = Path(st["files"][0]["path"]) if st.get("files") else dest_dir / part_name
        if not part.exists():
            raise Aria2Error(f"aria2 报完成但产物缺失：{part}")
        if expected_sha256 and sha256_file(part).lower() != expected_sha256.lower():
            raise ValueError("SHA256 校验失败，保留 .part 供排查")
        path = dest_dir / out
        part.replace(path)
        return path
    finally:
        _shutdown(proc, port, secret, conf)


def download_torrent(
    torrent: str,
    dest_dir: str | Path,
    *,
    on_progress=None,
    timeout: float | None = None,
    should_cancel=None,
) -> list[Path]:
    """BT/磁力下载：magnet:?xt=… / .torrent 的 URL / 本地 .torrent 路径。

    aria2 内置 BT/DHT；seed-time=0 下完即停播。返回落盘的文件列表。
    库函数：侧车端点未接线（#39 跟进）。
    """
    if not aria2_available():
        raise Aria2Error("aria2c 不在 PATH 上")
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)

    local = Path(torrent)
    torrent_b64 = None
    if torrent.startswith("magnet:"):
        if "xt=urn:btih:" not in torrent:
            raise Aria2Error("磁力链接缺少 xt=urn:btih: 哈希")
    elif torrent.startswith(("http://", "https://")):
        if not urllib.parse.urlparse(torrent).path.lower().endswith(".torrent"):
            raise Aria2Error("远程种子 URL 必须以 .torrent 结尾")
    elif not local.is_file():
        raise Aria2Error(f"本地 .torrent 不存在：{torrent}")
    if not torrent.startswith("magnet:") and local.exists():
        torrent_b64 = base64.b64encode(local.read_bytes()).decode()
        torrent = ""  # 内容走 addTorrent，不再给 URL

    proc, port, secret, conf = _spawn(dest_dir, extra_conf=["--seed-time=0"])
    try:
        gid = _rpc_add(proc, port, secret, torrent, "", 0, bt=True, torrent_b64=torrent_b64)
        st = _wait_complete(
            proc, port, secret, gid, on_progress, timeout, should_cancel=should_cancel
        )
        root = dest_dir.resolve()
        files = []
        for f in st.get("files", []):
            if not f.get("path"):
                continue
            fp = Path(f["path"]).resolve()
            if root not in fp.parents and fp != root:
                raise Aria2Error(f"种子文件落点越出下载区：{fp}")
            if fp.exists():
                files.append(fp)
        if not files:
            raise Aria2Error("aria2 报完成但产物缺失")
        return files
    finally:
        _shutdown(proc, port, secret, conf)


def _spawn(dest_dir: Path, extra_conf: list[str]):
    """拉起一个 aria2c RPC 会话：随机端口 + 0600 conf 传 secret。

    --conf-path 指向我们的临时 conf（只含 rpc-secret），顺带隔离用户
    ~/.aria2/aria2.conf 的干扰；CLI 再显式钉死关键开关。
    """
    exe = shutil.which("aria2c")
    port = _free_port()
    secret = secrets.token_hex(16)
    fd, name = tempfile.mkstemp(prefix="gg-aria2-", suffix=".conf")
    os.close(fd)  # 只用路径写 conf，fd 不关长驻侧车会累积
    conf = Path(name)
    conf.write_text(f"rpc-secret={secret}\n", encoding="utf-8")
    with contextlib.suppress(Exception):
        conf.chmod(0o600)
    proc = subprocess.Popen(
        [
            exe,
            f"--conf-path={conf}",
            "--enable-rpc",
            f"--rpc-listen-port={port}",
            "--rpc-listen-all=false",
            "--dir",
            str(dest_dir),
            "--file-allocation=none",
            "--quiet",
            *extra_conf,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return proc, port, secret, conf


def _clamp_connections(connections: int) -> int:
    """aria2 的 max-connection-per-server 上限 16，超了就压回。"""
    return max(1, min(16, int(connections)))


def _rpc_add(proc, port, secret, url, out, connections, bt=False, torrent_b64=None):
    """等 RPC 就绪后提交下载，返回 gid。连接被拒等下一轮，进程死了如实报错。"""
    deadline = time.time() + 30
    last = ""
    while time.time() < deadline:
        if proc.poll() is not None:
            raise Aria2Error(f"aria2c 启动后立刻退出 rc={proc.returncode}")
        try:
            if bt:
                if torrent_b64:  # 本地 .torrent：内容走 addTorrent（base64）
                    result = _rpc_call(
                        port, secret, "aria2.addTorrent", [torrent_b64, {"seed-time": "0"}]
                    )
                else:
                    result = _rpc_call(port, secret, "aria2.addUri", [[url], {"seed-time": "0"}])
            else:
                options = {
                    "out": out,
                    "max-connection-per-server": str(connections),
                    "split": str(connections),
                    "continue": "true",
                    "allow-overwrite": "true",  # .part 续传需要
                    "auto-file-renaming": "false",
                    "file-allocation": "none",
                }
                result = _rpc_call(port, secret, "aria2.addUri", [[url], options])
            return result  # addUri/addTorrent 的 result 就是 gid 字符串本身
        except urllib.error.URLError:
            last = "RPC 未就绪"  # 连接被拒：aria2c 的 RPC 还没起来，等下一轮
        time.sleep(0.3)
    raise Aria2Error(f"aria2 RPC 30 秒未就绪：{last}")


def _wait_complete(proc, port, secret, gid, on_progress, timeout, should_cancel=None) -> dict:
    """轮询 tellStatus 直到完成/失败/移除，返回最终状态。

    magnet/.torrent 的元数据 gid 完成时经 followedBy 带出内容下载 gid，
    逐级跟进（可能多级）。RPC 业务错误（gid 失效/鉴权失败）当场抛，
    不拖成超时。
    """
    deadline = time.time() + timeout if timeout else None
    last_call = 0.0
    pending, seen = gid, {gid}
    while deadline is None or time.time() < deadline:
        if should_cancel is not None and should_cancel():
            from gg_agent.core.cancel import JobCancelled

            raise JobCancelled()
        if proc.poll() is not None:
            raise Aria2Error(f"aria2c 进程意外退出 rc={proc.returncode}")
        try:
            st = _rpc_call(port, secret, "aria2.tellStatus", [pending])
        except urllib.error.URLError:
            time.sleep(0.5)  # 连接抖动，下一轮再问
            continue
        status = st.get("status")
        if on_progress:
            total = int(st.get("totalLength") or 0)
            done = int(st.get("completedLength") or 0)
            if time.time() - last_call >= 0.1:
                last_call = time.time()
                with contextlib.suppress(Exception):  # 进度回调不能杀正事
                    on_progress(done, total or None)
        if status == "error":
            raise Aria2Error(st.get("errorMessage") or "aria2 下载失败")
        if status == "removed":
            raise Aria2Error("下载被移除")
        if status == "complete":
            nxt = [g for g in (st.get("followedBy") or []) if g not in seen]
            if not nxt:
                return st
            seen.update(nxt)  # 元数据完 → 内容下载在后续 gid，切过去继续等
            pending = nxt[0]
        time.sleep(0.05)  # 取消检查要够密，慢速源下也不能等下完才发现
    raise Aria2Error(f"aria2 下载超时（{timeout}s）")


def _rpc_call(port: int, secret: str, method: str, params: list) -> dict | str:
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


def _shutdown(proc: subprocess.Popen, port: int, secret: str, conf: Path) -> None:
    """礼貌收尾：RPC shutdown → wait → terminate → kill，进程不残留。

    conf 里的 secret 是本会话随机值，进程退出即失效：抹掉内容后把文件
    留给系统临时目录回收（不走 .unlink，secret 文件本就不该进恢复区）。
    """
    with contextlib.suppress(Exception):
        _rpc_call(port, secret, "aria2.shutdown", [])
    with contextlib.suppress(Exception):
        proc.wait(timeout=5)
    if proc.poll() is None:
        proc.terminate()
        with contextlib.suppress(Exception):
            proc.wait(timeout=5)
    if proc.poll() is None:
        proc.kill()
        with contextlib.suppress(Exception):
            proc.wait(timeout=5)
    with contextlib.suppress(OSError):
        conf.write_text("\0" * 64, encoding="utf-8")  # 抹 secret
