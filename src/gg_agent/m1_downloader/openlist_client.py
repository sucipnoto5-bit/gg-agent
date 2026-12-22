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
    base = str(name).replace(chr(92), "/").rstrip("/").split("/")[-1].strip()
    if base in ("", ".", ".."):
        base = "download.bin"
    return plan_names([base]).mapping[base]


# 上游失效形态（布奇博士 2026-12-21 联网核验 OpenList 官方 FAQ/驱动文档/
# issue 后归纳）：这些错误长得像「网络异常」，但用户能做的事完全不同——
# 重新登录、等限流、换驱动、去 OpenList 里重登网盘。分类后 GUI 才能给对提示，
# 而不是统一报一句看不懂的英文。
_ERROR_KINDS: list[tuple[str, tuple[str, ...], str]] = [
    (
        "login_locked",
        ("too many unsuccessful sign-in",),
        "OpenList 登录已被锁定（连续输错密码），重启 OpenList 后再试",
    ),
    (
        "auth_expired",
        ("token is expired", "token is invalidated", "invalid token"),
        "OpenList 登录已过期（默认 48 小时），请重新登录或刷新 token",
    ),
    (
        "rate_limited",
        ("too many requests",),
        "OpenList/网盘限流中（请求太密），稍等一会儿再试，别连点刷新",
    ),
    (
        "drive_invalid",
        ("forbiddendrivenotvalid", "not valid driver"),
        "OpenList 里的这个存储驱动已失效/被上游废弃，去 OpenList 里换新驱动重新挂载",
    ),
    (
        "credential_expired",
        ("securitytokenexpired", "invalidaccesskeyid"),
        "网盘临时凭证已过期，去 OpenList 里重新登录该网盘账号后再试",
    ),
    (
        # 松果 2026-12-21 对表实证：部分驱动改排序报 query fail [61008]。
        # 这是驱动不支持该排序，不是网络异常——降级不排序即可，别重试轰炸。
        "sort_unsupported",
        ("[61008]", "query fail 61008"),
        "该网盘驱动不支持当前排序方式，已按默认顺序显示（不是网络故障）",
    ),
]


def classify_error(code: int, message: str) -> tuple[str, str]:
    """把上游 (code, message) 分成 (kind, 给用户看的中文提示)。

    认不出的如实归 unknown、提示为空——不猜、不把真错误包装成假结论。
    """
    text = (message or "").lower()
    if code == 61008:  # 业务码直接给 61008 时同 sort_unsupported
        return "sort_unsupported", "该网盘驱动不支持当前排序方式，已按默认顺序显示（不是网络故障）"
    for kind, needles, hint in _ERROR_KINDS:
        if any(n in text for n in needles):
            return kind, hint
    if code == 401:
        return "auth_expired", "OpenList 登录已过期或 token 无效，请重新登录"
    if code == 429:
        return "rate_limited", "OpenList/网盘限流中（请求太密），稍等一会儿再试"
    if code == 403:
        # 松果 2026-12-21 对表指出：403 是最混杂的状态码（驱动废弃/
        # 临时凭证过期/权限不足都是 403），无文案时子串分不出来。
        # 不猜具体哪一种，如实给 ambiguous 桶 + 能执行的下一步，
        # 别让用户只看到一句泛化英文。
        return (
            "forbidden_ambiguous",
            "OpenList 返回 403 但没给原因：可能是该存储驱动已失效、"
            "网盘临时凭证过期或权限不足，去 OpenList 里重新登录该网盘账号后再试",
        )
    return "unknown", ""


class OpenListError(RuntimeError):
    """OpenList API 错误（如实透传渠道侧信息，不吞不瞒）。

    kind 是给 GUI 分流提示用的分类（见 classify_error），message 保留
    上游原文并在认得出时附中文提示。
    """

    def __init__(self, code: int, message: str):
        self.kind, hint = classify_error(code, message)
        super().__init__(f"{message}（{hint}）" if hint else message)
        self.code = code


def _http_error(e: urllib.error.HTTPError, what: str) -> OpenListError:
    """HTTP 层错误也尽量读出上游 JSON message，别只剩一个状态码。"""
    message = ""
    try:
        d = json.loads(e.read().decode("utf-8", "replace"))
        message = str(d.get("message") or "")
    except Exception:
        message = ""
    return OpenListError(e.code, message or f"{what}: HTTP {e.code}")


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
        raise _http_error(e, "OpenList 登录失败") from e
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
            raise _http_error(e, f"OpenList {api_path}") from e
        if d.get("code") != 200:
            raise OpenListError(d.get("code", 500), d.get("message", "未知错误"))
        return d.get("data") or {}

    def list(self, path: str = "/", refresh: bool = False) -> list[dict]:
        """枚举目录。返回条目列表（name/is_dir/size）。

        上游 fs/list 是分页接口（page/per_page/refresh，响应带 total）。
        以前只传 path、不看 total：大目录若上游默认分页，会静默少条目。
        现在显式分页拉全：以 total 为准（驱动可能把 per_page 截小，
        短页不等于最后一页）；total 缺失时以短页/空页收尾。
        refresh=True 时让上游绕过缓存重新枚举（只在第一页传，避免每页刷）。
        """
        per_page = 1000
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
            if page > 1000:  # 上游不认分页时防死循环，如实报错不静默截断
                raise OpenListError(500, f"{path} 目录分页异常：超过 1000 页仍未拉全")
        return entries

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

    def download(
        self, src_path: str, dest_dir: str | Path, on_progress=None, should_cancel=None
    ) -> Path:
        """把 OpenList 里的文件下载到 dest_dir（复用直链续传/进度/SHA256）。

        should_cancel 透传 direct_download 逐块查（issue #57），取消保留
        .part；JobCancelled 不走下面 401/403 换链重试，直接冒泡。
        """
        info = self.get(src_path)
        name = info.get("name") or Path(src_path).name
        raw_url = info.get("raw_url") or ""
        if not raw_url:
            raise OpenListError(500, f"{src_path} 没有可用的下载地址")
        dest_dir = Path(dest_dir).resolve()
        dest = (dest_dir / _safe_dest_name(name)).resolve()
        if dest.parent != dest_dir:  # 净化后的兜底门，理论上到不了这
            raise OpenListError(500, f"文件名净化后仍越出下载区：{name!r}")
        # raw_url 是带临时签名的直链，长任务/排队后可能已过期（上游实测
        # SecurityTokenExpired，刷新后又可能转 InvalidAccessKeyId——松果
        # 2026-12-21 对表差异 2）。401/403 时重新 fs/get 拿新直链重试，
        # .part 续传在 direct_download 里，已下部分不丢。累计最多重取
        # 3 次且每次直链必须换新：还失败就是凭证真失效，如实抛给用户，
        # 不无限循环轰炸上游。
        url = raw_url
        for attempt in range(4):
            try:
                # 只在给了 should_cancel 时传：测试里 stub 的 direct_download
                # 只有旧签名，无取消需求的调用方不该被新参数绊倒
                extra = {"should_cancel": should_cancel} if should_cancel is not None else {}
                return direct_download(url, dest, on_progress=on_progress, **extra)
            except urllib.error.HTTPError as e:
                if e.code not in (401, 403) or attempt == 3:
                    raise
                fresh = self.raw_url(src_path)
                if fresh == url:
                    raise
                url = fresh
