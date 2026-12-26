"""统一网盘服务（PanService + server 路由）单元测试。

用内存假引擎和假 OpenList 客户端钉住业务契约：
- 登录必须真校验通过才报 ok=True，失败必须抛错不伪造登录；
- 分享链接按真实来源路由（引擎 5 家 → 引擎，阿里/UC/115/OneDrive/GDrive → 各自通道）；
- 转存调用真实对应接口（saveShare / UC save / 阿里 copy），回报真实数量与失败项；
- 115 扫码确认后自动写入 OpenList 并回 confirmed。
"""

from __future__ import annotations

import contextlib

import pytest

from gg_agent.m1_downloader.driver import Share
from gg_agent.m1_downloader.openlist_client import OpenListError
from gg_agent.pan_service import PanService, PanServiceError


class FakeEngine:
    def __init__(self):
        self.accounts_store = {
            "baidu": {
                "provider": "baidu",
                "loggedIn": True,
                "expired": False,
                "checked": True,
                "nickname": "测试度盘号",
                "isVip": False,
            }
        }
        self.saved_calls = []
        self.submitted = []

    def accounts(self):
        return list(self.accounts_store.values())

    def refresh_account(self, provider, force=False):
        return self.accounts_store.get(provider, {"provider": provider, "loggedIn": False})

    def start_qr(self, provider):
        return {
            "id": "qr-1",
            "image": "data:image/png;base64,AAAA",
            "hint": "扫码",
            "provider": provider,
        }

    def poll_qr(self, provider, qr_id):
        return {"state": "confirmed", "account": {"provider": provider, "nickname": "扫码昵称"}}

    def login_token(self, provider, token):
        if token == "bad":
            raise RuntimeError("BDUSS 无效")
        return {"provider": provider, "loggedIn": True, "nickname": "Cookie用户"}

    def logout(self, provider):
        self.accounts_store.pop(provider, None)

    def detect(self, text):
        if "quark" in text:
            return [Share("quark", "qk123", "https://pan.quark.cn/s/qk123", "8888")]
        if "mega.nz" in text:
            return [Share("mega", "m1", "https://mega.nz/folder/abc#key")]
        return []

    def open_share(self, link, pwd=""):
        if pwd == "0000":
            return {"needPassword": True, "wrongPassword": True}
        if link["provider"] == "quark" and not pwd and link.get("url") != "nopwd":
            # 模拟首次没带提取码时需要提取码；但 link 自带 pwd 时会传上
            pass
        return {
            "sessionId": "sid-1",
            "provider": link["provider"],
            "providerName": "夸克网盘",
            "title": "示例游戏合集",
            "entries": [
                {
                    "id": "f1",
                    "name": "part1.zip",
                    "isDir": False,
                    "size": 1024,
                    "path": "part1.zip",
                },
                {"id": "d1", "name": "补丁", "isDir": True, "size": -1, "path": "补丁"},
            ],
            "downloadNote": "",
        }

    def list_dir(self, sid, dir_id):
        return [
            {
                "id": "f2",
                "name": "readme.txt",
                "isDir": False,
                "size": 12,
                "path": "补丁/readme.txt",
                "modTime": 1700000123,
            }
        ]

    def add_share_tasks(self, entries, save_dir, sid):
        self.submitted.append((entries, save_dir, sid))
        return {"added": [{"id": "t-1", "name": entries[0]["name"]}], "errors": []}

    def save_share(self, sid, entries, dir_path):
        self.saved_calls.append((sid, entries, dir_path))
        return {
            "dir": dir_path,
            "title": "示例游戏合集",
            "saved": [{"name": entries[0]["name"], "path": dir_path + "/" + entries[0]["name"]}],
            "errors": [],
            "count": len(entries),
        }

    def tasks(self):
        return [
            {
                "id": "t-1",
                "name": "part1.zip",
                "status": "downloading",
                "downloaded": 10,
                "size": 100,
            }
        ]

    def tg_status(self):
        return {"loggedIn": False, "hasApi": True}

    def tg_config(self, proxy):
        self.tg_proxy = proxy
        return None

    def tg_set_api(self, api_id, api_hash):
        self.tg_api = (api_id, api_hash)
        return {"hasApi": bool(api_id), "customApi": bool(api_id), "loggedIn": False}

    def tg_send_code(self, phone):
        return {"stage": "code", "phone": phone}

    def tg_open(self, url):
        self.tg_seq = getattr(self, "tg_seq", 0) + 1
        return {"sessionId": f"tgs-{self.tg_seq}", "url": url}

    def tg_scan(self, session_id, kind="file", limit=200):
        return {"items": []}

    def tg_close(self, session_id):
        self.tg_closed = getattr(self, "tg_closed", [])
        self.tg_closed.append(session_id)

    def tg_logout(self):
        self.tg_logged_out = True


class FakeOpenList:
    def __init__(self):
        self.storages = {}
        self.next_id = 1
        self.base_url = "http://127.0.0.1:15244"
        self.fail_next_list = False

    def list_storages(self):
        return list(self.storages.values())

    def find_storage(self, mount):
        for s in self.storages.values():
            if s["mount_path"] == mount:
                return s
        return None

    def get_storage(self, sid):
        return next(s for s in self.storages.values() if s["id"] == sid)

    def upsert_storage(self, mount, driver, addition, remark=""):
        import json

        old = self.find_storage(mount)
        if old:
            merged = {**json.loads(old["addition"]), **addition}
            old["addition"] = json.dumps(merged, ensure_ascii=False)
            old["driver"] = driver
            return old, False
        st = {
            "id": self.next_id,
            "mount_path": mount,
            "driver": driver,
            "addition": json.dumps(addition, ensure_ascii=False),
            "status": "work",
            "disabled": False,
        }
        self.next_id += 1
        self.storages[st["id"]] = st
        return st, True

    def delete_storage(self, sid):
        self.storages.pop(sid, None)

    def driver_info(self, driver):
        if driver == "AliyundriveOpen":
            return {
                "additional": [
                    {"name": "refresh_token", "default": "", "type": "string"},
                    {"name": "use_online_api", "default": "true", "type": "bool"},
                    {
                        "name": "api_url_address",
                        "default": "https://api.oplist.org",
                        "type": "string",
                    },
                    {"name": "callback_concurrency", "default": "1", "type": "number"},
                ]
            }
        return {
            "additional": [
                {"name": "use_transcoding_address", "default": "false", "type": "bool"},
                {"name": "cookie", "default": "", "type": "string"},
            ]
        }

    def list(self, path, refresh=False):
        if self.fail_next_list:
            raise OpenListError(403, "cookie invalid")
        if path.startswith("/__pan_share__") or path.startswith("/__pan__/"):
            return [{"name": "demo.mp4", "is_dir": False, "size": 2048}]
        return []

    def get(self, path):
        return {"name": path.split("/")[-1], "raw_url": self.base_url + "/p" + path}

    def raw_url(self, path):
        return self.get(path)["raw_url"]

    def storage_addition(self, mount):
        import json

        s = self.find_storage(mount)
        return json.loads(s["addition"]) if s else {}


