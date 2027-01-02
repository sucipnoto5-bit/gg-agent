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
- 隔离区恢复/清理（issue #59）走同一套三步形状：计划是服务端快照，
  确认 token 一次性、绑定计划哈希、10 分钟过期，执行只认 plan_id+token，
  GUI 传的路径到执行步一概不认。purge 是文件真删的唯一入口：默认只清超过
  30 天保留期的条目；带 `paths` 点名可删任意条目，带 `all: true` 清空
  整个隔离区（保留期不能通过请求改小）。确认时还要显式
  acknowledge_permanent，执行前后写 op_log；真删本体只在
  core.safety.purge_quarantine_entries，路径严格限定在已知隔离区根内。
- 密码（解压/提取码）只在内存里过手，不进 op_log、不进错误消息、不进 SSE。
  密码库列表根本不解密；看明文是单独的 POST 端点，响应 no-store，
  审计日志只记条目 id。坏记录（DPAPI 失效、钥匙串条目没了）逐条跳过
  并计数，不让一条拖死整库。

长任务（解压/下载）进任务表跑后台线程，进度经 SSE 推。任务落 SQLite
（issue #57）：历史、筛选分页、取消、重试都以 jobs 表为准，重启后还在，
上个进程没跑完的标 interrupted 可重试。取消是协作式的：下载逐块查、
解压逐成员/子进程 kill/层边界查，暂存与残产物进隔离区、.part 保留、
已部署不回滚；停不下的窗口（py7zr 单包内、部署拷贝中途）如实标注，
不假装即时。同步端点只做
计划和确认门这种快操作。清理/卸载的移动同盘通常瞬间完成，所以同步执行
但照样发 SSE 事件；跨盘大游戏会占住那一个请求线程，ThreadingHTTPServer
下其它请求不受影响，这条在文档里写明了。

网盘路线如实标注：pan-engine 命令没配置时直接 501 说明，不假装入队；
配置了就走既有 PanEngineClient（mock 引擎验过协议，真账号待真机扫码）。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import queue
import re
import secrets
import shlex
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from gg_agent import __version__
from gg_agent.agent.acp import AcpError, AgentSessionManager
from gg_agent.agent.kernel_setup import KernelSetup
from gg_agent.agent.tools import ConfirmationRequired, ToolRegistry, Workspace
from gg_agent.core import agent_plans, db, playtime, safety
from gg_agent.core.cancel import JobCancelled, check_cancel
from gg_agent.core.crypto import CryptoUnavailable, default_crypto
from gg_agent.core.safety import SafetyError, recycle, remove_empty_tree
from gg_agent.m1_downloader.aria2_client import aria2_available, download_torrent, download_url
from gg_agent.m1_downloader.driver import USER_NOTICE, TaskQueue
from gg_agent.m1_downloader.fallback import (
    DirectoryWatcher,
    health_check,
    safe_filename,
)
from gg_agent.m1_downloader.pan_providers import QR_PROVIDERS
from gg_agent.m2_extractor import diagnose as extract_diag
from gg_agent.m2_extractor.community_pwd import (
    COOLDOWN_SECONDS,
    CommunityError,
    CommunityRateLimited,
    community_endpoint,
    in_cooldown,
)
from gg_agent.m2_extractor.community_pwd import lookup as community_lookup
from gg_agent.m2_extractor.community_pwd import report as community_report
from gg_agent.m2_extractor.community_pwd import upload as community_upload
from gg_agent.m2_extractor.nested import check_volumes
from gg_agent.m2_extractor.password_harvest import harvest_passwords
from gg_agent.m2_extractor.passwords import (
    PasswordVault,
    default_builtin_path,
    dictionary_candidates,
    load_builtin,
    md5_fingerprint,
    ranked,
    shared_db_candidates,
    try_passwords,
)
from gg_agent.m2_extractor.scheduler import PasswordRequired, Scheduler
from gg_agent.m2_extractor.volume_hash import verify_checklist
from gg_agent.m2_extractor.volumes import apply_volume_repair, archive_stem, plan_volume_repair
from gg_agent.m3_translator import pipeline as renpy_pipeline
from gg_agent.m3_translator.auto_enable import match_to_route
from gg_agent.m3_translator.builtin import (
    BACKEND_KINDS,
    BackendConfig,
    ClipboardWatcher,
    OcrSource,
    TranslateError,
    TranslatorService,
    backend_scope,
    chain_scope,
    default_configs,
    recommended_models_with_status,
)
from gg_agent.m3_translator.find_cn import (
    PatchResource,
    check_patch_compatibility,
    parse_share_text,
    search_localization,
)
from gg_agent.m3_translator.luna_ws import LunaWsConsumer, detect_config_form
from gg_agent.m3_translator.luna_ws import probe as luna_probe
from gg_agent.m3_translator.patch_types import EditionKind, PatchAnnotation, annotate_from_text
from gg_agent.m3_translator.quality import (
    BatchChainTranslator,
    ChainConfigError,
    ChainEndpoint,
    GlossaryError,
    glossary_path,
    load_chain_config,
    load_glossary,
    save_chain_config,
    save_glossary,
)
from gg_agent.m3_translator.realtime import build_luna_config, detect_engine
from gg_agent.m3_translator.vndb import DEFAULT_BASE_URL, KanaClient
from gg_agent.m3_translator.xunity import plan_xunity_install
from gg_agent.m4_gamedata import save_inspect, value_engine
from gg_agent.m5_library import meta as library_meta
from gg_agent.m5_library import save_backup
from gg_agent.m5_library.library import junk_candidates, scan_library, storage_report
from gg_agent.m5_library.locale_launch import (
    build_launch_plan,
    classify_failure,
    detect_locale_tools,
    execute_plan,
    get_launch_profile,
    record_launch_outcome,
    save_launch_profile,
)
from gg_agent.m5_library.pe_inspect import PeError, inspect_pe
from gg_agent.m5_library.prelaunch import prelaunch_check
from gg_agent.m5_library.save_backup import SaveBackupError, SaveLocation
from gg_agent.m5_library.uninstall import UninstallGate, build_uninstall_plan
from gg_agent.parent_watch import ParentPidWatcher, config_from_env, watch_stdin_eof
from gg_agent.wallpaper_store import (
    SITE_CSP,
    RangeError,
    WallpaperError,
    WallpaperStore,
    inject_site_host,
    parse_range,
)
from gg_agent.workspaces import (
    RecentWorkspaces,
    WorkspacePathError,
    default_config_path,
    path_warnings,
    resolve_startup_workspace,
    validate_workspace_path,
)

ZONES = ("downloads", "extracted", "games", "backups")
PLAN_TTL_SECONDS = 1800
QUARANTINE_TOKEN_TTL_SECONDS = 600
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
_PAN_HOST = re.compile(
    r"(pan\.quark\.cn|pan\.baidu\.com|123pan|123865|mega\.nz|alipan\.com|aliyundrive\.com"
    r"|drive\.uc\.cn|cloud\.189\.cn|yun\.139\.com|115\.com|drive\.google\.com"
    r"|onedrive\.live\.com|1drv\.ms|dropbox\.com|mypikpak\.com|pikpak\.com|pan\.xunlei\.com)"
)
_MAGNET = re.compile(r"magnet:\?[^\s\"'<>]+")
# .torrent 来源（#185）：远程 URL 或本机已存在的文件路径，路由进 aria2 BT 通道，
# 不再混进 direct（否则 aria2 会把 .torrent 本身当文件下下来）。
_TORRENT_URL = re.compile(r"^https?://\S+\.torrent(\?\S*)?$", re.I)
_LOCAL_TORRENT = re.compile(r"^[^\s\"'<>]+\.torrent$", re.I)


def _local_torrent_file(text: str) -> Path | None:
    """text 指向本机已存在的 .torrent 文件时返回该路径，否则 None。

    magnet 链接的 xs=/ws= 参数可能以 .torrent 结尾，URI 一律不当本地
    路径；超长字符串 stat 会抛 ENAMETOOLONG（is_file 不吞这个错），
    也按不存在处理。
    """
    candidate = text.strip()
    if not _LOCAL_TORRENT.match(candidate):
        return None
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", candidate) and not re.match(
        r"^[a-zA-Z]:[\\/]", candidate
    ):
        return None  # 带协议头（magnet:/https:/...）；Windows 盘符 C:\ 除外
    path = Path(candidate).expanduser()
    try:
        is_file = path.is_file()
    except OSError:
        return None
    return path if is_file else None


# 与 m5_library.prelaunch._SAVE_DIR_NAMES 同口径：吉里吉里 savedata 等不能漏，
# 否则卸载保护认不出存档、整目录进隔离区。
_SAVE_NAMES = ("save", "saves", "savedata", "savefile", "savefiles", "sav", "存档", "save_data")
JOB_STATUSES = ("queued", "running", "done", "failed", "cancelled", "submitted")
JOB_KINDS = ("extract", "download")
# 本进程真在跑的任务 id：启动对账时豁免，免得同进程第二个 SidecarApp
# 把第一个正在跑的任务误标中断。跨进程靠状态本身（上个进程已死）。
_ACTIVE_JOB_IDS: set[str] = set()
# 整包机翻流水线（#240）同理：本进程真在跑的 run_id，对账时豁免。
_ACTIVE_PIPELINE_IDS: set[str] = set()

# SSE 订阅者：每个连接一个队列；publish_event 广播进度事件
_SUBSCRIBERS: set[queue.Queue] = set()


def publish_event(kind: str, data: dict) -> None:
    """广播进度事件（下载/解压/翻译）给所有 SSE 订阅者；无订阅者时静默丢弃。"""
    for q in list(_SUBSCRIBERS):
        with contextlib.suppress(queue.Full):  # 慢订阅者丢事件，绝不堵住发布方
            q.put_nowait({"kind": kind, "data": data, "ts": time.time()})


def _shared_db_endpoints() -> list[str]:
    """共享密码库端点列表：assets/pwd_dict/endpoints.json，形如 ["https://…?md5={md5}"]。

    文件不存在或坏了都返回空列表（不发网络请求）。指纹查询只发 MD5，
    不发文件名与内容；端点自担可用性，失败在查询处静默跳过。
    """
    cfg = default_builtin_path().parent / "endpoints.json"
    try:
        if not cfg.exists() or cfg.stat().st_size > 64 * 1024:
            return []  # 配置是手写小文件，超大当坏配置，不整读进内存
    except OSError:
        return []
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return []
    # 形状必须核：字符串/数字顶层、endpoints 写成字符串之类一律当坏
    # 配置回空列表，不能让它在解压时抛 AttributeError 或逐字当端点。
    if isinstance(data, dict):
        data = data.get("endpoints", [])
    if not isinstance(data, list):
        return []
    return [u.strip() for u in data if isinstance(u, str) and u.strip()][:64]


# 社区密码库解压成功后留的短期凭据的有效期：给结果卡片上的两个按钮用
PWD_OFFER_TTL_SECONDS = 30 * 60
# 密码的「公开」来源：分享文案、包注释、包内说明、包旁说明里写的口令。这些本来
# 就是资源站公开发布的，开了社区密码库就自动分享；用户手输的另算（typed）。
_PUBLIC_PASSWORD_SOURCES = ("share-text", "zip-comment", "rar-comment", "sidecar:", "inner:")
PWD_OFFER_EXPIRED_MESSAGE = (
    "这个任务没有可用的密码记录：解压时没用密码、已过期（30 分钟）或侧车重启过。"
    "还要分享的话重新解压一次"
)


# 网络层失败词（community_pwd._FAILURE_WORDS）和服务端响应异常的人话版。
# 不出现在这里的状态词兜底成「连不上」，不把内部词原样甩给用户。
_COMMUNITY_FAILURE_WORDS = {
    "timeout": "连接超时",
    "connection_refused": "连接被拒绝",
    "connection_reset": "连接被重置",
    "invalid_request": "请求没通过校验",
    "unreachable": "连不上",
    "bad_response": "服务端回了看不懂的内容",
    "response_too_large": "服务端的回复过大",
}


def _community_failure_text(e: CommunityError) -> str:
    """社区库没收下的原因，写成人话。只有状态词，不带任何请求内容（红线7）。"""
    if e.detail == "cooldown":
        return f"刚才连不上，{COOLDOWN_SECONDS // 60} 分钟内不再重试"
    if e.detail.startswith("http_"):
        return f"服务端回了 {e.detail[5:]}"
    return _COMMUNITY_FAILURE_WORDS.get(e.detail, "连不上")


def _password_kind(source: str | None) -> str | None:
    """这次用的密码算哪一类：typed（用户手输）/ public（公开文案里来的）/ None。"""
    if source == "user":
        return "typed"
    if source and source.startswith(_PUBLIC_PASSWORD_SOURCES):
        return "public"
    return None


class _CommunityTrace:
    """这次解压里社区密码库的参与记录：查没查成、每个包试了哪些条目、哪条命中。

    只活在内存里，解压结束后拿它去回报命中/未命中。值里带密码明文，
    所以不进任务记录、不进日志（红线7）；lookup / retry_after 两个不带，
    会原样进 password_required 的 details。

    lookup 的取值：not_configured（没配端点）/ miss（查了，没有能用的）/
    rate_limited / unreachable（连不上、超时，或还在冷静期）。
    """

    __slots__ = ("tried", "hit", "reported", "lookup", "retry_after")

    def __init__(self) -> None:
        self.tried: dict[str, list[tuple[int, str]]] = {}
        self.hit: dict[str, int] = {}
        self.reported = False
        self.lookup = "not_configured"
        self.retry_after: int | None = None

    def lookup_failed(self) -> bool:
        """开关开着、也查了，但没拿到结果。这时不能对用户说「都翻过了」。"""
        return self.lookup in ("rate_limited", "unreachable")

    def lookup_details(self) -> dict | None:
        if self.lookup == "not_configured":
            return None
        details = {"lookup": self.lookup}
        if self.retry_after is not None:
            details["retry_after"] = self.retry_after
        return details

    def lookup_note(self) -> str:
        """没查成时补在 password_required 文案里的一句：说清为什么没查成、什么时候再试。"""
        if self.lookup == "rate_limited":
            wait = f"约 {self.retry_after} 秒后" if self.retry_after else "过一会儿"
            return f"社区密码库这次被限速了，没查成；{wait}再点「重试」会再查一次。"
        if self.lookup == "unreachable":
            return (
                f"社区密码库这次没连上，没查成；{COOLDOWN_SECONDS // 60} 分钟后再点「重试」"
                "会再查一次。"
            )
        return ""


class _PwdLibraryFlags:
    """界面随解压请求带来的两个开关（不落库）。"""

    __slots__ = ("enabled", "share_typed")

    def __init__(self, enabled: bool, share_typed: bool) -> None:
        self.enabled = enabled
        self.share_typed = share_typed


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


