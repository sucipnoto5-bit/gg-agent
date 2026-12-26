"""统一网盘服务编排层：登录、校验、下载源（分享解析/下载）与转存。

向上给 server.py 提供干净的领域方法，向下组合：
- pan-engine（直连扫码/Cookie/Token、引擎队列下载、saveShare 原生转存、Telegram tg*）
- OpenList 本地托管桥接（阿里/UC/天翼/移动/115/迅雷/GDrive/OneDrive/Dropbox 驱动登录与挂载下载，
  以及阿里/115/OneDrive 分享链接临时挂载下载）
- pan_extra（115 扫码、UC 原生解析与转存、阿里官方列表/复制/直链、GDrive/Dropbox 直链）

所有结果如实上报：登录必须经过真接口校验通过才报成功；转存必须拿到网盘回执才报数量。
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import json
import os
import queue
import re
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import webbrowser
from pathlib import Path

from gg_agent.m1_downloader import pan_extra as extra
from gg_agent.m1_downloader.openlist_client import OpenListError, OpenListSupervisor
from gg_agent.m1_downloader.pan_engine import PanEngineError
from gg_agent.m1_downloader.pan_providers import (
    QR_PROVIDERS,
    get_provider,
    pan_providers,
)

SESSION_TTL = 30 * 60
# 网页登录到达终态后，短暂保留结果供重复/并发轮询读取（避免前端重叠轮询把
# 已成功的登录误报成 404 会话过期）；只缓存终态快照，不保留浏览器或回调服务。
WEB_LOGIN_RESULT_TTL = 120.0
WEB_LOGIN_RESULT_MAX = 64
PERSONAL_MOUNT_PREFIX = "/__pan__/"
SHARE_MOUNT_PREFIX = "/__pan_share__/"
# 代理自动探测失败后冷却一段时间再试，避免用户中途开了代理却永远不被重新发现
TG_PROXY_RETRY_COOLDOWN = 45.0

_OAUTH_TOKEN_URLS = {
    "aliyun": "https://api.oplist.org/",
    "gdrive": "https://api.oplist.org/",
    "onedrive": "https://api.oplist.org/",
    "dropbox": "https://api.oplist.org/",
}

# pan-engine 是独立 Go 进程，不继承浏览器/系统的代理开关；
# 自动探测本机常见代理端口并验证能连通 Telegram，再下发给引擎。
_TG_PROXY_PORTS = (7897, 7890, 10809, 2080, 7891, 8888, 33210, 1080)


def _tg_proxy_candidates() -> list[str]:
    out: list[str] = []

    def add(v: str) -> None:
        v = v.strip()
        if v and v.startswith(("http://", "https://")) and v not in out:
            out.append(v)

    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        add(os.environ.get(key) or "")
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            ) as key:
                enabled = winreg.QueryValueEx(key, "ProxyEnable")[0]
                server = str(winreg.QueryValueEx(key, "ProxyServer")[0] or "")
            if enabled:
                for part in server.split(";"):
                    if "=" in part:
                        scheme, host = part.split("=", 1)
                        add(f"{scheme.strip()}://{host.strip()}")
                    elif part.strip():
                        add(f"http://{part.strip()}")
    for port in _TG_PROXY_PORTS:
        add(f"http://127.0.0.1:{port}")
    return out


def detect_tg_proxy(timeout: float = 1.5) -> str:
    """并发探测本机代理，返回首个实测能连通 Telegram 的地址；没有则返回空串。

    并发探测把最坏延迟压到一次 timeout；且一旦某个代理先探通立即返回，
    不再等其余慢探测线程（daemon 线程到点自行结束），避免用户感知卡顿。
    只有 Telegram 官方返回的 401/404 才算隧道连通，代理自身报 407 等错误不算。
    """
    candidates = _tg_proxy_candidates()
    if not candidates:
        return ""
    results: queue.Queue[str] = queue.Queue()
    build_opener = urllib.request.build_opener

    def probe(proxy: str) -> None:
        found = ""
        try:
            opener = build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
            with opener.open(
                urllib.request.Request(
                    "https://api.telegram.org/getMe", headers={"User-Agent": "Mozilla/5.0"}
                ),
                timeout=timeout,
            ):
                found = proxy
        except urllib.error.HTTPError as e:
            code = e.code
            with contextlib.suppress(Exception):
                e.close()
            # 404/401 说明 CONNECT 隧道已打通 Telegram 官方 API；
            # 407（代理要认证）/502 等是代理自身错误，不能当可用代理下发。
            if code in (401, 404):
                found = proxy
        except Exception:
            found = ""
        results.put(found)

    for proxy in candidates:
        threading.Thread(
            target=probe, args=(proxy,), daemon=True, name="tg-proxy-probe"
        ).start()

    # 所有候选同时探测，失败者也会回一个空串；收齐即返回，超时再兜底放弃。
    deadline = time.monotonic() + timeout + 0.5
    for _ in candidates:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            found = results.get(timeout=remaining)
        except queue.Empty:
            break
        if found:
            return found
    return ""


class PanServiceError(RuntimeError):
    def __init__(self, status: int, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


class PanService:
    def __init__(
        self, engine_getter, workspace_root: Path, openlist: OpenListSupervisor | None = None
    ):
        """engine_getter: 返回 PanEngineClient 的可调用对象（懒加载/复用 server 侧车单例）。"""
        self._engine_getter = engine_getter
        self.ws_root = Path(workspace_root)
        self.ol = openlist or OpenListSupervisor()
        self._sessions: dict[str, dict] = {}
        self._ol_checked: dict[str, dict] = {}
        self._web_logins: dict[str, object] = {}
        self._web_login_results: dict[str, dict] = {}
        self._eng_checked: dict[str, dict] = {}
        self._eng_checking: set[str] = set()
        self._tg_proxy: str | None = None  # None=待自动探测，""=无可用代理
        self._tg_proxy_lock = threading.Lock()
        self._tg_proxy_last_probe: float = 0.0
        self._tg_open_session: str = ""
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # 基础工具
    # ------------------------------------------------------------------
    def _engine(self):
        if self._engine_getter is None:
            raise PanServiceError(501, "pan_engine_not_configured", "未配置 pan-engine 网盘引擎")
        try:
            return self._engine_getter()
        except PanServiceError:
            raise
        except Exception as e:
            raise PanServiceError(502, "pan_engine_error", f"网盘引擎不可用：{e}") from e

    def _engine_ready(self) -> bool:
        return self._engine_getter is not None

    def _ol(self):
        try:
            return self.ol.client()
        except OpenListError as e:
            raise PanServiceError(502, "openlist_error", str(e)) from e

    def _cleanup_sessions(self) -> None:
        now = time.time()
        to_delete: list[int] = []
        with self._lock:
            stale = [k for k, v in self._sessions.items() if now - v["created_at"] > SESSION_TTL]
            for k in stale:
                s = self._sessions.pop(k, None)
                if s and s.get("route") == "openlist":
                    # 顺手清理临时分享挂载，不留在 OpenList 里越积越多。
                    # 只收集 id，网络删除放到锁外，避免慢请求阻塞所有会话/登录接口。
                    with contextlib.suppress(KeyError, TypeError, ValueError):
                        to_delete.append(int(s["storageId"]))
        if not to_delete:
            return
        try:
            ol = self.ol.client()
        except Exception:
            return
        for sid in to_delete:
            with contextlib.suppress(Exception):
                ol.delete_storage(sid)

    def _new_session(self, data: dict) -> str:
        self._cleanup_sessions()
        key = uuid.uuid4().hex[:20]
        with self._lock:
            self._sessions[key] = {**data, "created_at": time.time()}
        return key

    def _get_session(self, key: str) -> dict:
        now = time.time()
        with self._lock:
            s = self._sessions.get(key or "")
            if s and now - s["created_at"] <= SESSION_TTL:
                s["created_at"] = now
            else:
                s = None
        if not s:
            raise PanServiceError(
                404, "share_session_expired", "分享会话已过期，请重新解析分享链接"
            )
        return s

    # ------------------------------------------------------------------
    # 网盘清单与账号状态（登录校验）
    # ------------------------------------------------------------------
    def providers(self, engine_configured: bool) -> dict:
        from gg_agent.m1_downloader.web_login import WEB_LOGIN_SPECS

        rows = pan_providers(
            pan_engine_configured=engine_configured, openlist_configured=self.ol.configured
        )
        from gg_agent.m1_downloader.oauth_login import OAUTH_SPECS

        for row in rows:
            pid = str(row.get("id"))
            spec = WEB_LOGIN_SPECS.get(pid)
            if spec:
                row["webLogin"] = {
                    "label": spec["label"],
                    "hint": spec["hint"],
                    "needsClient": False,
                    "needsSecret": False,
                }
                continue
            ospec = OAUTH_SPECS.get(pid)
            if ospec:
                row["webLogin"] = {
                    "label": ospec["label"],
                    "hint": ospec["hint"],
                    "needsClient": True,
                    "needsSecret": bool(ospec.get("needs_secret")),
                    "clientHelp": ospec.get("client_help", ""),
                }
            else:
                row["webLogin"] = None
        return {"providers": rows}

    def _start_eng_light_check(self, provider: str) -> None:
        with self._lock:
            if provider in self._eng_checking:
                return
            self._eng_checking.add(provider)

        def _run() -> None:
            try:
                ra = self._engine().refresh_account(provider, force=False) or {}
                if isinstance(ra, dict) and (ra.get("expired") or ra.get("loggedIn")):
                    self._eng_checked[provider] = {**ra, "checked": True}
            except Exception:
                # 轻校验失败（断网/引擎忙）时保留本地已登录状态，别误报未登录
                pass
            finally:
                with self._lock:
                    self._eng_checking.discard(provider)

        threading.Thread(target=_run, daemon=True, name=f"eng-check-{provider}").start()

    def _engine_accounts_map(self) -> dict[str, dict]:
        if not self._engine_ready():
            return {}
        # 引擎查询失败就如实往上抛：调用方（前端）会自动重试，
        # 不能吞掉异常后把「已登录」误报成「未登录」。
        try:
            rows = self._engine().accounts() or []
        except PanEngineError as e:
            raise PanServiceError(502, "pan_engine_error", f"查询网盘账号状态失败：{e}") from e
        except Exception as e:
            raise PanServiceError(502, "pan_engine_error", f"查询网盘账号状态失败：{e}") from e
        return {str(r.get("provider")): r for r in rows if isinstance(r, dict)}

    def _refresh_engine_accounts(self, providers: list[str]) -> dict[str, tuple[dict, str, bool]]:
        """并发向引擎校验已登录账号；单家失败不影响其余网盘，且不会串行累加 N×45s。"""
        if not providers:
            return {}

        def one(pid: str) -> tuple[str, tuple[dict, str, bool]]:
            try:
                return pid, (self._engine().refresh_account(pid, force=True) or {}, "", False)
            except PanEngineError as e:
                return pid, ({}, str(e), True)
            except Exception as e:
                return pid, ({}, str(e), False)

        with concurrent.futures.ThreadPoolExecutor(
            max_workers=min(6, len(providers)), thread_name_prefix="eng-refresh"
        ) as pool:
            return dict(pool.map(one, providers))

    def accounts(self, engine_configured: bool, refresh: bool = False) -> dict:
        engine_map = self._engine_accounts_map()
        providers = pan_providers(engine_configured, openlist_configured=self.ol.configured)
        # 一次刷新可能涉及多个已登录引擎账号，串行等待会让整排卡片卡住数分钟。
        need_refresh = []
        for p in providers:
            if p["channel"] != "engine" or p["id"] == "mega":
                continue
            ea = dict(engine_map.get(p["id"]) or {})
            cached = self._eng_checked.get(p["id"])
            if cached:
                ea.update(cached)
            if ea.get("loggedIn") and (ea.get("expired") or refresh):
                need_refresh.append(p["id"])
        refreshed = self._refresh_engine_accounts(need_refresh)
        out: list[dict] = []
        ol_err = ""
        ol_storages: dict[str, dict] | None = None

        for p in providers:
            pid = p["id"]
            ch = p["channel"]
            if ch == "engine":
                if pid == "mega":
                    out.append(
                        {
                            "provider": pid,
                            "name": p["name"],
                            "channel": ch,
                            "ready": p["ready"],
                            "loginType": "none",
                            "loggedIn": True,
                            "expired": False,
                            "checked": False,
                            "nickname": "免登录",
                            "note": p["transfer_hint"],
                            "capabilities": p["capabilities"],
                        }
                    )
                    continue
                ea = dict(engine_map.get(pid) or {})
                cached = self._eng_checked.get(pid)
                if cached:
                    ea.update(cached)
                logged = bool(ea.get("loggedIn"))
                expired = bool(ea.get("expired"))
                note = ""
                if logged and (expired or refresh):
                    ra, err, is_engine_err = refreshed.get(pid, ({}, "", False))
                    if err:
                        note = (
                            f"校验请求未成功（可能断网或风控）：{err}"
                            if is_engine_err
                            else str(err)
                        )
                    else:
                        ea.update(ra)
                        self._eng_checked[pid] = {**ra, "checked": True}
                        expired = bool(ra.get("expired"))
                        logged = bool(ra.get("loggedIn", True))
                elif logged and not ea.get("checked") and not refresh:
                    # 本地存有凭证但本次会话尚未向网盘确认：放到后台做轻校验，
                    # 不阻塞账号列表返回（否则网络慢时整排卡片一直「加载中」）
                    self._start_eng_light_check(pid)
                nickname = ea.get("nickname") or ""
                vip = ea.get("vip") or ""
                if expired:
                    note = note or "登录已失效，请重新登录"
                elif logged and not nickname:
                    note = note or "已保存登录凭证"
                out.append(
                    {
                        "provider": pid,
                        "name": p["name"],
                        "channel": ch,
                        "ready": p["ready"],
                        "loginType": "qr",
                        "loggedIn": logged and not expired,
                        "expired": expired,
                        "checked": bool(ea.get("checked")) or not logged,
                        "nickname": nickname,
                        "vip": vip,
                        "isVip": bool(ea.get("isVip")),
                        "note": note or (ea.get("note") or ""),
                        "capabilities": p["capabilities"],
                    }
                )
            elif ch == "openlist":
                st = None
                if p["ready"]:
                    if ol_storages is None:
                        try:
                            ol_storages = {
                                str(s.get("mount_path") or ""): s
                                for s in self.ol.client().list_storages()
                            }
                        except Exception as e:
                            ol_err = str(e)
                            ol_storages = {}
                    st = ol_storages.get(f"{PERSONAL_MOUNT_PREFIX}{pid}") if ol_storages else None
                checked_info = self._ol_checked.get(pid, {})
                if st is not None:
                    work = str(st.get("status") or "work") == "work" and not st.get("disabled")
                    logged = work and not checked_info.get("expired", False)
                    note = checked_info.get("note") or ""
                    if not checked_info:
                        note = "凭证已保存（点「校验登录态」确认在线状态）"
                    if refresh:
                        try:
                            items = self.ol.client().list(
                                f"{PERSONAL_MOUNT_PREFIX}{pid}", refresh=True
                            )
                            logged = True
                            note = f"在线正常（已读取网盘根目录，共 {len(items)} 项）"
                            self._ol_checked[pid] = {
                                "loggedIn": True,
                                "expired": False,
                                "checked": True,
                                "note": note,
                            }
                        except Exception as e:
                            logged = False
                            note = f"校验未通过：{e}"
                            self._ol_checked[pid] = {
                                "loggedIn": False,
                                "expired": True,
                                "checked": True,
                                "note": note,
                            }
                else:
                    logged = False
                    note = ol_err or (p["note"] or "未登录")
                out.append(
                    {
                        "provider": pid,
                        "name": p["name"],
                        "channel": ch,
                        "ready": p["ready"],
                        "loginType": p["login"],
                        "loggedIn": bool(logged),
                        "expired": bool(logged is False and checked_info.get("expired")),
                        "checked": bool(checked_info.get("checked")),
                        "nickname": "已连接账号" if logged else "",
                        "note": note,
                        "capabilities": p["capabilities"],
                    }
                )
            elif ch == "telegram":
                info = {}
                err = ""
                if engine_configured:
                    try:
                        info = self._engine().tg_status() or {}
                    except Exception as e:
                        err = str(e)
                logged = bool(info.get("loggedIn"))
                out.append(
                    {
                        "provider": pid,
                        "name": p["name"],
                        "channel": ch,
                        "ready": p["ready"],
                        "loginType": "telegram",
                        "loggedIn": logged,
                        "expired": False,
                        "checked": True,
                        "nickname": info.get("username") or info.get("name") or "",
                        "note": err
                        or (
                            "已登录 Telegram"
                            if logged
                            else "公开频道免登直下；登录后可访问私有频道"
                        ),
                        "tg": info,
                        "capabilities": p["capabilities"],
                    }
                )
        return {"accounts": out}

    # ------------------------------------------------------------------
    # 登录与退出
    # ------------------------------------------------------------------
    def qr_start(self, provider: str) -> dict:
        if provider == "115":
            try:
                return extra.start_115_qr()
            except extra.ExtraPanError as e:
                raise PanServiceError(502, "qr_start_failed", str(e)) from e
        if provider in QR_PROVIDERS and get_provider(provider)["channel"] == "engine":
            try:
                r = self._engine().start_qr(provider) or {}
            except PanEngineError as e:
                raise PanServiceError(502, "pan_engine_error", str(e)) from e
            if not r.get("image") and not r.get("link") and not r.get("link2"):
                raise PanServiceError(
                    502, "qr_start_failed", "网盘没有返回二维码或授权链接，请稍后重试"
                )
            return r
        p = get_provider(provider)
        if not p:
            raise PanServiceError(404, "unknown_provider", f"不认识的网盘：{provider}")
        modes = "、".join(m["label"] for m in p.get("login_modes", []))
        raise PanServiceError(
            400,
            "provider_not_qr",
            f"{p['name']}不支持扫码登录，请用以下方式：{modes or '免登录直接贴链接'}",
        )

    def qr_poll(self, provider: str, qr_id: str) -> dict:
        if not provider or not qr_id:
            raise PanServiceError(400, "invalid_qr", "provider 和 qr_id 不能为空")
        if provider == "115":
            try:
                r = extra.poll_115_qr(qr_id)
            except extra.ExtraPanError as e:
                raise PanServiceError(502, "qr_poll_failed", str(e)) from e
            if r.get("state") == "confirmed":
                try:
                    acc = self._apply_ol_login("115", {"cookie": r["cookie"]})
                    return {"state": "confirmed", "account": acc}
                except PanServiceError as e:
                    return {
                        "state": "rejected",
                        "message": e.message if hasattr(e, "message") else str(e),
                    }
            return r
        try:
            return self._engine().poll_qr(provider, qr_id)
        except PanEngineError as e:
            raise PanServiceError(502, "pan_engine_error", str(e)) from e

    # ------------------------------------------------------------------
    # 网页登录 + 自动回调（拉起浏览器，自动取回 Cookie/Token）
    # ------------------------------------------------------------------
    @staticmethod
    def _web_login_terminal(state: str) -> bool:
        return state in ("confirmed", "failed", "expired", "cancelled")

    def _cache_web_login_result(self, sid: str, snap: dict) -> None:
        """缓存终态快照，让重叠/迟到的轮询拿到同一结果而非误报 404。"""
        now = time.time()
        self._web_login_results[sid] = {"at": now, "snap": snap}
        if len(self._web_login_results) > WEB_LOGIN_RESULT_MAX:
            old = sorted(
                self._web_login_results, key=lambda k: self._web_login_results[k]["at"]
            )[: WEB_LOGIN_RESULT_MAX // 2]
            for k in old:
                self._web_login_results.pop(k, None)

    def _cleanup_web_logins(self) -> None:
        now = time.time()
        with self._lock:
            expired_results = [
                k
                for k, v in self._web_login_results.items()
                if now - v["at"] > WEB_LOGIN_RESULT_TTL
            ]
            for k in expired_results:
                self._web_login_results.pop(k, None)
            items = list(self._web_logins.items())
        for sid, sess in items:
            snap = sess.snapshot()
            if self._web_login_terminal(snap["state"]):
                with self._lock:
                    if self._web_logins.get(sid) is sess:
                        self._web_logins.pop(sid, None)
                if snap["state"] != "cancelled":
                    with self._lock:
                        self._cache_web_login_result(sid, snap)

    def _cancel_provider_web_logins(self, provider: str) -> None:
        """同一网盘重复发起登录时先收掉上一个浏览器，避免多窗口与回调互相抢占。"""
        with self._lock:
            stale = [
                sid
                for sid, sess in self._web_logins.items()
                if getattr(sess, "provider", "") == provider
            ]
            sessions = [self._web_logins.pop(sid) for sid in stale]
        for sess in sessions:
            with contextlib.suppress(Exception):
                sess.cancel()

    def web_login_start(self, provider: str, client_id: str = "", client_secret: str = "") -> dict:
        from gg_agent.m1_downloader.oauth_login import OAUTH_SPECS, OAuthLoginSession
        from gg_agent.m1_downloader.web_login import WEB_LOGIN_SPECS, WebLoginSession

        provider = (provider or "").strip()
        self._cleanup_web_logins()
        spec = WEB_LOGIN_SPECS.get(provider)
        if spec:
            start_url = spec["url"]
            if spec.get("kind") == "oauth_tool":
                from gg_agent.m1_downloader.web_login import _oauth_authorize_url

                start_url = _oauth_authorize_url(
                    str(spec.get("oauth_prefix") or ""),
                    str(spec.get("oauth_driver") or ""),
                )
                if not start_url:
                    raise PanServiceError(
                        502, "oauth_url_failed", "暂时拿不到官方授权链接，请稍后重试"
                    )
            self._cancel_provider_web_logins(provider)
            sess = WebLoginSession(provider, self._apply_web_login, start_url)
            with self._lock:
                self._web_logins[sess.id] = sess
            sess.start()
            return {
                "session": sess.id,
                "provider": provider,
                "url": start_url,
                "label": spec["label"],
                "state": "starting",
            }
        ospec = OAUTH_SPECS.get(provider)
        if ospec:
            try:
                osess = OAuthLoginSession(provider, self._apply_web_login, client_id, client_secret)
            except Exception as e:
                raise PanServiceError(400, "missing_client_id", str(e)) from e
            self._cancel_provider_web_logins(provider)
            with self._lock:
                self._web_logins[osess.id] = osess
            osess.start()
            return {
                "session": osess.id,
                "provider": provider,
                "url": ospec["authorize"],
                "label": ospec["label"],
                "state": "starting",
                "redirectUri": osess.redirect_uri,
            }
        raise PanServiceError(
            400,
            "web_login_unsupported",
            "该网盘暂不支持网页登录回调，请使用页面中的其他登录方式",
        )

    def _apply_web_login(self, provider: str, cred: dict) -> dict:
        from gg_agent.m1_downloader.oauth_login import OAUTH_SPECS
        from gg_agent.m1_downloader.web_login import WEB_LOGIN_SPECS

        spec = WEB_LOGIN_SPECS.get(provider) or {}
        kind = spec.get("apply") or ("oauth_refresh" if provider in OAUTH_SPECS else "")
        if kind in ("token", "token123"):
            token = str(cred.get("token") or cred.get("cookie") or "").strip()
            if not token:
                raise PanServiceError(400, "empty_token", "未能从网页取到登录凭证")
            r = self.login_token(provider, token)
            return r.get("account") or {}
        if kind == "form":
            fields = {"cookie": cred.get("cookie")} if provider in ("115", "uc") else cred
            r = self.login_form(provider, fields)
            return r.get("account") or {}
        if kind == "yidong_auth":
            auth = str(cred.get("authorization") or "").strip()
            if not auth:
                raise PanServiceError(400, "empty_token", "未能从网页抓到移动云盘授权")
            r = self.login_form(provider, {"authorization": auth})
            return r.get("account") or {}
        if kind in ("aliyun", "oauth_refresh"):
            rt = str(cred.get("refresh_token") or "").strip()
            if not rt:
                raise PanServiceError(400, "empty_token", "未能从网页取到 refresh_token")
            r = self.login_form(provider, {"refresh_token": rt})
            return r.get("account") or {}
        raise PanServiceError(400, "web_login_unsupported", "不支持的网页登录回填方式")

    def web_login_poll(self, session: str) -> dict:
        sid = session or ""
        with self._lock:
            sess = self._web_logins.get(sid)
            if sess is None:
                cached = self._web_login_results.get(sid)
                if cached and time.time() - cached["at"] <= WEB_LOGIN_RESULT_TTL:
                    return cached["snap"]
                raise PanServiceError(404, "web_login_expired", "网页登录会话不存在或已结束")
        snap = sess.snapshot()
        if self._web_login_terminal(snap["state"]):
            with self._lock:
                if self._web_logins.get(sid) is sess:
                    self._web_logins.pop(sid, None)
                if snap["state"] != "cancelled":
                    self._cache_web_login_result(sid, snap)
        return snap

    def web_login_cancel(self, session: str) -> dict:
        sid = session or ""
        with self._lock:
            sess = self._web_logins.pop(sid, None)
            self._web_login_results.pop(sid, None)
        if sess is not None:
            sess.cancel()
        return {"ok": True}

    def _close_web_logins(self) -> None:
        """侧车退出时收掉所有网页登录浏览器。"""
        with self._lock:
            sessions = list(self._web_logins.values())
            self._web_logins.clear()
            self._web_login_results.clear()
        for sess in sessions:
            with contextlib.suppress(Exception):
                sess.cancel()

    def login_token(self, provider: str, token: str) -> dict:
        p = get_provider(provider)
        if not p or p["channel"] != "engine":
            raise PanServiceError(400, "unsupported_login", "该网盘请使用表单登录或扫码登录")
        token = (token or "").strip()
        if not token:
            raise PanServiceError(400, "empty_token", "粘贴内容不能为空")
        try:
            view = self._engine().login_token(provider, token)
        except PanEngineError as e:
            raise PanServiceError(502, "pan_login_failed", f"{p['name']}凭证登录失败：{e}") from e
        return {"ok": True, "account": view}

    @staticmethod
    def _ol_err_text(msg: str) -> str:
        """把 OpenList 冗长的 init storage 报错收敛成用户能看懂的一句话。"""
        text = str(msg or "")
        marker = "failed init storage: "
        idx = text.rfind(marker)
        if idx >= 0:
            text = text[idx + len(marker) :]
        text = text.replace("failed init storage but storage is already created: ", "")
        # 去掉后面附加的括号提示，避免重复
        cut = text.find("（网盘登录凭证校验未通过")
        if cut > 0:
            text = text[:cut]
        return text.strip()

    def _driver_fields(self, driver: str) -> dict:
        try:
            info = self.ol.client().driver_info(driver)
        except Exception:
            return {}
        return {str(f["name"]): f for f in (info.get("additional") or []) if f.get("name")}

    def _coerce_addition(self, driver: str, addition: dict) -> dict:
        """OpenList 的 addition 是 JSON 对象：bool/number 字段必须是原生类型，不能塞字符串。"""
        meta = self._driver_fields(driver)
        out: dict = {}
        for k, v in addition.items():
            f = meta.get(k)
            if f is None:
                out[k] = v if isinstance(v, (bool, int, float)) else str(v)
                continue
            t = str(f.get("type") or "string")
            if t == "bool":
                if isinstance(v, bool):
                    out[k] = v
                else:
                    sv = str(v).strip().lower()
                    if sv in ("true", "1", "yes", "t"):
                        out[k] = True
                    elif sv in ("false", "0", "no", "f"):
                        out[k] = False
                    # 空值/无法识别：不写入，交给驱动默认值
            elif t in ("number", "float"):
                with contextlib.suppress(TypeError, ValueError):
                    out[k] = float(v) if t == "float" else int(float(v))
            else:
                out[k] = str(v)
        return out

    def _driver_defaults(self, driver: str) -> dict:
        out: dict = {}
        try:
            info = self.ol.client().driver_info(driver)
            for f in info.get("additional") or []:
                name = f.get("name")
                if not name:
                    continue
                val = f.get("default")
                if val is not None and val != "":
                    out[name] = val
        except Exception:
            pass
        return self._coerce_addition(driver, out)

    def _apply_ol_login(self, provider: str, fields: dict) -> dict:
        p = get_provider(provider)
        if not p:
            raise PanServiceError(404, "unknown_provider", f"未知网盘：{provider}")
        driver = fields.get("_driver") or p.get("driver") or ""
        clean_fields = {k: v for k, v in fields.items() if not k.startswith("_")}
        # 必填校验
        mode_fields = []
        for m in p.get("login_modes", []):
            if m.get("driver") == driver:
                mode_fields = m.get("fields", [])
        if not mode_fields:
            for m in p.get("login_modes", []) or []:
                if m.get("fields"):
                    mode_fields = m["fields"]
                    break
        for f in mode_fields:
            if f.get("required") and not str(clean_fields.get(f["name"]) or "").strip():
                raise PanServiceError(400, "missing_field", f"请填写「{f['label']}」")
        # 115 若 qrcode_token 或 cookie 任一即可
        if (
            provider == "115"
            and not clean_fields.get("cookie")
            and not clean_fields.get("qrcode_token")
        ):
            raise PanServiceError(400, "missing_field", "请粘贴 115 Cookie 或使用扫码登录")
        # 天翼/移动允许 username+password 或 token 互斥校验
        if provider == "tianyi" and (
            not clean_fields.get("username") or not clean_fields.get("password")
        ):
            raise PanServiceError(400, "missing_field", "天翼云盘请填写账号和密码")
        if provider == "xunlei" and (
            not clean_fields.get("username") or not clean_fields.get("password")
        ):
            raise PanServiceError(400, "missing_field", "迅雷云盘请填写账号和密码")
        if (
            provider == "yidong"
            and not clean_fields.get("authorization")
            and (not clean_fields.get("username") or not clean_fields.get("password"))
        ):
            raise PanServiceError(
                400, "missing_field", "移动云盘请填写手机号+密码，或填写 Authorization"
            )
        # 去掉空字符串选填项，避免覆盖驱动默认配置（比如把空 refresh_token 覆盖进去）
        addition = self._driver_defaults(driver)
        for k, v in clean_fields.items():
            if v is not None and str(v).strip() != "":
                addition[k] = v if isinstance(v, bool) else str(v).strip()
        addition = self._coerce_addition(driver, addition)
        mount = f"{PERSONAL_MOUNT_PREFIX}{provider}"
        ol = self._ol()
        prev = ol.find_storage(mount)
        prev_addition = None
        if prev is not None:
            try:
                prev_addition = json.loads(prev.get("addition") or "{}")
            except Exception:
                prev_addition = None
        try:
            ol.upsert_storage(mount, driver, addition, remark=f"GG-Agent {p['name']}")
        except OpenListError as e:
            self._rollback_ol_login(ol, mount, prev, prev_addition, driver, p["name"])
            raise PanServiceError(
                502,
                "pan_login_failed",
                f"{p['name']}登录失败：{self._ol_err_text(e)}",
            ) from e
        # 立即真读一次根目录验证凭证有效性！
        try:
            items = ol.list(mount, refresh=True)
        except Exception as e:
            self._rollback_ol_login(ol, mount, prev, prev_addition, driver, p["name"])
            self._ol_checked.pop(provider, None)
            raise PanServiceError(
                502,
                "pan_login_failed",
                f"{p['name']}登录校验未通过：{self._ol_err_text(e)}",
            ) from e
        note = f"登录成功，已验证可读取网盘根目录（{len(items)} 项）"
        self._ol_checked[provider] = {
            "loggedIn": True,
            "expired": False,
            "checked": True,
            "note": note,
        }
        return {
            "provider": provider,
            "loggedIn": True,
            "expired": False,
            "checked": True,
            "nickname": p["name"],
            "note": note,
        }

    def _rollback_ol_login(
        self,
        ol,
        mount: str,
        prev: dict | None,
        prev_addition: dict | None,
        driver: str,
        name: str,
    ) -> None:
        """登录失败时别把坏凭证留在 OpenList 里（否则会被误显示为「已保存凭证」）。"""
        try:
            if prev is None:
                cur = ol.find_storage(mount)
                if cur is not None:
                    ol.delete_storage(int(cur["id"]))
            elif prev_addition is not None:
                ol.upsert_storage(
                    mount,
                    driver,
                    self._coerce_addition(driver, prev_addition),
                    remark=str(prev.get("remark") or f"GG-Agent {name}"),
                )
        except Exception:
            pass

    def login_form(self, provider: str, fields: dict) -> dict:
        p = get_provider(provider)
        if not p:
            raise PanServiceError(404, "unknown_provider", f"未知网盘：{provider}")
        if p["channel"] != "openlist":
            raise PanServiceError(400, "unsupported_login", f"{p['name']}不走表单登录")
        acc = self._apply_ol_login(provider, fields or {})
        return {"ok": True, "account": acc}

    def logout(self, provider: str) -> dict:
        p = get_provider(provider)
        if not p:
            raise PanServiceError(404, "unknown_provider", f"未知网盘：{provider}")
        ch = p["channel"]
        if ch == "engine":
            try:
                self._engine().logout(provider)
            except PanEngineError as e:
                raise PanServiceError(502, "pan_engine_error", str(e)) from e
        elif ch == "openlist":
            try:
                ol = self._ol()
                st = ol.find_storage(f"{PERSONAL_MOUNT_PREFIX}{provider}")
                if st:
                    ol.delete_storage(int(st["id"]))
            except OpenListError as e:
                raise PanServiceError(502, "openlist_error", str(e)) from e
            self._ol_checked.pop(provider, None)
        elif ch == "telegram":
            try:
                self._engine().tg_logout()
            except PanEngineError as e:
                raise PanServiceError(502, "pan_engine_error", str(e)) from e
        return {"ok": True, "provider": provider}

    def open_external(self, url: str) -> dict:
        url = (url or "").strip()
        if not re.match(r"^https?://", url):
            raise PanServiceError(400, "invalid_url", "只支持打开 http/https 链接")
        webbrowser.open(url)
        return {"ok": True}

    # ------------------------------------------------------------------
    # 分享解析（下载源）
    # ------------------------------------------------------------------
    def share_open(self, text: str, pwd: str = "") -> dict:
        text = (text or "").strip()
        if not text:
            raise PanServiceError(400, "invalid_link", "请粘贴分享链接或分享文案")

        # 1) pan-engine 原生识别（百度/夸克/123/PikPak/Mega）
        engine_err = ""
        if self._engine_ready():
            try:
                shares = self._engine().detect(text)
            except PanEngineError as e:
                shares = []
                engine_err = str(e)
            if shares:
                return self._open_engine_share(shares[0], pwd)

        # 2) 阿里云盘：匿名可读列表
        ali_id = extra.parse_aliyun_share_id(text)
        if ali_id:
            ali_token = self._ali_access_token_optional()
            client = extra.AliyunClient(access_token=ali_token)
            try:
                r = client.open_share(ali_id, pwd)
            except extra.ExtraPanError as e:
                if e.code == "bad_password":
                    return self._password_response("aliyun", "阿里云盘", pwd != "")
                raise PanServiceError(502, "pan_share_failed", str(e)) from e
            logged = bool(ali_token)
            return self._build_share_result(
                route="aliyun",
                provider="aliyun",
                provider_name="阿里云盘",
                title=f"阿里云盘分享 {ali_id}",
                entries=r["entries"],
                can_download=logged,
                can_transfer=logged,
                download_note=""
                if logged
                else "预览分享无需登录；下载和转存需先登录阿里云盘（点上方阿里云盘图标）",
                transfer_note="" if logged else "请先登录阿里云盘后再转存",
                state={"shareId": ali_id, "shareToken": r["shareToken"]},
            )

        # 3) UC 网盘：需要 UC Cookie
        uc_id = extra.parse_uc_share_id(text)
        if uc_id:
            cookie = self._ol_addition_cookie("uc")
            if not cookie:
                return self._need_login_result(
                    "uc",
                    "UC网盘",
                    "解析并下载 UC 分享需要先登录 UC 网盘（点上方 UC网盘 图标扫码或粘贴 Cookie）",
                )
            uc = extra.UCClient(cookie)
            try:
                r = uc.open_share(uc_id, pwd)
            except extra.ExtraPanError as e:
                msg = str(e)
                if "提取码" in msg or "passcode" in msg.lower():
                    return self._password_response("uc", "UC网盘", bool(pwd))
                raise PanServiceError(502, "pan_share_failed", msg) from e
            return self._build_share_result(
                route="uc",
                provider="uc",
                provider_name="UC网盘",
                title=r["title"],
                entries=r["entries"],
                can_download=True,
                can_transfer=True,
                download_note=(
                    "UC 下载通过转存到「GG-Agent下载暂存」后取直链下载，副本保留在 UC 可自行清理"
                ),
                transfer_note="",
                state={
                    "shareId": uc_id,
                    "stoken": r["stoken"],
                    "items": r["items"],
                    "cookie": cookie,
                },
            )

        # 4) 115 分享：优先用已登录 115 凭证经 OpenList 115 Share 挂载列文件
        s115 = extra.parse_115_share_url(text)
        if s115:
            return self._open_ol_share_mount("115", "115云盘", "115 Share", s115[0], s115[1], text)

        # 5) OneDrive 分享链接：OpenList Onedrive Sharelink 免登挂载
        if re.search(r"(1drv\.ms/|onedrive\.live\.com/|1drv\.com/)", text, re.I):
            url = self._first_url(text)
            return self._open_ol_share_mount_url(
                "onedrive", "OneDrive", "Onedrive Sharelink", url, pwd
            )

        # 6) Google Drive / Dropbox 公开分享直链转换
        direct_urls = extra.public_direct_urls(text)
        if direct_urls:
            return self._build_share_result(
                route="direct",
                provider="gdrive" if "google" in direct_urls[0] else "dropbox",
                provider_name="Google Drive" if "google" in direct_urls[0] else "Dropbox",
                title=direct_urls[0].split("/")[-1] or "公开分享直链",
                entries=[
                    {
                        "id": direct_urls[0],
                        "name": "分享文件（直链下载）",
                        "isDir": False,
                        "size": 0,
                        "path": "分享文件",
                    }
                ],
                can_download=True,
                can_transfer=False,
                download_note="公开分享直接下载到本地 downloads 目录",
                transfer_note="公开分享直链无需转存",
                state={"directUrl": direct_urls[0]},
            )

        # 7) 其余网盘分享（迅雷、天翼、移动等）：给出明确原因与可执行替代操作
        hint = "未能自动解析该分享的文件列表（可能是链接已失效或平台限制网页直解）。"
        if engine_err:
            hint += f" 引擎侧返回：{engine_err}"
        raise PanServiceError(
            400,
            "share_parse_unsupported",
            hint
            + (
                " 你可以：①确认链接与提取码无误后重试；"
                "②自己网盘内的文件可先登录后用「网盘文件」下载；"
                "③点「在浏览器打开分享」手动保存后再下载。"
            ),
            {"canOpenBrowser": True, "url": self._first_url(text)},
        )

    def _first_url(self, text: str) -> str:
        m = re.search(r"https?://[^\s\"'<>一-鿿【】，。]+", text)
        return m.group(0) if m else text

    def _password_response(self, provider: str, name: str, wrong: bool) -> dict:
        return {
            "sessionKey": "",
            "route": "password",
            "provider": provider,
            "providerName": name,
            "title": "",
            "entries": [],
            "needPassword": True,
            "wrongPassword": wrong,
            "passwordLabel": "提取码",
            "canDownload": False,
            "canTransfer": False,
        }

    def _need_login_result(self, provider: str, name: str, note: str) -> dict:
        return {
            "sessionKey": "",
            "route": "need_login",
            "provider": provider,
            "providerName": name,
            "title": "",
            "entries": [],
            "needPassword": False,
            "needLogin": True,
            "canDownload": False,
            "canTransfer": False,
            "downloadNote": note,
        }

    def _build_share_result(
        self,
        route: str,
        provider: str,
        provider_name: str,
        title: str,
        entries: list[dict],
        can_download: bool,
        can_transfer: bool,
        download_note: str,
        transfer_note: str,
        state: dict,
    ) -> dict:
        clean_entries = [
            {
                "id": str(e.get("id") or ""),
                "name": str(e.get("name") or ""),
                "isDir": bool(e.get("isDir")),
                "size": e.get("size", 0) if e.get("size", 0) is not None else 0,
                "path": str(e.get("path") or e.get("name") or ""),
                # 夸克引擎按「条目完全一致」回查文件信息；丢掉 modTime 会让
                # 子目录里的文件提交下载时报「找不到这个文件的信息，请重新解析」。
                "modTime": int(e.get("modTime") or 0),
            }
            for e in entries
        ]
        key = self._new_session({"route": route, "provider": provider, **state})
        return {
            "sessionKey": key,
            "route": route,
            "provider": provider,
            "providerName": provider_name,
            "title": title or "分享",
            "entries": clean_entries,
            "needPassword": False,
            "canDownload": can_download,
            "canTransfer": can_transfer,
            "downloadNote": download_note,
            "transferNote": transfer_note,
            "capabilities": (get_provider(provider) or {}).get("capabilities", {}),
        }

    def _open_engine_share(self, share_obj, pwd: str) -> dict:
        link = {"provider": share_obj.provider, "id": share_obj.id, "url": share_obj.url}
        try:
            opened = self._engine().open_share(link, pwd or share_obj.pwd or "") or {}
        except PanEngineError as e:
            raise PanServiceError(502, "pan_share_failed", f"打开分享失败：{e}") from e
        provider = opened.get("provider") or share_obj.provider
        pname = opened.get("providerName") or (get_provider(provider) or {}).get("name", provider)
        if opened.get("needPassword"):
            return self._password_response(provider, pname, bool(opened.get("wrongPassword")))
        entries = opened.get("entries") or []
        can_transfer = provider in ("baidu", "quark", "pan123", "pikpak")
        note = opened.get("downloadNote") or ""
        tnote = ""
        if not can_transfer:
            tnote = (get_provider(provider) or {}).get(
                "transfer_hint", "该网盘免登录直下，无需转存"
            )
        return self._build_share_result(
            route="engine",
            provider=provider,
            provider_name=pname,
            title=opened.get("title") or f"{pname}分享",
            entries=entries,
            can_download=not note,
            can_transfer=can_transfer and not note,
            download_note=note,
            transfer_note=tnote or note,
            state={"engineSessionId": opened.get("sessionId") or ""},
        )

    def _ol_addition_cookie(self, provider: str) -> str:
        try:
            add = self.ol.client().storage_addition(f"{PERSONAL_MOUNT_PREFIX}{provider}")
            return str(add.get("cookie") or "")
        except Exception:
            return ""

    def _open_ol_share_mount(
        self, provider: str, pname: str, driver: str, code: str, pwd: str, raw_text: str
    ) -> dict:
        cookie = self._ol_addition_cookie(provider)
        if not cookie:
            return self._need_login_result(
                provider, pname, f"解析 {pname} 分享需要先登录 {pname}（点上方 {pname} 图标登录）"
            )
        defaults = self._driver_defaults(driver)
        addition = self._coerce_addition(
            driver, {**defaults, "cookie": cookie, "share_code": code, "receive_code": pwd}
        )
        return self._create_and_read_share_mount(
            provider, pname, driver, addition, share_code=code, share_pwd=pwd
        )

    def _open_ol_share_mount_url(
        self, provider: str, pname: str, driver: str, url: str, pwd: str
    ) -> dict:
        defaults = self._driver_defaults(driver)
        addition = self._coerce_addition(driver, {**defaults, "url": url, "password": pwd or ""})
        return self._create_and_read_share_mount(provider, pname, driver, addition)

    def _create_and_read_share_mount(
        self,
        provider: str,
        pname: str,
        driver: str,
        addition: dict,
        share_code: str = "",
        share_pwd: str = "",
    ) -> dict:
        ol = self._ol()
        mount = f"{SHARE_MOUNT_PREFIX}{uuid.uuid4().hex[:10]}"
        try:
            st = ol.upsert_storage(mount, driver, addition, remark="GG-Agent 临时分享解析")[0]
            items = ol.list(mount, refresh=True)
        except Exception as e:
            # 清理挂载失败的残留存储
            try:
                st = ol.find_storage(mount)
                if st:
                    ol.delete_storage(int(st["id"]))
            except Exception:
                pass
            msg = str(e)
            if share_code and (
                "password" in msg.lower() or "提取码" in msg or "code" in msg.lower()
            ):
                return self._password_response(provider, pname, bool(share_pwd))
            raise PanServiceError(502, "pan_share_failed", f"{pname} 分享解析失败：{msg}") from e
        entries = [
            {
                "id": str(x.get("name")),
                "name": str(x.get("name") or ""),
                "isDir": bool(x.get("is_dir")),
                "size": int(x.get("size") or 0),
                "path": str(x.get("name") or ""),
                "relPath": str(x.get("name") or ""),
            }
            for x in items
        ]
        return self._build_share_result(
            route="openlist",
            provider=provider,
            provider_name=pname,
            title=f"{pname}分享 {share_code or ''}".strip(),
            entries=entries,
            can_download=True,
            can_transfer=False,
            download_note="经 OpenList 分享驱动解析下载到本地 downloads 目录",
            transfer_note="分享链接已可直接解析下载，无需先转存；如需备份请登录网盘后下载再上传",
            state={"mount": mount, "storageId": st.get("id")},
        )

    # ------------------------------------------------------------------
    # 子目录展开
    # ------------------------------------------------------------------
    def share_list_dir(self, session_key: str, dir_id: str, name: str = "") -> dict:
        s = self._get_session(session_key)
        route = s["route"]
        if route == "engine":
            items = self._engine().list_dir(s["engineSessionId"], dir_id) or []
            entries = [
                {
                    "id": str(e.get("id")),
                    "name": str(e.get("name")),
                    "isDir": bool(e.get("isDir")),
                    "size": e.get("size", 0),
                    "path": str(
                        e.get("path") or f"{name}/{e.get('name')}" if name else str(e.get("name"))
                    ),
                    # 必须原样透传：夸克引擎用整条 Entry（含 modTime/path）回查缓存，
                    # 少字段就会「找不到这个文件的信息，请重新解析」。
                    "modTime": int(e.get("modTime") or 0),
                }
                for e in items
            ]
            return {"entries": entries}
        if route == "openlist":
            mount = s["mount"]
            rel = s.get("dirPaths", {}).get(dir_id) or name or dir_id
            full = mount.rstrip("/") + "/" + rel.strip("/")
            items = self.ol.client().list(full)
            dir_paths = dict(s.get("dirPaths") or {})
            out = []
            for x in items:
                nm = str(x.get("name"))
                rp = (rel.strip("/") + "/" + nm) if rel.strip("/") else nm
                if x.get("is_dir"):
                    dir_paths[f"path:{rp}"] = rp
                out.append(
                    {
                        "id": f"path:{rp}" if x.get("is_dir") else f"file:{rp}",
                        "name": nm,
                        "isDir": bool(x.get("is_dir")),
                        "size": int(x.get("size") or 0),
                        "path": rp,
                        "relPath": rp,
                    }
                )
            s["dirPaths"] = dir_paths
            return {"entries": out}
        if route == "uc":
            # UC 子目录浏览：dir_id 为分享目录 fid
            uc = extra.UCClient(s["cookie"])
            entries, items_map = uc.list_share_dir(s["shareId"], s["stoken"], dir_id, 1)
            merged = dict(s.get("items") or {})
            for k, v in items_map.items():
                v["relParent"] = s.get("dirPaths", {}).get(dir_id) or ""
                merged[k] = v
            dp = dict(s.get("dirPaths") or {})
            prefix = (
                (dp.get(dir_id) + "/" + name)
                if (dp.get(dir_id) and name)
                else (name or dp.get(dir_id) or "")
            )
            for e in entries:
                e["relPath"] = (prefix.strip("/") + "/" + e["name"]) if prefix else e["name"]
                if e["id"] in merged:
                    merged[e["id"]]["relParent"] = prefix.strip("/") if not e["isDir"] else prefix
            for e in entries:
                if e["isDir"]:
                    dp[e["id"]] = (prefix.strip("/") + "/" + e["name"]) if prefix else e["name"]
            s["items"] = merged
            s["dirPaths"] = dp
            return {"entries": entries}
        if route == "aliyun":
            uc = extra.AliyunClient(self._ali_access_token_optional())
            r = uc.open_share(s["shareId"], parent_file_id=dir_id)
            base = s.get("dirPaths", {}).get(dir_id) or name or ""
            out = []
            for e in r["entries"]:
                e["relPath"] = (base.strip("/") + "/" + e["name"]) if base.strip("/") else e["name"]
                out.append(e)
            dp = dict(s.get("dirPaths") or {})
            for e in out:
                if e["isDir"]:
                    dp[e["id"]] = e["relPath"]
            s["dirPaths"] = dp
            return {"entries": out}
        raise PanServiceError(400, "unsupported_route", "该分享不支持展开子目录")

    # ------------------------------------------------------------------
    # 转存到自己网盘
    # ------------------------------------------------------------------
    def share_save(
        self, session_key: str, entries: list[dict], target_dir: str = "/GG-Agent转存"
    ) -> dict:
        s = self._get_session(session_key)
        route = s["route"]
        target_dir = (target_dir or "/GG-Agent转存").strip()
        if route == "engine":
            try:
                r = self._engine().save_share(s["engineSessionId"], entries, target_dir)
            except PanEngineError as e:
                if "method" in str(e).lower() or "not found" in str(e).lower():
                    raise PanServiceError(
                        501,
                        "engine_needs_update",
                        "当前 pan-engine 版本不含 saveShare 方法，请更新引擎",
                    ) from e
                raise PanServiceError(502, "pan_save_failed", f"转存失败：{e}") from e
            return {
                "route": "engine",
                "provider": s["provider"],
                "dir": r.get("dir") or target_dir,
                "count": r.get("count", len(r.get("saved") or [])),
                "saved": r.get("saved") or [],
                "errors": r.get("errors") or [],
                "message": self._save_summary(
                    len(r.get("saved") or []), r.get("errors") or [], r.get("dir") or target_dir
                ),
            }
        if route == "uc":
            uc = extra.UCClient(s["cookie"])
            selected = self._enrich_uc_items(s, entries)
            if not selected:
                raise PanServiceError(400, "empty_selection", "请先勾选要转存的文件")
            try:
                r = uc.save_items(s["shareId"], s["stoken"], selected, target_dir)
            except extra.ExtraPanError as e:
                raise PanServiceError(502, "pan_save_failed", f"UC 转存失败：{e}") from e
            return {
                "route": "uc",
                "provider": "uc",
                **r,
                "message": self._save_summary(r["count"], r["errors"], r["dir"]),
            }
        if route == "aliyun":
            token = self._ali_access_token_optional()
            if not token:
                raise PanServiceError(401, "login_required", "转存到阿里云盘需要先登录阿里云盘")
            uc = extra.AliyunClient(token)
            try:
                did, parent_id = uc.ensure_dir_path(target_dir)
            except Exception as e:
                raise PanServiceError(502, "pan_save_failed", f"阿里云盘目标目录不可用：{e}") from e
            saved = []
            errs = []
            for e in entries:
                try:
                    uc.copy_share_file(s["shareId"], s["shareToken"], str(e["id"]), did, parent_id)
                    saved.append(
                        {
                            "name": e.get("name"),
                            "path": target_dir.rstrip("/") + "/" + str(e.get("name")),
                        }
                    )
                except Exception as ex:
                    errs.append(f"{e.get('name')}: {ex}")
            if not saved and errs:
                raise PanServiceError(502, "pan_save_failed", f"阿里云盘转存失败：{errs[0]}")
            return {
                "route": "aliyun",
                "provider": "aliyun",
                "dir": target_dir,
                "count": len(saved),
                "saved": saved,
                "errors": errs,
                "message": self._save_summary(len(saved), errs, target_dir),
            }
        raise PanServiceError(
            400,
            "transfer_unsupported",
            "该分享通道不支持直接转存到网盘（支持转存的来源：百度/夸克/123/PikPak/UC/阿里云盘）。可使用「下载到本地」保存文件。",
        )

    def _save_summary(self, ok_count: int, errors: list, target: str) -> str:
        if not errors:
            return f"转存成功！共 {ok_count} 项已保存到你的网盘目录「{target}」。"
        if ok_count:
            return f"部分转存成功（成功 {ok_count} 项，失败 {len(errors)} 项）：{errors[0]}"
        return f"转存失败：{errors[0] if errors else '未知原因'}"

    def _enrich_uc_items(self, s: dict, selected: list[dict]) -> list[dict]:
        items = s.get("items") or {}
        out = []
        for e in selected:
            info = dict(items.get(str(e.get("id"))) or {})
            info["id"] = str(e.get("id"))
            info["name"] = str(e.get("name") or info.get("name") or "")
            info["pdirFid"] = info.get("pdirFid") or str(e.get("pdirFid") or "0")
            if not info.get("token"):
                # 跨页未缓存 token 时从当前页重新拉取一次对应目录
                try:
                    uc = extra.UCClient(s["cookie"])
                    _, imap = uc.list_share_dir(s["shareId"], s["stoken"], info["pdirFid"], 1)
                    info = {**imap.get(info["id"], info)}
                except Exception:
                    pass
            info["relParent"] = str(e.get("relParent") or "")
            out.append(info)
        return out

    # ------------------------------------------------------------------
    # 下载执行辅助（供 server.py 包装 job 调用）
    # ------------------------------------------------------------------
    def submit_engine_download(self, session_key: str, entries: list[dict]) -> dict:
        s = self._get_session(session_key)
        save_dir = str(self.ws_root / "downloads")
        try:
            r = self._engine().add_share_tasks(entries, save_dir, s["engineSessionId"])
        except PanEngineError as e:
            raise PanServiceError(502, "pan_download_failed", f"提交引擎下载失败：{e}") from e
        added = r.get("added") or []
        if not added:
            errs = r.get("errors") or []
            raise PanServiceError(
                502,
                "pan_download_failed",
                "引擎未收下任务："
                + ("；".join(str(x) for x in errs) if errs else "请确认已登录该网盘"),
            )
        return {
            "route": "engine",
            "state": "submitted",
            "engineTasks": added,
            "errors": r.get("errors") or [],
            "detail": (
                f"已提交 {len(added)} 个下载任务到网盘引擎队列，下方「引擎下载队列」显示实时进度"
            ),
        }

    def engine_tasks(self) -> dict:
        if not self._engine_ready():
            return {"tasks": [], "available": False}
        try:
            tasks = self._engine().tasks() or []
            return {"tasks": tasks, "available": True}
        except Exception as e:
            return {"tasks": [], "available": False, "error": str(e)}

    def uc_download_batch(
        self, session_key: str, entries: list[dict], on_progress=None, should_cancel=None
    ) -> list[Path]:
        from gg_agent.m1_downloader.fallback import direct_download
        from gg_agent.m1_downloader.openlist_client import _safe_dest_name

        urls = self.uc_prepare_direct_downloads(session_key, entries)
        base = (self.ws_root / "downloads").resolve()
        base.mkdir(parents=True, exist_ok=True)
        out: list[Path] = []
        for name, url in urls:
            dest = (base / _safe_dest_name(name)).resolve()
            if dest.exists():
                stem, suf = dest.stem, dest.suffix
                n = 1
                while dest.exists():
                    dest = base / f"{stem}-{n}{suf}"
                    n += 1
            p = direct_download(url, dest, on_progress=on_progress, should_cancel=should_cancel)
            out.append(p)
        return out

    def uc_prepare_direct_downloads(
        self, session_key: str, entries: list[dict], on_progress=None
    ) -> list[tuple[str, str]]:
        """UC 分享下载：先转存到「GG-Agent下载暂存」，再按文件名定位 fid 取直链。"""
        s = self._get_session(session_key)
        uc = extra.UCClient(s["cookie"])
        stage_dir = "/GG-Agent下载暂存"
        selected = self._enrich_uc_items(s, entries)
        if not selected:
            raise extra.ExtraPanError("请先勾选要下载的文件", "empty_selection")
        sr = uc.save_items(s["shareId"], s["stoken"], selected, stage_dir)
        if not sr["count"] and sr["errors"]:
            raise extra.ExtraPanError(f"UC 下载前转存失败：{sr['errors'][0]}")
        did = uc.ensure_dir(stage_dir)
        own = uc.list_own(did)
        by_name = {str(x.get("file_name")): str(x.get("fid")) for x in own}
        out: list[tuple[str, str]] = []
        for e in entries:
            fid = by_name.get(str(e.get("name")))
            if not fid:
                raise extra.ExtraPanError(
                    f"转存后在 UC「{stage_dir}」中未找到「{e.get('name')}」，请打开网盘核对"
                )
            url = uc.download_url(fid)
            out.append((str(e.get("name")), url))
        return out

    def ol_download_file(
        self,
        mount: str,
        rel_path: str,
        dest_dir: Path,
        on_progress=None,
        should_cancel=None,
        expected_sha256=None,
    ) -> Path:
        ol = self.ol.client()
        full = mount.rstrip("/") + "/" + rel_path.strip("/")
        return ol.download(
            full,
            dest_dir,
            on_progress=on_progress,
            should_cancel=should_cancel,
            expected_sha256=expected_sha256,
        )

    def download_openlist_batch(
        self,
        mount: str,
        rel_paths: list[str],
        batch_name: str,
        on_progress=None,
        should_cancel=None,
    ) -> list[Path]:
        from gg_agent.m1_downloader.openlist_client import _safe_dest_name

        safe_batch = _safe_dest_name(batch_name or "pan_share")
        base = (self.ws_root / "downloads" / safe_batch).resolve()
        base.mkdir(parents=True, exist_ok=True)
        ol = self.ol.client()
        out: list[Path] = []
        for idx, rp in enumerate(rel_paths):
            clean_parts = [p for p in rp.replace("\\", "/").split("/") if p not in ("", ".", "..")]
            if not clean_parts:
                continue
            target_dir = (base / Path(*clean_parts[:-1])).resolve()
            if not target_dir.is_relative_to(base):
                raise PanServiceError(400, "invalid_path", "分享路径越界")
            target_dir.mkdir(parents=True, exist_ok=True)
            # 用 OpenList get 拿准确文件名与直链，落到保留结构的目录
            full = mount.rstrip("/") + "/" + "/".join(clean_parts)
            info = ol.get(full)
            raw_url = str(info.get("raw_url") or "")
            if not raw_url:
                raise PanServiceError(
                    502, "pan_download_failed", f"{clean_parts[-1]} 没有可用下载地址"
                )
            if raw_url.startswith("/"):
                raw_url = ol.base_url + raw_url
            fname = _safe_dest_name(str(info.get("name") or clean_parts[-1]))
            dest = (target_dir / fname).resolve()
            from gg_agent.m1_downloader.fallback import direct_download

            url = raw_url
            for attempt in range(4):
                try:
                    p = direct_download(
                        url, dest, on_progress=on_progress, should_cancel=should_cancel
                    )
                    out.append(p)
                    break
                except Exception as e:
                    import urllib.error as _ue

                    if isinstance(e, _ue.HTTPError) and e.code in (401, 403) and attempt < 3:
                        fresh = str(ol.raw_url(full) or "")
                        if fresh.startswith("/"):
                            fresh = ol.base_url + fresh
                        if fresh and fresh != url:
                            url = fresh
                            continue
                    raise
            if on_progress:
                on_progress(idx + 1, len(rel_paths))
        return out

    # ------------------------------------------------------------------
    # 阿里云盘 access_token 获取（复用 OpenList 已存 refresh_token）
    # ------------------------------------------------------------------
    def _ali_access_token_optional(self) -> str:
        add = self._ol_storage_addition_safe("aliyun")
        rt = str(add.get("refresh_token") or "").strip()
        if not rt:
            return ""
        # 优先走 OpenList 在线换票接口（与驱动一致），失败再试阿里官方 oauth 端点
        for url, body in [
            ("https://api.oplist.org/alicloud/renewapi", {"refresh_token": rt}),
            (
                "https://openapi.alipan.com/oauth/access_token",
                {"grant_type": "refresh_token", "refresh_token": rt},
            ),
        ]:
            try:
                d, _ = extra._request("POST", url, body, timeout=15)
                at = str((d or {}).get("access_token") or "")
                new_rt = str((d or {}).get("refresh_token") or "")
                if at:
                    if new_rt and new_rt != rt:
                        try:
                            ol = self.ol.client()
                            st = ol.find_storage(f"{PERSONAL_MOUNT_PREFIX}aliyun")
                            if st:
                                ol.upsert_storage(
                                    f"{PERSONAL_MOUNT_PREFIX}aliyun",
                                    "AliyundriveOpen",
                                    {"refresh_token": new_rt},
                                )
                        except Exception:
                            pass
                    return at
            except Exception:
                continue
        return ""

    def _ol_storage_addition_safe(self, provider: str) -> dict:
        try:
            return self.ol.client().storage_addition(f"{PERSONAL_MOUNT_PREFIX}{provider}")
        except Exception:
            return {}

    # ------------------------------------------------------------------
    # 网盘内文件浏览（已登录用户直接下载自己网盘里的文件）
    # ------------------------------------------------------------------
    def drive_list(self, provider: str, path: str = "", refresh: bool = False) -> dict:
        p = get_provider(provider)
        if not p:
            raise PanServiceError(404, "unknown_provider", f"未知网盘：{provider}")
        if p["channel"] == "openlist":
            mount = f"{PERSONAL_MOUNT_PREFIX}{provider}"
            full = mount + ("/" + path.strip("/") if path.strip("/") else "")
            items = self.ol.client().list(full, refresh=refresh)
            rel_base = path.strip("/")
            entries = []
            for x in items:
                rp = (rel_base + "/" + str(x.get("name"))) if rel_base else str(x.get("name"))
                entries.append(
                    {
                        "id": rp,
                        "name": str(x.get("name")),
                        "isDir": bool(x.get("is_dir")),
                        "size": int(x.get("size") or 0),
                        "path": rp,
                    }
                )
            return {"provider": provider, "path": rel_base, "entries": entries}
        if p["channel"] == "engine":
            raise PanServiceError(
                400,
                "use_share_for_engine",
                "百度/夸克/123/PikPak 请直接粘贴分享链接解析下载（引擎按分享自动处理转存）。",
            )
        raise PanServiceError(400, "unsupported_provider", "Telegram 请直接粘贴 t.me 频道链接下载")

    # ------------------------------------------------------------------
    # Telegram（映射引擎 tg* 协议）
    # ------------------------------------------------------------------
    def _ensure_tg_proxy(self, eng) -> str:
        """单飞探测本机 Telegram 代理；首次未找到时按冷却时间重试，避免永久缓存空结果。"""
        with self._tg_proxy_lock:
            now = time.monotonic()
            if self._tg_proxy is None or (
                not self._tg_proxy
                and self._tg_proxy_last_probe
                and now - self._tg_proxy_last_probe >= TG_PROXY_RETRY_COOLDOWN
            ):
                self._tg_proxy_last_probe = now
                self._tg_proxy = detect_tg_proxy()
                if self._tg_proxy:
                    with contextlib.suppress(Exception):
                        eng.tg_config(self._tg_proxy)
            return self._tg_proxy or ""

    def tg(self, body: dict) -> dict:
        action = str(body.get("action") or "status")
        try:
            eng = self._engine()
            if action == "status":
                return {"status": eng.tg_status(), "proxy": self._ensure_tg_proxy(eng)}
            if action == "config":
                proxy = str(body.get("proxy") or "").strip()
                with self._tg_proxy_lock:
                    self._tg_proxy = proxy
                    self._tg_proxy_last_probe = time.monotonic()
                return {"result": eng.tg_config(proxy), "proxy": proxy}
            self._ensure_tg_proxy(eng)
            if action == "set_api":
                try:
                    api_id = int(body.get("apiId") or 0)
                except (TypeError, ValueError):
                    raise PanServiceError(400, "invalid_api", "api_id 应该是纯数字") from None
                api_hash = str(body.get("apiHash") or "").strip()
                if api_id < 0:
                    raise PanServiceError(400, "invalid_api", "api_id 应该是纯数字")
                if api_id and (
                    len(api_hash) != 32
                    or any(c not in "0123456789abcdefABCDEF" for c in api_hash)
                ):
                    raise PanServiceError(
                        400,
                        "invalid_api",
                        "api_hash 应该是 32 位字母数字"
                        "（在 my.telegram.org → API development tools 复制）",
                    )
                return {"status": eng.tg_set_api(api_id, api_hash if api_id else "")}
            if action == "login_qr":
                return {"state": eng.tg_login_qr()}
            if action == "login_state":
                return {"state": eng.tg_login_state()}
            if action == "send_code":
                phone = str(body.get("phone") or "").strip()
                if not phone:
                    raise PanServiceError(
                        400, "missing_field", "请填写手机号（含国家区号，如 +86…）"
                    )
                return {"state": eng.tg_send_code(phone)}
            if action == "resend_code":
                return {"state": eng.tg_resend_code()}
            if action == "sign_in":
                return {"state": eng.tg_sign_in(str(body.get("code") or "").strip())}
            if action == "password":
                return {"state": eng.tg_password(str(body.get("password") or ""))}
            if action == "cancel":
                eng.tg_cancel_login()
                return {"ok": True}
            if action == "logout":
                eng.tg_logout()
                if self._tg_open_session:
                    with contextlib.suppress(Exception):
                        eng.tg_close(self._tg_open_session)
                    self._tg_open_session = ""
                return {"ok": True}
            if action == "open":
                url = str(body.get("url") or "").strip()
                if not url:
                    raise PanServiceError(400, "invalid_link", "请粘贴 t.me 链接")
                opened = eng.tg_open(url) or {}
                session_id = str(opened.get("sessionId") or "")
                kind = str(body.get("kind") or "file")
                scanned = eng.tg_scan(session_id, kind=kind, limit=200) if session_id else {}
                # 只关闭上一次解析留下的会话：本次会话还带着 sessionId 供下载使用。
                if session_id and session_id != self._tg_open_session:
                    prev = self._tg_open_session
                    if prev:
                        with contextlib.suppress(Exception):
                            eng.tg_close(prev)
                    self._tg_open_session = session_id
                return {"opened": opened, "scan": scanned}
            if action == "download":
                ids = [str(x) for x in (body.get("ids") or [])]
                if not ids:
                    raise PanServiceError(400, "empty_selection", "请先选择要下载的文件")
                save_dir = str(self.ws_root / "downloads")
                r = eng.tg_download(ids, save_dir, str(body.get("sessionId") or "")) or {}
                return {
                    "route": "telegram",
                    "state": "submitted",
                    "engineTasks": r.get("added") or [],
                    "errors": r.get("errors") or [],
                    "detail": "已提交 Telegram 下载到引擎队列",
                }
        except PanEngineError as e:
            raise PanServiceError(502, "telegram_error", str(e)) from e
        raise PanServiceError(400, "invalid_action", f"不支持的 Telegram 操作：{action}")

    def aliyun_download_batch(
        self, session_key: str, entries: list[dict], on_progress=None, should_cancel=None
    ) -> list[Path]:
        from gg_agent.m1_downloader.fallback import direct_download
        from gg_agent.m1_downloader.openlist_client import _safe_dest_name

        s = self._get_session(session_key)
        token = self._ali_access_token_optional()
        if not token:
            raise PanServiceError(401, "login_required", "下载阿里云盘分享文件需要先登录阿里云盘")
        uc = extra.AliyunClient(token)
        base = (self.ws_root / "downloads").resolve()
        base.mkdir(parents=True, exist_ok=True)
        out: list[Path] = []
        saved_files: dict[str, str] = {}
        for e in entries:
            if e.get("isDir"):
                raise PanServiceError(
                    400, "select_files_only", "阿里云盘分享直下请勾选文件（文件夹请先转存后再下）"
                )
            fid = str(e.get("id"))
            name = str(e.get("name") or fid)
            try:
                url = uc.share_download_url(s["shareId"], s["shareToken"], fid)
            except extra.ExtraPanError:
                # 部分阿里分享限制必须转存后才能下载：自动转存到自己网盘再取下载地址
                did, pid = uc.ensure_dir_path("/GG-Agent下载暂存")
                cr = uc.copy_share_file(s["shareId"], s["shareToken"], fid, did, pid)
                new_id = str(cr.get("file_id") or "")
                if not new_id:
                    raise PanServiceError(
                        502, "pan_download_failed", f"{name} 转存后未返回文件 ID"
                    ) from None
                d, _ = extra._request(
                    "POST",
                    f"{extra._ALI_API}/v2/file/get_download_url",
                    {"drive_id": did, "file_id": new_id, "expire_sec": 600},
                    headers=uc._auth_headers(),
                    timeout=20,
                )
                url = str(d.get("download_url") or "")
                saved_files[fid] = new_id
                if not url:
                    raise PanServiceError(
                        502, "pan_download_failed", f"{name} 未获取到下载地址"
                    ) from None
            dest = (base / _safe_dest_name(name)).resolve()
            if dest.exists():
                stem, suf = dest.stem, dest.suffix
                n = 1
                while dest.exists():
                    dest = base / f"{stem}-{n}{suf}"
                    n += 1
            out.append(
                direct_download(url, dest, on_progress=on_progress, should_cancel=should_cancel)
            )
        return out

    def close(self) -> None:
        self._close_web_logins()
        with contextlib.suppress(Exception):
            self.ol.stop()
