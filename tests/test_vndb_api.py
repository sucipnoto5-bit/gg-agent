"""issue #38 侧车端点：/api/vndb/match + /api/translate/patch-check 真 HTTP。

VNDB 上游用本地 mock Kana（tests/m3_translator/test_vndb.py 同款形状），
不打外网。降级口径：查不到/限流回 200+status，入参错才 422。
"""

import http.server
import json
import threading
import urllib.error
import urllib.request

import pytest

from gg_agent.m3_translator.vndb import KanaClient
from gg_agent.server import make_server
from tests.test_api_error_contract import assert_error

TOK = "t" * 24


class MockKana:
    def __init__(self):
        self.mode = "ok"
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                if outer.mode == "429":
                    return self._send(429, {"error": "slow"}, {"Retry-After": "90"})
                if self.path.endswith("/vn"):
                    return self._send(
                        200,
                        {
                            "results": [
                                {
                                    "id": "v100",
                                    "title": "Sakura no Uta",
                                    "alttitle": "樱之诗",
                                    "rating": 85.0,
                                    "released": "2015-10-23",
                                },
                            ],
                            "more": False,
                        },
                    )
                return self._send(
                    200,
                    {
                        "results": [
                            {
                                "id": "r1001",
                                "title": "Sakura no Uta - Steam Edition",
                                "platforms": ["win"],
                                "languages": ["ja"],
                                "producers": [],
                                "released": "2020-05-01",
                                "minage": 18,
                            },
                        ],
                        "more": False,
                    },
                )

            def _send(self, code, obj, headers=None):
                body = json.dumps(obj).encode()
                self.send_response(code)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}/kana"


@pytest.fixture()
def api(tmp_path):
    mock = MockKana()
    client = KanaClient(mock.base_url, sleep=lambda _s: None)
    srv, _ = make_server(token=TOK, workspace=tmp_path / "ws", pan_cmd=[], vndb_client=client)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], mock
    srv.shutdown()
    mock.server.shutdown()


def post(port, path, body, token=TOK):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(body).encode(),
        method="POST",
        headers={"Content-Type": "application/json", "X-GG-Token": token},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def test_vndb_match_endpoint(api):
    port, _mock = api
    code, data = post(port, "/api/vndb/match", {"title": "樱之诗"})
    assert code == 200, data
    assert data["status"] == "matched"
    assert data["vn"]["id"] == "v100"
    assert data["releases"][0]["edition_kind"] == "steam"
    assert data["releases"][0]["edition_source"] == "inferred"


def test_vndb_match_rate_limited_degrades_200(api):
    port, mock = api
    mock.mode = "429"
    code, data = post(port, "/api/vndb/match", {"title": "别的游戏"})
    assert code == 200, data  # 降级不阻塞：200 + status 明说
    assert data["status"] == "rate_limited"
    assert data["retry_after"] == 90.0


def test_vndb_match_bad_input_422(api):
    port, _mock = api
    code, data = post(port, "/api/vndb/match", {"title": "  "})
    assert_error(code, data, "invalid_title")


def test_patch_check_wrong_edition_blocked(api):
    port, _mock = api
    code, data = post(
        port,
        "/api/translate/patch-check",
        {
            "game_version": "1.0",
            "game_edition": "download",
            "patch": {"name": "汉化补丁", "version": "1.3", "text": "人工汉化 Steam版专用"},
        },
    )
    assert code == 200, data
    assert data["annotation"]["patch_type"] == "human"
    assert data["annotation"]["editions"] == ["steam"]
    assert data["compatibility"]["ok"] is False
    assert any("发行版不同" in r for r in data["compatibility"]["reasons"])


def test_patch_check_ai_labeled_and_unknown_warns(api):
    port, _mock = api
    code, data = post(
        port,
        "/api/translate/patch-check",
        {
            "patch": {"name": "补丁", "text": "纯机翻 DL版"},
        },
    )
    assert code == 200, data
    assert data["annotation"]["patch_type_label"] == "纯机翻"
    assert data["annotation"]["is_ai"] is True
    code, data = post(port, "/api/translate/patch-check", {"patch": {"name": "补丁"}})
    assert data["annotation"]["patch_type"] == "unknown"
    assert any("类型未标注" in w for w in data["compatibility"]["warnings"])


def test_parse_share_resources_carry_annotation(api):
    port, _mock = api
    code, data = post(
        port,
        "/api/translate/parse-share",
        {
            "text": "",
            "game_edition": "download",
            "items": [
                {"name": "机翻", "text": "纯机翻 https://pan.quark.cn/s/a", "downloads": 9999},
                {"name": "人工", "text": "人工汉化 DL版 https://pan.quark.cn/s/b"},
            ],
        },
    )
    assert code == 200, data
    assert [r["name"] for r in data["resources"]] == ["人工", "机翻"]
    assert data["resources"][0]["annotation"]["patch_type"] == "human"
    assert data["resources"][1]["annotation"]["is_ai"] is True
