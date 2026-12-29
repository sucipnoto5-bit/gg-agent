"""监控目录接线测试：downloads 区出现稳定新文件 → download_watch SSE 事件。"""

import queue
import secrets
import time

from gg_agent.agent.tools import Workspace
from gg_agent.server import _SUBSCRIBERS, SidecarApp

TOK = "tok-" + secrets.token_hex(8)


def _make_app(tmp_path):
    ws = Workspace(tmp_path / "ws")
    app = SidecarApp(ws, pan_cmd=[], watch_stable_seconds=1.0)
    app._watch_stop.set()  # 停后台线程，测试里手动驱动轮询，保证确定性
    return app


def test_watch_fires_on_stable_file(tmp_path):
    app = _make_app(tmp_path)
    q = queue.Queue()
    _SUBSCRIBERS.add(q)
    try:
        f = app.ws.root / "downloads" / "新包.zip"
        f.write_bytes(b"x" * 128)
        app.poll_watch()  # 第一轮：只记录大小，不发事件
        assert q.empty()
        time.sleep(2.2)  # 稳定阈值 2 秒
        app.poll_watch()  # 第二轮：大小没变 → 稳定，发事件
        evt = q.get_nowait()
        assert evt["kind"] == "watch"
        assert evt["data"]["path"].endswith("新包.zip")
        assert evt["data"]["size"] == 128
        # 已报过的文件不再重报
        app.poll_watch()
        assert q.empty()
    finally:
        _SUBSCRIBERS.discard(q)


def test_watch_skips_part_files(tmp_path):
    app = _make_app(tmp_path)
    q = queue.Queue()
    _SUBSCRIBERS.add(q)
    try:
        part = app.ws.root / "downloads" / "half.zip.part"
        part.write_bytes(b"half")
        time.sleep(2.2)
        app.poll_watch()  # 第一轮：建基线（含 .part 黑名单过滤）
        app.poll_watch()  # 第二轮：大小没变 → 稳定，但 .part 不触发
        assert q.empty()  # .part 是下载中的半包，不触发
    finally:
        _SUBSCRIBERS.discard(q)
