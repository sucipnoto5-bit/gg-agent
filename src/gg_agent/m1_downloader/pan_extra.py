"""各网盘原生分享解析、转存与扫码补充模块（纯标准库 HTTP）。

覆盖 pan-engine 驱动未覆盖但用户高频使用的网盘能力：
- 115 官方扫码登录（qrcodeapi.115.com 出码/轮询 → 换 Cookie → 交 OpenList 存储）
- UC 网盘：Cookie 校验、分享列表解析、转存到自己 UC 目录、取下载直链
  （UC 与夸克同为阿里智能云盘 API 体系）
- 阿里云盘：匿名分享 token 列表解析（无需登录即可预览文件）、官方转存 /v2/file/copy、分享下载直链
- Google Drive / Dropbox 公开分享链接直链转换
"""

from __future__ import annotations

import base64
import http.cookiejar
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

UA_WEB = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
UA_UC_PC = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/100.0.4896.160 Safari/537.36 quark-cloud-drive/2.5.56"
)


class ExtraPanError(RuntimeError):
    def __init__(self, message: str, code: str = "pan_error"):
        super().__init__(message)
        self.code = code


def _request(
    method: str,
    url: str,
    body=None,
    headers: dict | None = None,
    timeout: float = 25,
    form: bool = False,
) -> tuple[object, object]:
    hdrs = {"User-Agent": UA_WEB, "Accept": "application/json, text/plain, */*"}
    if headers:
        hdrs.update(headers)
    data = None
    if body is not None:
        if form:
            data = urllib.parse.urlencode(body).encode("utf-8")
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            ctype = resp.headers.get("Content-Type", "")
            if "image" in ctype or url.lower().endswith((".png", ".jpg", ".gif")):
                return raw, resp.headers
            text = raw.decode("utf-8", "replace")
            try:
                return json.loads(text), resp.headers
            except json.JSONDecodeError:
                return {"_raw": text}, resp.headers
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")[:300]
        raise ExtraPanError(f"HTTP {e.code}：{raw or e.reason}") from e
    except urllib.error.URLError as e:
        if isinstance(getattr(e, "reason", None), TimeoutError):
            raise ExtraPanError("网络请求超时", "timeout") from e
        raise ExtraPanError(f"网络连接失败：{e.reason}") from e
    except TimeoutError as e:
        raise ExtraPanError("网络请求超时", "timeout") from e


# ---------------------------------------------------------------------------
# 115 官方扫码登录
# ---------------------------------------------------------------------------

_115_OPENER = None
_115_TOKENS: dict[str, dict] = {}


def _115_get_raw(url: str) -> bytes:
    global _115_OPENER
    if _115_OPENER is None:
        cj = http.cookiejar.CookieJar()
        _115_OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    req = urllib.request.Request(url, headers={"User-Agent": UA_WEB})
    with _115_OPENER.open(req, timeout=25) as r:
        return r.read()


def start_115_qr() -> dict:
    try:
        d, _ = _request("GET", "https://qrcodeapi.115.com/api/1.0/web/1.0/token/")
    except ExtraPanError as e:
        raise ExtraPanError(f"115 二维码接口请求失败：{e}", "qr_failed") from e
    data = (d or {}).get("data") or {}
    uid = str(data.get("uid") or "")
    if not uid or data.get("time") is None or not data.get("sign"):
        raise ExtraPanError(f"115 二维码接口未返回完整 token：{str(d)[:120]}", "qr_failed")
    now = time.time()
    for k in [k for k, v in _115_TOKENS.items() if now - v.get("ts", 0) > 600]:
        _115_TOKENS.pop(k, None)
    _115_TOKENS[uid] = {"time": data["time"], "sign": data["sign"], "ts": now}
    try:
        png = _115_get_raw(
            f"https://qrcodeapi.115.com/api/1.0/mac/1.0/qrcode?uid={urllib.parse.quote(uid)}"
        )
    except Exception as e:
        raise ExtraPanError(f"获取 115 二维码图片失败：{e}", "qr_failed") from e
    b64 = base64.b64encode(png).decode("ascii")
    return {
        "id": uid,
        "image": f"data:image/png;base64,{b64}",
        "hint": "请用 115 手机 App 扫码确认（TV 端凭证，不挤掉你网页/App 登录）",
        "provider": "115",
    }


