"""issue #57：任务历史持久化、取消与重试——真 HTTP + 真文件系统。

不拿 mock 冒充链路：下载走本机真 HTTP 服务器（慢速滴流可取消、Range
续传重试），解压走真 zip/真加密包，重启是真关服务器再起一个同工作区
的。两个例外如实标注：解压取消用「放慢的真后端」（逐文件写盘+查取消，
只是加了 sleep，不然小包在取消请求到达前就解完了，测的是竞速不是语义；
调度器逐成员检查另有计数型 should_cancel 的确定性用例），OpenList
上游不在本机，用尊重 should_cancel 的假客户端验侧车接线。
"""

import http.server
import json
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest

from gg_agent.agent.tools import Workspace
from gg_agent.core.cancel import JobCancelled
from gg_agent.m2_extractor.scheduler import Scheduler, ZipBackend
from gg_agent.server import SidecarApp, make_server

TOK = "t" * 24
PWD = "correct-horse-57"


class Client:
    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"

    def call(self, method, path, body=None):
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(body or {}).encode() if method == "POST" else None,
            method=method,
            headers={"X-GG-Token": TOK, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def get(self, path):
        return self.call("GET", path)

    def post(self, path, body=None):
        return self.call("POST", path, body)

    def wait_job(self, job_id, statuses=("done", "failed", "cancelled"), timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            code, data = self.get(f"/api/jobs/{job_id}")
            assert code == 200, data
            if data["job"]["status"] in statuses:
                return data["job"]
            time.sleep(0.05)
        raise AssertionError(f"任务 {job_id} 超时没到 {statuses}")


@pytest.fixture()
def api(tmp_path):
    srv, _ = make_server(token=TOK, workspace=tmp_path / "ws", pan_cmd=[])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield Client(srv.server_address[1]), tmp_path / "ws", srv
    srv.shutdown()


def make_zip(path: Path, entries: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return path


def subscribe(c: Client):
    """订阅 SSE，返回 (events, stop)。"""
    events, stop = [], threading.Event()
    req = urllib.request.Request(c.base + "/events", headers={"X-GG-Token": TOK})

    def reader():
        try:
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
        except Exception:
            pass

    threading.Thread(target=reader, daemon=True).start()
    time.sleep(0.3)
    return events, stop


class PayloadServer:
    """真 HTTP 文件服务器：可慢速滴流（取消用）、支持 Range（续传用）。"""

    def __init__(self, payload: bytes):
        self.payload = payload
        self.slow = True
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_HEAD(self):  # noqa: N802
                self.send_response(200)
                self.send_header("Content-Length", str(len(outer.payload)))
                self.end_headers()

            def do_GET(self):  # noqa: N802
                start = 0
                rng = self.headers.get("Range") or ""
                if rng.startswith("bytes=") and rng[6:].split("-")[0].isdigit():
                    start = int(rng[6:].split("-")[0])
                body = outer.payload[start:]
                self.send_response(206 if start else 200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    if outer.slow:
                        for i in range(0, len(body), 32768):
                            self.wfile.write(body[i : i + 32768])
                            self.wfile.flush()
                            time.sleep(0.1)
                    else:
                        self.wfile.write(body)
                except (BrokenPipeError, ConnectionError):
                    pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/pack.zip"

    def close(self):
        self.srv.shutdown()


def test_download_cancel_keeps_part_then_retry_resumes(api):
    c, ws, _ = api
    payload = bytes(range(256)) * 8192  # 2MB
    server = PayloadServer(payload)
    events, stop = subscribe(c)
    try:
        code, data = c.post("/api/downloads", {"text": server.url})
        assert code == 202, data
        job_id = data["job"]["id"]
        part = ws / "downloads" / "pack.zip.part"
        deadline = time.time() + 10
        while not (part.exists() and part.stat().st_size > 0):
            assert time.time() < deadline, "下载没开始写 .part"
            time.sleep(0.05)
        # 进行中计数（/api/status）
        assert c.get("/api/status")[1]["jobs"]["active"] == 1

        code, data = c.post(f"/api/jobs/{job_id}/cancel")
        assert code in (200, 202), data
        job = c.wait_job(job_id)
        assert job["status"] == "cancelled", job
        assert job["cancel_requested"] is True
        assert part.exists() and 0 < part.stat().st_size < len(payload)  # .part 保留
        assert not (ws / "downloads" / "pack.zip").exists()
        assert job["result"]["part"] == "downloads/pack.zip.part"
        tasks = c.get("/api/downloads")[1]["tasks"]
        assert tasks[0]["status"] == "cancelled"
        assert c.get("/api/status")[1]["jobs"]["active"] == 0
        # 幂等取消 + SSE job 帧报 cancelled
        assert c.post(f"/api/jobs/{job_id}/cancel")[0] == 200
        time.sleep(0.3)
        assert any(
            e["kind"] == "job" and e["data"]["id"] == job_id and e["data"]["status"] == "cancelled"
            for e in events
        )

        # 重试：复用 .part 续传，带 retry_of，同一条 download_tasks 行
        server.slow = False
        code, data = c.post(f"/api/jobs/{job_id}/retry")
        assert code == 202, data
        assert data["job"]["retry_of"] == job_id
        job2 = c.wait_job(data["job"]["id"])
        assert job2["status"] == "done", job2
        assert (ws / "downloads" / "pack.zip").read_bytes() == payload
        assert not part.exists()
        tasks = c.get("/api/downloads")[1]["tasks"]
        assert len(tasks) == 1 and tasks[0]["status"] == "done"
    finally:
        stop.set()
        server.close()


def test_failed_download_retry_after_source_appears(api, tmp_path):
    c, ws, _ = api
    src = tmp_path / "srv"
    src.mkdir()
    handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(  # noqa: E731
        *a, directory=str(src), **kw
    )
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/pack.zip"
        job = c.wait_job(c.post("/api/downloads", {"text": url})[1]["job"]["id"])
        assert job["status"] == "failed" and job["error"]["code"] == "download_unreachable"
        (src / "pack.zip").write_bytes(b"real-bytes" * 100)
        code, data = c.post(f"/api/jobs/{job['id']}/retry")
        assert code == 202 and data["job"]["retry_of"] == job["id"]
        job2 = c.wait_job(data["job"]["id"])
        assert job2["status"] == "done", job2
        assert (ws / "downloads" / "pack.zip").read_bytes() == b"real-bytes" * 100
    finally:
        srv.shutdown()


class SlowZipBackend(ZipBackend):
    """放慢的真后端：逐文件真写盘、逐文件查取消，只是加 sleep。"""

    def extract(self, archive, dest, password=None, det=None, names=None, should_cancel=None):
        from gg_agent.core.cancel import check_cancel

        dest.mkdir(parents=True, exist_ok=True)
        for i in range(200):
            check_cancel(should_cancel)
            (dest / f"f{i}.bin").write_bytes(b"x" * 1024)
            time.sleep(0.02)


def test_extract_cancel_quarantines_staging(api):
    c, ws, srv = api
    make_zip(ws / "downloads" / "g.zip", {"game.exe": b"MZ" * 100})
    srv.app.scheduler.backends = [SlowZipBackend()]
    code, data = c.post("/api/extract/jobs", {"archive": "downloads/g.zip"})
    assert code == 202, data
    job_id = data["job"]["id"]
    time.sleep(0.3)  # 让它真解起来
    code, _ = c.post(f"/api/jobs/{job_id}/cancel")
    assert code in (200, 202)
    job = c.wait_job(job_id)
    assert job["status"] == "cancelled", job
    # 暂存不残留、残产物进隔离区、dest 不留半成品、原包不动
    assert not list((ws / "extracted").glob(".staging-*"))
    assert not (ws / "extracted" / "g").exists()
    quarantined = list((ws / "extracted" / ".quarantine").rglob("f*.bin"))
    assert quarantined, "暂存残留应进 extracted/.quarantine"
    assert (ws / "downloads" / "g.zip").exists()


def test_scheduler_cancel_mid_zip_is_deterministic(tmp_path):
    archive = make_zip(tmp_path / "many.zip", {f"dir/f{i}.txt": b"data" * 50 for i in range(50)})
    calls = [0]

    def should_cancel():
        calls[0] += 1
        return calls[0] > 12

    dest = tmp_path / "extracted" / "many"
    with pytest.raises(JobCancelled):
        Scheduler(backends=[ZipBackend()]).extract(archive, dest, should_cancel=should_cancel)
    assert not dest.exists()  # 产物没进 dest
    assert not list((tmp_path / "extracted").glob(".staging-*"))
    assert list((tmp_path / "extracted" / ".quarantine").rglob("*.txt"))


def make_encrypted_archive(ws: Path) -> str:
    """真加密包：zip CLI 的 ZipCrypto 或 7z（非头部加密，清单可读）。"""
    src = ws / "downloads" / "_src"
    src.mkdir(parents=True, exist_ok=True)
    (src / "game.exe").write_bytes(b"MZ-real-game")
    (src / "data.txt").write_bytes(b"hello")
    if shutil.which("zip"):
        archive = ws / "downloads" / "locked.zip"
        r = subprocess.run(
            ["zip", "-P", PWD, "-j", str(archive), str(src / "game.exe"), str(src / "data.txt")],
            capture_output=True,
        )
        assert r.returncode == 0, r.stderr
        return "downloads/locked.zip"
    seven = shutil.which("7z") or shutil.which("7zz")
    if seven:
        archive = ws / "downloads" / "locked.7z"
        r = subprocess.run(
            [seven, "a", f"-p{PWD}", str(archive), str(src / "game.exe"), str(src / "data.txt")],
            capture_output=True,
        )
        assert r.returncode == 0, r.stderr
        return "downloads/locked.7z"
    pytest.skip("没装 zip/7z，造不了真加密包，跳过而不是假绿")


def test_password_required_retry_with_password(api):
    c, ws, _ = api
    rel = make_encrypted_archive(ws)
    code, data = c.post("/api/extract/jobs", {"archive": rel, "password": "wrong-one"})
    assert code == 202, data
    job = c.wait_job(data["job"]["id"])
    assert job["status"] == "failed" and job["error"]["code"] == "password_required", job
    # 密码不落库：任务快照和数据库文件里都没有明文
    assert PWD not in json.dumps(job)
    assert PWD.encode() not in (ws / "gg_agent.db").read_bytes()

    # 不带密码重试：同步 422，不造注定失败的任务行
    code, data = c.post(f"/api/jobs/{job['id']}/retry", {})
    assert code == 422 and data["error"]["code"] == "password_required"
    # 带对密码重试：新任务带 retry_of，真解出来
    code, data = c.post(f"/api/jobs/{job['id']}/retry", {"password": PWD})
    assert code == 202, data
    assert data["job"]["retry_of"] == job["id"]
    job2 = c.wait_job(data["job"]["id"])
    assert job2["status"] == "done", job2
    stem = Path(rel).stem
    assert (ws / "extracted" / stem / "game.exe").read_bytes() == b"MZ-real-game"
    assert PWD.encode() not in (ws / "gg_agent.db").read_bytes()


def test_history_survives_restart_filters_pagination_interrupted(tmp_path):
    ws = tmp_path / "ws"
    srv, _ = make_server(token=TOK, workspace=ws, pan_cmd=[])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    c = Client(srv.server_address[1])
    make_zip(ws / "downloads" / "a.zip", {"game.exe": b"MZ"})
    make_zip(ws / "downloads" / "b.zip", {"game.exe": b"MZ"})
    done1 = c.wait_job(c.post("/api/extract/jobs", {"archive": "downloads/a.zip"})[1]["job"]["id"])
    done2 = c.wait_job(c.post("/api/extract/jobs", {"archive": "downloads/b.zip"})[1]["job"]["id"])
    failed = c.wait_job(
        c.post("/api/downloads", {"text": "http://127.0.0.1:1/nope.zip"})[1]["job"]["id"]
    )
    assert done1["status"] == done2["status"] == "done" and failed["status"] == "failed"
    srv.shutdown()

    # 模拟上个进程死在半路：一条 running、一条 queued、一网盘失败任务
    now = time.time()
    with sqlite3.connect(ws / "gg_agent.db") as conn:
        conn.execute(
            "INSERT INTO jobs(id,kind,label,status,message,params_json,created_at,updated_at) "
            "VALUES ('aaaa00000001','extract','a.zip','running','',?,?,?)",
            (json.dumps({"archive": "downloads/a.zip"}), now, now),
        )
        conn.execute(
            "INSERT INTO jobs(id,kind,label,status,message,created_at,updated_at) "
            "VALUES ('aaaa00000002','download','x.zip','queued','',?,?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO jobs(id,kind,label,status,message,params_json,created_at,updated_at) "
            "VALUES ('aaaa00000003','download','网盘任务','failed','',?,?,?)",
            (json.dumps({"route": "pan-engine"}), now, now),
        )
        conn.commit()

    srv, _ = make_server(token=TOK, workspace=ws, pan_cmd=[])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = Client(srv.server_address[1])
        code, data = c.get("/api/jobs")
        assert code == 200 and data["total"] == 6, data
        by_id = {j["id"]: j for j in data["jobs"]}
        assert by_id[done1["id"]]["status"] == "done"  # 历史还在
        # 中断对账：running/queued 标 failed/interrupted，不假装还在跑
        for jid in ("aaaa00000001", "aaaa00000002"):
            assert by_id[jid]["status"] == "failed"
            assert by_id[jid]["error"]["code"] == "interrupted"
        # 筛选
        assert c.get("/api/jobs?status=done")[1]["total"] == 2
        assert c.get("/api/jobs?kind=download")[1]["total"] == 3
        assert c.get("/api/jobs?kind=extract&status=failed")[1]["total"] == 1
        since = done2["created_at"]
        assert c.get(f"/api/jobs?since={since}")[1]["total"] >= 1
        assert all(j["created_at"] < since for j in c.get(f"/api/jobs?until={since}")[1]["jobs"])
        # 分页：两页不重叠、合起来是全集
        page1 = c.get("/api/jobs?limit=4&offset=0")[1]
        page2 = c.get("/api/jobs?limit=4&offset=4")[1]
        ids = [j["id"] for j in page1["jobs"] + page2["jobs"]]
        assert len(ids) == len(set(ids)) == 6
        # 非法筛选 422，不静默忽略
        for bad in ("status=bogus", "kind=bogus", "limit=0", "limit=9999", "offset=-1", "since=x"):
            code, data = c.get(f"/api/jobs?{bad}")
            assert code == 422 and data["error"]["code"] == "invalid_filter", bad
        # 中断的解压任务可重试：残 dest 先隔离，再真解
        code, data = c.post("/api/jobs/aaaa00000001/retry")
        assert code == 202 and data["job"]["retry_of"] == "aaaa00000001"
        job = c.wait_job(data["job"]["id"])
        assert job["status"] == "done", job
        assert job["result"]["quarantined_previous_dest"]
        assert (ws / "extracted" / "a" / "game.exe").exists()
        # 网盘任务提取码不落库：不重新贴文案就如实拒绝
        code, data = c.post("/api/jobs/aaaa00000003/retry", {})
        assert code == 422 and data["error"]["code"] == "retry_unsupported"
    finally:
        srv.shutdown()


def test_cancel_retry_state_guards(api):
    c, ws, _ = api
    make_zip(ws / "downloads" / "g.zip", {"game.exe": b"MZ"})
    job = c.wait_job(c.post("/api/extract/jobs", {"archive": "downloads/g.zip"})[1]["job"]["id"])
    assert job["status"] == "done"
    code, data = c.post(f"/api/jobs/{job['id']}/cancel")
    assert code == 409 and data["error"]["code"] == "job_not_cancellable"
    code, data = c.post(f"/api/jobs/{job['id']}/retry")
    assert code == 409 and data["error"]["code"] == "job_not_retryable"
    assert c.post("/api/jobs/deadbeef00/cancel")[0] == 404
    assert c.post("/api/jobs/deadbeef00/retry")[0] == 404
    assert c.get(f"/api/jobs/{job['id']}/cancel")[0] == 405


def test_queued_cancel_never_runs_fn(tmp_path):
    """queued 定版后工作线程不许再跑 fn（状态机竞态的确定性用例）。"""
    app = SidecarApp(Workspace(tmp_path / "ws"), pan_cmd=[])
    job = app._new_job("extract", "g.zip", params={"archive": "downloads/g.zip"})
    code, cancelled = app.cancel_job(job["id"])
    assert code == 200 and cancelled["status"] == "cancelled"
    ran = []
    app._run_job(job, lambda: ran.append(True))
    time.sleep(0.3)
    assert ran == []
    assert app.job(job["id"])["status"] == "cancelled"


def test_openlist_cancel_and_retry_wiring(tmp_path):
    """OpenList 上游不在本机：假客户端尊重 should_cancel、真写 .part，
    验的是侧车取消/重试接线，不是上游协议（那在 test_openlist.py）。"""
    from gg_agent.core.cancel import check_cancel

    class SlowClient:
        def __init__(self):
            self.calls = 0

        def download(self, src, dest_dir, on_progress=None, should_cancel=None):
            self.calls += 1
            part = Path(dest_dir) / "game.zip.part"
            if self.calls == 1:
                with open(part, "wb") as f:
                    for _ in range(100):
                        check_cancel(should_cancel)
                        f.write(b"x" * 1024)
                        f.flush()
                        time.sleep(0.02)
            dest = Path(dest_dir) / "game.zip"
            part.replace(dest)
            return dest

    client = SlowClient()
    srv, _ = make_server(token=TOK, workspace=tmp_path / "ws", pan_cmd=[], openlist_client=client)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = Client(srv.server_address[1])
        code, data = c.post("/api/openlist/download", {"path": "/local/game.zip"})
        assert code == 202, data
        job_id = data["job"]["id"]
        time.sleep(0.3)
        assert c.post(f"/api/jobs/{job_id}/cancel")[0] in (200, 202)
        job = c.wait_job(job_id)
        assert job["status"] == "cancelled", job
        assert (tmp_path / "ws" / "downloads" / "game.zip.part").exists()
        code, data = c.post(f"/api/jobs/{job_id}/retry")
        assert code == 202 and data["job"]["retry_of"] == job_id
        job2 = c.wait_job(data["job"]["id"])
        assert job2["status"] == "done", job2
        assert (tmp_path / "ws" / "downloads" / "game.zip").exists()
    finally:
        srv.shutdown()
