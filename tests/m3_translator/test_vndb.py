"""issue #38 第 2 项：Kana 客户端真验——本地 HTTP mock，不打外网。

mock 模拟 Kana 形状：POST /vn、/release 回 {results, more}；
可编程 429（Retry-After）/500/坏 JSON，并计数请求数验缓存与限流。
"""

import http.server
import json
import threading

import pytest

from gg_agent.m3_translator.patch_types import EditionKind
from gg_agent.m3_translator.vndb import (
    KanaClient,
    VndbRateLimited,
    VndbUnavailable,
    infer_edition_kind,
    normalize_title,
    parse_release,
    title_confidence,
)

VN_RESULTS = [
    {
        "id": "v100",
        "title": "Sakura no Uta",
        "alttitle": "樱之诗",
        "rating": 85.0,
        "released": "2015-10-23",
    },
    {
        "id": "v200",
        "title": "Totally Different Game",
        "alttitle": "",
        "rating": 60.0,
        "released": "2020-01-01",
    },
]
RELEASE_RESULTS = [
    {
        "id": "r1001",
        "title": "Sakura no Uta - Steam Edition",
        "alttitle": "",
        "released": "2020-05-01",
        "platforms": ["win"],
        "languages": [{"lang": "ja", "mtl": False}, {"lang": "en", "mtl": False}],
        "patch": False,
        "official": True,
        "vns": [{"id": "v999", "rtype": "trial"}, {"id": "v100", "rtype": "complete"}],
        "extlinks": [
            {"name": "website", "id": "1", "label": "Official", "url": "https://example.com"}
        ],
        "producers": [{"id": "p1", "name": "Makura"}],
        "minage": 18,
    },
    {
        "id": "r1002",
        "title": "樱之诗 ダウンロード版",
        "alttitle": "",
        "released": "2015-10-23",
        "platforms": ["win"],
        "languages": [{"lang": "ja", "mtl": False}],
        "producers": ["Makura"],
        "minage": 18,
    },
    {
        "id": "r1003",
        "title": "樱之诗 通常版",
        "alttitle": "",
        "released": "2015-10-23",
        "platforms": ["win"],
        "languages": [{"lang": "ja", "mtl": False}],
        "producers": [],
        "minage": None,
    },
    {
        "id": "r1004",
        "title": "樱之诗",
        "alttitle": "",
        "released": "2016-01-01",
        "platforms": ["win"],
        "languages": [{"lang": "zh-Hans", "mtl": True}],
        "patch": True,
        "official": False,
        "vns": [{"id": "v100", "rtype": "partial"}],
        "extlinks": [],
        "producers": [],
        "minage": 18,
    },
]


class MockKana:
    """可编程 mock：mode 控制下一次响应，requests 计数。"""

    def __init__(self):
        self.requests: list[tuple[str, dict]] = []
        self.mode = "ok"  # ok / 429 / 500 / badjson / empty / ambiguous
        self.fail_next = 0  # 前 N 次回 500（验重试）
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length) or b"{}")
                outer.requests.append((self.path, payload))
                if outer.fail_next > 0:
                    outer.fail_next -= 1
                    return self._send(500, {"error": "boom"})
                if outer.mode == "429":
                    return self._send(429, {"error": "slow down"}, {"Retry-After": "120"})
                if outer.mode == "500":
                    return self._send(500, {"error": "boom"})
                if outer.mode == "badjson":
                    body = b"not json"
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path.endswith("/vn"):
                    if outer.mode == "empty":
                        return self._send(200, {"results": [], "more": False})
                    if outer.mode == "ambiguous":
                        dup = [
                            {"id": "v100", "title": "Sakura no Uta", "alttitle": "樱之诗"},
                            {"id": "v101", "title": "Sakura no Uta", "alttitle": "樱之诗"},
                        ]
                        return self._send(200, {"results": dup, "more": False})
                    return self._send(200, {"results": VN_RESULTS, "more": False})
                if self.path.endswith("/release"):
                    return self._send(200, {"results": RELEASE_RESULTS, "more": False})
                return self._send(404, {"error": "nope"})

            def _send(self, code, obj, headers=None):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}/kana"

    def close(self):
        self.server.shutdown()


@pytest.fixture()
def mock():
    m = MockKana()
    yield m
    m.close()


def make_client(mock, **kw):
    kw.setdefault("sleep", lambda _s: None)
    return KanaClient(mock.base_url, **kw)


