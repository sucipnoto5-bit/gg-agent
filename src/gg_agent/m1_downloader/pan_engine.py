"""pan-engine 适配层（ADR-0003）：按 protocol.json 写 JSON 客户端。

外部进程、锁版本、不打包它的代码。凭证在引擎侧（DPAPI），GG-Agent 不碰；
提取码/密码不进日志（红线7）。真账号 spike-5 待 Sato 扫码。
"""

from __future__ import annotations

import itertools
import json
import os
import subprocess
import threading

from gg_agent.m1_downloader.driver import Share

PINNED_VERSION = "1.1.0"  # protocol.json ping 示例版本，升级先跑协议测试


class PanEngineError(RuntimeError):
    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


class PanEngineClient:
    """一行一个 JSON 请求/回复，事件进队列回调。"""

    name = "pan-engine"

    def __init__(self, cmd: list[str], on_event=None, timeout: float = 30):
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        self.on_event = on_event
        self.timeout = timeout
        self._ids = itertools.count(1)
        self._pending: dict[int, dict] = {}
        self._cond = threading.Condition()
        self.events: list[dict] = []
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue  # 引擎杂音行不能杀掉读线程
            with self._cond:
                if "event" in msg:
                    self.events.append(msg)
                    if self.on_event:
                        self.on_event(msg)
                else:
                    self._pending[msg["id"]] = msg
                self._cond.notify_all()

    def call(self, method: str, **params):
        rid = next(self._ids)
        self.proc.stdin.write(
            json.dumps({"id": rid, "method": method, "params": params}, ensure_ascii=False) + "\n"
        )
        self.proc.stdin.flush()
        with self._cond:
            ok = self._cond.wait_for(lambda: rid in self._pending, self.timeout)
        if not ok:
            raise PanEngineError(f"{method} 超时", "timeout")
        msg = self._pending.pop(rid)
        if "error" in msg:
            raise PanEngineError(msg["error"], msg.get("code", ""))
        return msg.get("result")

    def detect(self, text: str) -> list[Share]:
        r = self.call("detect", text=text) or {}
        return [
            Share(s["provider"], s["id"], s["url"], s.get("pwd", "")) for s in r.get("shares", [])
        ]

    def download(self, share: Share, save_dir: str) -> str:
        opened = self.call(
            "openShare",
            link={"provider": share.provider, "id": share.id, "url": share.url},
            pwd=share.pwd,
        )
        entries = [e for e in opened.get("entries", []) if not e.get("isDir")]
        r = self.call(
            "addShareTasks",
            entries=entries,
            saveDir=save_dir,
            sessionId=opened["sessionId"],
            repeatBatch="",
        )
        added = r.get("added", [])
        if not added:
            raise PanEngineError("引擎没收下任务", "no_task")
        return added[0]["id"]

    def pending_captchas(self):
        return self.call("pendingCaptchas")

    def tasks(self):
        return self.call("listTasks")

    def close(self):
        try:
            self.call("shutdown")
        except Exception:
            self.proc.terminate()
