"""父进程看门狗：桌面壳拉起的侧车在父进程消失后自行退出（issue #54）。

两条互相独立的信号，桌面壳（Tauri）同时打开，任一触发即关服务：

1. stdin 管道 EOF（GG_AGENT_WATCH_STDIN=1）：壳把侧车 stdin 接成管道并
   自己持有写端、从不写入。壳无论正常退出、崩溃还是被强杀，操作系统
   都会关掉写端，侧车读到 EOF。没有 PID 复用问题，是主信号。
   前提是写端没有被别的长命进程继承：Rust Command 默认只把配置的
   stdio 交给子进程，侧车自己再 spawn 的子进程继承的是读端，不影响
   EOF 判定。手动启动不设这个标记，stdin 接终端/空设备都不受影响。
2. 父 PID 轮询（GG_AGENT_PARENT_PID=<pid>，或 GG_AGENT_WATCH_PARENT=1
   时取启动时的父 PID）：每 poll_seconds 秒查一次（默认 1 秒，所以
   异常退出后最迟约 1 秒 + 服务 shutdown 的轮询粒度内退出）。
   防误杀/防 PID 复用的校验，按平台能拿到的信息叠：
   - POSIX 且被看的正是启动时的直接父进程：自己的 ppid 变了（被
     init/launchd/子回收者接管）即父进程已死，与 PID 是否被复用无关。
   - Linux：启动时记 /proc/<pid> 的 comm + starttime 指纹，轮询时
     指纹变了说明 PID 已被别的进程复用；状态 Z/X（僵尸）也算已死。
   - Windows：启动时 OpenProcess 拿到进程句柄，之后
     WaitForSingleObject 查句柄是否已信号——句柄指向的就是那个进程
     对象，PID 复用骗不过它；同时记创建时间 + 映像路径作指纹兜底。
   - macOS 没有 /proc 指纹：靠 ppid 变化 + kill(pid, 0) 存活检查，
     PID 复用的兜底是 stdin EOF 主信号。被看的不是直接父进程
     （例如中间隔着 PyInstaller bootloader）且没有指纹时，PID 被
     复用理论上会让侧车多活——这是已知边界，Tauri 场景有 stdin
     信号覆盖。
   探活拿不到确定答案（权限、瞬时错误）时一律按「还活着」处理：
   宁可多活一轮，绝不误杀。启动竞态同理：父进程在侧车捕获指纹前
   就死了、且 PID 恰被复用，轮询可能认错人；stdin EOF 不受影响。

手动独立服务不设任何标记，看门狗完全不启动，行为和以前一致。
"""

from __future__ import annotations

import contextlib
import os
import sys
import threading
from dataclasses import dataclass

_TRUE = {"1", "true", "yes"}
_FALSE = {"0", "false", "no", ""}


@dataclass(frozen=True)
class ParentWatchConfig:
    pid: int | None = None
    watch_stdin: bool = False
    poll_seconds: float = 1.0

    @property
    def enabled(self) -> bool:
        return self.pid is not None or self.watch_stdin


def _parse_bool(env: dict, name: str) -> bool:
    raw = env.get(name, "").strip().lower()
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    raise ValueError(f"{name} 只能是 1/0（收到 {raw!r}），拒绝带着含糊的看门狗配置启动")


def config_from_env(env: dict | None = None) -> ParentWatchConfig:
    """从环境读看门狗配置；配置写错就报错，不静默降级成没看门狗。"""
    env = os.environ if env is None else env
    pid = None
    raw_pid = env.get("GG_AGENT_PARENT_PID", "").strip()
    if raw_pid:
        try:
            pid = int(raw_pid)
        except ValueError:
            raise ValueError(f"GG_AGENT_PARENT_PID 必须是正整数 PID（收到 {raw_pid!r}）") from None
        if pid <= 0:
            raise ValueError(f"GG_AGENT_PARENT_PID 必须是正整数 PID（收到 {raw_pid!r}）")
        if pid == os.getpid():
            raise ValueError("GG_AGENT_PARENT_PID 不能是侧车自己的 PID，那样永远等不到父进程消失")
    if _parse_bool(env, "GG_AGENT_WATCH_PARENT") and pid is None:
        getppid = getattr(os, "getppid", None)
        if getppid is None:  # 老 Windows Python 没有 getppid
            raise ValueError(
                "这个平台拿不到父 PID，请由启动方显式设 GG_AGENT_PARENT_PID=<壳的 PID>"
            )
        pid = getppid()
        if pid <= 1:
            raise ValueError(f"启动时父 PID 是 {pid}，父进程多半已经没了，拒绝假装在看")
    poll = 1.0
    raw_poll = env.get("GG_AGENT_PARENT_POLL_SECONDS", "").strip()
    if raw_poll:
        try:
            poll = float(raw_poll)
        except ValueError:
            raise ValueError(
                f"GG_AGENT_PARENT_POLL_SECONDS 必须是秒数（收到 {raw_poll!r}）"
            ) from None
        if not 0.05 <= poll <= 60:
            raise ValueError(f"GG_AGENT_PARENT_POLL_SECONDS 要在 0.05~60 秒之间（收到 {poll}）")
    return ParentWatchConfig(
        pid=pid,
        watch_stdin=_parse_bool(env, "GG_AGENT_WATCH_STDIN"),
        poll_seconds=poll,
    )


