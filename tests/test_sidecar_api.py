"""侧车业务 API：真 HTTP 链路 + 攻击用例 + 真进程加密包全链路。

不直调 SidecarApp 冒充链路：每个用例都过 token、JSON、路由。
真 7z 用例没装工具就 skip（CI 的 Windows runner 自带 7z，会真跑）。
"""

import functools
import hashlib
import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest

from gg_agent import server as server_mod
from gg_agent.server import make_server

TOK = "t" * 24
_DEFAULT = object()
Z = shutil.which("7z") or shutil.which("7zz") or shutil.which("7z.exe")
needs7z = pytest.mark.skipif(not Z, reason="没装 7-Zip，跳过而不是假绿")


class Client:
    def __init__(self, port, token=TOK):
        self.base = f"http://127.0.0.1:{port}"
        self.token = token

    def call(self, method, path, body=None, token=_DEFAULT, raw=None):
        headers = {"Content-Type": "application/json"}
        tok = self.token if token is _DEFAULT else token
        if tok:
            headers["X-GG-Token"] = tok
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        if method == "POST" and data is None:
            data = b"{}"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.call("POST", path, body if body is not None else {}, **kw)

    def wait_job(self, job_id, timeout=60):
        deadline = time.time() + timeout
        while time.time() < deadline:
            code, data = self.get(f"/api/jobs/{job_id}")
            assert code == 200, data
            if data["job"]["status"] in ("done", "failed", "submitted"):
                return data["job"]
            time.sleep(0.05)
        raise AssertionError(f"任务 {job_id} 超时没结束")


@pytest.fixture()
def api(tmp_path):
    srv, _ = make_server(token=TOK, workspace=tmp_path / "ws", pan_cmd=[])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield Client(srv.server_address[1]), tmp_path / "ws"
    srv.shutdown()