def poll_115_qr(qr_id: str) -> dict:
    if not qr_id or len(qr_id) > 64:
        raise ExtraPanError("无效的 115 二维码标识", "invalid_qr")
    tok = _115_TOKENS.get(qr_id)
    if not tok:
        return {"state": "expired", "message": "二维码会话已失效，请重新出码"}
    q = urllib.parse.urlencode({"uid": qr_id, "time": tok["time"], "sign": tok["sign"]})
    try:
        # 115 状态接口偶发慢响应，超时不代表过期，按 waiting 继续轮询即可
        d, _ = _request("GET", f"https://qrcodeapi.115.com/get/status/?{q}", timeout=10)
    except ExtraPanError:
        return {"state": "waiting"}
    data = (d or {}).get("data") or {}
    status = data.get("status")
    if status == 0:
        return {"state": "waiting"}
    if status == 1:
        return {"state": "scanned"}
    if status in (-1, -2):
        _115_TOKENS.pop(qr_id, None)
        return {"state": "expired"}
    if status == 2:
        _115_TOKENS.pop(qr_id, None)
        try:
            cookie_str = _exchange_115_cookie(qr_id, app="tv")
        except ExtraPanError as e:
            raise ExtraPanError(
                f"扫码已确认，但换取登录凭证失败：{e}", "login_exchange_failed"
            ) from e
        return {"state": "confirmed", "cookie": cookie_str}
    return {"state": "waiting"}


def _exchange_115_cookie(uid: str, app: str = "tv") -> str:
    try:
        d, hdrs = _request(
            "POST",
            f"https://passportapi.115.com/app/1.0/{app}/1.0/login/qrcode/",
            {"account": uid, "app": app},
            form=True,
            timeout=25,
        )
    except ExtraPanError:
        d, hdrs = {}, {}
    cookies: dict[str, str] = {}
    data = (d or {}).get("data") if isinstance(d, dict) else None
    if isinstance(data, dict) and isinstance(data.get("cookie"), dict):
        for k, v in data["cookie"].items():
            if v and isinstance(k, str) and re.fullmatch(r"[A-Za-z0-9_]+", k):
                cookies[k] = str(v)
    if "UID" not in cookies and hdrs is not None:
        get_all = getattr(hdrs, "get_all", None)
        raw_list = get_all("Set-Cookie") if callable(get_all) else []
        for item in raw_list or []:
            first = item.split(";", 1)[0].strip()
            if "=" in first:
                k, v = first.split("=", 1)
                if k in ("UID", "CID", "SEID", "KID", "USERSESSIONID", "PHPSESSID") and v:
                    cookies[k] = v
    if "UID" not in cookies:
        msg = (
            (d or {}).get("error")
            or (d or {}).get("message")
            or (d or {}).get("msg")
            or "115 未返回登录 Cookie"
        )
        raise ExtraPanError(str(msg))
    return "; ".join(f"{k}={v}" for k, v in cookies.items())


# ---------------------------------------------------------------------------
# UC 网盘（与夸克同为 clouddrive API 体系）
# ---------------------------------------------------------------------------

_UC_API = "https://drive.uc.cn/1/clouddrive"


