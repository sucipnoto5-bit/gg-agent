"""issue #54 真进程回归：桌面壳拉起的侧车在父进程消失后自行退出。

不 mock 进程关系：每个用例都真起一个「测试父进程」，由它 spawn 真侧车
（python -m gg_agent.server），再以不同方式让父进程消失，断言侧车进程
退出且监听端口释放。手动模式（不带看门狗标记）父进程消失侧车必须还在。

父进程脚本模式（argv[1]）：
- watch：Tauri 形状，GG_AGENT_PARENT_PID=父 PID + GG_AGENT_WATCH_STDIN=1，
  stdin 管道写端握在父进程手里。
- pid-only：只给父 PID，stdin 接空设备（issue #54 原始复现形状 + 标记）。
- stdin-only：只盯 stdin EOF，不给 PID。
- manual：什么标记都不给，stdin 接空设备。
- watch-exit：watch 形状，但父进程报完 ready 就正常退出（不收侧车），
  模拟壳正常退出却没来得及/忘了收子进程。
其余模式父进程报完 ready 后长睡，由测试强杀它（异常退出）。
"""

import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from gg_agent import parent_watch
from gg_agent.parent_watch import ParentPidWatcher, config_from_env, watch_stdin_eof

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
TOK = "t" * 24

PARENT_SCRIPT = r"""
import json, os, subprocess, sys, time
mode, ready_path, workspace = sys.argv[1], sys.argv[2], sys.argv[3]
env = dict(os.environ)
env["PYTHONPATH"] = sys.argv[4]
env["GG_AGENT_WORKSPACE"] = workspace
env["GG_AGENT_TOKEN"] = "t" * 24
env["GG_AGENT_PARENT_POLL_SECONDS"] = "0.1"
for key in ("GG_AGENT_PARENT_PID", "GG_AGENT_WATCH_PARENT", "GG_AGENT_WATCH_STDIN"):
    env.pop(key, None)
stdin = subprocess.DEVNULL
if mode in ("watch", "watch-exit", "pid-only"):
    env["GG_AGENT_PARENT_PID"] = str(os.getpid())
if mode in ("watch", "watch-exit", "stdin-only"):
    env["GG_AGENT_WATCH_STDIN"] = "1"
    stdin = subprocess.PIPE
sidecar = subprocess.Popen(
    [sys.executable, "-m", "gg_agent.server"],
    env=env,
    stdin=stdin,
    stdout=subprocess.PIPE,
    stderr=subprocess.STDOUT,
    text=True,
    encoding="utf-8",
    errors="replace",
)
port = None
for line in sidecar.stdout:
    if line.startswith("GG_AGENT_PORT="):
        port = int(line.strip().split("=", 1)[1])
        break
tmp_ready = ready_path + ".tmp"
with open(tmp_ready, "w", encoding="utf-8") as f:
    json.dump({"parent_pid": os.getpid(), "sidecar_pid": sidecar.pid, "port": port}, f)
os.replace(tmp_ready, ready_path)  # 原子落盘：测试见文件即见完整 JSON
if mode == "watch-exit":
    raise SystemExit(0)
time.sleep(120)
"""


def _pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        # 父进程还握着 Popen 句柄时，已退出的侧车 PID 仍能打开，
        # 必须查句柄是否已信号，不能只看 PID 在不在。
        return parent_watch._pid_exists(pid)
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    if sys.platform == "darwin":
        # macOS 没有 /proc。未回收的进程仍响应 kill(pid, 0)，ps 状态可能是 ZN。
        result = subprocess.run(
            ["/bin/ps", "-p", str(pid), "-o", "state="],
            capture_output=True,
            text=True,
            timeout=2,
        )
        return not result.stdout.strip().startswith("Z")
    # 僵尸也算死了：父进程被强杀后侧车被 init 接管，退出后可能短暂成僵尸
    try:
        state, _ = parent_watch._linux_proc(pid)
        return state not in ("Z", "X", "x")
    except Exception:
        return True


def _wait_gone(pid: int, timeout: float = 10.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.05)
    return not _pid_alive(pid)