class FakeSupervisor:
    def __init__(self, ol):
        self._ol = ol
        self.configured = True

    def client(self):
        return self._ol


@pytest.fixture()
def svc(tmp_path, monkeypatch):
    from gg_agent import pan_service

    monkeypatch.setattr(pan_service, "detect_tg_proxy", lambda timeout=1.5: "")
    eng = FakeEngine()
    ol = FakeOpenList()
    s = PanService(lambda: eng, tmp_path / "ws", openlist=FakeSupervisor(ol))
    s._eng = eng
    s._ol_fake = ol
    return s


def test_accounts_reflect_engine_and_openlist_truth(svc):
    accs = {a["provider"]: a for a in svc.accounts(True, refresh=False)["accounts"]}
    assert accs["baidu"]["loggedIn"] is True and accs["baidu"]["nickname"] == "测试度盘号"
    assert accs["quark"]["loggedIn"] is False
    assert accs["aliyun"]["loggedIn"] is False
    assert len(accs) == 15


def test_openlist_login_requires_real_root_list(svc):
    # 正常登录：写存储并真读根目录成功
    r = svc.login_form("aliyun", {"refresh_token": "rt-valid-123456"})
    assert r["ok"] is True and r["account"]["loggedIn"] is True
    add = svc._ol_fake.storage_addition("/__pan__/aliyun")
    assert add["use_online_api"] is True  # 驱动默认参数已带上，且按 OpenList 要求转成原生 bool
    assert add["callback_concurrency"] == 1  # number 字段转成数字

    # 坏凭证：list 报错时登录必须失败，不能报 ok=True
    svc._ol_fake.fail_next_list = True
    with pytest.raises(PanServiceError) as ei:
        svc.login_form("uc", {"cookie": "k=v"})
    assert ei.value.code == "pan_login_failed"
    assert "failed init storage" not in ei.value.message
    accs = {a["provider"]: a for a in svc.accounts(True)["accounts"]}
    assert accs["uc"]["loggedIn"] is False
    # 失败时不能把坏凭证留在 OpenList 里
    assert svc._ol_fake.find_storage("/__pan__/uc") is None

    # 退出登录移除存储
    svc._ol_fake.fail_next_list = False
    svc.logout("aliyun")
    assert svc._ol_fake.find_storage("/__pan__/aliyun") is None


def test_115_qr_confirm_persists_cookie(svc, monkeypatch):
    from gg_agent.m1_downloader import pan_extra

    monkeypatch.setattr(
        pan_extra, "start_115_qr", lambda: {"id": "uid1", "image": "data:image/png;base64,xx"}
    )
    monkeypatch.setattr(
        pan_extra, "poll_115_qr", lambda uid: {"state": "confirmed", "cookie": "UID=1; CID=2"}
    )
    qr = svc.qr_start("115")
    assert qr["id"] == "uid1"
    polled = svc.qr_poll("115", "uid1")
    assert polled["state"] == "confirmed"
    assert "UID=1" in svc._ol_fake.storage_addition("/__pan__/115")["cookie"]


def test_engine_share_flow_download_and_save(svc):
    # detect 返回带 pwd 的 share
    r = svc.share_open("https://pan.quark.cn/s/qk123", pwd="8888")
    assert r["route"] == "engine" and len(r["entries"]) == 2
    assert r["canTransfer"] is True

    sub = svc.share_list_dir(r["sessionKey"], "d1", "补丁")
    assert sub["entries"][0]["name"] == "readme.txt"

    saved = svc.share_save(r["sessionKey"], [r["entries"][0]], "/我的游戏")
    assert saved["count"] == 1 and saved["errors"] == []
    assert svc._eng.saved_calls[-1][2] == "/我的游戏"

    dl = svc.submit_engine_download(r["sessionKey"], [r["entries"][0]])
    assert dl["state"] == "submitted" and dl["engineTasks"][0]["id"] == "t-1"


def test_uc_share_requires_login_then_parses(svc, monkeypatch):
    from gg_agent.m1_downloader import pan_extra

    res = svc.share_open("https://drive.uc.cn/s/abc123")
    assert res["route"] == "need_login" and res["needLogin"] is True

    # 写入 UC cookie 后走 UC 解析
    svc.login_form("uc", {"cookie": "__pus=x; __puus=y"})
    fake_client = type(
        "FakeUC",
        (),
        {
            "open_share": lambda self, sid, pwd: {
                "title": "UC游戏",
                "stoken": "st",
                "entries": [
                    {"id": "u1", "name": "game.zip", "isDir": False, "size": 99, "path": "game.zip"}
                ],
                "items": {"u1": {"id": "u1", "name": "game.zip", "pdirFid": "0", "token": "ftok"}},
            },
            "save_items": lambda self, sid, st, items, target: {
                "dir": target,
                "count": 1,
                "saved": [{"name": items[0]["name"]}],
                "errors": [],
            },
        },
    )()
    monkeypatch.setattr(pan_extra, "UCClient", lambda cookie: fake_client)
    res2 = svc.share_open("https://drive.uc.cn/s/abc123")
    assert res2["route"] == "uc" and res2["canDownload"] is True
    saved = svc.share_save(res2["sessionKey"], res2["entries"], "/UC目录")
    assert saved["count"] == 1 and saved["dir"] == "/UC目录"


def test_aliyun_anonymous_preview_needs_login_for_transfer(svc, monkeypatch):
    from gg_agent.m1_downloader import pan_extra

    class FakeAli:
        def __init__(self, access_token=""):
            self.at = access_token

        def open_share(self, sid, pwd="", parent_file_id="root"):
            return {
                "shareToken": "stok",
                "entries": [
                    {
                        "id": "a1",
                        "name": "setup.exe",
                        "isDir": False,
                        "size": 50,
                        "path": "setup.exe",
                    }
                ],
            }

    monkeypatch.setattr(pan_extra, "AliyunClient", FakeAli)
    r = svc.share_open("https://www.alipan.com/s/AbCdEf123")
    assert r["route"] == "aliyun" and r["entries"][0]["name"] == "setup.exe"
    assert r["canDownload"] is False and r["canTransfer"] is False
    with pytest.raises(PanServiceError) as ei:
        svc.share_save(r["sessionKey"], r["entries"], "/GG-Agent转存")
    assert ei.value.code == "login_required"


def test_tg_methods_forward(svc):
    r = svc.tg({"action": "send_code", "phone": "+8613800138000"})
    assert r["state"]["stage"] == "code"


