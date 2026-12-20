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