def test_find_game_matches_and_lists_releases(mock):
    client = make_client(mock)
    result = client.find_game("樱之诗 Steam版")  # 后缀剥掉后与 alttitle 精确命中
    assert result.status == "matched"
    assert result.vn.id == "v100"
    assert result.vn.confidence == 0.8  # D4 自动匹配封顶
    assert result.source == "live"
    kinds = {r.id: r.edition_kind for r in result.releases}
    assert kinds == {
        "r1001": EditionKind.STEAM,
        "r1002": EditionKind.DOWNLOAD,
        "r1003": EditionKind.PACKAGE,
        "r1004": EditionKind.UNKNOWN,  # 认不出不猜
    }
    d = result.to_dict()
    assert d["releases"][0]["edition_source"] == "inferred"
    assert d["releases"][0]["vndb_url"] == "https://vndb.org/r1001"
    assert "VNDB" in d["attribution"]
    # 请求形状：vn 用 search filter，release 用 vn id filter
    assert mock.requests[0][1]["filters"] == ["search", "=", "樱之诗 Steam版"]
    assert mock.requests[1][1]["filters"] == ["vn", "=", ["id", "=", "v100"]]


def test_cache_hit_skips_network_and_rate_budget(mock):
    client = make_client(mock, rate_limit=2)  # 额度只够 vn+release 各一次
    first = client.find_game("樱之诗")
    assert first.status == "matched"
    assert len(mock.requests) == 2
    second = client.find_game("樱之诗")
    assert second.status == "matched"
    assert second.source == "cache"
    assert len(mock.requests) == 2  # 缓存命中零请求、零限流消耗


def test_disk_cache_survives_new_client(mock, tmp_path):
    make_client(mock, cache_dir=tmp_path).find_game("樱之诗")
    assert len(mock.requests) == 2
    fresh = make_client(mock, cache_dir=tmp_path)
    result = fresh.find_game("樱之诗")
    assert result.status == "matched"
    assert result.source == "cache"
    assert len(mock.requests) == 2


def test_429_enters_cooldown_and_degrades(mock):
    mock.mode = "429"
    now = [1000.0]
    client = make_client(mock, clock=lambda: now[0])
    result = client.find_game("樱之诗")
    assert result.status == "rate_limited"
    assert result.retry_after == 120.0
    assert len(mock.requests) == 1
    # 冷却内再查：本地拦下，不发请求
    again = client.find_game("别的游戏")
    assert again.status == "rate_limited"
    assert len(mock.requests) == 1
    # 冷却过后恢复
    now[0] += 121
    mock.mode = "ok"
    assert client.find_game("樱之诗").status == "matched"


def test_local_rate_limit_blocks_before_network(mock):
    now = [1000.0]
    client = make_client(mock, rate_limit=2, rate_window=300.0, clock=lambda: now[0])
    client.search_vn("a")
    client.search_vn("b")
    with pytest.raises(VndbRateLimited) as exc:
        client.search_vn("c")
    assert exc.value.retry_after == 300.0
    assert len(mock.requests) == 2  # 第三次没发出去
    now[0] += 301
    client.search_vn("c")
    assert len(mock.requests) == 3


def test_500_retries_once_then_degrades(mock):
    mock.fail_next = 1
    client = make_client(mock)
    assert client.search_vn("樱之诗").source == "live"  # 重试自愈
    mock.mode = "500"
    result = client.find_game("没缓存的游戏")
    assert result.status == "degraded"
    assert "500" in result.detail


def test_stale_cache_fallback_when_api_down(mock):
    now = [1000.0]
    client = make_client(mock, cache_ttl=10.0, clock=lambda: now[0])
    assert client.find_game("樱之诗").status == "matched"
    now[0] += 100  # 缓存过期
    mock.mode = "500"
    result = client.find_game("樱之诗")
    assert result.status == "matched"  # 过期缓存兜底，不阻塞
    assert result.source == "stale"


def test_bad_json_and_empty_and_ambiguous(mock):
    client = make_client(mock)
    mock.mode = "badjson"
    assert client.find_game("樱之诗").status == "degraded"
    mock.mode = "empty"
    result = client.find_game("不存在的游戏xyz")
    assert result.status == "not_found"
    mock.mode = "ambiguous"
    result = client.find_game("樱之诗")
    assert result.status == "ambiguous"
    assert result.vn is None  # 不自动绑定
    assert len(result.candidates) == 2
    assert all(not p.endswith("/release") for p, _ in mock.requests[-1:])