def test_tg_auto_detects_and_applies_local_proxy(svc, monkeypatch):
    from gg_agent import pan_service

    assert "http://127.0.0.1:7897" in pan_service._tg_proxy_candidates()
    monkeypatch.setattr(pan_service, "detect_tg_proxy", lambda timeout=1.5: "http://127.0.0.1:7897")
    assert svc.tg({"action": "status"})["proxy"] == "http://127.0.0.1:7897"
    assert svc._eng.tg_proxy == "http://127.0.0.1:7897"
    r = svc.tg({"action": "config", "proxy": "http://127.0.0.1:9999"})
    assert r["proxy"] == "http://127.0.0.1:9999" and svc._eng.tg_proxy == "http://127.0.0.1:9999"
    monkeypatch.setattr(pan_service, "detect_tg_proxy", lambda timeout=1.5: "http://127.0.0.1:1111")
    assert svc.tg({"action": "status"})["proxy"] == "http://127.0.0.1:9999"
    assert svc._eng.tg_proxy == "http://127.0.0.1:9999"


def test_tg_set_api_forward_and_validate(svc):
    eng = svc._eng
    r = svc.tg({"action": "set_api", "apiId": 12345, "apiHash": "a" * 32})
    assert r["status"]["hasApi"] is True and r["status"]["customApi"] is True
    assert eng.tg_api == (12345, "a" * 32)
    with pytest.raises(PanServiceError) as ei:
        svc.tg({"action": "set_api", "apiId": 12345, "apiHash": "not-a-hash"})
    assert ei.value.code == "invalid_api"
    with pytest.raises(PanServiceError) as ei:
        svc.tg({"action": "set_api", "apiId": "abc", "apiHash": "a" * 32})
    assert ei.value.code == "invalid_api"


def test_engine_dir_entries_keep_modtime_for_quark_download_match(svc):
    opened = svc.share_open("https://pan.quark.cn/s/qk123")
    sub = svc.share_list_dir(opened["sessionKey"], "d1", "补丁")
    assert sub["entries"][0]["id"] == "f2"
    assert sub["entries"][0]["modTime"] == 1700000123
    assert sub["entries"][0]["path"] == "补丁/readme.txt"


def test_115_poll_signed_and_timeout_waiting(monkeypatch):
    from gg_agent.m1_downloader import pan_extra

    calls = {"n": 0}

    def fake_req(method, url, body=None, headers=None, timeout=25, form=False):
        if url.endswith("/token/"):
            return {
                "state": 1,
                "code": 0,
                "data": {"uid": "u-test-1", "time": 1710000000, "sign": "sig123"},
            }, {}
        if "get/status" in url:
            calls["n"] += 1
            if calls["n"] == 1:
                raise pan_extra.ExtraPanError("网络请求超时", "timeout")
            if calls["n"] == 2:
                return {"state": 1, "code": 0, "data": {"status": 0}}, {}
            assert "time=1710000000" in url and "sign=sig123" in url and "uid=u-test-1" in url
            return {"state": 1, "code": 0, "data": {"status": 2}}, {}
        if "login/qrcode" in url:
            assert url.endswith("/login/qrcode/"), url
            assert "/tv/" in url, url
            assert form and body == {"account": "u-test-1", "app": "tv"}
            return {
                "state": 1,
                "code": 0,
                "data": {"cookie": {"UID": "u1", "CID": "c1", "SEID": "s1"}},
            }, {}
        return {}, {}

    monkeypatch.setattr(pan_extra, "_request", fake_req)
    monkeypatch.setattr(pan_extra, "_115_get_raw", lambda url: b"\x89PNG\r\n\x1a\nf")

    qr = pan_extra.start_115_qr()
    assert pan_extra.poll_115_qr(qr["id"])["state"] == "waiting"  # 超时按 waiting
    assert pan_extra.poll_115_qr(qr["id"])["state"] == "waiting"  # status=0
    done = pan_extra.poll_115_qr(qr["id"])
    assert (
        done["state"] == "confirmed" and "UID=u1" in done["cookie"] and "CID=c1" in done["cookie"]
    )


def test_openlist_ensure_admin_row_idempotent(tmp_path):
    import sqlite3

    from gg_agent.m1_downloader.openlist_client import _ensure_admin_row

    dbp = tmp_path / "ol.db"
    conn = sqlite3.connect(str(dbp))
    conn.execute(
        "CREATE TABLE x_users (id INTEGER PRIMARY KEY, username TEXT, pwd_hash TEXT, "
        "pwd_ts INT, salt TEXT, password TEXT, base_path TEXT, role INT, "
        "disabled INT, permission INT, otp_secret TEXT, sso_id TEXT, authn TEXT, allow_ldap INT)"
    )
    conn.execute("INSERT INTO x_users (id, username, role) VALUES (1, 'guest', 1)")
    conn.commit()
    conn.close()

    uid1 = _ensure_admin_row(dbp)
    uid2 = _ensure_admin_row(dbp)
    assert uid1 is not None and uid2 == uid1
    c = sqlite3.connect(str(dbp))
    assert c.execute("SELECT count(*) FROM x_users WHERE role=2").fetchone()[0] == 1
    c.close()


def test_web_login_specs_and_extraction():
    from gg_agent.m1_downloader.web_login import WEB_LOGIN_SPECS, _credential_from_browser

    provs = {
        p["id"]: p
        for p in PanService(None, __import__("pathlib").Path(".")).providers(True)["providers"]
    }
    assert provs["115"]["webLogin"]["label"]
    assert provs["uc"]["webLogin"]
    assert provs["mega"]["webLogin"] is None
    assert set(WEB_LOGIN_SPECS) >= {
        "baidu",
        "quark",
        "pan123",
        "uc",
        "115",
        "aliyun",
        "tianyi",
        "yidong",
        "xunlei",
        "gdrive",
        "onedrive",
        "dropbox",
    }

    # 115：UID/CID/SEID 齐全才算登录成功
    cookies = [
        {"name": "UID", "value": "u1", "domain": ".115.com"},
        {"name": "CID", "value": "c1", "domain": ".115.com"},
        {"name": "SEID", "value": "s1", "domain": "115.com"},
        {"name": "other", "value": "x", "domain": ".example.com"},
    ]
    cred = _credential_from_browser(WEB_LOGIN_SPECS["115"], "115", cookies, {})
    assert cred["cookie"] == "UID=u1; CID=c1; SEID=s1"
    partial = _credential_from_browser(WEB_LOGIN_SPECS["115"], "115", cookies[:2], {})
    assert partial == {}

    # 夸克：__puus 或 __pus 任一即可
    q = [{"name": "__puus", "value": "p1", "domain": ".quark.cn"}]
    assert "p1" in _credential_from_browser(WEB_LOGIN_SPECS["quark"], "quark", q, {})["token"]

    # 123：从 localStorage 取 authorToken
    cred123 = _credential_from_browser(
        WEB_LOGIN_SPECS["pan123"], "pan123", [], {"authorToken": "tok1234567890abcdef"}
    )
    assert cred123["token"] == "tok1234567890abcdef"

    # 阿里：从 localStorage 的 JSON 里找 refresh_token
    import json

    cred_ali = _credential_from_browser(
        WEB_LOGIN_SPECS["aliyun"],
        "aliyun",
        [],
        {"token": json.dumps({"refresh_token": "rt-1234567890abcdef", "access_token": "a"})},
    )
    assert cred_ali["refresh_token"] == "rt-1234567890abcdef"