class UCClient:
    def __init__(self, cookie: str):
        cookie = (cookie or "").strip()
        if not cookie or "=" not in cookie:
            raise ExtraPanError(
                "UC Cookie 为空或格式不正确（需形如 k1=v1; k2=v2）", "invalid_cookie"
            )
        self.cookie = cookie

    def _call(self, method: str, path: str, body=None, params: dict | None = None) -> dict:
        q = {"pr": "uc", "fr": "pc", "uc_param_str": ""}
        if params:
            q.update(params)
        url = f"{_UC_API}{path}?{urllib.parse.urlencode(q)}"
        d, _ = _request(
            method,
            url,
            body=body,
            headers={"Cookie": self.cookie, "User-Agent": UA_UC_PC},
            timeout=30,
        )
        if not isinstance(d, dict):
            raise ExtraPanError("UC 返回了非 JSON 响应")
        code = d.get("code", 0)
        if code in (31001, 31002, 31003, 401) or d.get("status") == 401:
            raise ExtraPanError("UC 登录态已失效，请重新粘贴最新 Cookie 登录", "login_expired")
        if code != 0 and d.get("status") not in (None, 200) and "data" not in d:
            raise ExtraPanError(
                f"UC 接口返回错误：{d.get('message') or d.get('msg') or code}（code={code}）"
            )
        if code != 0:
            raise ExtraPanError(
                f"UC 接口返回错误：{d.get('message') or d.get('msg') or '未知原因'}（code={code}）"
            )
        return d.get("data") or {}

    def list_own(self, pdir_fid: str = "0") -> list[dict]:
        out: list[dict] = []
        page = 1
        while page <= 20:
            data = self._call(
                "GET",
                "/file/sort",
                params={
                    "pdir_fid": pdir_fid,
                    "_page": page,
                    "_size": 100,
                    "_fetch_total": 1,
                    "_fetch_sub_dirs": 0,
                    "_sort": "file_type:asc,updated_at:desc",
                },
            )
            items = data.get("list") or []
            out.extend(items)
            total = data.get("total") or 0
            if not items or len(out) >= int(total or 0):
                break
            page += 1
        return out

    def verify(self) -> dict:
        items = self.list_own("0")
        return {"count": len(items), "total": len(items)}

    def open_share(self, share_id: str, pwd: str = "") -> dict:
        tok = self._call(
            "POST", "/share/sharepage/token", body={"pwd_id": share_id, "passcode": pwd}
        )
        stoken = tok.get("stoken") or ""
        if not stoken:
            raise ExtraPanError("UC 分享令牌获取失败（提取码可能不正确）", "bad_password")
        data = self._list_page(share_id, stoken, "0", 1)
        entries = []
        items_map = {}
        for it in data.get("list") or []:
            e = {
                "id": str(it.get("fid") or ""),
                "name": str(it.get("file_name") or ""),
                "isDir": bool(it.get("dir")),
                "size": int(it.get("size") or 0),
                "path": str(it.get("file_name") or ""),
                "pdirFid": "0",
            }
            entries.append(e)
            items_map[e["id"]] = {**e, "token": it.get("share_fid_token") or ""}
        title = str(
            ((data.get("metadata") or {}).get("share_title")) or (data.get("title") or "UC分享")
        )
        return {"title": title, "stoken": stoken, "entries": entries, "items": items_map}

    def list_share_dir(
        self, share_id: str, stoken: str, dir_id: str, page: int = 1
    ) -> tuple[list[dict], dict]:
        data = self._list_page(share_id, stoken, dir_id or "0", page)
        entries = []
        items_map = {}
        for it in data.get("list") or []:
            e = {
                "id": str(it.get("fid") or ""),
                "name": str(it.get("file_name") or ""),
                "isDir": bool(it.get("dir")),
                "size": int(it.get("size") or 0),
                "path": str(it.get("file_name") or ""),
                "pdirFid": dir_id or "0",
            }
            entries.append(e)
            items_map[e["id"]] = {**e, "token": it.get("share_fid_token") or ""}
        return entries, items_map

    def _list_page(self, share_id: str, stoken: str, pdir: str, page: int) -> dict:
        return self._call(
            "GET",
            "/share/sharepage/detail",
            params={
                "pwd_id": share_id,
                "stoken": stoken,
                "pdir_fid": pdir or "0",
                "_page": page,
                "_size": 50,
                "_fetch_total": 1,
                "_fetch_sub_dirs": 0,
                "_sort": "file_type:asc,updated_at:desc",
            },
        )

    def ensure_dir(self, dir_path: str) -> str:
        cur = "0"
        for seg in [s for s in dir_path.replace("\\", "/").split("/") if s]:
            items = (
                self._call(
                    "GET",
                    "/file/sort",
                    params={"pdir_fid": cur, "_page": 1, "_size": 200, "_fetch_total": 1},
                ).get("list")
                or []
            )
            found = ""
            for it in items:
                if it.get("dir") and it.get("file_name") == seg:
                    found = str(it.get("fid"))
                    break
            if not found:
                d = self._call(
                    "POST",
                    "/file",
                    body={
                        "pdir_fid": cur,
                        "file_name": seg,
                        "dir_path": "",
                        "dir_init_lock": False,
                    },
                )
                found = str(d.get("fid") or "")
            if not found:
                raise ExtraPanError(f"在 UC 网盘创建目录「{seg}」失败")
            cur = found
        return cur

    def save_items(
        self, share_id: str, stoken: str, items: list[dict], target_dir: str = "/GG-Agent转存"
    ) -> dict:
        """把分享条目（files 需带 token 和 pdirFid）转存到指定 UC 目录，返回真实转存结果。"""
        if not items:
            raise ExtraPanError("没有可转存的文件", "empty_selection")
        # 按 pdirFid 分组转存（夸克/UC 转存接口要求 pdir_fid 与文件所在分享目录一致）
        groups: dict[tuple[str, str], list[dict]] = {}
        for it in items:
            sub_dir = target_dir
            rel_parent = str(it.get("relParent") or "")
            if rel_parent:
                sub_dir = target_dir.rstrip("/") + "/" + rel_parent
            groups.setdefault((str(it.get("pdirFid") or "0"), sub_dir), []).append(it)
        total_saved = 0
        errs: list[str] = []
        for (pdir_fid, sub_dir), group in groups.items():
            did = self.ensure_dir(sub_dir)
            for i in range(0, len(group), 30):
                batch = group[i : i + 30]
                body = {
                    "fid_list": [x["id"] for x in batch],
                    "fid_token_list": [x.get("token") or "" for x in batch],
                    "to_pdir_fid": did,
                    "pwd_id": share_id,
                    "stoken": stoken,
                    "pdir_fid": pdir_fid,
                    "scene": "link",
                }
                try:
                    sr = self._call("POST", "/share/sharepage/save", body=body)
                    task_id = str(sr.get("task_id") or "")
                    if task_id:
                        self._wait_task(task_id)
                    total_saved += len(batch)
                except ExtraPanError as e:
                    for x in batch:
                        errs.append(f"{x.get('name')}: {e}")
        return {
            "dir": target_dir,
            "count": total_saved,
            "saved": [{"name": x["name"]} for x in items[:total_saved]] if total_saved else [],
            "errors": errs,
        }

    def _wait_task(self, task_id: str, timeout: float = 120) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            d = self._call(
                "GET", "/task", params={"task_id": task_id, "retry_index": 0, "fetch_sub_task": 0}
            )
            status = d.get("status")
            if status == 2:
                return d
            if status in (3, 4):
                raise ExtraPanError(
                    f"UC 转存任务失败：{d.get('message') or d.get('err_msg') or status}"
                )
            time.sleep(1.2)
        raise ExtraPanError("UC 转存等待超时（120s），请稍后在网盘目录确认")

    def download_url(self, fid: str) -> str:
        d = self._call("POST", "/file/download", body={"fids": [fid]})
        lst = d.get("list") or ([d] if d.get("download_url") else [])
        if not lst or not lst[0].get("download_url"):
            raise ExtraPanError("UC 未返回下载地址（可能需 VIP 或文件被限制）")
        return str(lst[0]["download_url"])


