"""VNDB Kana API 客户端 + release 发行版匹配（issue #38 第 2 项）。

Kana API 口径（2026-12-22 巡检核实）：POST https://api.vndb.org/kana/vn|release，
JSON 查询 filters/fields/results；限流 200 请求/5 分钟，超限 429。
仓库此前只有 agent.tools 里一个无缓存无自律的薄客户端，这里补齐：

- 限流自律：滑动窗口（默认 180/300s，留余量）本地先拦，超限不发请求、
  直接报 retry_after；服务端 429 进冷却期，冷却内只走缓存。
- 缓存：内存 + 可选磁盘 JSON 缓存（TTL 默认 7 天），命中不占限流额度；
  过期缓存留作降级兜底（stale），不删。
- 失败降级：网络/5xx/坏 JSON 重试一次后抛 VndbUnavailable；
  有过期缓存时回 stale 并明说来源。``find_game`` 把失败收成
  status=degraded/rate_limited，不抛、不阻塞入库。
- 标题匹配：归一化 + 置信度，top2 太接近标 ambiguous 不自动绑定，
  避免错绑发行版导致补丁打错版本（需人工纠正入口）。

字段形态 2026-12-23 实证（布奇博士文档核验 + 小助联网真实查询）：
patch/official 为 Boolean，languages 为 [{lang,mtl}]，vns 为
[{id,rtype}]（trial/partial/complete），extlinks 为 [{name,id,label,url}]。
注意 languages/producers 裸请求在真实 Kana 上是 400，必须带子字段；
旧 RELEASE_FIELDS 因此对真实 API 从未成功返回过 release 列表。
mtl=true 是「该语言机翻」的结构化证据；mtl=false 不证明人工翻译。
patch=true 指「这条 release 本身是补丁发行」（如汉化补丁/18+ 补丁），
不是「本体有补丁」；前端展示口径与此一致，别写成有/无补丁。
发行版推断优先用 extlinks 的结构化证据（steam/dlsite/dmm 等 name，
2026-12-24 真实查询复核：steam/steamdb/itch 等 name 形态如实），
标题关键词兜底；extlinks 互相冲突时不硬选，回退标题并记录证据。
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from gg_agent.m3_translator.patch_types import EditionKind

DEFAULT_BASE_URL = "https://api.vndb.org/kana"
VN_FIELDS = "id,title,alttitle,rating,released"
RELEASE_FIELDS = (
    "id,title,alttitle,released,platforms,languages{lang,mtl},"
    "producers{id,name},minage,patch,official,vns{id,rtype},"
    "extlinks{name,id,label,url}"
)
DEFAULT_RATE_LIMIT = 180
DEFAULT_RATE_WINDOW = 300.0
DEFAULT_CACHE_TTL = 7 * 24 * 3600.0
MATCH_THRESHOLD = 0.6
AUTO_CONFIDENCE_CAP = 0.8
AMBIGUITY_GAP = 0.05


class VndbError(RuntimeError):
    """VNDB 查询失败基类。kind 供 GUI 分流，retry_after 供降级提示。"""

    kind = "vndb_error"

    def __init__(self, message: str, *, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class VndbRateLimited(VndbError):
    kind = "rate_limited"


class VndbUnavailable(VndbError):
    kind = "unavailable"


@dataclass
class VndbResponse:
    results: list[dict]
    more: bool = False
    source: str = "live"  # live / cache / stale（过期缓存降级）
    fetched_at: float = 0.0


@dataclass
class VnCandidate:
    id: str
    title: str
    alttitle: str = ""
    rating: float | None = None
    released: str = ""
    confidence: float = 0.0

    @property
    def vndb_url(self) -> str:
        return f"https://vndb.org/{self.id}"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "alttitle": self.alttitle,
            "rating": self.rating,
            "released": self.released,
            "confidence": round(self.confidence, 3),
            "vndb_url": self.vndb_url,
        }


# 发行版形态推断：标题关键词。推断结果标 inferred，置信度 <1，可人工纠正。
_EDITION_TITLE_PATTERNS: tuple[tuple[EditionKind, re.Pattern, float], ...] = (
    (EditionKind.STEAM, re.compile(r"steam", re.IGNORECASE), 0.95),
    (
        EditionKind.DOWNLOAD,
        re.compile(r"ダウンロード|DL\s*版|download|DMM|FANZA|DLsite", re.IGNORECASE),
        0.85,
    ),
    (
        EditionKind.PACKAGE,
        re.compile(r"パッケージ|package|通常版|限定版|初回版|豪華版", re.IGNORECASE),
        0.8,
    ),
)


@dataclass
class ReleaseInfo:
    """一条 VNDB release（发行版）。edition_kind 是推断标注，不是官方字段。"""

    id: str
    title: str
    alttitle: str = ""
    released: str = ""
    platforms: tuple[str, ...] = ()
    languages: tuple[str, ...] = ()
    producers: tuple[str, ...] = ()
    minage: int | None = None
    edition_kind: EditionKind = EditionKind.UNKNOWN
    edition_confidence: float = 0.0
    edition_evidence: str = ""  # 推断依据（extlinks name/标题关键词/冲突说明）
    # 以下为 VNDB 结构化字段（2026-12-23 实证）；缺失给 None/空，不冒充 False
    patch: bool | None = None
    official: bool | None = None
    mtl_languages: tuple[str, ...] = ()
    rtype: str = ""
    extlinks: tuple[dict, ...] = ()

    @property
    def vndb_url(self) -> str:
        return f"https://vndb.org/{self.id}"

    def to_dict(self) -> dict:
        inferred = self.edition_kind is not EditionKind.UNKNOWN
        return {
            "id": self.id,
            "title": self.title,
            "alttitle": self.alttitle,
            "released": self.released,
            "platforms": list(self.platforms),
            "languages": list(self.languages),
            "producers": list(self.producers),
            "minage": self.minage,
            "edition_kind": self.edition_kind.value,
            "edition_label": self.edition_kind.label,
            "edition_source": "inferred" if inferred else "unknown",
            "edition_confidence": self.edition_confidence,
            "edition_evidence": self.edition_evidence,
            "patch": self.patch,
            "official": self.official,
            "mtl_languages": list(self.mtl_languages),
            "rtype": self.rtype,
            "extlinks": [dict(e) for e in self.extlinks],
            "vndb_url": self.vndb_url,
        }


# extlinks.name → 发行版形态。只收形态明确的下载/Steam 商店；
# getchu/melonjp/toranoana/playasia 这类零售站卖实体也卖下载，
# 证据不够硬，不进表（宁可 unknown 也不错标发行版）。
_EXTLINK_EDITION: dict[str, tuple[EditionKind, float]] = {
    "steam": (EditionKind.STEAM, 0.95),
    "steamdb": (EditionKind.STEAM, 0.9),
    "dlsite": (EditionKind.DOWNLOAD, 0.9),
    "dmm": (EditionKind.DOWNLOAD, 0.9),
    "getchudl": (EditionKind.DOWNLOAD, 0.9),
    "gyutto": (EditionKind.DOWNLOAD, 0.9),
    "booth": (EditionKind.DOWNLOAD, 0.9),
    "itch": (EditionKind.DOWNLOAD, 0.9),
    "gog": (EditionKind.DOWNLOAD, 0.9),
    "johren": (EditionKind.DOWNLOAD, 0.9),
    "freegame": (EditionKind.DOWNLOAD, 0.9),
    "denpa": (EditionKind.DOWNLOAD, 0.9),
    "kagura": (EditionKind.DOWNLOAD, 0.9),
    "jastusa": (EditionKind.DOWNLOAD, 0.9),
    "mg": (EditionKind.DOWNLOAD, 0.9),
}


def infer_edition_kind(
    title: str, alttitle: str = "", extlinks: object = ()
) -> tuple[EditionKind, float, str]:
    """推断发行版形态，返回 (形态, 置信度, 证据)。认不出回 unknown，不猜。

    extlinks 结构化证据优先于标题关键词；多个 extlinks 指向不同形态
    （同一 release 挂了 Steam 又挂 DLsite）时不硬选，回退标题判定，
    证据里写明冲突。
    """
    names: list[str] = []
    if isinstance(extlinks, (list, tuple)):
        for e in extlinks:
            name = e.get("name") if isinstance(e, dict) else e
            if isinstance(name, str) and name.lower() in _EXTLINK_EDITION:
                names.append(name.lower())
    kinds = {_EXTLINK_EDITION[n][0] for n in names}
    if len(kinds) == 1:
        kind = kinds.pop()
        confidence = max(_EXTLINK_EDITION[n][1] for n in names)
        return kind, confidence, "extlinks:" + "/".join(sorted(set(names)))
    text = f"{title} {alttitle}"
    for kind, pattern, confidence in _EDITION_TITLE_PATTERNS:
        m = pattern.search(text)
        if m:
            evidence = f"标题:{m.group(0)}"
            if len(kinds) > 1:
                evidence += "（extlinks 冲突:" + "/".join(sorted(set(names))) + "）"
            return kind, confidence, evidence
    if len(kinds) > 1:
        return EditionKind.UNKNOWN, 0.0, "extlinks 冲突:" + "/".join(sorted(set(names)))
    return EditionKind.UNKNOWN, 0.0, ""


def _producer_names(raw: object) -> tuple[str, ...]:
    """producers 形态防御：可能是 [{id,name}] 也可能是字符串列表。"""
    names: list[str] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict) and item.get("name"):
                names.append(str(item["name"]))
            elif isinstance(item, str) and item:
                names.append(item)
    return tuple(names)


def _str_tuple(raw: object) -> tuple[str, ...]:
    if isinstance(raw, list):
        return tuple(str(x) for x in raw if x)
    return ()


def _language_fields(raw: object) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """languages 真实形态 [{lang,mtl}]；字符串列表形态给旧缓存/mock 兜底。"""
    langs: list[str] = []
    mtl: list[str] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict) and item.get("lang"):
                lang = str(item["lang"])
                langs.append(lang)
                if item.get("mtl") is True:
                    mtl.append(lang)
            elif isinstance(item, str) and item:
                langs.append(item)
    return tuple(langs), tuple(mtl)


def _bool_or_none(raw: object) -> bool | None:
    return raw if isinstance(raw, bool) else None


def parse_release(raw: dict, vn_id: str = "") -> ReleaseInfo:
    title = str(raw.get("title") or "")
    alttitle = str(raw.get("alttitle") or "")
    kind, confidence, evidence = infer_edition_kind(title, alttitle, raw.get("extlinks"))
    minage = raw.get("minage")
    if isinstance(minage, bool):  # bool 是 int 子类，True 不能当 minage=1
        minage = None
    languages, mtl_languages = _language_fields(raw.get("languages"))
    # rtype 按目标 vn 挑：一条 release 可关联多个 vn，拿 vns[0] 会张冠李戴
    rtype = ""
    vns = raw.get("vns")
    if isinstance(vns, list):
        for item in vns:
            if isinstance(item, dict) and vn_id and str(item.get("id") or "") == vn_id:
                rtype = str(item.get("rtype") or "")
                break
    extlinks = tuple(
        {
            "name": str(e.get("name") or ""),
            "id": str(e.get("id") or ""),
            "label": str(e.get("label") or ""),
            "url": str(e.get("url") or ""),
        }
        for e in (raw.get("extlinks") or [])
        if isinstance(e, dict) and e.get("url")
    )
    return ReleaseInfo(
        id=str(raw.get("id") or ""),
        title=title,
        alttitle=alttitle,
        released=str(raw.get("released") or ""),
        platforms=_str_tuple(raw.get("platforms")),
        languages=languages,
        producers=_producer_names(raw.get("producers")),
        minage=int(minage) if isinstance(minage, (int, float)) else None,
        edition_kind=kind,
        edition_confidence=confidence,
        edition_evidence=evidence,
        patch=_bool_or_none(raw.get("patch")),
        official=_bool_or_none(raw.get("official")),
        mtl_languages=mtl_languages,
        rtype=rtype,
        extlinks=extlinks,
    )


# ---------------------------------------------------------------------------
# 标题匹配
# ---------------------------------------------------------------------------

_EDITION_SUFFIX = re.compile(
    r"(steam\s*版|DL\s*版|下载版|打包版|通常版|限定版|汉化版|中文版|完整版|v?\d+(?:\.\d+)+)\s*$",
    re.IGNORECASE,
)
_PUNCT = re.compile(r"[\s\-_~～・:：/／\\|()\[\]【】「」『』《》〈〉,，。、.!！?？'\"“”‘’]+")


def normalize_title(title: str) -> str:
    """标题归一化：NFKC + 小写 + 去标点空格 + 去发行版/版本后缀。

    「某游戏 Steam版」和 VNDB 原题应该能对上；剥掉的是形态不是本体。
    """
    t = unicodedata.normalize("NFKC", title or "").casefold().strip()
    for _ in range(3):  # 「中文版 v1.3」这类叠后缀
        stripped = _EDITION_SUFFIX.sub("", t).strip()
        if stripped == t:
            break
        t = stripped
    return _PUNCT.sub("", t)


def title_confidence(query: str, *titles: str) -> float:
    """查询标题对候选标题（原题/alttitle）的匹配置信度 0..1。"""
    q = normalize_title(query)
    if not q:
        return 0.0
    best = 0.0
    for raw in titles:
        t = normalize_title(raw)
        if not t:
            continue
        if q == t:
            # D4：自动匹配封顶 0.8，1.0 只留给人工确认，避免自报满分
            return AUTO_CONFIDENCE_CAP
        if q in t or t in q:
            best = max(best, 0.9 * min(len(q), len(t)) / max(len(q), len(t)) + 0.05)
        else:
            best = max(best, difflib.SequenceMatcher(None, q, t).ratio())
    return min(best, AUTO_CONFIDENCE_CAP)


@dataclass
class MatchResult:
    """标题匹配结论。status: matched/ambiguous/not_found/degraded/rate_limited。

    ambiguous 时 candidates 给全、vn 为空：不自动绑定，等人工选。
    """

    status: str
    query: str
    vn: VnCandidate | None = None
    candidates: list[VnCandidate] = field(default_factory=list)
    releases: list[ReleaseInfo] = field(default_factory=list)
    source: str = ""
    detail: str = ""
    retry_after: float | None = None

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "query": self.query,
            "vn": self.vn.to_dict() if self.vn else None,
            "candidates": [c.to_dict() for c in self.candidates],
            "releases": [r.to_dict() for r in self.releases],
            "source": self.source,
            "detail": self.detail,
            "retry_after": self.retry_after,
            "attribution": "数据来自 VNDB (vndb.org)，发行版形态为本地推断标注",
        }


def rank_candidates(query: str, raw_results: list[dict]) -> list[VnCandidate]:
    candidates = []
    for raw in raw_results:
        if not isinstance(raw, dict) or not raw.get("id"):
            continue
        rating = raw.get("rating")
        if isinstance(rating, bool):
            rating = None
        candidates.append(
            VnCandidate(
                id=str(raw["id"]),
                title=str(raw.get("title") or ""),
                alttitle=str(raw.get("alttitle") or ""),
                rating=float(rating) if isinstance(rating, (int, float)) else None,
                released=str(raw.get("released") or ""),
                confidence=title_confidence(
                    query, str(raw.get("title") or ""), str(raw.get("alttitle") or "")
                ),
            )
        )
    candidates.sort(key=lambda c: c.confidence, reverse=True)
    return candidates


def _retry_after_seconds(header: str | None, default: float = 60.0) -> float:
    """Retry-After 可能是秒数或 HTTP 日期；只认秒数，认不出用默认冷却。"""
    if header:
        try:
            return max(1.0, float(header.strip()))
        except ValueError:
            pass
    return default


class _RateLimiter:
    """滑动窗口限流。超限直接拒绝并给 retry_after，不排队堵调用方。"""

    def __init__(self, limit: int, window: float, clock):
        self.limit = max(1, limit)
        self.window = window
        self._clock = clock
        self._hits: list[float] = []
        self._cooldown_until = 0.0
        self._lock = threading.Lock()

    def acquire(self) -> None:
        now = self._clock()
        with self._lock:
            if now < self._cooldown_until:
                raise VndbRateLimited(
                    "VNDB 限流冷却中，稍后再查（已缓存的结果不受影响）",
                    retry_after=round(self._cooldown_until - now, 1),
                )
            self._hits = [t for t in self._hits if now - t < self.window]
            if len(self._hits) >= self.limit:
                retry = self.window - (now - self._hits[0])
                raise VndbRateLimited(
                    f"本地限流自律：{self.window:.0f} 秒内已查 {self.limit} 次，先用缓存或稍后再查",
                    retry_after=round(max(retry, 0.1), 1),
                )
            self._hits.append(now)

    def cooldown(self, seconds: float) -> None:
        with self._lock:
            self._cooldown_until = max(self._cooldown_until, self._clock() + seconds)


class KanaClient:
    """VNDB Kana API 客户端。base_url 可注入（测试 mock / beta 沙箱）。

    clock/sleep 可注入是为了测试限流与重试不真等；生产用 time 默认值。
    """

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        *,
        cache_dir: str | Path | None = None,
        cache_ttl: float = DEFAULT_CACHE_TTL,
        rate_limit: int = DEFAULT_RATE_LIMIT,
        rate_window: float = DEFAULT_RATE_WINDOW,
        timeout: float = 15.0,
        clock=time.time,
        sleep=time.sleep,
        user_agent: str = "gg-agent/0.1 (VNDB metadata lookup)",
    ):
        self.base_url = base_url.rstrip("/")
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.cache_ttl = cache_ttl
        self.timeout = timeout
        self._clock = clock
        self._sleep = sleep
        self._user_agent = user_agent
        self._limiter = _RateLimiter(rate_limit, rate_window, clock)
        self._mem_cache: dict[str, tuple[float, dict]] = {}
        self._lock = threading.Lock()

    # -- 缓存 -------------------------------------------------------------
    def _cache_key(self, endpoint: str, payload: dict) -> str:
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(f"{endpoint}\n{canonical}".encode()).hexdigest()

    def _cache_read(self, key: str) -> tuple[float, dict] | None:
        with self._lock:
            hit = self._mem_cache.get(key)
        if hit:
            return hit
        if self.cache_dir:
            path = self.cache_dir / f"{key}.json"
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                entry = (float(data["fetched_at"]), data["payload"])
            except (OSError, ValueError, KeyError, TypeError):
                return None  # 坏缓存当没缓存，不让它拖死查询
            with self._lock:
                self._mem_cache[key] = entry
            return entry
        return None

    def _cache_write(self, key: str, payload: dict) -> float:
        fetched_at = self._clock()
        with self._lock:
            self._mem_cache[key] = (fetched_at, payload)
        if self.cache_dir:
            try:
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                (self.cache_dir / f"{key}.json").write_text(
                    json.dumps(
                        {"fetched_at": fetched_at, "payload": payload},
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
            except OSError:
                pass  # 磁盘缓存写失败只降级为内存缓存，不影响查询结果
        return fetched_at

    # -- HTTP -------------------------------------------------------------
    def _post(self, endpoint: str, payload: dict) -> dict:
        body = json.dumps(payload, ensure_ascii=False).encode()
        req = urllib.request.Request(
            f"{self.base_url}/{endpoint}",
            data=body,
            headers={"Content-Type": "application/json", "User-Agent": self._user_agent},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            if e.code == 429:
                retry = _retry_after_seconds(e.headers.get("Retry-After"))
                self._limiter.cooldown(retry)
                raise VndbRateLimited(
                    "VNDB 返回 429 限流，已进入冷却，稍后再查",
                    retry_after=retry,
                ) from e
            if 400 <= e.code < 500:
                raise VndbUnavailable(f"VNDB 拒绝请求（HTTP {e.code}），查询条件可能有误") from e
            raise VndbUnavailable(f"VNDB 服务端错误（HTTP {e.code}）") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise VndbUnavailable(f"连不上 VNDB：{e}") from e
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            raise VndbUnavailable("VNDB 返回的不是合法 JSON") from e
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            raise VndbUnavailable("VNDB 返回形状异常（缺 results 列表）")
        return data

    def query(self, endpoint: str, payload: dict) -> VndbResponse:
        """带缓存/限流/降级的查询。失败且有过期缓存时回 stale，不抛。"""
        key = self._cache_key(endpoint, payload)
        cached = self._cache_read(key)
        if cached and self._clock() - cached[0] < self.cache_ttl:
            return VndbResponse(
                results=cached[1]["results"],
                more=bool(cached[1].get("more")),
                source="cache",
                fetched_at=cached[0],
            )
        try:
            self._limiter.acquire()
            try:
                data = self._post(endpoint, payload)
            except VndbRateLimited:
                raise
            except VndbUnavailable:
                # 网络/5xx 重试一次；429 不重试。4xx 也多试一次的代价是
                # 一次请求（限流窗口照样计数），换瞬时网关错误能自愈。
                self._sleep(0.5)
                self._limiter.acquire()
                data = self._post(endpoint, payload)
        except VndbError:
            if cached:
                return VndbResponse(
                    results=cached[1]["results"],
                    more=bool(cached[1].get("more")),
                    source="stale",
                    fetched_at=cached[0],
                )
            raise
        fetched_at = self._cache_write(key, data)
        return VndbResponse(
            results=data["results"],
            more=bool(data.get("more")),
            source="live",
            fetched_at=fetched_at,
        )

    # -- 业务查询 -----------------------------------------------------------
    def search_vn(self, title: str, *, results: int = 10) -> VndbResponse:
        return self.query(
            "vn",
            {
                "filters": ["search", "=", title],
                "fields": VN_FIELDS,
                "results": results,
            },
        )

    def releases_for_vn(self, vn_id: str, *, results: int = 100) -> VndbResponse:
        if not re.fullmatch(r"v\d+", vn_id or ""):
            raise VndbUnavailable(f"vn id 形态不对：{vn_id!r}（应为 v 加数字）")
        return self.query(
            "release",
            {
                "filters": ["vn", "=", ["id", "=", vn_id]],
                "fields": RELEASE_FIELDS,
                "results": results,
                "sort": "released",
            },
        )

    def find_game(self, title: str, *, with_releases: bool = True) -> MatchResult:
        """标题 → vn 匹配 + 发行版列表。失败降级为 status，不抛异常。

        ambiguous 不查 release：绑定错了发行版比查不到更糟。
        """
        query = (title or "").strip()
        if not query:
            return MatchResult(status="not_found", query=query, detail="标题为空，没查")
        try:
            resp = self.search_vn(query)
        except VndbRateLimited as e:
            return MatchResult(
                status="rate_limited", query=query, detail=str(e), retry_after=e.retry_after
            )
        except VndbUnavailable as e:
            return MatchResult(status="degraded", query=query, detail=str(e))
        candidates = rank_candidates(query, resp.results)
        candidates = [c for c in candidates if c.confidence >= MATCH_THRESHOLD]
        if not candidates:
            return MatchResult(
                status="not_found",
                query=query,
                source=resp.source,
                detail="VNDB 没找到标题足够接近的条目，未匹配（可人工绑定）",
            )
        top = candidates[0]
        if len(candidates) > 1 and top.confidence - candidates[1].confidence < AMBIGUITY_GAP:
            return MatchResult(
                status="ambiguous",
                query=query,
                candidates=candidates,
                source=resp.source,
                detail="多个候选标题接近，不自动绑定，请人工选一个",
            )
        releases: list[ReleaseInfo] = []
        detail = ""
        source = resp.source
        if with_releases:
            try:
                rel = self.releases_for_vn(top.id)
                releases = [parse_release(r, top.id) for r in rel.results if isinstance(r, dict)]
                if rel.source == "stale":
                    source = "stale"
                    detail = "发行版数据来自过期缓存（VNDB 暂时查不了）"
            except VndbError as e:
                return MatchResult(
                    status="degraded",
                    query=query,
                    vn=top,
                    candidates=candidates,
                    source=source,
                    detail=f"已匹配条目，但发行版查询失败：{e}",
                    retry_after=e.retry_after,
                )
        return MatchResult(
            status="matched",
            query=query,
            vn=top,
            candidates=candidates,
            releases=releases,
            source=source,
            detail=detail,
        )