def test_web_login_apply_and_errors(svc):
    # 网页登录回填：UC 走 OpenList 表单登录
    acc = svc._apply_web_login("uc", {"cookie": "a=b"})
    assert acc["loggedIn"] is True
    assert svc._ol_fake.find_storage("/__pan__/uc") is not None

    with pytest.raises(PanServiceError) as ei:
        svc.web_login_start("mega")
    assert ei.value.code == "web_login_unsupported"

    with pytest.raises(PanServiceError) as ei2:
        svc.web_login_poll("not-exist")
    assert ei2.value.code == "web_login_expired"


def test_engine_accounts_error_surfaces_and_transient_refresh_keeps_login(svc):
    # 引擎查询失败要报错（前端会重试），不能静默返回空表把已登录说成未登录
    orig = svc._eng.accounts
    svc._eng.accounts = lambda: (_ for _ in ()).throw(RuntimeError("引擎重启中"))
    with pytest.raises(PanServiceError) as ei:
        svc.accounts(True)
    assert ei.value.code == "pan_engine_error"
    svc._eng.accounts = orig

    # 轻校验瞬时返回 loggedIn=False 且未标 expired 时，保留本地已登录状态
    svc._eng.accounts_store["baidu"]["checked"] = False
    svc._eng.refresh_account = lambda p, force=False: {
        "provider": p,
        "loggedIn": False,
        "expired": False,
        "checked": False,
    }
    accs = {a["provider"]: a for a in svc.accounts(True)["accounts"]}
    assert accs["baidu"]["loggedIn"] is True


def test_web_login_only_official_pages(svc):
    from pathlib import Path

    provs = {p["id"]: p for p in PanService(None, Path(".")).providers(True)["providers"]}
    # 全部 12 家登录渠道都走网页授权/回传，用户不再自己填 Client ID / Cookie
    for pid in (
        "baidu",
        "quark",
        "pan123",
        "uc",
        "115",
        "aliyun",
        "tianyi",
        "yidong",
        "xunlei",
        "gdrive",
        "onedrive",
        "dropbox",
    ):
        wl = provs[pid]["webLogin"]
        assert wl and wl["needsClient"] is False, pid
    for pid in ("mega", "pikpak", "telegram"):
        assert provs[pid]["webLogin"] is None, pid

    # 手动 refresh_token 表单回填仍可用
    acc = svc._apply_web_login("aliyun", {"refresh_token": "rt-aliyun-123456"})
    assert acc["loggedIn"] is True
    add = svc._ol_fake.storage_addition("/__pan__/aliyun")
    assert add["refresh_token"] == "rt-aliyun-123456"


def test_oauth_no_relay_page_fallback(svc, monkeypatch):
    """官方授权链接拿不到时明确报错，绝不退回 OpenList 中转页。"""
    from gg_agent.m1_downloader import web_login as wl

    monkeypatch.setattr(wl, "_oauth_authorize_url", lambda p, d: "")
    with pytest.raises(PanServiceError) as exc:
        svc.web_login_start("gdrive")
    assert exc.value.status == 502
    assert "官方授权链接" in exc.value.message


def test_web_login_capture_helpers():
    import base64
    import json as _json

    from gg_agent.m1_downloader.web_login import (
        _authorization_basic_token,
        _decode_callback_hash,
        _oauth_tool_refresh_token,
        _yidong_auth_from_events,
    )

    cb = base64.b64encode(_json.dumps({"refresh_token": "rt-hash-123456"}).encode()).decode()
    assert _decode_callback_hash("#" + cb)["refresh_token"] == "rt-hash-123456"
    rt, err = _oauth_tool_refresh_token({"hash": "#" + cb, "tas": []})
    assert rt == "rt-hash-123456" and err == ""
    # 页面 JS 已清掉 hash 时从第二个 textarea 取 refresh_token
    rt2, _ = _oauth_tool_refresh_token(
        {"hash": "", "tas": ["access-token-aaaa", "refresh-token-bbbb"]}
    )
    assert rt2 == "refresh-token-bbbb"
    bad_hash = base64.b64encode(_json.dumps({"message_err": "用户取消"}).encode()).decode()
    err_rt, err_msg = _oauth_tool_refresh_token({"hash": "#" + bad_hash, "tas": []})
    assert err_rt == "" and "取消" in err_msg

    raw_auth = base64.b64encode(b"pc:13800138000:token-xyz").decode()
    token = _authorization_basic_token("Basic " + raw_auth)
    assert token == raw_auth
    assert _authorization_basic_token("Basic bm90LWEtdG9rZW4=") == ""
    ev = {
        "method": "Network.requestWillBeSent",
        "params": {
            "request": {
                "url": "https://user-njs.yun.139.com/hcy/file/list",
                "headers": {"Authorization": "Basic " + raw_auth},
            }
        },
    }
    assert _yidong_auth_from_events([ev], ["yun.139.com", "139.com"]) == raw_auth


def test_oauth_direct_official_authorize_url(monkeypatch):
    import base64
    import json as _json

    from gg_agent.m1_downloader import web_login as wl

    official = "https://accounts.google.com/o/oauth2/v2/auth?client_id=demo"
    seen = []

    class Resp:
        def read(self):
            return _json.dumps({"text": official}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=0):
        seen.append(req.full_url)
        return Resp()

    monkeypatch.setattr(wl.urllib.request, "urlopen", fake_urlopen)
    assert wl._oauth_authorize_url("googleui", "googleui_go") == official
    assert seen and "/googleui/requests?" in seen[0]
    assert "driver_txt=googleui_go" in seen[0] and "server_use=true" in seen[0]

    # 浏览器直接以官方授权页为起始页，不先展示 OpenList 中转页
    cb = base64.b64encode(_json.dumps({"refresh_token": "rt-direct-123"}).encode()).decode()
    got = {}
    monkeypatch.setattr(wl, "_oauth_authorize_url", lambda p, d: official)

    def fake_launch(self, url=""):
        seen.append(url)
        return 12345

    def fake_snap(port, js):
        return [_json.dumps({"href": "https://api.oplist.org/", "hash": "#" + cb, "tas": []})]

    monkeypatch.setattr(wl.WebLoginSession, "_launch", fake_launch)
    monkeypatch.setattr(wl, "_eval_on_all_pages", fake_snap)
    monkeypatch.setattr(wl, "_pick_page_ws", lambda port, urls: "")
    sess = wl.WebLoginSession("gdrive", lambda p, c: (got.update(c), {"loggedIn": True})[1])
    sess.start()
    snap = {}
    for _ in range(60):
        snap = sess.snapshot()
        if snap["state"] in ("confirmed", "failed", "expired"):
            break
        import time

        time.sleep(0.05)
    assert snap["state"] == "confirmed", snap
    assert got["refresh_token"] == "rt-direct-123"
    assert official in seen


