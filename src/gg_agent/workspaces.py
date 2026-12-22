"""多工作区：最近列表的本机配置 + 切换前的路径校验（issue #60）。

这一层只管「哪个目录可以当工作区、最近打开过哪些」，不碰任务表和
四区状态——切换的编排（拒进行中任务、失效旧计划、重建 watcher、
发 SSE）在 server.SidecarApp.open_workspace，方便和在飞的 jobs 持久化
（PR #71）分开合并：本模块不依赖 jobs 的任何形状。

配置文件位置是侧车和 Tauri 壳的共享契约，两边必须同口径
（src-tauri/src/main.rs 的 workspace_config_path 镜像这里）：

- 环境变量 GG_AGENT_CONFIG 直接给配置文件路径，两边都优先认它；
- Windows：%APPDATA%\\gg-agent\\workspaces.json
  （APPDATA 缺失时退 %USERPROFILE%\\AppData\\Roaming）；
- macOS：~/Library/Application Support/gg-agent/workspaces.json；
- Linux：$XDG_CONFIG_HOME/gg-agent/workspaces.json，
  没设 XDG_CONFIG_HOME 就 ~/.config/gg-agent/workspaces.json。

文件形状：{"version": 1, "last": "<路径>", "recent": [{"path": ...,
"last_opened_at": <epoch 秒>}, ...]}，recent 按最近打开倒序、去重、
最多留 MAX_RECENT 条。Tauri 壳启动时读 last（没有就 recent[0]），
经 GG_AGENT_WORKSPACE 交给侧车；侧车每次打开/切换成功后回写。
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
import tempfile
import time
import uuid
from pathlib import Path

MAX_RECENT = 10
ZONES = ("downloads", "extracted", "games", "backups")
# Workspace 还会建隔离区和数据库，切换前一并查冲突，免得切到一半才爆。
_INTERNAL_ENTRIES = (".quarantine",)
_DB_NAME = "gg_agent.db"


class WorkspacePathError(Exception):
    """路径校验失败：带 HTTP 状态和稳定 code，server 层原样转 ApiError。"""

    def __init__(self, status: int, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


def default_config_path(
    *,
    platform: str | None = None,
    env: dict | None = None,
    home: Path | None = None,
) -> Path:
    """本机配置文件的默认位置。参数可注入只是为了能测三平台口径。

    GG_AGENT_CONFIG 给的是文件路径本身（不是目录），测试和便携模式
    都靠它把配置钉在临时目录里，不写用户真实配置。
    """
    env = os.environ if env is None else env
    override = (env.get("GG_AGENT_CONFIG") or "").strip()
    if override:
        return Path(override).expanduser()
    platform = sys.platform if platform is None else platform
    home = Path.home() if home is None else home
    if platform.startswith("win"):
        appdata = (env.get("APPDATA") or "").strip()
        base = Path(appdata) if appdata else home / "AppData" / "Roaming"
    elif platform == "darwin":
        base = home / "Library" / "Application Support"
    else:
        xdg = (env.get("XDG_CONFIG_HOME") or "").strip()
        base = Path(xdg) if xdg else home / ".config"
    return base / "gg-agent" / "workspaces.json"


def non_ascii_segments(path: str | Path) -> list[str]:
    """路径里的非英文段落，与启动前体检 #41 同口径。

    prelaunch._path_checks 的判法：按 / 和 \\ 切段、去掉盘符段，
    任一字符 ord > 127 的段就是非英文段落。这里照抄判法而不是
    import 私有函数，免得体检那边改签名时把切换端点一起带崩；
    两处文案也保持一致，改一处记得改另一处。
    """
    parts = [p for p in re.split(r"[\\/]+", str(path)) if p not in ("", ".")]
    if parts and re.fullmatch(r"[A-Za-z]:", parts[0]):
        parts = parts[1:]
    return [p for p in parts if any(ord(c) > 127 for c in p)]


def path_warnings(path: str | Path) -> list[dict]:
    """非英文段落提示，形状对齐体检的 check 条目（id/severity/...）。

    只是提示不是拒绝：中文路径的工作区照样能开，老游戏乱码风险
    交给用户判断，和 #41 体检 warning 不拦启动是一个口径。
    """
    segments = non_ascii_segments(path)
    if not segments:
        return []
    return [
        {
            "id": "path_non_ascii",
            "title": "路径里的中文/日文",
            "severity": "warning",
            "message": (
                f"工作区路径有非英文段落（{'、'.join(segments[:4])}）。"
                "老日文游戏走系统代码页读路径，中文和日文混排是最常见的"
                "乱码、打不开、存档写飞的原因，新引擎一般没事。"
            ),
            "suggestion": (
                "把工作区放到全英文路径，比如 D:\\Games\\gg-agent；实在要中文名，先小范围试启动。"
            ),
            "evidence": {"segments": segments},
        }
    ]


def _probe_writable(root: Path) -> bool:
    """真写一个探针文件再删掉。os.access 在 root/ACL 下都会撒谎，
    只有真写才算数；探针名带随机后缀，绝不覆盖已有文件。"""
    # TemporaryDirectory 退出自动清理自己建的探针目录，不触发真删
    # 红线（同 core.db 自检的先例）；探针里再真写一个文件才算数。
    try:
        with tempfile.TemporaryDirectory(dir=root, prefix=".gg-agent-probe-") as tmp:
            (Path(tmp) / "probe").write_bytes(b"ok")
    except OSError:
        return False
    return True


def validate_workspace_path(raw) -> tuple[Path, list[dict]]:
    """把 GUI 传来的路径验成可切换的工作区根。回 (规范化路径, 提示)。

    只接受存在且可写的绝对路径（issue #60 的原话）：相对路径的
    基准是侧车进程的 cwd，用户和 GUI 都说不清指哪，拒绝并说明；
    不存在不自动创建——打错一个字就建一棵空四区树是最难发现的
    数据「丢失」（游戏还在旧目录里，界面却空了）。
    """
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise WorkspacePathError(422, "invalid_workspace_path", "path 必须是非空的路径字符串")
    text = raw.strip()
    expanded = Path(text).expanduser()
    if not expanded.is_absolute():
        raise WorkspacePathError(
            422,
            "invalid_workspace_path",
            f"path 必须是绝对路径，收到的是相对路径：{text}",
            {"path": text},
        )
    if not expanded.exists():
        raise WorkspacePathError(
            404,
            "workspace_not_found",
            f"目录不存在：{text}。先在文件管理器里建好再打开，这里不自动创建，"
            "免得打错字建出一棵空工作区。",
            {"path": text},
        )
    if not expanded.is_dir():
        raise WorkspacePathError(
            422, "workspace_not_directory", f"不是目录：{text}", {"path": text}
        )
    root = expanded.resolve()
    if root.parent == root:
        raise WorkspacePathError(
            422,
            "invalid_workspace_path",
            "不能拿文件系统根目录当工作区，四区会直接建在根下",
            {"path": str(root)},
        )
    # POSIX 上先看权限位：root 进程真写探针永远成功，但目录被 chmod
    # 成只读是用户明确的意图，照样该拒。Windows 权限位不可靠，只靠探针。
    if os.name == "posix":
        mode = root.stat().st_mode
        if not mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH):
            raise WorkspacePathError(
                422,
                "workspace_not_writable",
                f"目录不可写（权限位只读）：{root}",
                {"path": str(root)},
            )
    # 只查 W_OK：Windows 上 os.access 对目录的 X_OK 不可靠（会误报不可写，
    # 2026-12-22 CI 实测 config 恢复因此退回默认）；真写探针才是准绳。
    if not os.access(root, os.W_OK) or not _probe_writable(root):
        raise WorkspacePathError(
            422,
            "workspace_not_writable",
            f"目录不可写：{root}。换个能写的目录，或先改权限。",
            {"path": str(root)},
        )
    for name in (*ZONES, *_INTERNAL_ENTRIES):
        entry = root / name
        if entry.exists() and not entry.is_dir():
            raise WorkspacePathError(
                422,
                "workspace_zone_conflict",
                f"{root} 里已有名为 {name} 的文件，四区建不出来；改名或换个目录再打开。",
                {"path": str(root), "conflict": name},
            )
    db_file = root / _DB_NAME
    if db_file.exists() and not db_file.is_file():
        raise WorkspacePathError(
            422,
            "workspace_zone_conflict",
            f"{root} 里 gg_agent.db 不是文件，数据库建不出来；换个目录再打开。",
            {"path": str(root), "conflict": _DB_NAME},
        )
    return root, path_warnings(root)


def _norm_key(path: str) -> str:
    """去重键：Windows 路径大小写不敏感，normcase 在 POSIX 上是恒等。"""
    return os.path.normcase(os.path.normpath(path))


class RecentWorkspaces:
    """最近工作区列表：落盘到本机配置，或纯内存（测试/嵌入场景）。

    path=None 时不落盘，recent 只活在进程里，persisted=False 如实
    报给 GUI。生产路径（server.main）永远传 default_config_path()。
    配置文件坏了（手改坏、写一半断电）不让侧车起不来：按空列表读，
    下一次 touch 原子覆盖；坏文件内容不备份——它只记路径列表，
    不是用户数据。
    """

    def __init__(self, path: str | Path | None):
        self.path = Path(path) if path else None
        self._recent: list[dict] = []
        self._last: str | None = None
        self.load_error: str | None = None
        if self.path is not None:
            self._load()

    @property
    def persisted(self) -> bool:
        return self.path is not None

    def _load(self) -> None:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError as e:
            self.load_error = f"读不了工作区配置 {self.path}：{e}"
            return
        try:
            data = json.loads(raw)
        except ValueError as e:
            self.load_error = f"工作区配置 {self.path} 不是合法 JSON，按空列表处理：{e}"
            return
        if not isinstance(data, dict):
            self.load_error = f"工作区配置 {self.path} 形状不对，按空列表处理"
            return
        last = data.get("last")
        self._last = last if isinstance(last, str) and last else None
        seen: set[str] = set()
        for item in data.get("recent") or []:
            if not isinstance(item, dict):
                continue
            p = item.get("path")
            if not isinstance(p, str) or not p or _norm_key(p) in seen:
                continue
            seen.add(_norm_key(p))
            ts = item.get("last_opened_at")
            self._recent.append(
                {"path": p, "last_opened_at": ts if isinstance(ts, (int, float)) else None}
            )
            if len(self._recent) >= MAX_RECENT:
                break

    def last(self) -> str | None:
        """上次打开的工作区：last 优先，没有就 recent 第一条。"""
        if self._last:
            return self._last
        return self._recent[0]["path"] if self._recent else None

    def recent(self) -> list[dict]:
        return [dict(item) for item in self._recent]

    def touch(self, root: str | Path, *, now: float | None = None) -> None:
        """把 root 记为最近打开并落盘。落盘失败不回滚内存状态，
        错误记在 load_error 里由 GET 端点如实报，不让切换陪葬。"""
        text = str(root)
        key = _norm_key(text)
        self._recent = [i for i in self._recent if _norm_key(i["path"]) != key]
        self._recent.insert(
            0, {"path": text, "last_opened_at": time.time() if now is None else now}
        )
        self._recent = self._recent[:MAX_RECENT]
        self._last = text
        self._save()

    def _save(self) -> None:
        if self.path is None:
            return
        payload = {"version": 1, "last": self._last, "recent": self._recent}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(f".{self.path.name}.tmp-{uuid.uuid4().hex[:8]}")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)  # 原子替换，写一半断电不留半截 JSON
        except OSError as e:
            self.load_error = f"写不了工作区配置 {self.path}：{e}（最近列表这次没落盘）"
        else:
            self.load_error = None


def resolve_startup_workspace(
    *,
    env_workspace: str | None,
    store: RecentWorkspaces,
    default_root: Path,
) -> tuple[str, str]:
    """侧车启动时选哪个工作区。回 (路径, 来源说明)。

    优先级：GG_AGENT_WORKSPACE 环境变量 > 配置里上次打开的 >
    默认 ~/GG-Agent。配置里记的目录已经不存在/不可写时不硬开
    （四区会建在半死目录里），退回默认并在来源说明里讲清，
    启动日志和 /api/workspaces 都能看见为什么没恢复上次的。
    """
    if env_workspace and env_workspace.strip():
        return env_workspace.strip(), "env"
    last = store.last()
    if last:
        try:
            root, _warnings = validate_workspace_path(last)
        except WorkspacePathError as e:
            return str(default_root), f"config-invalid: {e.message}"
        return str(root), "config"
    return str(default_root), "default"