def _health(port: int) -> bool:
    req = urllib.request.Request(f"http://127.0.0.1:{port}/health", headers={"X-GG-Token": TOK})
    try:
        with urllib.request.urlopen(req, timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def _port_released(port: int) -> bool:
    if _health(port):
        return False
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _kill(pid: int) -> None:
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGKILL if sys.platform != "win32" else signal.SIGTERM)


@pytest.fixture
def spawn_parent(tmp_path):
    """起测试父进程，等它报 ready；收尾强杀父+侧车，不留孤儿。"""
    procs = []
    infos = []

    def spawn(mode: str) -> dict:
        ready = tmp_path / f"ready-{mode}-{len(infos)}.json"
        workspace = tmp_path / f"ws-{len(infos)}"
        script = tmp_path / "parent.py"
        script.write_text(PARENT_SCRIPT, encoding="utf-8")
        log = open(tmp_path / f"parent-{len(infos)}.log", "wb")  # noqa: SIM115
        proc = subprocess.Popen(
            [sys.executable, str(script), mode, str(ready), str(workspace), str(SRC)],
            stdout=log,
            stderr=log,
        )
        procs.append(proc)
        deadline = time.time() + 30
        while time.time() < deadline:
            if ready.exists():
                try:
                    info = json.loads(ready.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    # ready 文件可能还没写完（空/半截），等下一轮轮询，
                    # 不能把写入竞态误报成侧车故障。
                    time.sleep(0.05)
                    continue
                assert info["port"], f"侧车没报端口，看 {log.name}"
                infos.append(info)
                # watch-exit 父进程报完 ready 就退，侧车可能已自退，
                # 这时再断言 health 就是和看门狗赛跑。
                if mode != "watch-exit":
                    assert _health(info["port"]), "侧车起来了但 /health 不通"
                return info
            if proc.poll() is not None and mode != "watch-exit":
                raise AssertionError(f"测试父进程提前退出 rc={proc.returncode}，看 {log.name}")
            time.sleep(0.05)
        raise AssertionError(f"等测试父进程 ready 超时，看 {log.name}")

    yield spawn
    for info in infos:
        _kill(info["sidecar_pid"])
        _kill(info["parent_pid"])
    for proc in procs:
        with contextlib.suppress(Exception):
            proc.wait(timeout=5)


@pytest.mark.parametrize("mode", ["watch", "pid-only", "stdin-only"])
def test_sidecar_exits_when_parent_killed(spawn_parent, mode):
    """异常退出：父进程被强杀，侧车限时内自退、端口释放。"""
    info = spawn_parent(mode)
    _kill(info["parent_pid"])  # SIGKILL / TerminateProcess，不给清理机会
    assert _wait_gone(info["sidecar_pid"], timeout=10), (
        f"{mode}: 父进程死后 10 秒侧车还在（pid={info['sidecar_pid']}）"
    )
    assert _port_released(info["port"]), f"{mode}: 侧车退了但端口 {info['port']} 还占着"


def test_sidecar_exits_when_parent_exits_normally_without_cleanup(spawn_parent):
    """正常退出但没收子进程：父进程 rc=0 退出，侧车照样自退、端口释放。"""
    info = spawn_parent("watch-exit")
    assert _wait_gone(info["parent_pid"], timeout=10)
    assert _wait_gone(info["sidecar_pid"], timeout=10), "父进程正常退出后侧车还在监听"
    assert _port_released(info["port"])


def test_manual_sidecar_survives_parent_death_then_normal_shutdown(spawn_parent):
    """手动独立服务：父进程消失不受影响；之后 SIGTERM 正常关、端口释放。"""
    info = spawn_parent("manual")
    _kill(info["parent_pid"])
    time.sleep(1.5)  # 远超看门狗轮询间隔，手动模式不该有任何动作
    assert _pid_alive(info["sidecar_pid"]), "手动模式侧车被父进程消失误杀"
    assert _health(info["port"])
    os.kill(info["sidecar_pid"], signal.SIGTERM)
    assert _wait_gone(info["sidecar_pid"], timeout=10), "SIGTERM 后侧车没退出"
    assert _port_released(info["port"])


def test_watch_sidecar_normal_shutdown_while_parent_alive(spawn_parent):
    """正常 shutdown：壳还活着时收侧车（SIGTERM），侧车干净退出。"""
    info = spawn_parent("watch")
    os.kill(info["sidecar_pid"], signal.SIGTERM)
    assert _wait_gone(info["sidecar_pid"], timeout=10)
    assert _port_released(info["port"])
    assert _pid_alive(info["parent_pid"]), "关侧车不该连带父进程"


# -- 配置与判定逻辑（真进程用例之外补边界） ---------------------------------


def test_config_defaults_disabled():
    cfg = config_from_env({})
    assert not cfg.enabled and cfg.pid is None and cfg.poll_seconds == 1.0


def test_config_watch_parent_uses_ppid():
    cfg = config_from_env({"GG_AGENT_WATCH_PARENT": "1"})
    assert cfg.pid == os.getppid()


@pytest.mark.parametrize(
    "env",
    [
        {"GG_AGENT_PARENT_PID": "abc"},
        {"GG_AGENT_PARENT_PID": "0"},
        {"GG_AGENT_PARENT_PID": "-3"},
        {"GG_AGENT_PARENT_PID": str(os.getpid())},
        {"GG_AGENT_WATCH_STDIN": "maybe"},
        {"GG_AGENT_PARENT_POLL_SECONDS": "0.001"},
        {"GG_AGENT_PARENT_POLL_SECONDS": "soon"},
    ],
)
def test_config_invalid_rejected(env):
    with pytest.raises(ValueError):
        config_from_env(env)


def test_watcher_fingerprint_mismatch_means_pid_reused(monkeypatch):
    watcher = ParentPidWatcher(424242, lambda: None, poll_seconds=0.1)
    watcher._initial_ppid = None  # 不是直接父进程，单看指纹
    watcher._fingerprint = ("tauri", "111")
    monkeypatch.setattr(parent_watch, "_pid_exists", lambda pid: True)
    if sys.platform.startswith("linux"):
        monkeypatch.setattr(parent_watch, "_linux_proc", lambda pid: ("S", ("someone-else", "222")))
    else:
        monkeypatch.setattr(parent_watch, "_fingerprint", lambda pid: ("other", "222"))
    assert watcher.parent_alive() is False


def test_watcher_unknown_probe_never_misjudges(monkeypatch):
    """探活不确定（指纹拿不到）时按活着算，绝不误杀。"""
    watcher = ParentPidWatcher(424242, lambda: None, poll_seconds=0.1)
    watcher._initial_ppid = None
    watcher._fingerprint = ("tauri", "111")
    monkeypatch.setattr(parent_watch, "_pid_exists", lambda pid: True)
    if sys.platform.startswith("linux"):

        def boom(pid):
            raise PermissionError

        monkeypatch.setattr(parent_watch, "_linux_proc", boom)
    else:
        monkeypatch.setattr(parent_watch, "_fingerprint", lambda pid: None)
    assert watcher.parent_alive() is True


@pytest.mark.skipif(sys.platform == "win32", reason="ppid 接管判定是 POSIX 信号")
def test_watcher_reparenting_means_parent_dead(monkeypatch):
    watcher = ParentPidWatcher(424242, lambda: None, poll_seconds=0.1)
    watcher._initial_ppid = 424242
    monkeypatch.setattr(parent_watch, "_current_ppid", lambda: 1)
    monkeypatch.setattr(parent_watch, "_pid_exists", lambda pid: True)  # PID 已被复用
    assert watcher.parent_alive() is False


def test_stdin_eof_callback():
    read_fd, write_fd = os.pipe()
    fired = []
    watch_stdin_eof(lambda: fired.append(True), fd=read_fd)
    os.write(write_fd, b"x")  # 有数据不算 EOF
    time.sleep(0.3)
    assert not fired
    os.close(write_fd)
    deadline = time.time() + 5
    while not fired and time.time() < deadline:
        time.sleep(0.05)
    os.close(read_fd)
    assert fired, "stdin EOF 后回调没触发"