def test_oauth_callback_intercepted_in_browser(monkeypatch):
    import base64
    import json as _json
    import time
    import urllib.error

    from gg_agent.m1_downloader import web_login as wl

    official = "https://accounts.google.com/o/oauth2/v2/auth?client_id=demo"
    cb = base64.b64encode(_json.dumps({"refresh_token": "rt-cdp-123"}).encode()).decode()
    calls = []
    got = {}

    class Resp:
        def read(self):
            return b""

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_exchange(prefix, driver, code):
        calls.append(("exchange", prefix, driver, code))
        return "rt-cdp-123", ""

    class FakeCDP:
        def __init__(self, ws_url, timeout=10.0):
            self.events = []

        def call(self, method, params=None, timeout=10.0):
            calls.append((method, params or {}))
            if method == "Runtime.evaluate":
                self.events.append(
                    {
                        "method": "Fetch.requestPaused",
                        "params": {
                            "requestId": "req-1",
                            "request": {
                                "url": "https://api.oplist.org/googleui/callback?code=CODE_CDP"
                            },
                        },
                    }
                )
            return {}

        def drain_events(self):
            out, self.events = self.events, []
            return out

        def close(self):
            pass

    class FakeOpener:
        def open(self, req, timeout=0):
            loc = "https://api.oplist.org/#" + cb
            raise urllib.error.HTTPError(req.full_url, 302, "Found", {"Location": loc}, Resp())

    monkeypatch.setattr(wl, "_oauth_authorize_url", lambda p, d: official)
    monkeypatch.setattr(wl, "_oauth_exchange_code", fake_exchange)
    monkeypatch.setattr(wl.WebLoginSession, "_launch", lambda self, url="": 12345)
    monkeypatch.setattr(
        wl, "_pick_page_ws", lambda port, urls: "ws://127.0.0.1:12345/devtools/page/1"
    )
    monkeypatch.setattr(wl, "_CDP", FakeCDP)
    monkeypatch.setattr(wl, "_eval_on_all_pages", lambda port, js: [])
    monkeypatch.setattr(wl.urllib.request, "build_opener", lambda *a, **k: FakeOpener())
    assert wl._oauth_exchange_code("googleui", "googleui_go", "CODE_CDP") == ("rt-cdp-123", "")

    sess = wl.WebLoginSession("gdrive", lambda p, c: (got.update(c), {"loggedIn": True})[1])
    sess.start()
    snap = {}
    for _ in range(40):
        snap = sess.snapshot()
        if snap["state"] in ("confirmed", "failed", "expired"):
            break
        time.sleep(0.05)
    assert snap["state"] == "confirmed", snap
    assert got["refresh_token"] == "rt-cdp-123"
    assert ("exchange", "googleui", "googleui_go", "CODE_CDP") in calls
    fulfilled = [item[1] for item in calls if item[0] == "Fetch.fulfillRequest"]
    assert fulfilled and fulfilled[0]["responseCode"] == 200
    assert not any(item[0] == "Page.navigate" for item in calls)


def test_web_login_apply_new_providers(svc):
    import base64

    raw_auth = base64.b64encode(b"pc:13800138000:token-xyz").decode()
    acc = svc._apply_web_login("yidong", {"authorization": raw_auth})
    assert acc["loggedIn"] is True
    assert svc._ol_fake.storage_addition("/__pan__/yidong")["authorization"] == raw_auth

    acc2 = svc._apply_web_login("xunlei", {"username": "13800138000", "password": "pw"})
    assert acc2["loggedIn"] is True
    add2 = svc._ol_fake.storage_addition("/__pan__/xunlei")
    assert add2["username"] == "13800138000" and add2["password"] == "pw"

    acc3 = svc._apply_web_login("tianyi", {"username": "13800138000", "password": "pw"})
    assert acc3["loggedIn"] is True

    acc4 = svc._apply_web_login("gdrive", {"refresh_token": "rt-gdrive-1234567890"})
    assert acc4["loggedIn"] is True
    add4 = svc._ol_fake.storage_addition("/__pan__/gdrive")
    assert add4["refresh_token"] == "rt-gdrive-1234567890"


