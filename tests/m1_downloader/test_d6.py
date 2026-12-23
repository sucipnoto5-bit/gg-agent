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
        assert r["qr"] == "mock-qr" and r["provider"] == "pan123"
        waiting = [e for e in events if e.get("event") == "qr_waiting"]
        assert waiting and "1–2 分钟" in waiting[0]["message"]
        assert waiting[0]["timeout_seconds"] == 5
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