# ---------------------------------------------------------------------------
# 阿里云盘（官方分享令牌 + 官方文件复制/下载接口）
# ---------------------------------------------------------------------------

_ALI_API = "https://api.alipan.com"


class AliyunClient:
    def __init__(self, access_token: str = ""):
        self.access_token = access_token

    def open_share(self, share_id: str, pwd: str = "", parent_file_id: str = "root") -> dict:
        try:
            tok, _ = _request(
                "POST",
                f"{_ALI_API}/v2/share_link/get_share_token",
                {"share_id": share_id, "share_pwd": pwd or ""},
                timeout=25,
            )
        except ExtraPanError as e:
            msg = str(e)
            if "SharePassword" in msg or "share_pwd" in msg.lower():
                raise ExtraPanError(
                    "阿里云盘分享提取码错误或缺失，请填写提取码后重试", "bad_password"
                ) from e
            raise ExtraPanError(f"阿里云盘分享验证失败（链接可能已失效）：{msg}") from e
        share_token = str((tok or {}).get("share_token") or "")
        if not share_token:
            raise ExtraPanError("阿里云盘未返回分享令牌，分享可能已失效")

        hdrs = {"x-share-token": share_token}
        if self.access_token:
            hdrs["Authorization"] = f"Bearer {self.access_token}"
        items: list = []
        marker = ""
        for _ in range(20):
            d, _ = _request(
                "POST",
                f"{_ALI_API}/adrive/v3/file/list",
                {
                    "share_id": share_id,
                    "parent_file_id": parent_file_id,
                    "limit": 100,
                    "marker": marker,
                    "order_by": "name",
                    "order_direction": "ASC",
                },
                headers=hdrs,
                timeout=25,
            )
            items.extend(d.get("items") or [])
            marker = str(d.get("next_marker") or "")
            if not marker:
                break
        entries = []
        for it in items:
            is_dir = it.get("type") == "folder"
            entries.append(
                {
                    "id": str(it.get("file_id") or ""),
                    "name": str(it.get("name") or ""),
                    "isDir": is_dir,
                    "size": int(it.get("size") or 0) if not is_dir else -1,
                    "path": str(it.get("name") or ""),
                    "driveId": str(it.get("drive_id") or ""),
                }
            )
        return {"shareToken": share_token, "entries": entries}

    def _auth_headers(self, share_token: str = "") -> dict:
        if not self.access_token:
            raise ExtraPanError(
                "该操作需要已登录阿里云盘账号（请先登录阿里云盘获取 refresh_token）",
                "login_required",
            )
        h = {"Authorization": f"Bearer {self.access_token}"}
        if share_token:
            h["x-share-token"] = share_token
        return h

    def drive_id(self) -> str:
        d, _ = _request(
            "POST",
            f"{_ALI_API}/adrive/v1.0/user/getDriveInfo",
            {},
            headers=self._auth_headers(),
            timeout=20,
        )
        did = str(d.get("default_drive_id") or d.get("resource_drive_id") or "")
        if not did:
            d2, _ = _request(
                "POST",
                f"{_ALI_API}/v2/drive/list",
                {"limit": 10},
                headers=self._auth_headers(),
                timeout=20,
            )
            for item in d2.get("items") or []:
                did = str(item.get("drive_id") or "")
                if did:
                    break
        if not did:
            raise ExtraPanError("未能获取阿里云盘 drive_id")
        return did

    def ensure_folder(self, drive_id: str, parent_id: str, name: str) -> str:
        # 先查目标目录下是否已有同名文件夹
        marker = ""
        for _ in range(10):
            d, _ = _request(
                "POST",
                f"{_ALI_API}/adrive/v3/file/list",
                {"drive_id": drive_id, "parent_file_id": parent_id, "limit": 100, "marker": marker},
                headers=self._auth_headers(),
                timeout=20,
            )
            for it in d.get("items") or []:
                if it.get("type") == "folder" and it.get("name") == name:
                    return str(it.get("file_id"))
            marker = str(d.get("next_marker") or "")
            if not marker:
                break
        cr, _ = _request(
            "POST",
            f"{_ALI_API}/v2/file/create",
            {
                "drive_id": drive_id,
                "parent_file_id": parent_id,
                "name": name,
                "type": "folder",
                "check_name_mode": "auto_rename",
            },
            headers=self._auth_headers(),
            timeout=20,
        )
        fid = str(cr.get("file_id") or "")
        if not fid:
            raise ExtraPanError(f"创建阿里云盘目录「{name}」失败")
        return fid

    def ensure_dir_path(self, dir_path: str) -> tuple[str, str]:
        did = self.drive_id()
        cur = "root"
        for seg in [s for s in (dir_path or "").replace("\\", "/").split("/") if s]:
            cur = self.ensure_folder(did, cur, seg)
        return did, cur

    def copy_share_file(
        self, share_id: str, share_token: str, file_id: str, to_drive_id: str, to_parent_id: str
    ) -> dict:
        d, _ = _request(
            "POST",
            f"{_ALI_API}/v2/file/copy",
            {
                "share_id": share_id,
                "file_id": file_id,
                "to_drive_id": to_drive_id,
                "to_parent_file_id": to_parent_id,
            },
            headers=self._auth_headers(share_token),
            timeout=30,
        )
        return d

    def share_download_url(self, share_id: str, share_token: str, file_id: str) -> str:
        d, _ = _request(
            "POST",
            f"{_ALI_API}/v2/file/get_share_link_download_url",
            {"share_id": share_id, "file_id": file_id, "expire_sec": 600},
            headers=self._auth_headers(share_token),
            timeout=20,
        )
        url = str(d.get("download_url") or "")
        if not url:
            raise ExtraPanError("阿里云盘未返回下载地址")
        return url