def test_unreachable_degrades_not_raises():
    client = KanaClient("http://127.0.0.1:1/kana", timeout=1.0, sleep=lambda _s: None)
    result = client.find_game("樱之诗")
    assert result.status == "degraded"


def test_title_normalize_and_confidence():
    assert normalize_title("Sakura no Uta！") == "sakuranouta"
    assert normalize_title("樱之诗 中文版 v1.3") == "樱之诗"
    assert title_confidence("樱之诗", "Sakura no Uta", "樱之诗") == 0.8
    assert title_confidence("樱之", "樱之诗") > 0.6
    assert title_confidence("完全无关的标题", "樱之诗") < 0.6
    assert title_confidence("", "樱之诗") == 0.0


def test_infer_edition_and_parse_release_defensive():
    assert infer_edition_kind("Game Steam")[0] is EditionKind.STEAM
    assert infer_edition_kind("Game")[0] is EditionKind.UNKNOWN
    rel = parse_release(
        {
            "id": "r1",
            "title": "X",
            "producers": [{"name": "A"}, "B", 3],
            "platforms": "win",
            "minage": "18",
        }
    )
    assert rel.producers == ("A", "B")
    assert rel.platforms == ()
    assert rel.minage is None


def test_bad_vn_id_rejected_without_network(mock):
    client = make_client(mock)
    with pytest.raises(VndbUnavailable):
        client.releases_for_vn("v100; DROP")
    assert mock.requests == []


def test_parse_release_real_kana_shape():
    """2026-12-23 真实 Kana 实证形态：languages 对象列表、rtype 按 vn_id 挑。"""
    from gg_agent.m3_translator.vndb import RELEASE_FIELDS, parse_release

    assert "languages{lang,mtl}" in RELEASE_FIELDS
    assert "producers{id,name}" in RELEASE_FIELDS
    raw = RELEASE_RESULTS[0]
    info = parse_release(raw, "v100")
    assert info.languages == ("ja", "en")
    assert info.mtl_languages == ()
    assert info.patch is False and info.official is True
    assert info.rtype == "complete"  # 不是 vns[0] 的 trial
    assert info.extlinks[0]["name"] == "website"
    patch_info = parse_release(RELEASE_RESULTS[3], "v100")
    assert patch_info.patch is True and patch_info.official is False
    assert patch_info.mtl_languages == ("zh-Hans",)
    assert patch_info.rtype == "partial"
    # 缺字段不冒充 False
    bare = parse_release({"id": "r1", "title": "x"})
    assert bare.patch is None and bare.official is None and bare.rtype == ""


def test_infer_edition_from_extlinks_evidence():
    from gg_agent.m3_translator.vndb import infer_edition_kind, parse_release

    kind, conf, evidence = infer_edition_kind("Game", "", [{"name": "steam"}, {"name": "steamdb"}])
    assert kind is EditionKind.STEAM and conf == 0.95 and "steam" in evidence
    kind, conf, _ = infer_edition_kind("Game", "", [{"name": "dlsite"}])
    assert kind is EditionKind.DOWNLOAD and conf == 0.9
    # 零售站证据不够硬，不错标
    assert infer_edition_kind("Game", "", [{"name": "getchu"}])[0] is EditionKind.UNKNOWN
    # extlinks 冲突不硬选：回退标题，证据写明冲突
    kind, _, evidence = infer_edition_kind(
        "Game 通常版", "", [{"name": "steam"}, {"name": "dlsite"}]
    )
    assert kind is EditionKind.PACKAGE and "冲突" in evidence
    kind, conf, evidence = infer_edition_kind("Game", "", [{"name": "steam"}, {"name": "itch"}])
    assert kind is EditionKind.UNKNOWN and conf == 0.0 and "冲突" in evidence
    # parse_release 透出证据；minage 布尔不冒充 1
    rel = parse_release(
        {"id": "r9", "title": "G", "minage": True, "extlinks": [{"name": "steam", "url": "u"}]}
    )
    assert rel.edition_kind is EditionKind.STEAM and rel.edition_evidence
    assert rel.minage is None
    assert rel.to_dict()["edition_evidence"] == rel.edition_evidence
