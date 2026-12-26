"""pan-engine 适配层（ADR-0003）：按 protocol.json 写 JSON 客户端。

外部进程、锁版本、不打包它的代码。凭证在引擎侧（DPAPI），GG-Agent 不碰；
提取码/密码不进日志（红线7）。真账号 spike-5 待 Sato 扫码。
"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import subprocess
import threading
import time
import urllib.request

from gg_agent.m1_downloader.driver import Share

PINNED_VERSION = "1.1.0"  # protocol.json ping 示例版本，升级先跑协议测试

# 普通请求 30s 足够；但 startQR 例外：#32 真机实测修正——123 网盘
# 出码需 1–2 分钟，不是挂起。qr_login 脚本超时已放宽到 180s，应用内
# 客户端必须对齐，否则 30s 先抛 timeout 把慢出码误判成登录不可用。
DEFAULT_TIMEOUT = 30
QR_TIMEOUT = 180
# 等待期间多久发一次进度提示（秒），免得 UI 长时间无反馈像卡死。
WAIT_NOTICE_INTERVAL = 15


class PanEngineError(RuntimeError):
    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


def _proxy_env() -> dict:
    """系统代理注入引擎子进程环境：Go 只认 HTTP_PROXY/HTTPS_PROXY
    环境变量，不读 Windows 系统代理设置（注册表）——梯子只开系统
    代理/规则模式时引擎请求会直连卡住，这里把 getproxies() 读到的
    系统代理补成环境变量。用户显式设置的变量优先，不覆盖。"""
    proxies = urllib.request.getproxies()
    env: dict[str, str] = {}
    for scheme in ("http", "https"):
        key = f"{scheme}_PROXY".upper()
        if key in os.environ:
            continue
        url = proxies.get(scheme)
        if url:
            env[key] = url
    return env


class PanEngineClient:
    """一行一个 JSON 请求/回复，事件进队列回调。"""

    name = "pan-engine"

    def __init__(
        self,
        cmd: list[str],
        on_event=None,
        timeout: float = DEFAULT_TIMEOUT,
        qr_timeout: float = QR_TIMEOUT,
        wait_notice_interval: float = WAIT_NOTICE_INTERVAL,
    ):
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env={**os.environ, **_proxy_env(), "PYTHONIOENCODING": "utf-8"},
        )
        self.on_event = on_event
        self.timeout = timeout
        self.qr_timeout = qr_timeout
        self.wait_notice_interval = wait_notice_interval
        self._ids = itertools.count(1)
        self._pending: dict[int, dict] = {}
        self._cond = threading.Condition()
        self._write_lock = threading.Lock()
        self._closed = False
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
            callbacks = []
            with self._cond:
                if "event" in msg:
                    self.events.append(msg)
                    if self.on_event:
                        callbacks.append(msg)
                else:
                    self._pending[msg["id"]] = msg
                self._cond.notify_all()
            # on_event 在锁外执行：回调里若再调用本客户端不会自锁死。
            for ev in callbacks:
                with contextlib.suppress(Exception):
                    self.on_event(ev)
        # stdout EOF：立即唤醒所有等待者，不让它们干等到超时才报错。
        with self._cond:
            self._closed = True
            self._pending.clear()
            self._cond.notify_all()

    def call(self, method: str, _timeout: float | None = None, _on_wait=None, **params):
        """发一个请求等回复。_timeout 覆盖本次超时；startQR 默认走
        qr_timeout（180s，见模块头 #32 说明），其余走 timeout（30s）。
        _on_wait(elapsed, timeout) 在等待期间按 wait_notice_interval
        周期回调，供上层发进度提示。"""
        timeout = _timeout
        if timeout is None:
            timeout = self.qr_timeout if method == "startQR" else self.timeout
        rid = next(self._ids)
        with self._write_lock:
            if self.proc.poll() is not None:
                raise PanEngineError("pan-engine 进程已退出，请重启应用", "engine_exited")
            try:
                self.proc.stdin.write(
                    json.dumps({"id": rid, "method": method, "params": params}, ensure_ascii=False)
                    + "\n"
                )
                self.proc.stdin.flush()
            except (OSError, ValueError) as e:
                raise PanEngineError(
                    f"pan-engine 写入失败，进程可能已退出：{e}", "engine_exited"
                ) from e
        deadline = time.monotonic() + timeout
        with self._cond:
            while rid not in self._pending and not self._closed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                slice_s = remaining
                if _on_wait is not None:
                    slice_s = min(slice_s, self.wait_notice_interval)
                if self._cond.wait_for(lambda: rid in self._pending, slice_s):
                    break
                if _on_wait is not None and rid not in self._pending and not self._closed:
                    _on_wait(timeout - (deadline - time.monotonic()), timeout)
        if rid not in self._pending and self._closed:
            raise PanEngineError(
                "pan-engine 进程已退出（stdout 关闭），下次操作将自动重启引擎", "engine_exited"
            )
        if rid not in self._pending:
            with self._cond:
                self._pending.pop(rid, None)  # 迟到的回复无人认领，别永久堆积
            hint = (
                "（123 网盘出码实测需 1–2 分钟，已等满上限；可重试或检查网络）"
                if method == "startQR"
                else ""
            )
            raise PanEngineError(f"{method} 超时（{timeout:g}s）{hint}", "timeout")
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
        # 目录条目不过滤：引擎会自动把目录展开成文件任务。实测（#40）
        # 百度纯目录分享（A099/）被 isDir 过滤后 entries 清空，
        # addShareTasks 一个任务都收不到，整条下载链路报废。
        entries = opened.get("entries", [])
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

    def start_qr(self, provider: str):
        """扫码登录出码。等待期间经 on_event 发 qr_waiting 进度事件，
        UI 据此提示「正在出码」而不是干等到像卡死。"""
        slow_note = (
            "123 网盘出码较慢（实测 1–2 分钟），正在等待…"
            if provider == "pan123"
            else "正在等待二维码…"
        )

        def _notice(elapsed: float, timeout: float):
            if self.on_event:
                self.on_event(
                    {
                        "event": "qr_waiting",
                        "provider": provider,
                        "elapsed_seconds": round(elapsed, 1),
                        "timeout_seconds": timeout,
                        "message": slow_note,
                    }
                )

        return self.call("startQR", _on_wait=_notice, provider=provider)

    def poll_qr(self, provider: str, qr_id: str):
        """查一次扫码结果：state 是 waiting/scanned/confirmed/expired/rejected，
        confirmed 时引擎已经存好账号并带回 account。pendingCaptchas 是
        验证码挂起列表，二维码 id 不在里面，不能拿它当扫码进度。"""
        return self.call("pollQR", provider=provider, qrId=qr_id)

    def pending_captchas(self):
        return self.call("pendingCaptchas")

    def tasks(self):
        return self.call("listTasks")

    def accounts(self):
        return self.call("accounts")

    def refresh_account(self, provider: str, force: bool = False):
        return self.call("refreshAccount", _timeout=45, provider=provider, force=bool(force))

    def login_token(self, provider: str, token: str):
        return self.call("loginToken", _timeout=45, provider=provider, token=token)

    def logout(self, provider: str):
        return self.call("logout", provider=provider)

    def open_share(self, link: dict, pwd: str = ""):
        return self.call("openShare", _timeout=90, link=link, pwd=pwd)

    def list_dir(self, session_id: str, dir_id: str = ""):
        return self.call("listDir", _timeout=60, sessionId=session_id, dirId=dir_id)

    def add_share_tasks(self, entries: list[dict], save_dir: str, session_id: str) -> dict:
        return self.call(
            "addShareTasks",
            _timeout=120,
            entries=entries,
            saveDir=save_dir,
            sessionId=session_id,
            repeatBatch="",
        )

    def save_share(
        self, session_id: str, entries: list[dict], dir_path: str = "/GG-Agent转存"
    ) -> dict:
        return self.call(
            "saveShare",
            _timeout=600,
            sessionId=session_id,
            dirPath=dir_path,
            entries=entries,
        )

    def close_share(self, session_id: str):
        return self.call("closeShare", sessionId=session_id)

    # ---- Telegram（pan-engine tg* 协议） --------------------------------
    def tg_status(self):
        return self.call("tgStatus")

    def tg_config(self, proxy: str = ""):
        return self.call("tgConfig", proxy=proxy)

    def tg_set_api(self, api_id: int, api_hash: str):
        """设置 Telegram 官方 API 凭据；api_id=0 表示改回用引擎内置凭据。"""
        return self.call("tgSetApi", _timeout=60, apiId=api_id, apiHash=api_hash)

    def tg_login_qr(self):
        return self.call("tgLoginQR", _timeout=60)

    def tg_login_state(self):
        return self.call("tgLoginState")

    def tg_send_code(self, phone: str):
        return self.call("tgSendCode", _timeout=60, phone=phone)

    def tg_resend_code(self):
        return self.call("tgResendCode", _timeout=60)

    def tg_sign_in(self, code: str):
        return self.call("tgSignIn", _timeout=60, code=code)

    def tg_password(self, password: str):
        return self.call("tgPassword", _timeout=60, password=password)

    def tg_cancel_login(self):
        return self.call("tgCancelLogin")

    def tg_logout(self):
        return self.call("tgLogout")

    def tg_detect(self, text: str):
        return self.call("tgDetect", text=text)

    def tg_open(self, url: str):
        return self.call("tgOpen", _timeout=90, url=url)

    def tg_scan(self, session_id: str, kind: str = "file", limit: int = 200):
        return self.call("tgScan", _timeout=120, sessionId=session_id, kind=kind, limit=limit)

    def tg_download(self, ids: list[str], save_dir: str, session_id: str) -> dict:
        return self.call(
            "tgDownload",
            _timeout=60,
            ids=ids,
            saveDir=save_dir,
            sessionId=session_id,
            repeatBatch="",
        )

    def tg_close(self, session_id: str):
        return self.call("tgClose", sessionId=session_id)

    def close(self):
        try:
            self.call("shutdown")
        except Exception:
            self.proc.terminate()
