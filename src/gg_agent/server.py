"""侧车 HTTP 服务（ADR-0002：本地 HTTP）。标准库实现，不引 FastAPI。

理由：接口面还在长，标准库够用且免 uv.lock 冲突；稳定后再评估框架。

安全形状（红线相关，改之前先读）：
- 只绑 127.0.0.1；每个请求都要 X-GG-Token，用 compare_digest 比。
  持有 token 的就是本机 GUI——它不是多用户权限系统，确认 token 防的是
  误点和重放，不是防 token 持有者本人。
- 路径参数一律是四区相对路径（downloads/…、games/…），绝对路径、..、
  盘符、符号链接穿越都在进服务层之前拒绝。服务层自己还有一层核查，
  删除面不靠单层把关。
- 清理/卸载是计划 → 确认 → 执行三步：计划存在服务端，GUI 拿不到也改不了
  计划本体；确认 token 本地生成、一次性、绑定计划哈希（agent.tools 与
  m5_library.uninstall 的既有确认门，这里不复制逻辑）。
- 密码（解压/提取码）只在内存里过手，不进 op_log、不进错误消息、不进 SSE。

长任务（解压/下载）进任务表跑后台线程，进度经 SSE 推；同步端点只做
计划和确认门这种快操作。清理/卸载的移动同盘通常瞬间完成，所以同步执行
但照样发 SSE 事件；跨盘大游戏会占住那一个请求线程，ThreadingHTTPServer
下其它请求不受影响，这条在文档里写明了。

网盘路线如实标注：pan-engine 命令没配置时直接 501 说明，不假装入队；
配置了就走既有 PanEngineClient（mock 引擎验过协议，真账号待真机扫码）。
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import secrets
import shlex
import sqlite3
import sys
import threading
import time
import urllib.parse
import uuid
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from gg_agent import __version__
from gg_agent.agent.tools import ConfirmationRequired, ToolRegistry, Workspace
from gg_agent.core import db
from gg_agent.core.crypto import CryptoUnavailable
from gg_agent.core.safety import SafetyError
from gg_agent.m1_downloader.driver import USER_NOTICE, TaskQueue
from gg_agent.m1_downloader.fallback import direct_download, health_check, safe_filename
from gg_agent.m2_extractor.nested import check_volumes
from gg_agent.m2_extractor.passwords import PasswordVault, try_passwords
from gg_agent.m2_extractor.scheduler import PasswordRequired, Scheduler
from gg_agent.m3_translator.find_cn import parse_share_text, search_localization
from gg_agent.m3_translator.realtime import build_luna_config, detect_engine
from gg_agent.m5_library.library import junk_candidates, scan_library, storage_report
from gg_agent.m5_library.uninstall import UninstallGate, build_uninstall_plan

ZONES = ("downloads", "extracted", "games", "backups")
PLAN_TTL_SECONDS = 1800
MAX_BODY_BYTES = 1 << 20
# Tauri webview 与 Vite dev 的来源。token 才是门，CORS 只是让浏览器肯发请求；
# 不反射任意 Origin，免得随便一个本地网页都能探这个端口的响应形状。
_ALLOWED_ORIGINS = {
    "http://localhost:1420",
    "http://127.0.0.1:1420",
    "tauri://localhost",
    "http://tauri.localhost",
    "https://tauri.localhost",
}
_DRIVE = re.compile(r"^[a-zA-Z]:")
_URL = re.compile(r"https?://[^\s\"'<>一-鿿【】，。]+")
_PAN_HOST = re.compile(r"(pan\.quark\.cn|pan\.baidu\.com|123pan|123865|mega\.nz)")
_SAVE_NAMES = ("save", "saves", "存档")

# SSE 订阅者：每个连接一个队列；publish_event 广播进度事件
_SUBSCRIBERS: set[queue.Queue] = set()


def publish_event(kind: str, data: dict) -> None:
    """广播进度事件（下载/解压/翻译）给所有 SSE 订阅者；无订阅者时静默丢弃。"""
    for q in list(_SUBSCRIBERS):
        with contextlib.suppress(queue.Full):  # 慢订阅者丢事件，绝不堵住发布方
            q.put_nowait({"kind": kind, "data": data, "ts": time.time()})


class ApiError(Exception):
    """统一错误形态：{"error": {"code", "message", "details"}}。

    code 是 GUI 分支用的稳定标识，message 是给人看的中文，别把两者混用。
    """

    def __init__(self, status: int, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


def _bad(code: str, message: str, details: dict | None = None) -> ApiError:
    return ApiError(422, code, message, details)


class SidecarApp:
    """业务端点的状态与逻辑：四区、任务表、待确认计划。

    和 HTTP 层分开，是为了测试能不起服务器就查状态；但端点行为的验收
    仍走真 HTTP（tests/test_sidecar_api.py），不拿直调冒充链路。
    """

    def __init__(
        self,
        workspace: Workspace,
        pan_cmd: list[str] | None = None,
        openlist_client=None,
    ):
        workspace.root = workspace.root.resolve()  # DB 路径与四区校验要同一个基准
        workspace.db_path = workspace.root / "gg_agent.db"
        self.ws = workspace
        self.reg = ToolRegistry(workspace)
        self.uninstall_gate = UninstallGate()
        self.scheduler = Scheduler()
        self._pan_cmd = pan_cmd
        self._pan = None
        self.openlist = openlist_client
        self._jobs: dict[str, dict] = {}
        self._cleanup_plans: dict[str, dict] = {}
        self._uninstall_plans: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._destructive = threading.Lock()

    # -- 路径：四区相对路径是 API 唯一认的路径形状 --------------------------
    def rel(self, path: str | Path) -> str | None:
        try:
            return Path(path).resolve().relative_to(self.ws.root).as_posix()
        except ValueError:
            return None

    def zone_path(self, value, zones: tuple[str, ...], *, field: str = "path", kind=None) -> Path:
        """把 GUI 传来的四区相对路径钉死在区内，穿越一律 422。

        拒：非字符串/空/NUL、绝对路径、盘符、..、不在允许区、任一层是
        符号链接、resolve 后逃出区根。kind='file'/'dir' 时顺带核存在性，
        不存在是 404 而不是 422，GUI 提示能分开。
        """
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            raise _bad("invalid_path", f"{field} 必须是非空的四区相对路径")
        raw = value.strip().replace("\\", "/")
        if raw.startswith("/") or _DRIVE.match(raw):
            raise _bad("path_outside_workspace", f"{field} 不接受绝对路径，只认四区相对路径")
        parts = [p for p in raw.split("/") if p not in ("", ".")]
        if not parts or ".." in parts:
            raise _bad("path_outside_workspace", f"{field} 含路径穿越，拒绝")
        if parts[0] not in zones:
            raise _bad(
                "path_outside_workspace",
                f"{field} 必须在 {'/'.join(zones)} 区内，收到的是 {parts[0]!r}",
            )
        if len(parts) < 2:
            raise _bad("invalid_path", f"{field} 不能就是区根目录本身")
        # 任一层是链接就拒：resolve 会把链接悄悄展开成区外真实路径，
        # 卸载门对符号链接的拒绝也会被 resolve 绕过去。
        probe = self.ws.root
        for part in parts:
            probe = probe / part
            if probe.is_symlink():
                raise _bad("path_outside_workspace", f"{field} 经过符号链接，拒绝")
        resolved = self.ws.root.joinpath(*parts).resolve()
        zone_root = (self.ws.root / parts[0]).resolve()
        if not resolved.is_relative_to(zone_root) or resolved == zone_root:
            raise _bad("path_outside_workspace", f"{field} 解析后不在 {parts[0]} 区内")
        if kind == "file" and not resolved.is_file():
            raise ApiError(404, "not_found", f"文件不存在：{raw}")
        if kind == "dir" and not resolved.is_dir():
            raise ApiError(404, "not_found", f"目录不存在：{raw}")
        return resolved

    # -- 任务表 -------------------------------------------------------------
    def _new_job(self, kind: str, label: str) -> dict:
        job = {
            "id": uuid.uuid4().hex[:12],
            "kind": kind,
            "label": label,
            "status": "queued",
            "progress": None,
            "message": "",
            "result": None,
            "error": None,
            "created_at": time.time(),
            "updated_at": time.time(),
        }
        with self._lock:
            self._jobs[job["id"]] = job
            while len(self._jobs) > 100:  # 内存任务表只留最近 100 个，历史在 op_log
                oldest = min(self._jobs.values(), key=lambda j: j["created_at"])
                if oldest["id"] == job["id"]:
                    break
                self._jobs.pop(oldest["id"], None)
        return job

    def _update_job(self, job: dict, **kw) -> None:
        with self._lock:
            job.update(kw, updated_at=time.time())
            snapshot = dict(job)
        publish_event("job", snapshot)

    def _run_job(self, job: dict, fn) -> None:
        def work():
            self._update_job(job, status="running")
            try:
                result = fn()
            except ApiError as e:
                self._update_job(job, status="failed", error={"code": e.code, "message": e.message})
            except PasswordRequired as e:
                self._update_job(
                    job, status="failed", error={"code": "password_required", "message": str(e)}
                )
            except SafetyError as e:
                self._update_job(
                    job, status="failed", error={"code": "safety_blocked", "message": str(e)}
                )
            except Exception as e:  # 任务失败要能看见原因，不能让线程静默死
                self._update_job(
                    job,
                    status="failed",
                    error={"code": "job_failed", "message": f"{type(e).__name__}: {e}"},
                )
            else:
                self._update_job(job, status="done", progress=1.0, result=result)

        threading.Thread(target=work, daemon=True).start()

    def jobs(self) -> list[dict]:
        with self._lock:
            return sorted((dict(j) for j in self._jobs.values()), key=lambda j: -j["created_at"])

    def job(self, job_id: str) -> dict:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise ApiError(404, "not_found", f"任务不存在：{job_id}")
        return dict(job)

    # -- 状态与文件 ---------------------------------------------------------
    def status(self) -> dict:
        backends = {b.name: bool(getattr(b, "exe", True)) for b in self.scheduler.backends}
        return {
            "version": __version__,
            "platform": sys.platform,
            "workspace": str(self.ws.root),
            "zones": list(ZONES),
            "capabilities": {
                "extract_backends": backends,
                "pan_engine": {
                    "configured": bool(self._pan_cmd),
                    "detail": (
                        "已配置命令；协议用 mock 引擎验过，真账号扫码待真机"
                        if self._pan_cmd
                        else "未配置 GG_AGENT_PAN_ENGINE，网盘链接会如实报错，不假装入队"
                    ),
                },
                "luna_translator": {
                    "configured": False,
                    "detail": "引擎检测与配置预览可用；Luna 真配置/一键启动待 Windows 真机",
                },
                "localization_search": {
                    "configured": False,
                    "detail": "没有资源站 fetch 源；文案解析与质量排序可用，在线搜索不假装有",
                },
                "openlist": {
                    "configured": self.openlist is not None,
                    "detail": (
                        "OpenList 渠道就绪：枚举/下载可用"
                        if self.openlist is not None
                        else "未配置 GG_AGENT_OPENLIST_URL/TOKEN，OpenList 渠道不可用"
                    ),
                },
            },
            "user_notice": USER_NOTICE,
        }

    def files(self, zone: str) -> list[dict]:
        if zone not in ZONES:
            raise _bad("invalid_zone", f"zone 必须是 {'/'.join(ZONES)} 之一")
        out = []
        for p in sorted((self.ws.root / zone).rglob("*")):
            if p.is_file() and not p.is_symlink():
                out.append(
                    {
                        "path": self.rel(p),
                        "name": p.name,
                        "size": p.stat().st_size,
                        "mtime": p.stat().st_mtime,
                    }
                )
        return out

    # -- 游戏库 -------------------------------------------------------------
    def scan(self) -> list[dict]:
        with db.connect(self.ws.db_path) as conn:
            found = scan_library(conn, self.ws.root / "games")
        return [
            {
                "name": g["name"],
                "path": self.rel(g["path"]) or g["path"],
                "size_bytes": g["size_bytes"],
                "executables": [self.rel(e) or e for e in g["executables"]],
                "save_path": self.rel(g["save_path"]) if g["save_path"] else None,
            }
            for g in found
        ]

    def games(self) -> list[dict]:
        with db.connect(self.ws.db_path) as conn:
            rows = conn.execute(
                "SELECT name,path,size_mb,save_path,version FROM installed_games ORDER BY name"
            ).fetchall()
        return [
            {
                "name": r["name"],
                "path": self.rel(r["path"]) or r["path"],
                "size_bytes": int((r["size_mb"] or 0) * 1e6),
                "save_path": self.rel(r["save_path"]) if r["save_path"] else None,
                "version": r["version"],
                "exists": Path(r["path"]).is_dir(),
            }
            for r in rows
        ]

    def storage(self) -> dict:
        return storage_report(self.ws.root)

    def junk(self) -> list[dict]:
        out = []
        for item in junk_candidates(self.ws.root):
            rel = self.rel(item["path"])
            if rel and rel.split("/")[0] in ZONES:  # 隔离区里的不算新垃圾
                out.append({**item, "path": rel})
        return out

    def deploy(self, body: dict) -> dict:
        src = self.zone_path(body.get("extracted"), ("extracted",), field="extracted", kind="dir")
        name = body.get("game_name")
        if not isinstance(name, str) or not name.strip():
            raise _bad("invalid_game_name", "game_name 不能为空")
        with self._destructive:
            try:
                result = self.reg.deploy(str(src), name.strip())
            except ConfirmationRequired as e:
                raise ApiError(409, "deploy_conflict", str(e)) from e
        publish_event("library", {"stage": "deployed", "game": name.strip()})
        return {"path": self.rel(result["path"]), "operation_id": result["operation_id"]}

    # -- 解压 ---------------------------------------------------------------
    def extract_plan(self, body: dict) -> dict:
        archive = self.zone_path(
            body.get("archive"), ("downloads", "extracted"), field="archive", kind="file"
        )
        password = body.get("password") or None
        plan = self.scheduler.inspect(archive, password)
        vol = check_volumes(archive)
        dest = self.ws.root / "extracted" / archive.stem
        return {
            "archive": self.rel(archive),
            "dest": self.rel(dest) or f"extracted/{archive.stem}",
            "dest_exists": dest.exists() and any(dest.iterdir()),
            "volumes": (
                {"base": vol.base, "present": vol.present, "missing": vol.missing} if vol else None
            ),
            "password_supplied": bool(password),
            **plan,
        }

    def _vault_password(self, archive: Path, fmt: str) -> str | None:
        """没给密码时试密码库。库为空/钥匙串不可用都只是没候选，不是错误。"""
        try:
            with db.connect(self.ws.db_path) as conn:
                candidates = PasswordVault(conn).candidates(archive)
        except (CryptoUnavailable, sqlite3.Error, OSError):
            return None  # 钥匙串不可用/库锁/IO 都只是没候选；真 bug 不吞
        if not candidates:
            return None
        backends = self.scheduler.candidates(fmt)
        found = try_passwords(
            archive, candidates, lambda path, pwd: any(b.test(path, pwd) for b in backends)
        )
        return found or None

    def extract_job(self, body: dict) -> dict:
        archive = self.zone_path(
            body.get("archive"), ("downloads", "extracted"), field="archive", kind="file"
        )
        password = body.get("password") or None
        plan = self.extract_plan({**body, "archive": self.rel(archive)})
        if plan["volumes"] and plan["volumes"]["missing"]:
            raise _bad(
                "volumes_missing",
                f"分卷不完整：缺 {plan['volumes']['missing']}，补齐再解",
                {"volumes": plan["volumes"]},
            )
        if plan["degraded"]:
            raise _bad("archive_unsupported", plan["degraded"], {"format": plan["format"]})
        if plan["safety_error"]:
            raise _bad("safety_blocked", plan["safety_error"])
        if plan["dest_exists"]:
            raise ApiError(
                409,
                "extracted_exists",
                f"{plan['dest']} 已有内容。先清理或部署它，不往里叠解（会互相覆盖）",
            )
        if plan["password_rejected"]:
            raise _bad("password_required", "密码错误，清单都读不了（头部加密）")
        if plan["needs_password"]:
            password = password or self._vault_password(archive, plan["format"])
            if not password:
                raise _bad(
                    "password_required",
                    "这个包加密了，密码库里也没有能开的。填密码再试"
                    if not body.get("password")
                    else "密码错误或缺失，清单都读不了（头部加密）",
                )
        deploy_as = body.get("deploy_as") or None
        if deploy_as is not None and (not isinstance(deploy_as, str) or not deploy_as.strip()):
            raise _bad("invalid_game_name", "deploy_as 要么不给，要么是非空游戏名")
        job = self._new_job("extract", archive.name)

        def work():
            def progress(evt: dict):
                self._update_job(
                    job,
                    message=f"{evt.get('stage')}: {evt.get('archive', '')}"
                    f"（第 {evt.get('depth', 1)} 层）",
                )
                publish_event("extract", {"job_id": job["id"], **evt})

            def password_for(path):
                # 内层包密码不同时逐包问密码库，外层密码兜底
                if Path(path) == archive:
                    return password
                fmt = self.scheduler.inspect(path)["format"]
                return self._vault_password(Path(path), fmt) or password

            result = self.reg.extract(str(archive), password_for=password_for, on_progress=progress)
            out = {
                "archive": self.rel(archive),
                "dest": self.rel(result["dest"]),
                "files": [self.rel(f) or f for f in result["files"]],
                "layers": result["layers"],
                "reports": result["reports"],
                "operation_id": result["operation_id"],
                "deployed": None,
            }
            if deploy_as:
                self._update_job(job, message=f"部署到游戏区：{deploy_as}")
                out["deployed"] = self.deploy(
                    {"extracted": out["dest"], "game_name": deploy_as.strip()}
                )
            return out

        self._run_job(job, work)
        return job

    # -- 下载 ---------------------------------------------------------------
    def detect_links(self, text: str) -> dict:
        pan_urls, pwd = parse_share_text(text)
        direct = [u.rstrip(".，。、") for u in _URL.findall(text) if not _PAN_HOST.search(u)]
        return {
            "pan": [{"url": u, "pwd": pwd} for u in pan_urls],
            "direct": direct,
            "pan_engine_configured": bool(self._pan_cmd),
            "user_notice": USER_NOTICE,
        }

    def _pan_client(self):
        if self._pan is None:
            from gg_agent.m1_downloader.pan_engine import PanEngineClient

            self._pan = PanEngineClient(
                self._pan_cmd, on_event=lambda msg: publish_event("pan", msg)
            )
        return self._pan

    def download_job(self, body: dict) -> dict:
        text = body.get("text") or body.get("url") or ""
        if not isinstance(text, str) or not text.strip():
            raise _bad("invalid_link", "把直链或分享文案放在 text 里")
        expected = body.get("expected_sha256") or None
        if expected and not re.fullmatch(r"[0-9a-fA-F]{64}", str(expected)):
            raise _bad("invalid_sha256", "expected_sha256 必须是 64 位十六进制")
        found = self.detect_links(text)
        if found["pan"] and not found["direct"]:
            if not self._pan_cmd:
                raise ApiError(
                    501,
                    "pan_engine_not_configured",
                    "识别到网盘链接，但这台机器没配置 pan-engine（GG_AGENT_PAN_ENGINE）。"
                    "不假装入队：配置引擎后重试，或手动下到 downloads 区再解压。",
                    {"pan": found["pan"]},
                )
            return self._pan_job(text)
        if not found["direct"]:
            raise _bad("no_link_found", "文案里没找到可下载的直链或网盘链接")
        url = found["direct"][0]
        name = safe_filename(url)
        dest = self.ws.root / "downloads" / name
        n = 1
        while dest.exists():  # 不静默覆盖已下的包；.part 续传不受影响
            dest = self.ws.root / "downloads" / f"{Path(name).stem}-{n}{Path(name).suffix}"
            n += 1
        with db.connect(self.ws.db_path) as conn:
            task_id = TaskQueue(conn).add(url, str(dest), provider="direct")
        job = self._new_job("download", dest.name)

        def work():
            def transition(status, detail=""):
                with db.connect(self.ws.db_path) as conn:
                    TaskQueue(conn).transition(task_id, status, detail)

            transition("downloading")
            try:
                health = health_check(url)
                if not health["ok"]:
                    raise _bad("download_unreachable", f"链接探活失败：{health.get('error')}")
                last = [0.0]

                def progress(done, total):
                    now = time.time()
                    if now - last[0] < 0.2 and done != total:
                        return  # SSE 不用每 256KB 推一条
                    last[0] = now
                    self._update_job(
                        job,
                        progress=(done / total) if total else None,
                        message=f"已下 {done} 字节" + (f" / {total}" if total else "（总长未知）"),
                    )

                path = direct_download(url, dest, expected_sha256=expected, on_progress=progress)
            except Exception as e:
                with contextlib.suppress(Exception):
                    transition("failed", f"{type(e).__name__}: {e}"[:300])
                raise
            transition("done")
            return {
                "route": "direct",
                "task_id": task_id,
                "path": self.rel(path),
                "size": path.stat().st_size,
            }

        self._run_job(job, work)
        return {**job, "task_id": task_id}

    def _pan_job(self, text: str) -> dict:
        job = self._new_job("download", "网盘任务")

        def work():
            client = self._pan_client()
            shares = client.detect(text)
            if not shares:
                raise _bad("pan_no_share", "pan-engine 没识别到分享（链接可能过期）")
            task = client.download(shares[0], str(self.ws.root / "downloads"))
            # 任务只是交给了引擎，下载本身在引擎里跑、进度走 pan 事件。
            # 这里说 submitted，不说 done，免得 GUI 以为文件已经在了。
            return {
                "route": "pan-engine",
                "state": "submitted",
                "engine_task": task,
                "provider": shares[0].provider,
                "detail": "已提交引擎；完成状态看引擎任务列表，真账号链路待真机扫码验证",
            }

        self._run_job(job, work)
        return job

    def downloads(self) -> dict:
        with db.connect(self.ws.db_path) as conn:
            tasks = TaskQueue(conn).list()
        for t in tasks:
            t["dest"] = self.rel(t["dest"]) or t["dest"]
        return {
            "tasks": tasks,
            "pan_engine_configured": bool(self._pan_cmd),
            "user_notice": USER_NOTICE,
        }

    # -- OpenList 渠道（网盘中转：迅雷/UC/115/飞猫等 81 驱动，见 docs/channel-roadmap.md）
    def openlist_list(self, body: dict) -> dict:
        if self.openlist is None:
            raise _bad(
                "openlist_not_configured",
                "未配置 GG_AGENT_OPENLIST_URL/TOKEN，OpenList 渠道不可用",
            )
        path = body.get("path") or "/"
        if not isinstance(path, str) or "\x00" in path:
            raise _bad("invalid_path", "path 必须是非空字符串")
        entries = self.openlist.list(path)
        return {
            "path": path,
            "entries": [
                {k: f.get(k) for k in ("name", "is_dir", "size")} for f in entries
            ],
        }

    def openlist_download(self, body: dict) -> dict:
        if self.openlist is None:
            raise _bad(
                "openlist_not_configured",
                "未配置 GG_AGENT_OPENLIST_URL/TOKEN，OpenList 渠道不可用",
            )
        src = body.get("path") or ""
        if not isinstance(src, str) or not src.strip() or "\x00" in src:
            raise _bad("invalid_path", "path 必须是 OpenList 内的路径")
        job = self._new_job("openlist", Path(src).name)

        def work():
            def progress(done, total):
                self._update_job(
                    job,
                    progress=(done / total) if total else None,
                    message=f"已下 {done} 字节" + (f" / {total}" if total else "（总长未知）"),
                )

            path = self.openlist.download(
                src.strip(), self.ws.root / "downloads", on_progress=progress
            )
            return {
                "route": "openlist",
                "path": self.rel(path),
                "size": path.stat().st_size,
            }

        self._run_job(job, work)
        return job

    # -- 清理：计划 → 确认 → 执行 -------------------------------------------
    def _store_plan(self, store: dict, plan_id: str, plan) -> None:
        with self._lock:
            now = time.time()
            for key in [k for k, v in store.items() if now - v["created_at"] > PLAN_TTL_SECONDS]:
                store.pop(key, None)
            store[plan_id] = {"plan": plan, "created_at": now, "executed": False}

    def _get_plan(self, store: dict, plan_id, what: str) -> dict:
        if not isinstance(plan_id, str) or plan_id not in store:
            raise ApiError(404, "plan_not_found", f"{what}计划不存在或已过期，重新生成一份")
        entry = store[plan_id]
        if time.time() - entry["created_at"] > PLAN_TTL_SECONDS:
            store.pop(plan_id, None)
            raise ApiError(404, "plan_not_found", f"{what}计划已过期，重新生成一份")
        return entry

    def _require_confirmed(self, body: dict, entry: dict) -> None:
        if entry["executed"]:
            raise ApiError(409, "plan_already_executed", "这份计划已经执行过了，重新生成一份")
        if body.get("confirmed") is not True:
            raise _bad("confirmation_required", "确认步骤必须显式传 confirmed: true")

    def cleanup_plan(self, body: dict) -> dict:
        paths = body.get("paths")
        absolute = None
        if paths is not None:
            if not isinstance(paths, list) or not paths:
                raise _bad("invalid_paths", "paths 要么不给（全部中间文件），要么是非空列表")
            absolute = [
                str(self.zone_path(p, ("downloads", "extracted"), field="paths", kind="file"))
                for p in paths
            ]
        plan = self.reg.cleanup_plan(absolute)
        self._store_plan(self._cleanup_plans, plan["plan_id"], plan)
        return {
            "plan_id": plan["plan_id"],
            "items": [{**i, "path": self.rel(i["path"])} for i in plan["items"]],
            "total_bytes": sum(i["size"] for i in plan["items"]),
            "detail": "执行是移入隔离区（可复原），不是真删；游戏区和存档不在清理面内",
        }

    def cleanup_confirm(self, body: dict) -> dict:
        entry = self._get_plan(self._cleanup_plans, body.get("plan_id"), "清理")
        self._require_confirmed(body, entry)
        token = self.reg.issue_confirmation(entry["plan"]["plan_id"])
        return {"plan_id": entry["plan"]["plan_id"], "confirmation_token": token}

    def cleanup_execute(self, body: dict) -> dict:
        entry = self._get_plan(self._cleanup_plans, body.get("plan_id"), "清理")
        if entry["executed"]:
            raise ApiError(409, "plan_already_executed", "这份计划已经执行过了，确认不能重放")
        publish_event("cleanup", {"stage": "started", "plan_id": entry["plan"]["plan_id"]})
        with self._destructive:
            try:
                result = self.reg.cleanup_execute(
                    entry["plan"], str(body.get("confirmation_token") or "")
                )
            except ConfirmationRequired as e:
                raise ApiError(403, "confirmation_invalid", str(e)) from e
            entry["executed"] = True
        quarantined = [self.rel(p) or p for p in result["quarantined"]]
        publish_event("cleanup", {"stage": "done", "quarantined": len(quarantined)})
        return {"quarantined": quarantined, "restorable": True}

    # -- 卸载 ---------------------------------------------------------------
    def uninstall_plan(self, body: dict) -> dict:
        game = self.zone_path(body.get("game"), ("games",), field="game", kind="dir")
        if game.parent != (self.ws.root / "games").resolve():
            raise _bad("invalid_game", "卸载只认游戏区顶层的游戏目录，不卸载子目录")
        saves = [
            str(d)
            for d in game.rglob("*")
            if d.is_dir() and d.name.lower() in _SAVE_NAMES and not d.is_symlink()
        ]
        with db.connect(self.ws.db_path) as conn:
            row = conn.execute(
                "SELECT save_path FROM installed_games WHERE path=?", (str(game),)
            ).fetchone()
        if row and row["save_path"] and row["save_path"] not in saves:
            saves.append(row["save_path"])
        try:
            plan = build_uninstall_plan(game, save_dirs=saves)
        except ValueError as e:
            raise _bad("uninstall_refused", str(e)) from e
        self._store_plan(self._uninstall_plans, plan.plan_id, plan)
        inside = [s for s in plan.saves_kept if Path(s).is_relative_to(game)]
        return {
            "plan_id": plan.plan_id,
            "game": plan.game_name,
            "path": self.rel(plan.game_dir),
            "size_bytes": plan.size_bytes,
            "file_count": plan.file_count,
            "saves_kept": [self.rel(s) or s for s in plan.saves_kept],
            "blocked_by_saves": [self.rel(s) or s for s in inside],
            "detail": (
                "存档在游戏目录内：执行会被拒绝，先把存档挪出来或备份再重新计划"
                if inside
                else "整目录移入隔离区（可复原），零真删；外部存档不在删除面内"
            ),
        }

    def uninstall_confirm(self, body: dict) -> dict:
        entry = self._get_plan(self._uninstall_plans, body.get("plan_id"), "卸载")
        self._require_confirmed(body, entry)
        return {
            "plan_id": entry["plan"].plan_id,
            "confirmation_token": self.uninstall_gate.issue_confirmation(entry["plan"]),
        }

    def uninstall_execute(self, body: dict) -> dict:
        entry = self._get_plan(self._uninstall_plans, body.get("plan_id"), "卸载")
        if entry["executed"]:
            raise ApiError(409, "plan_already_executed", "这份计划已经执行过了，确认不能重放")
        plan = entry["plan"]
        publish_event("uninstall", {"stage": "started", "game": plan.game_name})
        with self._destructive:
            try:
                result = self.uninstall_gate.execute(
                    plan, str(body.get("confirmation_token") or ""), self.ws.root / ".quarantine"
                )
            except ValueError as e:
                if "token" in str(e):
                    raise ApiError(403, "confirmation_invalid", str(e)) from e
                raise ApiError(422, "uninstall_refused", str(e)) from e
            entry["executed"] = True
            with db.connect(self.ws.db_path) as conn:
                conn.execute("DELETE FROM installed_games WHERE path=?", (str(plan.game_dir),))
                conn.commit()
        result["quarantined_to"] = self.rel(result["quarantined_to"]) or result["quarantined_to"]
        publish_event("uninstall", {"stage": "done", "game": plan.game_name})
        return result

    # -- 翻译：路线A 文案解析 + 引擎检测 ------------------------------------
    def parse_share(self, body: dict) -> dict:
        text = body.get("text") or ""
        if not isinstance(text, str):
            raise _bad("invalid_text", "text 必须是字符串")
        urls, pwd = parse_share_text(text)
        items = body.get("items")
        resources = []
        if items is not None:
            if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
                raise _bad("invalid_items", "items 是候选资源 dict 的列表")
            # 排序复用路线A 的 search_localization：fetch 在这里只是把
            # 用户贴进来的候选喂回去。在线搜索源不存在，不假装有。
            resources = [
                asdict(r)
                for r in search_localization(
                    str(body.get("title") or ""),
                    lambda _title: items,
                    game_version=str(body.get("game_version") or ""),
                )
            ]
        return {
            "urls": urls,
            "pwd": pwd,
            "resources": resources,
            "detail": "解析的是你贴的文案；在线搜现成汉化还没有资源站源，没接",
        }

    def engine(self, body: dict) -> dict:
        game = self.zone_path(body.get("game"), ("games", "extracted"), field="game", kind="dir")
        engine = detect_engine(game)
        return {
            "game": self.rel(game),
            "engine": engine,
            "luna_config_preview": build_luna_config(engine),
            "launch_available": False,
            "detail": "LunaTranslator 真配置与一键启动待 Windows 真机；这里只给检测结果和配置预览",
        }


def _search_not_configured():
    raise ApiError(
        501,
        "localization_search_not_configured",
        "在线搜现成汉化还没有资源站 fetch 源。把资源站文案贴到文案解析里，"
        "链接/提取码/质量排序那半边是真的。",
    )


def _pan_cmd_from_env() -> list[str] | None:
    raw = os.environ.get("GG_AGENT_PAN_ENGINE", "").strip()
    return shlex.split(raw) if raw else None


def _openlist_client_from_env():
    url = os.environ.get("GG_AGENT_OPENLIST_URL", "").strip()
    token = os.environ.get("GG_AGENT_OPENLIST_TOKEN", "").strip()
    if not url or not token:
        return None
    from gg_agent.m1_downloader.openlist_client import OpenListClient

    return OpenListClient(url, token)


def make_server(
    port: int = 0,
    token: str | None = None,
    workspace: Workspace | str | Path | None = None,
    pan_cmd: list[str] | None = None,
    openlist_client=None,
) -> tuple[ThreadingHTTPServer, str]:
    """建服务，返回 (server, token)。port=0 随机端口，避免冲突。

    workspace 不给就只服务 /health /version /events，业务端点 503 说明
    没配置——骨架期测试和纯探活场景不需要先建四区。
    """
    token = token or os.environ.get("GG_AGENT_TOKEN") or secrets.token_hex(16)
    app = None
    if workspace is not None:
        ws = (
            workspace
            if isinstance(workspace, Workspace)
            else Workspace(Path(workspace).expanduser().resolve())
        )
        app = SidecarApp(
            ws,
            pan_cmd=pan_cmd if pan_cmd is not None else _pan_cmd_from_env(),
            openlist_client=openlist_client
            if openlist_client is not None
            else _openlist_client_from_env(),
        )

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # 不往 stderr 打请求行，避免日志带敏感路径
            pass

        def _cors(self) -> None:
            origin = self.headers.get("Origin") or ""
            if origin in _ALLOWED_ORIGINS:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")

        def _send(self, code: int, obj) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self._cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _error(self, e: ApiError) -> None:
            self._send(
                e.status, {"error": {"code": e.code, "message": e.message, "details": e.details}}
            )

        def _sse_stream(self) -> None:
            """SSE 进度流：token 校验后持续推送事件直到客户端断开。"""
            q: queue.Queue = queue.Queue(maxsize=256)
            _SUBSCRIBERS.add(q)
            try:
                self.send_response(200)
                self._cors()
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
                while True:
                    try:
                        evt = q.get(timeout=15)
                        body = json.dumps(evt, ensure_ascii=False)
                        self.wfile.write(f"data: {body}\n\n".encode())
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")  # 心跳防断链
                        self.wfile.flush()
            except (ConnectionError, BrokenPipeError, OSError):
                pass
            finally:
                _SUBSCRIBERS.discard(q)

        def _body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY_BYTES:
                raise ApiError(413, "body_too_large", "请求体太大")
            if not length:
                return {}
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as e:
                raise ApiError(400, "invalid_json", f"请求体不是合法 JSON：{e}") from e
            if not isinstance(data, dict):
                raise ApiError(400, "invalid_json", "请求体必须是 JSON 对象")
            return data

        def do_OPTIONS(self):  # noqa: N802
            # 预检请求带不了 X-GG-Token，这是浏览器规矩；真正的门在实际请求上
            self.send_response(204)
            self._cors()
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "X-GG-Token, Content-Type")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _dispatch(self, method: str) -> None:
            if not secrets.compare_digest(self.headers.get("X-GG-Token") or "", token):
                return self._error(ApiError(401, "unauthorized", "token 缺失或不对"))
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            query = urllib.parse.parse_qs(parsed.query)
            try:
                if method == "GET" and path == "/health":
                    return self._send(200, {"ok": True, "version": __version__})
                if method == "GET" and path == "/version":
                    return self._send(200, {"version": __version__})
                if method == "GET" and path == "/events":
                    return self._sse_stream()
                if app is None:
                    raise ApiError(
                        503,
                        "workspace_not_configured",
                        "侧车没配置工作区（GG_AGENT_WORKSPACE），业务端点不可用",
                    )
                body = self._body() if method == "POST" else {}
                job_match = re.fullmatch(r"/api/jobs/([0-9a-f]+)", path)
                routes = {
                    ("GET", "/api/status"): lambda: (200, app.status()),
                    ("GET", "/api/files"): lambda: (
                        200,
                        {"files": app.files((query.get("zone") or ["downloads"])[0])},
                    ),
                    ("GET", "/api/library/games"): lambda: (200, {"games": app.games()}),
                    ("POST", "/api/library/scan"): lambda: (200, {"games": app.scan()}),
                    ("GET", "/api/library/storage"): lambda: (200, app.storage()),
                    ("GET", "/api/library/junk"): lambda: (200, {"junk": app.junk()}),
                    ("POST", "/api/library/deploy"): lambda: (200, app.deploy(body)),
                    ("POST", "/api/extract/plan"): lambda: (200, app.extract_plan(body)),
                    ("POST", "/api/extract/jobs"): lambda: (202, {"job": app.extract_job(body)}),
                    ("GET", "/api/jobs"): lambda: (200, {"jobs": app.jobs()}),
                    ("POST", "/api/downloads/detect"): lambda: (
                        200,
                        app.detect_links(str(body.get("text") or "")),
                    ),
                    ("POST", "/api/downloads"): lambda: (202, {"job": app.download_job(body)}),
                    ("GET", "/api/downloads"): lambda: (200, app.downloads()),
                    ("POST", "/api/cleanup/plan"): lambda: (200, app.cleanup_plan(body)),
                    ("POST", "/api/cleanup/confirm"): lambda: (200, app.cleanup_confirm(body)),
                    ("POST", "/api/cleanup/execute"): lambda: (200, app.cleanup_execute(body)),
                    ("POST", "/api/uninstall/plan"): lambda: (200, app.uninstall_plan(body)),
                    ("POST", "/api/uninstall/confirm"): lambda: (200, app.uninstall_confirm(body)),
                    ("POST", "/api/uninstall/execute"): lambda: (200, app.uninstall_execute(body)),
                    ("POST", "/api/translate/parse-share"): lambda: (200, app.parse_share(body)),
                    ("POST", "/api/translate/engine"): lambda: (200, app.engine(body)),
                    ("POST", "/api/translate/search"): _search_not_configured,
                    ("GET", "/api/openlist/list"): lambda: (200, app.openlist_list(body)),
                    ("POST", "/api/openlist/download"): lambda: (
                        202,
                        {"job": app.openlist_download(body)},
                    ),
                }
                if method == "GET" and job_match:
                    return self._send(200, {"job": app.job(job_match.group(1))})
                handler = routes.get((method, path))
                if handler is None:
                    if any(p == path for _, p in routes):
                        raise ApiError(405, "method_not_allowed", f"{path} 不支持 {method}")
                    raise ApiError(404, "not_found", f"没有这个端点：{method} {path}")
                code, payload = handler()
                return self._send(code, payload)
            except ApiError as e:
                return self._error(e)
            except (ConnectionError, BrokenPipeError):
                raise
            except Exception as e:  # 未预期错误也要是统一 JSON，不能把连接晾着
                return self._error(ApiError(500, "internal", f"{type(e).__name__}: {e}"))

        def do_GET(self):  # noqa: N802
            self._dispatch("GET")

        def do_POST(self):  # noqa: N802
            self._dispatch("POST")

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True  # SSE 长连接不能拖住进程退出
    server.app = app  # 测试/启动方查状态用
    return server, token


def main() -> int:
    workspace = os.environ.get("GG_AGENT_WORKSPACE")
    if not workspace:
        try:
            workspace = str(Path.home() / "GG-Agent")
        except RuntimeError:  # HOME/USERPROFILE 缺失（服务/受控环境真机复现过）
            workspace = str(Path.cwd() / "GG-Agent")
    server, token = make_server(port=int(os.environ.get("GG_AGENT_PORT", "0")), workspace=workspace)
    print(f"GG_AGENT_PORT={server.server_address[1]}", flush=True)
    print(f"GG_AGENT_WORKSPACE={workspace}", flush=True)
    if os.environ.get("GG_AGENT_EMIT_TOKEN") == "1":
        # 只给 Tauri 父进程的 stdout 管道读（它 spawn 我们、独占这根管道）。
        # 手动开发时别开这个开关，用 GG_AGENT_TOKEN 自己定一个。
        print(f"GG_AGENT_TOKEN={token}", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
