"""社区密码库：查、传、回报，以及默认不联网。

假的社区库是本机一个真 HTTP 服务，记下每个请求；压缩包用 7-Zip 造真加密
zip，不 mock 解压。这里盯四件事：开关没开就一个请求都不发；发出去的只有
指纹哈希和密码，任务结果、任务记录、错误消息里没有密码明文；只上传刚刚
解开过包的密码；库里给的候选全试错时要把「不能用」报回去。
"""

import hashlib
import json
import secrets
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from gg_agent.agent.tools import Workspace
from gg_agent.core import db
from gg_agent.core.crypto import FakeCrypto
from gg_agent.m2_extractor import community_pwd
from gg_agent.m2_extractor import passwords as pwd_module
from gg_agent.m2_extractor.passwords import PasswordVault
from gg_agent.server import ApiError, SidecarApp, make_server
from tests.test_quarantine_api import TOK, Client

SEVENZ = shutil.which("7z") or shutil.which("7za") or shutil.which("7zz")
needs_7z = pytest.mark.skipif(not SEVENZ, reason="没装 7-Zip，造不出加密包，跳过而不是假绿")

REL = "downloads/demo.zip"


def make_secret() -> str:
    """每次现生成一个口令，不写死成字面量。"""
    return "pw-" + secrets.token_hex(6)


class FakeLibrary:
    """假的社区密码库：按哈希前缀给一个桶，记下全部请求，状态码可改。

    retry_after：非 200 时带上的 Retry-After（秒）。hang：应答前先睡这么久，
    用来测客户端的超时。
    """

    def __init__(self):
        self.requests: list[tuple[str, str, object]] = []
        self.user_agents: list[str] = []
        self.buckets: dict[str, list[dict]] = {}
        self.status = {"lookup": 200, "upload": 201, "report": 200}
        self.retry_after: int | None = None
        self.hang = 0.0
        self.url = ""
        self.next_id = 1
        self._srv: ThreadingHTTPServer | None = None

    def add(self, h: str, pw: str) -> int:
        entry = {"id": self.next_id, "h": h, "pw": pw}
        self.next_id += 1
        self.buckets.setdefault(h[:4], []).append(entry)
        return entry["id"]

    def start(self) -> str:
        lib = self

        class Handler(BaseHTTPRequestHandler):
            def _reply(self, status, payload):
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                if status != 200 and lib.retry_after is not None:
                    self.send_header("Retry-After", str(lib.retry_after))
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                lib.requests.append(("GET", self.path, None))
                lib.user_agents.append(self.headers.get("User-Agent") or "")
                if lib.hang:
                    time.sleep(lib.hang)
                    return
                if not self.path.startswith("/v1/lookup/"):
                    return self._reply(404, {"error": "not_found"})
                if lib.status["lookup"] != 200:
                    return self._reply(lib.status["lookup"], {"error": "rate_limited"})
                bucket = lib.buckets.get(self.path.rsplit("/", 1)[1], [])
                self._reply(200, {"entries": bucket})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                lib.requests.append(("POST", self.path, json.loads(raw or b"null")))
                lib.user_agents.append(self.headers.get("User-Agent") or "")
                if self.path == "/v1/entries":
                    return self._reply(lib.status["upload"], {"id": 7, "dup": False})
                if self.path == "/v1/report":
                    return self._reply(lib.status["report"], {"ok": True, "counted": True})
                self._reply(404, {"error": "not_found"})

            def log_message(self, *args):
                pass

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}"
        return self.url

    def stop(self) -> None:
        if self._srv is not None:
            self._srv.shutdown()

    def of(self, method: str, prefix: str | None = None) -> list:
        """某类请求的 (路径, 请求体)。"""
        return [
            (path, body)
            for m, path, body in self.requests
            if m == method and (prefix is None or path.startswith(prefix))
        ]


@pytest.fixture()
def lib():
    fake = FakeLibrary()
    fake.start()
    yield fake
    fake.stop()


@pytest.fixture()
def endpoint(lib, monkeypatch):
    """把假社区库配成端点。"""
    monkeypatch.setenv(community_pwd.COMMUNITY_ENV, lib.url)
    return lib


@pytest.fixture()
def ws(tmp_path):
    return Workspace(tmp_path / "ws")


@pytest.fixture(autouse=True)
def isolated_library(tmp_path, monkeypatch):
    """这个文件里的用例一律不许碰真端点。仓库里的 assets/pwd_dict/community.json 指向正式
    服务，测试读到它就会把测试密码传上去（出过一次）。默认把配置路径指到空的临时目录；
    要用社区库的用例自己再要 endpoint，环境变量优先于配置文件。"""
    monkeypatch.delenv(community_pwd.COMMUNITY_ENV, raising=False)
    monkeypatch.setenv(pwd_module.BUILTIN_ENV, str(tmp_path / "no-builtin.json"))
    # 「连不上后的冷静期」是模块级的：上一个用例连不上过，不能让这个用例一上来就跳过查询
    monkeypatch.setattr(community_pwd, "_cooldowns", {})
    # 本机开着代理时 urllib 默认把发往 127.0.0.1 的请求也交给代理，「连不上」会变成代理回的 502。
    # 这里一律直连，用例不依赖开发机的代理。
    for var in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    for var in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(var, "127.0.0.1,localhost")