def _open_folder_command(path: Path, platform: str | None = None) -> list[str]:
    """各平台打开文件夹的命令。Windows 用 explorer（退出码不可靠，
    只启动不等待）；macOS open；Linux xdg-open。"""
    plat = platform or sys.platform
    if plat == "win32":
        return ["explorer", str(path)]
    if plat == "darwin":
        return ["open", str(path)]
    return ["xdg-open", str(path)]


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
        crypto=None,
        builtin_path: str | Path | None = None,
        watch_stable_seconds: float = 10.0,
        watch_interval: float = 2.0,
        quarantine_token_ttl_seconds: float = QUARANTINE_TOKEN_TTL_SECONDS,
        workspace_config: str | Path | None = None,
        workspace_source: str = "explicit",
        locale_configured: dict | None = None,
        locale_search_dirs: list | None = None,
        vndb_client=None,
        agent_env: dict | None = None,
        pipeline_translator=None,
    ):
        workspace.root = workspace.root.resolve()  # DB 路径与四区校验要同一个基准
        workspace.db_path = workspace.root / "gg_agent.db"
        self.ws = workspace
        self._wallpapers: WallpaperStore | None = None
        self.scheduler = Scheduler()
        self.reg = ToolRegistry(workspace, scheduler=self.scheduler)
        self.uninstall_gate = UninstallGate()
        self._pan_cmd = pan_cmd
        self._pan_lock = threading.Lock()
        # 凭证后端可注入只是为了测试（FakeCrypto/假 secret-tool）；生产
        # 默认 DPAPI/Secret Service，不可用时密码库端点 503，绝不降级明文。
        self._crypto = crypto
        self._crypto_error = None
        if self._crypto is None:
            try:
                self._crypto = default_crypto()
            except CryptoUnavailable as e:
                self._crypto_error = str(e)
        # 内置字典启动时读一次。文件不在是常态（内容等 Sato 拍板）；文件
        # 坏了也不该让侧车起不来或解压陪葬，错误留给 status/GUI 明说。
        self._builtin_path = Path(builtin_path) if builtin_path else default_builtin_path()
        self._builtin_error = None
        try:
            self._builtin = load_builtin(self._builtin_path)
        except (ValueError, OSError) as e:
            self._builtin = {}
            self._builtin_error = str(e)
        # 社区密码库解压成功后的短期凭据：任务 id → {密码, 来源, 过期时间}。
        # 只在内存里、30 分钟有效，给「分享密码 / 存进本机密码库」两个按钮用，
        # 密码明文不经过界面，也不进任务记录（红线7）。侧车一重启就没了。
        self._pwd_offers: dict[str, dict] = {}
        # 压缩包 → 文件 MD5 的缓存（社区密码库的键由它算出来）：键是路径/大小/修改
        # 时间，重试同一个包不用再把几个 GB 读一遍。条数封顶，超出丢最旧的。
        self._hash_cache: dict[tuple, str] = {}
        self._pan = None
        self._pan_service = None
        # 多工作区（issue #60）：最近列表落本机配置；workspace_config
        # 不给就纯内存（测试/嵌入），生产入口 main() 传默认配置路径。
        # 启动即 touch 当前工作区：Tauri 壳下次启动读 last 恢复它。
        self._workspace_store = RecentWorkspaces(workspace_config)
        self._workspace_source = workspace_source
        # 转区工具探测注入点（测试用假工具）；生产走环境变量+常见目录
        self._locale_configured = locale_configured
        self._locale_search_dirs = locale_search_dirs
        self._workspace_store.touch(workspace.root)
        self._switch_lock = threading.Lock()
        self._switching = False
        self._job_ctl: dict[str, dict] = {}
        self._cleanup_plans: dict[str, dict] = {}
        self._action_plans: dict[str, dict] = {}
        self._uninstall_plans: dict[str, dict] = {}
        self._quarantine_restore_plans: dict[str, dict] = {}
        self._quarantine_purge_plans: dict[str, dict] = {}
        self._model_pull_plans: dict[str, dict] = {}
        # token -> {kind, plan_id, plan_hash, expires_at}，一次性且过期
        self._quarantine_tokens: dict[str, dict] = {}
        self._save_restore_plans: dict[str, dict] = {}
        self._quarantine_token_ttl = quarantine_token_ttl_seconds
        self._lock = threading.RLock()
        self._destructive = threading.Lock()
        # 监控目录（issue #37）：downloads 区手动落稳的新包发 SSE 提示，
        # 不自动解压——用户在 GUI 点头才动。构造时建基线，启动前已有的
        # 旧包不重报。线程由 make_server 起停；直构 SidecarApp 的测试
        # 不起线程，可手动 poll_watch()。
        self._watch_stable_seconds = watch_stable_seconds
        self._watcher = DirectoryWatcher(
            workspace.root / "downloads", stable_seconds=watch_stable_seconds
        )
        self._watch_interval = watch_interval
        # VNDB 客户端可注入（测试 mock）；生产默认真 Kana + 工作区磁盘缓存。
        # GG_AGENT_VNDB_BASE_URL 可指 beta 沙箱/mock，默认官方端点。
        self._vndb = vndb_client or KanaClient(
            os.environ.get("GG_AGENT_VNDB_BASE_URL", "").strip() or DEFAULT_BASE_URL,
            cache_dir=workspace.root / ".cache" / "vndb",
        )
        self._luna_ws: LunaWsConsumer | None = None
        # 内置翻译层（#36）：上下文跨请求保留；剪贴板监听懒启动。
        self._translate_context: list = []
        self._translate_context_lock = threading.Lock()
        self._clipboard: ClipboardWatcher | None = None
        self._ocr = OcrSource()
        # Ren'Py 整包机翻流水线（#240 T1）：批量译文函数生产默认从内置翻译层
        # 构造；测试注入假后端（pipeline_translator），绝不真调网络。
        self._pipeline_translator = pipeline_translator
        self._pipeline = None
        self._pipeline_thread: threading.Thread | None = None
        self._pipeline_lock = threading.Lock()
        # ACP Agent 内核（issue #56）：会话管理器常驻，内核子进程按会话起。
        # agent_env 注入点给测试（指向 mock ACP agent）；生产读进程环境。
        self._agent = AgentSessionManager(workspace.root, publish=publish_event, env=agent_env)
        # 内核一键安装/登录引导（Agent 页未安装内核的弹窗）
        self._kernel_setup = KernelSetup(self._agent, publish=publish_event)
        self._watch_stop = threading.Event()
        self._watch_thread: threading.Thread | None = None
        try:
            self._reconcile_interrupted()
        except sqlite3.OperationalError as e:
            # 对账失败（如老库缺表）不拦启动：服务照常起，任务对账下次再补。
            print(f"gg-agent: 启动对账跳过（{e}）", file=sys.stderr, flush=True)

    # -- 监控目录 ----------------------------------------------------------
    def poll_watch(self, now: float | None = None) -> list[dict]:
        """轮询一次 downloads 区，新落稳的包广播 SSE 并返回事件列表。"""
        events = []
        for p in self._watcher.poll(now=now):
            rel = self.rel(p)
            if rel is None:
                continue
            size = 0
            with contextlib.suppress(OSError):
                size = p.stat().st_size
            event = {"path": rel, "name": p.name, "size": size}
            events.append(event)
            publish_event("watch", event)
        return events

    def start_watcher(self) -> None:
        if self._watch_thread is not None:
            return
        self._watch_stop.clear()  # 切换工作区要停旧 watcher 再起新的

        def loop() -> None:
            while not self._watch_stop.wait(self._watch_interval):
                with contextlib.suppress(Exception):
                    self.poll_watch()

        self._watch_thread = threading.Thread(target=loop, daemon=True, name="gg-watch")
        self._watch_thread.start()

    def stop_watcher(self) -> None:
        self._watch_stop.set()
        if self._watch_thread is not None:
            self._watch_thread.join(timeout=5)
            self._watch_thread = None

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

    # -- 任务表（issue #57：落 SQLite，重启后历史还在） ----------------------
    # 内存里只留运行控制（取消事件/清理钩子）；任务本体、状态、结果、
    # 重试参数都在 jobs 表。params 只存非敏感参数：密码/提取码绝不落库，
    # password_required 重试时由请求重新带密码，网盘文案重试要重新贴。
    def _persist_new_job(self, job: dict, params: dict | None) -> None:
        with db.connect(self.ws.db_path) as conn:
            conn.execute(
                "INSERT INTO jobs(id,kind,label,status,progress,message,result_json,"
                "error_json,params_json,retry_of,cancel_requested,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    job["id"],
                    job["kind"],
                    job["label"],
                    job["status"],
                    job["progress"],
                    job["message"],
                    None,
                    None,
                    json.dumps(params, ensure_ascii=False) if params else None,
                    job["retry_of"],
                    0,
                    job["created_at"],
                    job["updated_at"],
                ),
            )
            conn.commit()

    def _persist_job(self, job: dict) -> None:
        with db.connect(self.ws.db_path) as conn:
            conn.execute(
                "UPDATE jobs SET status=?,progress=?,message=?,result_json=?,error_json=?,"
                "cancel_requested=?,updated_at=? WHERE id=?",
                (
                    job["status"],
                    job["progress"],
                    job["message"],
                    json.dumps(job["result"], ensure_ascii=False, default=str)
                    if job["result"] is not None
                    else None,
                    json.dumps(job["error"], ensure_ascii=False, default=str)
                    if job["error"] is not None
                    else None,
                    1 if job["cancel_requested"] else 0,
                    job["updated_at"],
                    job["id"],
                ),
            )
            conn.commit()

    @staticmethod
    def _row_to_job(row) -> dict:
        def parse(raw):
            if not raw:
                return None
            with contextlib.suppress(ValueError):
                return json.loads(raw)
            return None

        params = parse(row["params_json"])
        route = params.get("route") if isinstance(params, dict) else None
        return {
            "id": row["id"],
            "kind": row["kind"],
            "label": row["label"],
            "status": row["status"],
            "progress": row["progress"],
            "message": row["message"],
            "result": parse(row["result_json"]),
            "error": parse(row["error_json"]),
            "retry_of": row["retry_of"],
            "cancel_requested": bool(row["cancel_requested"]),
            "route": route,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def _reconcile_interrupted(self) -> None:
        """启动对账：上个进程留下的 queued/running 是中断，不是还在跑。

        标 failed/interrupted 才能重试；本进程真在跑的（同进程第二个
        SidecarApp 构造时）靠 _ACTIVE_JOB_IDS 豁免，不误杀。
        """
        with db.connect(self.ws.db_path) as conn:
            playtime.reconcile(conn, self.ws.db_path)
            rows = conn.execute(
                "SELECT id FROM jobs WHERE status IN ('queued','running')"
            ).fetchall()
            stale = [r["id"] for r in rows if r["id"] not in _ACTIVE_JOB_IDS]
            for job_id in stale:
                conn.execute(
                    "UPDATE jobs SET status='failed',message=?,error_json=?,updated_at=? "
                    "WHERE id=?",
                    (
                        "侧车重启时任务未完成，已标记中断，可重试",
                        json.dumps(
                            {
                                "code": "interrupted",
                                "message": "侧车重启，任务中断；.part 和已解压产物保留原地",
                            },
                            ensure_ascii=False,
                        ),
                        time.time(),
                        job_id,
                    ),
                )
            conn.commit()
        # 整包机翻流水线（#240）的对账：上个进程留下的 running 标 interrupted，
        # 表是迁移 012 建的；老库缺表不该拖垮上面的任务对账，单独兜住。
        with contextlib.suppress(sqlite3.OperationalError):
            renpy_pipeline.reconcile_interrupted(self.ws.db_path, active_ids=_ACTIVE_PIPELINE_IDS)

    def _new_job(
        self, kind: str, label: str, params: dict | None = None, retry_of: str | None = None
    ) -> dict:
        with self._lock:
            switching = self._switching
        if switching:
            # 切换窗口里新任务的路径基准说不清属于哪个工作区，直接拒，
            # GUI 收到 workspace 事件刷新后重提（issue #60）。
            raise ApiError(409, "workspace_switching", "正在切换工作区，稍后再提交任务")
        now = time.time()
        job = {
            "id": uuid.uuid4().hex[:12],
            "kind": kind,
            "label": label,
            "status": "queued",
            "progress": None,
            "message": "",
            "result": None,
            "error": None,
            "retry_of": retry_of,
            "cancel_requested": False,
            "route": (params or {}).get("route"),
            "created_at": now,
            "updated_at": now,
        }
        self._persist_new_job(job, params)
        with self._lock:
            self._job_ctl[job["id"]] = {
                "event": threading.Event(),
                "on_cancel": None,
                "job": job,
                "finalized": False,
            }
        publish_event("job", dict(job))
        return job

    def _update_job(self, job: dict, **kw) -> None:
        with self._lock:
            ctl = self._job_ctl.get(job["id"])
            if (
                ctl is not None
                and ctl["finalized"]
                and job["status"] == "cancelled"
                and kw.get("status") not in (None, "cancelled")
            ):
                return  # 已取消定版：迟到的 running/done 不许覆盖
            job.update(kw, updated_at=time.time())
            self._persist_job(job)
            snapshot = dict(job)
        publish_event("job", snapshot)

    def _should_cancel(self, job: dict):
        ctl = self._job_ctl.get(job["id"])
        return ctl["event"].is_set if ctl else (lambda: False)

    def _finalize_cancelled(self, job: dict) -> bool:
        """取消定版（只跑一次）：清理钩子 + 状态 cancelled + SSE job 帧。

        钩子做各任务自己的善后（解压暂存/残产物进隔离区、下载任务行
        记 cancelled 且 .part 保留），回的 dict 进 result 让 GUI 看得见
        文件去哪了。钩子抛错也不能把状态卡在 running：如实记进 result。
        """
        with self._lock:
            ctl = self._job_ctl.get(job["id"])
            if ctl is None or ctl["finalized"]:
                return False
            ctl["finalized"] = True
            hook = ctl["on_cancel"]
        cleanup: dict = {}
        if hook is not None:
            try:
                cleanup = hook() or {}
            except Exception as e:  # 善后失败要看见，但状态仍须定版
                cleanup = {"cleanup_error": f"{type(e).__name__}: {e}"}
        self._update_job(
            job,
            status="cancelled",
            cancel_requested=True,
            message=cleanup.pop("message", "任务已取消"),
            result=cleanup or None,
            error=None,
        )
        return True

    def _run_job(self, job: dict, fn, on_cancel=None) -> None:
        with self._lock:
            ctl = self._job_ctl[job["id"]]
            ctl["on_cancel"] = on_cancel
        _ACTIVE_JOB_IDS.add(job["id"])

        def work():
            try:
                with self._lock:
                    if ctl["finalized"]:
                        return
                    if ctl["event"].is_set():
                        raise JobCancelled("任务已取消")
                    self._update_job(job, status="running")
                result = fn()
            except JobCancelled:
                self._finalize_cancelled(job)
            except ApiError as e:
                self._update_job(
                    job,
                    status="failed",
                    error={"code": e.code, "message": e.message, "details": e.details},
                )
            except PasswordRequired as e:
                self._update_job(
                    job,
                    status="failed",
                    error={
                        "code": "password_required",
                        "message": str(e),
                        "details": {
                            "diagnosis": extract_diag.diagnose(
                                "wrong password", password_supplied=True
                            ).as_dict()
                        },
                    },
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
                # fn 正常返回说明活真干完了；但网盘任务是交棒给引擎
                # （result.state=="submitted"），记 submitted 而不是 done：
                # 没下完、不写 progress、不能取消/重试，进度看网盘引擎。
                handed_off = isinstance(result, dict) and result.get("state") == "submitted"
                note = ""
                if ctl["event"].is_set():
                    deployed = isinstance(result, dict) and result.get("deployed")
                    note = (
                        "取消请求到达时任务已提交网盘引擎，无法召回"
                        if handed_off
                        else "取消请求到达时已部署完成，不回滚"
                        if deployed
                        else "取消请求到达时任务已完成"
                    )
                self._update_job(
                    job,
                    status="submitted" if handed_off else "done",
                    progress=None if handed_off else 1.0,
                    result=result,
                    message=note or job["message"],
                )
            finally:
                _ACTIVE_JOB_IDS.discard(job["id"])
                with self._lock:
                    self._job_ctl.pop(job["id"], None)

        threading.Thread(target=work, daemon=True).start()

    def jobs(self, query: dict | None = None) -> dict:
        """GET /api/jobs：按状态/类型/创建时间筛选 + 分页，重启后还在。

        query 是 parse_qs 形状（值是 list）。since/until 是 epoch 秒
        （含 since、不含 until），limit 默认 100 上限 500。回
        {jobs,total,limit,offset}，jobs 键与旧响应兼容。
        """
        query = query or {}

        def one(name):
            values = query.get(name) or []
            return values[0] if values else None

        where, args = [], []
        status, kind = one("status"), one("kind")
        if status is not None:
            if status not in JOB_STATUSES:
                raise _bad("invalid_filter", f"status 必须是 {'/'.join(JOB_STATUSES)} 之一")
            where.append("status=?")
            args.append(status)
        if kind is not None:
            if kind not in JOB_KINDS:
                raise _bad("invalid_filter", f"kind 必须是 {'/'.join(JOB_KINDS)} 之一")
            where.append("kind=?")
            args.append(kind)
        for name, op in (("since", ">="), ("until", "<")):
            raw = one(name)
            if raw is not None:
                try:
                    value = float(raw)
                except ValueError:
                    raise _bad("invalid_filter", f"{name} 必须是 epoch 秒（数字）") from None
                where.append(f"created_at{op}?")
                args.append(value)
        try:
            limit = int(one("limit")) if one("limit") is not None else 100
            offset = int(one("offset")) if one("offset") is not None else 0
        except ValueError:
            raise _bad("invalid_filter", "limit/offset 必须是整数") from None
        if not 1 <= limit <= 500 or offset < 0:
            raise _bad("invalid_filter", "limit 须在 1..500，offset 须 ≥0")
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        with db.connect(self.ws.db_path) as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM jobs {clause}", args).fetchone()[0]
            rows = conn.execute(
                f"SELECT * FROM jobs {clause} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                [*args, limit, offset],
            ).fetchall()
        return {
            "jobs": [self._row_to_job(r) for r in rows],
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    def job(self, job_id: str) -> dict:
        with db.connect(self.ws.db_path) as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise ApiError(404, "not_found", f"任务不存在：{job_id}")
        return self._row_to_job(row)

    def _job_params(self, job_id: str) -> dict:
        with db.connect(self.ws.db_path) as conn:
            row = conn.execute("SELECT params_json FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None or not row["params_json"]:
            return {}
        with contextlib.suppress(ValueError):
            parsed = json.loads(row["params_json"])
            return parsed if isinstance(parsed, dict) else {}
        return {}

    def cancel_job(self, job_id: str) -> tuple[int, dict]:
        """POST /api/jobs/<id>/cancel。

        queued 立即定版 cancelled（200）；running 置取消事件等检查点
        停下（202，cancel_requested=true，SSE job 帧随后报 cancelled）；
        已 cancelled 幂等 200；done/failed 是 409。检查点覆盖：下载
        逐块、解压逐成员/子进程 kill/层边界；py7zr 单包内、部署
        copytree 中途停不下，晚到的取消按 done+说明处理，不假装。
        """
        current = self.job(job_id)  # 404 在这里
        if current["status"] == "cancelled":
            return 200, current
        if current["status"] == "submitted":
            raise ApiError(
                409,
                "job_not_cancellable",
                "任务已提交网盘引擎，不能取消；下载进度请在网盘引擎里看",
            )
        if current["status"] in ("done", "failed"):
            raise ApiError(409, "job_not_cancellable", f"任务已{current['status']}，不能取消")
        with self._lock:
            ctl = self._job_ctl.get(job_id)
        if ctl is None:
            raise ApiError(409, "job_not_cancellable", "任务不在本进程运行，无法取消")
        ctl["event"].set()
        if current["status"] == "queued":
            self._finalize_cancelled(ctl["job"])
            return 200, dict(ctl["job"])
        self._update_job(ctl["job"], cancel_requested=True, message="已请求取消，等待当前步骤停下")
        return 202, dict(ctl["job"])

    def retry_job(self, job_id: str, body: dict) -> dict:
        """POST /api/jobs/<id>/retry：用原参数新建任务，带 retry_of。

        只重试 failed/cancelled。密码/提取码不落库：extract 可在 body
        带 password（password_required 失败的主路径），网盘任务要重新
        贴 text。同步校验不过（如密码仍错、包没了）直接回那个错误，
        不造一个注定失败的任务行。
        """
        current = self.job(job_id)
        if current["status"] not in ("failed", "cancelled"):
            raise ApiError(
                409,
                "job_not_retryable",
                f"只有 failed/cancelled 能重试，当前是 {current['status']}",
            )
        params = self._job_params(job_id)
        kind = current["kind"]
        if kind == "extract":
            if not params.get("archive"):
                raise _bad("retry_unsupported", "这个解压任务没存原参数，重新从解压页提交")
            password = body.get("password")
            if password is not None and (
                not isinstance(password, str) or len(password) > 1024 or "\x00" in password
            ):
                raise _bad("invalid_password", "password 必须是字符串（≤1024 字，不含 NUL）")
            return self.extract_job(
                {
                    "archive": params["archive"],
                    "password": password,
                    "deploy_as": params.get("deploy_as"),
                    "recover": bool(params.get("recover")),
                    "share_text": body.get("share_text"),
                    # 社区密码库的开关不落库：重试时由界面重新带上，没带就是不联网
                    "pwd_library": body.get("pwd_library"),
                    "share_typed_password": body.get("share_typed_password"),
                },
                retry_of=job_id,
            )
        if kind == "download":
            route = params.get("route")
            if route in ("magnet", "torrent"):
                # #185：链接本身不是凭证，落了库，重试直接复用原链接。
                # 旧版本（#124）没存 source 的行重试不了，明说回下载页重贴。
                source = params.get("source")
                if not source:
                    raise _bad(
                        "retry_unsupported",
                        "这个磁力/种子任务没存原链接（旧版本创建），请回下载页重新贴一次。",
                    )
                return self._bt_job(source, route=route, retry_of=job_id)
            if params.get("route") == "pan-engine":
                text = body.get("text") or body.get("url")
                if not text:
                    raise _bad(
                        "retry_unsupported",
                        "网盘分享文案含提取码，不落库；重试时把文案重新贴在 text 里",
                    )
                return self.download_job({"text": text}, retry_of=job_id)
            url = params.get("url") or body.get("text") or body.get("url")
            if not url:
                raise _bad("retry_unsupported", "这个下载任务没存原链接，重新提交")
            return self.download_job(
                {
                    "text": url,
                    "expected_sha256": params.get("expected_sha256"),
                    "_dest_rel": params.get("dest"),
                    "_task_id": params.get("task_id"),
                },
                retry_of=job_id,
            )
        if kind == "openlist":
            # 历史任务：OpenList 中转已弃用（#162），不再重试，贴分享链接重下。
            raise _bad("retry_unsupported", "旧版中转任务已停用，把分享链接贴到下载页重新下载")
        raise _bad("retry_unsupported", f"任务类型 {kind} 不支持重试")

    # -- 密码库 -------------------------------------------------------------
    def _vault(self, conn) -> PasswordVault:
        if self._crypto is None:
            raise ApiError(503, "crypto_unavailable", self._crypto_error or "本机没有凭证后端")
        return PasswordVault(conn, self._crypto, builtin=self._builtin)

    def _vault_status(self) -> dict:
        """后端和内置字典的实情。只报条数，不报任何密码内容。"""
        name = type(self._crypto).__name__ if self._crypto else None
        if name == "LinuxSecretServiceCrypto" and not getattr(self._crypto, "exe", None):
            backend = {
                "name": name,
                "available": False,
                "detail": "没装 secret-tool（libsecret-tools）或没有钥匙串，拒绝明文保存凭证",
            }
        elif name == "DpapiCrypto":
            backend = {"name": name, "available": True, "detail": "Windows DPAPI（真机存取待验）"}
        elif name:
            backend = {"name": name, "available": True, "detail": "凭证后端可用"}
        else:
            backend = {"name": None, "available": False, "detail": self._crypto_error or ""}
        return {
            "backend": backend,
            "builtin": {
                "patterns": len(self._builtin),
                "entries": sum(len(v) for v in self._builtin.values()),
                "path": str(self._builtin_path),
                "error": self._builtin_error,
                "detail": (
                    "内置字典文件坏了，这一轮按空字典跑，修好文件重启侧车"
                    if self._builtin_error
                    else "没找到内置字典文件（assets/pwd_dict/builtin.json），这一轮按空字典跑"
                    if not self._builtin
                    else "已加载，解压时和用户库一起试；列表接口不回传字典内容"
                ),
            },
        }

    def passwords(self) -> dict:
        with db.connect(self.ws.db_path) as conn:
            entries = self._vault(conn).entries() if self._crypto else []
        return {
            "entries": entries,
            **self._vault_status(),
            "pwd_library": self._pwd_library_status(),
        }

    def _pwd_library_status(self) -> dict:
        """社区密码库指向哪里。只报端点和它来自哪，开关本身在界面上（不落侧车）。"""
        endpoint, source = community_endpoint()
        return {
            "endpoint": endpoint or None,
            "source": source,
            "detail": (
                "已配置端点；界面打开「社区密码库」后才会联网"
                if endpoint
                else "没配置端点，不会联网"
            ),
        }

    def password_add(self, body: dict) -> dict:
        pattern = body.get("site_pattern")
        if (
            not isinstance(pattern, str)
            or not pattern.strip()
            or len(pattern.strip()) > 200
            or any(ord(c) < 32 for c in pattern)
        ):
            raise _bad("invalid_site_pattern", "site_pattern 必须是非空的站点/来源模式（≤200 字）")
        password = body.get("password")
        # 密码不 strip：首尾空格可能是真的。只拒空串、超长和 NUL（7z -p 传不了）。
        if (
            not isinstance(password, str)
            or not password
            or len(password) > 1024
            or "\x00" in password
        ):
            raise _bad("invalid_password", "password 必须是非空字符串（≤1024 字，不含 NUL）")
        note = body.get("note") or ""
        if not isinstance(note, str) or len(note) > 500 or "\x00" in note:
            raise _bad("invalid_note", "note 必须是字符串（≤500 字）")
        with db.connect(self.ws.db_path) as conn:
            vault = self._vault(conn)
            try:
                entry_id = vault.add_user_password(pattern.strip(), password, note.strip())
            except CryptoUnavailable as e:
                raise ApiError(503, "crypto_unavailable", str(e)) from e
            # 审计只记 id：站点模式是用户输入，万一他把密码贴错了格子，
            # op_log 不该成为第二份明文。
            db.log_op(
                conn, "m2", "password_add", target=f"pwd_entries#{entry_id}", status="success"
            )
            entry = next(e for e in vault.entries() if e["id"] == entry_id)
        publish_event("passwords", {"stage": "added", "id": entry_id})
        return {"entry": entry}

    def _password_entry_id(self, raw: str) -> int:
        entry_id = int(raw)
        if entry_id > 2**63 - 1:  # sqlite 装不下的 id 就是不存在，不是 500
            raise ApiError(404, "not_found", "密码条目不存在")
        return entry_id

    def password_reveal(self, raw_id: str) -> dict:
        entry_id = self._password_entry_id(raw_id)
        with db.connect(self.ws.db_path) as conn:
            try:
                password = self._vault(conn).reveal(entry_id)
            except CryptoUnavailable as e:
                raise ApiError(
                    422,
                    "entry_unreadable",
                    f"第 {entry_id} 条读不了：{e}。删掉它重新添加，其它条目不受影响。",
                    {"id": entry_id},
                ) from e
            if password is None:
                raise ApiError(404, "not_found", f"密码条目不存在：{entry_id}")
            db.log_op(
                conn, "m2", "password_reveal", target=f"pwd_entries#{entry_id}", status="success"
            )
        return {"id": entry_id, "password": password}

    def password_delete(self, raw_id: str) -> dict:
        entry_id = self._password_entry_id(raw_id)
        with db.connect(self.ws.db_path) as conn:
            gone = self._vault(conn).delete(entry_id)
            if gone is None:
                raise ApiError(404, "not_found", f"密码条目不存在：{entry_id}")
            db.log_op(
                conn,
                "m2",
                "password_delete",
                target=f"pwd_entries#{entry_id}",
                status="success",
                detail=None if gone["keyring_cleared"] else "行已删，钥匙串那份没清掉",
            )
        publish_event("passwords", {"stage": "deleted", "id": entry_id})
        return {
            "deleted": entry_id,
            "keyring_cleared": gone["keyring_cleared"],
            "detail": (
                "已删除，钥匙串里那份也清了"
                if gone["keyring_cleared"]
                else "数据库行已删，但钥匙串那份没清掉，去钥匙串里手动删 service=gg-agent 的条目"
            ),
        }

    def password_check(self) -> dict:
        with db.connect(self.ws.db_path) as conn:
            return self._vault(conn).check()

    # -- 状态与文件 ---------------------------------------------------------
    def status(self) -> dict:
        backends = {b.name: bool(getattr(b, "exe", True)) for b in self.scheduler.backends}
        with db.connect(self.ws.db_path) as conn:
            counts = {
                r["status"]: r["n"]
                for r in conn.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status")
            }
        return {
            # 进行中任务数（issue #57）：queued+running，GUI 角标不用拉全表
            "jobs": {
                "active": counts.get("queued", 0) + counts.get("running", 0),
                "queued": counts.get("queued", 0),
                "running": counts.get("running", 0),
            },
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
                    "detail": "引擎检测、配置预览、WebSocket 原文消费端可用"
                    "（/api/translate/luna-ws/*，mock 服务验过）；"
                    "Luna 真配置/一键启动/真游戏原文待 Windows 真机",
                },
                "password_vault": self._vault_status(),
                "pwd_library": self._pwd_library_status(),
                "localization_search": {
                    "configured": False,
                    "detail": "没有资源站 fetch 源；文案解析与质量排序可用，在线搜索不假装有",
                },
                "quarantine": {
                    "configured": True,
                    "detail": "隔离区列表/恢复/删除/过期清理已接到存储页（计划→确认→执行；"
                    "过期条目可一键清理，未过期的也能手动删除或清空，真删都要二次确认）",
                },
                "save_backup": {
                    "configured": True,
                    "detail": "存档多位置探测/备份打包（zip+SHA256 清单）/三段式恢复 API 已接；"
                    "VirtualStore 与 OneDrive 重定向真路径待 Windows 真机",
                },
                "watch_downloads": {
                    "configured": True,
                    "detail": "监控 downloads 区顶层：新包落稳后 SSE 提示，不自动解压；"
                    "启动前已有文件不重报",
                },
            },
            "user_notice": USER_NOTICE,
        }

    def files(self, zone: str) -> list[dict]:
        if zone not in ZONES:
            raise _bad("invalid_zone", f"zone 必须是 {'/'.join(ZONES)} 之一")
        out = []
        base = self.ws.root / zone
        for p in sorted(base.rglob("*")):
            # 隔离区/暂存等点目录是内部状态，不进文件列表（issue #53）
            if any(part.startswith(".") for part in p.relative_to(base).parts):
                continue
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

    # -- 多工作区（issue #60） ---------------------------------------------
    def _recent_payload(self) -> list[dict]:
        current = str(self.ws.root)
        out = []
        for item in self._workspace_store.recent():
            path = item["path"]
            out.append(
                {
                    "path": path,
                    "name": Path(path).name or path,
                    "last_opened_at": item["last_opened_at"],
                    "exists": Path(path).is_dir(),
                    "is_current": os.path.normcase(path) == os.path.normcase(current),
                    "warnings": path_warnings(path),
                }
            )
        if not any(i["is_current"] for i in out):
            out.insert(
                0,
                {
                    "path": current,
                    "name": self.ws.root.name or current,
                    "last_opened_at": None,
                    "exists": True,
                    "is_current": True,
                    "warnings": path_warnings(current),
                },
            )
        return out

    def workspaces(self) -> dict:
        """当前工作区 + 最近打开列表。已不存在的条目不悄悄删，
        exists=false 如实标出来，GUI 灰掉即可。"""
        return {
            "current": str(self.ws.root),
            "zones": list(ZONES),
            "recent": self._recent_payload(),
            "config_path": (
                str(self._workspace_store.path) if self._workspace_store.path else None
            ),
            "persisted": self._workspace_store.persisted,
            "config_error": self._workspace_store.load_error,
            "source": self._workspace_source,
            "warnings": path_warnings(self.ws.root),
        }

    @property
    def wallpapers(self) -> WallpaperStore:
        # 跟随当前工作区（切换工作区后自动指向新工作区的 .wallpapers 目录）
        root = self.ws.root / ".wallpapers"
        if self._wallpapers is None or self._wallpapers.root != root:
            self._wallpapers = WallpaperStore(root, self.ws.root / ".quarantine")
        return self._wallpapers

    def open_workspace(self, body: dict) -> dict:
        """切换工作区。安全优先：有进行中任务默认拒绝并列明是哪些，
        不擅自打断下载/解压（打断等于丢进度，issue 允许二选一，
        这里选可验证的那条）。旧工作区的清理/卸载计划一律失效——
        计划里钉的是旧四区路径，切换后执行等于动错目录。
        """
        raw = body.get("path") if body.get("path") is not None else body.get("workspace")
        try:
            root, warnings = validate_workspace_path(raw)
        except WorkspacePathError as e:
            raise ApiError(e.status, e.code, e.message, e.details) from e
        previous = self.ws.root
        if root == previous:
            self._workspace_store.touch(root)
            return {
                **self.workspaces(),
                "previous": str(previous),
                "switched": False,
                "warnings": warnings,
                "invalidated_plans": {"cleanup": 0, "uninstall": 0},
                "detail": "已经在这个工作区，没有切换",
            }
        with self._switch_lock:
            with self._lock:
                running = [
                    {k: j[k] for k in ("id", "kind", "label", "status")}
                    for j in (ctl["job"] for ctl in self._job_ctl.values())
                    if j["status"] in ("queued", "running")
                ]
                if not running:
                    # 与 _new_job 的检查同一把锁：要么任务先入表被这里
                    # 看见，要么它看见 _switching 被拒，没有中间态。
                    self._switching = True
            if running:
                raise ApiError(
                    409,
                    "workspace_busy",
                    "有任务正在进行，拒绝切换工作区（不打断它们）。"
                    "等任务结束或先在任务列表里处理，再切换。",
                    {
                        "current": str(previous),
                        "requested": str(root),
                        "running_jobs": running,
                    },
                )
            if not self._destructive.acquire(blocking=False):
                with self._lock:
                    self._switching = False
                raise ApiError(
                    409,
                    "workspace_busy",
                    "有清理/卸载/部署正在执行，拒绝切换工作区，稍后再试",
                    {"current": str(previous), "requested": str(root), "running_jobs": []},
                )
            try:
                # 先把新四区和数据库建好再动 self：建失败时当前工作区
                # 原封不动，不留半切换状态。
                try:
                    new_ws = Workspace(root)
                    new_ws.root = root
                    new_ws.db_path = root / "gg_agent.db"
                    with db.connect(new_ws.db_path) as conn:
                        playtime.reconcile(conn, new_ws.db_path)
                        conn.commit()
                except (OSError, sqlite3.Error) as e:
                    raise ApiError(
                        422,
                        "workspace_init_failed",
                        f"新工作区初始化失败，仍停留在原工作区：{type(e).__name__}: {e}",
                        {"current": str(previous), "requested": str(root)},
                    ) from e
                was_watching = self._watch_thread is not None
                self.stop_watcher()
                invalidated = {
                    "cleanup": len(self._cleanup_plans),
                    "uninstall": len(self._uninstall_plans),
                }
                self._cleanup_plans.clear()
                self._action_plans.clear()
                self._uninstall_plans.clear()
                with self._lock:
                    self._pwd_offers.clear()
                # Agent 会话钉的是旧工作区（cwd/fs 边界/MCP root），切换即关。
                self._agent.close_all()
                self._agent = AgentSessionManager(root, publish=publish_event, env=self._agent.env)
                self._kernel_setup = KernelSetup(self._agent, publish=publish_event)
                # 释放旧工作区数据库句柄，Windows 下用户才能移动/删除旧目录
                db.close_connections(previous / "gg_agent.db")
                self.ws = new_ws
                # 与初始构造同一套 scheduler，切工作区后端不分叉
                self.reg = ToolRegistry(new_ws, scheduler=self.scheduler)
                self._workspace_source = "switch"
                self._watcher = DirectoryWatcher(
                    root / "downloads", stable_seconds=self._watch_stable_seconds
                )
                if was_watching:
                    self.start_watcher()
            finally:
                with self._lock:
                    self._switching = False
                self._destructive.release()
        self._workspace_store.touch(root)
        payload = {
            **self.workspaces(),
            "previous": str(previous),
            "switched": True,
            "warnings": warnings,
            "invalidated_plans": invalidated,
            "detail": "已切换工作区，四区已重新初始化；界面应整页刷新",
        }
        publish_event(
            "workspace",
            {
                "workspace": str(root),
                "previous": str(previous),
                "zones": list(ZONES),
                "warnings": warnings,
            },
        )
        return payload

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
                "save_paths": [self.rel(p) or p for p in g.get("save_paths", [])],
            }
            for g in found
        ]

    def games(self) -> list[dict]:
        with db.connect(self.ws.db_path) as conn:
            rows = conn.execute(
                "SELECT id,name,path,size_mb,save_path,version,maker,title,release_date,"
                "tags,memo,cover_path FROM installed_games ORDER BY name"
            ).fetchall()
            locations: dict[int, list[str]] = {}
            for loc in conn.execute("SELECT game_id,path FROM save_locations ORDER BY game_id,id"):
                locations.setdefault(loc["game_id"], []).append(loc["path"])
            totals = self._playtime_totals(conn)
        return [
            {
                "name": r["name"],
                "path": self.rel(r["path"]) or r["path"],
                "size_bytes": int((r["size_mb"] or 0) * 1e6),
                "save_path": self.rel(r["save_path"]) if r["save_path"] else None,
                "save_paths": [self.rel(p) or p for p in locations.get(r["id"], [])],
                "version": r["version"],
                "exists": Path(r["path"]).is_dir(),
                "playtime_seconds": totals.get(self.rel(r["path"]) or r["path"], 0),
                **self._meta_dict(r),
                # 列表只报封面来源/尺寸不带图数据，图走单款 meta 接口，
                # 不然每款游戏的 data URL 会把列表响应撑爆。
                "cover": self._cover_for(r, with_data=False),
            }
            for r in rows
        ]

    # -- 游戏时长聚合（issue #184）------------------------------------------
    @staticmethod
    def _playtime_totals(conn) -> dict[str, int]:
        totals: dict[str, int] = {}
        for r in conn.execute(
            "SELECT game_path,SUM(seconds) FROM playtime_sessions GROUP BY game_path"
        ).fetchall():
            totals[r[0]] = int(r[1] or 0)
        return totals

    # -- 游戏资料与封面（issue #58）-----------------------------------------
    @staticmethod
    def _meta_dict(row) -> dict:
        try:
            tags = json.loads(row["tags"]) if row["tags"] else []
        except (ValueError, TypeError):
            tags = []  # 库里 tags 坏了不拖死列表，PATCH 一次就修好
        if not isinstance(tags, list):
            tags = []
        return {
            "maker": row["maker"],
            "title": row["title"],
            "release_date": row["release_date"],
            "tags": [t for t in tags if isinstance(t, str)],
            "memo": row["memo"],
        }

    def _game_row(self, conn, raw_name: str):
        try:
            name = library_meta.validate_game_name(raw_name)
        except library_meta.MetaValidationError as e:
            raise _bad(e.code, e.message) from e
        rows = conn.execute(
            "SELECT id,name,path,size_mb,save_path,version,maker,title,release_date,"
            "tags,memo,cover_path FROM installed_games WHERE name=? ORDER BY path",
            (name,),
        ).fetchall()
        if not rows:
            raise ApiError(
                404, "game_not_found", f"游戏库里没有「{name}」，先扫描游戏区登记再改资料"
            )
        if len(rows) > 1:
            raise ApiError(
                409,
                "game_name_ambiguous",
                f"游戏库里有 {len(rows)} 款同名游戏，meta 接口按名字分不清是哪款",
                {"paths": [self.rel(r["path"]) or r["path"] for r in rows]},
            )
        return rows[0]

    def _resolve_stored_cover(self, stored: str) -> Path | None:
        """库里存的 cover_path 重新钉回工作区内：四区文件或 .covers/ 上传件。

        库是本机的，但路径字段可能被旧版本/手工改过，读的时候照样核
        穿越与符号链接，不因为「自己存的」就免检。
        """
        parts = [p for p in stored.replace("\\", "/").split("/") if p not in ("", ".")]
        if len(parts) < 2 or ".." in parts or parts[0] not in (*ZONES, ".covers"):
            return None
        probe = self.ws.root
        for part in parts:
            probe = probe / part
            if probe.is_symlink():
                return None
        resolved = self.ws.root.joinpath(*parts).resolve()
        base = (self.ws.root / parts[0]).resolve()
        if not resolved.is_relative_to(base) or resolved == base or not resolved.is_file():
            return None
        return resolved

    def _read_cover_file(self, path: Path, *, with_data: bool):
        """读封面文件并按文件头验真；不合规返回 None 让上层降级。"""
        try:
            size = path.stat().st_size
            if not 0 < size <= library_meta.MAX_COVER_BYTES:
                return None
            data = path.read_bytes()
        except OSError:
            return None
        info = library_meta.sniff_image(data)
        if (
            info is None
            or info.width < library_meta.MIN_USER_DIM
            or info.height < library_meta.MIN_USER_DIM
        ):
            return None
        return info, size, data if with_data else None

    def _cover_for(self, row, *, with_data: bool) -> dict:
        # 第一档：用户手选。文件没了/坏了就降级到目录识别，不报错堵列表。
        if row["cover_path"]:
            path = self._resolve_stored_cover(row["cover_path"])
            if path is not None:
                got = self._read_cover_file(path, with_data=with_data)
                if got is not None:
                    info, size, data = got
                    return library_meta.cover_payload(
                        "user", self.rel(path) or row["cover_path"], info, size, data
                    )
        # 第二档：游戏目录规则识别。只认工作区 games 区内的目录，
        # 库里 path 指到区外时不顺着它去读任意目录。
        game_dir = Path(row["path"])
        rel = self.rel(game_dir)
        if rel and rel.split("/")[0] == "games" and game_dir.is_dir():
            probe = self.ws.root
            linked = False
            for part in rel.split("/"):
                probe = probe / part
                if probe.is_symlink():
                    linked = True
                    break
            if not linked:
                found = library_meta.discover_cover(game_dir)
                if found is not None:
                    path, info, size = found
                    data = None
                    if with_data:
                        try:
                            data = path.read_bytes()
                        except OSError:
                            data = None
                    if not with_data or data is not None:
                        return library_meta.cover_payload(
                            "directory", self.rel(path) or str(path), info, size, data
                        )
        # 第三档：占位信号，前端继续用标题生成占位图。
        return library_meta.placeholder_cover()

    def game_meta(self, raw_name: str) -> dict:
        with db.connect(self.ws.db_path) as conn:
            row = self._game_row(conn, raw_name)
        return {
            "name": row["name"],
            "path": self.rel(row["path"]) or row["path"],
            "exists": Path(row["path"]).is_dir(),
            "meta": self._meta_dict(row),
            "cover": self._cover_for(row, with_data=True),
        }

    def update_game_meta(self, raw_name: str, body: dict) -> dict:
        try:
            patch = library_meta.validate_meta_patch(body)
        except library_meta.MetaValidationError as e:
            raise _bad(e.code, e.message) from e
        with db.connect(self.ws.db_path) as conn:
            row = self._game_row(conn, raw_name)
            updates: dict[str, object] = {}
            for field in library_meta.META_FIELDS:
                if field in patch:
                    updates[field] = (
                        json.dumps(patch[field], ensure_ascii=False)
                        if field == "tags"
                        else patch[field]
                    )
            if "cover_path" in patch:
                value = patch["cover_path"]
                if value is None or value == "":
                    updates["cover_path"] = None
                else:
                    # 现有文件机制：四区相对路径，zone_path 钉死穿越/链接。
                    path = self.zone_path(value, ZONES, field="cover_path", kind="file")
                    if self._read_cover_file(path, with_data=False) is None:
                        raise _bad(
                            "invalid_cover",
                            "cover_path 不是可用的图片（按文件头验，"
                            f"≤{library_meta.MAX_COVER_BYTES} 字节、"
                            f"宽高≥{library_meta.MIN_USER_DIM}px）",
                        )
                    updates["cover_path"] = self.rel(path)
            if "cover_data_url" in patch:
                value = patch["cover_data_url"]
                if value is None or value == "":
                    updates["cover_path"] = None
                else:
                    try:
                        data, _info = library_meta.decode_cover_data_url(value)
                    except library_meta.MetaValidationError as e:
                        raise _bad(e.code, e.message) from e
                    updates["cover_path"] = self._store_uploaded_cover(row["id"], data)
            if updates:
                assignments = ", ".join(f"{field}=?" for field in updates)
                conn.execute(
                    f"UPDATE installed_games SET {assignments} WHERE id=?",
                    (*updates.values(), row["id"]),
                )
                conn.commit()
                db.log_op(
                    conn,
                    "m5",
                    "game_meta_update",
                    target=row["name"],
                    status="success",
                    detail=",".join(sorted(updates)),
                )
        publish_event("library", {"stage": "meta_updated", "game": row["name"]})
        return self.game_meta(raw_name)

    def _store_uploaded_cover(self, game_id: int, data: bytes) -> str:
        """手选上传落工作区 .covers/<id>.img（内部目录，不进四区列表）。

        固定文件名覆盖旧图，不需要删文件；.covers 是符号链接就拒绝，
        免得上传顺着链接写到工作区外。
        """
        covers = self.ws.root / ".covers"
        if covers.is_symlink() or (covers.exists() and not covers.is_dir()):
            raise _bad("invalid_cover", ".covers 不是正常目录，拒绝写入手选封面")
        covers.mkdir(exist_ok=True)
        if covers.is_symlink() or covers.resolve() != covers:
            raise _bad("invalid_cover", ".covers 解析后不在工作区内，拒绝写入")
        target = covers / f"{game_id}.img"
        if target.is_symlink():
            raise _bad("invalid_cover", "手选封面目标是符号链接，拒绝写入")
        tmp = covers / f"{game_id}.img.tmp"
        if tmp.is_symlink():
            raise _bad("invalid_cover", "手选封面暂存文件是符号链接，拒绝写入")
        tmp.write_bytes(data)
        os.replace(tmp, target)
        return f".covers/{game_id}.img"

    # -- 存档多位置 / 备份 / 恢复（issue #35 存档段）----------------------
    # 位置来源三类：scan（游戏目录内扫描登记）、probe（目录外探测：
    # VirtualStore/Ren'Py 双写/Documents/AppData，命中全列）、manual
    # （手选登记，吉里吉里 datapath 等可配置位置靠它）。备份打 zip 到
    # backups/<游戏>/，清单带逐文件 SHA256；恢复走计划→确认→执行，
    # 一次性 token 绑定计划哈希（同隔离区形状），执行前验包、恢复前
    # 先把现状打一份 pre-restore 快照，旧目标整棵进隔离区不真删。
    # manifest 里的 original_path 是不可信数据：默认只恢复到已登记/
    # 探测到的位置，导入包要写别处必须在计划步显式 remap 并过校验。
    def _save_locations_merged(self, conn, row) -> list[SaveLocation]:
        registered = [
            SaveLocation(Path(r["path"]), r["kind"], r["source"])
            for r in conn.execute(
                "SELECT path,kind,source FROM save_locations WHERE game_id=? ORDER BY id",
                (row["id"],),
            )
        ]
        known = {str(loc.path.resolve()).lower() for loc in registered}
        merged = list(registered)
        for loc in save_backup.discover_save_locations(row["path"], row["name"]):
            if str(loc.path.resolve()).lower() not in known:
                merged.append(loc)
        return merged

    def _save_location_dict(self, loc: SaveLocation) -> dict:
        return {
            "path": self.rel(loc.path) or str(loc.path),
            "absolute_path": str(loc.path),
            "kind": loc.kind,
            "source": loc.source,
            **save_backup.location_stats(loc.path),
        }

    def game_saves(self, raw_name: str) -> dict:
        with db.connect(self.ws.db_path) as conn:
            row = self._game_row(conn, raw_name)
            locations = self._save_locations_merged(conn, row)
        return {
            "game": row["name"],
            "locations": [self._save_location_dict(loc) for loc in locations],
            "detail": "探测命中全列不擅自选一；目录外位置（Documents/AppData/"
            "VirtualStore）真路径待 Windows 真机，探测不到可手选登记",
        }

    def _validate_external_save_path(self, value, *, must_exist: bool) -> Path:
        """手选/remap 存档路径校验：四区相对或绝对路径，穿越一律拒。

        存档天然在工作区外（AppData 等），所以这里不能只认四区相对；
        但 ..、NUL、符号链接、区根/工作区根/backups 区/隔离区本身
        仍拒绝，免得把备份区或整个工作区当存档位置恢复覆盖。
        """
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            raise _bad("invalid_path", "path 必须是非空路径字符串")
        raw = value.strip()
        parts = [p for p in raw.replace("\\", "/").split("/") if p not in ("", ".")]
        if ".." in parts:
            raise _bad("path_outside_workspace", "path 含 .. 路径穿越，拒绝")
        if parts and parts[0] in ZONES and not raw.startswith("/") and not _DRIVE.match(raw):
            return self.zone_path(raw, ZONES, field="path", kind="dir" if must_exist else None)
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            raise _bad(
                "invalid_path",
                "path 要么是四区相对路径，要么是绝对路径（存档在 AppData 等目录外位置时）",
            )
        if candidate.is_symlink():
            raise _bad("path_outside_workspace", "path 本身是符号链接，拒绝")
        resolved = candidate.resolve()
        forbidden = [self.ws.root, *(self.ws.root / z for z in ZONES)]
        if resolved in forbidden or resolved.parent == resolved:
            raise _bad("invalid_path", "path 不能是工作区/区根/文件系统根目录本身")
        if ".quarantine" in resolved.parts or resolved.is_relative_to(
            (self.ws.root / "backups").resolve()
        ):
            raise _bad("invalid_path", "path 不能在隔离区或 backups 区内")
        if must_exist and not resolved.is_dir():
            raise ApiError(404, "not_found", f"存档目录不存在：{raw}")
        if resolved.exists() and not resolved.is_dir():
            raise _bad("invalid_path", f"path 已存在且不是目录：{raw}")
        return resolved

    def add_save_location(self, raw_name: str, body: dict) -> dict:
        path = self._validate_external_save_path(body.get("path"), must_exist=True)
        with db.connect(self.ws.db_path) as conn:
            row = self._game_row(conn, raw_name)
            conn.execute(
                "INSERT OR IGNORE INTO save_locations(game_id,path,kind,source) VALUES (?,?,?,?)",
                (row["id"], str(path), "manual", "manual"),
            )
            conn.execute(
                "UPDATE installed_games SET save_path=COALESCE(save_path,?) WHERE id=?",
                (str(path), row["id"]),
            )
            conn.commit()
            db.log_op(
                conn,
                "m5",
                "save_location_add",
                target=row["name"],
                status="success",
                detail=str(path),
            )
        publish_event("library", {"stage": "save_location_added", "game": row["name"]})
        return self.game_saves(raw_name)

    def _save_backup_dir(self, game_name: str) -> Path:
        return self.ws.root / "backups" / game_name

    def create_save_backup(self, raw_name: str, body: dict) -> dict:
        label = body.get("label")
        if label is not None and not isinstance(label, str):
            raise _bad("invalid_label", "label 必须是字符串")
        with db.connect(self.ws.db_path) as conn:
            row = self._game_row(conn, raw_name)
            locations = self._save_locations_merged(conn, row)
            # 探测到的位置顺手登记：之后恢复默认目标才有据可依，
            # 位置消失时记录保留并标 exists=false，不静默丢。
            for loc in locations:
                conn.execute(
                    "INSERT OR IGNORE INTO save_locations(game_id,path,kind,source) "
                    "VALUES (?,?,?,?)",
                    (row["id"], str(loc.path), loc.kind, loc.source),
                )
            conn.commit()
        try:
            result = save_backup.create_backup_archive(
                row["name"],
                row["version"],
                locations,
                self._save_backup_dir(row["name"]),
                label=label,
            )
        except SaveBackupError as e:
            raise _bad(e.code, e.message) from e
        manifest = result["manifest"]
        with db.connect(self.ws.db_path) as conn:
            db.log_op(
                conn,
                "m5",
                "save_backup",
                target=row["name"],
                backup_path=self.rel(result["archive"]),
                status="success",
                detail=json.dumps(
                    {
                        "files": manifest["total_files"],
                        "bytes": manifest["total_bytes"],
                        "locations": len(manifest["locations"]),
                    }
                ),
            )
        publish_event("library", {"stage": "save_backup_created", "game": row["name"]})
        return {
            "game": row["name"],
            "backup": self.rel(result["archive"]),
            "created_at": manifest["created_at"],
            "version": manifest["version"],
            "label": manifest["label"],
            "total_files": manifest["total_files"],
            "total_bytes": manifest["total_bytes"],
            "locations": [
                {
                    "index": loc["index"],
                    "kind": loc["kind"],
                    "source": loc["source"],
                    "path": self.rel(loc["original_path"]) or loc["original_path"],
                    "file_count": len(loc["files"]),
                }
                for loc in manifest["locations"]
            ],
            "skipped_missing": result["skipped"],
            "detail": "备份包是 zip（manifest.json 带逐文件 SHA256），拷走即导出；"
            "恢复走 restore/plan→confirm→restore 三步",
        }

    def list_save_backups(self, raw_name: str) -> dict:
        with db.connect(self.ws.db_path) as conn:
            row = self._game_row(conn, raw_name)
        backups = []
        folder = self._save_backup_dir(row["name"])
        if folder.is_dir() and not folder.is_symlink():
            for archive in sorted(folder.glob("*.zip"), reverse=True):
                entry = {"backup": self.rel(archive), "size_bytes": archive.stat().st_size}
                try:
                    manifest = save_backup.read_manifest(archive)
                except SaveBackupError as e:
                    entry.update({"valid": False, "error": e.message})
                else:
                    entry.update(
                        {
                            "valid": True,
                            "created_at": manifest.get("created_at"),
                            "version": manifest.get("version"),
                            "label": manifest.get("label"),
                            "total_files": manifest["total_files"],
                            "total_bytes": manifest["total_bytes"],
                            "locations": len(manifest["locations"]),
                        }
                    )
                backups.append(entry)
        return {"game": row["name"], "backups": backups}

    def save_restore_plan(self, raw_name: str, body: dict) -> dict:
        archive = self.zone_path(body.get("backup"), ("backups",), field="backup", kind="file")
        try:
            manifest = save_backup.verify_archive(archive)
        except SaveBackupError as e:
            status = 409 if e.code == "backup_hash_mismatch" else 422
            raise ApiError(status, e.code, e.message) from e
        remap = body.get("targets") or {}
        if not isinstance(remap, dict):
            raise _bad("invalid_targets", "targets 必须是 {位置序号: 路径} 对象")
        with db.connect(self.ws.db_path) as conn:
            row = self._game_row(conn, raw_name)
            known = {
                str(loc.path.resolve()).lower(): loc.path
                for loc in self._save_locations_merged(conn, row)
            }
        targets: dict[int, Path] = {}
        items = []
        for loc in manifest["locations"]:
            index = loc["index"]
            raw_target = remap.get(str(index), remap.get(index))
            if raw_target is not None:
                target = self._validate_external_save_path(raw_target, must_exist=False)
            else:
                target = known.get(str(Path(loc["original_path"]).resolve()).lower())
                if target is None:
                    raise _bad(
                        "save_target_unregistered",
                        f"备份位置 {index} 的原路径 {loc['original_path']} 不是这款游戏"
                        "已登记/探测到的存档位置；导入包请在 targets 里显式指定恢复到哪，"
                        "不按清单里的路径直接写",
                        {"index": index, "original_path": loc["original_path"]},
                    )
            targets[index] = target
            items.append(
                {
                    "index": index,
                    "kind": loc.get("kind"),
                    "from": self.rel(loc["original_path"]) or loc["original_path"],
                    "to": self.rel(target) or str(target),
                    "file_count": len(loc["files"]),
                    "current": save_backup.location_stats(target),
                }
            )
        canonical = json.dumps(
            {
                "game": row["name"],
                "backup": self.rel(archive),
                "manifest_sha256": hashlib.sha256(
                    json.dumps(manifest, sort_keys=True, ensure_ascii=False).encode()
                ).hexdigest(),
                "targets": {str(k): str(v) for k, v in sorted(targets.items())},
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        plan = {
            "plan_id": uuid.uuid4().hex,
            "kind": "save_restore",
            "game": row["name"],
            "archive": archive,
            "targets": targets,
            "plan_hash": hashlib.sha256(canonical.encode()).hexdigest(),
        }
        self._store_plan(self._save_restore_plans, plan["plan_id"], plan)
        return {
            "plan_id": plan["plan_id"],
            "game": row["name"],
            "backup": self.rel(archive),
            "backup_created_at": manifest.get("created_at"),
            "backup_version": manifest.get("version"),
            "items": items,
            "total_files": manifest["total_files"],
            "detail": "执行前会再验一遍哈希、先把现状打 pre-restore 快照、"
            "旧目标整棵移入隔离区（可复原）再写入；确认 token 一次性",
        }

    def save_restore_confirm(self, body: dict) -> dict:
        entry = self._get_plan(self._save_restore_plans, body.get("plan_id"), "存档恢复")
        self._require_confirmed(body, entry)
        token = secrets.token_urlsafe(24)
        expires_at = time.time() + self._quarantine_token_ttl
        with self._lock:
            now = time.time()
            for key in [k for k, v in self._quarantine_tokens.items() if v["expires_at"] < now]:
                self._quarantine_tokens.pop(key, None)
            self._quarantine_tokens[token] = {
                "kind": "save_restore",
                "plan_id": entry["plan"]["plan_id"],
                "plan_hash": entry["plan"]["plan_hash"],
                "expires_at": expires_at,
            }
        return {
            "plan_id": entry["plan"]["plan_id"],
            "confirmation_token": token,
            "expires_at": expires_at,
            "detail": "token 一次性、绑定这份计划，过期或执行过一次后作废",
        }

    def save_restore_execute(self, body: dict) -> dict:
        entry = self._get_plan(self._save_restore_plans, body.get("plan_id"), "存档恢复")
        if entry["executed"]:
            raise ApiError(409, "plan_already_executed", "这份计划已经执行过了，确认不能重放")
        plan = entry["plan"]
        op = uuid.uuid4().hex[:12]
        with self._destructive:
            if entry["executed"]:
                raise ApiError(409, "plan_already_executed", "这份计划已经执行过了，确认不能重放")
            self._consume_quarantine_token(body, plan, "save_restore")
            entry["executed"] = True  # 单次尝试：失败也重新计划+确认
            with db.connect(self.ws.db_path) as conn:
                db.log_op(
                    conn,
                    "m5",
                    "save_restore",
                    target=plan["game"],
                    backup_path=self.rel(plan["archive"]),
                    status="started",
                    detail=json.dumps({"plan_id": plan["plan_id"]}),
                    operation_id=op,
                )
            try:
                # 恢复前快照现状（有文件才打）；快照失败就不动目标。
                current = [
                    SaveLocation(path, "manual", "manual")
                    for path in plan["targets"].values()
                    if save_backup.location_stats(path)["file_count"] > 0
                ]
                snapshot = None
                if current:
                    snapshot = save_backup.create_backup_archive(
                        plan["game"],
                        None,
                        current,
                        self._save_backup_dir(plan["game"]),
                        label="pre-restore",
                    )["archive"]
                result = save_backup.restore_archive(
                    plan["archive"], plan["targets"], self.ws.root / ".quarantine"
                )
            except SaveBackupError as e:
                status = 409 if e.code == "backup_hash_mismatch" else 422
                with db.connect(self.ws.db_path) as conn:
                    db.log_op(
                        conn,
                        "m5",
                        "save_restore",
                        target=plan["game"],
                        status="failed",
                        detail=json.dumps({"plan_id": plan["plan_id"], "error": e.message}),
                        operation_id=op,
                    )
                raise ApiError(status, e.code, e.message) from e
            except OSError as e:
                with db.connect(self.ws.db_path) as conn:
                    db.log_op(
                        conn,
                        "m5",
                        "save_restore",
                        target=plan["game"],
                        status="failed",
                        detail=json.dumps({"plan_id": plan["plan_id"], "error": str(e)}),
                        operation_id=op,
                    )
                raise ApiError(500, "save_restore_failed", f"存档恢复失败：{e}") from e
            with db.connect(self.ws.db_path) as conn:
                db.log_op(
                    conn,
                    "m5",
                    "save_restore",
                    target=plan["game"],
                    backup_path=self.rel(plan["archive"]),
                    status="success",
                    detail=json.dumps(
                        {
                            "plan_id": plan["plan_id"],
                            "pre_restore_snapshot": self.rel(snapshot) if snapshot else None,
                            "quarantined_previous": [
                                self.rel(p) or p for p in result["quarantined_previous"]
                            ],
                        },
                        ensure_ascii=False,
                    ),
                    operation_id=op,
                )
        publish_event("library", {"stage": "save_restored", "game": plan["game"]})
        return {
            "game": plan["game"],
            "restored": [
                {"index": r["index"], "to": self.rel(r["target"]) or r["target"]}
                for r in result["restored"]
            ],
            "pre_restore_snapshot": self.rel(snapshot) if snapshot else None,
            "quarantined_previous": [self.rel(p) or p for p in result["quarantined_previous"]],
            "operation_id": op,
            "detail": "恢复完成且逐文件哈希复验通过；恢复前现状在 pre-restore 快照里，"
            "旧目录整棵在隔离区",
        }

    # -- 存档数值编辑（#260 D1）：解读说明 → 计划卡 → 确认码 → 四步写回 -----
    # 只认明文 JSON 存档（.rpgsave / 通用 JSON），定位完全按解读说明的
    # 标签→路径映射，找不到/类型不符如实 422，绝不猜、绝不静默跳过。
    def _values_spec(self, body: dict) -> dict:
        if isinstance(body.get("spec"), dict):
            source: dict | str | Path = body["spec"]
        elif body.get("spec_path"):
            source = self.zone_path(body.get("spec_path"), ZONES, field="spec_path", kind="file")
        else:
            raise _bad(
                "spec_missing",
                "要带解读说明：spec（内联 JSON 对象）或 spec_path（四区相对路径）二选一",
            )
        try:
            return value_engine.load_spec(source)
        except value_engine.ValuesError as e:
            raise ApiError(e.status, e.code, e.message) from e

    def _values_save_path(self, body: dict, spec: dict) -> Path:
        if body.get("save") and body.get("save_dir"):
            raise _bad(
                "invalid_save",
                "save 和 save_dir 二选一：save 是存档文件的四区相对路径，"
                "save_dir 配解读说明里的 save_file 拼文件名",
            )
        if body.get("save"):
            return self.zone_path(body.get("save"), ZONES, field="save", kind="file")
        if body.get("save_dir"):
            save_file = spec.get("save_file")
            if not save_file:
                raise _bad("invalid_save", "解读说明没写 save_file，光给 save_dir 定位不了存档文件")
            save_dir = self.zone_path(body.get("save_dir"), ZONES, field="save_dir", kind="dir")
            save_path = save_dir / save_file
            if not save_path.is_file():
                raise ApiError(404, "not_found", f"存档文件不存在：{save_dir.name}/{save_file}")
            return save_path
        raise _bad(
            "invalid_save",
            "缺存档位置：save（文件的四区相对路径）或 save_dir（目录，配解读说明的 save_file）",
        )

    @staticmethod
    def _values_changes(spec: dict, body: dict) -> list[dict]:
        has_changes = body.get("changes") is not None
        template = body.get("template")
        if has_changes == bool(template):
            raise _bad("invalid_changes", "changes（改动列表）和 template（模板名）二选一")
        if template is not None:
            if not isinstance(template, str):
                raise _bad("invalid_changes", "template 要是模板名（字符串）")
            try:
                return value_engine.resolve_template(spec, template)
            except value_engine.ValuesError as e:
                raise ApiError(e.status, e.code, e.message) from e
        changes = body["changes"]
        if not isinstance(changes, list):
            raise _bad("invalid_changes", "changes 要是列表 [{label, value, op?}, …]")
        return changes

    def values_preview(self, body: dict) -> dict:
        """出计划卡（只读）：按解读说明逐条定位校验，用户确认后才可能落盘。"""
        spec = self._values_spec(body)
        save_path = self._values_save_path(body, spec)
        changes = self._values_changes(spec, body)
        try:
            resolved = value_engine.plan_changes(save_path, spec, changes)
        except value_engine.ValuesError as e:
            raise ApiError(e.status, e.code, e.message) from e
        save_rel = self.rel(save_path) or save_path.name
        card = value_engine.make_card(spec, save_rel, resolved)
        # 执行参数只存服务端计划文件（.gg-agent/plans/），确认码开门不带参数
        params = {"save": str(save_path), "spec": spec, "changes": changes}
        pid = value_engine.plan_id(params)
        agent_plans.save_plan(
            self.ws.root,
            plan_id=pid,
            kind="values_apply",
            params=params,
            card={
                "summary": card["summary"],
                "fields": card["fields"],
                "warnings": card["warnings"],
            },
        )
        publish_event("values", {"stage": "planned", "plan_id": pid, "game": card["game"]})
        return {
            "plan_id": pid,
            "card": card,
            "confirm_hint": "在界面确认这份计划拿一次性确认码，再 POST /api/values/apply",
        }

    def values_apply(self, body: dict) -> dict:
        plan_id = body.get("plan_id")
        if not isinstance(plan_id, str) or not plan_id:
            raise _bad("plan_not_found", "plan_id 缺失，先 POST /api/values/preview 出计划卡")
        try:
            params = agent_plans.consume_gate(
                self.ws.root, plan_id, str(body.get("confirmation_code") or "")
            )
        except agent_plans.PlanNotFound as e:
            raise ApiError(404, "plan_not_found", str(e)) from e
        except agent_plans.PlanAlreadyExecuted as e:
            raise ApiError(409, "plan_already_executed", str(e)) from e
        except agent_plans.TokenInvalid as e:
            raise ApiError(403, "confirmation_invalid", str(e)) from e
        save_rel = self.rel(params.get("save") or "")
        if not save_rel:
            raise _bad("path_outside_workspace", "计划里的存档路径不在当前工作区内，重新出计划")
        save_path = self.zone_path(save_rel, ZONES, field="save", kind="file")
        spec = params.get("spec")
        changes = params.get("changes")
        if not isinstance(spec, dict) or not isinstance(changes, list):
            raise _bad("plan_params_invalid", "计划参数缺失或损坏，重新出计划")
        # 备份目录服务端钉死，不认计划里的旧值
        backup_dir = self.ws.root / "backups" / value_engine.BACKUP_DIR_NAME
        with self._destructive:
            try:
                result = value_engine.apply_changes(
                    save_path, spec, changes, backup_dir=backup_dir, db_path=self.ws.db_path
                )
            except value_engine.ValuesError as e:
                raise ApiError(e.status, e.code, e.message) from e
            except safety.SafetyError as e:
                raise ApiError(
                    500, "write_failed", f"写回四步没走完（已备份/已回滚，存档不会坏）：{e}"
                ) from e
            agent_plans.mark_executed(self.ws.root, plan_id)
        publish_event("values", {"stage": "applied", "plan_id": plan_id, "game": spec.get("game")})
        return {
            "plan_id": plan_id,
            "save": save_rel,
            "applied": result["applied"],
            "backup": {
                "backup": self.rel(result["backup"]["backup_path"]),
                "sha256_before": result["backup"]["sha256_before"],
                "sha256_after": result["backup"]["sha256_after"],
            },
            "operation_id": result["operation_id"],
            "rollback_hint": "后悔了就 POST /api/values/rollback，带 save、backup、sha256_before",
        }

    def values_rollback(self, body: dict) -> dict:
        save_path = self.zone_path(body.get("save"), ZONES, field="save", kind="file")
        backup_path = self.zone_path(body.get("backup"), ("backups",), field="backup", kind="file")
        try:
            result = value_engine.restore_backup(
                save_path, backup_path, body.get("sha256_before"), db_path=self.ws.db_path
            )
        except value_engine.ValuesError as e:
            raise ApiError(e.status, e.code, e.message) from e
        except safety.SafetyError as e:
            raise ApiError(500, "rollback_failed", str(e)) from e
        save_rel = self.rel(save_path) or str(save_path)
        publish_event("values", {"stage": "rolled_back", "save": save_rel})
        return {
            "save": save_rel,
            "backup": self.rel(backup_path),
            "sha256": result["sha256"],
            "operation_id": result["operation_id"],
            "detail": "存档已按备份逐字节还原（SHA256 复验通过）",
        }

    def values_inspect(self, query: dict) -> dict:
        """只读解析：复用 save_inspect 的格式识别/字段提取/SHA256 结果。"""
        raw = (query.get("path") or [""])[0]
        path = self.zone_path(raw, ZONES, field="path")
        summary = save_inspect.inspect_save_location(path)
        summary["path"] = self.rel(path) or str(path)
        summary["hint"] = (
            "只读解析；要改数值就按 fields 里的键写一份解读说明（标签→路径→类型/换算），"
            "再走 /api/values/preview"
        )
        return summary

    def storage(self) -> dict:
        return storage_report(self.ws.root)

    def workspace_check(self, body: dict) -> dict:
        """更改位置前的预检（issue #148）：目标在不在、那块盘还剩
        多少、够不够装下当前工作区。只读，不切换、不创建、不移动
        任何已有文件——切换本身走 open_workspace，口径在那里。"""
        raw = body.get("path") if isinstance(body, dict) else None
        if not isinstance(raw, str) or not raw.strip():
            raise _bad("invalid_workspace_path", "请填写目标目录的绝对路径")
        target = Path(raw.strip()).expanduser()
        if not target.is_absolute():
            raise _bad("invalid_workspace_path", f"必须是绝对路径，收到的是相对路径：{raw}")
        probe = target
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        try:
            usage = shutil.disk_usage(probe)
            disk = {"total_bytes": usage.total, "free_bytes": usage.free}
        except OSError:
            disk = None
        current_total = storage_report(self.ws.root)["total_bytes"]
        return {
            "path": str(target),
            "exists": target.exists(),
            "is_dir": target.is_dir(),
            "is_current": target == self.ws.root,
            "disk": disk,
            "current_workspace_bytes": current_total,
            "enough_for_current": bool(disk) and disk["free_bytes"] >= current_total,
            "will_move_existing_files": False,
            "warnings": path_warnings(target),
            "detail": (
                "切换只是打开另一个工作区目录，已有文件不会自动移动；"
                "想把游戏搬过去要自己在文件管理器里挪，或继续用旧位置。"
            ),
        }

    def open_location(self, body: dict) -> dict:
        """在文件管理器里打开某个区（issue #148「打开所在位置」）。
        只认白名单区名，不接受任意路径——侧车不做通用打开器。"""
        zone = body.get("zone") if isinstance(body, dict) else None
        targets = {
            "workspace": self.ws.root,
            **{name: self.ws.root / name for name in ZONES},
            ".quarantine": self.ws.root / ".quarantine",
        }
        if zone not in targets:
            raise _bad("unknown_zone", f"只能打开工作区或四区，收到：{zone}")
        path = targets[zone]
        path.mkdir(parents=True, exist_ok=True)
        cmd = _open_folder_command(path)
        try:
            subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
        except OSError as e:
            raise ApiError(
                500,
                "open_location_failed",
                f"打不开文件管理器：{e}。路径是 {path}，可以复制后手动打开",
            ) from e
        return {"zone": zone, "path": str(path), "opened": True}

    def junk(self) -> list[dict]:
        out = []
        for item in junk_candidates(self.ws.root):
            rel = self.rel(item["path"])
            if (
                rel
                and rel.split("/")[0] in ZONES
                and not any(part.startswith(".") for part in rel.split("/")[1:])
            ):  # 隔离区里的不算新垃圾
                out.append({**item, "path": rel})
        return out

    def deploy(self, body: dict) -> dict:
        src = self.zone_path(body.get("extracted"), ("extracted",), field="extracted", kind="dir")
        if any(part.casefold() == ".quarantine" for part in src.parts):
            # 解压失败残留在 extracted/.quarantine；它不是游戏产物，
            # 以前能被整棵部署进游戏区并登记（BCJ2 假成功实测）。
            raise _bad(
                "quarantine_not_deployable",
                "这是隔离区目录（解压失败/清理的残留），不能部署为游戏。"
                "先看解压失败的原因，修好后重新解压再部署",
            )
        name = body.get("game_name")
        if not isinstance(name, str) or not name.strip():
            raise _bad("invalid_game_name", "game_name 不能为空")
        with self._destructive:
            try:
                # GUI 里用户亲自点入库 = 本人确认，走 local 实现（#179 门管 Agent 面）
                result = self.reg.deploy_local(str(src), name.strip())
            except ConfirmationRequired as e:
                raise ApiError(409, "deploy_conflict", str(e)) from e
        publish_event("library", {"stage": "deployed", "game": name.strip()})
        return {"path": self.rel(result["path"]), "operation_id": result["operation_id"]}

    def prelaunch(self, body: dict) -> dict:
        """启动前体检：只读，games 和 extracted 都能查（部署前预演也算数）。"""
        game = self.zone_path(body.get("game"), ("games", "extracted"), field="game", kind="dir")
        exe = body.get("exe")
        target = body.get("target_path")
        if exe is not None and (not isinstance(exe, str) or "\x00" in exe or len(exe) > 512):
            raise _bad("invalid_exe", "exe 是游戏目录内的相对路径字符串")
        if target is not None and (
            not isinstance(target, str)
            or not target.strip()
            or "\x00" in target
            or len(target) > 1024
        ):
            raise _bad("invalid_target_path", "target_path 是打算部署到的路径字符串")
        report = prelaunch_check(game, exe=exe or None, target_path=target)
        # API 认四区相对路径；checked_path 保留原样，因为体检结论就是
        # 冲着那条真实路径说的（中文段、长度都得看得见）。
        report["game"] = self.rel(game)
        report["game_dir"] = self.rel(game)
        return report

    # -- 转区启动（issue #35 二期）------------------------------------------
    def locale_tools(self) -> dict:
        """探测 LE/LR/Ntleas：装没装、文件齐不齐、有哪些 profile。只读。"""
        return detect_locale_tools(
            configured=self._locale_configured, search_dirs=self._locale_search_dirs
        )

    def _saved_launch_profile(self, game_rel: str) -> dict | None:
        with db.connect(self.ws.db_path) as conn:
            return get_launch_profile(conn, game_rel)

    def _build_launch(self, body: dict) -> tuple[Path, str, dict]:
        """校验 + 体检 + 每游戏记忆合并，拼启动计划。plan/launch 共用。"""
        game = self.zone_path(body.get("game"), ("games", "extracted"), field="game", kind="dir")
        game_rel = self.rel(game)
        saved = self._saved_launch_profile(game_rel) or {}

        def pick(field, default=None):
            value = body.get(field)
            if value is not None:
                return value
            saved_value = saved.get(field)
            return default if saved_value is None else saved_value

        exe_rel = pick("exe")
        if exe_rel is not None and (
            not isinstance(exe_rel, str) or "\x00" in exe_rel or len(exe_rel) > 512
        ):
            raise _bad("invalid_exe", "exe 是游戏目录内的相对路径字符串")
        report = prelaunch_check(game, exe=exe_rel or None)
        main_rel = report["main_exe"]
        if not main_rel:
            raise ApiError(
                422,
                "no_main_exe",
                "体检没找到能启动的主程序，先看体检报告",
                {"prelaunch": report},
            )
        exe_path = game / main_rel
        bits = report["bits"]
        # 混合链：主程序 32 位但目录里有 64 位候选，疑似启动器拉主程序
        mixed_chain = False
        if bits == 32:
            main_check = next(
                (c for c in report["checks"] if c["id"] == "main_exe"), {"evidence": {}}
            )
            for cand in main_check["evidence"].get("candidates", [])[:20]:
                if cand["path"] == main_rel:
                    continue
                try:
                    if inspect_pe(game / cand["path"]).bits == 64:
                        mixed_chain = True
                        break
                except (PeError, OSError):
                    continue
        variant = pick("variant")
        if variant is None:
            patch = next(
                (
                    c["evidence"].get("patch_candidates", [])
                    for c in report["checks"]
                    if c["id"] == "main_exe"
                ),
                [],
            )
            variant = "patched" if main_rel in patch else "raw"
        args = pick("args", [])
        if (
            not isinstance(args, list)
            or len(args) > 64
            or not all(isinstance(a, str) and "\x00" not in a and len(a) <= 1024 for a in args)
        ):
            raise _bad("invalid_args", "args 是字符串列表（最多 64 个）")
        exclude = body.get("exclude_tools") or []
        if not isinstance(exclude, list) or not all(isinstance(t, str) for t in exclude):
            raise _bad("invalid_exclude_tools", "exclude_tools 是工具 id 列表")
        preferred = pick("tool")
        if preferred is None and saved.get("last_outcome") == "success":
            preferred = saved.get("last_tool")  # 成功方案记忆：下次优先
        run_as_admin = pick("run_as_admin", False)
        if not isinstance(run_as_admin, bool):
            raise _bad("invalid_run_as_admin", "run_as_admin 必须是布尔值")
        try:
            plan = build_launch_plan(
                exe_path=str(exe_path),
                bits=bits,
                tools=self.locale_tools()["tools"],
                mode=pick("mode", "auto"),
                variant=variant,
                region=pick("region"),
                timezone=pick("timezone"),
                args=args,
                preferred_tool=preferred,
                exclude_tools=exclude,
                profile_guid=pick("profile_guid"),
                run_as_admin=run_as_admin,
                mixed_chain=mixed_chain,
            )
        except ValueError as e:
            raise _bad("invalid_launch_options", str(e)) from e
        plan["game"] = game_rel
        plan["main_exe"] = main_rel
        plan["mixed_chain"] = mixed_chain
        plan["saved_profile"] = saved or None
        plan["prelaunch"] = {
            "overall": report["overall"],
            "blockers": report["blockers"],
            "warnings": [c["id"] for c in report["checks"] if c["severity"] == "warning"],
        }
        return game, game_rel, plan

    def launch_plan(self, body: dict) -> dict:
        """只拼计划不执行：模式/区域/降级链每一环的命令或跳过原因。"""
        return self._build_launch(body)[2]

    def launch(self, body: dict) -> dict:
        """按降级链真启动。工具非零退出自动降级下一环；全灭如实报，
        附系统区域提示（只提示不自动改）。成功方案记进每游戏记忆。"""
        with self._switch_lock:
            game, game_rel, plan = self._build_launch(body)
            db_path = self.ws.db_path
        wait = body.get("wait_seconds", 1.0)
        if not isinstance(wait, (int, float)) or isinstance(wait, bool) or not 0 <= wait <= 10:
            raise _bad("invalid_wait_seconds", "wait_seconds 是 0–10 的数字")
        started_at = playtime.timestamp()

        def track(proc: subprocess.Popen) -> None:
            try:
                playtime.watch(db_path, game_rel, proc, started_at=started_at)
            except (sqlite3.Error, OSError, RuntimeError) as e:
                # 游戏已经启动，不要让记账失败诱导用户再启动一次。
                print(f"gg-agent: 本次游玩未能记账（{e}）", file=sys.stderr, flush=True)

        result = execute_plan(
            plan, cwd=str(game), wait_seconds=float(wait), on_direct_running=track
        )
        with db.connect(db_path) as conn:
            if result["launched"]:
                record_launch_outcome(conn, game_rel, result["tool"], "success")
                conn.execute(
                    "UPDATE installed_games SET last_played=datetime('now') WHERE path=?",
                    (str(game),),
                )
                conn.commit()
            elif result["tried"]:
                record_launch_outcome(conn, game_rel, result["tried"][-1]["tool"], "failure")
        publish_event(
            "launch", {"game": game_rel, "launched": result["launched"], "tool": result["tool"]}
        )
        return {**plan, "result": result}

    def launch_profile_get(self, query: dict) -> dict:
        game = self.zone_path(
            (query.get("game") or [None])[0], ("games", "extracted"), field="game", kind="dir"
        )
        return {"game": self.rel(game), "profile": self._saved_launch_profile(self.rel(game))}

    def launch_profile_save(self, body: dict) -> dict:
        game = self.zone_path(body.get("game"), ("games", "extracted"), field="game", kind="dir")
        fields = {k: v for k, v in body.items() if k != "game"}
        try:
            with db.connect(self.ws.db_path) as conn:
                profile = save_launch_profile(conn, self.rel(game), fields)
        except ValueError as e:
            raise _bad("invalid_launch_profile", str(e)) from e
        return {"game": self.rel(game), "profile": profile}

    def launch_feedback(self, body: dict) -> dict:
        """用户回报启动结果：失败分类成人话 + 给出降级下一环的计划。"""
        game_rel_body = body.get("game")
        outcome = body.get("outcome")
        tool = body.get("tool")
        if outcome not in ("success", "failure"):
            raise _bad("invalid_outcome", "outcome 必须是 success/failure")
        if tool is not None and tool not in ("le", "lr", "ntleas", "direct"):
            raise _bad("invalid_tool", "tool 必须是 le/lr/ntleas/direct")
        error_text = body.get("error_text") or ""
        if not isinstance(error_text, str) or len(error_text) > 4096:
            raise _bad("invalid_error_text", "error_text 是不超过 4096 字的字符串")
        game = self.zone_path(game_rel_body, ("games", "extracted"), field="game", kind="dir")
        game_rel = self.rel(game)
        with db.connect(self.ws.db_path) as conn:
            profile = record_launch_outcome(conn, game_rel, tool, outcome)
        out = {"game": game_rel, "profile": profile, "outcome": outcome}
        if outcome == "failure":
            out["classification"] = classify_failure(error_text, body.get("exit_code"))
            if tool and tool != "direct":
                out["next_plan"] = self.launch_plan(
                    {"game": game_rel, "exclude_tools": [tool], "mode": "locale"}
                )
        return out

    # -- 解压 ---------------------------------------------------------------
    def extract_plan(self, body: dict) -> dict:
        archive = self.zone_path(
            body.get("archive"), ("downloads", "extracted"), field="archive", kind="file"
        )
        password = body.get("password") or None
        dest = self.ws.root / "extracted" / archive_stem(archive.name)
        plan = self.scheduler.inspect(archive, password, dest=dest)
        plan["resolved_archive"] = self.rel(plan["resolved_archive"]) or plan["resolved_archive"]
        hints = []
        if plan["needs_password"]:
            # 只报来源不报值（红线7）：GUI 告诉用户"在说明.txt 里找到
            # 一个候选"就够了，密码本身没必要过 HTTP
            found = harvest_passwords(
                archive, share_text=body.get("share_text"), scheduler=self.scheduler
            )
            hints = sorted({c.source for c in found})
        vol = check_volumes(archive)
        return {
            "archive": self.rel(archive),
            "dest": self.rel(dest) or f"extracted/{archive_stem(archive.name)}",
            "dest_exists": dest.exists() and any(dest.iterdir()),
            "volumes": (
                {
                    "base": vol.base,
                    "present": vol.present,
                    "missing": vol.missing,
                    "kind": vol.kind,
                    "suspect_truncated": vol.suspect_truncated,
                }
                if vol
                else None
            ),
            "password_supplied": bool(password),
            "password_hint_sources": hints,
            **plan,
        }

    def repair_volumes(self, body: dict) -> dict:
        """执行用户确认过的分卷改名计划。

        GUI 把计划里的 renames 原样带回来，服务端重算一遍对得上才动
        文件——磁盘在计划之后变过（又下完一卷、用户自己改过名）就
        409 让它重新计划，不拿过期计划改现在的文件。改名只在包所在
        目录内、绝不覆盖，apply 那边两阶段加回滚。
        """
        archive = self.zone_path(
            body.get("archive"), ("downloads", "extracted"), field="archive", kind="file"
        )
        wanted = body.get("renames")
        if not isinstance(wanted, list) or not wanted:
            raise _bad("invalid_repair", "renames 要带计划里的改名清单，空清单没什么可执行的")
        plan = plan_volume_repair(archive)
        current = [(r["from"], r["to"]) for r in (plan.renames if plan else [])]
        asked = [(str(r.get("from")), str(r.get("to"))) for r in wanted if isinstance(r, dict)]
        if sorted(current) != sorted(asked):
            raise ApiError(
                409,
                "repair_plan_stale",
                "磁盘在计划之后变过了，重新计划一次再确认",
                {"volume_repair": plan.as_dict() if plan else None},
            )
        renamed = apply_volume_repair(archive.parent, plan.renames)
        publish_event(
            "extract", {"stage": "volumes_repaired", "archive": archive.name, "renamed": renamed}
        )
        after = plan_volume_repair(archive.parent / renamed[0]["to"]) if renamed else None
        return {
            "renamed": renamed,
            "volume_repair": after.as_dict() if after else None,
            "plan": self.extract_plan(
                {
                    "archive": self.rel(
                        archive.parent / (renamed[0]["to"] if renamed else archive.name)
                    )
                }
            ),
        }

    def verify_volumes_job(self, body: dict) -> dict:
        """逐卷哈希点名（issue #39）：粘贴发布页校验列表，坏/缺/多分别列。

        几十 GB 分卷逐卷算哈希是长任务，进任务表后台跑、SSE 报进度，
        不占同步请求。没贴列表也照常完成任务，结果是 no_checklist
        诊断——明说定位不了，不拿解压报错猜哪卷坏。只读，不动文件。
        """
        archive = self.zone_path(
            body.get("archive"), ("downloads", "extracted"), field="archive", kind="file"
        )
        checklist = body.get("checklist")
        if checklist is None:
            checklist = ""
        if not isinstance(checklist, str):
            raise _bad("invalid_checklist", "checklist 要是粘贴的校验列表文本")
        job = self._new_job("volume-verify", archive.name)

        def work():
            def progress(done: int, total: int, name: str):
                self._update_job(
                    job,
                    progress=(done / total) if total else None,
                    message=f"正在校验 {name}",
                )

            report = verify_checklist(archive, checklist, on_progress=progress)
            return {"archive": self.rel(archive), **report}

        self._run_job(job, work)
        return job

    def _find_password(
        self,
        archive: Path,
        share_text: str | None = None,
        community: bool = False,
        trace: _CommunityTrace | None = None,
    ):
        """没给密码时先翻包的周边文字，再试密码库（含内置字典）。

        文案/注释/readme 里抽到的排前面：它们是冲着这个包写的。
        抽到的不自动入库，只把来源带回去。回 (密码, 来源, 坏记录 id)。
        community 为真时最后再查社区密码库，试过的条目记进 trace。
        """
        harvested = harvest_passwords(archive, share_text=share_text, scheduler=self.scheduler)
        for c in harvested:
            if self.scheduler.test_password(archive, c.value):
                return c.value, c.source, []
        fmt = self.scheduler.inspect(archive)["format"]
        found, source, skipped = self._vault_password(
            archive, fmt, community=community, trace=trace
        )
        return found, (source if found else None), skipped

    def _vault_password(
        self,
        archive: Path,
        fmt: str,
        community: bool = False,
        trace: _CommunityTrace | None = None,
    ) -> tuple[str | None, str | None, list[int]]:
        """没给密码时试密码库（用户库+内置字典）→ 本地字典 → 社区密码库 → 共享密码库。

        来源如实回报：vault / builtin / dict / community / shared-db。后两级
        都要配了端点才查，发出去的只有本地算的指纹（文件与文件名不出网）；
        社区密码库还要界面打开开关（community=True），失败静默跳过（端点
        可能下线，实测 cjtecc 已锁 APP 端）。
        坏记录不再拖死整库：candidates 逐条跳过，这里把计数记进 op_log
        （只记 id，不记任何明文），调用方再把条数带进错误 details，用户
        在 GUI 里看得见「有 N 条读不了」，而不是莫名其妙密码全失效。
        """
        skipped: list[int] = []
        candidates: list[str] = []
        # 本机没有凭证后端时用户库读不了，但内置字典不依赖钥匙串，照样试
        candidates_source = "builtin"
        try:
            with db.connect(self.ws.db_path) as conn:
                vault = self._vault(conn)
                candidates = vault.candidates(archive)
                skipped = list(vault.skipped_ids)
                candidates_source = "vault"
                if skipped:
                    db.log_op(
                        conn,
                        "m2",
                        "password_vault_skipped",
                        target=archive.name,
                        status="failed",
                        detail=f"{len(skipped)} 条密码记录解不开已跳过，id={skipped}",
                    )
        except ApiError:
            candidates = ranked(
                {k: list(v) for k, v in self._builtin.items()}, Path(archive).name.lower()
            )
        except (sqlite3.Error, OSError):
            candidates = []  # 库锁/IO 都只是密码本没候选；真 bug 不吞
        backends = self.scheduler.candidates(fmt)

        def test_fn(path, pwd):
            return any(b.test(path, pwd) for b in backends)

        # 三级懒顺序：上一级命中就不读下一级、更不发网络请求。先把
        # 三级候选全收集再试，会在本地明明能开时也把指纹发给共享库。
        # tried 跨级去重，同一密码不重复验证。
        tried: set[str] = set()
        found = try_passwords(archive, candidates, test_fn)
        if found == "":
            # 无密码就能开（inspect 误判/竞态）：到此为止。继续走字典
            # 会把任意候选误报成密码（未加密 zip 忽略 pwd），走共享库
            # 更会为一个不需要密码的包白白披露指纹。
            return None, None, skipped
        if found:
            return found, candidates_source, skipped
        tried.update(candidates)
        # 本地字典：assets 内置 + 工作区 pwd_dict/*.txt（一行一条，# 注释）。
        # 7z/rar 后端逐条是全量 test，大字典给总预算防挂死（单条耗时
        # 不在预算内）；超预算停试并记 op_log，不假装试完了。
        dict_candidates = [
            p
            for p in dictionary_candidates(
                [default_builtin_path().parent, self.ws.root / "pwd_dict"]
            )
            if p not in tried
        ]
        deadline = time.monotonic() + 300
        found = try_passwords(archive, dict_candidates, test_fn, test_none=False, deadline=deadline)
        if found:
            return found, "dict", skipped
        if dict_candidates and time.monotonic() >= deadline:
            self.ws.log("m2", "password_dict_budget", "", status="failed", target=archive.name)
        tried.update(dict_candidates)
        # 社区密码库：界面打开了开关、前面几级都没中、配了端点才查。只发指纹
        # 哈希的前 4 位，拿回一个桶在本地筛。查到的都试不了才算「库里没有」；
        # 被限速、连不上是「没查成」，记进 trace，让调用方如实说。
        if community:
            endpoint, _origin = community_endpoint()
            if endpoint:
                try:
                    entries = community_lookup(self._archive_md5(archive), endpoint)
                except CommunityRateLimited as e:
                    entries = []
                    if trace is not None:
                        trace.lookup, trace.retry_after = "rate_limited", e.retry_after
                except CommunityError:
                    entries = []
                    if trace is not None:
                        trace.lookup = "unreachable"
                else:
                    if trace is not None:
                        trace.lookup = "miss"
                pairs = [(e.id, e.password) for e in entries if e.password not in tried]
                if trace is not None:
                    trace.tried[str(archive)] = pairs
                found = try_passwords(archive, [pw for _id, pw in pairs], test_fn, test_none=False)
                if found:
                    if trace is not None:
                        trace.hit[str(archive)] = next(i for i, pw in pairs if pw == found)
                    return found, "community", skipped
                tried.update(pw for _id, pw in pairs)
        # 共享密码库指纹查询：本地两级都 miss 且配了端点才算指纹发请求
        endpoints = _shared_db_endpoints()
        if endpoints:
            shared = [p for p in shared_db_candidates(archive, endpoints) if p not in tried]
            found = try_passwords(archive, shared, test_fn, test_none=False)
            if found:
                return found, "shared-db", skipped
        return None, None, skipped

    def _archive_md5(self, archive: Path) -> str:
        """压缩包整个文件的 MD5（社区库客户端拿它当输入，自己再做 SHA-256）。

        大包读一遍要几秒，所以按路径/大小/修改时间缓存——重试同一个包不再
        读一遍。条数封顶，超出丢最旧的。
        """
        stat = archive.stat()
        key = (str(archive), stat.st_size, stat.st_mtime_ns)
        cached = self._hash_cache.get(key)
        if cached is None:
            cached = md5_fingerprint(archive)
            if len(self._hash_cache) >= 32:
                self._hash_cache.pop(next(iter(self._hash_cache)))
            self._hash_cache[key] = cached
        return cached

    def _report_community(self, trace: _CommunityTrace) -> None:
        """把社区库候选的试错结果回报回去：命中的报能用，之前试过的报不能用。

        命中之后的条目没试过，不报。解压成功、失败两条路上都会调一次，
        同一份记录只发一回。后台线程里发，不拖解压任务；没报成也只是少
        一次统计。全部试错的情况更要报：不然库里的坏条目永远下架不了。
        """
        if trace is None or trace.reported or not trace.tried:
            return
        endpoint, _origin = community_endpoint()
        if not endpoint:
            return
        trace.reported = True
        verdicts: list[tuple[int, bool]] = []
        for path, pairs in trace.tried.items():
            hit = trace.hit.get(path)
            for entry_id, _pw in pairs:
                verdicts.append((entry_id, entry_id == hit))
                if entry_id == hit:
                    break
        if not verdicts:
            return

        def send() -> None:
            for entry_id, ok in verdicts:
                community_report(entry_id, ok, endpoint)

        threading.Thread(target=send, daemon=True, name="pwd-library-report").start()

    def _log_share(self, archive: Path, status: str, detail: str) -> None:
        """分享成功/失败记一笔 op_log。只记状态和原因，不记密码（红线7）。"""
        try:
            with db.connect(self.ws.db_path) as conn:
                db.log_op(
                    conn,
                    "m2",
                    "password_shared",
                    target=archive.name,
                    status=status,
                    detail=detail,
                )
        except sqlite3.Error:
            pass  # 记不上账不影响分享本身

    def _password_share_finish(
        self,
        job: dict,
        archive: Path,
        password: str | None,
        source: str | None,
        library: _PwdLibraryFlags,
        trace: _CommunityTrace | None,
    ) -> dict | None:
        """解压成功后收尾：回报社区库、按开关自动分享、留一张短期凭据。

        回写进任务结果的 password_share（里面没有密码）。任何一步失败都
        不影响已经完成的解压。密码来自密码库/字典/社区库的不分享：那些
        另有来路，是不是能公开的口令说不清。
        """
        if trace is not None:
            self._report_community(trace)
        kind = _password_kind(source)
        if password is None or kind is None:
            return None
        share = {"kind": kind, "shared": False, "auto": False, "offer": True, "reason": None}
        endpoint, _origin = community_endpoint()
        if not library.enabled:
            share["reason"] = "library_off"
        elif kind == "typed" and not library.share_typed:
            share["reason"] = "typed_off"
        elif not endpoint:
            share["reason"] = "no_endpoint"
        else:
            share["auto"] = True
            try:
                community_upload(self._archive_md5(archive), password, endpoint)
            except CommunityError as e:
                share["reason"] = f"failed:{e.detail}"
                self._log_share(archive, "failed", f"auto kind={kind} {e.detail}")
            else:
                share["shared"] = True
                self._log_share(archive, "ok", f"auto kind={kind}")
        # 分享成功后结果卡不再显示操作按钮，不论本机有没有钥匙串都不留密码。
        share["offer"] = not share["shared"]
        if share["offer"]:
            with self._lock:
                self._pwd_offers[job["id"]] = {
                    "archive": self.rel(archive),
                    "password": password,
                    "remembered": False,
                    "expires": time.monotonic() + PWD_OFFER_TTL_SECONDS,
                }
        self._prune_pwd_offers()
        return share

    def _prune_pwd_offers(self) -> None:
        with self._lock:
            now = time.monotonic()
            for job_id, offer in list(self._pwd_offers.items()):
                if offer["expires"] <= now:
                    self._pwd_offers.pop(job_id, None)

    def _pwd_offer(self, job_id: str) -> dict:
        with self._lock:
            offer = self._pwd_offers.get(job_id)
            if offer is None or offer["expires"] <= time.monotonic():
                self._pwd_offers.pop(job_id, None)
                raise ApiError(409, "no_offer", PWD_OFFER_EXPIRED_MESSAGE)
            return offer

    def share_job_password(self, job_id: str) -> dict:
        """POST /api/jobs/<id>/share-password：把这次解压用的密码分享到社区密码库。

        密码取自解压成功时留下的短期凭据，界面只发指令、拿不到明文。能走到
        这里的密码一定解开过这个包（解压失败了不留凭据）。
        """
        self.job(job_id)  # 任务不存在回 404
        offer = self._pwd_offer(job_id)
        password = offer.get("password")
        if password is None:
            raise ApiError(409, "already_shared", "这个密码已经分享到社区密码库了")
        endpoint, _origin = community_endpoint()
        if not endpoint:
            raise ApiError(503, "not_configured", "社区密码库还没配置端点，分享不了")
        if in_cooldown(endpoint):
            # 端点还在冷静期里，发了也是白等一个超时：直接告诉用户等多久
            raise ApiError(
                503,
                "cooldown",
                f"社区密码库刚才连不上，{COOLDOWN_SECONDS // 60} 分钟内不再重试",
            )
        archive = self.ws.root / offer["archive"]
        if not archive.is_file() or not archive.resolve().is_relative_to(self.ws.root):
            raise ApiError(409, "archive_gone", "压缩包已经不在了，算不出指纹，分享不了")
        try:
            result = community_upload(self._archive_md5(archive), password, endpoint)
        except CommunityRateLimited as e:
            wait = f"约 {e.retry_after} 秒后" if e.retry_after else "过一会儿"
            raise ApiError(502, "share_failed", f"社区密码库限速了，{wait}再试") from None
        except CommunityError as e:
            raise ApiError(
                502, "share_failed", f"社区密码库没收下：{_community_failure_text(e)}"
            ) from None
        # 仅保留重复点击时需要的状态，立即释放明文引用。
        offer.pop("password", None)
        self._log_share(archive, "ok", "manual")
        return {"shared": True, "entry_id": result.entry_id}

    def remember_job_password(self, job_id: str) -> dict:
        """POST /api/jobs/<id>/remember-password：把这次解压用的密码存进本机密码库。

        站点模式先填压缩包名（不含扩展名）：以后同名的包排在前面试；别的
        包照样会轮到它（没命中的模式排在后面试）。想按站点匹配，去密码库
        里另行添加。
        """
        self.job(job_id)  # 任务不存在回 404
        offer = self._pwd_offer(job_id)
        if offer["remembered"]:
            raise ApiError(409, "already_remembered", "这个密码已经在本机密码库里了")
        password = offer.get("password")
        if password is None:
            raise ApiError(409, "no_offer", "密码分享后已清除，无法再从这次任务存入本机")
        archive_name = Path(offer["archive"]).name
        stem = archive_name.split(".")[0] or archive_name
        site_pattern = "".join(c if ord(c) >= 32 else "_" for c in stem).strip()[:200] or "archive"
        with db.connect(self.ws.db_path) as conn:
            vault = self._vault(conn)  # 没有凭证后端 → 503，绝不降级明文
            try:
                entry_id = vault.add_user_password(
                    site_pattern, password, "解压成功后从结果卡片记住"
                )
            except CryptoUnavailable as e:
                raise ApiError(503, "crypto_unavailable", str(e)) from e
            # 和手动添加一样：审计只记 id，不记站点模式和密码
            db.log_op(
                conn, "m2", "password_add", target=f"pwd_entries#{entry_id}", status="success"
            )
        publish_event("passwords", {"stage": "added", "id": entry_id})
        offer["remembered"] = True
        return {"entry_id": entry_id, "site_pattern": site_pattern}

    def extract_job(self, body: dict, retry_of: str | None = None) -> dict:
        archive = self.zone_path(
            body.get("archive"), ("downloads", "extracted"), field="archive", kind="file"
        )
        password = body.get("password") or None
        plan = self.extract_plan({**body, "archive": self.rel(archive)})
        recover = bool(body.get("recover"))
        if plan["volumes"] and plan["volumes"]["missing"]:
            raise _bad(
                "volumes_missing",
                f"分卷不完整：缺 {plan['volumes']['missing']}，补齐再解",
                {
                    "volumes": plan["volumes"],
                    "volume_repair": plan.get("volume_repair"),
                    "diagnosis": plan.get("diagnosis"),
                },
            )
        # 损坏包默认拒绝，调用方明确 recover=True 才逐文件救援：
        # 残缺的游戏不该在用户没点头时落进目标目录
        if plan["degraded"] and not (recover and (plan.get("diagnosis") or {}).get("recoverable")):
            d = plan.get("diagnosis") or {}
            raise _bad(
                d.get("code") or "archive_unsupported",
                plan["degraded"],
                {"format": plan["format"], "diagnosis": plan.get("diagnosis")},
            )
        if plan["safety_error"]:
            raise _bad("safety_blocked", plan["safety_error"], {"diagnosis": plan.get("diagnosis")})
        if (plan.get("diagnosis") or {}).get("code") == "disk_full":
            raise _bad("disk_full", plan["diagnosis"]["message"], {"diagnosis": plan["diagnosis"]})
        if plan["dest_exists"] and not retry_of:
            raise ApiError(
                409,
                "extracted_exists",
                f"{plan['dest']} 已有内容。先清理或部署它，不往里叠解（会互相覆盖）",
            )
        if plan["password_rejected"]:
            raise _bad("password_required", "密码错误，清单都读不了（头部加密）")
        password_source = "user" if password else None
        skipped: list[int] = []
        # 社区密码库：界面开着（pwd_library=true）才查、才自动分享。别的调用方
        # （Agent/MCP、CLI）不带这个标记，一律不联网。
        library = _PwdLibraryFlags(
            enabled=body.get("pwd_library") is True,
            share_typed=body.get("share_typed_password") is True,
        )
        community_trace = _CommunityTrace() if library.enabled else None
        if plan["needs_password"]:
            if not password:
                password, password_source, skipped = self._find_password(
                    archive,
                    body.get("share_text"),
                    community=library.enabled,
                    trace=community_trace,
                )
            if not password:
                # 社区库给的候选全试错了：先把「不能用」报回去，再说要密码
                self._report_community(community_trace)
                note = community_trace.lookup_note() if community_trace is not None else ""
                community = (
                    community_trace.lookup_details() if community_trace is not None else None
                )
                # 社区库没查成就不能说「都翻过了」：翻过的是本机这几处
                where = "本机密码库" if note else "密码库"
                looked = f"分享文案、包注释、说明文件和{where}我都翻过，没有能开的。{note}"
                raise _bad(
                    "password_required",
                    f"这个包加密了。{looked}把密码加进密码库再试，或这次先填在解压表单里"
                    if not body.get("password")
                    else "密码错误或缺失，清单都读不了（头部加密）",
                    {
                        "vault_unreadable": len(skipped),
                        "vault_unreadable_ids": skipped,
                        "hint": "add_password",
                        **({"community": community} if community else {}),
                    },
                )
        deploy_as = body.get("deploy_as") or None
        if deploy_as is not None and (not isinstance(deploy_as, str) or not deploy_as.strip()):
            raise _bad("invalid_game_name", "deploy_as 要么不给，要么是非空游戏名")
        # 重试时上次的残产物先移隔离区（可复原、零真删），不然
        # password_required 重试会被 extracted_exists 挡死。只动
        # extracted/<包名> 这一个确定目录，且在全部同步校验之后。
        dest_dir = self.ws.root / "extracted" / archive_stem(archive.name)
        quarantined_previous = None
        if retry_of and dest_dir.is_dir() and any(dest_dir.iterdir()):
            quarantined_previous = self.rel(
                recycle(dest_dir, self.ws.root / ".quarantine").location
            )
        job = self._new_job(
            "extract",
            archive.name,
            params={
                "archive": self.rel(archive),
                "deploy_as": deploy_as,
                "recover": recover,
            },
            retry_of=retry_of,
        )
        should_cancel = self._should_cancel(job)

        def work():
            if not archive.is_relative_to(self.ws.root):
                raise ApiError(
                    409, "workspace_changed", "工作区已切换，这个解压任务属于旧工作区，未执行"
                )

            def progress(evt: dict):
                self._update_job(
                    job,
                    message=f"{evt.get('stage')}: {evt.get('archive', '')}"
                    f"（第 {evt.get('depth', 1)} 层）",
                )
                publish_event("extract", {"job_id": job["id"], **evt})

            def password_for(path):
                # 内层包逐包找：解出来的说明.txt 往往就躺在内层包旁边，
                # 密码多半在那儿。找不到再拿外层密码兜底。
                if Path(path) == archive:
                    return password
                if not self.scheduler.inspect(path)["needs_password"]:
                    return password
                found, _source, _skipped = self._find_password(Path(path))
                return found or password

            check_cancel(should_cancel)
            try:
                result = self.reg.extract_local(
                    str(archive),
                    password_for=password_for,
                    on_progress=progress,
                    recover=recover,
                    should_cancel=should_cancel,
                )
            finally:
                # 任务跑起来才失败的（内层包要密码、被取消……）也得把试错结果报回去
                self._report_community(community_trace)
            out = {
                "archive": self.rel(archive),
                "dest": self.rel(result["dest"]),
                "files": [self.rel(f) or f for f in result["files"]],
                "layers": result["layers"],
                "reports": result["reports"],
                "details": result.get("details", []),
                "failures": result.get("failures", []),
                "operation_id": result["operation_id"],
                "password_source": password_source,
                "deployed": None,
                "quarantined_previous_dest": quarantined_previous,
            }
            if not result.get("ok", bool(result["files"])):
                # 解不开/空文件如实失败，绝不报 done：BCJ2 包没外部
                # 7-Zip 时清单列得出、内容解不出，以前 job=done、
                # files=[]，带 deploy_as 还误报 dest 不存在。诊断
                # （人话原因+下一步）进 error，GUI 直接能显示；
                # 已解出的部分文件留在 dest，不部署、不真删。
                failures = result.get("failures") or []
                first = failures[0] if failures else {}
                diagnosis = first.get("diagnosis") or {}
                if failures:
                    code = diagnosis.get("code") or "extract_failed"
                    message = first.get("degraded") or "解压失败"
                else:
                    code = "extract_empty"
                    message = (
                        "包解开了，但里面没有文件，没什么可入库的。"
                        "确认下的是完整游戏包，或换个源重新下载"
                    )
                    diagnosis = {
                        "code": code,
                        "message": "包里没有文件",
                        "suggestion": "确认下的是完整游戏包，或换个源重新下载",
                        "detail": "",
                        "recoverable": False,
                    }
                raise ApiError(
                    422,
                    code,
                    message,
                    {
                        "diagnosis": diagnosis,
                        "failures": failures,
                        "reports": result["reports"],
                        "details": result.get("details", []),
                        "files": out["files"],
                        "dest": out["dest"],
                        "layers": result["layers"],
                    },
                )
            if deploy_as:
                check_cancel(should_cancel)  # 部署前最后一道：部署后不回滚
                self._update_job(job, message=f"部署到游戏区：{deploy_as}")
                out["deployed"] = self.deploy(
                    {"extracted": out["dest"], "game_name": deploy_as.strip()}
                )
            out["password_share"] = self._password_share_finish(
                job, archive, password, password_source, library, community_trace
            )
            return out

        def on_cancel() -> dict:
            # 暂存残留已由调度器 finally 移入 extracted/.quarantine；
            # 这里处理已移入 dest 的残产物，同样只进隔离区不真删。
            out = {"message": "解压已取消，暂存与残产物已移入隔离区（可复原）"}
            if dest_dir.is_dir() and any(dest_dir.iterdir()):
                out["quarantined_dest"] = self.rel(
                    recycle(dest_dir, self.ws.root / ".quarantine").location
                )
            elif dest_dir.is_dir():
                remove_empty_tree(dest_dir)
            return out

        self._run_job(job, work, on_cancel=on_cancel)
        return job

    # -- 下载 ---------------------------------------------------------------
    def detect_links(self, text: str) -> dict:
        from gg_agent.m1_downloader.telegram import parse_telegram_link

        pan_urls, pwd = parse_share_text(text)
        tg = parse_telegram_link(text)
        direct = [
            u.rstrip(".，。、")
            for u in _URL.findall(text)
            if not _PAN_HOST.search(u) and not re.search(r"(t\.me|telegram\.me)/", u, re.I)
        ]
        # .torrent URL 单独归类（#185），避免被 direct 通道下成种子文件本身
        torrent = [u for u in direct if _TORRENT_URL.match(u)]
        direct = [u for u in direct if u not in torrent]
        local_torrent = _local_torrent_file(text)
        return {
            "pan": [{"url": u, "pwd": pwd} for u in pan_urls],
            "telegram": (
                {"url": tg.url, "kind": tg.kind, "channel": tg.channel, "message_id": tg.message_id}
                if tg
                else None
            ),
            "direct": direct,
            "magnet": _MAGNET.findall(text),
            "torrent": torrent + ([str(local_torrent)] if local_torrent else []),
            "pan_engine_configured": bool(self._pan_cmd),
            "user_notice": USER_NOTICE,
        }

    def _pan_client(self):
        # 引擎进程若已退出（崩溃/被杀/被关），自动丢弃旧实例并重新拉起，
        # 避免一次异常后所有登录/下载请求永远失败直到用户重启应用。
        # 必须加锁：启动时 accounts / engine/tasks 会并发进来，不加锁会同时
        # 拉起两个引擎进程抢同一个数据目录锁，互相把对方顶死。
        with self._pan_lock:
            if self._pan is not None:
                dead = False
                try:
                    dead = self._pan.proc.poll() is not None or getattr(self._pan, "_closed", False)
                except Exception:
                    dead = True
                if dead:
                    with contextlib.suppress(Exception):
                        self._pan.proc.terminate()
                    self._pan = None
            if self._pan is None:
                from gg_agent.m1_downloader.pan_engine import PanEngineClient

                self._pan = PanEngineClient(
                    self._pan_cmd, on_event=lambda msg: publish_event("pan", msg)
                )
            return self._pan

    def close_pan(self) -> None:
        with self._pan_lock:
            if self._pan is not None:
                with contextlib.suppress(Exception):
                    self._pan.close()
                with contextlib.suppress(Exception):
                    if self._pan.proc.poll() is None:
                        self._pan.proc.terminate()
                self._pan = None

    def _pan_svc(self):
        from gg_agent.m1_downloader.openlist_client import OpenListSupervisor
        from gg_agent.pan_service import PanService

        if self._pan_service is None:
            self._pan_service = PanService(
                engine_getter=self._pan_client if self._pan_cmd else None,
                workspace_root=self.ws.root,
                openlist=OpenListSupervisor(),
            )
        self._pan_service.ws_root = self.ws.root
        return self._pan_service

    def _pan_call(self, fn, *args, **kwargs):
        from gg_agent.m1_downloader.openlist_client import OpenListError
        from gg_agent.m1_downloader.pan_engine import PanEngineError
        from gg_agent.m1_downloader.pan_extra import ExtraPanError
        from gg_agent.pan_service import PanServiceError

        try:
            return fn(*args, **kwargs)
        except PanServiceError as e:
            raise ApiError(e.status, e.code, str(e), e.details) from e
        except OpenListError as e:
            raise ApiError(502, "pan_engine_error", f"OpenList 通道错误：{e}") from e
        except ExtraPanError as e:
            raise ApiError(502, "pan_engine_error", str(e)) from e
        except PanEngineError as e:
            raise ApiError(502, "pan_engine_error", str(e)) from e

    def pan_providers(self) -> dict:
        """网盘清单：每家带真实登录模式、表单 schema 与能力位。"""
        return self._pan_call(self._pan_svc().providers, bool(self._pan_cmd))

    def pan_accounts(self, query: dict) -> dict:
        refresh = str((query.get("refresh") or ["0"])[0]) == "1"
        return self._pan_call(self._pan_svc().accounts, bool(self._pan_cmd), refresh)

    def qr_start(self, provider: str) -> dict:
        """扫码/OAuth 出码（引擎网盘 + 115 官方扫码）。"""
        if provider not in QR_PROVIDERS:
            raise _bad(
                "provider_not_qr",
                f"{provider} 不走扫码登录：免登录的贴链接直接下，"
                "其余用 Cookie/Token 或账号密码登录。",
            )
        if not self._pan_cmd and provider != "115":
            raise ApiError(
                501,
                "pan_engine_not_configured",
                "未配置 pan-engine（GG_AGENT_PAN_ENGINE），扫码登录不可用。",
            )
        return self._pan_call(self._pan_svc().qr_start, provider)

    def qr_poll(self, provider: str, qr_id: str) -> dict:
        """查一次扫码结果：state 是 waiting/scanned/confirmed/expired/rejected。"""
        if (
            not provider
            or not qr_id
            or len(provider) > 64
            or len(qr_id) > 256
            or any(ord(c) < 32 for c in provider + qr_id)
        ):
            raise _bad("invalid_qr", "provider 和 qr_id 都要带")
        if not self._pan_cmd and provider != "115":
            raise ApiError(
                501,
                "pan_engine_not_configured",
                "未配置 pan-engine（GG_AGENT_PAN_ENGINE），扫码登录不可用。",
            )
        return self._pan_call(self._pan_svc().qr_poll, provider, qr_id)

    def pan_login_token(self, body: dict) -> dict:
        return self._pan_call(
            self._pan_svc().login_token,
            str(body.get("provider") or ""),
            str(body.get("token") or ""),
        )

    def pan_login_form(self, body: dict) -> dict:
        fields = body.get("fields") if isinstance(body.get("fields"), dict) else body
        return self._pan_call(self._pan_svc().login_form, str(body.get("provider") or ""), fields)

    def pan_web_login_start(self, body: dict) -> dict:
        return self._pan_call(
            self._pan_svc().web_login_start,
            str(body.get("provider") or ""),
            str(body.get("clientId") or body.get("client_id") or ""),
            str(body.get("clientSecret") or body.get("client_secret") or ""),
        )

    def pan_web_login_poll(self, session: str) -> dict:
        return self._pan_call(self._pan_svc().web_login_poll, str(session or ""))

    def pan_web_login_cancel(self, session: str) -> dict:
        return self._pan_call(self._pan_svc().web_login_cancel, str(session or ""))

    def pan_logout(self, body: dict) -> dict:
        return self._pan_call(self._pan_svc().logout, str(body.get("provider") or ""))

    def pan_open_external(self, body: dict) -> dict:
        return self._pan_call(self._pan_svc().open_external, str(body.get("url") or ""))

    def pan_share_open(self, body: dict) -> dict:
        return self._pan_call(
            self._pan_svc().share_open,
            str(body.get("text") or ""),
            str(body.get("pwd") or body.get("password") or ""),
        )

    def pan_share_list_dir(self, body: dict) -> dict:
        return self._pan_call(
            self._pan_svc().share_list_dir,
            str(body.get("sessionKey") or body.get("session_key") or ""),
            str(body.get("dirId") or body.get("dir_id") or ""),
            str(body.get("name") or ""),
        )

    def pan_share_save(self, body: dict) -> dict:
        entries = body.get("entries") if isinstance(body.get("entries"), list) else []
        return self._pan_call(
            self._pan_svc().share_save,
            str(body.get("sessionKey") or body.get("session_key") or ""),
            entries,
            str(body.get("targetDir") or body.get("target_dir") or "/GG-Agent转存"),
        )

    def pan_engine_tasks(self) -> dict:
        return self._pan_call(self._pan_svc().engine_tasks)

    def pan_drive_list(self, query: dict) -> dict:
        provider = str((query.get("provider") or [""])[0])
        path = str((query.get("path") or [""])[0])
        refresh = str((query.get("refresh") or ["0"])[0]) == "1"
        return self._pan_call(self._pan_svc().drive_list, provider, path, refresh)

    def pan_tg(self, body: dict) -> dict:
        return self._pan_call(self._pan_svc().tg, body)

    def pan_share_download(self, body: dict) -> dict:
        from gg_agent.pan_service import PanServiceError

        svc = self._pan_svc()
        key = str(body.get("sessionKey") or body.get("session_key") or "")
        entries = body.get("entries") if isinstance(body.get("entries"), list) else []
        expected = body.get("expected_sha256") or None
        try:
            s = svc._get_session(key)
        except PanServiceError as e:
            raise ApiError(e.status, e.code, str(e), e.details) from e

        route = s.get("route")
        if route == "engine":
            return {
                "route": "engine",
                **self._pan_call(svc.submit_engine_download, key, entries),
            }
        if route == "direct":
            url = str(s.get("directUrl") or "")
            if not url:
                raise _bad("invalid_link", "直链分享会话缺少地址")
            return {
                "route": "direct",
                "job": self.download_job({"text": url, "expected_sha256": expected}),
            }
        if route in ("openlist", "aliyun", "uc"):
            if not entries:
                raise _bad("invalid_items", "请先勾选要下载的文件")
            job = self._new_job("download", f"分享下载 {len(entries)} 项", params={"route": route})
            should_cancel = self._should_cancel(job)

            def work():
                last = [0.0]

                def progress(done, total):
                    now = time.time()
                    if now - last[0] < 0.25 and done != total:
                        return
                    last[0] = now
                    self._update_job(
                        job,
                        progress=(done / total) if total else None,
                        message=f"已下 {done} 字节" + (f" / {total}" if total else ""),
                    )

                if route == "openlist":
                    mount = str(s.get("mount") or "")
                    rels = [
                        str(e.get("relPath") or e.get("path") or e.get("name") or "")
                        for e in entries
                    ]
                    rels = [r for r in rels if r]
                    files = self._pan_call(
                        svc.download_openlist_batch,
                        mount,
                        rels,
                        f"{s.get('provider', 'pan')}_{s.get('title', '分享')[:24]}",
                        on_progress=progress,
                        should_cancel=should_cancel,
                    )
                elif route == "uc":
                    files = self._pan_call(
                        svc.uc_download_batch,
                        key,
                        entries,
                        on_progress=progress,
                        should_cancel=should_cancel,
                    )
                else:
                    files = self._pan_call(
                        svc.aliyun_download_batch,
                        key,
                        entries,
                        on_progress=progress,
                        should_cancel=should_cancel,
                    )
                return {
                    "route": route,
                    "files": [self.rel(Path(f)) for f in files],
                    "count": len(files),
                }

            self._run_job(job, work)
            return {"route": route, "job": job}
        raise _bad("invalid_link", "该分享暂不支持直接下载，请先转存或使用浏览器打开")

    def pan_drive_download(self, body: dict) -> dict:
        provider = str(body.get("provider") or "")
        entries = body.get("entries") if isinstance(body.get("entries"), list) else []
        files = [e for e in entries if not e.get("isDir")]
        if not files:
            raise _bad("invalid_items", "请勾选要下载的文件（文件夹可先进入后再勾选）")
        svc = self._pan_svc()
        mount = f"/__pan__/{provider}"
        rels = [str(e.get("path") or e.get("name") or "") for e in files]
        job = self._new_job("download", f"网盘文件下载 {len(files)} 项", params={"route": "drive"})

        should_cancel = self._should_cancel(job)

        def work():
            last = [0.0]

            def progress(done, total):
                now = time.time()
                if now - last[0] < 0.25 and done != total:
                    return
                last[0] = now
                self._update_job(job, progress=(done / total) if total else None)

            paths = self._pan_call(
                svc.download_openlist_batch,
                mount,
                rels,
                f"{provider}_网盘文件",
                on_progress=progress,
                should_cancel=should_cancel,
            )
            return {
                "route": "drive",
                "files": [self.rel(Path(f)) for f in paths],
                "count": len(paths),
            }

        self._run_job(job, work)
        return {"route": "drive", "job": job}

    def qr_status(self) -> dict:
        """验证码挂起列表（pendingCaptchas）：下载途中网盘要验证码时用。
        这不是扫码登录进度——二维码 id 不会出现在这里，进度问 qr_poll。"""
        if not self._pan_cmd:
            raise ApiError(
                501,
                "pan_engine_not_configured",
                "未配置 pan-engine（GG_AGENT_PAN_ENGINE），验证码查询不可用。",
            )
        from gg_agent.m1_downloader.pan_engine import PanEngineError

        try:
            caps = self._pan_client().pending_captchas()
        except PanEngineError as e:
            raise ApiError(502, "pan_engine_error", str(e)) from e
        entries = caps if isinstance(caps, list) else caps.get("captchas", caps.get("entries", []))
        return {"pending": entries}

    def download_job(self, body: dict, retry_of: str | None = None) -> dict:
        text = body.get("text") or body.get("url") or ""
        if not isinstance(text, str) or not text.strip():
            raise _bad("invalid_link", "把直链或分享文案放在 text 里")
        expected = body.get("expected_sha256") or None
        if expected and not re.fullmatch(r"[0-9a-fA-F]{64}", str(expected)):
            raise _bad("invalid_sha256", "expected_sha256 必须是 64 位十六进制")
        found = self.detect_links(text)
        if found.get("telegram"):
            return self._telegram_job(text, retry_of=retry_of)
        if found.get("magnet"):
            return self._bt_job(found["magnet"][0], route="magnet", retry_of=retry_of)
        if found.get("torrent"):
            # .torrent URL / 本地 .torrent 路径走 BT 通道（#185），
            # 不能混进 direct 把种子文件本身下下来
            return self._bt_job(found["torrent"][0], route="torrent", retry_of=retry_of)
        if found["pan"] and not found["direct"]:
            # pan-engine 原生支持的 5 家走引擎队列；其余网盘（阿里/UC/天翼/115/GDrive/Dropbox 等）
            # 不能被引擎误判报 pan_no_share，交给统一网盘服务解析下载。
            native_engine = re.search(
                r"(pan\.quark\.cn|pan\.baidu\.com|123pan\.com|123865\.com|123912\.com|mega\.nz|mega\.co\.nz|mypikpak\.com|pikpak\.com)",
                text,
                re.I,
            )
            if native_engine:
                if not self._pan_cmd:
                    raise ApiError(
                        501,
                        "pan_engine_not_configured",
                        "识别到网盘链接，但这台机器没配置 pan-engine（GG_AGENT_PAN_ENGINE）。"
                        "不假装入队：配置引擎后重试，或手动下到 downloads 区再解压。",
                        {"pan": found["pan"]},
                    )
                return self._pan_job(text, retry_of=retry_of)
            return self._smart_pan_job(text, retry_of=retry_of)
        # GDrive / Dropbox 公开分享等可能不在 _PAN_HOST 或已归 direct：优先检查是否为特殊分享直链
        if found.get("direct") and not found.get("magnet"):
            from gg_agent.m1_downloader.pan_extra import public_direct_urls

            special = public_direct_urls(text)
            if special and re.search(r"(drive\.google\.com|dropbox\.com)", text, re.I):
                return self.download_job(
                    {"text": special[0], "expected_sha256": expected}, retry_of=retry_of
                )
        if not found["direct"]:
            raise _bad("no_link_found", "没识别到链接：贴磁力、直链或网盘分享链接再点下载")
        url = found["direct"][0]
        # 重试复用原 dest/.part 和原 download_tasks 行（续传接着下）；
        # _dest_rel/_task_id 只在 retry_of 时认，HTTP 直传不生效，
        # 免得外部调用方指定落点或劫持别人的任务行。
        dest = None
        task_id = None
        if retry_of and body.get("_dest_rel"):
            dest = self.zone_path(body["_dest_rel"], ("downloads",), field="dest")
            if dest.parent != (self.ws.root / "downloads").resolve():
                raise _bad("invalid_path", "重试落点必须是 downloads 区顶层文件")
        if dest is None:
            name = safe_filename(url)
            dest = self.ws.root / "downloads" / name
            n = 1
            while dest.exists():  # 不静默覆盖已下的包；.part 续传不受影响
                dest = self.ws.root / "downloads" / f"{Path(name).stem}-{n}{Path(name).suffix}"
                n += 1
        with db.connect(self.ws.db_path) as conn:
            queue = TaskQueue(conn)
            if retry_of and body.get("_task_id"):
                with contextlib.suppress(Exception):
                    row = queue.get(str(body["_task_id"]))
                    if row["status"] in ("failed", "cancelled"):
                        queue.transition(row["id"], "queued")
                        task_id = row["id"]
            if task_id is None:
                task_id = queue.add(url, str(dest), provider="direct")
        job = self._new_job(
            "download",
            dest.name,
            params={
                "route": "direct",
                "url": url,
                "expected_sha256": expected,
                "dest": self.rel(dest),
                "task_id": task_id,
            },
            retry_of=retry_of,
        )
        should_cancel = self._should_cancel(job)

        def work():
            if not dest.is_relative_to(self.ws.root):
                raise ApiError(
                    409, "workspace_changed", "工作区已切换，这个下载任务属于旧工作区，未执行"
                )

            def transition(status, detail=""):
                with db.connect(self.ws.db_path) as conn:
                    TaskQueue(conn).transition(task_id, status, detail)

            check_cancel(should_cancel)
            transition("downloading")
            try:
                health = health_check(url)
                check_cancel(should_cancel)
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

                path = download_url(
                    url,
                    dest,
                    expected_sha256=expected,
                    on_progress=progress,
                    should_cancel=should_cancel,
                )
            except JobCancelled:
                raise  # 任务行由 on_cancel 记 cancelled，.part 保留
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

        def on_cancel() -> dict:
            part = dest.with_name(dest.name + ".part")
            with contextlib.suppress(Exception), db.connect(self.ws.db_path) as conn:
                TaskQueue(conn).transition(task_id, "cancelled")
            return {
                "message": "下载已取消，.part 保留，重试可续传",
                "route": "direct",
                "task_id": task_id,
                "part": self.rel(part) if part.exists() else None,
                "part_size": part.stat().st_size if part.exists() else 0,
            }

        self._run_job(job, work, on_cancel=on_cancel)
        return {**job, "task_id": task_id}

    def _bt_job(self, source: str, route: str, retry_of: str | None = None) -> dict:
        """磁力/种子直下（#124/#185）：贴链接点下载，aria2 BT 通道。

        链接（magnet / .torrent URL / 本地 .torrent 路径）不是凭证，落进
        params 供取消后重试；密码/提取码红线不涉及。magnet 的元数据与
        内容两个 gid 阶段合并为同一个任务（followedBy 由 aria2_client
        跟进），进度消息如实区分，元数据字节数不冒充内容进度。
        """
        if not aria2_available():
            # BT 没有标准库回退路径，装了才接；不假装入队
            raise ApiError(
                501,
                "aria2_not_configured",
                "这台机器没装 aria2c，磁力/种子下载不可用。装好 aria2c 后重试，"
                "或把文件手动放进 downloads 区再解压。",
            )
        label = "磁力下载" if route == "magnet" else "种子下载"
        job = self._new_job(
            "download", label, params={"route": route, "source": source}, retry_of=retry_of
        )
        should_cancel = self._should_cancel(job)

        def work():
            last = [0.0]
            # magnet：先元数据后内容；.torrent 直接是内容。元数据字节
            # （几十 KB）不算内容进度，进度条只在内容阶段走。
            phase_now = ["metadata" if route == "magnet" else "content"]

            def progress(done, total):
                if phase_now[0] == "metadata":
                    return
                # 与直链同节流：0.2s 一刷；done==total 那下必刷
                now = time.time()
                if now - last[0] < 0.2 and done != total:
                    return
                last[0] = now
                self._update_job(
                    job,
                    progress=(done / total) if total else None,
                    message=f"已下 {done} 字节" + (f" / {total}" if total else "（总长未知）"),
                )

            def phase(name):
                phase_now[0] = name
                message = (
                    "正在获取种子元数据（从 peers 换取 .torrent 信息，可能要等一会）…"
                    if name == "metadata"
                    else "元数据就绪，开始下载内容"
                )
                self._update_job(job, message=message, progress=None)

            check_cancel(should_cancel)
            files = download_torrent(
                source,
                self.ws.root / "downloads",
                on_progress=progress,
                on_phase=phase,
                should_cancel=should_cancel,
            )
            return {
                "route": route,
                "files": [self.rel(f) for f in files],
                "detail": "下载完成，文件在 downloads 区",
            }

        self._run_job(
            job,
            work,
            on_cancel=lambda: {
                "route": route,
                "message": "任务已取消，已下内容保留在下载区；可点重试再次提交。",
            },
        )
        return job

    def _telegram_job(self, text: str, retry_of: str | None = None) -> dict:
        """Telegram 渠道：公开频道免登录解析直链下载；私有明说需凭证。"""
        from gg_agent.m1_downloader.telegram import parse_telegram_link, resolve_public

        link = parse_telegram_link(text)
        if link is None:
            raise _bad("no_link_found", "没识别到 Telegram 链接")
        if link.kind != "public":
            raise ApiError(
                501,
                "telegram_login_required",
                "私有频道/邀请链接需要先登录 Telegram 账号获取凭证，当前渠道待接。"
                "公开频道贴 t.me/<频道>/<消息号> 可免登录直接下。",
            )
        try:
            found = resolve_public(link)
        except RuntimeError as e:
            raise ApiError(502, "telegram_resolve_failed", str(e)) from e
        return self.download_job({"text": found["url"]}, retry_of=retry_of)

    def _smart_pan_job(self, text: str, retry_of: str | None = None) -> dict:
        """非引擎分享链接一键下载：先解析出文件列表，再按来源路由提交下载。

        只自动下载文件（目录型分享请在前端「解析分享」里预览勾选，避免误下一整包大文件）。
        """
        svc = self._pan_svc()
        res = self._pan_call(svc.share_open, text, "")
        if res.get("needPassword"):
            raise ApiError(
                422,
                "invalid_password",
                "该分享需要提取码，请在「解析分享」输入框填入提取码后点解析下载",
            )
        if res.get("needLogin") or not res.get("canDownload"):
            raise ApiError(
                409,
                "invalid_config",
                res.get("downloadNote") or "该网盘分享需要先登录对应账号后才能下载",
            )
        entries = [e for e in (res.get("entries") or []) if not e.get("isDir")]
        if not entries:
            raise _bad(
                "no_link_found",
                "分享根目录里没有可直接下载的文件（如只有文件夹请点「解析分享」进去选）",
            )
        return self.pan_share_download({"sessionKey": res["sessionKey"], "entries": entries}).get(
            "job", {"route": res.get("route"), "status": "submitted"}
        )

    def _pan_job(self, text: str, retry_of: str | None = None) -> dict:
        # 分享文案含提取码，不落库（红线7）：params 只记路线，
        # 重试时 retry_job 要求重新贴 text。
        job = self._new_job(
            "download", "网盘任务", params={"route": "pan-engine"}, retry_of=retry_of
        )
        should_cancel = self._should_cancel(job)

        def work():
            check_cancel(should_cancel)
            client = self._pan_client()
            shares = client.detect(text)
            if not shares:
                raise _bad("pan_no_share", "pan-engine 没识别到分享（链接可能过期）")
            check_cancel(should_cancel)  # 提交引擎前最后一道；提交后无法召回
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

        self._run_job(
            job,
            work,
            on_cancel=lambda: {"message": "网盘任务已取消（尚未提交引擎）"},
        )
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
                raise _bad(
                    "invalid_paths",
                    "paths 要么不给（中间文件，源包默认不含），要么是非空列表（勾选才含源包）",
                )
            absolute = []
            for p in paths:
                resolved = self.zone_path(p, ("downloads", "extracted"), field="paths", kind="file")
                if any(
                    part.startswith(".")
                    for part in resolved.relative_to(self.ws.root.resolve()).parts[1:]
                ):
                    raise _bad("invalid_paths", "隔离区/隐藏路径不在清理面内")
                absolute.append(str(resolved))
        plan = self.reg.cleanup_plan(absolute)
        self._store_plan(self._cleanup_plans, plan["plan_id"], plan)
        excluded = plan.get("excluded_source_archives", [])
        return {
            "plan_id": plan["plan_id"],
            "items": [{**i, "path": self.rel(i["path"])} for i in plan["items"]],
            "total_bytes": sum(i["size"] for i in plan["items"]),
            # 默认计划扣下的源包如实回报；想清必须显式勾选 paths 再生成计划。
            "excluded_source_archives": [{**i, "path": self.rel(i["path"])} for i in excluded],
            "excluded_source_archive_bytes": sum(i["size"] for i in excluded),
            "detail": (
                "执行是移入隔离区（可复原），不是真删；游戏区和存档不在清理面内；"
                "源包默认不进计划，显式勾选才含"
            ),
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

    # -- #179 写操作确认门（与 MCP 同一套计划+token）----------------------
    def action_plan(self, body: dict) -> dict:
        action = body.get("action")
        params = body.get("params") if isinstance(body.get("params"), dict) else {}
        if not isinstance(action, str):
            raise _bad("invalid_action", "action 必须是字符串")
        try:
            plan = self.reg.action_plan(action, params)
        except ValueError as e:
            raise _bad("invalid_action_plan", str(e)) from e
        self._store_plan(self._action_plans, plan["plan_id"], plan)
        # 计划卡不含 token；token 只在用户确认后由 confirm 发放。
        return {"plan": plan}

    def action_plans(self) -> dict:
        """待用户确认的写操作计划卡（Agent 经 MCP/API 出的计划）。"""
        now = time.time()
        plans = [
            entry["plan"]
            for entry in self._action_plans.values()
            if not entry["executed"] and now - entry["created_at"] <= PLAN_TTL_SECONDS
        ]
        return {"plans": plans}

    def action_confirm(self, body: dict) -> dict:
        entry = self._get_plan(self._action_plans, body.get("plan_id"), "操作")
        self._require_confirmed(body, entry)
        token = self.reg.issue_confirmation(entry["plan"]["plan_id"])
        return {"plan_id": entry["plan"]["plan_id"], "confirmation_token": token}

    def action_execute(self, body: dict) -> dict:
        entry = self._get_plan(self._action_plans, body.get("plan_id"), "操作")
        if entry["executed"]:
            raise ApiError(409, "plan_already_executed", "这份计划已经执行过了，确认不能重放")
        plan = entry["plan"]
        fn = getattr(self.reg, plan["action"])
        # 分体式两段式（#179）：download/extract/deploy 的执行层不再带
        # plan 参数；token 经统一 _consume_token 校验（跨进程文件仓）后直调。
        exec_map = {
            "download": "download_local",
            "extract": "extract_local",
            "deploy": "deploy_local",
        }
        with self._destructive:
            try:
                if plan["action"] in exec_map:
                    if not self.reg._consume_token(
                        str(body.get("confirmation_token") or ""), plan["plan_id"]
                    ):
                        raise ApiError(
                            403,
                            "confirmation_invalid",
                            "确认 token 无效或已使用：请重新确认后再执行",
                        )
                    result = getattr(self.reg, exec_map[plan["action"]])(**plan["params"])
                else:
                    result = fn(
                        **plan["params"],
                        plan=plan,
                        confirmation_token=str(body.get("confirmation_token") or ""),
                    )
            except ConfirmationRequired as e:
                raise ApiError(403, "confirmation_invalid", str(e)) from e
            entry["executed"] = True
        return {"action": plan["action"], "result": result}

    # -- Agent 计划卡（#179）：界面确认 / 签发码 / 取消 -------------------
    # 状态存工作区 .gg-agent/plans/（文件制），MCP stdio 进程与这里共享；
    # 确认码一次性、绑定计划，Agent 没有界面确认就拿不到。

    def agent_mcp_plans(self) -> dict:
        return {"plans": agent_plans.list_pending(self.ws.root)}

    def agent_mcp_plan_confirm(self, body: dict) -> dict:
        plan_id = body.get("plan_id")
        if not isinstance(plan_id, str) or not plan_id:
            raise _bad("plan_not_found", "plan_id 缺失，无法确认")
        try:
            code = agent_plans.confirm(self.ws.root, plan_id)
        except agent_plans.PlanAlreadyExecuted as e:
            raise ApiError(409, "plan_already_executed", str(e)) from e
        except agent_plans.PlanNotFound as e:
            raise ApiError(404, "plan_not_found", str(e)) from e
        publish_event("mcp_plan", {"stage": "confirmed", "plan_id": plan_id})
        return {"plan_id": plan_id, "confirmation_code": code}

    def agent_mcp_plan_cancel(self, body: dict) -> dict:
        plan_id = body.get("plan_id")
        if not isinstance(plan_id, str) or not plan_id:
            raise _bad("plan_not_found", "plan_id 缺失，无法取消")
        ok = agent_plans.cancel(self.ws.root, plan_id)
        publish_event("mcp_plan", {"stage": "cancelled", "plan_id": plan_id})
        return {"plan_id": plan_id, "cancelled": bool(ok)}

    # -- 隔离区：列表 / 恢复 / 过期清理（issue #59）--------------------------
    # 枚举口径同 storage_report：根目录 .quarantine（清理/卸载）+ 各区
    # <zone>/.quarantine（解压残留）。更深层的 .quarantine（嵌套解压在
    # extracted/<游戏>/ 下留的）存储统计也不计，本切片不枚举、不真删。
    def _quarantine_roots(self) -> tuple[list[tuple[Path, str]], list[str]]:
        roots: list[tuple[Path, str]] = []
        warnings: list[str] = []
        candidates = [(self.ws.root / ".quarantine", ".quarantine")] + [
            (self.ws.root / zone / ".quarantine", zone) for zone in ZONES
        ]
        for qroot, zone in candidates:
            zone_dir = qroot.parent
            if zone != ".quarantine" and (
                zone_dir.is_symlink() or bool(getattr(zone_dir, "is_junction", lambda: False)())
            ):
                warnings.append(f"{zone} 区是符号链接，其隔离区已跳过")
                continue
            roots.append((qroot, zone))
        return roots, warnings

    def _scan_quarantine(self) -> tuple[safety.QuarantineScan, list[tuple[Path, str]]]:
        roots, warnings = self._quarantine_roots()
        scan = safety.scan_quarantine(roots)
        # warnings 里的绝对路径换成工作区相对，GUI 不需要本机全路径
        prefix = str(self.ws.root) + os.sep
        scan.warnings = warnings + [w.replace(prefix, "") for w in scan.warnings]
        return scan, roots

    def _rel_lexical(self, path: str | Path) -> str | None:
        """字面相对路径，不 resolve：链接条目的 resolve 会落到区外，
        但它在隔离区里的字面位置才是 API 该认的 id。"""
        try:
            return Path(os.path.normpath(str(path))).relative_to(self.ws.root).as_posix()
        except ValueError:
            return None

    def _quarantine_entry_dict(self, entry: safety.QuarantineEntry) -> dict:
        original_rel = self.rel(entry.original) if entry.original else None
        original = original_rel or (str(entry.original) if entry.original else None)
        original_exists = bool(entry.original and os.path.lexists(entry.original))
        blocked: str | None = None
        if entry.orphan_meta:
            blocked = "孤儿 .meta（本体已不在），不能恢复"
        elif entry.original is None:
            blocked = "缺少 .meta 原路径记录，不能自动恢复"
        else:
            try:
                safety.validate_restore_target(entry.original, self.ws.root, ZONES)
            except SafetyError as e:
                blocked = str(e)
        return {
            "id": self._rel_lexical(entry.location),
            "path": self._rel_lexical(entry.location),
            "name": entry.original.name if entry.original else entry.location.name,
            "disk_name": entry.location.name,
            "zone": entry.zone,
            "quarantine": self._rel_lexical(entry.quarantine_dir),
            "original": original,
            "original_exists": original_exists,
            "conflict": original_exists and blocked is None,
            "reason": entry.reason,
            "ts": entry.ts,
            "expires_at": entry.ts + safety.QUARANTINE_RETAIN_DAYS * 86400,
            "expired": entry.expired,
            "size": entry.size,
            "meta_size": entry.meta_size,
            "is_dir": entry.is_dir,
            "is_link": entry.is_link,
            "orphan_meta": entry.orphan_meta,
            "restorable": blocked is None,
            "restore_blocked_reason": blocked,
        }

    def quarantine_list(self) -> dict:
        scan, _ = self._scan_quarantine()
        entries = [self._quarantine_entry_dict(e) for e in scan.entries]
        expired = [e for e in scan.entries if e.expired]
        orphan_bytes = sum(e.size for e in scan.orphan_metas)
        return {
            "entries": entries,
            "total_bytes": sum(e.size + e.meta_size for e in scan.entries) + orphan_bytes,
            "expired_count": len(expired),
            "expired_bytes": sum(e.size + e.meta_size for e in expired)
            + sum(e.size for e in scan.orphan_metas if e.expired),
            "orphan_meta": {"count": len(scan.orphan_metas), "bytes": orphan_bytes},
            "retain_days": safety.QUARANTINE_RETAIN_DAYS,
            "warnings": scan.warnings,
            "detail": "超过保留期的条目会被清理；未过期的也可以在隔离区手动删除（真删需二次确认）",
        }

    def _parse_quarantine_path(self, value, *, field: str = "path") -> Path:
        """GUI 传的隔离区相对路径钉死在已知隔离区根内，穿越一律 422。"""
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            raise _bad("invalid_path", f"{field} 必须是非空的隔离区相对路径")
        raw = value.strip().replace("\\", "/")
        if raw.startswith("/") or _DRIVE.match(raw):
            raise _bad("path_outside_workspace", f"{field} 不接受绝对路径，只认隔离区相对路径")
        parts = [p for p in raw.split("/") if p not in ("", ".")]
        if not parts or ".." in parts:
            raise _bad("path_outside_workspace", f"{field} 含路径穿越，拒绝")
        roots, _ = self._quarantine_roots()
        location = self.ws.root.joinpath(*parts)
        try:
            safety.validate_quarantine_location(location, roots)
        except SafetyError as e:
            if "不存在" in str(e):
                raise ApiError(404, "quarantine_entry_not_found", str(e)) from e
            raise _bad("path_outside_workspace", str(e)) from e
        return location

    def _quarantine_plan(self, kind: str, items: list[safety.QuarantineEntry]) -> dict:
        canonical = json.dumps(
            [
                {
                    "path": self._rel_lexical(e.location),
                    "original": str(e.original) if e.original else None,
                    "ts": e.ts,
                    "size": e.size,
                    "identity": e.identity,
                }
                for e in items
            ],
            sort_keys=True,
            ensure_ascii=False,
            default=str,
        )
        return {
            "plan_id": uuid.uuid4().hex,
            "kind": kind,
            "items": items,
            "plan_hash": hashlib.sha256(canonical.encode()).hexdigest(),
        }

    def quarantine_restore_plan(self, body: dict) -> dict:
        raw = body.get("path") if body.get("path") is not None else body.get("id")
        if (
            body.get("path") is not None
            and body.get("id") is not None
            and body["path"] != body["id"]
        ):
            raise _bad("invalid_path", "path 与 id 不一致，只给一个")
        location = self._parse_quarantine_path(raw)
        if location.name.endswith(".meta"):
            raise _bad("invalid_path", ".meta 不是可恢复条目")
        scan, roots = self._scan_quarantine()
        entry = next((e for e in scan.entries if e.location == location), None)
        if entry is None:
            raise ApiError(404, "quarantine_entry_not_found", f"隔离区条目不存在：{raw}")
        if entry.original is None:
            raise ApiError(422, "safety_error", "缺少 .meta 原路径记录，不能自动恢复")
        try:
            safety.validate_restore_target(entry.original, self.ws.root, ZONES)
        except SafetyError as e:
            raise ApiError(422, "safety_error", str(e)) from e
        plan = self._quarantine_plan("restore", [entry])
        self._store_plan(self._quarantine_restore_plans, plan["plan_id"], plan)
        item = self._quarantine_entry_dict(entry)
        return {
            "plan_id": plan["plan_id"],
            "entry": item,
            "conflict": item["conflict"],
            "detail": (
                "原处已有文件，执行会被拒绝且不覆盖；先处理原处文件再重新计划"
                if item["conflict"]
                else "确认后把条目移回原处；原处出现文件时执行拒绝覆盖"
            ),
        }

    def quarantine_purge_plan(self, body: dict) -> dict:
        if "retain_days" in body:
            raise _bad(
                "retain_days_fixed",
                f"保留期固定 {safety.QUARANTINE_RETAIN_DAYS} 天，不能通过请求改小来整块清空",
            )
        scan, _ = self._scan_quarantine()
        expired = [e for e in scan.entries if e.expired] + [
            e for e in scan.orphan_metas if e.expired
        ]
        paths = body.get("paths")
        want_all = body.get("all", False)
        if not isinstance(want_all, bool):
            raise _bad("invalid_args", "all 必须是布尔值")
        if want_all and paths is not None:
            raise _bad("invalid_args", "all 与 paths 不能同时给")
        if want_all:
            items = sorted(scan.entries + scan.orphan_metas, key=lambda e: str(e.location))
        elif paths is not None:
            if not isinstance(paths, list) or not paths:
                raise _bad("invalid_paths", "paths 要么不给（全部过期条目），要么是非空列表")
            known = {e.location: e for e in scan.entries + scan.orphan_metas}
            items = []
            seen: set[Path] = set()
            for raw in paths:
                location = self._parse_quarantine_path(raw, field="paths")
                if location in seen:
                    continue
                seen.add(location)
                if location not in known:
                    raise ApiError(404, "quarantine_entry_not_found", f"隔离区条目不存在：{raw}")
                items.append(known[location])
            items.sort(key=lambda e: str(e.location))
        else:
            items = sorted(expired, key=lambda e: str(e.location))
        plan = self._quarantine_plan("purge", items)
        self._store_plan(self._quarantine_purge_plans, plan["plan_id"], plan)
        return {
            "plan_id": plan["plan_id"],
            "items": [self._quarantine_entry_dict(e) for e in items],
            "total_bytes": sum(e.size + (0 if e.orphan_meta else e.meta_size) for e in items),
            "retain_days": safety.QUARANTINE_RETAIN_DAYS,
            "warnings": scan.warnings,
            "detail": "真删选中的隔离区条目（手动删除不受保留期限制），执行后不可恢复；"
            "确认时需显式 acknowledge_permanent: true",
        }

    def _quarantine_confirm(self, body: dict, store: dict, kind: str, what: str) -> dict:
        entry = self._get_plan(store, body.get("plan_id"), what)
        self._require_confirmed(body, entry)
        if kind == "purge" and body.get("acknowledge_permanent") is not True:
            raise _bad(
                "permanent_ack_required",
                "purge 是真删、不可恢复，确认时必须显式传 acknowledge_permanent: true",
            )
        token = secrets.token_hex(16)
        expires_at = time.time() + self._quarantine_token_ttl
        with self._lock:
            now = time.time()
            for key in [k for k, v in self._quarantine_tokens.items() if v["expires_at"] < now]:
                self._quarantine_tokens.pop(key, None)
            self._quarantine_tokens[token] = {
                "kind": kind,
                "plan_id": entry["plan"]["plan_id"],
                "plan_hash": entry["plan"]["plan_hash"],
                "expires_at": expires_at,
            }
        return {
            "plan_id": entry["plan"]["plan_id"],
            "confirmation_token": token,
            "expires_at": expires_at,
            "detail": "token 一次性、绑定这份计划，过期或执行过一次后作废",
        }

    def quarantine_restore_confirm(self, body: dict) -> dict:
        return self._quarantine_confirm(body, self._quarantine_restore_plans, "restore", "恢复")

    def quarantine_purge_confirm(self, body: dict) -> dict:
        return self._quarantine_confirm(body, self._quarantine_purge_plans, "purge", "隔离区清理")

    def _consume_quarantine_token(self, body: dict, plan: dict, kind: str) -> None:
        token = str(body.get("confirmation_token") or "")
        with self._lock:
            record = self._quarantine_tokens.get(token)
            if (
                record is None
                or record["kind"] != kind
                or record["plan_id"] != plan["plan_id"]
                or record["plan_hash"] != plan["plan_hash"]
            ):
                raise ApiError(403, "confirmation_invalid", "确认 token 无效，重新确认")
            self._quarantine_tokens.pop(token, None)  # 一次性：尝试即消耗
            if record["expires_at"] < time.time():
                raise ApiError(403, "confirmation_invalid", "确认 token 已过期，重新确认")

    def _log_quarantine(self, action: str, target: str, status: str, detail: dict, op: str) -> None:
        with db.connect(self.ws.db_path) as conn:
            db.log_op(
                conn,
                "core",
                action,
                target=target,
                status=status,
                detail=json.dumps(detail, ensure_ascii=False),
                operation_id=op,
            )

    def quarantine_restore_execute(self, body: dict) -> dict:
        entry = self._get_plan(self._quarantine_restore_plans, body.get("plan_id"), "恢复")
        if entry["executed"]:
            raise ApiError(409, "plan_already_executed", "这份计划已经执行过了，确认不能重放")
        plan = entry["plan"]
        snap: safety.QuarantineEntry = plan["items"][0]
        op = uuid.uuid4().hex[:12]
        with self._destructive:
            if entry["executed"]:
                raise ApiError(409, "plan_already_executed", "这份计划已经执行过了，确认不能重放")
            self._consume_quarantine_token(body, plan, "restore")
            entry["executed"] = True  # 计划单次尝试：失败也重新计划+确认
            roots, _ = self._quarantine_roots()
            target_rel = self.rel(snap.original) if snap.original else None
            self._log_quarantine(
                "quarantine_restore",
                self._rel_lexical(snap.location) or str(snap.location),
                "started",
                {"plan_id": plan["plan_id"], "original": target_rel},
                op,
            )
            try:
                current = safety.quarantine_entry_at(snap.location, roots)
                if current.identity != snap.identity:
                    raise SafetyError("隔离区条目在计划后已变化，重新生成计划再确认")
                if current.original is None:
                    raise SafetyError("缺少 .meta 原路径记录，不能自动恢复")
                target = safety.validate_restore_target(current.original, self.ws.root, ZONES)
                restored = safety.restore(
                    safety.RecycleResult(target, current.location, "quarantine")
                )
            except safety.RestoreConflict as e:
                self._log_quarantine(
                    "quarantine_restore",
                    self._rel_lexical(snap.location) or str(snap.location),
                    "failed",
                    {"plan_id": plan["plan_id"], "error": str(e)},
                    op,
                )
                raise ApiError(409, "restore_conflict", str(e)) from e
            except SafetyError as e:
                self._log_quarantine(
                    "quarantine_restore",
                    self._rel_lexical(snap.location) or str(snap.location),
                    "failed",
                    {"plan_id": plan["plan_id"], "error": str(e)},
                    op,
                )
                raise ApiError(422, "safety_error", str(e)) from e
            except OSError as e:
                self._log_quarantine(
                    "quarantine_restore",
                    self._rel_lexical(snap.location) or str(snap.location),
                    "failed",
                    {"plan_id": plan["plan_id"], "error": str(e)},
                    op,
                )
                raise ApiError(500, "restore_failed", f"恢复失败：{e}") from e
            self._log_quarantine(
                "quarantine_restore",
                self._rel_lexical(snap.location) or str(snap.location),
                "success",
                {"plan_id": plan["plan_id"], "restored_to": self.rel(restored)},
                op,
            )
        publish_event("quarantine", {"stage": "restored", "path": self.rel(restored)})
        return {
            "restored": self.rel(restored),
            "entry": self._rel_lexical(snap.location),
            "operation_id": op,
        }

    def quarantine_purge_execute(self, body: dict) -> dict:
        entry = self._get_plan(self._quarantine_purge_plans, body.get("plan_id"), "隔离区清理")
        if entry["executed"]:
            raise ApiError(409, "plan_already_executed", "这份计划已经执行过了，确认不能重放")
        plan = entry["plan"]
        items: list[safety.QuarantineEntry] = plan["items"]
        op = uuid.uuid4().hex[:12]
        with self._destructive:
            if entry["executed"]:
                raise ApiError(409, "plan_already_executed", "这份计划已经执行过了，确认不能重放")
            self._consume_quarantine_token(body, plan, "purge")
            entry["executed"] = True  # 计划单次尝试：部分失败也重新计划+确认
            roots, _ = self._quarantine_roots()
            planned = [self._rel_lexical(e.location) for e in items]
            # 先写审计再真删：op_log 写不进去就不删，不留无审计的真删
            self._log_quarantine(
                "quarantine_purge",
                f"{len(items)} entries",
                "started",
                {"plan_id": plan["plan_id"], "items": planned},
                op,
            )
            result = safety.purge_quarantine_entries(items, roots, allow_unexpired=True)
            purged = [self._rel_lexical(e.location) for e in result["purged"]]
            skipped = [
                {"path": self._rel_lexical(s["entry"].location), "reason": s["reason"]}
                for s in result["skipped"]
            ]
            failed = [
                {"path": self._rel_lexical(f["entry"].location), "error": f["error"]}
                for f in result["failed"]
            ]
            status = "success" if not skipped and not failed else "failed"
            self._log_quarantine(
                "quarantine_purge",
                f"{len(items)} entries",
                status,
                {
                    "plan_id": plan["plan_id"],
                    "purged": purged,
                    "purged_bytes": result["purged_bytes"],
                    "skipped": skipped,
                    "failed": failed,
                },
                op,
            )
        publish_event(
            "quarantine",
            {"stage": "purged", "purged": len(purged), "purged_bytes": result["purged_bytes"]},
        )
        return {
            "purged": purged,
            "purged_bytes": result["purged_bytes"],
            "skipped": skipped,
            "failed": failed,
            "operation_id": op,
            "detail": "只清了超过保留期的条目；未过期条目未动",
        }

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
                r.to_dict()
                for r in search_localization(
                    str(body.get("title") or ""),
                    lambda _title: items,
                    game_version=str(body.get("game_version") or ""),
                    game_edition=str(body.get("game_edition") or ""),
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
        from gg_agent import prompt_pack

        return {
            "game": self.rel(game),
            "engine": engine,
            "luna_config_preview": build_luna_config(
                engine,
                prompt_template=prompt_pack.load_prompt("translate_realtime", self.ws.root)["text"],
            ),
            # Unity 游戏附带 XUnity 安装判定/选包计划（只读，不写游戏目录）；
            # 下载安装与真出中文待 Windows 真机，计划里如实标注。
            "unity_xunity": plan_xunity_install(game) if engine == "unity" else None,
            "launch_available": False,
            "detail": "LunaTranslator 真配置与一键启动待 Windows 真机；这里只给检测结果和配置预览",
        }

    # -- 中文方案自动启用编排（issue #103） -------------------------------
    def _persist_auto_enable(self, game_name: str, verdict: dict) -> bool:
        """编排结论落库。表由迁移 010 建；表未就绪时如实返回 False 不假装。"""
        try:
            with db.connect(self.ws.db_path) as conn:
                conn.execute(
                    "INSERT INTO translate_auto(game_name,vndb_id,status,cn,route,detail) "
                    "VALUES(?,?,?,?,?,?) "
                    "ON CONFLICT(game_name) DO UPDATE SET vndb_id=excluded.vndb_id,"
                    "status=excluded.status,cn=excluded.cn,route=excluded.route,"
                    "detail=excluded.detail,updated_at=datetime('now')",
                    (
                        game_name,
                        str(verdict.get("vndb_id") or ""),
                        str(verdict.get("status") or ""),
                        1 if verdict.get("cn") else 0,
                        str(verdict.get("route") or ""),
                        str(verdict.get("detail") or ""),
                    ),
                )
                conn.commit()
        except sqlite3.OperationalError:
            return False  # 迁移 010 未就绪：结论只返回不落库，调用方看 persisted
        return True

    def translate_auto_enable(self, body: dict) -> dict:
        """入库/启动前的"按开关"：VNDB 判定 → 自动选路线 → 自动启用。

        判定有中文资源即自动开始（内置层启用中=自动翻；否则自动开 Luna
        原文消费端）；无中文/查不到/限流都如实提示，不假装启用成功。
        """
        title = str(body.get("title") or "").strip()
        game_name = str(body.get("game") or "").strip()
        if not title and game_name:
            with db.connect(self.ws.db_path) as conn:
                row = conn.execute(
                    "SELECT title FROM installed_games WHERE name=?", (game_name,)
                ).fetchone()
            title = (row["title"] if row else "") or ""
        if not title:
            # 没给标题就用游戏目录名兜底——目录名常就是游戏名
            title = game_name
        if not title:
            raise _bad("invalid_title", "title 或 game 必须给一个非空字符串")

        match = self._vndb.find_game(title).to_dict()
        verdict = match_to_route(
            match, builtin_ready=chain_scope(self._translate_configs()) != "none"
        )

        # 判定成功就自动开始，免用户点击：
        # - builtin：内置层启用中，Luna 原文/剪贴板进来就自动翻，无需再开；
        # - luna_ws：立即拉起原文消费端（重复调用幂等，已连接则原样返回）。
        if verdict.get("cn") and verdict.get("route") == "luna_ws":
            verdict["luna_ws"] = self.luna_ws_start({})
        verdict["persisted"] = self._persist_auto_enable(game_name or title, verdict)
        verdict["title"] = title
        return verdict

    def vndb_match(self, body: dict) -> dict:
        """标题 → VNDB 条目 + 发行版列表（issue #38 第 2 项）。

        查不到/限流/断网都回 200 + status 明说（degraded/rate_limited/
        not_found/ambiguous），不阻塞入库流程；只有入参形状错才 422。
        """
        title = body.get("title")
        if not isinstance(title, str) or not title.strip():
            raise _bad("invalid_title", "title 必须是非空字符串")
        return self._vndb.find_game(title.strip()).to_dict()

    def patch_check(self, body: dict) -> dict:
        """补丁标注 + 版本/发行版兼容检查（issue #38 第 1 项）。

        body: {game_version, game_edition, patch:{name,version,text,
        patch_type,editions,annotation}}。标注优先级同 find_cn：
        显式字段 > 文案抽取；未知不冒充人工，错发行版拦下并说明。
        """
        patch = body.get("patch")
        if not isinstance(patch, dict):
            raise _bad("invalid_patch", "patch 必须是对象（name/version/text/patch_type…）")
        if isinstance(patch.get("annotation"), dict):
            annotation = PatchAnnotation.from_dict(patch["annotation"])
        elif patch.get("patch_type") is not None or patch.get("editions"):
            annotation = PatchAnnotation(
                patch_type=patch.get("patch_type"),
                editions=tuple(patch.get("editions") or []),
                source="manual" if patch.get("manual") else "declared",
                # 自报 patch_type 不是人工确认：declared 封顶 0.8，manual 才 1.0
                confidence=1.0 if patch.get("manual") else 0.8,
                evidence="patch_type/editions 字段",
            )
        else:
            annotation = annotate_from_text(str(patch.get("text") or patch.get("name") or ""))
        resource = PatchResource(
            name=str(patch.get("name") or ""),
            version=str(patch.get("version") or ""),
            annotation=annotation,
        )
        compat = check_patch_compatibility(
            resource,
            game_version=str(body.get("game_version") or ""),
            game_edition=EditionKind.parse(body.get("game_edition")),
        )
        return {"annotation": annotation.to_dict(), "compatibility": compat.to_dict()}

    # -- 翻译：Luna WebSocket 原文消费端（issue #36） ---------------------
    def _luna_port(self, body: dict) -> int:
        port = body.get("port", 2333)
        if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
            raise _bad("invalid_port", "port 必须是 1-65535 的整数")
        return port

    def luna_ws_probe(self, body: dict) -> dict:
        return luna_probe(self._luna_port(body))

    def luna_ws_start(self, body: dict) -> dict:
        port = self._luna_port(body)
        if self._luna_ws is not None and self._luna_ws.port != port:
            self._luna_ws.stop()
            self._luna_ws = None
        if self._luna_ws is None:

            def _on_luna(text: str) -> None:
                publish_event("luna_origin", {"text": text})
                # 内置翻译层：有启用后端才自动翻；没有就只广播原文，
                # 不发 translate_error 噪音（用户还没配翻译是常态）。
                if any(c.enabled for c in self._translate_configs()):
                    self._on_source_text(text, "luna_ws")

            self._luna_ws = LunaWsConsumer(port, on_text=_on_luna)
        return self._luna_ws.start()

    def luna_ws_stop(self) -> dict:
        if self._luna_ws is None:
            return {"running": False, "connected": False, "detail": "原文消费端本来就没在跑"}
        return self._luna_ws.stop()

    def catalog(self, query: dict) -> dict:
        from gg_agent.catalog import list_sources

        values = query.get("q") or []
        q = values[0] if isinstance(values, list) and values else str(values or "")
        return list_sources(self.ws.root, query=q)

    def skills(self) -> dict:
        from gg_agent.skills import discover_skills

        return {"skills": discover_skills(self.ws.root)}

    def prompts(self) -> dict:
        from gg_agent import prompt_pack

        return {"prompts": prompt_pack.list_prompts(self.ws.root)}

    def prompt_save(self, body: dict) -> dict:
        from gg_agent import prompt_pack

        name, text = body.get("name"), body.get("text")
        if not isinstance(name, str) or not isinstance(text, str):
            raise _bad("invalid_prompt", "需要 name 与 text 字符串（text 空 = 回退默认）")
        if len(text) > 20000:
            raise _bad("invalid_prompt", "提示词太长（上限 20000 字）")
        try:
            return {"prompt": prompt_pack.save_prompt(self.ws.root, name, text)}
        except ValueError as e:
            raise _bad("invalid_prompt", str(e)) from e

    def mcp_servers(self) -> dict:
        from gg_agent.agent.mcp_registry import list_servers

        return list_servers(self.ws.root)

    def mcp_server_toggle(self, body: dict) -> dict:
        from gg_agent.agent.mcp_registry import save_toggle

        server_id = body.get("id")
        enabled = body.get("enabled")
        if not isinstance(server_id, str) or not isinstance(enabled, bool):
            raise _bad("invalid_mcp_toggle", "需要 id 字符串与 enabled 布尔")
        try:
            return save_toggle(self.ws.root, server_id, enabled)
        except ValueError as e:
            raise _bad("unknown_mcp_server", str(e)) from e

    def luna_ws_status(self) -> dict:
        if self._luna_ws is None:
            return {
                "running": False,
                "connected": False,
                "url": "ws://127.0.0.1:2333/api/ws/text/origin",
                "detail": "原文消费端未启动；POST /api/translate/luna-ws/start 启动，"
                "或先 probe 探测 Luna 网络服务是否开启",
            }
        return self._luna_ws.status()

    def luna_config_form(self, body: dict) -> dict:
        config = body.get("config")
        if not isinstance(config, dict):
            raise _bad("invalid_config", "config 必须是 Luna 配置对象（只读识别，不写回）")
        return detect_config_form(config)

    # -- AI 代操作 Luna 启动（issue #238）：探测路径 → 注入配置 → 程序化启动 --
    def _luna_paths(self) -> tuple[Path | None, Path | None]:
        """探测 LunaTranslator 主程序与 userconfig 目录。

        优先级：settings.json 的 luna_exe / luna_userconfig > 常见安装位。
        找不到返回 (None, None)，调用方如实报「Luna 未配置」。
        """
        cfg = default_config_path().parent / "settings.json"
        luna_exe: Path | None = None
        userconfig: Path | None = None
        if cfg.is_file():
            try:
                data = json.loads(cfg.read_text(encoding="utf-8"))
                if str(data.get("luna_exe") or "").strip():
                    luna_exe = Path(str(data["luna_exe"]).strip())
                if str(data.get("luna_userconfig") or "").strip():
                    userconfig = Path(str(data["luna_userconfig"]).strip())
            except (OSError, ValueError):
                pass
        # 常见安装位兜底（D 盘自解压版 / 标准安装）
        if luna_exe is None or not luna_exe.is_file():
            for cand in (
                Path("D:/LunaTranslator_v8.7.0.1_x64/LunaTranslator/LunaTranslator.exe"),
                Path("C:/Program Files/LunaTranslator/LunaTranslator.exe"),
            ):
                if cand.is_file():
                    luna_exe = cand
                    if userconfig is None:
                        userconfig = cand.parent / "userconfig"
                    break
        if userconfig is not None and not userconfig.is_dir():
            userconfig = None
        return luna_exe, userconfig

    def luna_launch(self, body: dict) -> dict:
        """AI 代操作 Luna 启动（#238）：注入配置 → 拉起游戏 → 拉起 Luna。

        body: {game: games 区目录路径, engine?: 覆盖引擎, start_game?: bool}
        红线：只增不删 Luna 现有条目（apply_luna_config 保证）；进程分离启动。
        game 传 games 区目录（如 games/xxx），exe 在目录内自动找。
        """
        from gg_agent.m3_translator.realtime import apply_luna_config, launch_oneclick

        game_dir = self.zone_path(
            body.get("game"), ("games", "extracted"), field="game", kind="dir"
        )
        luna_exe, userconfig = self._luna_paths()
        if luna_exe is None:
            raise _bad(
                "luna_not_configured",
                "找不到 LunaTranslator 主程序；在设置里配 luna_exe 或装到常见路径",
            )
        if userconfig is None:
            raise _bad(
                "luna_userconfig_missing",
                "找不到 Luna 的 userconfig 目录，无法注入配置",
            )
        start_game = bool(body.get("start_game", True))
        # exe 在目录内自动找：顶层 exe 优先，排除卸载器/崩溃报告器
        game_exe: Path | None = None
        if start_game:
            candidates = sorted(
                p
                for p in game_dir.glob("*.exe")
                if "uninstall" not in p.name.lower() and "crash" not in p.name.lower()
            )
            if not candidates:
                raise _bad("game_exe_missing", f"目录里找不到游戏 exe: {self.rel(game_dir)}")
            game_exe = candidates[0]
        engine = body.get("engine") or detect_engine(game_dir)
        config_dir = self.ws.root / "cache" / "luna-ggagent"
        # User-configured ollama model (use 3b instead of default 7b when the 6GB card can't run it)
        ollama_model = next(
            (c.model for c in self._translate_configs()
             if c.kind == "ollama" and c.model),
            "qwen2.5:7b",
        )
        if game_exe is None:
            # 只注入配置不拉起游戏：Luna 路径探测通过即返回注入报告
            from gg_agent.m3_translator.realtime import build_luna_config

            cfg = build_luna_config(engine, ollama_model=ollama_model)
            inject = apply_luna_config(userconfig, cfg)
            # fmt: off
            detail = (
                "配置已注入 Luna userconfig（.ggagent.bak 已备份），"
                "start_game=false 未拉起进程"
            )
            # fmt: on
            return {
                "game": self.rel(game_dir),
                "engine": engine,
                "injected": inject,
                "launched": None,
                "detail": detail,
            }
        game_proc, luna_proc, inject = launch_oneclick(
            game_exe,
            luna_exe,
            config_dir=config_dir,
            luna_userconfig=userconfig,
            engine=engine,
            ollama_model=ollama_model,
        )
        return {
            "game": self.rel(game_dir),
            "engine": engine,
            "injected": inject,
            "launched": {"game": game_proc.pid, "luna": luna_proc.pid},
            "detail": "配置已注入 Luna userconfig（.ggagent.bak 已备份），游戏与 Luna 已程序化启动",
        }

    # -- 内置翻译层（issue #36）：后端配置/翻译/剪贴板 -------------------
    def _translate_configs(self) -> list[BackendConfig]:
        configs = {c.kind: c for c in default_configs()}
        with db.connect(self.ws.db_path) as conn:
            rows = conn.execute("SELECT * FROM translate_backends").fetchall()
        for row in rows:
            cfg = configs.get(row["kind"])
            if cfg is None:
                continue
            cfg.enabled = bool(row["enabled"])
            cfg.base_url = row["base_url"] or cfg.base_url
            cfg.model = row["model"] or cfg.model
            cfg.priority = row["priority"]
            if row["encrypted_key"]:
                if self._crypto is None:
                    cfg.api_key = ""
                else:
                    try:
                        cfg.api_key = self._crypto.decrypt(row["encrypted_key"]).decode()
                    except Exception:
                        cfg.api_key = ""
        return sorted(configs.values(), key=lambda c: c.priority)

    def translate_backends(self) -> dict:
        with db.connect(self.ws.db_path) as conn:
            glossary = {
                r["src_term"]: r["tgt_term"]
                for r in conn.execute("SELECT * FROM translate_glossary").fetchall()
            }
        return {
            "backends": [c.public_dict() for c in self._translate_configs()],
            "glossary": glossary,
            "chain": load_chain_config(self.ws.db_path),
            "clipboard": self.clipboard_status(),
            "ocr": self._ocr.status(),
            "note": "microsoft_free/google_free 是非官方免费端点，默认关闭，"
            "启用即表示接受随时被限流/封的风险；key 只写不读、加密落库。",
        }

    def translate_backends_save(self, body: dict) -> dict:
        items = body.get("backends")
        if not isinstance(items, list):
            raise _bad("invalid_backends", "backends 必须是数组")
        with db.connect(self.ws.db_path) as conn:
            for item in items:
                if not isinstance(item, dict) or item.get("kind") not in BACKEND_KINDS:
                    raise _bad("invalid_backend_kind", f"kind 必须是 {BACKEND_KINDS} 之一")
                kind = item["kind"]
                existing = conn.execute(
                    "SELECT encrypted_key FROM translate_backends WHERE kind=?", (kind,)
                ).fetchone()
                encrypted = existing["encrypted_key"] if existing else None
                if "api_key" in item:
                    key = str(item.get("api_key") or "")
                    if key:
                        if self._crypto is None:
                            raise ApiError(
                                503,
                                "crypto_unavailable",
                                "本机没有凭证后端，拒绝明文保存翻译 API key",
                            )
                        encrypted = self._crypto.encrypt(key.encode())
                    else:
                        encrypted = None
                conn.execute(
                    "INSERT INTO translate_backends(kind,enabled,base_url,model,"
                    "encrypted_key,priority,updated_at) VALUES(?,?,?,?,?,?,datetime('now')) "
                    "ON CONFLICT(kind) DO UPDATE SET enabled=excluded.enabled,"
                    "base_url=excluded.base_url,model=excluded.model,"
                    "encrypted_key=excluded.encrypted_key,priority=excluded.priority,"
                    "updated_at=excluded.updated_at",
                    (
                        kind,
                        1 if item.get("enabled") else 0,
                        str(item.get("base_url") or ""),
                        str(item.get("model") or ""),
                        encrypted,
                        int(item.get("priority") or 100),
                    ),
                )
            glossary = body.get("glossary")
            if isinstance(glossary, dict):
                conn.execute("DELETE FROM translate_glossary")
                for src, tgt in glossary.items():
                    if str(src).strip() and str(tgt).strip():
                        conn.execute(
                            "INSERT INTO translate_glossary(src_term,tgt_term) VALUES(?,?)",
                            (str(src).strip(), str(tgt).strip()),
                        )
            conn.commit()
        # 降级链配置（#240 E 线）：拒绝阈值 1–10，越界/类型错 422 如实回。
        chain = body.get("chain")
        if chain is not None:
            if not isinstance(chain, dict):
                raise _bad("invalid_chain", "chain 必须是对象（refusal_threshold / retry_invalid）")
            try:
                save_chain_config(
                    self.ws.db_path,
                    refusal_threshold=chain.get("refusal_threshold"),
                    retry_invalid=chain.get("retry_invalid"),
                )
            except ChainConfigError as e:
                raise ApiError(422, "invalid_chain", str(e)) from e
        # G5-b2：后端全关时自动停剪贴板监听，避免空转且每条复制静默失败。
        if (
            chain_scope(self._translate_configs()) == "none"
            and self._clipboard is not None
            and self._clipboard.status()["running"]
        ):
            self._clipboard.stop()
        return self.translate_backends()

    # -- 翻译模型安装（#238/#240：不自带模型，用户确认安装） ------------------
    def translate_models_recommended(self, body: dict) -> dict:
        """推荐模型清单 + 本机 Ollama 状态（服务可达性、各模型装没装）。"""
        return recommended_models_with_status()

    def translate_model_pull_plan(self, body: dict) -> dict:
        """模型安装计划（两段式第一步）：出卡，用户确认后才执行 pull。

        安装是增量的、可逆的（ollama rm 即卸载），不走破坏性门，
        但必须过确认：下载体积与耗时如实写在卡上。
        """
        from gg_agent.m3_translator.builtin import RECOMMENDED_TRANSLATION_MODELS

        model_id = str(body.get("model") or "").strip()
        known = {m["id"]: m for m in RECOMMENDED_TRANSLATION_MODELS}
        if model_id not in known:
            raise _bad(
                "unknown_model",
                f"未知模型 {model_id!r}；推荐清单: {sorted(known)}",
            )
        info = known[model_id]
        if info["id"] in set(
            recommended_models_with_status()["ollama_reachable"]
            and [m["id"] for m in recommended_models_with_status()["models"] if m["installed"]]
        ):
            raise ApiError(409, "model_already_installed", f"{info['id']} 已安装，无需重复下载")
        probe = recommended_models_with_status()
        if not probe["ollama_reachable"]:
            raise _bad(
                "ollama_unreachable",
                "本地 Ollama 服务不可达（127.0.0.1:11434）；先启动 Ollama 再安装模型",
            )
        plan_id = f"mp-{uuid.uuid4().hex[:12]}"
        plan = {
            "plan_id": plan_id,
            "model": info["id"],
            "label": info["label"],
            "size_mb": info["size_mb"],
            "vram": info["vram"],
            "quality": info["quality"],
            "license": info["license"],
            "warnings": [
                f"将下载约 {info['size_mb'] / 1000:.1f} GB 到本机（ollama pull），耗时视带宽",
                f"显存需求 {info['vram']}；不足时自动降级 CPU 推理（更慢）",
                "卸载用 ollama rm " + info["id"] + " 即可，不留残余",
            ],
        }
        self._store_plan(self._model_pull_plans, plan_id, plan)
        return {
            **plan,
            "summary": f"安装翻译模型 {info['label']}",
            "fields": [
                {"label": "模型", "value": info["id"]},
                {"label": "体积", "value": f"约 {info['size_mb'] / 1000:.1f} GB"},
                {"label": "显存", "value": info["vram"]},
                {"label": "质量", "value": info["quality"]},
                {"label": "许可证", "value": info["license"]},
            ],
            "detail": "确认后执行 ollama pull 安装；不自带模型，下载量如实标注",
        }

    def translate_model_pull_execute(self, body: dict) -> dict:
        """模型安装执行（两段式第二步）：confirmed=true 才跑 ollama pull。"""
        entry = self._get_plan(self._model_pull_plans, body.get("plan_id"), "模型安装")
        self._require_confirmed(body, entry)
        if entry["executed"]:
            raise ApiError(409, "plan_already_executed", "这份计划已经执行过了，确认不能重放")
        plan = entry["plan"]
        publish_event("translate_model", {"stage": "started", "model": plan["model"]})
        try:
            proc = subprocess.run(
                ["ollama", "pull", plan["model"]],
                capture_output=True,
                text=True,
                timeout=1800,
                encoding="utf-8",
                errors="replace",
            )
        except FileNotFoundError as e:
            raise _bad("ollama_not_installed", "ollama 命令不存在；先安装 Ollama") from e
        except subprocess.TimeoutExpired as e:
            raise ApiError(504, "pull_timeout", "模型下载超时（30 分钟）；网络慢请重试") from e
        if proc.returncode != 0:
            raise ApiError(
                502,
                "pull_failed",
                f"ollama pull 失败（exit {proc.returncode}）: "
                f"{(proc.stderr or proc.stdout or '')[:200]}",
            )
        entry["executed"] = True
        publish_event("translate_model", {"stage": "done", "model": plan["model"]})
        return {
            "ok": True,
            "model": plan["model"],
            "detail": f"{plan['label']} 安装完成；可回设置页测试翻译验证",
        }

    def translate_model_test(self, body: dict) -> dict:
        """模型测试：用装好的模型翻一句样例，用户亲眼验证质量。

        质量评估维度（#238/#240）：日→中翻译完整性、术语保留、流畅度。
        小模型（3B）可能保留原文，如实报告质量提示。
        """
        from gg_agent.m3_translator.realtime import ollama_translate

        model_id = str(body.get("model") or "qwen2.5:7b").strip()
        sample = str(body.get("sample") or "").strip() or "こんにちは、世界！今日は良い天気ですね。"
        try:
            translation = ollama_translate(sample, model=model_id, timeout=180)
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            # 显存不足时给降级提示（CUDA 分配失败 / VRAM 不足 / 模型加载失败）
            if any(kw in msg for kw in ("CUDA", "allocate", "VRAM", "llama runner", "GPU", "buf")):
                hint = "显存不足；尝试轻量模型（如 qwen2.5:3b）或降低上下文长度"
                raise ApiError(507, "insufficient_vram", f"{msg[:120]}；{hint}") from e
            raise ApiError(502, "test_failed", f"测试翻译失败: {type(e).__name__} {e}") from e

        # Quality evaluation: ja→zh completeness (small models may retain original text)
        ja_chars = sum(
            1 for c in translation if "\u3040" <= c <= "\u309f" or "\u4e00" <= c <= "\u9fff"
        )
        zh_chars = sum(1 for c in translation if "\u4e00" <= c <= "\u9fff")
        quality_note = ""
        if ja_chars > 5 and zh_chars < ja_chars // 2:
            quality_note = (
                "(Note: The model retained a lot of Japanese original text, "
                "which may affect translation quality; 7B and above models are more stable)"
            )

        return {
            "model": model_id,
            "sample": sample,
            "translation": translation,
            "ok": bool(translation.strip()),
            "quality_note": quality_note,
            "detail": "译文由本机模型产出（文本不出本机）；质量满意即可启用该模型" + quality_note,
        }

    def translate_startup_check(self, body: dict) -> dict:
        """翻译链路启动检测（#238 配套）：Ollama 服务、已装模型、可用性。

        Agent 启动/翻译页打开时调这个，缺什么如实报，用户据此确认安装。
        """
        probe = recommended_models_with_status()
        installed = [m["id"] for m in probe["models"] if m["installed"]]
        active_model = None
        for cfg in self._translate_configs():
            if cfg.kind == "ollama" and cfg.enabled and cfg.model:
                active_model = cfg.model
                break
        ready = bool(probe["ollama_reachable"] and installed)
        return {
            "ready": ready,
            "ollama_reachable": probe["ollama_reachable"],
            "installed_models": installed,
            "active_model": active_model,
            "recommended": [m for m in probe["models"] if m["recommended"]],
            "detail": (
                "翻译链路就绪"
                if ready
                else "翻译链路未就绪：Ollama 服务未启动或没装模型；去翻译设置页确认安装推荐模型"
                if not probe["ollama_reachable"]
                else "Ollama 在跑但没装模型；去翻译设置页确认安装推荐模型"
            ),
        }

    def _translate_service(self) -> TranslatorService:
        app = self

        class _Cache:
            def get(self, key):
                with db.connect(app.ws.db_path) as conn:
                    row = conn.execute(
                        "SELECT tgt_text FROM translate_cache WHERE cache_key=?", (key,)
                    ).fetchone()
                return row["tgt_text"] if row else None

            def __setitem__(self, key, value):
                # 元数据由 translate() 在拿到结果后补写；这里先占位存译文，
                # src/lang/backend 在补写时 UPDATE。占位行字段用空串。
                with db.connect(app.ws.db_path) as conn:
                    conn.execute(
                        "INSERT INTO translate_cache(cache_key,source_lang,target_lang,"
                        "backend,src_text,tgt_text) VALUES(?,'','','','',?) "
                        "ON CONFLICT(cache_key) DO UPDATE SET tgt_text=excluded.tgt_text",
                        (key, value),
                    )
                    conn.commit()

        with db.connect(self.ws.db_path) as conn:
            glossary = {
                r["src_term"]: r["tgt_term"]
                for r in conn.execute("SELECT * FROM translate_glossary").fetchall()
            }
        from gg_agent import prompt_pack

        svc = TranslatorService(
            self._translate_configs(),
            cache=_Cache(),
            glossary=glossary,
            prompt_template=prompt_pack.load_prompt("translate", self.ws.root)["text"],
        )
        with self._translate_context_lock:
            svc.context.extend(self._translate_context)
        return svc

    def translate_text(self, body: dict, *, source: str = "manual") -> dict:
        text = str(body.get("text") or "")
        svc = self._translate_service()
        try:
            result = svc.translate(
                text,
                source_lang=str(body.get("source_lang") or "auto"),
                target_lang=str(body.get("target_lang") or "zh-CN"),
                backend=body.get("backend") or None,
            )
        except TranslateError as e:
            status = 422 if e.code in ("empty_text", "backend_disabled") else 502
            if e.code == "no_backend_enabled":
                status = 409
            raise ApiError(status, e.code, str(e)) from e
        # 并发请求各自的 svc.context 是快照+本句；只把本句新增并回共享
        # 上下文（加锁），不整表覆盖，避免并发互相丢上下文。
        # （#128 squash 曾把 #118 的这段整段回退，勿再删。）
        with self._translate_context_lock:
            merged = self._translate_context + [
                pair for pair in svc.context if pair not in self._translate_context
            ]
            self._translate_context = merged[-5:]
        # 补写缓存元数据（占位行补齐原文/语言/后端）
        from gg_agent.m3_translator.builtin import cache_key as _ck

        key = _ck(
            result.text,
            str(body.get("source_lang") or "auto"),
            str(body.get("target_lang") or "zh-CN"),
            result.backend,
            svc.glossary,
        )
        with db.connect(self.ws.db_path) as conn:
            conn.execute(
                "UPDATE translate_cache SET source_lang=?,target_lang=?,backend=?,src_text=? "
                "WHERE cache_key=?",
                (
                    str(body.get("source_lang") or "auto"),
                    str(body.get("target_lang") or "zh-CN"),
                    result.backend,
                    result.text,
                    key,
                ),
            )
            conn.commit()
        out = {**result.to_dict(), "source": source}
        publish_event("translate", out)
        return out

    def translate_backend_test(self, body: dict) -> dict:
        kind = str(body.get("kind") or "")
        if kind not in BACKEND_KINDS:
            raise _bad("invalid_backend_kind", f"kind 必须是 {BACKEND_KINDS} 之一")
        # 测试不走缓存/上下文，翻一句固定探针
        return self.translate_text(
            {"text": "こんにちは", "source_lang": "ja", "target_lang": "zh-CN", "backend": kind},
            source="backend_test",
        )

    # -- Ren'Py 整包机翻流水线（issue #240 T1） ---------------------------
    # 启动前批量翻译 game/tl/<模板>/ 并写回独立 gga_<目标> 目录，与 Luna
    # 实时线互不沾边（docs/translation-boundary.md）。进度轮询 status 即可。
    _PIPELINE_PROMPT_LANGS = {
        "zh_hans": "简体中文",
        "zh_hant": "繁體中文",
        "en": "英语",
        "ja": "日语",
        "ko": "韩语",
        "ru": "俄语",
    }

    def _default_pipeline_translator(self, target: str, backend: str):
        """生产默认的批量译文函数：内置翻译层包成降级链，不经 Luna。

        测试经 pipeline_translator 注入假后端，不会走到这里；这里也绝不
        绕过内置层的配置（未启用就 409 明说，不静默换后端）。链的次序：
        指定后端打头，其余启用的按 priority 跟上；每个后端的原始拒答交给
        BatchChainTranslator 检出并减半重试，连续失败达阈值切下一个，事件
        进进度流。逐条调用 refusal_retry=False——批次级重试在链上做。
        """
        if backend not in BACKEND_KINDS:
            raise _bad("invalid_backend_kind", f"kind 必须是 {BACKEND_KINDS} 之一")
        enabled = {c.kind: c for c in self._translate_configs() if c.enabled}
        if backend not in enabled:
            raise ApiError(
                409,
                "backend_disabled",
                f"后端 {backend} 没有启用；先在翻译设置里启用并配置好，再跑整包翻译",
            )
        svc = self._translate_service()
        lang = self._PIPELINE_PROMPT_LANGS.get(target, target)

        def endpoint_for(kind: str) -> ChainEndpoint:
            def translate(text: str, use_context: bool) -> str:
                return svc.translate(
                    text,
                    target_lang=lang,
                    backend=kind,
                    use_context=use_context,
                    refusal_retry=False,
                ).translation

            return ChainEndpoint(name=kind, translate=translate)

        rest = [k for k in sorted(enabled, key=lambda k: enabled[k].priority) if k != backend]
        endpoints = [endpoint_for(backend)] + [endpoint_for(k) for k in rest]
        try:
            chain_cfg = load_chain_config(self.ws.db_path)
        except ValueError:
            chain_cfg = {}
        chain = BatchChainTranslator(
            endpoints,
            refusal_threshold=int(chain_cfg.get("refusal_threshold") or 3),
            on_event=lambda data: publish_event("translate_pipeline", data),
        )
        return chain.translate_batch

    def pipeline_start(self, body: dict) -> dict:
        game = self.zone_path(body.get("game"), ("games", "extracted"), field="game", kind="dir")
        target = str(body.get("target") or "zh_hans").strip()
        backend = str(body.get("backend") or "").strip()
        template = str(body.get("template") or "").strip()
        try:
            renpy_pipeline.validate_target(target)
        except renpy_pipeline.PipelineError as e:
            raise ApiError(e.status, e.code, str(e)) from e
        if not template:
            templates = renpy_pipeline.list_templates(game)
            if not templates:
                raise ApiError(
                    404,
                    "no_translate_template",
                    "这个游戏目录下没找到 Ren'Py 翻译模板（game/tl/<语言>/ 里有 .rpy）。"
                    "先用 Ren'Py SDK 生成翻译模板，再跑整包翻译",
                )
            if len(templates) > 1:
                raise _bad(
                    "template_ambiguous",
                    f"找到多个翻译模板（{'、'.join(templates)}），请用 template 参数指定一个",
                )
            template = templates[0]
        # 每游戏术语表在开跑前先验：坏文件 422，不带病进流水线（运行中的
        # 漏翻校验由流水线自己做）。
        try:
            glossary = load_glossary(game)
        except GlossaryError as e:
            raise ApiError(422, "invalid_glossary", str(e)) from e
        with self._pipeline_lock:
            if self._pipeline_thread is not None and self._pipeline_thread.is_alive():
                raise ApiError(
                    409, "pipeline_running", "已有一条整包翻译流水线在跑；等它完成或先取消"
                )
            run_id = renpy_pipeline.run_id_for(game, template, target)
            existing = renpy_pipeline.load_status(self.ws.db_path, run_id)
            if (
                existing
                and existing["status"] == "completed"
                and existing["patch"]
                and Path(existing["patch"]).is_file()
            ):
                raise ApiError(
                    409,
                    "pipeline_completed",
                    "这个游戏的目标语言补丁已经生成且还在游戏里；要重做先回滚，或换个目标语言",
                )
            builder = self._pipeline_translator or self._default_pipeline_translator
            try:
                batch_fn = builder(target, backend)
                pipe = renpy_pipeline.TranslatePipeline(
                    game=game,
                    template=template,
                    target=target,
                    translate_batch=batch_fn,
                    db_path=self.ws.db_path,
                    backups_dir=self.ws.root / "backups",
                    backend=backend,
                    game_name=self.rel(game) or game.name,
                    glossary=glossary,
                    on_event=lambda data: publish_event("translate_pipeline", data),
                )
            except renpy_pipeline.PipelineError as e:
                raise ApiError(e.status, e.code, str(e)) from e
            self._pipeline = pipe
            _ACTIVE_PIPELINE_IDS.add(pipe.run_id)

            def worker():
                try:
                    pipe.run()
                finally:
                    _ACTIVE_PIPELINE_IDS.discard(pipe.run_id)

            self._pipeline_thread = threading.Thread(
                target=worker, daemon=True, name="translate-pipeline"
            )
            self._pipeline_thread.start()
        return pipe.status() | {"accepted": True}

    def pipeline_status(self, query: dict) -> dict:
        run_id = str((query.get("run_id") or [""])[0]).strip()
        if not run_id:
            latest = renpy_pipeline.latest_status(self.ws.db_path)
            if latest is not None:
                run_id = latest["run_id"]
        status = renpy_pipeline.load_status(self.ws.db_path, run_id) if run_id else None
        if status is None:
            raise ApiError(
                404,
                "pipeline_not_found",
                "还没有整包翻译流水线记录；先 POST /api/translate/pipeline/start",
            )
        return status

    # -- 每游戏术语表（#240 E 线）：glossary.json 放游戏目录根 -------------
    def _glossary_game_dir(self, source) -> Path:
        # GET 的 query 是 parse_qs 形态（值是列表），PUT 的 body 是普通 dict
        game = (source or {}).get("game") if isinstance(source, dict) else None
        if isinstance(game, list):
            game = game[0] if game else ""
        game = str(game or "").strip()
        return self.zone_path(game, ("games", "extracted"), field="game", kind="dir")

    def translate_glossary_get(self, query: dict) -> dict:
        game_dir = self._glossary_game_dir(query)
        path = glossary_path(game_dir)
        try:
            data = load_glossary(game_dir)
        except GlossaryError as e:
            raise ApiError(422, "invalid_glossary", str(e)) from e
        return {"glossary": data, "exists": path.is_file()}

    def translate_glossary_put(self, body: dict) -> dict:
        game_dir = self._glossary_game_dir(body)
        raw = body.get("glossary")
        if not isinstance(raw, dict):
            raise _bad("invalid_glossary", "glossary 必须是对象：术语 → 固定译法")
        try:
            saved = save_glossary(game_dir, raw)
        except GlossaryError as e:
            raise ApiError(422, "invalid_glossary", str(e)) from e
        return {"glossary": saved, "exists": True}

    def pipeline_cancel(self, body: dict) -> dict:
        run_id = str(body.get("run_id") or "").strip()
        with self._pipeline_lock:
            pipe = self._pipeline
            thread = self._pipeline_thread
        if pipe is None or thread is None or not thread.is_alive():
            raise ApiError(
                409,
                "pipeline_not_running",
                "当前没有在跑的整包翻译流水线；中断/取消/失败过的重新开始会自动续翻",
            )
        if run_id and pipe.run_id != run_id:
            raise ApiError(409, "pipeline_not_running", f"在跑的流水线不是这条：{run_id}")
        pipe.cancel()
        # 协作式取消不等待：后端可能还卡在当前批次，请求立即返回，
        # 状态由 status 轮询确认；翻好的进度已落库，不会丢。
        status = renpy_pipeline.load_status(self.ws.db_path, pipe.run_id) or {}
        if status.get("status") == "running":
            status = status | {
                "detail": "已请求取消，当前批次结束后停止；轮询 status 确认，进度不会丢"
            }
        return status | {"cancel_requested": True}

    def pipeline_rollback(self, body: dict) -> dict:
        with self._pipeline_lock:
            pipe = self._pipeline
            thread = self._pipeline_thread
        if pipe is not None and thread is not None and thread.is_alive():
            raise ApiError(409, "pipeline_running", "流水线还在跑；先取消或等它完成再回滚")
        run_id = str(body.get("run_id") or "").strip()
        if not run_id:
            latest = renpy_pipeline.latest_status(self.ws.db_path)
            if latest is None:
                raise ApiError(404, "pipeline_not_found", "没有整包翻译流水线记录，没有东西可回滚")
            run_id = latest["run_id"]
        try:
            return renpy_pipeline.rollback_patch(self.ws.db_path, run_id, self.ws.root / "backups")
        except renpy_pipeline.PipelineError as e:
            raise ApiError(e.status, e.code, str(e)) from e

    def pipeline_sample(self, query: dict) -> dict:
        run_id = str((query.get("run_id") or [""])[0]).strip()
        if not run_id:
            latest = renpy_pipeline.latest_status(self.ws.db_path)
            if latest is None:
                raise ApiError(
                    404,
                    "pipeline_not_found",
                    "还没有整包翻译流水线记录，没有东西可抽检",
                )
            run_id = latest["run_id"]
        try:
            return renpy_pipeline.sample_units(
                self.ws.db_path,
                run_id,
                (query.get("count") or ["10"])[0],
                seed=(query.get("seed") or [""])[0] or None,
            )
        except renpy_pipeline.PipelineError as e:
            raise ApiError(e.status, e.code, str(e)) from e

    def _on_source_text(self, text: str, source: str) -> None:
        publish_event("translate_source", {"text": text, "source": source})
        try:
            self.translate_text({"text": text}, source=source)
        except ApiError as e:
            publish_event(
                "translate_error",
                {"text": text, "source": source, "code": e.code, "detail": str(e)},
            )

    def clipboard_status(self) -> dict:
        scope = chain_scope(self._translate_configs())
        if self._clipboard is None:
            return ClipboardWatcher(lambda t: None, scope=scope).status() | {"running": False}
        self._clipboard.scope = scope
        return self._clipboard.status()

    def clipboard_start(self, body: dict | None = None) -> dict:
        # B3 云确认门：剪贴板内容会自动送去翻译，链里有云后端时
        # 必须用户显式确认过（confirm=true）才启动，不静默外发。
        configs = self._translate_configs()
        scope = chain_scope(configs)
        if scope == "none":
            # G5：默认全关时点了剪贴板开，以前监听照起、每条复制都静默失败。
            # 这里明说并指路，不替用户启用任何后端。
            raise ApiError(
                409,
                "clipboard_no_backend_enabled",
                "还没启用任何翻译后端，剪贴板监听开了也翻不出来。"
                "先在下面勾一个后端；只勾 Ollama（地址是 127.0.0.1 / localhost）时，"
                "原文只在本机翻、不会外发。",
                {"scope": "none"},
            )
        if scope == "cloud" and not (body or {}).get("confirm"):
            enabled = [c for c in configs if c.enabled]
            kinds = "、".join(c.kind for c in enabled)
            raise ApiError(
                409,
                "clipboard_cloud_confirm_required",
                f"剪贴板翻译会把复制的文本发到云端后端（{kinds}）。"
                "确认要开启请带 confirm=true 重新请求；只用本地 Ollama 则不用确认。",
                {
                    "scope": "cloud",
                    # 只列真正会外发的后端：混合链里的本机 Ollama 不进去
                    "kinds": [c.kind for c in enabled if backend_scope(c) == "cloud"],
                },
            )
        if self._clipboard is None:
            self._clipboard = ClipboardWatcher(
                lambda t: self._on_source_text(t, "clipboard"), scope=scope
            )
        self._clipboard.scope = scope
        return self._clipboard.start()

    def clipboard_stop(self) -> dict:
        if self._clipboard is None:
            return self.clipboard_status()
        return self._clipboard.stop()

    # -- Agent：ACP 可插拔内核（issue #56） --------------------------------
    def agent_kernels(self) -> dict:
        return self._agent.kernels()

    def _kernel_id(self, body: dict) -> str:
        kernel_id = body.get("id")
        if not isinstance(kernel_id, str) or not kernel_id.strip():
            raise _bad("invalid_kernel", "id 必须是非空字符串")
        return kernel_id.strip()

    def agent_kernel_install(self, body: dict) -> dict:
        try:
            return self._kernel_setup.start_install(self._kernel_id(body))
        except ValueError as e:
            raise _bad("unknown_kernel", str(e)) from e

    def agent_kernel_login(self, body: dict) -> dict:
        try:
            return self._kernel_setup.start_login(self._kernel_id(body))
        except ValueError as e:
            raise _bad("unknown_kernel", str(e)) from e

    def agent_kernel_test(self, body: dict) -> dict:
        try:
            return self._kernel_setup.test(self._kernel_id(body))
        except ValueError as e:
            raise _bad("unknown_kernel", str(e)) from e

    def agent_session_create(self, body: dict) -> dict:
        kernel_id = body.get("kernel_id")
        if kernel_id is not None and not isinstance(kernel_id, str):
            raise _bad("invalid_kernel", "kernel_id 必须是字符串")
        model_id = body.get("model_id")
        if model_id is not None and not isinstance(model_id, str):
            raise _bad("invalid_model_id", "model_id 必须是字符串")
        try:
            session = (
                self._agent.create(kernel_id or None, model_id=model_id)
                if model_id
                else self._agent.create(kernel_id or None)
            )
        except AcpError as e:
            if "内核不支持模型" in str(e):
                raise _bad("invalid_model_id", str(e)) from e
            raise ApiError(503, "agent_kernel_unavailable", str(e)) from e
        return {"session": session.public()}

    def agent_session_model(self, session_id: str, body: dict) -> dict:
        model_id = body.get("model_id")
        if not isinstance(model_id, str) or not model_id.strip():
            raise _bad("invalid_model_id", "model_id 必须是非空字符串")
        try:
            session = self._agent.set_model(session_id, model_id)
        except AcpError as e:
            status = 404 if "没有这个" in str(e) else 409
            raise ApiError(status, "agent_model_rejected", str(e)) from e
        return {"session": session.public()}

    def agent_session_get(self, session_id: str, query: dict) -> dict:
        raw = (query.get("after_seq") or ["0"])[0]
        try:
            after_seq = max(0, int(raw))
        except ValueError:
            raise _bad("invalid_after_seq", "after_seq 必须是非负整数") from None
        try:
            session = self._agent.get(session_id)
        except AcpError as e:
            raise ApiError(404, "agent_session_not_found", str(e)) from e
        return {"session": session.public(after_seq)}

    def agent_session_prompt(self, session_id: str, body: dict) -> dict:
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise _bad("invalid_text", "text 不能为空")
        if len(text) > 20000:
            raise _bad("invalid_text", "text 太长（上限 20000 字）")
        handoff = body.get("handoff")
        if handoff is not None and not isinstance(handoff, str):
            raise _bad("invalid_text", "handoff 必须是字符串")
        if handoff and len(handoff) > 24000:
            raise _bad("invalid_text", "handoff 太长（上限 24000 字）")
        try:
            session = self._agent.prompt(session_id, text, handoff=handoff or None)
        except AcpError as e:
            status = 404 if "没有这个" in str(e) else 409
            raise ApiError(status, "agent_prompt_rejected", str(e)) from e
        return {"session": session.public()}

    def agent_session_permission(self, session_id: str, body: dict) -> dict:
        request_id = body.get("request_id")
        if not isinstance(request_id, str) or not request_id:
            raise _bad("invalid_request_id", "request_id 不能为空")
        option_id = body.get("option_id")  # None = 用户拒绝
        if option_id is not None and not isinstance(option_id, str):
            raise _bad("invalid_option_id", "option_id 必须是字符串或 null")
        try:
            session = self._agent.resolve_permission(session_id, request_id, option_id)
        except AcpError as e:
            raise ApiError(409, "agent_permission_stale", str(e)) from e
        return {"session": session.public()}

    def agent_session_cancel(self, session_id: str) -> dict:
        try:
            session = self._agent.cancel(session_id)
        except AcpError as e:
            raise ApiError(404, "agent_session_not_found", str(e)) from e
        return {"session": session.public()}

    def agent_session_close(self, session_id: str) -> dict:
        try:
            session = self._agent.close(session_id)
        except AcpError as e:
            raise ApiError(404, "agent_session_not_found", str(e)) from e
        return {"session": session.public()}


def _search_not_configured():
    raise ApiError(
        501,
        "localization_search_not_configured",
        "在线搜现成汉化还没有资源站 fetch 源。把资源站文案贴到文案解析里，"
        "链接/提取码/质量排序那半边是真的。",
    )


def _pan_cmd_from_env() -> list[str] | None:
    raw = os.environ.get("GG_AGENT_PAN_ENGINE", "").strip()
    if not raw:
        # 桌面壳双击启动时不会显式注入 GG_AGENT_PAN_ENGINE；从本机配置读
        # pan_engine_cmd（%APPDATA%/gg-agent/settings.json），避免扫码按钮
        # 直接报 pan_engine_not_configured、二维码弹不出来。
        cfg = default_config_path().parent / "settings.json"
        if cfg.is_file():
            try:
                raw = str(
                    json.loads(cfg.read_text(encoding="utf-8")).get("pan_engine_cmd") or ""
                ).strip()
            except (OSError, ValueError):
                raw = ""
    return shlex.split(raw) if raw else None


def make_server(
    port: int = 0,
    token: str | None = None,
    workspace: Workspace | str | Path | None = None,
    pan_cmd: list[str] | None = None,
    crypto=None,
    builtin_path: str | Path | None = None,
    watch_stable_seconds: float = 10.0,
    watch_interval: float = 2.0,
    quarantine_token_ttl_seconds: float = QUARANTINE_TOKEN_TTL_SECONDS,
    workspace_config: str | Path | None = None,
    workspace_source: str = "explicit",
    locale_configured: dict | None = None,
    locale_search_dirs: list | None = None,
    vndb_client=None,
    agent_env: dict | None = None,
    pipeline_translator=None,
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
            crypto=crypto,
            builtin_path=builtin_path,
            watch_stable_seconds=watch_stable_seconds,
            watch_interval=watch_interval,
            quarantine_token_ttl_seconds=quarantine_token_ttl_seconds,
            # 显式传配置路径才落盘；GG_AGENT_CONFIG 环境变量也算显式。
            # 都不给就纯内存，测试不会写用户真实配置。
            workspace_config=workspace_config
            if workspace_config is not None
            else (os.environ.get("GG_AGENT_CONFIG") or None),
            workspace_source=workspace_source,
            locale_configured=locale_configured,
            locale_search_dirs=locale_search_dirs,
            vndb_client=vndb_client,
            agent_env=agent_env,
            pipeline_translator=pipeline_translator,
        )

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # 不往 stderr 打请求行，避免日志带敏感路径
            pass

        def _cors(self) -> None:
            origin = self.headers.get("Origin") or ""
            if origin in _ALLOWED_ORIGINS:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")

        def _drain_small_body(self) -> None:
            """鉴权失败提前回 401 前把小请求体读掉：不读完就关连接，Windows 会发 RST，
            客户端偶发 ConnectionAbortedError 看不到 401。超大/流式请求体不读，直接断开。"""
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return
            if 0 < length <= 1024 * 1024 and not self.headers.get("Transfer-Encoding"):
                with contextlib.suppress(OSError):
                    remaining = length
                    while remaining > 0:
                        chunk = self.rfile.read(min(65536, remaining))
                        if not chunk:
                            break
                        remaining -= len(chunk)

        def _send(self, code: int, obj, headers: dict | None = None) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self._cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _error(self, e: ApiError) -> None:
            self._send(
                e.status, {"error": {"code": e.code, "message": e.message, "details": e.details}}
            )

        def _wallpaper_media(self, wid: str, head_only: bool) -> None:
            try:
                with app.wallpapers.stream_guard(wid):
                    found = app.wallpapers.file_path(wid)
                    if found is None:
                        raise ApiError(404, "not_found", "壁纸文件不存在或已被移除")
                    media_path, item = found
                    size = media_path.stat().st_size
                    try:
                        rng = parse_range(self.headers.get("Range"), size)
                    except RangeError:
                        self.send_response(416)
                        self._cors()
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        self.close_connection = True
                        return
                    status = 206 if rng is not None else 200
                    start, end = rng if rng is not None else (0, size - 1)
                    count = end - start + 1
                    self.send_response(status)
                    self._cors()
                    self.send_header("Content-Type", item.get("mime") or "application/octet-stream")
                    self.send_header("Content-Length", str(count))
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Cache-Control", "private, max-age=3600")
                    if rng is not None:
                        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True
                    if head_only:
                        return
                    with open(media_path, "rb") as f:
                        f.seek(start)
                        remaining = count
                        # 循环内检查卸载标记：一旦开始卸载立即中断发送并关闭文件句柄，
                        # 避免 Windows 下流式响应持锁导致 rename 进隔离区报 WinError 32
                        while remaining > 0 and not app.wallpapers.is_deleting(wid):
                            buf = f.read(min(512 * 1024, remaining))
                            if not buf:
                                break
                            self.wfile.write(buf)
                            remaining -= len(buf)
            except WallpaperError as e:
                raise ApiError(e.status, e.code, e.message) from e
            except (ConnectionError, BrokenPipeError, OSError):
                pass

        def _wallpaper_site(
            self, wid: str, site_key: str, encoded_rel: str, head_only: bool
        ) -> None:
            """网页类壁纸站点静态资源：能力路径鉴权，支持 Range，CSP 限制只连自己。"""
            rel = urllib.parse.unquote(encoded_rel)
            try:
                with app.wallpapers.stream_guard(wid):
                    found = app.wallpapers.site_file_path(wid, site_key, rel)
                    if found is None:
                        raise ApiError(404, "not_found", "壁纸资源不存在或已被移除")
                    asset_path, _item, mime = found
                    # HTML 注入 Wallpaper Engine 宿主属性桥（默认属性值来自 project.json），
                    # 注入后整段返回，不走 Range；音视频等其它资源仍走 Range 流式读取。
                    body_html: bytes | None = None
                    if mime.startswith("text/html"):
                        try:
                            raw = asset_path.read_bytes()
                        except OSError:
                            raw = None
                        if raw is not None and len(raw) <= 8 * 1024 * 1024:
                            body_html = inject_site_host(raw, app.wallpapers.site_host_props(wid))
                    size = len(body_html) if body_html is not None else asset_path.stat().st_size
                    rng = None
                    if body_html is None:
                        try:
                            rng = parse_range(self.headers.get("Range"), size)
                        except RangeError:
                            self.send_response(416)
                            self.send_header("Content-Range", f"bytes */{size}")
                            self.send_header("Content-Length", "0")
                            self.send_header("Connection", "close")
                            self.end_headers()
                            self.close_connection = True
                            return
                    status = 206 if rng is not None else 200
                    start, end = rng if rng is not None else (0, max(0, size - 1))
                    count = (end - start + 1) if size else 0
                    self.send_response(status)
                    self.send_header("Content-Type", mime)
                    self.send_header("Content-Length", str(count))
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header(
                        "Cache-Control",
                        "no-store" if mime.startswith("text/html") else "private, max-age=3600",
                    )
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Content-Security-Policy", SITE_CSP)
                    if rng is not None:
                        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True
                    if head_only or count == 0:
                        return
                    if body_html is not None:
                        self.wfile.write(body_html)
                        return
                    with open(asset_path, "rb") as f:
                        f.seek(start)
                        remaining = count
                        # 与媒体流相同：卸载开始立即中断并释放句柄（防 Windows 文件占用）
                        while remaining > 0 and not app.wallpapers.is_deleting(wid):
                            buf = f.read(min(512 * 1024, remaining))
                            if not buf:
                                break
                            self.wfile.write(buf)
                            remaining -= len(buf)
            except WallpaperError as e:
                raise ApiError(e.status, e.code, e.message) from e
            except (ConnectionError, BrokenPipeError, OSError):
                pass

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
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "X-GG-Token, Content-Type")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _dispatch(self, method: str) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            query = urllib.parse.parse_qs(parsed.query)
            provided_token = self.headers.get("X-GG-Token") or ""
            # <video src> / CSS url() 带不了自定义头：仅壁纸媒体 GET/HEAD 允许 ?token= 兜底
            is_wp_media = method in ("GET", "HEAD") and bool(
                re.fullmatch(r"/api/wallpapers/[0-9a-f]{16}/file", path)
            )
            # 网页壁纸站点资源：iframe 内相对路径请求带不了 X-GG-Token，改用路径里的
            # 每张壁纸随机的 site_key（能力 URL）鉴权，只读 GET/HEAD，处理器内校验。
            is_wp_site_asset = method in ("GET", "HEAD") and bool(
                re.fullmatch(r"/api/wallpapers/[0-9a-f]{16}/site/[0-9a-f]{32}/.+", path)
            )
            if is_wp_site_asset:
                provided_token = token
            elif is_wp_media and not provided_token:
                provided_token = (query.get("token") or [""])[0]
            if not secrets.compare_digest(provided_token, token):
                if method in ("POST", "PUT", "PATCH"):
                    self._drain_small_body()
                return self._error(ApiError(401, "unauthorized", "token 缺失或不对"))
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
                wp_file = re.fullmatch(r"/api/wallpapers/([0-9a-f]{16})/file", path)
                if path == "/api/wallpapers" and method == "GET":
                    return self._send(200, {"items": app.wallpapers.list()})
                if path == "/api/wallpapers/jobs" and method == "GET":
                    return self._send(200, {"jobs": app.wallpapers.list_jobs()})
                wp_job = re.fullmatch(r"/api/wallpapers/jobs/([0-9a-f]{16})", path)
                if wp_job and method == "GET":
                    job = app.wallpapers.get_job(wp_job.group(1))
                    if job is None:
                        raise ApiError(404, "not_found", "卸载任务不存在或已过期")
                    return self._send(200, {"job": job})
                wp_site_asset = re.fullmatch(
                    r"/api/wallpapers/([0-9a-f]{16})/site/([0-9a-f]{32})/(.+)", path
                )
                if wp_site_asset and method in ("GET", "HEAD"):
                    return self._wallpaper_site(
                        wp_site_asset.group(1),
                        wp_site_asset.group(2),
                        wp_site_asset.group(3),
                        head_only=method == "HEAD",
                    )
                if path == "/api/wallpapers/site/begin" and method == "POST":
                    body = self._body()
                    return self._send(201, app.wallpapers.begin_site(str(body.get("name") or "")))
                wp_site_file = re.fullmatch(r"/api/wallpapers/site/([0-9a-f]{16})/file", path)
                if wp_site_file and method == "POST":
                    length = int(self.headers.get("Content-Length") or 0)
                    try:
                        saved = app.wallpapers.save_site_file(
                            wp_site_file.group(1),
                            (query.get("key") or [""])[0],
                            (query.get("path") or [""])[0],
                            self.rfile,
                            length,
                        )
                    except WallpaperError as e:
                        raise ApiError(e.status, e.code, e.message) from e
                    return self._send(201, {"file": saved})
                wp_site_commit = re.fullmatch(r"/api/wallpapers/site/([0-9a-f]{16})/commit", path)
                if wp_site_commit and method == "POST":
                    body = self._body()
                    try:
                        item = app.wallpapers.commit_site(
                            wp_site_commit.group(1),
                            str(body.get("key") or ""),
                            name=str(body.get("name") or ""),
                            entry=str(body.get("entry") or "index.html"),
                            poster=body.get("poster", ""),
                            width=body.get("width") if isinstance(body.get("width"), int) else 0,
                            height=body.get("height") if isinstance(body.get("height"), int) else 0,
                        )
                    except WallpaperError as e:
                        raise ApiError(e.status, e.code, e.message) from e
                    return self._send(201, {"item": item})
                wp_site_abort = re.fullmatch(r"/api/wallpapers/site/([0-9a-f]{16})/abort", path)
                if wp_site_abort and method == "POST":
                    body = self._body()
                    try:
                        app.wallpapers.abort_site(
                            wp_site_abort.group(1), str(body.get("key") or "")
                        )
                    except WallpaperError as e:
                        raise ApiError(e.status, e.code, e.message) from e
                    return self._send(200, {"ok": True})
                if wp_file and method in ("GET", "HEAD"):
                    return self._wallpaper_media(wp_file.group(1), head_only=method == "HEAD")
                if path == "/api/wallpapers/upload" and method == "POST":
                    length = int(self.headers.get("Content-Length") or 0)
                    try:
                        item = app.wallpapers.save_stream(
                            self.rfile,
                            length,
                            name=(query.get("name") or [""])[0],
                            kind=(query.get("kind") or [""])[0],
                            width=int((query.get("width") or ["0"])[0] or 0),
                            height=int((query.get("height") or ["0"])[0] or 0),
                        )
                    except WallpaperError as e:
                        raise ApiError(e.status, e.code, e.message) from e
                    return self._send(201, {"item": item})
                if path == "/api/wallpapers/meta" and method == "POST":
                    body = self._body()
                    try:
                        item = app.wallpapers.set_meta(
                            str(body.get("id") or ""),
                            poster=body.get("poster", ""),
                            width=body.get("width") if isinstance(body.get("width"), int) else None,
                            height=body.get("height")
                            if isinstance(body.get("height"), int)
                            else None,
                        )
                    except WallpaperError as e:
                        raise ApiError(e.status, e.code, e.message) from e
                    if item is None:
                        raise ApiError(404, "not_found", "壁纸不存在或已被移除")
                    return self._send(200, {"item": item})
                if path == "/api/wallpapers/delete" and method == "POST":
                    body = self._body()
                    wid = str(body.get("id") or "")
                    if (query.get("sync") or [""])[0] == "1":
                        if not app.wallpapers.delete(wid):
                            raise ApiError(404, "not_found", "壁纸不存在或已被移除")
                        return self._send(200, {"ok": True, "id": wid})
                    try:
                        job = app.wallpapers.start_delete(wid)
                    except WallpaperError as e:
                        raise ApiError(e.status, e.code, e.message) from e
                    return self._send(202, {"job": job})

                body = self._body() if method in ("POST", "PATCH", "PUT") else {}
                job_match = re.fullmatch(
                    r"/api/jobs/([0-9a-f]+)(?:/(cancel|retry|share-password|remember-password))?",
                    path,
                )
                agent_match = re.fullmatch(
                    r"/api/agent/sessions/([0-9a-f]+)(?:/(prompt|permission|model|cancel|close))?",
                    path,
                )
                if agent_match:
                    sid, action = agent_match.group(1), agent_match.group(2)
                    if action is None and method == "GET":
                        return self._send(200, app.agent_session_get(sid, query))
                    if action == "prompt" and method == "POST":
                        return self._send(202, app.agent_session_prompt(sid, body))
                    if action == "model" and method == "POST":
                        return self._send(200, app.agent_session_model(sid, body))
                    if action == "permission" and method == "POST":
                        return self._send(200, app.agent_session_permission(sid, body))
                    if action == "cancel" and method == "POST":
                        return self._send(200, app.agent_session_cancel(sid))
                    if action == "close" and method == "POST":
                        return self._send(200, app.agent_session_close(sid))
                    raise ApiError(405, "method_not_allowed", f"{path} 不支持 {method}")
                saves_match = re.fullmatch(
                    r"/api/library/games/(.+)/saves"
                    r"(?:/(locations|backup|backups|restore(?:/(plan|confirm))?))?",
                    path,
                )
                if saves_match:
                    game_name = urllib.parse.unquote(saves_match.group(1))
                    action, sub = saves_match.group(2), saves_match.group(3)
                    if action is None and method == "GET":
                        return self._send(200, app.game_saves(game_name))
                    if action == "locations" and method == "POST":
                        return self._send(200, app.add_save_location(game_name, body))
                    if action == "backup" and method == "POST":
                        return self._send(201, app.create_save_backup(game_name, body))
                    if action == "backups" and method == "GET":
                        return self._send(200, app.list_save_backups(game_name))
                    if action == "restore/plan" and sub == "plan" and method == "POST":
                        return self._send(200, app.save_restore_plan(game_name, body))
                    if action == "restore/confirm" and sub == "confirm" and method == "POST":
                        return self._send(200, app.save_restore_confirm(body))
                    if action == "restore" and sub is None and method == "POST":
                        return self._send(200, app.save_restore_execute(body))
                    raise ApiError(405, "method_not_allowed", f"{path} 不支持 {method}")
                meta_match = re.fullmatch(r"/api/library/games/(.+)/meta", path)
                if meta_match:
                    # <name> 是单个目录名（URL 编码）；解码后含分隔符等
                    # 由 validate_game_name 拒绝，%2F 也逃不出去。
                    game_name = urllib.parse.unquote(meta_match.group(1))
                    if method == "GET":
                        return self._send(200, app.game_meta(game_name))
                    if method == "PATCH":
                        return self._send(200, app.update_game_meta(game_name, body))
                    raise ApiError(405, "method_not_allowed", f"{path} 不支持 {method}")
                pwd_match = re.fullmatch(r"/api/passwords/([0-9]+)/(reveal|delete)", path)
                if pwd_match:
                    # 删除也走 POST：PATCH 只为 meta 的部分更新开，
                    # 为一个端点再开 DELETE 不值当。
                    if method != "POST":
                        raise ApiError(405, "method_not_allowed", f"{path} 不支持 {method}")
                    if pwd_match.group(2) == "reveal":
                        # 唯一的明文出口：显式 POST、token 门在上面、响应
                        # 禁止任何缓存落盘，请求行本身不记日志（log_message 空）。
                        return self._send(
                            200,
                            app.password_reveal(pwd_match.group(1)),
                            {"Cache-Control": "no-store", "Pragma": "no-cache"},
                        )
                    return self._send(200, app.password_delete(pwd_match.group(1)))
                job_match = re.fullmatch(
                    r"/api/jobs/([0-9a-f]+)(?:/(cancel|retry|share-password|remember-password))?",
                    path,
                )
                routes = {
                    ("GET", "/api/status"): lambda: (200, app.status()),
                    ("GET", "/api/agent/kernels"): lambda: (200, app.agent_kernels()),
                    ("GET", "/api/agent/mcp-plans"): lambda: (200, app.agent_mcp_plans()),
                    ("POST", "/api/agent/mcp-plans/confirm"): lambda: (
                        200,
                        app.agent_mcp_plan_confirm(body),
                    ),
                    ("POST", "/api/agent/mcp-plans/cancel"): lambda: (
                        200,
                        app.agent_mcp_plan_cancel(body),
                    ),
                    ("POST", "/api/agent/kernels/install"): lambda: (
                        202,
                        app.agent_kernel_install(body),
                    ),
                    ("POST", "/api/agent/kernels/login"): lambda: (
                        202,
                        app.agent_kernel_login(body),
                    ),
                    ("POST", "/api/agent/kernels/test"): lambda: (200, app.agent_kernel_test(body)),
                    ("POST", "/api/agent/sessions"): lambda: (
                        201,
                        app.agent_session_create(body),
                    ),
                    ("GET", "/api/workspaces"): lambda: (200, app.workspaces()),
                    ("POST", "/api/workspaces/open"): lambda: (200, app.open_workspace(body)),
                    ("POST", "/api/workspaces/check"): lambda: (200, app.workspace_check(body)),
                    ("POST", "/api/library/open-location"): lambda: (
                        200,
                        app.open_location(body),
                    ),
                    ("GET", "/api/files"): lambda: (
                        200,
                        {"files": app.files((query.get("zone") or ["downloads"])[0])},
                    ),
                    ("GET", "/api/library/games"): lambda: (200, {"games": app.games()}),
                    ("POST", "/api/library/scan"): lambda: (200, {"games": app.scan()}),
                    ("GET", "/api/library/storage"): lambda: (200, app.storage()),
                    ("GET", "/api/library/junk"): lambda: (200, {"junk": app.junk()}),
                    ("POST", "/api/library/deploy"): lambda: (200, app.deploy(body)),
                    ("POST", "/api/library/prelaunch"): lambda: (200, app.prelaunch(body)),
                    ("GET", "/api/library/locale-tools"): lambda: (200, app.locale_tools()),
                    ("POST", "/api/library/launch/plan"): lambda: (200, app.launch_plan(body)),
                    ("POST", "/api/library/launch"): lambda: (200, app.launch(body)),
                    ("GET", "/api/library/launch/profile"): lambda: (
                        200,
                        app.launch_profile_get(query),
                    ),
                    ("POST", "/api/library/launch/profile"): lambda: (
                        200,
                        app.launch_profile_save(body),
                    ),
                    ("POST", "/api/library/launch/feedback"): lambda: (
                        200,
                        app.launch_feedback(body),
                    ),
                    ("POST", "/api/extract/plan"): lambda: (200, app.extract_plan(body)),
                    ("POST", "/api/extract/jobs"): lambda: (202, {"job": app.extract_job(body)}),
                    ("GET", "/api/values/inspect"): lambda: (200, app.values_inspect(query)),
                    ("POST", "/api/values/preview"): lambda: (200, app.values_preview(body)),
                    ("POST", "/api/values/apply"): lambda: (200, app.values_apply(body)),
                    ("POST", "/api/values/rollback"): lambda: (200, app.values_rollback(body)),
                    ("GET", "/api/passwords"): lambda: (200, app.passwords()),
                    ("POST", "/api/passwords"): lambda: (201, app.password_add(body)),
                    ("POST", "/api/passwords/check"): lambda: (200, app.password_check()),
                    ("POST", "/api/extract/volumes/repair"): lambda: (
                        200,
                        app.repair_volumes(body),
                    ),
                    ("POST", "/api/extract/volumes/verify"): lambda: (
                        202,
                        {"job": app.verify_volumes_job(body)},
                    ),
                    ("GET", "/api/jobs"): lambda: (200, app.jobs(query)),
                    ("POST", "/api/downloads/detect"): lambda: (
                        200,
                        app.detect_links(str(body.get("text") or "")),
                    ),
                    ("POST", "/api/downloads"): lambda: (202, {"job": app.download_job(body)}),
                    ("GET", "/api/downloads"): lambda: (200, app.downloads()),
                    ("POST", "/api/downloads/qr/start"): lambda: (
                        200,
                        app.qr_start(str(body.get("provider") or "baidu")),
                    ),
                    ("GET", "/api/downloads/qr/status"): lambda: (200, app.qr_status()),
                    ("GET", "/api/downloads/qr/poll"): lambda: (
                        200,
                        app.qr_poll(
                            str((query.get("provider") or [""])[0]),
                            str((query.get("qr_id") or [""])[0]),
                        ),
                    ),
                    ("GET", "/api/downloads/pan-providers"): lambda: (200, app.pan_providers()),
                    ("GET", "/api/pan/providers"): lambda: (200, app.pan_providers()),
                    ("GET", "/api/pan/accounts"): lambda: (200, app.pan_accounts(query)),
                    ("POST", "/api/pan/qr/start"): lambda: (
                        200,
                        app.qr_start(str(body.get("provider") or "baidu")),
                    ),
                    ("POST", "/api/pan/qr/poll"): lambda: (
                        200,
                        app.qr_poll(
                            str(body.get("provider") or ""),
                            str(body.get("qr_id") or body.get("qrId") or ""),
                        ),
                    ),
                    ("GET", "/api/pan/qr/poll"): lambda: (
                        200,
                        app.qr_poll(
                            str((query.get("provider") or [""])[0]),
                            str((query.get("qr_id") or [""])[0]),
                        ),
                    ),
                    ("POST", "/api/pan/login/token"): lambda: (200, app.pan_login_token(body)),
                    ("POST", "/api/pan/login/form"): lambda: (200, app.pan_login_form(body)),
                    ("POST", "/api/pan/web-login/start"): lambda: (
                        200,
                        app.pan_web_login_start(body),
                    ),
                    ("POST", "/api/pan/web-login/poll"): lambda: (
                        200,
                        app.pan_web_login_poll(
                            str(body.get("session") or body.get("sessionId") or "")
                        ),
                    ),
                    ("GET", "/api/pan/web-login/poll"): lambda: (
                        200,
                        app.pan_web_login_poll(str((query.get("session") or [""])[0])),
                    ),
                    ("POST", "/api/pan/web-login/cancel"): lambda: (
                        200,
                        app.pan_web_login_cancel(
                            str(body.get("session") or body.get("sessionId") or "")
                        ),
                    ),
                    ("POST", "/api/pan/logout"): lambda: (200, app.pan_logout(body)),
                    ("POST", "/api/pan/open-external"): lambda: (200, app.pan_open_external(body)),
                    ("POST", "/api/pan/share/open"): lambda: (200, app.pan_share_open(body)),
                    ("POST", "/api/pan/share/list_dir"): lambda: (
                        200,
                        app.pan_share_list_dir(body),
                    ),
                    ("POST", "/api/pan/share/download"): lambda: (
                        202,
                        app.pan_share_download(body),
                    ),
                    ("POST", "/api/pan/share/save"): lambda: (200, app.pan_share_save(body)),
                    ("GET", "/api/pan/engine/tasks"): lambda: (200, app.pan_engine_tasks()),
                    ("GET", "/api/pan/drive/list"): lambda: (200, app.pan_drive_list(query)),
                    ("POST", "/api/pan/drive/download"): lambda: (
                        202,
                        app.pan_drive_download(body),
                    ),
                    ("POST", "/api/pan/tg"): lambda: (200, app.pan_tg(body)),
                    ("POST", "/api/cleanup/plan"): lambda: (200, app.cleanup_plan(body)),
                    ("POST", "/api/cleanup/confirm"): lambda: (200, app.cleanup_confirm(body)),
                    ("POST", "/api/cleanup/execute"): lambda: (200, app.cleanup_execute(body)),
                    ("POST", "/api/actions/plan"): lambda: (200, app.action_plan(body)),
                    ("GET", "/api/actions/plans"): lambda: (200, app.action_plans()),
                    ("POST", "/api/actions/confirm"): lambda: (200, app.action_confirm(body)),
                    ("POST", "/api/actions/execute"): lambda: (200, app.action_execute(body)),
                    ("GET", "/api/quarantine"): lambda: (200, app.quarantine_list()),
                    ("POST", "/api/quarantine/restore/plan"): lambda: (
                        200,
                        app.quarantine_restore_plan(body),
                    ),
                    ("POST", "/api/quarantine/restore/confirm"): lambda: (
                        200,
                        app.quarantine_restore_confirm(body),
                    ),
                    ("POST", "/api/quarantine/restore"): lambda: (
                        200,
                        app.quarantine_restore_execute(body),
                    ),
                    ("POST", "/api/quarantine/purge/plan"): lambda: (
                        200,
                        app.quarantine_purge_plan(body),
                    ),
                    ("POST", "/api/quarantine/purge/confirm"): lambda: (
                        200,
                        app.quarantine_purge_confirm(body),
                    ),
                    ("POST", "/api/quarantine/purge"): lambda: (
                        200,
                        app.quarantine_purge_execute(body),
                    ),
                    ("POST", "/api/uninstall/plan"): lambda: (200, app.uninstall_plan(body)),
                    ("POST", "/api/uninstall/confirm"): lambda: (200, app.uninstall_confirm(body)),
                    ("POST", "/api/uninstall/execute"): lambda: (200, app.uninstall_execute(body)),
                    ("POST", "/api/translate/parse-share"): lambda: (200, app.parse_share(body)),
                    ("POST", "/api/translate/engine"): lambda: (200, app.engine(body)),
                    ("GET", "/api/translate/luna-ws/status"): lambda: (200, app.luna_ws_status()),
                    ("POST", "/api/translate/luna-ws/probe"): lambda: (
                        200,
                        app.luna_ws_probe(body),
                    ),
                    ("POST", "/api/translate/luna-ws/start"): lambda: (
                        200,
                        app.luna_ws_start(body),
                    ),
                    ("POST", "/api/translate/luna-ws/stop"): lambda: (200, app.luna_ws_stop()),
                    ("POST", "/api/translate/luna-config-form"): lambda: (
                        200,
                        app.luna_config_form(body),
                    ),
                    ("POST", "/api/translate/luna-launch"): lambda: (
                        200,
                        app.luna_launch(body),
                    ),
                    ("GET", "/api/translate/models/recommended"): lambda: (
                        200,
                        app.translate_models_recommended(body),
                    ),
                    ("POST", "/api/translate/models/pull"): lambda: (
                        200,
                        app.translate_model_pull_plan(body),
                    ),
                    ("POST", "/api/translate/models/pull/execute"): lambda: (
                        200,
                        app.translate_model_pull_execute(body),
                    ),
                    ("POST", "/api/translate/models/test"): lambda: (
                        200,
                        app.translate_model_test(body),
                    ),
                    ("GET", "/api/translate/startup-check"): lambda: (
                        200,
                        app.translate_startup_check(body),
                    ),
                    ("POST", "/api/translate/search"): _search_not_configured,
                    ("POST", "/api/translate"): lambda: (200, app.translate_text(body)),
                    ("GET", "/api/translate/backends"): lambda: (
                        200,
                        app.translate_backends(),
                    ),
                    ("POST", "/api/translate/backends"): lambda: (
                        200,
                        app.translate_backends_save(body),
                    ),
                    ("POST", "/api/translate/backends/test"): lambda: (
                        200,
                        app.translate_backend_test(body),
                    ),
                    ("GET", "/api/translate/clipboard/status"): lambda: (
                        200,
                        app.clipboard_status(),
                    ),
                    ("POST", "/api/translate/clipboard/start"): lambda: (
                        200,
                        app.clipboard_start(body),
                    ),
                    ("POST", "/api/translate/clipboard/stop"): lambda: (
                        200,
                        app.clipboard_stop(),
                    ),
                    ("POST", "/api/vndb/match"): lambda: (200, app.vndb_match(body)),
                    ("GET", "/api/agent/mcp-servers"): lambda: (200, app.mcp_servers()),
                    ("GET", "/api/prompts"): lambda: (200, app.prompts()),
                    ("GET", "/api/skills"): lambda: (200, app.skills()),
                    ("GET", "/api/catalog"): lambda: (200, app.catalog(query)),
                    ("POST", "/api/prompts"): lambda: (200, app.prompt_save(body)),
                    ("POST", "/api/agent/mcp-servers/toggle"): lambda: (
                        200,
                        app.mcp_server_toggle(body),
                    ),
                    ("POST", "/api/translate/patch-check"): lambda: (
                        200,
                        app.patch_check(body),
                    ),
                    ("POST", "/api/translate/auto-enable"): lambda: (
                        200,
                        app.translate_auto_enable(body),
                    ),
                    ("POST", "/api/translate/pipeline/start"): lambda: (
                        202,
                        app.pipeline_start(body),
                    ),
                    ("GET", "/api/translate/pipeline/status"): lambda: (
                        200,
                        app.pipeline_status(query),
                    ),
                    ("POST", "/api/translate/pipeline/cancel"): lambda: (
                        200,
                        app.pipeline_cancel(body),
                    ),
                    ("POST", "/api/translate/pipeline/rollback"): lambda: (
                        200,
                        app.pipeline_rollback(body),
                    ),
                    ("GET", "/api/translate/pipeline/sample"): lambda: (
                        200,
                        app.pipeline_sample(query),
                    ),
                    ("GET", "/api/translate/glossary"): lambda: (
                        200,
                        app.translate_glossary_get(query),
                    ),
                    ("PUT", "/api/translate/glossary"): lambda: (
                        200,
                        app.translate_glossary_put(body),
                    ),
                }
                if job_match:
                    job_id, action = job_match.group(1), job_match.group(2)
                    if action is None and method == "GET":
                        return self._send(200, {"job": app.job(job_id)})
                    if action == "cancel" and method == "POST":
                        code, cancelled = app.cancel_job(job_id)
                        return self._send(code, {"job": cancelled})
                    if action == "retry" and method == "POST":
                        return self._send(202, {"job": app.retry_job(job_id, body)})
                    if action == "share-password" and method == "POST":
                        return self._send(200, app.share_job_password(job_id))
                    if action == "remember-password" and method == "POST":
                        return self._send(201, app.remember_job_password(job_id))
                    raise ApiError(405, "method_not_allowed", f"{path} 不支持 {method}")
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

        def do_HEAD(self):  # noqa: N802
            self._dispatch("HEAD")

        def do_POST(self):  # noqa: N802
            self._dispatch("POST")

        def do_PATCH(self):  # noqa: N802
            self._dispatch("PATCH")

        def do_PUT(self):  # noqa: N802
            self._dispatch("PUT")

    class SidecarHTTPServer(ThreadingHTTPServer):
        def server_bind(self):
            # 标准库 HTTPServer.server_bind 会 getfqdn(host) 反向解析来填
            # server_name——DNS 劣化或被污染的机器上这一步能卡 30 秒以上
            # （本机实测），侧车冷启动跟着挂。我们只监听数字回环地址，
            # 名字没用：跳过反向解析直接绑，server_name 就写绑定的 IP。
            if self.allow_reuse_address:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.socket.bind(self.server_address)
            self.server_address = self.socket.getsockname()
            host, port = self.server_address[:2]
            self.server_name, self.server_port = host, port

        def service_actions(self):
            super().service_actions()
            # 即使没有后续解压请求，事件循环也会回收过期的临时明文。
            if app is not None and app._pwd_offers:
                app._prune_pwd_offers()

    server = SidecarHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True  # SSE 长连接不能拖住进程退出
    server.app = app  # 测试/启动方查状态用
    if app is not None:
        app.start_watcher()
        _close = server.server_close
        _shutdown = server.shutdown

        def _close_pan_service() -> None:
            app.close_pan()
            if app._pan_service is not None:
                with contextlib.suppress(Exception):
                    app._pan_service.close()

        def server_close() -> None:
            app.stop_watcher()
            app._agent.close_all()
            _close_pan_service()
            _close()

        def shutdown() -> None:
            # 只调 shutdown 不调 server_close 的调用方（不少测试）也不能
            # 把监控线程漏出去：它会继续往全局 SSE 订阅者发 watch 事件。
            app.stop_watcher()
            app._agent.close_all()
            _close_pan_service()
            _shutdown()

        server.server_close = server_close  # type: ignore[method-assign]
        server.shutdown = shutdown  # type: ignore[method-assign]
    return server, token


def main() -> int:
    # Windows 非中文控制台（cp1252 等）下，启动行里的中文路径/来源说明
    # 会 UnicodeEncodeError 把侧车打崩（2026-12-22 CI 实测）；与 CLI
    # 入口同口径统一 utf-8，编不出的字符替换而不是崩。
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    # 父进程看门狗（issue #54）：桌面壳设 GG_AGENT_PARENT_PID +
    # GG_AGENT_WATCH_STDIN=1，壳消失（崩溃/强杀/正常退出没收掉我们）
    # 侧车就自己关。手动独立服务不设标记，完全不受影响。配置写错
    # 直接报错退出，不静默变成没看门狗的桌面侧车。
    try:
        watch = config_from_env()
    except ValueError as e:
        print(f"gg-agent: {e}", file=sys.stderr, flush=True)
        return 2
    # 工作区优先级（issue #60）：环境变量 > 本机配置里上次打开的 >
    # ~/GG-Agent。Tauri 壳也读同一份配置经环境变量传进来，两条路
    # 结果一致；直接跑侧车时靠这里恢复上次的。
    store = RecentWorkspaces(default_config_path())
    try:
        default_root = Path.home() / "GG-Agent"
    except RuntimeError:  # HOME/USERPROFILE 缺失（服务/受控环境真机复现过）
        default_root = Path.cwd() / "GG-Agent"
    workspace, source = resolve_startup_workspace(
        env_workspace=os.environ.get("GG_AGENT_WORKSPACE"),
        store=store,
        default_root=default_root,
    )
    if source.startswith("config-invalid"):
        print(f"gg-agent: 上次的工作区恢复不了（{source}），退回默认", file=sys.stderr, flush=True)
    server, token = make_server(
        port=int(os.environ.get("GG_AGENT_PORT", "0")),
        workspace=workspace,
        workspace_config=store.path,
        workspace_source=source,
    )

    stopping = threading.Event()

    def request_shutdown(reason: str) -> None:
        # shutdown() 不能在 serve_forever 所在线程里调（会死等自己），
        # 信号处理又正好跑在主线程，所以一律转到新线程。
        if stopping.is_set():
            return
        stopping.set()
        # 父进程已死时 stderr 可能正是断掉的管道：日志打不出去也不能
        # 挡住 shutdown 线程启动，否则看门狗触发了侧车却退不掉。
        with contextlib.suppress(OSError):
            print(f"gg-agent: 侧车退出（{reason}）", file=sys.stderr, flush=True)
        threading.Thread(target=server.shutdown, daemon=True, name="gg-shutdown").start()

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        with contextlib.suppress(ValueError, OSError):
            signal.signal(sig, lambda *_, _name=name: request_shutdown(f"收到 {_name}"))

    watcher = None
    if watch.pid is not None:
        watcher = ParentPidWatcher(
            watch.pid,
            lambda: request_shutdown(f"父进程 {watch.pid} 已消失"),
            poll_seconds=watch.poll_seconds,
        )
        watcher.start()
    if watch.watch_stdin:
        watch_stdin_eof(lambda: request_shutdown("stdin 管道 EOF，桌面壳已消失"))
    if watch.enabled:
        print(
            f"gg-agent: 父进程看门狗已开 pid={watch.pid} stdin={watch.watch_stdin} "
            f"poll={watch.poll_seconds}s",
            file=sys.stderr,
            flush=True,
        )

    print(f"GG_AGENT_PORT={server.server_address[1]}", flush=True)
    print(f"GG_AGENT_WORKSPACE={server.app.ws.root}", flush=True)
    print(f"GG_AGENT_WORKSPACE_SOURCE={source}", flush=True)
    if os.environ.get("GG_AGENT_EMIT_TOKEN") == "1":
        # 只给 Tauri 父进程的 stdout 管道读（它 spawn 我们、独占这根管道）。
        # 手动开发时别开这个开关，用 GG_AGENT_TOKEN 自己定一个。
        print(f"GG_AGENT_TOKEN={token}", flush=True)
    try:
        server.serve_forever()
    finally:
        if watcher is not None:
            watcher.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
