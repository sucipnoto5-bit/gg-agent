"""多工作区切换（issue #60）：真 HTTP + 真 SSE + 真子进程启动恢复。

不直调 SidecarApp 冒充链路：切换、拒绝、最近列表都过 token/JSON/路由；
进行中任务用真慢下载（本地 HTTP 滴流）造，不拿假 job 糊弄；
上次工作区恢复用真 `python -m gg_agent.server` 子进程验。
"""

import http.server
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from gg_agent.server import make_server
from gg_agent.workspaces import default_config_path, non_ascii_segments, path_warnings

TOK = "w" * 24
ZONES = ("downloads", "extracted", "games", "backups")


class Client:
    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"

    def call(self, method, path, body=None):
        headers = {"Content-Type": "application/json", "X-GG-Token": TOK}
        data = json.dumps(body).encode() if body is not None else None
        if method == "POST" and data is None:
            data = b"{}"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def get(self, path):
        return self.call("GET", path)

    def post(self, path, body=None):
        return self.call("POST", path, body if body is not None else {})


class SseReader:
    """真订阅 /events，把事件攒下来等断言。"""

    def __init__(self, port):
        req = urllib.request.Request(f"http://127.0.0.1:{port}/events", headers={"X-GG-Token": TOK})
        self.resp = urllib.request.urlopen(req, timeout=30)
        self.events = []
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self):
        try:
            for raw in self.resp:
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith("data: "):
                    with self._lock:
                        self.events.append(json.loads(line[6:]))
        except (OSError, ValueError):
            pass

    def wait_kind(self, kind, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._lock:
                found = [e for e in self.events if e["kind"] == kind]
            if found:
                return found[-1]
            time.sleep(0.05)
        raise AssertionError(f"等不到 SSE {kind} 事件，收到的是 {self.events}")

    def close(self):
        self.resp.close()


@pytest.fixture()
def api(tmp_path):
    ws1 = tmp_path / "ws-one"
    ws1.mkdir()
    config = tmp_path / "config" / "workspaces.json"
    srv, _ = make_server(
        token=TOK,
        workspace=ws1,
        pan_cmd=[],
        workspace_config=config,
        watch_stable_seconds=0.1,
        watch_interval=0.1,
    )
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield Client(srv.server_address[1]), srv, ws1, config
    srv.shutdown()
    srv.server_close()


def test_list_and_switch_between_two_workspaces(api, tmp_path):
    c, srv, ws1, config = api
    ws2 = tmp_path / "ws-two"
    ws2.mkdir()
    sse = SseReader(srv.server_address[1])
    try:
        code, data = c.get("/api/workspaces")
        assert code == 200, data
        assert data["current"] == str(ws1.resolve())
        assert data["persisted"] is True and data["config_path"] == str(config)
        assert [r["path"] for r in data["recent"]] == [str(ws1.resolve())]
        assert data["recent"][0]["is_current"] is True

        code, data = c.post("/api/workspaces/open", {"path": str(ws2)})
        assert code == 200, data
        assert data["switched"] is True
        assert data["current"] == str(ws2.resolve())
        assert data["previous"] == str(ws1.resolve())
        assert data["warnings"] == []
        # 四区在新工作区真建出来，状态端点也跟着走
        for zone in ZONES:
            assert (ws2 / zone).is_dir(), zone
        assert (ws2 / "gg_agent.db").is_file()
        code, status = c.get("/api/status")
        assert status["workspace"] == str(ws2.resolve())
        # 最近列表倒序、配置落盘 last=ws2
        assert [r["path"] for r in data["recent"]] == [str(ws2.resolve()), str(ws1.resolve())]
        saved = json.loads(config.read_text(encoding="utf-8"))
        assert saved["last"] == str(ws2.resolve())
        assert [r["path"] for r in saved["recent"]] == [
            str(ws2.resolve()),
            str(ws1.resolve()),
        ]
        # SSE workspace 事件真发了
        evt = sse.wait_kind("workspace")
        assert evt["data"]["workspace"] == str(ws2.resolve())
        assert evt["data"]["previous"] == str(ws1.resolve())

        # 切回去：去重且顺序翻转，不产生重复条目
        code, data = c.post("/api/workspaces/open", {"path": str(ws1) + "/"})
        assert code == 200 and data["switched"] is True
        assert [r["path"] for r in data["recent"]] == [str(ws1.resolve()), str(ws2.resolve())]

        # 打开当前工作区是幂等 no-op
        code, data = c.post("/api/workspaces/open", {"path": str(ws1)})
        assert code == 200 and data["switched"] is False
        assert data["current"] == str(ws1.resolve())
    finally:
        sse.close()


def test_open_rejects_bad_paths_and_keeps_current(api, tmp_path):
    c, _srv, ws1, _config = api
    cases = [
        ({"path": str(tmp_path / "no-such-dir")}, 404, "workspace_not_found"),
        ({"path": "relative/ws"}, 422, "invalid_workspace_path"),
        ({"path": ""}, 422, "invalid_workspace_path"),
        ({"path": 123}, 422, "invalid_workspace_path"),
        ({}, 422, "invalid_workspace_path"),
    ]
    a_file = tmp_path / "a-file"
    a_file.write_text("x")
    cases.append(({"path": str(a_file)}, 422, "workspace_not_directory"))
    conflict = tmp_path / "conflict"
    conflict.mkdir()
    # encoding 必须写明：Windows 非中文 locale 默认 cp1252，中文内容
    # 不带 encoding 直接 UnicodeEncodeError（CI 实挂，位置 0-3）。
    (conflict / "downloads").write_text("占位文件", encoding="utf-8")
    cases.append(({"path": str(conflict)}, 422, "workspace_zone_conflict"))
    for body, want_code, want_err in cases:
        code, data = c.post("/api/workspaces/open", body)
        assert code == want_code, (body, data)
        assert data["error"]["code"] == want_err, (body, data)
        assert c.get("/api/workspaces")[1]["current"] == str(ws1.resolve())


@pytest.mark.skipif(os.name != "posix", reason="chmod 只读口径只在 POSIX 验，Windows 待真机")
def test_open_rejects_unwritable_dir(api, tmp_path):
    c, _srv, ws1, _config = api
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o555)
    try:
        code, data = c.post("/api/workspaces/open", {"path": str(locked)})
        assert code == 422, data
        assert data["error"]["code"] == "workspace_not_writable"
        assert c.get("/api/workspaces")[1]["current"] == str(ws1.resolve())
        assert not (locked / "downloads").exists()  # 拒绝就是没动它
    finally:
        locked.chmod(0o755)


