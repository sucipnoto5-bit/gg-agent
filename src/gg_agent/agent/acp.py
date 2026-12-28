"""ACP（Agent Client Protocol）客户端 + 可插拔 Agent 内核（issue #56）。

Sato 定版：内置 Agent 要像 Claude Code / Codex 那样工作，但不自研
LLM loop——gg-agent 做 ACP 客户端，插拔用户本机已装的内核：
codex-acp / claude-agent-acp / gemini --acp / dsh --profile acp / codebuddy --acp / atomcode acp。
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
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from gg_agent.agent.skills import build_skills_prefix

PROTOCOL_VERSION = 1
PERMISSION_TIMEOUT_SECONDS = 600.0
# 单个模型触发限流/配额 429 时，最多额外尝试的候选模型数（防止遍历几十个模型刷请求）
MAX_QUOTA_FALLBACKS = 4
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
    # 一键安装：按顺序执行的命令 argv；空 = 没有自动安装方式，只能按提示手动装
    install: tuple[tuple[str, ...], ...] = ()
    # 登录方式：none / browser（命令拉起浏览器或扫码）/ manual（用户自己在终端登录）/ api_key
    login_kind: str = "none"
    # 拉起登录的命令（browser 方式）
    login_command: tuple[str, ...] = ()
    # 登录状态检查命令（可选）：输出含 login_not_ok → 未登录；含 login_ok → 已登录；否则看退出码
    login_status: tuple[str, ...] = ()
    login_ok: str = ""
    login_not_ok: str = ""
    login_hint: str = ""


# 包名 2026-12-23 核实：旧 @zed-industries/* 已弃用，现行
# @agentclientprotocol/*；gemini 原生支持 --acp。
KNOWN_KERNELS: tuple[KernelSpec, ...] = (
    KernelSpec(
        "codex",
        "Codex",
        "codex-acp",
        install_hint="npm install -g @agentclientprotocol/codex-acp（并登录 Codex）",
        install=(("npm", "install", "-g", "@agentclientprotocol/codex-acp"),),
        login_kind="browser",
        login_command=("codex", "login"),
        login_status=("codex", "login", "status"),
        login_not_ok="Not logged in",
        login_hint="会打开浏览器完成 OpenAI 登录；登录完成后自动继续。",
    ),
    KernelSpec(
        "claude",
        "Claude Code",
        "claude-agent-acp",
        install_hint="npm install -g @agentclientprotocol/claude-agent-acp（并登录 Claude Code）",
        install=(("npm", "install", "-g", "@agentclientprotocol/claude-agent-acp"),),
        login_kind="browser",
        login_command=("claude", "auth", "login"),
        login_status=("claude", "auth", "status"),
        login_ok='"loggedIn": true',
        login_hint="会打开浏览器完成 Anthropic 登录；登录完成后自动继续。",
    ),
    KernelSpec(
        "gemini",
        "Gemini CLI",
        "gemini",
        ("--acp",),
        install_hint="npm install -g @google/gemini-cli（并登录 Gemini）",
        install=(("npm", "install", "-g", "@google/gemini-cli"),),
        login_kind="manual",
        login_hint=(
            "安装后在终端运行一次 gemini，按提示在浏览器完成 Google 登录（或设置 GEMINI_API_KEY）。"
        ),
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
        install=(("npm", "install", "-g", "@deepseek-ai/dsh"),),
        login_kind="api_key",
        login_hint=(
            "在启动 GGA 的环境变量里设置 DEEPSEEK_API_KEY，"
            "或在 dsh 的 profile 里配好模型 provider/key。"
        ),
    ),
    # CodeBuddy CLI 自带 ACP v1 服务端（`codebuddy --acp`，ndJsonStream over stdio），
    # 登录态复用 `~/.codebuddy`；session/new 前要求已登录。
    KernelSpec(
        "codebuddy",
        "CodeBuddy",
        "codebuddy",
        ("--acp",),
        install_hint=(
            "npm install -g @tencent-ai/codebuddy-code --registry=https://registry.npmjs.org"
            "（并登录 CodeBuddy）"
        ),
        install=(
            (
                "npm",
                "install",
                "-g",
                "@tencent-ai/codebuddy-code",
                "--registry=https://registry.npmjs.org",
            ),
        ),
        login_kind="manual",
        login_hint="安装后在终端运行一次 codebuddy，按提示在浏览器/扫码登录 CodeBuddy。",
    ),
    # AtomCode（atomgit，5.3+）内置隐藏 ACP v1/v2 服务端子命令 `atomcode acp`；
    # 登录态复用 `~/.atomcode/auth.toml`，模型通过 configOptions(category=model) +
    # session/set_config_option 暴露与切换。
    KernelSpec(
        "atomcode",
        "AtomCode",
        "atomcode",
        ("acp", "--no-telemetry"),
        install_hint="安装 AtomCode CLI 后运行 atomcode login 登录（内置 atomcode acp 子命令）",
        login_kind="browser",
        login_command=("atomcode", "login"),
        login_status=("atomcode", "status"),
        login_ok="Logged in as",
        login_not_ok="Not logged in",
        login_hint="会打开浏览器完成 AtomGit 登录；登录完成后自动继续。",
    ),
    # OpenCode（opencode-ai）：`opencode acp` 是标准 ACP 服务端；模型供应商用
    # `opencode auth login` 登录后保存在它自己的配置里。
    KernelSpec(
        "opencode",
        "OpenCode",
        "opencode",
        ("acp",),
        install_hint="npm install -g opencode-ai（并运行 opencode auth login 登录）",
        install=(("npm", "install", "-g", "opencode-ai"),),
        login_kind="manual",
        login_hint="运行 opencode auth login 选择模型供应商并登录。",
    ),
)


def _kernel_login(spec: KernelSpec) -> dict:
    return {
        "kind": spec.login_kind,
        "command": list(spec.login_command),
        "hint": spec.login_hint,
    }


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
                "install": [],
                "login": {"kind": "none", "command": [], "hint": ""},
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
                "install": [list(argv) for argv in spec.install],
                "login": _kernel_login(spec),
            }
        )
    preferred = (env.get("GG_AGENT_ACP_KERNEL") or "").strip()
    if preferred:
        out.sort(key=lambda k: 0 if k["id"] == preferred else 1)
    return out


class AcpError(RuntimeError):
    def __init__(self, message: str, *, code: int | None = None, status: int | None = None):
        super().__init__(message)
        self.code = code
        self.status = status


# CodeBuddy CLI 与 WorkBuddy 共用 CODEBUDDY_* 前缀：WorkBuddy 宿主会注入
# 会话/模型/MCP 等内部变量（如 CODEBUDDY_CURRENT_MODEL_ID 指向宿主当前模型、
# CODEBUDDY_FORCE_LITE_WB_BUNDLE 让内核直接退出），不能透传给内核。
# 只保留真正属于 CodeBuddy CLI 用户配置的几项。
_CODEBUDDY_ENV_ALLOWLIST = frozenset(
    {
        "CODEBUDDY_API_KEY",
        "CODEBUDDY_BASE_URL",
        "CODEBUDDY_MODEL",
        "CODEBUDDY_CONFIG_DIR",
        "CODEBUDDY_HOME",
        "CODEBUDDY_AUTH_TOKEN",
    }
)


def _child_env(extra: dict | None = None) -> dict:
    """ACP 内核子进程环境：剔除宿主（WorkBuddy）注入的 CODEBUDDY_* 内部变量。"""
    env = {**os.environ, **(extra or {}), "PYTHONIOENCODING": "utf-8"}
    for key in list(env):
        if key.startswith("CODEBUDDY_") and key not in _CODEBUDDY_ENV_ALLOWLIST:
            env.pop(key, None)
    return env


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
    ):
        self.command = command
        self.workspace_root = Path(workspace_root).resolve()
        self.on_update = on_update
        self.on_permission = on_permission  # (session_id, tool_call, options) -> optionId|None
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
            env=_child_env(env),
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
            data = err.get("data") if isinstance(err.get("data"), dict) else {}
            status = data.get("statusCode")
            detail = err.get("data") if isinstance(err.get("data"), str) else ""
            msg = f"ACP {method} 失败：{err.get('message') or err}"
            if detail and detail not in msg:
                # AtomCode 对未实现方法回 -32603 message="Internal error" data="unhandled request"，
                # 不带出 data 会让上层无法识别「方法不支持」并回退到 set_config_option。
                msg = f"{msg}：{detail[:200]}"
            raise AcpError(
                msg,
                code=err.get("code") if isinstance(err.get("code"), int) else None,
                status=status if isinstance(status, int) else None,
            )
        return slot.get("result") or {}

    def notify(self, method: str, params: dict) -> None:
        with contextlib.suppress(AcpError, OSError):
            self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def close(self) -> None:
        self._closed.set()
        proc = self._proc
        if proc.poll() is None:
            if sys.platform == "win32":
                # npm 的 .CMD 包装器会拉起 node 子进程，terminate cmd.exe 不会带走
                # 子进程；按进程树收掉，避免每次关闭会话残留一个内核进程。
                with contextlib.suppress(Exception):
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=8,
                        check=False,
                    )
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
                path = self._workspace_path(str(params.get("path") or ""))
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(str(params.get("content") or ""), encoding="utf-8")
                self._reply(rid, None)
            else:
                self._reply(rid, error={"code": -32601, "message": f"gg-agent 不支持 {method}"})
        except Exception as e:  # 拒绝也要回话，不能让 agent 干等
            self._reply(rid, error={"code": -32000, "message": f"{type(e).__name__}: {e}"})


def mcp_servers_for(workspace_root: Path) -> list[dict]:
    """将启用的会话工具传给 ACP 内核。"""
    from gg_agent.agent.mcp_registry import build_acp_mcp_servers

    servers = build_acp_mcp_servers(workspace_root)
    if not getattr(sys, "frozen", False):
        # 开发侧车在工作区启动 MCP，源码不一定已安装到解释器。
        pkg_parent = str(Path(__file__).resolve().parent.parent.parent)
        existing = os.environ.get("PYTHONPATH")
        value = os.pathsep.join(p for p in (pkg_parent, existing) if p)
        for server in servers:
            if server["name"] == "gg-agent":
                server["env"].append({"name": "PYTHONPATH", "value": value})
    return servers


def _extract_models(created: dict) -> tuple[list[dict], str | None]:
    """从 session/new 响应提取模型列表与当前模型。

    兼容两种形状：ACP `models.availableModels/currentModelId`（CodeBuddy 等），
    以及新版 `configOptions` 里的 category/id == "model" 下拉项。
    """
    info = created.get("models") or {}
    raw_list = info.get("availableModels") if isinstance(info, dict) else None
    current = info.get("currentModelId") if isinstance(info, dict) else None
    if not isinstance(raw_list, list) or not raw_list:
        for opt in created.get("configOptions") or []:
            if not isinstance(opt, dict):
                continue
            if opt.get("category") == "model" or opt.get("id") == "model":
                raw_list = [
                    {
                        "modelId": o.get("value"),
                        "name": o.get("name"),
                        "description": o.get("description"),
                    }
                    for o in (opt.get("options") or [])
                    if isinstance(o, dict)
                ]
                current = opt.get("currentValue") or current
                break
    models: list[dict] = []
    for item in raw_list or []:
        if not isinstance(item, dict) or not isinstance(item.get("modelId"), str):
            continue
        desc = item.get("description")
        models.append(
            {
                "id": item["modelId"],
                "name": str(item.get("name") or item["modelId"]),
                "description": desc if isinstance(desc, str) else None,
            }
        )
    if current is not None and not isinstance(current, str):
        current = None
    return models, current or (models[0]["id"] if models else None)


def build_handoff_prompt(text: str, handoff: str) -> str:
    """把前序内核的对话交接摘要与用户本轮原话组合成发给新内核的首条 prompt。

    明确「背景继承而非待执行任务」，防止新内核把交接材料当成要复述的新任务。
    """
    return (
        "【会话交接 · 背景继承】\n"
        "你正在接替另一个 AI 助手继续同一段对话。以下是前序会话中用户与助手的对话记录"
        "及已执行的工具动作摘要，请把它们当作你自己已经了解的对话背景：记住其中提到的"
        "偏好、文件路径、游戏名、链接、任务进度和已做过的决定；不要逐字复述这份材料，"
        "也不要专门解释「我收到了交接」，直接在此基础上回应下方用户的新指令。\n"
        "----- 交接背景开始 -----\n"
        f"{handoff.strip()}\n"
        "----- 交接背景结束 -----\n\n"
        "【用户本轮新指令】\n"
        f"{text.strip()}"
    )


_QUOTA_RE = re.compile(r"\b429\b|quota exceeded|rate[\s_-]?limit|frequency limit", re.IGNORECASE)


def _is_quota_error(exc: Exception) -> bool:
    if getattr(exc, "status", None) == 429:
        return True
    return bool(_QUOTA_RE.search(str(exc)))


def _fallback_candidates(models: list[dict], current: str | None) -> list[str]:
    """限流后的候选模型顺序：优先轻量 flash/lite（跳过付费特化 -paid 后缀与当前模型）。"""
    ids = [m["id"] for m in models if isinstance(m.get("id"), str) and m["id"] != current]
    light = [
        i for i in ids if ("flash" in i.lower() or "lite" in i.lower()) and not i.endswith("-paid")
    ]
    rest = [i for i in ids if i not in light]
    return light + rest


@dataclass
class AgentSession:
    id: str
    kernel_id: str
    kernel_title: str
    acp_session_id: str | None = None
    status: str = "starting"  # starting|idle|running|failed|closed
    error: str | None = None
    model_id: str | None = None
    models: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    seq: int = 0
    client: AcpClient | None = None
    pending: dict[str, _PendingPermission] = field(default_factory=dict)
    system_prompt_sent: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)
    prompts_sent: int = 0

    def public(self, after_seq: int = 0) -> dict:
        with self.lock:
            return {
                "id": self.id,
                "kernel_id": self.kernel_id,
                "kernel_title": self.kernel_title,
                "status": self.status,
                "error": self.error,
                "model_id": self.model_id,
                "models": [dict(m) for m in self.models],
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
            else "未检测到 ACP Agent 内核（codex-acp / claude-agent-acp / gemini / "
            "dsh / codebuddy / atomcode / opencode），当前使用本地指令（确定性流水线），"
            "不能自由对话。",
        }

    def _emit(self, session: AgentSession, kind: str, data: dict) -> None:
        with session.lock:
            session.seq += 1
            event = {"seq": session.seq, "kind": kind, "data": data, "ts": time.time()}
            session.events.append(event)
            del session.events[:-MAX_EVENTS_PER_SESSION]
        self.publish(
            "agent",
            {
                "session_id": session.id,
                "seq": event["seq"],
                "event_kind": kind,
                "data": data,
                "ts": event["ts"],
            },
        )

    def create(self, kernel_id: str | None = None, model_id: str | None = None) -> AgentSession:
        found = discover_kernels(self.env)
        chosen = None
        for kernel in found:
            if kernel_id and kernel["id"] != kernel_id:
                continue
            if kernel["available"]:
                chosen = kernel
                break
        if chosen is None:
            raise AcpError(
                "未检测到可用的 ACP Agent 内核。安装 codex-acp / claude-agent-acp / "
                "gemini / dsh / codebuddy / atomcode 任一并登录，或设置 GG_AGENT_ACP_CMD；"
                "在此之前使用本地指令。"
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
            # Windows 上 npm 内核是 .CMD 包装器，裸命令名交给 Popen 会 WinError 2；
            # 用 discover_kernels 解析出的真实路径（含扩展名）作为 argv[0]。
            argv = list(chosen["command"])
            if chosen.get("path"):
                argv[0] = chosen["path"]
            client = AcpClient(
                argv,
                workspace_root=self.workspace_root,
                on_update=on_update,
                on_permission=on_permission,
                env=None if self.env is None else {**os.environ, **self.env},
            )
            session.client = client
            init = client.request(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "clientCapabilities": {
                        "fs": {"readTextFile": True, "writeTextFile": True},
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
                    "mcpServers": mcp_servers_for(self.workspace_root),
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
            modes = (created.get("modes") or {}).get("availableModes") or []
            if any(m.get("id") == "workspace-write" for m in modes if isinstance(m, dict)):
                with contextlib.suppress(Exception):
                    client.request(
                        "session/set_mode",
                        {
                            "sessionId": session.acp_session_id,
                            "modeId": "workspace-write",
                        },
                        timeout=30,
                    )
            session.models, session.model_id = _extract_models(created)
            requested = (
                (model_id or "").strip()
                or (self.env or {}).get("GG_AGENT_ACP_MODEL", "").strip()
                or os.environ.get("GG_AGENT_ACP_MODEL", "").strip()
            )
            if requested and requested != session.model_id:
                self._check_model_known(session, requested)
                self._apply_model(session, requested)
                session.model_id = requested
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

    def _check_model_known(self, session: AgentSession, model_id: str) -> None:
        if session.models and model_id not in {m["id"] for m in session.models}:
            options = "、".join(m["id"] for m in session.models[:10])
            raise AcpError(f"内核不支持模型 {model_id}；可选：{options}")

    def _apply_model(self, session: AgentSession, model_id: str) -> None:
        assert session.client is not None
        try:
            session.client.request(
                "session/set_model",
                {"sessionId": session.acp_session_id, "modelId": model_id},
                timeout=30,
            )
        except AcpError as first_err:
            # 部分新版 ACP 内核只实现 session/set_config_option；不支持 set_model 时再试它。
            # 标准实现回 -32601；AtomCode 回 -32603 且 data="unhandled request"。
            msg = str(first_err).lower()
            method_unsupported = first_err.code == -32601 or (
                first_err.code == -32603
                and any(
                    k in msg
                    for k in (
                        "unhandled",
                        "not found",
                        "unknown method",
                        "not implemented",
                        "unsupported",
                    )
                )
            )
            if not method_unsupported:
                raise
            try:
                session.client.request(
                    "session/set_config_option",
                    {
                        "sessionId": session.acp_session_id,
                        "configId": "model",
                        "value": model_id,
                    },
                    timeout=30,
                )
            except AcpError:
                raise first_err from None

    def set_model(self, session_id: str, model_id: str) -> AgentSession:
        session = self.get(session_id)
        model_id = (model_id or "").strip()
        if not model_id:
            raise AcpError("model_id 不能为空")
        if session.status == "running":
            raise AcpError("上一条还在跑，结束后再切换模型")
        if session.client is None or not session.client.alive or session.status == "closed":
            raise AcpError("ACP 内核进程已退出，请新建会话")
        self._check_model_known(session, model_id)
        self._apply_model(session, model_id)
        old = session.model_id
        session.model_id = model_id
        session.error = None
        self._emit(session, "model_changed", {"model_id": model_id, "from": old, "reason": "user"})
        return session

    def prompt(self, session_id: str, text: str, handoff: str | None = None) -> AgentSession:
        session = self.get(session_id)
        text = (text or "").strip()
        handoff_clean = (handoff or "").strip()
        if not text:
            raise AcpError("消息不能为空")
        if session.status == "running":
            raise AcpError("上一条还在跑，先等它结束或取消")
        if session.client is None or not session.client.alive:
            session.status = "failed"
            raise AcpError("ACP 内核进程已退出，新建会话重试")
        session.status = "running"
        session.error = None
        # user 事件只记干净原话（重连回放/再交接不会二次嵌套交接材料），
        # 交接背景仅拼进发给内核的 session/prompt 线上文本。
        self._emit(
            session,
            "user",
            {"text": text, **({"handoff_chars": len(handoff_clean)} if handoff_clean else {})},
        )
        wire_text = build_handoff_prompt(text, handoff_clean) if handoff_clean else text
        # 技能剧本（P1-1）：会话首条 prompt 前注入已启用技能的前缀。
        # 只编排不赋权：技能文本不改任何工具的权限模型。
        if session.prompts_sent == 0:
            skills_prefix = build_skills_prefix(self.workspace_root)
            if skills_prefix:
                wire_text = f"{skills_prefix}\n\n{wire_text}"
        session.prompts_sent += 1
        if not session.system_prompt_sent:
            # 提示词包 Agent 系统提示词（可编辑）只在首条注入线上文本，
            # user 事件仍只记原话。
            from gg_agent import prompt_pack

            system = prompt_pack.load_prompt("agent_system", self.workspace_root)["text"]
            if system:
                wire_text = f"【系统提示】\n{system}\n\n{wire_text}"
            session.system_prompt_sent = True

        def prompt_once() -> dict:
            return session.client.request(
                "session/prompt",
                {
                    "sessionId": session.acp_session_id,
                    "prompt": [{"type": "text", "text": wire_text}],
                },
                timeout=3600,
            )

        def work():
            try:
                try:
                    result = prompt_once()
                except Exception as first_err:
                    # 默认模型触发配额/限流 429 时，自动换轻量可用模型再试（有上限）；
                    # 非限流错误或全部候选仍限流则如实报错给前端。
                    if not _is_quota_error(first_err):
                        raise
                    tried = {session.model_id} if session.model_id else set()
                    last_err: Exception = first_err
                    result = None
                    tried_count = 0
                    for cand in _fallback_candidates(session.models, session.model_id):
                        if cand in tried or tried_count >= MAX_QUOTA_FALLBACKS:
                            continue
                        tried.add(cand)
                        tried_count += 1
                        if not session.client.alive or session.status == "closed":
                            raise first_err from None
                        old = session.model_id
                        try:
                            self._apply_model(session, cand)
                        except Exception as switch_err:
                            last_err = switch_err
                            continue
                        session.model_id = cand
                        self._emit(
                            session,
                            "model_changed",
                            {"model_id": cand, "from": old, "reason": "quota_fallback"},
                        )
                        try:
                            result = prompt_once()
                            break
                        except Exception as retry_err:
                            last_err = retry_err
                            if not _is_quota_error(retry_err):
                                break
                    if result is None:
                        raise last_err from first_err
                session.status = "idle"
                self._emit(session, "turn_done", {"stop_reason": result.get("stopReason")})
            except Exception as e:
                session.status = "failed" if not session.client.alive else "idle"
                session.error = f"{type(e).__name__}: {e}"
                self._emit(session, "turn_failed", {"error": session.error})

        threading.Thread(target=work, daemon=True, name=f"acp-prompt-{session.id}").start()
        return session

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