# -- 平台探活 ---------------------------------------------------------------


def _current_ppid() -> int | None:
    getppid = getattr(os, "getppid", None)
    return getppid() if getppid is not None else None


def _linux_proc(pid: int) -> tuple[str, tuple] | None:
    """回 (状态, (comm, starttime))；进程不在回 None，读不了抛 OSError。"""
    with open(f"/proc/{pid}/stat", "rb") as f:
        raw = f.read().decode("utf-8", "replace")
    # comm 在括号里且本身可含空格/括号，以最后一个 ')' 为界。
    comm = raw[raw.index("(") + 1 : raw.rindex(")")]
    rest = raw[raw.rindex(")") + 2 :].split()
    # rest[0] 是总字段 3（state），starttime 是总字段 22，即 rest[19]。
    return rest[0], (comm, rest[19])


def _fingerprint(pid: int) -> tuple | None:
    """能拿到的进程身份指纹；拿不到回 None（不等于进程死了）。"""
    if sys.platform.startswith("linux"):
        try:
            return _linux_proc(pid)[1]
        except (OSError, ValueError, IndexError):
            return None
    if sys.platform == "win32":
        handle = _WindowsProcess.open(pid)
        if handle is None:
            return None
        try:
            return handle.fingerprint()
        finally:
            handle.close()
    return None  # macOS 等：无 stdlib 指纹，靠 ppid 变化 + stdin EOF


def _pid_exists(pid: int) -> bool:
    if sys.platform == "win32":
        handle = _WindowsProcess.open(pid)
        if handle is not None:
            try:
                # 已退出但还有人握着句柄的进程 PID 仍能打开（父进程没
                # wait 的子进程就是这样），光能打开不等于活着。
                return handle.exited() is not True
            finally:
                handle.close()
        # OpenProcess 失败分两种：ERROR_INVALID_PARAMETER(87)=没这个 PID；
        # ERROR_ACCESS_DENIED(5)=进程在但不让开。其它错误按「还在」算，不误杀。
        return _WindowsProcess.last_error() != 87
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # 在，但不是我们的
    except OSError:
        return True  # 不确定就不误杀
    return True