# ---------------------------------------------------------------------------
# Google Drive / Dropbox 公开分享直链
# ---------------------------------------------------------------------------

_RE_GDRIVE_FILE = re.compile(
    r"drive\.google\.com/(?:file/d/|open\?id=|uc\?id=)([a-zA-Z0-9_-]{10,})"
)
_RE_DROPBOX = re.compile(r"https?://(?:www\.)?dropbox\.com/s(?:cl)?/[^\s\"'<>]+")


def public_direct_urls(text: str) -> list[str]:
    """把 GDrive 文件分享与 Dropbox 分享链接转成可直下的 HTTP 地址（公开分享免登）。"""
    out: list[str] = []
    m = _RE_GDRIVE_FILE.search(text)
    if m:
        out.append(
            f"https://drive.usercontent.google.com/download?id={m.group(1)}&export=download&confirm=t"
        )
    for u in _RE_DROPBOX.findall(text):
        u = u.split("#", 1)[0]
        parsed = urllib.parse.urlparse(u)
        q = urllib.parse.parse_qs(parsed.query)
        q.pop("dl", None)
        q["dl"] = ["1"]
        clean = urllib.parse.urlunparse(
            (
                "https",
                "dl.dropboxusercontent.com",
                parsed.path,
                "",
                urllib.parse.urlencode(q, doseq=True),
                "",
            )
        )
        out.append(clean)
    return out


def parse_115_share_url(text: str) -> tuple[str, str] | None:
    m = re.search(
        r"(?:115\.com|anxia\.com)/s/([a-zA-Z0-9]+)(?:\?[^\s]*?password=([a-zA-Z0-9]+)|\s*(?:提取码|密码)[:：\s]*([a-zA-Z0-9]{4}))?",
        text,
    )
    if not m:
        return None
    pwd = m.group(2) or m.group(3) or ""
    return m.group(1), pwd


def parse_aliyun_share_id(text: str) -> str:
    m = re.search(r"(?:alipan\.com|aliyundrive\.com)/s/([a-zA-Z0-9]+)", text)
    return m.group(1) if m else ""


def parse_uc_share_id(text: str) -> str:
    m = re.search(r"(?:drive\.uc\.cn|pan\.uc\.cn)/s/([a-zA-Z0-9]+)", text)
    return m.group(1) if m else ""