def test_non_ascii_path_warns_but_opens(api, tmp_path):
    c, _srv, _ws1, _config = api
    ws_cn = tmp_path / "中文工作区"
    ws_cn.mkdir()
    code, data = c.post("/api/workspaces/open", {"path": str(ws_cn)})
    assert code == 200, data
    assert data["switched"] is True
    assert len(data["warnings"]) == 1
    warning = data["warnings"][0]
    # 与 #41 体检同口径：id/严重度/段落判法一致
    assert warning["id"] == "path_non_ascii" and warning["severity"] == "warning"
    assert "中文工作区" in warning["evidence"]["segments"]
    assert "非英文段落" in warning["message"]
    for zone in ZONES:
        assert (ws_cn / zone).is_dir()


def test_non_ascii_segments_match_prelaunch_caliber():
    # prelaunch._path_checks 的判法：切段、去盘符、ord>127
    assert non_ascii_segments(r"D:\中文\game-name") == ["中文"]
    assert non_ascii_segments("/home/用户/GG-Agent") == ["用户"]
    assert non_ascii_segments(r"D:\Games\gg-agent") == []
    assert path_warnings("/tmp/plain") == []


class SlowHandler(http.server.BaseHTTPRequestHandler):
    release = threading.Event()

    def log_message(self, *a):
        pass

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Length", "4096")
        self.end_headers()

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "4096")
        self.end_headers()
        self.wfile.write(b"x" * 1024)
        self.wfile.flush()
        SlowHandler.release.wait(timeout=30)  # 滴流卡住，任务保持 running
        self.wfile.write(b"x" * 3072)
        self.wfile.flush()


