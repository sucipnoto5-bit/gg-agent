"""OpenList 客户端与本地托管桥接（#162 之后的多网盘补齐层）。

AGPL 边界：OpenList 是独立外部进程，只监听 127.0.0.1，GG-Agent 仅经 HTTP API
调用、不链接其代码。凭证保存在 OpenList 自己的存储配置里，侧车不解析用户密码。

托管模式（默认）：
- 侧车按需拉起本机 openlist.exe，数据目录独立（默认 %APPDATA%/gg-agent/openlist），
  config.json 里的 db/log/temp 一律写绝对路径并绑定 127.0.0.1（绝不对局域网开放）。
- 鉴权直接读取 OpenList 数据库 x_setting_items 里的长期 token（openlist-...），
  不需要交互式输入 admin 密码，也不会 48h JWT 过期。
- 外部模式：设置 GG_AGENT_OPENLIST_URL 与 GG_AGENT_OPENLIST_TOKEN 时，优先连接
  用户已有的 OpenList 实例（兼容早期配置）。
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from gg_agent.m1_downloader.fallback import direct_download
from gg_agent.m2_extractor.winpaths import plan_names

_ERROR_KINDS: list[tuple[str, tuple[str, ...], str]] = [
    (
        "login_locked",
        ("too many unsuccessful sign-in",),
        "OpenList 登录已被锁定（连续输错密码），请稍后重启后再试",
    ),
    (
        "auth_expired",
        ("token is expired", "token is invalidated", "invalid token"),
        "网盘登录凭证已过期，请重新登录该网盘",
    ),
    (
        "rate_limited",
        ("too many requests", "rate limit"),
        "网盘限流中（请求太密），稍等一会儿再试",
    ),
    (
        "credential_expired",
        (
            "securitytokenexpired",
            "invalidaccesskeyid",
            "cookie expired",
            "refresh token is invalid",
        ),
        "网盘凭证已失效，请重新登录该网盘获取新凭证",
    ),
    (
        "storage_not_found",
        ("storage not found", "failed get storage"),
        "该网盘尚未挂载（请先登录该网盘）",
    ),
    (
        "mount_failed",
        ("failed to init", "driver init", "failed init storage"),
        "网盘登录凭证校验未通过（账号密码或 Cookie/Token 有误，或被要求验证码）",
    ),
]


def classify_error(code: int, message: str) -> tuple[str, str]:
    text = (message or "").lower()
    for kind, needles, hint in _ERROR_KINDS:
        if any(n in text for n in needles):
            return kind, hint
    if code == 401:
        return "auth_expired", "登录凭证无效或已过期，请重新登录"
    if code == 403:
        return (
            "forbidden_ambiguous",
            "网盘拒绝访问（403）：可能是凭证权限不足、临时凭证过期或触发风控",
        )
    if code == 429:
        return "rate_limited", "请求过于频繁，稍后再试"
    return "unknown", ""


# 访问本机 OpenList 必须绕过系统/环境代理：用户开了 Clash 等系统代理时，
# urllib 默认会把 127.0.0.1 也送进代理，导致本地接口超时或失败。
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class OpenListError(RuntimeError):
    def __init__(self, code: int, message: str):
        self.kind, hint = classify_error(code, message)
        self.hint = hint
        super().__init__(f"{message}（{hint}）" if hint and hint not in message else message)
        self.code = code


def _safe_dest_name(name: str) -> str:
    base = str(name).replace(chr(92), "/").rstrip("/").split("/")[-1].strip()
    if base in ("", ".", ".."):
        base = "download.bin"
    return plan_names([base]).mapping[base]


def _http_error(e: urllib.error.HTTPError, what: str) -> OpenListError:
    message = ""
    try:
        d = json.loads(e.read().decode("utf-8", "replace"))
        message = str(d.get("message") or "")
    except Exception:
        message = ""
    return OpenListError(e.code, message or f"{what}: HTTP {e.code}")


class OpenListClient:
    name = "openlist"

    def __init__(self, base_url: str, token: str, timeout: float = 60):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _headers(self) -> dict:
        return {"Authorization": self.token, "Content-Type": "application/json"}

    def _call(self, method: str, api_path: str, body: dict | None = None) -> object:
        data = (
            json.dumps(body or {}, ensure_ascii=False).encode("utf-8")
            if method in ("POST", "PUT")
            else None
        )
        req = urllib.request.Request(
            f"{self.base_url}{api_path}", data=data, headers=self._headers(), method=method
        )
        try:
            with _LOCAL_OPENER.open(req, timeout=self.timeout) as r:
                d = json.load(r)
        except urllib.error.HTTPError as e:
            raise _http_error(e, f"OpenList {api_path}") from e
        except urllib.error.URLError as e:
            raise OpenListError(502, f"无法连接 OpenList 服务：{e.reason}") from e
        if not isinstance(d, dict) or d.get("code") != 200:
            code = d.get("code", 500) if isinstance(d, dict) else 500
            msg = d.get("message", "未知错误") if isinstance(d, dict) else str(d)
            raise OpenListError(int(code or 500), str(msg))
        return d.get("data")

    # ---- 驱动与存储管理 -------------------------------------------------
    def driver_names(self) -> list[str]:
        data = self._call("GET", "/api/admin/driver/names")
        if isinstance(data, dict):
            out: list[str] = []
            for v in data.values():
                if isinstance(v, list):
                    out.extend(str(x) for x in v)
            return out
        return [str(x) for x in (data or [])]

    def driver_info(self, driver: str) -> dict:
        data = self._call(
            "GET", "/api/admin/driver/info?driver=" + urllib.parse.quote(driver, safe="")
        )
        return data if isinstance(data, dict) else {}

    def list_storages(self) -> list[dict]:
        data = self._call("GET", "/api/admin/storage/list")
        if isinstance(data, dict):
            return list(data.get("content") or [])
        return []

    def get_storage(self, storage_id: int) -> dict:
        data = self._call("GET", f"/api/admin/storage/get?id={int(storage_id)}")
        return data if isinstance(data, dict) else {}

    def find_storage(self, mount_path: str) -> dict | None:
        target = mount_path.rstrip("/") or "/"
        for s in self.list_storages():
            if (str(s.get("mount_path") or "").rstrip("/") or "/") == target:
                return s
        return None

    def create_storage(
        self, mount_path: str, driver: str, addition: dict, remark: str = ""
    ) -> dict:
        body = {
            "mount_path": mount_path,
            "order": 0,
            "driver": driver,
            "cache_expiration": 30,
            "status": "work",
            "remark": remark,
            "web_proxy": False,
            "disable_proxy_sign": False,
            "webdav_policy": "native_proxy",
            "down_proxy_url": "",
            "extract_folder": "",
            "enable_sign": False,
            "addition": json.dumps(addition, ensure_ascii=False),
        }
        data = self._call("POST", "/api/admin/storage/create", body)
        return data if isinstance(data, dict) else {}

    def upsert_storage(
        self, mount_path: str, driver: str, addition: dict, remark: str = ""
    ) -> tuple[dict, bool]:
        """存在则更新（保留未显式给出的已有字段），不存在则创建。返回 (storage, created)。"""
        existing = self.find_storage(mount_path)
        if existing is None:
            created = self.create_storage(mount_path, driver, addition, remark)
            sid = created.get("id")
            if not sid:
                found = self.find_storage(mount_path)
                if not found:
                    raise OpenListError(500, "存储创建后未能查到，请检查 OpenList 状态")
                return found, True
            return self.get_storage(int(sid)), True
        try:
            old_add = json.loads(existing.get("addition") or "{}")
        except Exception:
            old_add = {}
        merged = {**old_add, **addition}
        body = dict(existing)
        body.update(
            {
                "driver": driver,
                "mount_path": mount_path,
                "addition": json.dumps(merged, ensure_ascii=False),
                "disabled": False,
                "status": "work",
                "remark": remark or existing.get("remark") or "",
            }
        )
        self._call("POST", "/api/admin/storage/update", body)
        return self.get_storage(int(existing["id"])), False

    def delete_storage(self, storage_id: int) -> None:
        self._call("POST", f"/api/admin/storage/delete?id={int(storage_id)}", {})

    def storage_addition(self, mount_path: str) -> dict:
        s = self.find_storage(mount_path)
        if not s:
            return {}
        try:
            return json.loads(s.get("addition") or "{}")
        except Exception:
            return {}

    # ---- 文件浏览与下载 -------------------------------------------------
    def list(self, path: str = "/", refresh: bool = False, limit_pages: int = 200) -> list[dict]:
        per_page = 500
        entries: list[dict] = []
        page = 1
        while True:
            data = self._call(
                "POST",
                "/api/fs/list",
                {
                    "path": path,
                    "page": page,
                    "per_page": per_page,
                    "refresh": bool(refresh) and page == 1,
                },
            )
            data = data if isinstance(data, dict) else {}
            content = data.get("content") or []
            entries.extend(content)
            total = data.get("total")
            if isinstance(total, int) and len(entries) >= total:
                break
            if not content:
                break
            if not isinstance(total, int) and len(content) < per_page:
                break
            page += 1
            if page > limit_pages:
                break
        return entries

    def get(self, path: str) -> dict:
        data = self._call("POST", "/api/fs/get", {"path": path})
        return data if isinstance(data, dict) else {}

    def raw_url(self, path: str) -> str:
        raw = str(self.get(path).get("raw_url") or "")
        if not raw:
            raise OpenListError(500, f"{path} 没有可用的下载地址")
        if raw.startswith("/"):
            raw = self.base_url + raw
        return raw

    def download(
        self,
        src_path: str,
        dest_dir: str | Path,
        on_progress=None,
        should_cancel=None,
        expected_sha256: str | None = None,
    ) -> Path:
        info = self.get(src_path)
        name = info.get("name") or Path(src_path).name
        raw_url = str(info.get("raw_url") or "")
        if not raw_url:
            raise OpenListError(500, f"{src_path} 没有可用的下载地址")
        if raw_url.startswith("/"):
            raw_url = self.base_url + raw_url
        dest_dir = Path(dest_dir).resolve()
        dest = (dest_dir / _safe_dest_name(name)).resolve()
        if dest.parent != dest_dir:
            raise OpenListError(500, f"文件名净化后越出下载目录：{name!r}")
        url = raw_url
        for attempt in range(4):
            try:
                extra = {"should_cancel": should_cancel} if should_cancel is not None else {}
                return direct_download(
                    url, dest, expected_sha256=expected_sha256, on_progress=on_progress, **extra
                )
            except urllib.error.HTTPError as e:
                if e.code not in (401, 403) or attempt == 3:
                    raise
                fresh = self.raw_url(src_path)
                if fresh == url:
                    raise
                url = fresh
        return dest

    # ---- 离线下载（转存到网盘目录）-------------------------------------
    def add_offline_download(
        self,
        path: str,
        urls: list[str],
        tool: str = "",
        delete_policy: str = "delete_on_upload_succeed",
    ) -> object:
        body = {"path": path, "urls": urls}
        if tool:
            body["tool"] = tool
        try:
            return self._call("POST", "/api/fs/add_offline_download", body)
        except OpenListError as e:
            if e.code == 404 or "not_found" in str(e.kind):
                raise OpenListError(501, f"当前 OpenList 不支持离线下载接口：{e}") from e
            raise


# ---------------------------------------------------------------------------
# 本地托管进程管理
# ---------------------------------------------------------------------------

_DEFAULT_PORT = 15244


def _free_port(preferred: int) -> int:
    for port in range(preferred, preferred + 40):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def find_openlist_binary() -> str | None:
    env = os.environ.get("GG_AGENT_OPENLIST_BIN", "").strip()
    cands = [
        env,
        r"E:\gg-tools\openlist-dist\openlist.exe",
        r"C:\gg-tools\openlist-dist\openlist.exe",
    ]
    which = shutil.which("openlist") or shutil.which("openlist.exe")
    if which:
        cands.append(which)
    for c in cands:
        if c and Path(c).is_file():
            return str(Path(c))
    return None


def default_openlist_data_dir() -> Path:
    env = os.environ.get("GG_AGENT_OPENLIST_DATA", "").strip()
    if env:
        return Path(env)
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "gg-agent" / "openlist"


def _read_db_token(db_path: Path) -> str:
    uri = f"file:{urllib.request.quote(str(db_path).replace(chr(92), '/'), safe='/:')}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=3)
    try:
        row = conn.execute("SELECT value FROM x_setting_items WHERE key='token'").fetchone()
        return str(row[0]) if row and row[0] else ""
    finally:
        conn.close()


# OpenList 4.x 全新库初始化时只有 guest 行、没有 admin 行，导致管理鉴权中间件报
# "record not found"。先补一行初始 admin，再立刻通过 API 把密码改成随机强密码，
# 之后全程使用数据库里的长效 setting token（openlist-...）鉴权，初始密码不落地留存。
_ADMIN_BOOTSTRAP_HASH = "26dd9313400bcf935bed17f7cb823d4be02a15774e0115dc054fc3b05bb847d4"
_ADMIN_BOOTSTRAP_SALT = "jotfgYwlBg7mYtyc"


def _ensure_admin_row(db_path: Path) -> int | None:
    """确保本地托管库里有 admin 用户行，返回其 id（幂等，不动外部实例）。"""
    conn = sqlite3.connect(str(db_path), timeout=10)
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(x_users)")]
        if not cols:
            return None
        row = conn.execute(
            "SELECT id FROM x_users WHERE role = 2 OR username = 'admin' LIMIT 1"
        ).fetchone()
        if row:
            return int(row[0])
        tmpl = {
            "username": "admin",
            "pwd_hash": _ADMIN_BOOTSTRAP_HASH,
            "pwd_ts": 0,
            "salt": _ADMIN_BOOTSTRAP_SALT,
            "password": "",
            "base_path": "/",
            "role": 2,
            "disabled": 0,
            "permission": 2147483647,
            "otp_secret": "",
            "sso_id": "",
            "authn": "[]",
            "allow_ldap": 1,
        }
        keys = [k for k in tmpl if k in cols]
        conn.execute(
            f"INSERT INTO x_users ({','.join(keys)}) VALUES ({','.join('?' for _ in keys)})",
            [tmpl[k] for k in keys],
        )
        conn.commit()
        got = conn.execute("SELECT id FROM x_users WHERE username = 'admin'").fetchone()
        return int(got[0]) if got else None
    finally:
        conn.close()


class OpenListSupervisor:
    """按需拉起并持有本地 OpenList 进程；侧车关闭时可回收自己拉起的实例。"""

    def __init__(
        self,
        bin_path: str | None = None,
        data_dir: str | Path | None = None,
        port: int | None = None,
        external_url: str | None = None,
        external_token: str | None = None,
        auto_start: bool = True,
    ):
        self.bin_path = bin_path
        self.data_dir = Path(data_dir) if data_dir else default_openlist_data_dir()
        self.preferred_port = (
            port or int(os.environ.get("GG_AGENT_OPENLIST_PORT", "0") or 0) or _DEFAULT_PORT
        )
        self.external_url = (
            external_url
            if external_url is not None
            else os.environ.get("GG_AGENT_OPENLIST_URL", "").strip()
        )
        self.external_token = (
            external_token
            if external_token is not None
            else os.environ.get("GG_AGENT_OPENLIST_TOKEN", "").strip()
        )
        self.auto_start = auto_start
        self._client: OpenListClient | None = None
        self._proc: subprocess.Popen | None = None
        self._lock = __import__("threading").Lock()

    @property
    def configured(self) -> bool:
        if self.external_url:
            return True
        return find_openlist_binary() is not None

    def client(self) -> OpenListClient:
        with self._lock:
            if self._client is not None:
                try:
                    self._client.list_storages()
                    return self._client
                except OpenListError:
                    self._client = None
            if self.external_url:
                token = self.external_token or self._read_running_token(self.external_url)
                if not token:
                    raise OpenListError(
                        501,
                        "已配置外部 OpenList 地址（GG_AGENT_OPENLIST_URL），"
                        "但未提供 GG_AGENT_OPENLIST_TOKEN",
                    )
                self._client = OpenListClient(self.external_url, token)
                self._client.list_storages()
                return self._client
            if not self.auto_start:
                raise OpenListError(
                    501, "OpenList 未配置（未设置 GG_AGENT_OPENLIST_URL 且未开启本地托管）"
                )
            self._ensure_local()
            assert self._client is not None
            return self._client

    def _read_running_token(self, base_url: str) -> str:
        # 仅在实例的数据目录恰好是本地默认目录时从库里取 token
        db = self.data_dir / "data.db"
        if not db.is_file():
            return ""
        try:
            tok = _read_db_token(db)
            c = OpenListClient(base_url, tok, timeout=5)
            c.list_storages()
            return tok
        except Exception:
            return ""

    def _write_config(self, port: int) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        cfg_path = self.data_dir / "config.json"
        cfg: dict = {}
        if cfg_path.is_file():
            try:
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            except Exception:
                cfg = {}
        cfg.setdefault("force", False)
        cfg.setdefault(
            "jwt_secret", "gg" + str(int(time.time() * 1000))[-12:] + "agentopenlistsecret"
        )
        cfg.setdefault("token_expires_in", 720)
        db_cfg = cfg.setdefault("database", {})
        db_cfg.update({"type": "sqlite3", "db_file": str(self.data_dir / "data.db")})
        scheme = cfg.setdefault("scheme", {})
        scheme.update({"address": "127.0.0.1", "http_port": int(port), "https_port": -1})
        cfg["temp_dir"] = str(self.data_dir / "temp")
        cfg["bleve_dir"] = str(self.data_dir / "bleve")
        log_cfg = cfg.setdefault("log", {})
        log_cfg.update({"enable": True, "name": str(self.data_dir / "log" / "log.log")})
        (self.data_dir / "log").mkdir(exist_ok=True)
        (self.data_dir / "temp").mkdir(exist_ok=True)
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        return cfg_path

    def _ensure_local(self) -> None:
        bin_path = self.bin_path or find_openlist_binary()
        if not bin_path:
            raise OpenListError(
                501,
                "未找到 OpenList 可执行文件（openlist.exe），"
                "请安装 OpenList 或配置 GG_AGENT_OPENLIST_BIN",
            )
        # 先看配置端口是不是我们自己的实例已经在跑（侧车重启后复用旧实例）
        cfg_path = self.data_dir / "config.json"
        ports = []
        env_p = os.environ.get("GG_AGENT_OPENLIST_PORT", "").strip()
        if env_p.isdigit():
            ports.append(int(env_p))
        if cfg_path.is_file():
            try:
                p = int(
                    json.loads(cfg_path.read_text(encoding="utf-8"))
                    .get("scheme", {})
                    .get("http_port")
                    or 0
                )
                if p:
                    ports.append(p)
            except Exception:
                pass
        ports.append(self.preferred_port)
        for port in dict.fromkeys(ports):
            tok = self._read_running_token(f"http://127.0.0.1:{port}")
            if tok:
                self._client = OpenListClient(f"http://127.0.0.1:{port}", tok)
                return

        port = _free_port(self.preferred_port)
        cfg_path = self._write_config(port)
        log_out = (self.data_dir / "server_stdout.log").open("a", encoding="utf-8")  # noqa: SIM115 - Popen owns
        kwargs: dict = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen(
            [bin_path, "server", "--data", str(self.data_dir), "--config", str(cfg_path)],
            cwd=str(self.data_dir),
            stdout=log_out,
            stderr=subprocess.STDOUT,
            **kwargs,
        )
        base = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 35
        admin_checked = False
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                raise OpenListError(502, f"OpenList 进程启动后退出（code={self._proc.returncode}）")
            try:
                with _LOCAL_OPENER.open(base + "/api/public/settings", timeout=2) as r:
                    if r.status != 200:
                        continue
            except Exception:
                time.sleep(0.4)
                continue
            if not admin_checked:
                with contextlib.suppress(Exception):
                    uid = _ensure_admin_row(self.data_dir / "data.db")
                    admin_checked = uid is not None
            token = ""
            with contextlib.suppress(Exception):
                token = _read_db_token(self.data_dir / "data.db")
            if token:
                c = OpenListClient(base, token, timeout=10)
                try:
                    c.list_storages()
                except OpenListError:
                    time.sleep(0.4)
                    continue
                # 把模板初始密码换成随机强密码（仅在本地托管实例上执行）
                with contextlib.suppress(Exception):
                    me = c._call("GET", "/api/me")
                    if isinstance(me, dict):
                        c._call(
                            "POST",
                            "/api/admin/user/update",
                            {
                                "id": me.get("id"),
                                "username": "admin",
                                "base_path": me.get("base_path") or "/",
                                "role": me.get("role") or 2,
                                "permission": 2147483647,
                                "password": secrets.token_urlsafe(24),
                            },
                        )
                self._client = c
                (self.data_dir / "bridge_port.txt").write_text(str(port), encoding="utf-8")
                return
            time.sleep(0.4)
        raise OpenListError(504, "等待 OpenList 就绪超时，请查看 OpenList 日志")

    def stop(self) -> None:
        with self._lock:
            self._client = None
            if self._proc is not None and self._proc.poll() is None:
                try:
                    self._proc.terminate()
                    self._proc.wait(timeout=5)
                except Exception:
                    with contextlib.suppress(Exception):
                        self._proc.kill()
            self._proc = None
