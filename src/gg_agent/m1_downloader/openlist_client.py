"""OpenList 渠道适配层。

形态说明：OpenList 是独立的网盘聚合/中转服务（81 个存储驱动，含迅雷/UC/115/
飞猫等），用户自装并登录自己的网盘账号——凭证只在 OpenList 内部，GG-Agent
凭 token 经 HTTP 枚举与下载（AGPL 边界：独立进程，不链接其代码，见 ADR-0003
与 docs/channel-roadmap.md）。

配置（侧车环境变量）：
- GG_AGENT_OPENLIST_URL：如 http://127.0.0.1:5244
- GG_AGENT_OPENLIST_TOKEN：OpenList 的 admin token（openlist admin token）

与 share-link 渠道的差异：OpenList 是"挂载存储"模型——用户已在 OpenList 里
挂载好自己的网盘，GG-Agent 只做枚举与下载，不存在分享链接解析。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

from gg_agent.m1_downloader.fallback import direct_download
from gg_agent.m2_extractor.winpaths import plan_names


def _safe_dest_name(name: str) -> str:
    """网盘给的文件名不可信：只留最后一段，再映射成 Windows 能落的名。

    ``../escape.bin``、``C:\\evil.exe``、``CON.txt`` 这类名字绝不能原样拼路径——
    downloads 区是四区安全边界，文件名穿越就是越界写。
    """
    base = str(name).replace(chr(92), '/').rstrip('/').split('/')[-1].strip()
    if base in ('', '.', '..'):
        base = 'download.bin'
    return plan_names([base]).mapping[base]


class OpenListError(RuntimeError):
    """OpenList API 错误（如实透传渠道侧信息，不吞不瞒）。"""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def login(base_url: str, username: str, password: str) -> str:
    """密码换 JWT token（也可直接用 admin token，openlist admin token 命令可查）。"""
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/api/auth/login",
        data=json.dumps({"username": username, "password": password}).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.load(r)
    except urllib.error.HTTPError as e:
        raise OpenListError(e.code, f"OpenList 登录失败: HTTP {e.code}") from e
    if d.get("code") != 200:
        raise OpenListError(d.get("code", 500), d.get("message", "登录失败"))
    return d["data"]["token"]


class OpenListClient:
    """OpenList HTTP API 客户端（只依赖 token，凭证留在 OpenList 内部）。"""

    name = "openlist"

    def __init__(self, base_url: str, token: str):
        self.base_url = base_url.rstrip("/")
        self.token = token

    def _headers(self) -> dict:
        return {"Authorization": self.token, "Content-Type": "application/json"}

    def _call(self, method: str, api_path: str, body: dict | None = None) -> dict:
        data = json.dumps(body or {}).encode() if method == "POST" else None
        req = urllib.request.Request(
            f"{self.base_url}{api_path}", data=data, headers=self._headers(), method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                d = json.load(r)
        except urllib.error.HTTPError as e:
            raise OpenListError(e.code, f"OpenList {api_path}: HTTP {e.code}") from e
        if d.get("code") != 200:
            raise OpenListError(d.get("code", 500), d.get("message", "未知错误"))
        return d.get("data") or {}

    def list(self, path: str = "/") -> list[dict]:
        """枚举目录。返回条目列表（name/is_dir/size）。"""
        data = self._call("POST", "/api/fs/list", {"path": path})
        return data.get("content") or []

    def get(self, path: str) -> dict:
        """单文件信息（name/size/raw_url 等）。"""
        return self._call("POST", "/api/fs/get", {"path": path})

    def raw_url(self, path: str) -> str:
        """取文件的签名下载地址（OpenList /p/ 代理路径）。"""
        info = self.get(path)
        raw = info.get("raw_url") or ""
        if not raw:
            raise OpenListError(500, f"{path} 没有可用的下载地址")
        return raw

    def download(self, src_path: str, dest_dir: str | Path, on_progress=None) -> Path:
        """把 OpenList 里的文件下载到 dest_dir（复用直链续传/进度/SHA256）。"""
        info = self.get(src_path)
        name = info.get("name") or Path(src_path).name
        raw_url = info.get("raw_url") or ""
        if not raw_url:
            raise OpenListError(500, f"{src_path} 没有可用的下载地址")
        dest_dir = Path(dest_dir).resolve()
        dest = (dest_dir / _safe_dest_name(name)).resolve()
        if dest.parent != dest_dir:  # 净化后的兜底门，理论上到不了这
            raise OpenListError(500, f'文件名净化后仍越出下载区：{name!r}')
        return direct_download(raw_url, dest, on_progress=on_progress)
