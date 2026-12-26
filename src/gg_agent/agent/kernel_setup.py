"""ACP 内核的一键安装、连接测试与登录引导。

安装/登录命令来自 ``acp.KNOWN_KERNELS`` 的元数据，逐条用 argv 执行（不经 shell），
执行前核对命令在已知内核的清单里。输出按行广播 SSE 事件 ``agent_kernel``：
{kernel, stage, status, line/message, ...}。需要人工操作（浏览器登录、配 API key）
的步骤把说明交给界面，界面再调 login/test。
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import threading
from pathlib import Path

from gg_agent.agent import acp
from gg_agent.agent.acp import AcpError, discover_kernels

_MAX_LOG_LINES = 200
# 连接测试的报错里出现这些词，判定为「需要登录」而不是装坏了
_AUTH_MARKERS = (
    "auth",
    "login",
    "登录",
    "api key",
    "apikey",
    "credential",
    "unauthorized",
    "401",
    "未配置",
)


def _extra_bin_dirs() -> list[Path]:
    """PATH 之外常见的 npm 全局 bin 目录（装完新 CLI 后可能要在这里找）。"""
    dirs = [Path.home() / ".local" / "bin", Path.home() / ".npm-global" / "bin"]
    npm = shutil.which("npm")
    if npm:
        # Windows 上全局 .cmd 垫片和 npm.cmd 同在 node 目录
        dirs.insert(0, Path(npm).parent)
    return dirs


def which_binary(binary: str) -> str | None:
    found = shutil.which(binary)
    if found:
        return found
    for directory in _extra_bin_dirs():
        candidate = directory / binary
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def allowed_commands() -> set[tuple[str, ...]]:
    """所有内核元数据里出现过的命令（安装/登录/登录状态检查），别的命令一律不跑。"""
    allowed: set[tuple[str, ...]] = set()
    for spec in acp.KNOWN_KERNELS:
        allowed.update(spec.install)
        if spec.login_command:
            allowed.add(spec.login_command)
        if spec.login_status:
            allowed.add(spec.login_status)
    return allowed


class KernelSetup:
    def __init__(self, manager, env: dict | None = None, publish=None):
        self.manager = manager
        self.env = env if env is not None else getattr(manager, "env", None)
        self.publish = publish or (lambda kind, data: None)
        self._running: dict[str, str] = {}
        self._lock = threading.Lock()

    def running(self) -> dict[str, str]:
        with self._lock:
            return dict(self._running)

    def _spec(self, kernel_id: str) -> acp.KernelSpec:
        for spec in acp.KNOWN_KERNELS:
            if spec.id == kernel_id:
                return spec
        raise ValueError(f"没有这个内核：{kernel_id}")

    def _env(self) -> dict:
        return {**os.environ, **(self.env or {}), "PYTHONIOENCODING": "utf-8"}

    def _emit(self, kernel_id: str, **fields) -> None:
        self.publish("agent_kernel", {"kernel": kernel_id, **fields})

    def _argv(self, argv: tuple[str, ...]) -> list[str]:
        if tuple(argv) not in allowed_commands():
            raise ValueError("命令不在已注册内核的安装/登录清单里")
        exe = which_binary(argv[0])
        return [exe or argv[0], *argv[1:]]

    def _run(self, argv: tuple[str, ...], kernel_id: str, stage: str) -> tuple[bool, list[str]]:
        try:
            cmd = self._argv(argv)
        except ValueError as exc:
            self._emit(kernel_id, stage=stage, status="line", line=str(exc))
            return False, [str(exc)]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self._env(),
                cwd=str(Path.home()),
            )
        except OSError as exc:
            message = f"启动失败：{exc}"
            self._emit(kernel_id, stage=stage, status="line", line=message)
            return False, [message]
        tail: list[str] = []
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.rstrip("\r\n")
            if not line:
                continue
            tail.append(line)
            del tail[:-_MAX_LOG_LINES]
            self._emit(kernel_id, stage=stage, status="line", line=line[:2000])
        code = proc.wait()
        return code == 0, tail

    def test(self, kernel_id: str) -> dict:
        """同步连接测试：起一个 ACP 会话再关掉；报错像登录问题就标 login_required。"""
        self._spec(kernel_id)
        info = {k["id"]: k for k in discover_kernels(self._env())}.get(kernel_id)
        if not info or not info["available"]:
            return {
                "ok": False,
                "login_required": False,
                "message": f"还没检测到 {kernel_id} 的可执行文件，可能安装还没完成",
            }
        session = None
        try:
            session = self.manager.create(kernel_id)
            return {"ok": True, "login_required": False, "message": "连接成功"}
        except AcpError as exc:
            message = str(exc)
            low = message.lower()
            login_required = any(marker in low for marker in _AUTH_MARKERS)
            return {"ok": False, "login_required": login_required, "message": message}
        finally:
            if session is not None:
                with contextlib.suppress(Exception):
                    self.manager.close(session.id)

    def login_status(self, spec: acp.KernelSpec) -> bool | None:
        """按 login_status 命令判断是否已登录；没配检查命令返回 None。"""
        if not spec.login_status:
            return None
        try:
            cmd = self._argv(spec.login_status)
        except ValueError:
            return None
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                env=self._env(),
                cwd=str(Path.home()),
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        out = (proc.stdout or "") + (proc.stderr or "")
        if spec.login_not_ok and spec.login_not_ok in out:
            return False
        if spec.login_ok:
            return spec.login_ok in out
        return proc.returncode == 0

    def start_install(self, kernel_id: str) -> dict:
        spec = self._spec(kernel_id)
        with self._lock:
            if kernel_id in self._running:
                return {"kernel": kernel_id, "started": False, "running": self._running[kernel_id]}
            self._running[kernel_id] = "install"
        threading.Thread(
            target=self._install, args=(spec,), daemon=True, name=f"kernel-install-{kernel_id}"
        ).start()
        return {"kernel": kernel_id, "started": True}

    def _install(self, spec: acp.KernelSpec) -> None:
        try:
            self._emit(
                spec.id,
                stage="install",
                status="started",
                commands=[list(argv) for argv in spec.install],
            )
            if not spec.install:
                message = spec.install_hint or "这个内核没有一键安装命令，请按说明手动安装"
                self._emit(spec.id, stage="install", status="failed", message=message)
                self._emit(spec.id, stage="done", ok=False, login_required=False, message=message)
                return
            for argv in spec.install:
                self._emit(spec.id, stage="install", status="running", line="$ " + " ".join(argv))
                ok, tail = self._run(argv, spec.id, "install")
                if not ok:
                    message = tail[-1] if tail else "安装命令失败"
                    self._emit(spec.id, stage="install", status="failed", message=message)
                    self._emit(
                        spec.id, stage="done", ok=False, login_required=False, message=message
                    )
                    return
            self._emit(spec.id, stage="install", status="done")
            self._emit(spec.id, stage="test", status="running")
            result = self.test(spec.id)
            self._emit(
                spec.id,
                stage="test",
                status="done"
                if result["ok"]
                else ("login_required" if result["login_required"] else "failed"),
                message=result["message"],
            )
            self._emit(
                spec.id,
                stage="done",
                ok=result["ok"],
                login_required=result["login_required"],
                message=result["message"],
            )
        finally:
            with self._lock:
                self._running.pop(spec.id, None)

    def start_login(self, kernel_id: str) -> dict:
        spec = self._spec(kernel_id)
        if spec.login_kind != "browser" or not spec.login_command:
            return {
                "kernel": kernel_id,
                "started": False,
                "manual": True,
                "hint": spec.login_hint,
            }
        with self._lock:
            if kernel_id in self._running:
                return {"kernel": kernel_id, "started": False, "running": self._running[kernel_id]}
            self._running[kernel_id] = "login"
        threading.Thread(
            target=self._login, args=(spec,), daemon=True, name=f"kernel-login-{kernel_id}"
        ).start()
        return {"kernel": kernel_id, "started": True}

    def _login(self, spec: acp.KernelSpec) -> None:
        try:
            self._emit(spec.id, stage="login", status="started", message=spec.login_hint)
            ok, tail = self._run(spec.login_command, spec.id, "login")
            logged = self.login_status(spec)
            if logged is True or (logged is None and ok):
                self._emit(spec.id, stage="login", status="done", message="登录完成")
            else:
                message = tail[-1] if tail else "登录没有完成，请重试"
                self._emit(spec.id, stage="login", status="failed", message=message)
        finally:
            with self._lock:
                self._running.pop(spec.id, None)