def make_zip(path: Path, entries: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return path


def test_token_gate_and_error_shape(api):
    c, _ = api
    for tok in (None, "wrong-" + "x" * 20, ""):
        code, data = c.get("/api/status", token=tok)
        assert code == 401
        assert data["error"]["code"] == "unauthorized" and data["error"]["message"]
    assert c.post("/api/cleanup/execute", {"plan_id": "x"}, token=None)[0] == 401
    assert c.get("/events", token=None)[0] == 401
    code, data = c.get("/api/nope")
    assert code == 404 and data["error"]["code"] == "not_found"
    assert c.get("/api/library/scan")[0] == 405
    code, data = c.call("POST", "/api/extract/plan", raw=b"not json")
    assert code == 400 and data["error"]["code"] == "invalid_json"


def test_business_endpoints_503_without_workspace():
    srv, _ = make_server(token=TOK)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = Client(srv.server_address[1])
        assert c.get("/health")[1]["ok"]
        code, data = c.get("/api/status")
        assert code == 503 and data["error"]["code"] == "workspace_not_configured"
    finally:
        srv.shutdown()


def test_status_is_honest_about_unwired_parts(api):
    c, ws = api
    code, s = c.get("/api/status")
    assert code == 200 and s["workspace"] == str(ws.resolve())
    assert s["capabilities"]["pan_engine"]["configured"] is False
    assert s["capabilities"]["luna_translator"]["configured"] is False
    assert "zip-stdlib" in s["capabilities"]["extract_backends"]
    code, data = c.post("/api/translate/search", {"title": "x"})
    assert code == 501  # 没有资源站源就不假装能搜


@pytest.mark.parametrize(
    "evil",
    [
        "../secret.zip",
        "downloads/../../secret.zip",
        "/etc/passwd",
        "C:\\Windows\\win.ini",
        "games/Game/game.exe",  # 解压只认 downloads/extracted
        ".quarantine/x.zip",
        "downloads",
        "",
        123,
    ],
)
def test_path_traversal_rejected(api, evil):
    c, ws = api
    (ws.parent / "secret.zip").write_bytes(b"x")
    code, data = c.post("/api/extract/plan", {"archive": evil})
    assert code == 422, (evil, data)
    assert data["error"]["code"] in ("path_outside_workspace", "invalid_path")


def test_symlink_and_cleanup_zone_traversal(api, tmp_path):
    c, ws = api
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious.zip").write_bytes(b"x")
    try:
        (ws / "downloads" / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("本机不能建 symlink")
    code, _ = c.post("/api/extract/plan", {"archive": "downloads/link/precious.zip"})
    assert code == 422
    # 清理面钉死在 downloads/extracted：游戏区路径在计划阶段就拒
    game = ws / "games" / "G"
    game.mkdir(parents=True)
    (game / "game.exe").write_bytes(b"MZ")
    code, _ = c.post("/api/cleanup/plan", {"paths": ["games/G/game.exe"]})
    assert code == 422 and (game / "game.exe").exists()
    code, _ = c.post("/api/uninstall/plan", {"game": "games/G/sub"})
    assert code in (404, 422)
    (game / "sub").mkdir()
    assert c.post("/api/uninstall/plan", {"game": "games/G/sub"})[0] == 422  # 不卸载子目录


def test_zip_extract_deploy_scan_engine_cleanup_chain(api):
    c, ws = api
    make_zip(
        ws / "downloads" / "game.zip",
        {
            "game.exe": b"MZ" + b"\0" * 5000,
            "data.xp3": b"XP3" + b"\0" * 100,
            "最新地址发布页.txt": b"ad",
        },
    )
    code, files = c.get("/api/files?zone=downloads")
    assert [f["path"] for f in files["files"]] == ["downloads/game.zip"]

    code, plan = c.post("/api/extract/plan", {"archive": "downloads/game.zip"})
    assert code == 200 and plan["format"] == "zip" and not plan["needs_password"]
    assert plan["dest"] == "extracted/game" and plan["total_bytes"] > 5000

    code, data = c.post(
        "/api/extract/jobs", {"archive": "downloads/game.zip", "deploy_as": "测试游戏"}
    )
    assert code == 202
    job = c.wait_job(data["job"]["id"])
    assert job["status"] == "done", job
    assert job["result"]["deployed"]["path"] == "games/测试游戏"
    assert any(f.endswith("game.exe") for f in job["result"]["files"])

    # 再解同一个包：产物已存在，409 而不是往里叠
    assert c.post("/api/extract/jobs", {"archive": "downloads/game.zip"})[0] == 409

    code, data = c.post("/api/library/scan")
    assert [g["name"] for g in data["games"]] == ["测试游戏"]
    assert c.get("/api/library/games")[1]["games"][0]["exists"]
    storage = c.get("/api/library/storage")[1]
    assert storage["zones"]["games"] > 5000 and storage["games"][0]["name"] == "测试游戏"
    assert any("最新地址" in j["path"] for j in c.get("/api/library/junk")[1]["junk"])

    code, eng = c.post("/api/translate/engine", {"game": "games/测试游戏"})
    assert eng["engine"] == "kirikiri" and eng["launch_available"] is False
    assert eng["unity_xunity"] is None  # 非 Unity 不给 XUnity 计划

    # 清理两步：没确认拿不到 token，错 token 执行不了，对的只能用一次
    code, plan = c.post("/api/cleanup/plan", {"paths": ["downloads/game.zip"]})
    assert plan["items"][0]["path"] == "downloads/game.zip" and plan["total_bytes"] > 0
    assert c.post("/api/cleanup/confirm", {"plan_id": plan["plan_id"]})[0] == 422
    code, conf = c.post("/api/cleanup/confirm", {"plan_id": plan["plan_id"], "confirmed": True})
    tok = conf["confirmation_token"]
    bad = c.post(
        "/api/cleanup/execute", {"plan_id": plan["plan_id"], "confirmation_token": "forged"}
    )
    assert bad[0] == 403 and (ws / "downloads" / "game.zip").exists()
    code, done = c.post(
        "/api/cleanup/execute", {"plan_id": plan["plan_id"], "confirmation_token": tok}
    )
    assert code == 200 and done["restorable"] and len(done["quarantined"]) == 1
    assert not (ws / "downloads" / "game.zip").exists()
    assert list((ws / ".quarantine").rglob("game.zip*"))  # 隔离区里有，零真删
    replay = c.post("/api/cleanup/execute", {"plan_id": plan["plan_id"], "confirmation_token": tok})
    assert replay[0] == 409  # 确认 token 重放不了
    assert (ws / "games" / "测试游戏" / "game.exe").exists()  # 游戏没被清理碰到


def test_extract_plan_surfaces_safety_block(api):
    c, ws = api
    make_zip(ws / "downloads" / "evil.zip", {"../../evil.txt": b"x", "ok.txt": b"y"})
    code, plan = c.post("/api/extract/plan", {"archive": "downloads/evil.zip"})
    assert code == 200 and plan["safety_error"]  # 点执行前就看得见会被拦
    code, data = c.post("/api/extract/jobs", {"archive": "downloads/evil.zip"})
    assert code == 422 and data["error"]["code"] == "safety_blocked"
    assert not (ws.parent / "evil.txt").exists()
    (ws / "downloads" / "mystery.bin").write_bytes(b"\x01\x02" * 10)
    assert c.post("/api/extract/jobs", {"archive": "downloads/mystery.bin"})[0] == 422
    assert c.post("/api/extract/plan", {"archive": "downloads/nope.zip"})[0] == 404


def test_direct_download_task_lifecycle(api, tmp_path):
    c, ws = api
    src = tmp_path / "srv"
    src.mkdir()
    payload = os.urandom(300000)
    (src / "pack.zip").write_bytes(payload)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(src))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/pack.zip"
        code, det = c.post("/api/downloads/detect", {"text": f"链接 {url} 好东西"})
        assert det["direct"] == [url] and det["pan"] == []
        code, data = c.post(
            "/api/downloads",
            {"text": url, "expected_sha256": hashlib.sha256(payload).hexdigest()},
        )
        assert code == 202 and data["job"]["task_id"]
        job = c.wait_job(data["job"]["id"])
        assert job["status"] == "done", job
        assert job["result"]["path"] == "downloads/pack.zip"
        assert (ws / "downloads" / "pack.zip").read_bytes() == payload
        tasks = c.get("/api/downloads")[1]["tasks"]
        assert tasks[0]["status"] == "done" and tasks[0]["dest"] == "downloads/pack.zip"
        # 同名再下不静默覆盖
        job2 = c.wait_job(c.post("/api/downloads", {"text": url})[1]["job"]["id"])
        assert job2["result"]["path"] == "downloads/pack-1.zip"
    finally:
        srv.shutdown()
    assert c.post("/api/downloads", {"text": "没有链接"})[0] == 422
    code, data = c.post("/api/downloads", {"text": "https://pan.quark.cn/s/demo 提取码 ab12"})
    assert code == 501 and data["error"]["code"] == "pan_engine_not_configured"


def test_pan_engine_mock_boundary(tmp_path):
    """配置了引擎命令就真走 PanEngineClient；这里是 mock，真账号待真机。"""
    mock = Path(__file__).parent / "m1_downloader" / "mock_pan_engine.py"
    srv, _ = make_server(token=TOK, workspace=tmp_path / "ws", pan_cmd=[sys.executable, str(mock)])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = Client(srv.server_address[1])
        assert c.get("/api/status")[1]["capabilities"]["pan_engine"]["configured"]
        code, data = c.post(
            "/api/downloads", {"text": "链接 https://pan.quark.cn/s/demo 提取码 ab12"}
        )
        assert code == 202
        job = c.wait_job(data["job"]["id"])
        assert job["status"] == "submitted", job
        assert job["progress"] is None
        # 只是提交给了引擎，API 不说文件已经下好了
        assert job["result"]["state"] == "submitted" and job["result"]["engine_task"] == "t2"
    finally:
        srv.shutdown()


def test_qr_login_progress_comes_from_poll_not_captcha_list(tmp_path, monkeypatch):
    """扫码登录：出码拿 id，进度问 qr/poll。qr/status 回的是验证码挂起列表，
    二维码 id 不在里面；拿它当进度会在第一次轮询就误报登录生效。"""
    mock = Path(__file__).parent / "m1_downloader" / "mock_pan_engine.py"
    monkeypatch.setenv("GG_MOCK_QR_STATES", "waiting,scanned,confirmed")
    srv, _ = make_server(token=TOK, workspace=tmp_path / "ws", pan_cmd=[sys.executable, str(mock)])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = Client(srv.server_address[1])
        code, qr = c.post("/api/downloads/qr/start", {"provider": "baidu"})
        assert code == 200 and qr["id"] == "qr1"
        assert qr["image"].startswith("data:image/png;base64,")
        poll = f"/api/downloads/qr/poll?provider=baidu&qr_id={qr['id']}"
        captchas = c.get("/api/downloads/qr/status")[1]["pending"]
        assert qr["id"] not in [entry["id"] for entry in captchas]
        assert c.get(poll)[1] == {"state": "waiting"}
        assert c.get(poll)[1] == {"state": "scanned"}
        code, done = c.get(poll)
        assert code == 200 and done["state"] == "confirmed" and done["account"]["loggedIn"]
        # 引擎说不认识的码：原样报引擎错误，不当成登录成功
        code, data = c.get("/api/downloads/qr/poll?provider=baidu&qr_id=nope")
        assert code == 502 and data["error"]["code"] == "pan_engine_error"
        assert c.get("/api/downloads/qr/poll?provider=baidu")[0] == 422
        assert c.get("/api/downloads/qr/poll?qr_id=qr1")[0] == 422
    finally:
        srv.shutdown()


def test_qr_endpoints_say_501_without_engine(api):
    c, _ = api
    for path in (
        "/api/downloads/qr/poll?provider=baidu&qr_id=qr1",
        "/api/downloads/qr/status",
    ):
        code, data = c.get(path)
        assert code == 501 and data["error"]["code"] == "pan_engine_not_configured", path


def test_uninstall_saves_gate_and_replay(api):
    c, ws = api
    game = ws / "games" / "G"
    (game / "save").mkdir(parents=True)
    (game / "game.exe").write_bytes(b"MZ" * 100)
    (game / "save" / "s.dat").write_bytes(b"precious")
    c.post("/api/library/scan")

    code, plan = c.post("/api/uninstall/plan", {"game": "games/G"})
    assert plan["blocked_by_saves"] == ["games/G/save"]  # 计划阶段就明示
    tok = c.post("/api/uninstall/confirm", {"plan_id": plan["plan_id"], "confirmed": True})[1][
        "confirmation_token"
    ]
    code, data = c.post(
        "/api/uninstall/execute", {"plan_id": plan["plan_id"], "confirmation_token": tok}
    )
    assert code == 422 and data["error"]["code"] == "uninstall_refused"
    assert (game / "save" / "s.dat").exists()

    shutil.move(str(game / "save"), str(ws / "backups" / "G-save"))  # 用户先安顿存档
    code, plan = c.post("/api/uninstall/plan", {"game": "games/G"})
    assert plan["blocked_by_saves"] == []
    tok = c.post("/api/uninstall/confirm", {"plan_id": plan["plan_id"], "confirmed": True})[1][
        "confirmation_token"
    ]
    assert (
        c.post(
            "/api/uninstall/execute",
            {"plan_id": plan["plan_id"], "confirmation_token": "forged"},
        )[0]
        == 403
    )
    code, done = c.post(
        "/api/uninstall/execute", {"plan_id": plan["plan_id"], "confirmation_token": tok}
    )
    assert code == 200 and done["restorable"] and not game.exists()
    assert list((ws / ".quarantine").rglob("game.exe"))
    assert (ws / "backups" / "G-save" / "s.dat").exists()
    assert c.get("/api/library/games")[1]["games"] == []
    replay = c.post(
        "/api/uninstall/execute", {"plan_id": plan["plan_id"], "confirmation_token": tok}
    )
    assert replay[0] == 409
    assert c.post("/api/uninstall/confirm", {"plan_id": "nope", "confirmed": True})[0] == 404


def test_uninstall_savedata_dir_blocks_without_scan(api):
    # 吉里吉里等引擎的存档目录叫 savedata/savefile，不叫 save；
    # 卸载保护不能只认 save/saves/存档，也不能依赖扫描先把 save_path 记进库。
    c, ws = api
    game = ws / "games" / "K"
    (game / "savedata").mkdir(parents=True)
    (game / "game.exe").write_bytes(b"MZ" * 100)
    (game / "savedata" / "data0.ksd").write_bytes(b"precious")
    code, plan = c.post("/api/uninstall/plan", {"game": "games/K"})
    assert code == 200
    assert plan["blocked_by_saves"] == ["games/K/savedata"]


def test_translate_parse_share_and_ranking(api):
    c, _ = api
    code, data = c.post(
        "/api/translate/parse-share",
        {
            "text": "汉化补丁 https://pan.quark.cn/s/abc 提取码：x1y2",
            "game_version": "v1.0",
            "items": [
                {
                    "name": "旧补丁",
                    "text": "https://pan.baidu.com/s/1",
                    "version": "v0.9",
                    "downloads": 9999,
                },
                {
                    "name": "通关验证版",
                    "text": "https://pan.quark.cn/s/2",
                    "version": "v1.3.1",
                    "verified": True,
                    "downloads": 10,
                },
            ],
        },
    )
    assert code == 200 and data["pwd"] == "x1y2" and len(data["urls"]) == 1
    assert data["resources"][0]["name"] == "通关验证版"  # 验证 > 下载量


def test_sse_slow_client_never_blocks_jobs(api):
    c, ws = api
    # 慢客户端：连上就不读，再灌满它的队列
    req = urllib.request.Request(c.base + "/events", headers={"X-GG-Token": TOK})
    slow = urllib.request.urlopen(req, timeout=10)
    try:
        for i in range(2000):
            server_mod.publish_event("job", {"id": "x", "n": i, "pad": "y" * 500})
        make_zip(ws / "downloads" / "g.zip", {"game.exe": b"MZ"})
        job = c.wait_job(
            c.post("/api/extract/jobs", {"archive": "downloads/g.zip"})[1]["job"]["id"]
        )
        assert job["status"] == "done"  # 发布方和任务都没被慢订阅者堵住
        assert c.get("/api/status")[0] == 200
    finally:
        slow.close()


@needs7z
def test_real_process_encrypted_7z_full_chain(tmp_path):
    """验收链路：真侧车进程 + 真 7z 头部加密包，HTTP 走完解压→扫描→清理。

    侧车用 GG_AGENT_EMIT_TOKEN=1 从 stdout 报端口和 token，这正是
    Tauri spawn 时读的那两行，所以这条也验了 Tauri 的 Python 半边。
    """
    src = tmp_path / "src"
    (src / "data").mkdir(parents=True)
    (src / "game.exe").write_bytes(b"MZ" + os.urandom(60000))
    (src / "arc.xp3").write_bytes(b"XP3" + os.urandom(20000))
    (src / "data" / "日本語.txt").write_text("こんにちは", encoding="utf-8")
    ws = tmp_path / "ws"
    (ws / "downloads").mkdir(parents=True)
    pwd = "s" * 3 + "ecret123"
    subprocess.run(
        [Z, "a", f"-p{pwd}", "-mhe=on", str(ws / "downloads" / "真包.7z"), "."],
        cwd=src,
        check=True,
        capture_output=True,
    )
    env = {
        **os.environ,
        "PYTHONPATH": str(Path(__file__).parent.parent / "src"),
        "GG_AGENT_WORKSPACE": str(ws),
        "GG_AGENT_EMIT_TOKEN": "1",
        "PYTHONIOENCODING": "utf-8",
    }
    env.pop("GG_AGENT_TOKEN", None)
    env.pop("GG_AGENT_PORT", None)
    proc = subprocess.Popen(
        [sys.executable, "-m", "gg_agent.server"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        info = {}
        for _ in range(8):  # 启动行随功能增加，按 key 收集不按行数
            line = proc.stdout.readline().strip()
            assert "=" in line, f"侧车启动输出不对：{line!r}"
            k, v = line.split("=", 1)
            info[k] = v
            if "GG_AGENT_PORT" in info and "GG_AGENT_TOKEN" in info:
                break
        c = Client(int(info["GG_AGENT_PORT"]), token=info["GG_AGENT_TOKEN"])

        # SSE 先连上，整条链路的事件都要能收到
        events = []
        stop = threading.Event()

        def reader():
            req = urllib.request.Request(c.base + "/events", headers={"X-GG-Token": c.token})
            with urllib.request.urlopen(req, timeout=30) as r:
                buf = b""
                while not stop.is_set():
                    chunk = r.read1(4096)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n\n" in buf:
                        frame, buf = buf.split(b"\n\n", 1)
                        if frame.startswith(b"data: "):
                            events.append(json.loads(frame[6:]))

        threading.Thread(target=reader, daemon=True).start()
        time.sleep(0.3)

        code, plan = c.post("/api/extract/plan", {"archive": "downloads/真包.7z"})
        assert code == 200 and plan["needs_password"] and plan["entries"] == []
        assert c.post("/api/extract/jobs", {"archive": "downloads/真包.7z"})[0] == 422
        wrong = c.post("/api/extract/jobs", {"archive": "downloads/真包.7z", "password": "nope"})
        assert wrong[0] == 422 and wrong[1]["error"]["code"] == "password_required"

        code, plan = c.post("/api/extract/plan", {"archive": "downloads/真包.7z", "password": pwd})
        # 装了 py7zr 就走进程内（密码不上命令行），没装才落到 7-Zip
        assert plan["backend"] in ("py7zr", "7zip")
        assert any("game.exe" in e["name"] for e in plan["entries"])

        code, data = c.post(
            "/api/extract/jobs",
            {"archive": "downloads/真包.7z", "password": pwd, "deploy_as": "真游戏"},
        )
        assert code == 202
        job = c.wait_job(data["job"]["id"])
        assert job["status"] == "done", job
        assert (ws / "games" / "真游戏" / "game.exe").stat().st_size == 60002
        assert (ws / "games" / "真游戏" / "data" / "日本語.txt").exists()
        assert pwd not in json.dumps(job)  # 密码不进任务记录

        assert [g["name"] for g in c.post("/api/library/scan")[1]["games"]] == ["真游戏"]
        assert c.post("/api/translate/engine", {"game": "games/真游戏"})[1]["engine"] == "kirikiri"

        # 安全默认：源包不进默认计划，只在 excluded 里回报；显式勾选才含。
        code, plan = c.post("/api/cleanup/plan")
        assert not any(i["path"] == "downloads/真包.7z" for i in plan["items"])
        assert any(i["path"] == "downloads/真包.7z" for i in plan["excluded_source_archives"])
        code, plan = c.post("/api/cleanup/plan", {"paths": ["downloads/真包.7z"]})
        assert any(i["path"] == "downloads/真包.7z" for i in plan["items"])
        tok = c.post("/api/cleanup/confirm", {"plan_id": plan["plan_id"], "confirmed": True})[1][
            "confirmation_token"
        ]
        code, done = c.post(
            "/api/cleanup/execute", {"plan_id": plan["plan_id"], "confirmation_token": tok}
        )
        assert code == 200 and done["quarantined"]
        assert not (ws / "downloads" / "真包.7z").exists()
        assert list((ws / ".quarantine").rglob("真包.7z*"))
        assert (ws / "games" / "真游戏" / "game.exe").exists()
        time.sleep(0.5)
        kinds = {e["kind"] for e in events}
        assert {"job", "extract", "cleanup"} <= kinds, kinds
        assert pwd not in json.dumps(events, ensure_ascii=False)
        stop.set()
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@needs7z
def test_share_text_password_unlocks_encrypted_archive(api, tmp_path):
    """用户只贴分享文案：密码从文案里抽，不用他再手抄一遍。"""
    c, ws = api
    src = tmp_path / "src"
    src.mkdir()
    (src / "game.exe").write_bytes(b"MZ" + os.urandom(20000))
    (ws / "downloads").mkdir(parents=True, exist_ok=True)
    pwd = "vikacg.example"
    subprocess.run(
        [Z, "a", "-bso0", "-y", f"-p{pwd}", "-mhe=on", str(ws / "downloads" / "g.7z"), "."],
        cwd=src, check=True, capture_output=True,
    )  # fmt: skip
    share = f"【资源】链接：https://pan.quark.cn/s/abc 提取码：ab12 解压密码：{pwd} 请勿外传"
    code, plan = c.post("/api/extract/plan", {"archive": "downloads/g.7z", "share_text": share})
    assert code == 200 and plan["needs_password"]
    assert plan["password_hint_sources"] == ["share-text"]
    assert pwd not in json.dumps(plan)  # 只报来源，密码值不过 HTTP
    code, data = c.post("/api/extract/jobs", {"archive": "downloads/g.7z", "share_text": share})
    assert code == 202, data
    job = c.wait_job(data["job"]["id"])
    assert job["status"] == "done", job
    assert job["result"]["password_source"] == "share-text"
    assert (ws / "extracted" / "g" / "game.exe").exists()
    assert pwd not in json.dumps(job)


def test_picture_archive_plan_and_plain_exe(api):
    c, ws = api
    (ws / "downloads").mkdir(parents=True, exist_ok=True)
    inner = make_zip(ws / "downloads" / "tmp.zip", {"game.exe": b"MZ" + b"\x00" * 500})
    (ws / "downloads" / "cover.jpg").write_bytes(b"\xff\xd8\xff\xe0" + os.urandom(2000)
                                                 + inner.read_bytes())  # fmt: skip
    code, plan = c.post("/api/extract/plan", {"archive": "downloads/cover.jpg"})
    assert code == 200 and plan["format"] == "zip" and plan["container"] == "jpeg"
    stub = bytearray(0x80)
    stub[:2] = b"MZ"
    stub[0x3C:0x40] = (0x80).to_bytes(4, "little")
    (ws / "downloads" / "game.exe").write_bytes(bytes(stub) + b"PE\x00\x00" + os.urandom(4000))
    code, plan = c.post("/api/extract/plan", {"archive": "downloads/game.exe"})
    assert plan["format"] == "pe" and "普通可执行文件" in plan["degraded"]


def test_corrupt_archive_diagnosis_and_opt_in_recovery(api):
    """损坏包默认拒绝并说清怎么回事，明确 recover 才逐文件救援。"""
    c, ws = api
    (ws / "downloads").mkdir(parents=True, exist_ok=True)
    good = make_zip(
        ws / "downloads" / "tmp.zip",
        {"a.txt": b"a" * 20000, "b.bin": os.urandom(30000), "game.exe": os.urandom(30000)},
    )
    data = good.read_bytes()
    (ws / "downloads" / "broken.zip").write_bytes(data[: len(data) * 2 // 3])
    code, plan = c.post("/api/extract/plan", {"archive": "downloads/broken.zip"})
    assert code == 200 and plan["diagnosis"]["code"] == "archive_corrupt", plan
    assert plan["diagnosis"]["recoverable"] is True and plan["diagnosis"]["suggestion"]
    code, data = c.post("/api/extract/jobs", {"archive": "downloads/broken.zip"})
    assert code == 422 and data["error"]["code"] == "archive_corrupt"
    assert data["error"]["details"]["diagnosis"]["detail"]  # 后端原文留着
    code, data = c.post("/api/extract/jobs", {"archive": "downloads/broken.zip", "recover": True})
    assert code == 202, data
    job = c.wait_job(data["job"]["id"])
    assert job["status"] == "done", job
    details = job["result"]["details"]
    assert details and details[0]["recovery"]["recovered"]
    assert any("救援" in r for r in job["result"]["reports"])  # 不冒充完整解压
    assert (ws / "extracted" / "broken" / "a.txt").exists()


def test_volume_repair_plan_confirm_and_stale(api):
    """网盘改名的分卷：计划里给修复清单，确认了才改，过期计划 409。"""
    c, ws = api
    down = ws / "downloads"
    down.mkdir(parents=True, exist_ok=True)
    data = make_zip(ws / "tmp.zip", {"game.exe": os.urandom(60000), "a.txt": b"hi"}).read_bytes()
    third = len(data) // 3
    (down / "g.001").write_bytes(data[:third])
    (down / "g.002 (1)").write_bytes(data[third : 2 * third])  # 浏览器重名下载
    (down / "g.003").write_bytes(data[2 * third :])
    code, plan = c.post("/api/extract/plan", {"archive": "downloads/g.001"})
    assert code == 200 and plan["volumes"]["missing"] == [2], plan
    repair = plan["volume_repair"]
    assert [(r["from"], r["to"]) for r in repair["renames"]] == [("g.002 (1)", "g.002")]
    assert (down / "g.002 (1)").exists()  # 计划不改文件
    code, data = c.post(
        "/api/extract/volumes/repair",
        {"archive": "downloads/g.001", "renames": [{"from": "g.002 (1)", "to": "g.999"}]},
    )
    assert code == 409 and data["error"]["code"] == "repair_plan_stale"
    code, data = c.post(
        "/api/extract/volumes/repair", {"archive": "downloads/g.001", "renames": repair["renames"]}
    )
    assert code == 200, data
    assert (down / "g.002").exists() and data["plan"]["format"] == "zip"
    code, data = c.post("/api/extract/jobs", {"archive": "downloads/g.001"})
    assert code == 202, data
    job = c.wait_job(data["job"]["id"])
    assert job["status"] == "done" and (ws / "extracted" / "g" / "game.exe").exists()


def test_volume_hash_verify_job_names_bad_volume(api):
    """逐卷校验点名走真 HTTP 任务链路：翻一卷字节，只点名那一卷。"""
    c, ws = api
    down = ws / "downloads"
    down.mkdir(parents=True, exist_ok=True)
    chunks = [os.urandom(50_000) for _ in range(3)]
    names = ["中文游戏.part1.rar", "中文游戏.part2.rar", "中文游戏.part3.rar"]
    for name, chunk in zip(names, chunks, strict=True):
        (down / name).write_bytes(chunk)
    checklist = "\n".join(
        f"{hashlib.md5(chunk, usedforsecurity=False).hexdigest()}  {name}"
        for name, chunk in zip(names, chunks, strict=True)
    )
    bad = bytearray(chunks[1])
    bad[123] ^= 0xFF
    (down / names[1]).write_bytes(bytes(bad))

    code, data = c.post(
        "/api/extract/volumes/verify",
        {"archive": f"downloads/{names[0]}", "checklist": checklist},
    )
    assert code == 202, data
    job = c.wait_job(data["job"]["id"])
    assert job["status"] == "done", job
    result = job["result"]
    assert result["bad_volumes"] == [names[1]]
    assert result["missing"] == [] and result["extra"] == []
    assert result["diagnosis"]["code"] == "archive_crc_mismatch"

    # 没贴列表：任务照常完成，但明说定位不了，不猜坏卷
    code, data = c.post(
        "/api/extract/volumes/verify", {"archive": f"downloads/{names[0]}", "checklist": ""}
    )
    assert code == 202, data
    job = c.wait_job(data["job"]["id"])
    assert job["result"]["status"] == "no_checklist"
    assert job["result"]["bad_volumes"] == []

    # 路径穿越照旧在进服务层前拒绝
    code, data = c.post(
        "/api/extract/volumes/verify", {"archive": "../outside.part1.rar", "checklist": checklist}
    )
    assert code == 422, data


def test_windows_names_in_plan(api):
    c, ws = api
    (ws / "downloads").mkdir(parents=True, exist_ok=True)
    make_zip(ws / "downloads" / "g.zip", {"标题:副标题?.txt": "x", "CON.txt": "y"})
    code, plan = c.post("/api/extract/plan", {"archive": "downloads/g.zip"})
    assert code == 200 and not plan["safety_error"]
    assert {e["mapped_name"] for e in plan["entries"]} == {"标题：副标题？.txt", "CON_.txt"}
    assert plan["name_changes"]


def test_server_binds_loopback_without_reverse_dns(tmp_path):
    """server_name 是绑定的 IP 本身：启动不做反向解析。

    标准库 server_bind 的 getfqdn 在 DNS 劣化/被污染的机器上能卡 30 秒
    以上，侧车冷启动跟着挂（#40 打包项的冷启动秒数也受它影响）。
    谁把 server_bind 改回标准库行为，这条就红。
    """
    srv, _ = make_server(token=TOK, workspace=tmp_path / "ws", pan_cmd=[])
    try:
        assert srv.server_name == "127.0.0.1"
        assert isinstance(srv.server_port, int) and srv.server_port > 0
    finally:
        srv.server_close()