class _WindowsProcess:
    """Windows 进程句柄封装（ctypes，零依赖）。只在 win32 上实例化。"""

    _SYNCHRONIZE = 0x00100000
    _QUERY_LIMITED = 0x00001000
    _WAIT_OBJECT_0 = 0
    _WAIT_TIMEOUT = 258

    def __init__(self, kernel32, handle):
        self._k32 = kernel32
        self._handle = handle

    @classmethod
    def _kernel32(cls):
        import ctypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        k32.WaitForSingleObject.restype = ctypes.c_ulong
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_int
        return k32

    @classmethod
    def open(cls, pid: int) -> _WindowsProcess | None:
        import ctypes

        k32 = cls._kernel32()
        handle = k32.OpenProcess(cls._SYNCHRONIZE | cls._QUERY_LIMITED, False, pid)
        if not handle:
            cls._last_error = ctypes.get_last_error()
            return None
        return cls(k32, handle)

    @classmethod
    def last_error(cls) -> int:
        return getattr(cls, "_last_error", 0)

    def exited(self) -> bool | None:
        """True=已退出，False=还活着，None=查不确定（按活着处理）。"""
        result = self._k32.WaitForSingleObject(self._handle, 0)
        if result == self._WAIT_OBJECT_0:
            return True
        if result == self._WAIT_TIMEOUT:
            return False
        return None

    def fingerprint(self) -> tuple | None:
        """(创建时间 FILETIME, 映像路径)；任一拿不到就整体放弃指纹。"""
        import ctypes

        class FileTime(ctypes.Structure):
            _fields_ = [("lo", ctypes.c_ulong), ("hi", ctypes.c_ulong)]

        creation, exit_t, kernel_t, user_t = FileTime(), FileTime(), FileTime(), FileTime()
        self._k32.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(FileTime)] * 4
        self._k32.GetProcessTimes.restype = ctypes.c_int
        if not self._k32.GetProcessTimes(
            self._handle,
            ctypes.byref(creation),
            ctypes.byref(exit_t),
            ctypes.byref(kernel_t),
            ctypes.byref(user_t),
        ):
            return None
        created = (creation.hi << 32) | creation.lo
        buf = ctypes.create_unicode_buffer(32768)
        size = ctypes.c_ulong(len(buf))
        self._k32.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_ulong),
        ]
        self._k32.QueryFullProcessImageNameW.restype = ctypes.c_int
        image = ""
        if self._k32.QueryFullProcessImageNameW(self._handle, 0, buf, ctypes.byref(size)):
            image = buf.value.casefold()
        return (created, image)

    def close(self) -> None:
        if self._handle:
            with contextlib.suppress(Exception):
                self._k32.CloseHandle(self._handle)
            self._handle = None


# -- 看门狗线程 -------------------------------------------------------------


class ParentPidWatcher:
    """轮询父 PID，确认消失后回调一次 on_parent_gone。"""

    def __init__(self, pid: int, on_parent_gone, poll_seconds: float = 1.0):
        self.pid = pid
        self._on_gone = on_parent_gone
        self._poll = poll_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._initial_ppid = _current_ppid()
        self._win = _WindowsProcess.open(pid) if sys.platform == "win32" else None
        if self._win is not None:
            self._fingerprint = self._win.fingerprint()
        else:
            self._fingerprint = _fingerprint(pid)

    def parent_alive(self) -> bool:
        if self._win is not None:
            exited = self._win.exited()
            if exited is not None:
                return not exited
            # 句柄查不确定时落到下面的通用检查，不直接判死
        ppid = _current_ppid()
        if (
            sys.platform != "win32"
            and self._initial_ppid == self.pid
            and ppid is not None
            and ppid != self.pid
        ):
            return False  # 被接管了：直接父进程已死，PID 复用也骗不过
        if not _pid_exists(self.pid):
            return False
        if sys.platform.startswith("linux"):
            try:
                state, fingerprint = _linux_proc(self.pid)
            except FileNotFoundError:
                return False
            except (OSError, ValueError, IndexError):
                return True  # 读不确定，不误杀
            if state in ("Z", "X", "x"):
                return False  # 僵尸：死了但还没被回收
            # 指纹变了 = PID 已被别的进程复用
            return self._fingerprint is None or fingerprint == self._fingerprint
        if self._fingerprint is not None:
            current = _fingerprint(self.pid)
            if current is not None and current != self._fingerprint:
                return False
        return True

    def start(self) -> None:
        def loop() -> None:
            while True:
                if not self.parent_alive():
                    self._on_gone()
                    return
                if self._stop.wait(self._poll):
                    return

        self._thread = threading.Thread(target=loop, daemon=True, name="gg-parent-watch")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)
        if self._win is not None:
            self._win.close()
            self._win = None


def watch_stdin_eof(on_eof, fd: int = 0) -> threading.Thread:
    """阻塞读 stdin 直到 EOF 后回调一次。只在启动方明确要求时才开。

    壳从不往这根管道写东西；真写了也只是读掉继续等 EOF。
    fd 无效/读出错按 EOF 处理（fail-safe）：明确要求看 stdin 却没有
    可读的 stdin，说明启动形状不对，桌面侧车不该带着这个状态长活。
    """

    def loop() -> None:
        try:
            while os.read(fd, 4096):
                pass
        except OSError:
            pass
        on_eof()

    thread = threading.Thread(target=loop, daemon=True, name="gg-stdin-watch")
    thread.start()
    return thread