def test_oauth_local_callback_exchanges_code(monkeypatch):
    import http.server
    import json
    import threading
    import time
    import urllib.parse
    import urllib.request

    from gg_agent.m1_downloader import oauth_login as ol

    class Provider(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            assert q["code_challenge"][0]
            assert q["code_challenge_method"][0] == "S256"
            loc = (
                q["redirect_uri"][0]
                + "?"
                + urllib.parse.urlencode({"code": "CODE123", "state": q["state"][0]})
            )
            self.send_response(302)
            self.send_header("Location", loc)
            self.end_headers()

        def do_POST(self):
            n = int(self.headers.get("Content-Length", "0"))
            data = urllib.parse.parse_qs(self.rfile.read(n).decode())
            assert data["code"][0] == "CODE123"
            assert data["code_verifier"][0]
            assert data["redirect_uri"][0].startswith("http://127.0.0.1:")
            out = json.dumps({"refresh_token": "rt-oauth-test"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    monkeypatch.setitem(
        ol.OAUTH_SPECS,
        "_mock",
        {
            "label": "m",
            "hint": "h",
            "authorize": base + "/authorize",
            "token": base + "/token",
            "scope": "x",
            "extra_auth": {},
            "needs_secret": False,
            "client_help": "",
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def fake_open(url):
        with contextlib.suppress(Exception):
            opener.open(url, timeout=5).read()

    monkeypatch.setattr(ol.webbrowser, "open", fake_open)
    got = {}

    def apply(prov, cred):
        got.update(cred)
        return {"loggedIn": True, "nickname": "oauth-user"}

    sess = ol.OAuthLoginSession("_mock", apply, "cid-123")
    sess.start()
    snap = {}
    for _ in range(60):
        time.sleep(0.15)
        snap = sess.snapshot()
        if snap["state"] in ("confirmed", "failed", "expired"):
            break
    srv.shutdown()
    assert snap["state"] == "confirmed", snap
    assert got["refresh_token"] == "rt-oauth-test"
    assert sess.redirect_uri.startswith("http://127.0.0.1:")

    # 没填 Client ID 直接报错
    with pytest.raises(ol.OAuthLoginError):
        ol.OAuthLoginSession("_mock", apply, "")


def test_oauth_local_callback_rejects_bad_state_and_duplicate(monkeypatch):
    """本地回调须防 state 伪造与并发重放：首个合法回调生效，重复回调不覆盖。"""
    import http.server
    import json
    import threading
    import time
    import urllib.parse
    import urllib.request

    from gg_agent.m1_downloader import oauth_login as ol

    posted = []

    class Provider(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            loc = (
                q["redirect_uri"][0]
                + "?"
                + urllib.parse.urlencode({"code": "CODE_OK", "state": q["state"][0]})
            )
            self.send_response(302)
            self.send_header("Location", loc)
            self.end_headers()

        def do_POST(self):
            n = int(self.headers.get("Content-Length", "0"))
            data = urllib.parse.parse_qs(self.rfile.read(n).decode())
            posted.append(data["code"][0])
            out = json.dumps({"refresh_token": "rt-secure"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    monkeypatch.setitem(
        ol.OAUTH_SPECS,
        "_mock2",
        {
            "label": "m",
            "hint": "h",
            "authorize": base + "/authorize",
            "token": base + "/token",
            "scope": "x",
            "extra_auth": {},
            "needs_secret": False,
            "client_help": "",
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: N802
            return None

    auth_opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    auth_urls = []

    def fake_open(url):
        auth_urls.append(url)
        with contextlib.suppress(Exception):
            auth_opener.open(url, timeout=5).read()

    monkeypatch.setattr(ol.webbrowser, "open", fake_open)
    got = {}
    sess = ol.OAuthLoginSession(
        "_mock2", lambda p, c: (got.update(c), {"loggedIn": True})[1], "cid"
    )
    sess.start()
    for _ in range(60):
        if auth_urls:
            break
        time.sleep(0.05)
    assert auth_urls
    st = urllib.parse.parse_qs(urllib.parse.urlparse(auth_urls[0]).query)["state"][0]
    cb = sess.redirect_uri
    with opener.open(cb + "?code=EVIL&state=forged", timeout=5) as r:
        assert "未完成" in r.read().decode()
        assert r.headers.get("Cache-Control") == "no-store"
    ok_url = cb + "?" + urllib.parse.urlencode({"code": "CODE_OK", "state": st})
    dup_url = cb + "?" + urllib.parse.urlencode({"code": "CODE_DUP", "state": st})
    with opener.open(ok_url, timeout=5) as r:
        assert "授权完成" in r.read().decode()
    with opener.open(dup_url, timeout=5) as r:
        assert "未完成" in r.read().decode()
    snap = {}
    for _ in range(60):
        snap = sess.snapshot()
        if snap["state"] in ("confirmed", "failed", "expired"):
            break
        time.sleep(0.05)
    srv.shutdown()
    assert snap["state"] == "confirmed", snap
    assert posted == ["CODE_OK"]
    assert got["refresh_token"] == "rt-secure"


def test_oauth_cdp_intercept_passes_through_non_callback_requests(monkeypatch):
    """CDP 拦截只截 OAuth 回调；授权页自己的 /requests 必须放行。"""
    from gg_agent.m1_downloader import web_login as wl

    calls = []
    got = {}

    class FakeCDP:
        def __init__(self, ws_url, timeout=10.0):
            self.events = []
            self._step = 0

        def call(self, method, params=None, timeout=10.0):
            calls.append((method, params or {}))
            if method == "Runtime.evaluate":
                self._step += 1
                if self._step == 1:
                    self.events.append(
                        {
                            "method": "Fetch.requestPaused",
                            "params": {
                                "requestId": "req-req",
                                "request": {
                                    "url": "https://api.oplist.org/googleui/requests?server_use=true"
                                },
                            },
                        }
                    )
                elif self._step == 2:
                    self.events.append(
                        {
                            "method": "Fetch.requestPaused",
                            "params": {
                                "requestId": "req-cb",
                                "request": {
                                    "url": "https://api.oplist.org/googleui/callback?code=CODE_OK"
                                },
                            },
                        }
                    )
            return {}

        def drain_events(self):
            out, self.events = self.events, []
            return out

        def close(self):
            pass

    monkeypatch.setattr(wl, "_pick_page_ws", lambda port, urls: "ws://127.0.0.1:1/page")
    monkeypatch.setattr(wl, "_CDP", FakeCDP)
    monkeypatch.setattr(wl, "_eval_on_all_pages", lambda port, js: [])
    monkeypatch.setattr(
        wl, "_oauth_exchange_code", lambda p, d, c: (got.update({"code": c}), ("rt-ok", ""))[1]
    )
    sess = wl.WebLoginSession("gdrive", lambda p, c: {"loggedIn": True})
    sess._run_oauth_tool(12345, direct=True)
    assert sess.snapshot()["state"] == "confirmed"
    assert got["code"] == "CODE_OK"
    continued = [p for m, p in calls if m == "Fetch.continueRequest"]
    fulfilled = [p for m, p in calls if m == "Fetch.fulfillRequest"]
    assert [p["requestId"] for p in continued] == ["req-req"]
    assert [p["requestId"] for p in fulfilled] == ["req-cb"]
    assert any(h.get("name") == "Cache-Control" for h in fulfilled[0]["responseHeaders"])


def test_tg_proxy_retry_after_cooldown(svc, monkeypatch):
    from gg_agent import pan_service

    probes = []

    def fake_detect(timeout=1.5):
        probes.append(1)
        return "http://127.0.0.1:7897" if len(probes) >= 2 else ""

    monkeypatch.setattr(pan_service, "detect_tg_proxy", fake_detect)
    assert svc.tg({"action": "status"})["proxy"] == ""
    assert svc.tg({"action": "status"})["proxy"] == "" and len(probes) == 1
    # 冷却期过后允许重新发现用户中途开启的代理
    svc._tg_proxy_last_probe -= pan_service.TG_PROXY_RETRY_COOLDOWN + 1
    assert svc.tg({"action": "status"})["proxy"] == "http://127.0.0.1:7897"
    assert svc._eng.tg_proxy == "http://127.0.0.1:7897" and len(probes) == 2
    # 手动设为直连时尊重用户选择，冷却期内不自动覆盖
    svc.tg({"action": "config", "proxy": ""})
    assert svc.tg({"action": "status"})["proxy"] == "" and len(probes) == 2


def test_tg_open_closes_previous_session_and_logout(svc, monkeypatch):
    from gg_agent import pan_service

    monkeypatch.setattr(pan_service, "detect_tg_proxy", lambda timeout=1.5: "")
    first = svc.tg({"action": "open", "url": "https://t.me/c/1/2"})
    second = svc.tg({"action": "open", "url": "https://t.me/c/1/3"})
    assert first["opened"]["sessionId"] == "tgs-1"
    assert second["opened"]["sessionId"] == "tgs-2"
    assert svc._eng.tg_closed == ["tgs-1"]
    svc.tg({"action": "logout"})
    assert svc._eng.tg_closed == ["tgs-1", "tgs-2"]
    assert svc._eng.tg_logged_out is True


def test_download_openlist_batch_normalizes_refreshed_url(svc, monkeypatch, tmp_path):
    import urllib.error

    from gg_agent.m1_downloader import fallback

    svc.ws_root = tmp_path / "ws"
    urls = []

    class FakeOL:
        base_url = "http://127.0.0.1:15244"

        def get(self, full):
            return {"raw_url": "http://127.0.0.1:15244/dl/expired", "name": "game.zip"}

        def raw_url(self, full):
            return "/dl/fresh-token"

    monkeypatch.setattr(svc.ol, "client", lambda: FakeOL())

    def fake_download(url, dest, on_progress=None, should_cancel=None):
        urls.append(url)
        if len(urls) == 1:
            raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, None)
        dest.write_bytes(b"ok")
        return dest

    monkeypatch.setattr(fallback, "direct_download", fake_download)
    paths = svc.download_openlist_batch("/__pan_share__/s", ["game.zip"], "share")
    assert urls == [
        "http://127.0.0.1:15244/dl/expired",
        "http://127.0.0.1:15244/dl/fresh-token",
    ]
    assert paths[0].read_bytes() == b"ok"


def test_web_login_terminal_result_survives_overlapping_polls(svc):
    """前端重叠轮询时，已确认的终态必须可重复读取，不能因会话被弹出而报 404。"""
    from gg_agent import pan_service

    class FakeSession:
        def __init__(self, provider, state="waiting"):
            self.provider = provider
            self._state = state
            self.cancelled = False

        def snapshot(self):
            return {
                "session": "sid",
                "provider": self.provider,
                "state": self._state,
                "message": "done" if self._state == "confirmed" else "wait",
                "account": {"loggedIn": True} if self._state == "confirmed" else {},
            }

        def cancel(self):
            self.cancelled = True
            self._state = "cancelled"

    sess = FakeSession("baidu")
    with svc._lock:
        svc._web_logins["s1"] = sess
    assert svc.web_login_poll("s1")["state"] == "waiting"
    sess._state = "confirmed"
    assert svc.web_login_poll("s1")["state"] == "confirmed"
    assert "s1" not in svc._web_logins
    # 迟到的并发轮询仍拿到同一终态，不会被误判成会话过期
    assert svc.web_login_poll("s1")["state"] == "confirmed"
    assert svc.web_login_poll("s1")["account"] == {"loggedIn": True}
    with pytest.raises(PanServiceError) as ei:
        svc.web_login_poll("never-existed")
    assert ei.value.code == "web_login_expired"
    # 取消后清除缓存结果
    svc.web_login_cancel("s1")
    with pytest.raises(PanServiceError):
        svc.web_login_poll("s1")
    # 终态缓存按 TTL 过期并限制数量
    svc._cache_web_login_result("old", {"state": "confirmed"})
    svc._web_login_results["old"]["at"] -= pan_service.WEB_LOGIN_RESULT_TTL + 1
    svc._cleanup_web_logins()
    assert "old" not in svc._web_login_results


def test_web_login_start_cancels_previous_session_for_same_provider(svc, monkeypatch):
    """重复发起同一网盘的网页登录时，先收掉上一个浏览器会话。"""
    from gg_agent.m1_downloader import web_login as wl

    cancelled = []
    fake_sessions = []

    class FakeWebLoginSession:
        def __init__(self, provider, apply_cb, start_url=""):
            self.id = f"sid-{len(fake_sessions) + 1}"
            self.provider = provider
            self.state = "waiting"
            fake_sessions.append(self)

        def snapshot(self):
            return {"session": self.id, "provider": self.provider, "state": self.state}

        def start(self):
            pass

        def cancel(self):
            cancelled.append(self.id)
            self.state = "cancelled"

    monkeypatch.setattr(wl, "WebLoginSession", FakeWebLoginSession)
    monkeypatch.setattr(wl, "_oauth_authorize_url", lambda p, d: "")
    first = svc.web_login_start("uc")
    second = svc.web_login_start("uc")
    assert first["session"] == "sid-1" and second["session"] == "sid-2"
    assert cancelled == ["sid-1"]
    assert list(svc._web_logins) == ["sid-2"]


def test_accounts_refresh_is_parallel_and_isolates_engine_errors(svc):
    """刷新多个已登录引擎账号时并发执行，单家失败不影响其余网盘。"""
    import threading
    import time

    svc._eng.accounts_store = {
        p: {
            "provider": p,
            "loggedIn": True,
            "expired": False,
            "checked": True,
            "nickname": p,
        }
        for p in ("baidu", "quark", "pan123", "pikpak")
    }
    reached = threading.Barrier(4, timeout=3)
    original = svc._eng.refresh_account

    def refresh(provider, force=False):
        reached.wait()  # 串行实现必然超时，并发实现四家同时到达
        if provider == "quark":
            raise RuntimeError("quark 风控")
        time.sleep(0.01)
        return {"provider": provider, "loggedIn": True, "expired": False, "checked": True}

    svc._eng.refresh_account = refresh
    try:
        accs = {a["provider"]: a for a in svc.accounts(True, refresh=True)["accounts"]}
    finally:
        svc._eng.refresh_account = original
    assert accs["baidu"]["loggedIn"] is True
    assert accs["quark"]["loggedIn"] is True and "风控" in accs["quark"]["note"]
    assert accs["pan123"]["checked"] is True
    assert accs["pikpak"]["checked"] is True


def test_detect_tg_proxy_probes_candidates_concurrently(monkeypatch):
    """代理候选全不可用时，探测延迟应收敛到单次超时而不是逐端口累加。"""
    import time
    import urllib.error
    import urllib.request

    from gg_agent import pan_service

    cands = [f"http://127.0.0.1:{p}" for p in (7897, 7890, 10809, 2080, 7891, 8888, 33210, 1080)]
    monkeypatch.setattr(pan_service, "_tg_proxy_candidates", lambda: cands)

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class FakeOpener:
        def __init__(self, proxy):
            self.proxy = proxy

        def open(self, req, timeout=1.5):
            if self.proxy == cands[3]:
                return FakeResp()
            time.sleep(0.15)
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)

    monkeypatch.setattr(urllib.request, "build_opener", lambda ph: FakeOpener(ph.proxies["https"]))
    t0 = time.monotonic()
    got = pan_service.detect_tg_proxy(timeout=0.2)
    elapsed = time.monotonic() - t0
    assert got == cands[3]
    assert elapsed < 0.35, f"探测仍是串行的：{elapsed:.2f}s"


def test_oauth_callback_port_bound_at_construction_and_cancel_is_final(monkeypatch):
    """并发创建 OAuth 会话时端口不互相顶掉；取消后的会话不能被迟到回调翻成成功。"""
    import urllib.request

    from gg_agent.m1_downloader import oauth_login as ol

    monkeypatch.setitem(
        ol.OAUTH_SPECS,
        "_mock",
        {
            "label": "m",
            "hint": "h",
            "authorize": "https://example.invalid/authorize",
            "token": "https://example.invalid/token",
            "scope": "x",
            "extra_auth": {},
            "needs_secret": False,
            "client_help": "",
        },
    )
    monkeypatch.setattr(ol.webbrowser, "open", lambda url: None)
    a = ol.OAuthLoginSession("_mock", lambda p, c: {}, "cid")
    b = ol.OAuthLoginSession("_mock", lambda p, c: {}, "cid")
    try:
        assert a.port != b.port
        assert a.redirect_uri != b.redirect_uri
        a.start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(a.redirect_uri + "?code=EVIL&state=bad", timeout=3) as r:
            assert "未完成" in r.read().decode()
        a.cancel()
        a._set("confirmed", "late success", {"loggedIn": True})
        assert a.snapshot()["state"] == "cancelled"
        assert not a._record_callback({"code": "LATE"})
    finally:
        a.cancel()
        b.cancel()
        a._stop_server()
        b._stop_server()


def test_web_login_cancel_is_final_and_cleanup_is_race_safe(monkeypatch):
    """网页登录取消后不能被迟到回填翻回成功；并发清理浏览器进程只执行一次。"""
    import threading
    import time

    from gg_agent.m1_downloader import web_login as wl

    sess = wl.WebLoginSession("uc", lambda p, c: {"loggedIn": True})
    sess.cancel()
    sess._set("confirmed", "迟到的成功", {"loggedIn": True})
    sess._set("failed", "迟到的失败")
    snap = sess.snapshot()
    assert snap["state"] == "cancelled"
    assert snap["account"] == {}

    entered = threading.Event()
    release = threading.Event()

    class SlowProc:
        def __init__(self):
            self.rc = None
            self.terminated = 0

        def poll(self):
            return self.rc

        def terminate(self):
            self.terminated += 1
            entered.set()
            release.wait(2)
            self.rc = 0

        def wait(self, timeout=None):
            return self.rc if self.rc is not None else 0

        def kill(self):
            self.rc = -9

    class FakeTmp:
        def __init__(self):
            self.cleaned = 0

        def cleanup(self):
            self.cleaned += 1

    proc = SlowProc()
    tmp = FakeTmp()
    sess._proc = proc
    sess._tmpdir = tmp
    t1 = threading.Thread(target=sess._cleanup)
    t2 = threading.Thread(target=sess._cleanup)
    t1.start()
    assert entered.wait(1)
    t2.start()
    time.sleep(0.1)
    release.set()
    t1.join(2)
    t2.join(2)
    assert proc.terminated == 1
    assert tmp.cleaned == 1
    assert sess._proc is None and sess._tmpdir is None


def test_web_login_start_after_cancel_never_launches_browser(monkeypatch):
    from gg_agent.m1_downloader import web_login as wl

    launched = []
    sess = wl.WebLoginSession("uc", lambda p, c: {})
    monkeypatch.setattr(sess, "_launch", lambda start_url="": launched.append(1) or 1234)
    sess.cancel()
    sess.start()
    if sess._thread.is_alive():
        sess._thread.join(timeout=1)
    assert launched == []


def test_cleanup_sessions_does_not_hold_lock_during_openlist_delete(svc):
    """清理过期分享会话时，OpenList 网络删除不能占着全局锁阻塞登录/轮询。"""
    import threading
    import time

    from gg_agent import pan_service

    entered = threading.Event()
    release = threading.Event()
    deleted = []

    class BlockingOL:
        def delete_storage(self, sid):
            deleted.append(sid)
            entered.set()
            release.wait(3)

    svc.ol = type("Sup", (), {"client": lambda self: BlockingOL()})()
    svc._sessions["stale"] = {
        "route": "openlist",
        "storageId": 7,
        "created_at": time.time() - pan_service.SESSION_TTL - 100,
    }
    svc._sessions["fresh"] = {"route": "engine", "created_at": time.time()}

    t = threading.Thread(target=svc._cleanup_sessions)
    t.start()
    assert entered.wait(1)
    got_lock = threading.Event()

    def take_lock():
        with svc._lock:
            got_lock.set()

    t2 = threading.Thread(target=take_lock)
    t2.start()
    try:
        assert got_lock.wait(0.3), "清理会话持锁执行网络 IO，阻塞了其它会话操作"
    finally:
        release.set()
    t.join(2)
    t2.join(2)
    assert deleted == [7]
    assert "stale" not in svc._sessions and "fresh" in svc._sessions


def test_detect_tg_proxy_returns_on_first_success_without_waiting(monkeypatch):
    """命中可用代理后立刻返回，不被其它慢探测线程拖到 timeout。"""
    import time
    import urllib.error
    import urllib.request

    from gg_agent import pan_service

    cands = [f"http://127.0.0.1:{p}" for p in (7897, 7890, 10809, 2080)]
    monkeypatch.setattr(pan_service, "_tg_proxy_candidates", lambda: cands)

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class FakeOpener:
        def __init__(self, proxy):
            self.proxy = proxy

        def open(self, req, timeout=1.5):
            if self.proxy == cands[0]:
                return FakeResp()
            time.sleep(0.6)
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)

    monkeypatch.setattr(urllib.request, "build_opener", lambda ph: FakeOpener(ph.proxies["https"]))
    t0 = time.monotonic()
    got = pan_service.detect_tg_proxy(timeout=1.0)
    elapsed = time.monotonic() - t0
    assert got == cands[0]
    assert elapsed < 0.25, f"命中代理后仍等待慢探测：{elapsed:.2f}s"


def test_detect_tg_proxy_rejects_proxy_auth_errors(monkeypatch):
    """代理自身 407 认证失败不能当成已连通 Telegram 的可用代理。"""
    import urllib.error
    import urllib.request

    from gg_agent import pan_service

    cands = ["http://127.0.0.1:7897", "http://127.0.0.1:7890"]
    monkeypatch.setattr(pan_service, "_tg_proxy_candidates", lambda: cands)

    class FakeOpener:
        def __init__(self, proxy):
            self.proxy = proxy

        def open(self, req, timeout=1.5):
            raise urllib.error.HTTPError(req.full_url, 407, "Proxy Auth Required", {}, None)

    monkeypatch.setattr(urllib.request, "build_opener", lambda ph: FakeOpener(ph.proxies["https"]))
    assert pan_service.detect_tg_proxy(timeout=0.5) == ""


def test_uc_save_items_reports_only_successful_batches():
    """UC 部分批次失败时，saved 必须只含真正成功的文件，不能按下标从原列表截取。"""
    from gg_agent.m1_downloader import pan_extra

    uc = pan_extra.UCClient("k=v")
    uc.ensure_dir = lambda sub_dir: "did"

    def fake_call(method, path, body=None, params=None):
        if path == "/share/sharepage/save":
            if body["pdir_fid"] == "p1":
                raise pan_extra.ExtraPanError("目标目录不可写")
            return {"task_id": "t-ok"}
        if path == "/task":
            return {"status": 2}
        return {}

    uc._call = fake_call
    items = [
        {"id": "f1", "name": "fail.zip", "pdirFid": "p1", "token": "t1"},
        {"id": "f2", "name": "ok1.zip", "pdirFid": "p2", "token": "t2"},
        {"id": "f3", "name": "ok2.zip", "pdirFid": "p2", "token": "t3"},
    ]
    res = uc.save_items("share1", "stok", items, "/dst")
    assert res["count"] == 2
    assert [x["name"] for x in res["saved"]] == ["ok1.zip", "ok2.zip"]
    assert len(res["errors"]) == 1 and "fail.zip" in res["errors"][0]