@pytest.fixture()
def app(ws, tmp_path):
    # 默认没有端点、内置字典为空：要用社区库的用例自己再要 endpoint
    return SidecarApp(ws, pan_cmd=[], builtin_path=tmp_path / "no-builtin.json")


def make_archive(ws, secret: str) -> Path:
    """造一个用 secret 加密的 zip 放进 downloads 区，回它的路径。"""
    stage = ws.root / ".stage"
    stage.mkdir(exist_ok=True)
    payload = stage / "payload.txt"
    payload.write_text("game data", encoding="utf-8")
    archive = ws.root / REL
    archive.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [SEVENZ, "a", "-tzip", f"-p{secret}", str(archive), str(payload)],
        check=True,
        capture_output=True,
    )
    return archive


def wait_done(app, job: dict) -> dict:
    """等一个已经建好的任务跑完。"""
    deadline = time.monotonic() + 60
    while app.job(job["id"])["status"] in ("queued", "running"):
        if time.monotonic() > deadline:
            raise AssertionError("解压任务超时没结束")
        time.sleep(0.05)
    return app.job(job["id"])


def run_job(app, body: dict) -> dict:
    return wait_done(app, app.extract_job(body))


def wait_for(condition, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return bool(condition())


def uploads(lib) -> list:
    return [body for _path, body in lib.of("POST", "/v1/entries")]


def reports(lib) -> list:
    return [body for _path, body in lib.of("POST", "/v1/report")]


def use_fake_module_file(tmp_path, monkeypatch, rel: str) -> Path:
    """把 passwords 模块的 __file__ 指到一棵假目录树上，模拟不同的安装布局。"""
    fake = tmp_path / rel
    fake.parent.mkdir(parents=True, exist_ok=True)
    fake.write_text("", encoding="utf-8")
    monkeypatch.setattr(pwd_module, "__file__", str(fake))
    return fake


# -- 键、端点、内置字典路径 -------------------------------------------------


def test_hash_is_sha256_of_the_md5_hex():
    md5_hex = "ab" * 16
    assert community_pwd.community_hash(md5_hex) == hashlib.sha256(md5_hex.encode()).hexdigest()
    assert len(community_pwd.community_hash(md5_hex)) == 64


def test_archive_hash_reads_the_whole_file(tmp_path):
    blob = tmp_path / "blob.bin"
    blob.write_bytes(b"hello community")
    expected = hashlib.sha256(hashlib.md5(b"hello community").hexdigest().encode()).hexdigest()
    assert community_pwd.archive_hash(blob) == expected


def test_endpoint_from_config_file_then_env(tmp_path, monkeypatch):
    monkeypatch.setenv(pwd_module.BUILTIN_ENV, str(tmp_path / "builtin.json"))
    monkeypatch.delenv(community_pwd.COMMUNITY_ENV, raising=False)
    assert community_pwd.community_endpoint() == ("", "none")
    cfg = tmp_path / "community.json"
    cfg.write_text(json.dumps({"endpoint": "https://pwd.example.org/"}), encoding="utf-8")
    assert community_pwd.community_endpoint() == ("https://pwd.example.org", "config")
    monkeypatch.setenv(community_pwd.COMMUNITY_ENV, " http://127.0.0.1:8787 ")
    assert community_pwd.community_endpoint() == ("http://127.0.0.1:8787", "env")


@pytest.mark.parametrize(
    "bad",
    [
        "http://pwd.example.org",  # 公网 http
        "file:///etc/passwd",
        "https://10.0.0.1",  # 私网字面 IP
        "https://user:pw@pwd.example.org",  # 带账号密码
        "ftp://pwd.example.org",
    ],
)
def test_endpoint_rejects_unsafe_urls(tmp_path, monkeypatch, bad):
    monkeypatch.setenv(pwd_module.BUILTIN_ENV, str(tmp_path / "builtin.json"))
    monkeypatch.delenv(community_pwd.COMMUNITY_ENV, raising=False)
    (tmp_path / "community.json").write_text(json.dumps({"endpoint": bad}), encoding="utf-8")
    assert community_pwd.community_endpoint() == ("", "none")


def test_endpoint_config_shape_is_checked(tmp_path, monkeypatch):
    monkeypatch.setenv(pwd_module.BUILTIN_ENV, str(tmp_path / "builtin.json"))
    monkeypatch.delenv(community_pwd.COMMUNITY_ENV, raising=False)
    cfg = tmp_path / "community.json"
    for bad in ('"https://x"', "[1]", "42", "not json", '{"endpoints": "https://x"}'):
        cfg.write_text(bad, encoding="utf-8")
        assert community_pwd.community_endpoint() == ("", "none")


def test_builtin_path_found_in_frozen_bundle(tmp_path, monkeypatch):
    """发布版布局：--add-data 把字典放在 _internal/assets，模块在 _internal/gg_agent 下。"""
    monkeypatch.delenv(pwd_module.BUILTIN_ENV, raising=False)
    root = tmp_path
    use_fake_module_file(root, monkeypatch, "app/_internal/gg_agent/m2_extractor/passwords.py")
    bundled = root / "app/_internal/assets/pwd_dict/builtin.json"
    bundled.parent.mkdir(parents=True)
    bundled.write_text("{}", encoding="utf-8")
    assert pwd_module.default_builtin_path() == bundled.resolve()


def test_builtin_path_prefers_source_repo_then_package(tmp_path, monkeypatch):
    monkeypatch.delenv(pwd_module.BUILTIN_ENV, raising=False)
    root = tmp_path
    use_fake_module_file(root, monkeypatch, "repo/src/gg_agent/m2_extractor/passwords.py")
    repo = root / "repo/assets/pwd_dict/builtin.json"
    packaged = root / "repo/src/gg_agent/assets/pwd_dict/builtin.json"
    # 先只有包内那份：用它
    packaged.parent.mkdir(parents=True)
    packaged.write_text("{}", encoding="utf-8")
    assert pwd_module.default_builtin_path() == packaged.resolve()
    # 源码仓库里也有了：源码仓库的优先
    repo.parent.mkdir(parents=True)
    repo.write_text("{}", encoding="utf-8")
    assert pwd_module.default_builtin_path() == repo.resolve()


def test_builtin_path_shallow_layout_does_not_crash(tmp_path, monkeypatch):
    monkeypatch.delenv(pwd_module.BUILTIN_ENV, raising=False)
    use_fake_module_file(tmp_path, monkeypatch, "passwords.py")
    missing = pwd_module.default_builtin_path()
    assert missing.name == "builtin.json" and not missing.exists()


def test_builtin_path_env_wins(tmp_path, monkeypatch):
    mine = tmp_path / "mine.json"
    mine.write_text("{}", encoding="utf-8")
    monkeypatch.setenv(pwd_module.BUILTIN_ENV, str(mine))
    assert pwd_module.default_builtin_path() == mine


# -- 客户端模块：查、传、回报 ------------------------------------------------


def test_lookup_sends_only_the_prefix_and_filters_locally(endpoint):
    h = community_pwd.community_hash("00" * 16)
    good, other_file, with_newline = make_secret(), make_secret(), make_secret()
    endpoint.buckets.setdefault(h[:4], []).extend(
        [
            {"id": 1, "h": h, "pw": good},
            {"id": 2, "h": "cd" * 32, "pw": other_file},  # 同一个桶里的别的文件
            {"id": 3, "h": h, "pw": with_newline + "\n" + with_newline},  # 控制字符
            {"id": "x", "h": h, "pw": good},  # 条目号不是整数
            {"id": 4, "h": h},  # 没有密码
        ]
    )
    entries = community_pwd.lookup("00" * 16, endpoint.url)
    assert [(e.id, e.password) for e in entries] == [(1, good)]
    assert endpoint.requests == [("GET", f"/v1/lookup/{h[:4]}", None)]
    # repr 进了日志也不能带密码值
    assert good not in repr(entries)


def test_lookup_caps_candidates(endpoint):
    h = community_pwd.community_hash("00" * 16)
    for i in range(9):
        endpoint.buckets.setdefault(h[:4], []).append({"id": i + 1, "h": h, "pw": make_secret()})
    assert len(community_pwd.lookup("00" * 16, endpoint.url)) == community_pwd.MAX_CANDIDATES


def test_lookup_errors_carry_status_only(endpoint):
    secret = make_secret()
    endpoint.status["lookup"] = 429
    with pytest.raises(community_pwd.CommunityError) as e:
        community_pwd.lookup("00" * 16, endpoint.url)
    assert e.value.detail == "http_429"
    assert secret not in str(e.value)
    # 服务恢复但回了坏数据：缺字段、形状不对都不崩，当成没有候选
    endpoint.status["lookup"] = 200
    endpoint.buckets["0000"] = [{"id": 1}, "junk", None]
    assert community_pwd.lookup("00" * 16, endpoint.url) == []


def test_upload_and_report(endpoint):
    secret = make_secret()
    h = community_pwd.community_hash("00" * 16)
    result = community_pwd.upload("00" * 16, secret, endpoint.url)
    assert (result.entry_id, result.duplicate) == (7, False)
    assert uploads(endpoint) == [{"h": h, "pw": secret}]
    assert community_pwd.report(7, True, endpoint.url) is True
    assert reports(endpoint) == [{"id": 7, "ok": True}]

    endpoint.status["upload"] = 429
    with pytest.raises(community_pwd.CommunityError) as e:
        community_pwd.upload("00" * 16, secret, endpoint.url)
    assert e.value.detail == "http_429" and secret not in str(e.value)
    endpoint.status["report"] = 500
    assert community_pwd.report(7, False, endpoint.url) is False
    # 四个请求都自报家门。Cloudflare 的边缘默认拦 Python 标准库的 UA（403 / 1010）：
    # 线上联调抓出来的，curl 探测是通的，真客户端却上不去。
    assert endpoint.user_agents == [community_pwd.USER_AGENT] * 4
    assert "python-urllib" not in community_pwd.USER_AGENT.lower()


def closed_port() -> int:
    """找一个此刻没人监听的本机端口：绑上、记下号、立刻放开。"""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_rate_limit_is_its_own_error_and_carries_retry_after(endpoint):
    endpoint.status["lookup"] = 429
    endpoint.retry_after = 60
    with pytest.raises(community_pwd.CommunityRateLimited) as e:
        community_pwd.lookup("00" * 16, endpoint.url)
    assert (e.value.detail, e.value.retry_after) == ("http_429", 60)
    # 服务端没说等多久、或者说得不是数：不编一个出来
    endpoint.retry_after = None
    with pytest.raises(community_pwd.CommunityRateLimited) as e:
        community_pwd.lookup("00" * 16, endpoint.url)
    assert e.value.retry_after is None
    # 被限速不是「连不上」：不进冷静期
    assert not community_pwd.in_cooldown(endpoint.url)
    # 上传同样分得清
    endpoint.status["upload"] = 429
    endpoint.retry_after = 3600
    with pytest.raises(community_pwd.CommunityRateLimited) as e:
        community_pwd.upload("00" * 16, make_secret(), endpoint.url)
    assert e.value.retry_after == 3600


def test_retry_after_parsing_rejects_junk():
    parse = community_pwd._retry_after
    assert parse({"Retry-After": "60"}) == 60
    assert parse({"Retry-After": " 60 "}) == 60
    assert parse({}) is None
    assert parse(None) is None
    assert parse({"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}) is None
    assert parse({"Retry-After": "0"}) is None
    assert parse({"Retry-After": "-5"}) is None
    assert parse({"Retry-After": str(community_pwd.MAX_RETRY_AFTER + 1)}) is None


def test_request_timeout_is_at_most_five_seconds():
    """解压请求是同步查完才回「要密码」的：端点连不通时，等多久就是用户干等多久。"""
    assert community_pwd.TIMEOUT_SECONDS <= 5


def test_hanging_endpoint_gives_up_within_the_timeout(endpoint, monkeypatch):
    monkeypatch.setattr(community_pwd, "TIMEOUT_SECONDS", 0.3)
    endpoint.hang = 5
    started = time.monotonic()
    with pytest.raises(community_pwd.CommunityError) as e:
        community_pwd.lookup("00" * 16, endpoint.url)
    assert time.monotonic() - started < 2
    assert e.value.detail == "timeout"
    assert community_pwd.in_cooldown(endpoint.url)


def test_unreachable_endpoint_opens_a_cooldown_per_endpoint(endpoint, monkeypatch):
    """连不上一次，之后一段时间内不再等满一个超时；换一个端点不受影响。"""
    dead = f"http://127.0.0.1:{closed_port()}"
    with pytest.raises(community_pwd.CommunityError) as e:
        community_pwd.lookup("00" * 16, dead)
    assert e.value.detail != "cooldown"
    assert community_pwd.in_cooldown(dead)
    assert not community_pwd.in_cooldown(endpoint.url)
    # 同一个端点再来：立刻回，不发请求
    started = time.monotonic()
    with pytest.raises(community_pwd.CommunityError) as e:
        community_pwd.upload("00" * 16, make_secret(), dead)
    assert e.value.detail == "cooldown"
    assert time.monotonic() - started < 1
    # 另一个端点照常
    assert community_pwd.lookup("00" * 16, endpoint.url) == []
    assert len(endpoint.of("GET")) == 1
    # 冷静期过了就恢复
    monkeypatch.setattr(community_pwd, "_cooldowns", {dead: time.monotonic() - 1})
    assert not community_pwd.in_cooldown(dead)


def test_network_failures_are_described_in_words_not_exception_names():
    """原因词会进任务结果和给人看的消息：不带类名，更不带地址。"""
    name = community_pwd._failure_name
    assert name(TimeoutError("timed out")) == "timeout"
    assert name(urllib.error.URLError(TimeoutError("timed out"))) == "timeout"
    assert (
        name(urllib.error.URLError(ConnectionRefusedError(111, "refused"))) == "connection_refused"
    )
    assert name(ConnectionResetError("reset")) == "connection_reset"
    assert name(urllib.error.URLError(socket.gaierror("no address"))) == "unreachable"
    assert name(urllib.error.URLError(OSError("boom"))) == "unreachable"
    assert name(ValueError("bad url")) == "invalid_request"


# -- 侧车流程 ---------------------------------------------------------------


@needs_7z
def test_builtin_dictionary_works_without_credential_backend(app, ws, monkeypatch):
    """本机没有钥匙串时用户库读不了，但内置字典不依赖它，照样要试。"""
    secret = make_secret()
    archive = make_archive(ws, secret)
    monkeypatch.setattr(app, "_builtin", {"*": [secret]})
    monkeypatch.setattr(app, "_crypto", None)  # 模拟没有凭证后端
    assert app._vault_password(archive, "zip") == (secret, "builtin", [])


@needs_7z
def test_library_off_means_zero_requests(app, ws, endpoint):
    secret = make_secret()
    archive = make_archive(ws, secret)
    endpoint.add(community_pwd.archive_hash(archive), secret)
    with pytest.raises(ApiError) as e:
        run_job(app, {"archive": REL})
    assert e.value.code == "password_required"
    assert endpoint.requests == []
    # 开关没开就没查，不该冒出「社区库查过了」的说法
    assert "community" not in e.value.details


@needs_7z
def test_lookup_hit_unlocks_the_archive_and_reports_hit(app, ws, endpoint):
    secret = make_secret()
    archive = make_archive(ws, secret)
    wrong = endpoint.add(community_pwd.archive_hash(archive), make_secret())
    right = endpoint.add(community_pwd.archive_hash(archive), secret)
    job = run_job(app, {"archive": REL, "pwd_library": True})
    assert job["status"] == "done", job
    assert job["result"]["password_source"] == "community"
    assert job["result"]["password_share"] is None  # 本来就是库里的，不用再传
    h = community_pwd.archive_hash(archive)
    assert endpoint.requests[0] == ("GET", f"/v1/lookup/{h[:4]}", None)
    # 命中之前试过的报「不能用」，命中的报「能用」；命中之后没有条目了
    assert wait_for(lambda: len(reports(endpoint)) == 2)
    assert sorted((b["id"], b["ok"]) for b in reports(endpoint)) == [(wrong, False), (right, True)]
    assert uploads(endpoint) == []
    assert secret not in json.dumps(job, ensure_ascii=False)


@needs_7z
def test_lookup_miss_reports_miss_even_though_extraction_fails(app, ws, endpoint):
    secret = make_secret()
    archive = make_archive(ws, secret)
    wrong = endpoint.add(community_pwd.archive_hash(archive), make_secret())
    with pytest.raises(ApiError) as e:
        run_job(app, {"archive": REL, "pwd_library": True})
    assert e.value.code == "password_required"
    assert e.value.details["community"] == {"lookup": "miss"}  # 查了、没有能用的
    assert wait_for(lambda: reports(endpoint) == [{"id": wrong, "ok": False}])
    assert secret not in str(e.value)


@needs_7z
def test_public_password_is_shared_automatically(ws, endpoint):
    # 即使有可用的凭证后端，自动分享后也不留明文。
    app = SidecarApp(ws, pan_cmd=[], crypto=FakeCrypto(), builtin_path=ws.root / "no-builtin.json")
    secret = make_secret()
    archive = make_archive(ws, secret)
    job = run_job(
        app,
        {"archive": REL, "pwd_library": True, "share_text": f"资源来自某站。解压密码：{secret}"},
    )
    assert job["status"] == "done", job
    assert job["result"]["password_source"] == "share-text"
    assert job["result"]["password_share"] == {
        "kind": "public",
        "shared": True,
        "auto": True,
        "offer": False,
        "reason": None,
    }
    assert job["id"] not in app._pwd_offers
    assert uploads(endpoint) == [{"h": community_pwd.archive_hash(archive), "pw": secret}]
    # 只查了没有？没有：公开口令在文案里就找到了，不查库
    assert endpoint.of("GET") == []
    assert secret not in json.dumps(job, ensure_ascii=False)


@needs_7z
def test_auto_shared_password_is_not_kept_when_the_local_vault_cannot_take_it(
    app, ws, endpoint, monkeypatch
):
    """已经自动分享、本机又存不了密码库：没有哪个按钮再需要这个密码，就不留。"""
    monkeypatch.setattr(app, "_crypto", None)  # 模拟没有凭证后端
    secret = make_secret()
    make_archive(ws, secret)
    job = run_job(app, {"archive": REL, "pwd_library": True, "share_text": f"解压密码：{secret}"})
    assert job["result"]["password_share"] == {
        "kind": "public",
        "shared": True,
        "auto": True,
        "offer": False,
        "reason": None,
    }
    assert uploads(endpoint) == [{"h": community_pwd.archive_hash(ws.root / REL), "pw": secret}]
    assert job["id"] not in app._pwd_offers
    with pytest.raises(ApiError) as e:
        app.remember_job_password(job["id"])
    assert (e.value.status, e.value.code) == (409, "no_offer")


@needs_7z
def test_lookup_rate_limited_says_so_instead_of_not_found(app, ws, endpoint):
    secret = make_secret()
    make_archive(ws, secret)
    endpoint.status["lookup"] = 429
    endpoint.retry_after = 60
    with pytest.raises(ApiError) as e:
        run_job(app, {"archive": REL, "pwd_library": True})
    assert e.value.code == "password_required"
    assert e.value.details["community"] == {"lookup": "rate_limited", "retry_after": 60}
    # 不说「都翻过了」，说清是没查成、多久后再试
    assert "和本机密码库我都翻过" in e.value.message
    assert "社区密码库这次被限速了，没查成；约 60 秒后再点「重试」会再查一次。" in e.value.message
    assert secret not in str(e.value)
    assert reports(endpoint) == []


@needs_7z
def test_lookup_unreachable_says_so_and_gives_up_at_once_the_second_time(
    app, ws, endpoint, monkeypatch
):
    secret = make_secret()
    make_archive(ws, secret)
    endpoint.hang = 5
    monkeypatch.setattr(community_pwd, "TIMEOUT_SECONDS", 0.3)
    started = time.monotonic()
    with pytest.raises(ApiError) as first:
        run_job(app, {"archive": REL, "pwd_library": True})
    assert first.value.code == "password_required"
    assert first.value.details["community"] == {"lookup": "unreachable"}
    assert "社区密码库这次没连上，没查成" in first.value.message
    assert time.monotonic() - started < 5
    # 冷静期里再来一次：不等，也不发请求，照旧说「没查成」
    sent = len(endpoint.requests)
    endpoint.hang = 0
    started = time.monotonic()
    with pytest.raises(ApiError) as second:
        run_job(app, {"archive": REL, "pwd_library": True})
    assert second.value.details["community"] == {"lookup": "unreachable"}
    assert time.monotonic() - started < 5
    assert len(endpoint.requests) == sent


@needs_7z
def test_typed_password_waits_for_its_own_switch(app, ws, endpoint):
    secret = make_secret()
    archive = make_archive(ws, secret)
    job = run_job(app, {"archive": REL, "pwd_library": True, "password": secret})
    assert job["status"] == "done", job
    assert job["result"]["password_share"] == {
        "kind": "typed",
        "shared": False,
        "auto": False,
        "offer": True,
        "reason": "typed_off",
    }
    assert endpoint.requests == []
    # 结果卡片上点「分享密码」
    assert app.share_job_password(job["id"]) == {"shared": True, "entry_id": 7}
    assert uploads(endpoint) == [{"h": community_pwd.archive_hash(archive), "pw": secret}]
    with pytest.raises(ApiError) as e:
        app.share_job_password(job["id"])
    assert (e.value.status, e.value.code) == (409, "already_shared")


@needs_7z
def test_typed_password_shared_when_its_switch_is_on(app, ws, endpoint):
    secret = make_secret()
    archive = make_archive(ws, secret)
    job = run_job(
        app, {"archive": REL, "pwd_library": True, "share_typed_password": True, "password": secret}
    )
    share = job["result"]["password_share"]
    assert (share["kind"], share["shared"], share["auto"], share["reason"]) == (
        "typed",
        True,
        True,
        None,
    )
    assert uploads(endpoint) == [{"h": community_pwd.archive_hash(archive), "pw": secret}]


@needs_7z
def test_library_off_leaves_typed_password_alone(app, ws, endpoint):
    secret = make_secret()
    make_archive(ws, secret)
    job = run_job(app, {"archive": REL, "password": secret})
    assert job["result"]["password_share"]["reason"] == "library_off"
    assert endpoint.requests == []


@needs_7z
def test_password_from_local_dictionary_is_not_shared(app, ws, endpoint):
    secret = make_secret()
    make_archive(ws, secret)
    dict_dir = ws.root / "pwd_dict"
    dict_dir.mkdir()
    (dict_dir / "mine.txt").write_text(f"{secret}\n", encoding="utf-8")
    job = run_job(app, {"archive": REL, "pwd_library": True})
    assert job["status"] == "done", job
    assert job["result"]["password_source"] == "dict"
    assert job["result"]["password_share"] is None
    assert endpoint.requests == []


@needs_7z
def test_no_endpoint_configured(app, ws, monkeypatch):
    secret = make_secret()
    make_archive(ws, secret)
    job = run_job(
        app,
        {"archive": REL, "pwd_library": True, "share_text": f"解压密码：{secret}"},
    )
    assert job["result"]["password_share"]["reason"] == "no_endpoint"
    with pytest.raises(ApiError) as e:
        app.share_job_password(job["id"])
    assert (e.value.status, e.value.code) == (503, "not_configured")


@needs_7z
def test_upload_failure_is_reported_but_extraction_still_succeeded(app, ws, endpoint):
    secret = make_secret()
    make_archive(ws, secret)
    endpoint.status["upload"] = 429
    job = run_job(
        app,
        {"archive": REL, "pwd_library": True, "share_text": f"解压密码：{secret}"},
    )
    assert job["status"] == "done", job
    share = job["result"]["password_share"]
    assert (share["shared"], share["auto"], share["offer"]) == (False, True, True)
    assert share["reason"] == "failed:http_429"


@needs_7z
def test_status_reports_where_the_library_points(app, ws, endpoint):
    status = app.status()["capabilities"]["pwd_library"]
    assert (status["endpoint"], status["source"]) == (endpoint.url, "env")
    assert app.passwords()["pwd_library"]["endpoint"] == endpoint.url


# -- 存进本机密码库 / 短期凭据 ----------------------------------------------


@needs_7z
def test_remember_password_into_local_vault(ws, endpoint):
    app = SidecarApp(ws, pan_cmd=[], crypto=FakeCrypto())
    secret = make_secret()
    make_archive(ws, secret)
    job = run_job(app, {"archive": REL, "password": secret})
    assert app.remember_job_password(job["id"]) == {"entry_id": 1, "site_pattern": "demo"}
    with db.connect(ws.db_path) as conn:
        entries = PasswordVault(conn, FakeCrypto()).entries()
    assert [(e["site_pattern"], e["source"]) for e in entries] == [("demo", "user")]
    with pytest.raises(ApiError) as e:
        app.remember_job_password(job["id"])
    assert (e.value.status, e.value.code) == (409, "already_remembered")


@needs_7z
def test_remember_needs_a_credential_backend(app, ws, endpoint, monkeypatch):
    secret = make_secret()
    make_archive(ws, secret)
    job = run_job(app, {"archive": REL, "password": secret})
    monkeypatch.setattr(app, "_crypto", None)  # 模拟没有凭证后端：拒绝明文保存
    with pytest.raises(ApiError) as e:
        app.remember_job_password(job["id"])
    assert (e.value.status, e.value.code) == (503, "crypto_unavailable")


@needs_7z
def test_offer_expires_and_unknown_job_is_404(app, ws, endpoint):
    secret = make_secret()
    make_archive(ws, secret)
    job = run_job(app, {"archive": REL, "password": secret})
    app._pwd_offers[job["id"]]["expires"] = 0
    for call in (app.share_job_password, app.remember_job_password):
        with pytest.raises(ApiError) as e:
            call(job["id"])
        assert (e.value.status, e.value.code) == (409, "no_offer")
    assert job["id"] not in app._pwd_offers
    with pytest.raises(ApiError) as e:
        app.share_job_password("000000000000")
    assert (e.value.status, e.value.code) == (404, "not_found")


@needs_7z
def test_nothing_to_share_when_no_password_was_used(app, ws, endpoint):
    archive = ws.root / "downloads" / "plain.zip"
    archive.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("readme.txt", "no password here")
    job = run_job(app, {"archive": "downloads/plain.zip", "pwd_library": True})
    assert job["status"] == "done", job
    assert job["result"]["password_share"] is None
    assert app._pwd_offers == {}
    assert endpoint.requests == []


@needs_7z
def test_retry_carries_the_library_switches(app, ws, endpoint):
    secret = make_secret()
    archive = make_archive(ws, secret)
    failed = app._new_job(
        "extract", "demo.zip", params={"archive": REL, "deploy_as": None, "recover": False}
    )
    app._update_job(failed, status="failed", error={"code": "password_required", "message": "x"})
    job = wait_done(
        app,
        app.retry_job(
            failed["id"],
            {"password": secret, "pwd_library": True, "share_typed_password": True},
        ),
    )
    assert job["status"] == "done", job
    assert job["result"]["password_share"]["shared"] is True
    assert uploads(endpoint) == [{"h": community_pwd.archive_hash(archive), "pw": secret}]


@needs_7z
def test_offer_keeps_the_password_only_while_a_button_still_needs_it(ws, endpoint):
    app = SidecarApp(ws, pan_cmd=[], crypto=FakeCrypto(), builtin_path=ws.root / "no-builtin.json")
    secret = make_secret()
    make_archive(ws, secret)
    job = run_job(app, {"archive": REL, "password": secret})
    offer = app._pwd_offers[job["id"]]
    assert offer["password"] == secret
    app.remember_job_password(job["id"])
    assert offer["password"] == secret  # 还能分享，先留着
    app.share_job_password(job["id"])
    assert "password" not in offer  # 分享成功就清掉，不等过期
    # 记录留到过期：重复点答的是「已经做过了」，不是「过期了」
    for call, code in (
        (app.share_job_password, "already_shared"),
        (app.remember_job_password, "already_remembered"),
    ):
        with pytest.raises(ApiError) as e:
            call(job["id"])
        assert (e.value.status, e.value.code) == (409, code)
    assert secret not in json.dumps(job, ensure_ascii=False)


@needs_7z
def test_share_rate_limited_tells_how_long_to_wait(app, ws, endpoint):
    secret = make_secret()
    make_archive(ws, secret)
    job = run_job(app, {"archive": REL, "password": secret})
    endpoint.status["upload"] = 429
    endpoint.retry_after = 120
    with pytest.raises(ApiError) as e:
        app.share_job_password(job["id"])
    assert (e.value.status, e.value.code) == (502, "share_failed")
    assert e.value.message == "社区密码库限速了，约 120 秒后再试"
    # 没分享成，密码还留着，过会儿还能再点
    assert app._pwd_offers[job["id"]]["password"] == secret
    endpoint.status["upload"] = 201
    assert app.share_job_password(job["id"]) == {"shared": True, "entry_id": 7}
    assert "password" not in app._pwd_offers[job["id"]]
    with pytest.raises(ApiError) as expired:
        app.remember_job_password(job["id"])
    assert expired.value.code == "no_offer"


@needs_7z
def test_share_skips_the_request_while_the_endpoint_is_cooling_down(app, ws, endpoint):
    secret = make_secret()
    make_archive(ws, secret)
    job = run_job(app, {"archive": REL, "pwd_library": True, "password": secret})
    community_pwd._cooldowns[community_pwd._cooldown_key(endpoint.url)] = time.monotonic() + 600
    with pytest.raises(ApiError) as e:
        app.share_job_password(job["id"])
    assert (e.value.status, e.value.code) == (503, "cooldown")
    assert "10 分钟" in e.value.message
    assert endpoint.requests == []  # 冷静期里一个请求都不发
    assert app._pwd_offers[job["id"]]["password"] == secret  # 冷静期过了还能再点


@needs_7z
def test_share_failure_words_are_human_not_internal_codes(app, ws, endpoint):
    secret = make_secret()
    make_archive(ws, secret)
    job = run_job(app, {"archive": REL, "pwd_library": True, "password": secret})
    endpoint.status["upload"] = 503
    with pytest.raises(ApiError) as e:
        app.share_job_password(job["id"])
    assert (e.value.status, e.value.code) == (502, "share_failed")
    assert "服务端回了 503" in e.value.message
    assert "http_503" not in e.value.message
    assert len(endpoint.requests) == 1
    # 4xx/5xx 不开冷静期：密码留着，稍后直接再点
    assert app._pwd_offers[job["id"]]["password"] == secret


def test_idle_server_drops_expired_offers(ws):
    srv, _ = make_server(workspace=ws, pan_cmd=[], crypto=FakeCrypto())
    with srv:
        srv.app._pwd_offers["old"] = {"expires": 0, "password": make_secret()}
        srv.app._pwd_offers["fresh"] = {"expires": time.monotonic() + 60}
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            assert wait_for(lambda: "old" not in srv.app._pwd_offers, timeout=3)
            assert "fresh" in srv.app._pwd_offers
        finally:
            srv.shutdown()
            thread.join(timeout=3)


# -- 真 HTTP ----------------------------------------------------------------


@needs_7z
def test_share_and_remember_over_real_http(tmp_path, lib, monkeypatch):
    monkeypatch.setenv(community_pwd.COMMUNITY_ENV, lib.url)
    srv, _ = make_server(
        token=TOK,
        workspace=tmp_path / "ws",
        pan_cmd=[],
        crypto=FakeCrypto(),
        builtin_path=tmp_path / "no-builtin.json",
    )
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    client = Client(srv.server_address[1])
    try:
        ws = Workspace(tmp_path / "ws")
        secret = make_secret()
        make_archive(ws, secret)
        status, payload = client.post("/api/extract/jobs", {"archive": REL, "password": secret})
        assert status == 202, payload
        job_id = payload["job"]["id"]
        assert wait_for(lambda: client.get(f"/api/jobs/{job_id}")[1]["job"]["status"] == "done")
        status, body = client.get(f"/api/jobs/{job_id}")
        assert status == 200
        assert body["job"]["result"]["password_share"]["offer"] is True
        assert secret not in json.dumps(body, ensure_ascii=False)

        status, remembered = client.post(f"/api/jobs/{job_id}/remember-password")
        assert (status, remembered) == (201, {"entry_id": 1, "site_pattern": "demo"})
        status, again = client.post(f"/api/jobs/{job_id}/remember-password")
        assert (status, again["error"]["code"]) == (409, "already_remembered")

        status, shared = client.post(f"/api/jobs/{job_id}/share-password")
        assert (status, shared) == (200, {"shared": True, "entry_id": 7})
        assert uploads(lib) == [{"h": community_pwd.archive_hash(ws.root / REL), "pw": secret}]

        vault = client.get("/api/passwords")[1]
        assert vault["pwd_library"]["endpoint"] == lib.url
        assert vault["pwd_library"]["source"] == "env"
        assert client.get("/api/status")[1]["capabilities"]["pwd_library"]["endpoint"] == lib.url

        # 任务记录落库的部分也没有密码明文
        with db.connect(ws.db_path) as conn:
            rows = conn.execute(
                "SELECT result_json, params_json, error_json, message FROM jobs WHERE id = ?",
                (job_id,),
            ).fetchall()
        assert rows
        assert secret not in json.dumps(rows, ensure_ascii=False, default=str)
    finally:
        srv.shutdown()
