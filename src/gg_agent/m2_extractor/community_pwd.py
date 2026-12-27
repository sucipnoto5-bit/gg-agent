"""社区密码库客户端：查、传、回报。

服务端是一个匿名的小服务（services/pwd-library），存的是「压缩包指纹哈希
→ 密码」。这里的边界写死四条：

1. 默认不联网。端点没配（环境变量 GG_AGENT_PWD_LIBRARY_URL，或
   assets/pwd_dict/community.json）就什么都不发；配置了也要界面这边把
   「社区密码库」打开（解压请求带 pwd_library=true）才会用。密码找不到
   时才查，解压成功了才传——失败的尝试一个字节都不出网。
2. 只发三样：指纹哈希、密码、条目号。不发文件名、路径、游戏名。指纹
   哈希是 sha256(整个文件的 MD5)：服务端既拿不到原始 MD5（查不了公开的
   MD5 库），也只能按前 4 位分桶——它只知道调用方在找 65536 个桶里的
   哪一个，不知道具体是哪个文件。
3. 服务端回的密码是不可信输入：形状、长度、控制字符都验，而且只是
   「候选」——能不能用由调用方拿真包验证（红线不变：错的密码开不了包）。
4. 密码值不进日志、不进异常消息（红线7）。异常只带 HTTP 状态和错误码。
"""

from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from gg_agent import __version__
from gg_agent.m2_extractor.passwords import (
    default_builtin_path,
    endpoint_url_ok,
    md5_fingerprint,
    safe_opener,
    valid_candidate,
)

COMMUNITY_ENV = "GG_AGENT_PWD_LIBRARY_URL"
TIMEOUT_SECONDS = 8.0
MAX_RESPONSE_BYTES = 256 * 1024
MAX_CANDIDATES = 6
HASH_LEN = 64
PREFIX_LEN = 4
CONFIG_MAX_BYTES = 64 * 1024
# 每个请求自报家门：应用名、版本、仓库地址。Cloudflare 的边缘默认拦 Python 标准库
# 那个默认 UA（403，错误码 1010），不带这一行请求根本到不了服务端。
USER_AGENT = f"gg-agent/{__version__} (+https://github.com/sucipnoto5-bit/gg-agent)"


class CommunityError(RuntimeError):
    """社区密码库没应答或拒绝了。message 只有状态/错误码，不含请求内容。"""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


@dataclass(frozen=True)
class CommunityEntry:
    """社区库里的一条候选。repr 不带密码值：进了日志也不能漏（红线7）。"""

    id: int
    password: str

    def __repr__(self) -> str:  # 红线7
        return f"CommunityEntry(id={self.id!r})"


@dataclass(frozen=True)
class UploadResult:
    entry_id: int
    duplicate: bool


def _read_config(path: Path) -> str:
    """community.json 形如 {"endpoint": "https://…"}。不存在、太大、坏了都当没配。"""
    try:
        if not path.exists() or path.stat().st_size > CONFIG_MAX_BYTES:
            return ""
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    endpoint = data.get("endpoint")
    if not isinstance(endpoint, str) or len(endpoint) > 512:
        return ""
    return endpoint.strip()


def community_endpoint() -> tuple[str, str]:
    """社区密码库端点。回 (端点, 来源)；没配或配得不合法回 ("", "none")。

    来源是 env / config 之一，给界面看「指向哪里」。合法性沿用共享库那道
    URL 门：https，或本机 http（自建/测试）；公网 http、内网字面 IP、带
    账号密码的一律不当配置。
    """
    url = os.environ.get(COMMUNITY_ENV, "").strip()
    source = "env"
    if not url:
        url = _read_config(default_builtin_path().parent / "community.json")
        source = "config"
    url = url.rstrip("/")
    if not url or len(url) > 512 or not endpoint_url_ok(f"{url}/v1/info"):
        return "", "none"
    return url, source


def community_hash(md5_hex: str) -> str:
    """服务端的键：文件 MD5（十六进制串）再过一遍 SHA-256。

    不直接发 MD5：公开的 MD5 库查得到「这是哪个文件」，发哈希的话服务端
    自己得先把文件算一遍才能建对照表。
    """
    return hashlib.sha256(md5_hex.encode("ascii")).hexdigest()


def archive_hash(path: str | Path) -> str:
    """算一个压缩包的社区库键。整个文件读一遍，大包要几秒，调用方自己缓存。"""
    return community_hash(md5_fingerprint(path))


def _request(url: str, body: dict | None) -> tuple[int, bytes]:
    """发一个请求，回 (状态码, 响应体前 256KB)。网络层的异常统一成 CommunityError。"""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    req.add_header("User-Agent", USER_AGENT)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with safe_opener().open(req, timeout=TIMEOUT_SECONDS) as resp:
            return resp.status, resp.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as e:
        # 4xx/5xx 有状态码就够诊断；响应体可能回显请求内容，不读
        e.close()
        return e.code, b""
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise CommunityError(type(e).__name__) from None


def _json(raw: bytes) -> object:
    if len(raw) > MAX_RESPONSE_BYTES:
        raise CommunityError("response_too_large")
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise CommunityError("bad_response") from None


def lookup(md5_hex: str, endpoint: str) -> list[CommunityEntry]:
    """查这个包在社区库里的候选密码，按服务端给的顺序（验证多的在前）。

    只发哈希前 4 位，拿回整个桶，再在本地按完整哈希筛。查不到、超时、
    服务端抽风都抛 CommunityError——调用方当成「这一级没有」。
    """
    h = community_hash(md5_hex)
    status, raw = _request(f"{endpoint}/v1/lookup/{h[:PREFIX_LEN]}", None)
    if status != 200:
        raise CommunityError(f"http_{status}")
    data = _json(raw)
    rows = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise CommunityError("bad_response")
    out: list[CommunityEntry] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        entry_id, row_h, pw = row.get("id"), row.get("h"), row.get("pw")
        if not isinstance(entry_id, int) or entry_id <= 0 or row_h != h:
            continue
        if not isinstance(pw, str) or not valid_candidate(pw) or len(pw) > 256:
            continue
        out.append(CommunityEntry(entry_id, pw))
        if len(out) >= MAX_CANDIDATES:
            break
    return out


def upload(md5_hex: str, password: str, endpoint: str) -> UploadResult:
    """上传「这个包的密码」。调用方保证这个密码刚刚真的解开了这个包。

    同一条已经有人传过时服务端回 200（算作一次旁证），新条目回 201。
    被限速（429）、格式不对（400）、服务端没配好（503）都抛 CommunityError。
    """
    body = {"h": community_hash(md5_hex), "pw": password}
    status, raw = _request(f"{endpoint}/v1/entries", body)
    if status not in (200, 201):
        raise CommunityError(f"http_{status}")
    data = _json(raw)
    entry_id = data.get("id") if isinstance(data, dict) else None
    if not isinstance(entry_id, int) or entry_id <= 0:
        raise CommunityError("bad_response")
    return UploadResult(
        entry_id=entry_id, duplicate=bool(isinstance(data, dict) and data.get("dup"))
    )


def report(entry_id: int, ok: bool, endpoint: str) -> bool:
    """回报某条密码能不能用。尽力而为：没应答就当没报成，回 False。"""
    try:
        status, _raw = _request(f"{endpoint}/v1/report", {"id": entry_id, "ok": bool(ok)})
        return status == 200
    except CommunityError:
        return False