def test_switch_refused_while_job_running(api, tmp_path):
    c, _srv, ws1, _config = api
    ws2 = tmp_path / "ws-two"
    ws2.mkdir()
    SlowHandler.release.clear()
    slow = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
    threading.Thread(target=slow.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{slow.server_address[1]}/slow-pack.zip"
        code, data = c.post("/api/downloads", {"text": url})
        assert code == 202, data
        job_id = data["job"]["id"]
        deadline = time.time() + 15
        while time.time() < deadline:
            job = c.get(f"/api/jobs/{job_id}")[1]["job"]
            if job["status"] == "running":
                break
            time.sleep(0.05)
        assert job["status"] == "running", job

        code, data = c.post("/api/workspaces/open", {"path": str(ws2)})
        assert code == 409, data
        assert data["error"]["code"] == "workspace_busy"
        running = data["error"]["details"]["running_jobs"]
        assert [j["id"] for j in running] == [job_id]
        assert running[0]["kind"] == "download" and running[0]["status"] == "running"
        # 没切、没建四区、任务没被打断
        assert c.get("/api/workspaces")[1]["current"] == str(ws1.resolve())
        assert not (ws2 / "downloads").exists()

        SlowHandler.release.set()
        deadline = time.time() + 30
        while time.time() < deadline:
            job = c.get(f"/api/jobs/{job_id}")[1]["job"]
            if job["status"] in ("done", "failed"):
                break
            time.sleep(0.05)
        assert job["status"] == "done", job
        assert (ws1 / "downloads" / "slow-pack.zip").stat().st_size == 4096

        code, data = c.post("/api/workspaces/open", {"path": str(ws2)})
        assert code == 200 and data["switched"] is True, data
    finally:
        SlowHandler.release.set()
        slow.shutdown()


def test_switch_invalidates_old_plans_and_watcher_follows(api, tmp_path):
    c, srv, ws1, _config = api
    ws2 = tmp_path / "ws-two"
    ws2.mkdir()
    junk = ws1 / "downloads" / "junk.tmp"
    junk.write_bytes(b"junk")
    code, plan = c.post("/api/cleanup/plan", {"paths": ["downloads/junk.tmp"]})
    assert code == 200, plan

    code, data = c.post("/api/workspaces/open", {"path": str(ws2)})
    assert code == 200 and data["invalidated_plans"]["cleanup"] == 1, data
    code, data = c.post(
        "/api/cleanup/execute",
        {"plan_id": plan["plan_id"], "confirmation_token": "whatever"},
    )
    assert code == 404 and data["error"]["code"] == "plan_not_found"
    assert junk.exists()  # 旧计划没在新工作区里执行，文件原地不动

    # watcher 跟到新工作区：新 downloads 落稳的包发 watch 事件
    sse = SseReader(srv.server_address[1])
    try:
        (ws2 / "downloads" / "new-pack.zip").write_bytes(b"zip-bytes")
        evt = sse.wait_kind("watch", timeout=15)
        assert evt["data"]["path"] == "downloads/new-pack.zip"
    finally:
        sse.close()


def test_recent_marks_missing_and_corrupt_config_recovers(api, tmp_path):
    c, _srv, ws1, config = api
    ws2 = tmp_path / "ws-two"
    ws2.mkdir()
    assert c.post("/api/workspaces/open", {"path": str(ws2)})[0] == 200
    ws1.rename(tmp_path / "ws-one-moved")  # 模拟旧工作区被挪走
    code, data = c.get("/api/workspaces")
    old = next(r for r in data["recent"] if r["path"] == str(ws1.resolve()))
    assert old["exists"] is False and old["is_current"] is False

    config.write_text("{坏掉的 json", encoding="utf-8")
    srv2, _ = make_server(token=TOK, workspace=ws2, pan_cmd=[], workspace_config=config)
    threading.Thread(target=srv2.serve_forever, daemon=True).start()
    try:
        c2 = Client(srv2.server_address[1])
        code, data = c2.get("/api/workspaces")
        assert code == 200 and data["current"] == str(ws2.resolve()), data
        # 启动 touch 已把坏配置原子覆盖成合法 JSON
        assert json.loads(config.read_text(encoding="utf-8"))["last"] == str(ws2.resolve())
    finally:
        srv2.shutdown()
        srv2.server_close()


def test_config_path_caliber_three_platforms(tmp_path):
    home = tmp_path / "home"
    assert (
        default_config_path(
            platform="win32", env={"APPDATA": r"C:\Users\u\AppData\Roaming"}, home=home
        )
        == Path(r"C:\Users\u\AppData\Roaming") / "gg-agent" / "workspaces.json"
    )
    assert default_config_path(platform="win32", env={}, home=home) == (
        home / "AppData" / "Roaming" / "gg-agent" / "workspaces.json"
    )
    assert default_config_path(platform="darwin", env={}, home=home) == (
        home / "Library" / "Application Support" / "gg-agent" / "workspaces.json"
    )
    assert default_config_path(platform="linux", env={"XDG_CONFIG_HOME": "/xdg"}, home=home) == (
        Path("/xdg") / "gg-agent" / "workspaces.json"
    )
    assert default_config_path(platform="linux", env={}, home=home) == (
        home / ".config" / "gg-agent" / "workspaces.json"
    )
    assert default_config_path(
        platform="linux", env={"GG_AGENT_CONFIG": "/tmp/custom.json"}, home=home
    ) == Path("/tmp/custom.json")


def _run_sidecar(tmp_path, config, extra_env):
    """真起 python -m gg_agent.server，读启动行，查 /api/workspaces 后收掉。"""
    src = Path(__file__).resolve().parents[1] / "src"
    env = {
        **os.environ,
        "PYTHONPATH": str(src),
        "GG_AGENT_CONFIG": str(config),
        "GG_AGENT_EMIT_TOKEN": "1",
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),  # Windows 的 Path.home() 认 USERPROFILE
        # 故意给 cp1252 模拟 Windows 非中文 locale 裸跑侧车：启动握手行
        # 是 utf-8 协议，server 入口须自己 reconfigure，不能指望启动方
        # 设 PYTHONIOENCODING（SOURCE 带中文原因时曾崩在 TOKEN 行前）。
        "PYTHONIOENCODING": "cp1252",
    }
    env.pop("GG_AGENT_WORKSPACE", None)
    env.pop("GG_AGENT_PORT", None)
    env.pop("GG_AGENT_TOKEN", None)
    env.update(extra_env)
    proc = subprocess.Popen(
        [sys.executable, "-m", "gg_agent.server"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",  # 握手行协议口径，与 Tauri 壳读法一致
    )
    try:
        lines = {}
        deadline = time.time() + 30
        while time.time() < deadline and not {"GG_AGENT_PORT", "GG_AGENT_TOKEN"} <= lines.keys():
            line = proc.stdout.readline()
            if not line:
                break
            if "=" in line:
                key, value = line.strip().split("=", 1)
                lines[key] = value
        assert "GG_AGENT_PORT" in lines and "GG_AGENT_TOKEN" in lines, lines
        req = urllib.request.Request(
            f"http://127.0.0.1:{lines['GG_AGENT_PORT']}/api/workspaces",
            headers={"X-GG-Token": lines["GG_AGENT_TOKEN"]},
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.load(r)
        return lines, data
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_sidecar_restores_last_workspace_and_env_wins(tmp_path):
    ws_last = tmp_path / "ws-last"
    ws_last.mkdir()
    ws_env = tmp_path / "ws-env"
    ws_env.mkdir()
    config = tmp_path / "config" / "workspaces.json"
    config.parent.mkdir(parents=True)
    config.write_text(
        json.dumps(
            {
                "version": 1,
                "last": str(ws_last),
                "recent": [{"path": str(ws_last), "last_opened_at": 1}],
            }
        ),
        encoding="utf-8",
    )
    lines, data = _run_sidecar(tmp_path, config, {})
    assert lines["GG_AGENT_WORKSPACE"] == str(ws_last.resolve())
    assert lines["GG_AGENT_WORKSPACE_SOURCE"] == "config"
    assert data["current"] == str(ws_last.resolve()) and data["source"] == "config"

    lines, data = _run_sidecar(tmp_path, config, {"GG_AGENT_WORKSPACE": str(ws_env)})
    assert lines["GG_AGENT_WORKSPACE"] == str(ws_env.resolve())
    assert lines["GG_AGENT_WORKSPACE_SOURCE"] == "env"
    assert data["current"] == str(ws_env.resolve())

    # 配置记的目录没了：退回默认 ~/GG-Agent 并如实报来源，不硬开
    ws_env.rename(tmp_path / "ws-env-moved")
    ws_last.rename(tmp_path / "ws-last-moved")
    lines, data = _run_sidecar(tmp_path, config, {})
    assert lines["GG_AGENT_WORKSPACE_SOURCE"].startswith("config-invalid")
    assert data["current"] == str((tmp_path / "GG-Agent").resolve())
