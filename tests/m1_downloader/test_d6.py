import sys
from pathlib import Path

import pytest

from gg_agent.core import db
from gg_agent.m1_downloader.driver import Share, TaskQueue
from gg_agent.m1_downloader.pan_engine import PanEngineClient, PanEngineError

MOCK = [sys.executable, str(Path(__file__).parent / "mock_pan_engine.py")]


def test_protocol_flow_and_errors():
    events = []
    c = PanEngineClient(MOCK, on_event=events.append)
    try:
        assert c.call("ping") == "1.1.0"
        shares = c.detect("链接 https://pan.quark.cn/s/demo 提取码 ab12")
        assert shares[0].provider == "quark" and shares[0].pwd == "ab12"
        assert c.download(shares[0], "/tmp/x") == "t2"
        assert any(e["event"] == "progress" for e in events)
        assert c.pending_captchas()[0]["id"] == "c1"
        assert c.tasks()[0]["code"] == "login_expired"
        with pytest.raises(PanEngineError) as e:
            c.download(Share("quark", "demo", "u", "expired"), "/tmp/x")
        assert e.value.code == "login_expired"
    finally:
        c.close()


def test_task_queue_state_machine(tmp_path):
    with db.connect(tmp_path / "t.db") as conn:
        q = TaskQueue(conn)
        tid = q.add("https://example.com/g.zip", str(tmp_path))
        q.transition(tid, "downloading")
        q.transition(tid, "done")
        assert q.get(tid)["status"] == "done"
        with pytest.raises(ValueError):
            q.transition(tid, "queued")


def test_start_qr_slow_provider_not_bound_by_default_timeout(monkeypatch):
    """#32：123 出码 1–2 分钟不是挂起。普通超时压到 0.2s、mock 出码
    延迟 0.6s，start_qr 仍应成功（走 qr_timeout），且等待期有进度事件。"""
    from gg_agent.m1_downloader.pan_engine import QR_TIMEOUT

    assert QR_TIMEOUT == 180  # 与 qr_login 脚本放宽后的 180s 对齐
    monkeypatch.setenv("GG_MOCK_QR_DELAY", "0.6")
    events = []
    c = PanEngineClient(
        MOCK, on_event=events.append, timeout=0.2, qr_timeout=5, wait_notice_interval=0.1
    )
    try:
        r = c.start_qr("pan123")
        assert r["id"] == "qr1" and r["image"].startswith("data:image/png;base64,")
        waiting = [e for e in events if e.get("event") == "qr_waiting"]
        assert waiting and "1–2 分钟" in waiting[0]["message"]
        assert waiting[0]["timeout_seconds"] == 5
    finally:
        c.close()


def test_poll_qr_is_the_only_source_of_login_progress(monkeypatch):
    """扫码进度只能问 pollQR。pendingCaptchas 是验证码挂起列表，二维码 id
    不在里面——拿它当进度，第一次轮询就会误判「登录流程已了结」。"""
    monkeypatch.setenv("GG_MOCK_QR_STATES", "waiting,scanned,confirmed")
    c = PanEngineClient(MOCK)
    try:
        qr = c.start_qr("baidu")
        assert qr["id"] not in [entry["id"] for entry in c.pending_captchas()]
        assert c.poll_qr("baidu", qr["id"]) == {"state": "waiting"}
        assert c.poll_qr("baidu", qr["id"]) == {"state": "scanned"}
        done = c.poll_qr("baidu", qr["id"])
        assert done["state"] == "confirmed" and done["account"]["loggedIn"] is True
        assert c.poll_qr("baidu", qr["id"])["state"] == "confirmed"  # 用完停在最后一个
        with pytest.raises(PanEngineError) as e:
            c.poll_qr("baidu", "not-a-code")
        assert e.value.code == "qr_not_found"
    finally:
        c.close()


def test_poll_qr_expired_and_rejected_are_not_success(monkeypatch):
    monkeypatch.setenv("GG_MOCK_QR_STATES", "expired,rejected")
    c = PanEngineClient(MOCK)
    try:
        qr = c.start_qr("baidu")
        expired = c.poll_qr("baidu", qr["id"])
        assert expired == {"state": "expired"} and "account" not in expired
        rejected = c.poll_qr("baidu", qr["id"])
        assert rejected["state"] == "rejected" and rejected["message"] == "手机上取消了登录"
        assert "account" not in rejected
    finally:
        c.close()


def test_start_qr_timeout_is_configurable_and_reported(monkeypatch):
    monkeypatch.setenv("GG_MOCK_QR_DELAY", "1.0")
    c = PanEngineClient(MOCK, timeout=5, qr_timeout=0.2, wait_notice_interval=0.05)
    try:
        with pytest.raises(PanEngineError) as e:
            c.start_qr("pan123")
        assert e.value.code == "timeout"
        assert "startQR 超时（0.2s）" in str(e.value)
    finally:
        c.close()


def test_call_timeout_does_not_leak_pending(tmp_path):
    """超时请求要从 _pending 清掉，迟到的回复不会永久堆积。"""
    script = tmp_path / "silent_engine.py"
    script.write_text("import sys, time\ntime.sleep(5)\n", encoding="utf-8")
    c = PanEngineClient([sys.executable, str(script)], timeout=0.2)
    try:
        with pytest.raises(PanEngineError) as e:
            c.call("ping")
        assert e.value.code == "timeout"
        assert not c._pending
    finally:
        c.close()


def test_on_event_runs_without_holding_cond_lock():
    """on_event 回调在锁外执行，避免回调里访问客户端状态造成自锁死。"""
    seen = []
    c = PanEngineClient(MOCK, on_event=lambda ev: seen.append(_cond_probe(c, ev)))
    try:
        shares = c.detect("https://pan.quark.cn/s/demo")
        c.download(shares[0], "/tmp/x")
        assert seen and all(seen)
    finally:
        c.close()


def _cond_probe(client, ev):
    with client._cond:
        return bool(ev.get("event"))
