"""ACP（Agent Client Protocol）客户端 + 可插拔 Agent 内核（issue #56）。

Sato 定版：内置 Agent 要像 Claude Code / Codex 那样工作，但不自研
LLM loop——gg-agent 做 ACP 客户端，插拔用户本机已装的内核：
codex-acp / claude-agent-acp / gemini --acp / dsh --profile acp。
没装任何内核时明说并降级确定性流水线（前端本地指令），不假装有模型。

安全形状：
- session/request_permission 一律转交用户确认（前端权限卡片），
  Agent 不能自批；超时/取消按拒绝处理。
- fs/read_text_file、fs/write_text_file 只限工作区根内，越界拒绝；
  不开放 terminal。
- gg-agent 工具经 MCP 暴露给内核（session/new 的 mcpServers），
  cleanup 仍是计划+已确认计划，确认 token 不进 Agent 手里。
- 会话事件带序号存内存，重连可按 seq 补齐；不落盘（对话可能含
  分享文案/路径，隐私口径与前端一致：只在当前进程保留）。
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

PROTOCOL_VERSION = 1
PERMISSION_TIMEOUT_SECONDS = 600.0
MAX_EVENTS_PER_SESSION = 2000


@dataclass(frozen=True)
class KernelSpec:
    id: str
    title: str
    # PATH 上找的适配器二进制与参数；gemini 是原生 --acp
    binary: str
    args: tuple[str, ...] = ()
    # 没装时的安装提示（给用户看的人话）
    install_hint: str = ""


# 包名 2026-12-23 核实：旧 @zed-industries/* 已弃用，现行
# @agentclientprotocol/*；gemini 原生支持 --acp。
KNOWN_KERNELS: tuple[KernelSpec, ...] = (
    KernelSpec(
        "codex",
        "Codex",
        "codex-acp",
        install_hint="npm install -g @agentclientprotocol/codex-acp（并登录 Codex）",
    ),
    KernelSpec(
        "claude",
        "Claude Code",
        "claude-agent-acp",
        install_hint="npm install -g @agentclientprotocol/claude-agent-acp（并登录 Claude Code）",
    ),
    KernelSpec(
        "gemini",
        "Gemini CLI",
        "gemini",
        ("--acp",),
        install_hint="npm install -g @google/gemini-cli（并登录 Gemini）",
    ),
    # DeepSeek Harness（MIT，issue #114）：自带标准 ACP v1 服务端
    # （`dsh --profile acp`，JSON-RPC over stdio），会话里声明 MCP servers
    # 即挂上 gg-agent 工具；默认模型路由在它自己的 profile 里配。
    KernelSpec(
        "dsh",
        "DeepSeek Harness",
        "dsh",
        ("--profile", "acp"),
        install_hint="npm install -g @deepseek-ai/dsh（并在 dsh 配置里配好模型 provider/key）",
    ),
)


def discover_kernels(env: dict | None = None, which=shutil.which) -> list[dict]:
    """探测本机可用内核。GG_AGENT_ACP_CMD 自定义命令优先且单独成一项。

    只报 PATH 上真实存在的，不拿 npx 现拉——没装就是没装，明说降级。
    """
    env = os.environ if env is None else env
    custom = (env.get("GG_AGENT_ACP_CMD") or "").strip()
    if custom:
        argv = shlex.split(custom, posix=os.name != "nt")
        found = which(argv[0]) if argv else None
        return [
            {
                "id": "custom",
                "title": "自定义 ACP 内核",
                "command": argv,
                "available": bool(found),
                "path": found,
                "install_hint": "检查 GG_AGENT_ACP_CMD 指向的命令是否存在",
            }
        ]
    out = []
    for spec in KNOWN_KERNELS:
        found = which(spec.binary)
        out.append(
            {
                "id": spec.id,
                "title": spec.title,
                "command": [spec.binary, *spec.args],
                "available": bool(found),
                "path": found,
                "install_hint": spec.install_hint,
            }
        )
    preferred = (env.get("GG_AGENT_ACP_KERNEL") or "").strip()
    if preferred:
        out.sort(key=lambda k: 0 if k["id"] == preferred else 1)
    return out


class AcpError(RuntimeError):
    pass


class AcpKernelUnavailable(AcpError):
    """本机没有可用 ACP 内核（与内核运行失败区分，端点可回 503）。"""


_ANALYSIS_READONLY_TOOLS = (
    "uninstall_scan",
    "uninstall_inspect",
    "library_games",
    "save_locations",
    "quarantine_list",
    "locale_tools",
    "translate_status",
    "search_resources",
    "cleanup_plan",
)


@dataclass
class _PendingPermission:
    request_id: str
    session_id: str
    tool_call: dict
    options: list[dict]
    event: threading.Event = field(default_factory=threading.Event)
    chosen: str | None = None  # optionId；None=拒绝/取消

    def public(self) -> dict:
        return {
            "request_id": self.request_id,
            "session_id": self.session_id,
            "tool_call": self.tool_call,
            "options": self.options,
        }


class AcpClient:
    """一个 ACP agent 子进程的 JSON-RPC 客户端（stdio，一行一条）。

    读线程分发：响应唤醒等待者，session/update 交 on_update，
    agent→client 请求（权限/fs）同步处理——权限会阻塞读线程等用户
    点卡片，这是 ACP 的形状（agent 在等结果），超时按拒绝。
    """

    def __init__(
        self,
        command: list[str],
        *,
        workspace_root: Path,
        on_update,
        on_permission,
        env: dict | None = None,
        read_only: bool = False,
    ):
        self.command = command
        self.workspace_root = Path(workspace_root).resolve()
        self.on_update = on_update
        self.on_permission = on_permission  # (session_id, tool_call, options) -> optionId|None
        self.read_only = read_only
        self._proc = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(self.workspace_root),
            # ACP 是 UTF-8 JSON-RPC；Windows 子进程管道默认 cp1252，
            # 不钉编码中文 chunk 会在内核侧炸掉。
            env={**os.environ, **(env or {}), "PYTHONIOENCODING": "utf-8"},
        )
        self._write_lock = threading.Lock()
        self._next_id = 0
        self._waiters: dict[int, tuple[threading.Event, dict]] = {}
        self._closed = threading.Event()
        self.stderr_tail: list[str] = []
        threading.Thread(target=self._read_loop, daemon=True, name="acp-read").start()
        threading.Thread(target=self._stderr_loop, daemon=True, name="acp-stderr").start()

    # -- 传输 ------------------------------------------------------------
    def _send(self, obj: dict) -> None:
        line = json.dumps(obj, ensure_ascii=False)
        with self._write_lock:
            if self._proc.stdin is None or self._proc.poll() is not None:
                raise AcpError("ACP 内核进程已退出")
            self._proc.stdin.write(line + "\n")
            self._proc.stdin.flush()

    def request(self, method: str, params: dict, timeout: float = 120.0) -> dict:
        with self._write_lock:
            self._next_id += 1
            rid = self._next_id
        event = threading.Event()
        slot: dict = {}
        self._waiters[rid] = (event, slot)
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            if not event.wait(timeout):
                raise AcpError(f"ACP {method} 超时（{timeout:.0f}s）")
        finally:
            self._waiters.pop(rid, None)
        if "error" in slot:
            err = slot["error"] or {}
            raise AcpError(f"ACP {method} 失败：{err.get('message') or err}")
        return slot.get("result") or {}

    def notify(self, method: str, params: dict) -> None:
        with contextlib.suppress(AcpError, OSError):
            self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def close(self) -> None:
        self._closed.set()
        proc = self._proc
        if proc.poll() is None:
            with contextlib.suppress(OSError):
                proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError):
                    proc.kill()

    @property
    def alive(self) -> bool:
        return self._proc.poll() is None

    # -- 读循环 ----------------------------------------------------------
    def _stderr_loop(self) -> None:
        assert self._proc.stderr is not None
        for line in self._proc.stderr:
            self.stderr_tail.append(line.rstrip())
            del self.stderr_tail[:-20]

    def _read_loop(self) -> None:
        assert self._proc.stdout is not None
        for line in self._proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue
            if "method" in msg and "id" in msg:
                self._handle_agent_request(msg)
            elif msg.get("method") == "session/update":
                params = msg.get("params") or {}
                with contextlib.suppress(Exception):
                    self.on_update(params.get("sessionId"), params.get("update") or {})
            elif "id" in msg:
                waiter = self._waiters.get(msg["id"])
                if waiter:
                    event, slot = waiter
                    if "error" in msg:
                        slot["error"] = msg["error"]
                    else:
                        slot["result"] = msg.get("result")
                    event.set()
        # 进程结束：唤醒所有等待者，别让请求线程挂死
        for event, slot in list(self._waiters.values()):
            slot.setdefault("error", {"message": "ACP 内核进程已退出"})
            event.set()

    def _reply(self, rid, result=None, error=None) -> None:
        obj: dict = {"jsonrpc": "2.0", "id": rid}
        if error is not None:
            obj["error"] = error
        else:
            obj["result"] = result
        with contextlib.suppress(AcpError, OSError):
            self._send(obj)

    def _workspace_path(self, raw: str) -> Path:
        path = Path(raw)
        if not path.is_absolute():
            path = self.workspace_root / path
        resolved = path.resolve()
        if resolved != self.workspace_root and self.workspace_root not in resolved.parents:
            raise AcpError(f"路径在工作区外，拒绝：{raw}")
        return resolved

    def _handle_agent_request(self, msg: dict) -> None:
        method, rid = msg["method"], msg["id"]
        params = msg.get("params") or {}
        try:
            if method == "session/request_permission":
                options = params.get("options") or []
                chosen = self.on_permission(
                    params.get("sessionId"), params.get("toolCall") or {}, options
                )
                valid = {o.get("optionId") for o in options if isinstance(o, dict)}
                if chosen and chosen in valid:
                    outcome = {"outcome": "selected", "optionId": chosen}
                else:
                    outcome = {"outcome": "cancelled"}
                self._reply(rid, {"outcome": outcome})
            elif method == "fs/read_text_file":
                path = self._workspace_path(str(params.get("path") or ""))
                content = path.read_text(encoding="utf-8", errors="replace")
                line = params.get("line")
                limit = params.get("limit")
                if isinstance(line, int) and line > 1:
                    content = "\n".join(content.splitlines()[line - 1 :])
                if isinstance(limit, int) and limit >= 0:
                    content = "\n".join(content.splitlines()[:limit])
                self._reply(rid, {"content": content})
            elif method == "fs/write_text_file":
                if self.read_only:
                    raise AcpError("当前是只读分析会话，拒绝写文件")
                path = self._workspace_path(str(params.get("path") or ""))
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(str(params.get("content") or ""), encoding="utf-8")
                self._reply(rid, None)
            else:
                self._reply(rid, error={"code": -32601, "message": f"gg-agent 不支持 {method}"})
        except Exception as e:  # 拒绝也要回话，不能让 agent 干等
            self._reply(rid, error={"code": -32000, "message": f"{type(e).__name__}: {e}"})


def mcp_servers_for(workspace_root: Path, *, read_only: bool = False) -> list[dict]:
    """session/new 的 mcpServers：把 gg-agent 工具暴露给内核。

    走本机 gg-agent CLI 的 mcp 子命令（stdio）；打包后 sys.executable
    是侧车本体时同样成立（侧车入口带 CLI 分发，见 cli_registry）。
    read_only=True 只暴露只读工具，供 AI 排查残留使用。
    """
    # 内核在工作区目录启动 MCP 子进程，包未安装（开发/侧车源码形态）
    # 时 -m gg_agent 找不到模块、握手直接断。把包所在目录经
    # PYTHONPATH 传给子进程；已安装时该目录同样无害。
    pkg_parent = str(Path(__file__).resolve().parent.parent.parent)
    env = [{"name": "PYTHONPATH", "value": pkg_parent}]
    existing = os.environ.get("PYTHONPATH")
    if existing and existing != pkg_parent:
        env[0]["value"] = pkg_parent + os.pathsep + existing
    args = ["-m", "gg_agent", "mcp", str(workspace_root)]
    if read_only:
        args.append("--read-only")
    return [
        {
            "name": "gg-agent",
            "command": sys.executable,
            "args": args,
            "env": env,
        }
    ]


@dataclass
class AgentSession:
    id: str
    kernel_id: str
    kernel_title: str
    acp_session_id: str | None = None
    status: str = "starting"  # starting|idle|running|failed|closed
    error: str | None = None
    events: list[dict] = field(default_factory=list)
    seq: int = 0
    client: AcpClient | None = None
    pending: dict[str, _PendingPermission] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def public(self, after_seq: int = 0) -> dict:
        with self.lock:
            return {
                "id": self.id,
                "kernel_id": self.kernel_id,
                "kernel_title": self.kernel_title,
                "status": self.status,
                "error": self.error,
                "seq": self.seq,
                "events": [e for e in self.events if e["seq"] > after_seq],
                "pending_permissions": [p.public() for p in self.pending.values()],
            }


class AgentSessionManager:
    """会话表：一个会话一个 ACP 内核子进程。事件经 publish 回调广播 SSE。"""

    def __init__(self, workspace_root: Path, publish=None, env: dict | None = None):
        self.workspace_root = Path(workspace_root).resolve()
        self.publish = publish or (lambda kind, data: None)
        self.env = env
        self.sessions: dict[str, AgentSession] = {}
        self._lock = threading.Lock()

    def kernels(self) -> dict:
        found = discover_kernels(self.env)
        available = [k for k in found if k["available"]]
        return {
            "kernels": found,
            "available": bool(available),
            "fallback": None
            if available
            else "未检测到 ACP Agent 内核（codex-acp / claude-agent-acp / gemini / dsh），"
            "当前使用本地指令（确定性流水线），不能自由对话。",
        }

    def _emit(self, session: AgentSession, kind: str, data: dict) -> None:
        with session.lock:
            session.seq += 1
            event = {"seq": session.seq, "kind": kind, "data": data, "ts": time.time()}
            session.events.append(event)
            del session.events[:-MAX_EVENTS_PER_SESSION]
        self.publish(
            "agent",
            {"session_id": session.id, "seq": event["seq"], "event_kind": kind, "data": data},
        )

    def create(self, kernel_id: str | None = None, *, read_only: bool = False) -> AgentSession:
        found = discover_kernels(self.env)
        chosen = None
        for kernel in found:
            if kernel_id and kernel["id"] != kernel_id:
                continue
            if kernel["available"]:
                chosen = kernel
                break
        if chosen is None:
            raise AcpKernelUnavailable(
                "未检测到可用的 ACP Agent 内核。安装 codex-acp / claude-agent-acp / "
                "gemini / dsh 任一并登录，或设置 GG_AGENT_ACP_CMD；在此之前使用本地指令。"
            )
        session = AgentSession(
            id=uuid.uuid4().hex[:12], kernel_id=chosen["id"], kernel_title=chosen["title"]
        )
        with self._lock:
            self.sessions[session.id] = session

        def on_update(acp_session_id, update):
            self._emit(session, "update", {"update": update})

        def on_permission(acp_session_id, tool_call, options):
            pending = _PendingPermission(
                request_id=uuid.uuid4().hex[:12],
                session_id=session.id,
                tool_call=tool_call,
                options=[o for o in options if isinstance(o, dict)],
            )
            with session.lock:
                session.pending[pending.request_id] = pending
            self._emit(session, "permission_request", pending.public())
            pending.event.wait(PERMISSION_TIMEOUT_SECONDS)
            with session.lock:
                session.pending.pop(pending.request_id, None)
            self._emit(
                session,
                "permission_resolved",
                {"request_id": pending.request_id, "chosen": pending.chosen},
            )
            return pending.chosen

        try:
            client = AcpClient(
                list(chosen["command"]),
                workspace_root=self.workspace_root,
                on_update=on_update,
                on_permission=on_permission,
                env=None if self.env is None else {**os.environ, **self.env},
                read_only=read_only,
            )
            session.client = client
            init = client.request(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "clientCapabilities": {
                        "fs": {
                            "readTextFile": True,
                            "writeTextFile": not read_only,
                        },
                        "terminal": False,
                    },
                    "clientInfo": {"name": "gg-agent", "version": "0.1.0"},
                },
                timeout=60,
            )
            created = client.request(
                "session/new",
                {
                    "cwd": str(self.workspace_root),
                    "mcpServers": mcp_servers_for(self.workspace_root, read_only=read_only),
                },
                timeout=60,
            )
            session.acp_session_id = created.get("sessionId")
            if not session.acp_session_id:
                raise AcpError("内核没返回 sessionId")
            # 显式选 workspace-write 模式（若内核提供）：审批走
            # session/request_permission 转前端卡片，而不是被内核
            # 本地配置的 approval_policy=never 直接拒绝工具调用
            # （#132 云机实测）。不支持 set_mode 的内核忽略即可。
            # 只读分析会话优先选 read-only 模式，没有就退回 workspace-write
            # （写文件和权限请求仍会被客户端拒绝/拦截）。
            modes = (created.get("modes") or {}).get("availableModes") or []
            mode_ids = [m.get("id") for m in modes if isinstance(m, dict)]
            mode = None
            if read_only:
                mode = next(
                    (m for m in ("read-only", "read_only", "workspace-read") if m in mode_ids),
                    None,
                )
            if mode is None and "workspace-write" in mode_ids:
                mode = "workspace-write"
            if mode is not None:
                with contextlib.suppress(Exception):
                    client.request(
                        "session/set_mode",
                        {
                            "sessionId": session.acp_session_id,
                            "modeId": mode,
                        },
                        timeout=30,
                    )
            session.status = "idle"
            self._emit(
                session,
                "ready",
                {"kernel": chosen["id"], "agent": init.get("agentInfo") or {}},
            )
        except Exception as e:
            session.status = "failed"
            session.error = f"{type(e).__name__}: {e}"
            self._emit(session, "failed", {"error": session.error})
            if session.client:
                session.client.close()
            raise AcpError(session.error) from e
        return session

    def get(self, session_id: str) -> AgentSession:
        session = self.sessions.get(session_id)
        if session is None:
            raise AcpError(f"没有这个 Agent 会话：{session_id}")
        return session

    def prompt(self, session_id: str, text: str) -> AgentSession:
        session = self.get(session_id)
        text = (text or "").strip()
        if not text:
            raise AcpError("消息不能为空")
        if session.status == "running":
            raise AcpError("上一条还在跑，先等它结束或取消")
        if session.client is None or not session.client.alive:
            session.status = "failed"
            raise AcpError("ACP 内核进程已退出，新建会话重试")
        session.status = "running"
        self._emit(session, "user", {"text": text})

        def work():
            try:
                result = session.client.request(
                    "session/prompt",
                    {
                        "sessionId": session.acp_session_id,
                        "prompt": [{"type": "text", "text": text}],
                    },
                    timeout=3600,
                )
                session.status = "idle"
                self._emit(session, "turn_done", {"stop_reason": result.get("stopReason")})
            except Exception as e:
                session.status = "failed" if not session.client.alive else "idle"
                session.error = f"{type(e).__name__}: {e}"
                self._emit(session, "turn_failed", {"error": session.error})

        threading.Thread(target=work, daemon=True, name=f"acp-prompt-{session.id}").start()
        return session

    def _auto_resolve_analysis_permission(self, session_id: str, pending: dict) -> None:
        """只读分析会话只放行白名单工具的一次性授权，其它一律拒绝。"""
        tool_call = pending.get("tool_call") or {}
        blob = json.dumps(tool_call, ensure_ascii=False).lower()
        chosen = None
        if any(name in blob for name in _ANALYSIS_READONLY_TOOLS):
            options = pending.get("options") or []
            for opt in options:
                kind = str(opt.get("kind") or "")
                if kind.startswith("allow") and "always" not in kind:
                    chosen = opt.get("optionId")
                    break
            if chosen is None:
                for opt in options:
                    if str(opt.get("kind") or "").startswith("allow"):
                        chosen = opt.get("optionId")
                        break
        with contextlib.suppress(AcpError):
            self.resolve_permission(session_id, pending["request_id"], chosen)

    def analyze_uninstall(
        self,
        game_name: str,
        game_dir: str,
        rule_candidates: list[str] | None = None,
        *,
        kernel_id: str | None = None,
        timeout: float = 120.0,
    ) -> dict:
        """用只读 ACP 会话让 AI 分析卸载残留，返回最终文本与内核信息。

        只是分析：MCP 只挂只读工具、fs 写拒绝、权限请求只放行白名单只读工具，
        超时/失败都会取消并关闭临时会话；调用方仍必须走计划→确认→隔离区。
        """
        rule_paths = [str(p) for p in (rule_candidates or [])][:40]
        prompt = (
            "你是 GG-Agent 的本地卸载残留分析助手。只读分析，不要删除、移动或修改任何文件，"
            "不要执行写入命令。\n"
            "可使用 gg-agent 的只读工具 uninstall_scan（game_name、可选 manual_paths）和 "
            "uninstall_inspect（game_name、path）核对目录结构。\n"
            "[uninstall-analysis]\n"
            f"game_name: {game_name}\n"
            f"game_dir: {game_dir}\n"
            f"rule_candidates: {json.dumps(rule_paths, ensure_ascii=False)}\n"
            "[/uninstall-analysis]\n"
            "请结合游戏名、目录名、引擎/厂商线索和 Windows 常见数据位置"
            "（Documents/My Games、Saved Games、AppData Roaming/Local、LocalLow、ProgramData、"
            "VirtualStore、隐藏目录、游戏所在盘/其他盘）找出仍可能属于这款游戏的目录。"
            "不要列出公共根目录、盘根、系统目录、工作区目录或包含其他游戏的上级目录。\n"
            "最后只输出一个 JSON 对象，格式："
            '{"candidates":[{"path":"绝对路径","reason":"依据"}],'
            '"notes":"简要说明检查了哪些位置、哪些没找到"}'
        )
        session = self.create(kernel_id, read_only=True)
        try:
            start_seq = session.public()["seq"]
            self.prompt(session.id, prompt)
            deadline = time.time() + timeout
            turn_event = None
            while time.time() < deadline:
                pub = session.public()
                for pending in pub["pending_permissions"]:
                    self._auto_resolve_analysis_permission(session.id, pending)
                turn_event = next(
                    (
                        e
                        for e in pub["events"]
                        if e["seq"] > start_seq and e["kind"] in ("turn_done", "turn_failed")
                    ),
                    None,
                )
                if turn_event is not None:
                    break
                if session.status == "failed":
                    raise AcpError(session.error or "AI 分析内核失败")
                time.sleep(0.05)
            if turn_event is None:
                self.cancel(session.id)
                raise AcpError(f"AI 分析超时（{timeout:.0f} 秒）")
            if turn_event["kind"] == "turn_failed":
                raise AcpError(str(turn_event["data"].get("error") or "AI 分析失败"))
            events = session.public(start_seq)["events"]
            chunks: list[str] = []
            for event in events:
                if event["kind"] != "update":
                    continue
                update = event["data"].get("update") or {}
                if update.get("sessionUpdate") != "agent_message_chunk":
                    continue
                content = update.get("content") or {}
                if isinstance(content, dict) and isinstance(content.get("text"), str):
                    chunks.append(content["text"])
            return {
                "text": "".join(chunks),
                "kernel": session.kernel_id,
                "kernel_title": session.kernel_title,
                "stop_reason": turn_event["data"].get("stop_reason"),
            }
        finally:
            with contextlib.suppress(Exception):
                self.close(session.id)
            with self._lock:
                self.sessions.pop(session.id, None)

    def resolve_permission(
        self, session_id: str, request_id: str, option_id: str | None
    ) -> AgentSession:
        session = self.get(session_id)
        with session.lock:
            pending = session.pending.get(request_id)
        if pending is None:
            raise AcpError("这个确认请求已处理或已过期")
        pending.chosen = option_id  # None = 用户拒绝
        pending.event.set()
        return session

    def cancel(self, session_id: str) -> AgentSession:
        session = self.get(session_id)
        # 待确认的权限先按拒绝放行，免得 agent 卡在权限上收不到取消
        with session.lock:
            pendings = list(session.pending.values())
        for pending in pendings:
            pending.chosen = None
            pending.event.set()
        if session.client and session.acp_session_id:
            session.client.notify("session/cancel", {"sessionId": session.acp_session_id})
        self._emit(session, "cancel_requested", {})
        return session

    def close(self, session_id: str) -> AgentSession:
        session = self.get(session_id)
        self.cancel(session_id)
        if session.client:
            session.client.close()
        session.status = "closed"
        self._emit(session, "closed", {})
        return session

    def close_all(self) -> None:
        for session in list(self.sessions.values()):
            with contextlib.suppress(Exception):
                if session.client:
                    session.client.close()
