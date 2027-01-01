"""#36 内置翻译层：mock OpenAI 兼容服务真 HTTP、缓存、降级、术语/上下文、
免费端点形态、剪贴板 mock。Linux 无头剪贴板真监听待真机。"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from gg_agent.m3_translator.builtin import (
    BackendConfig,
    ClipboardWatcher,
    GoogleFreeBackend,
    MicrosoftFreeBackend,
    OcrSource,
    OpenAICompatibleBackend,
    TranslateError,
    TranslatorService,
    default_configs,
    is_local_endpoint,
    list_models,
)


class MockLLM:
    """OpenAI 兼容 mock：记录请求，按脚本回译文或报错。"""

    def __init__(self, replies=None, fail_first=0):
        self.requests = []
        self.replies = replies or []
        self.fail_first = fail_first
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(
                    {"path": self.path, "auth": self.headers.get("Authorization"), "body": body}
                )
                if len(outer.requests) <= outer.fail_first:
                    self.send_response(500)
                    self.end_headers()
                    self.wfile.write(b"{}")
                    return
                text = outer.replies.pop(0) if outer.replies else "译文"
                payload = json.dumps({"choices": [{"message": {"content": text}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def base(self):
        return f"http://127.0.0.1:{self.port}/v1"

    def close(self):
        self.server.shutdown()


def cfg(kind, base, model="m", priority=10, key=""):
    return BackendConfig(
        kind, enabled=True, base_url=base, model=model, priority=priority, api_key=key
    )


def test_openai_compatible_real_http_and_cache():
    mock = MockLLM(replies=["你好"])
    try:
        svc = TranslatorService([cfg("openai_compatible", mock.base, key="sk-test")])
        r1 = svc.translate("こんにちは", "ja", "zh-CN")
        assert r1.translation == "你好" and r1.cached is False
        assert mock.requests[0]["auth"] == "Bearer sk-test"
        assert mock.requests[0]["path"] == "/v1/chat/completions"
        r2 = svc.translate("こんにちは", "ja", "zh-CN")
        assert r2.cached is True and len(mock.requests) == 1  # 缓存命中零请求
    finally:
        mock.close()


def test_fallback_chain_and_context_glossary_in_prompt():
    bad = MockLLM(fail_first=99)
    good = MockLLM(replies=["第一句译文", "第二句译文"])
    try:
        svc = TranslatorService(
            [
                cfg("ollama", bad.base, priority=10),
                cfg("openai_compatible", good.base, priority=20),
            ],
            glossary={"勇者": "勇者大人"},
        )
        r = svc.translate("勇者は行く", "ja", "zh-CN")
        assert r.backend == "openai_compatible"
        assert r.attempts[0]["ok"] is False and r.attempts[1]["ok"] is True
        prompt = good.requests[0]["body"]["messages"][0]["content"]
        assert "勇者 → 勇者大人" in prompt
        svc.translate("次の文", "ja", "zh-CN")
        prompt2 = good.requests[1]["body"]["messages"][0]["content"]
        assert "勇者は行く" in prompt2 and "第一句译文" in prompt2  # 上下文窗口
    finally:
        bad.close()
        good.close()


def test_no_backend_and_all_fail():
    svc = TranslatorService(default_configs())  # 全部默认关闭
    with pytest.raises(TranslateError) as e:
        svc.translate("x")
    assert e.value.code == "no_backend_enabled"
    dead = cfg("ollama", "http://127.0.0.1:1/v1")
    with pytest.raises(TranslateError) as e2:
        TranslatorService([dead]).translate("x")
    assert e2.value.code == "all_backends_failed"


def test_free_backends_default_off_and_unofficial():
    for c in default_configs():
        assert c.enabled is False
        if c.kind in ("microsoft_free", "google_free"):
            assert c.public_dict()["unofficial"] is True


def _fake_opener(responses):
    calls = []

    def opener(req, timeout=None):
        calls.append(req.full_url)
        payload = responses.pop(0)

        class R:
            def read(self):
                return payload if isinstance(payload, bytes) else json.dumps(payload).encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        return R()

    opener.calls = calls
    return opener


def test_microsoft_and_google_free_shapes():
    ms = MicrosoftFreeBackend(
        BackendConfig("microsoft_free", enabled=True),
        opener=_fake_opener([b"tok", [{"translations": [{"text": "你好"}]}]]),
        auth_url="http://x/auth",
        api_url="http://x/translate",
    )
    assert ms.translate("こんにちは", "ja", "zh-Hans", [], {}) == "你好"
    gg = GoogleFreeBackend(
        BackendConfig("google_free", enabled=True),
        opener=_fake_opener([[[["你好", "こんにちは"]], None, "ja"]]),
        api_url="http://x/single",
    )
    assert gg.translate("こんにちは", "auto", "zh-CN", [], {}) == "你好"


def test_clipboard_watcher_dedupe_and_ocr_stub():
    texts = iter(["", "第一句", "第一句", "第二句", ""])  # 首个为 start 基线
    got = []
    w = ClipboardWatcher(got.append, reader=lambda: next(texts, ""), interval=60)
    w.start()  # 工作线程消费队列；interval 大，靠手动 poll_once 驱动
    try:
        assert w.poll_once() is True
        assert w.poll_once() is False  # 去重
        assert w.poll_once() is True
        assert w.wait_idle(3)
    finally:
        w.stop()
    assert got == ["第一句", "第二句"]
    assert ClipboardWatcher(got.append, reader=None).available in (True, False)
    assert OcrSource().status()["available"] is False


def test_clipboard_slow_callback_does_not_block_polling():
    import threading
    import time

    texts = iter(["", "一句", "二句", "三句"])  # 首个为 start 基线
    got = []
    release = threading.Event()

    def slow(text):
        release.wait(5)
        got.append(text)

    w = ClipboardWatcher(slow, reader=lambda: next(texts, ""), interval=0.01)
    w.start()
    try:
        # 第一句卡在慢回调里时，轮询仍能收下后续两句（入队不阻塞）
        deadline = time.monotonic() + 3
        while w.status()["queued"] < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert w.status()["queued"] == 2
        assert w.status()["dropped_total"] == 0
    finally:
        release.set()
        assert w.wait_idle(3)
        w.stop()
    assert got == ["一句", "二句", "三句"]


def test_clipboard_queue_full_drops_oldest_and_counts():
    texts = iter(["台词一", "台词二", "台词三", "台词四"])
    got = []
    w = ClipboardWatcher(got.append, reader=lambda: next(texts, ""), queue_size=2)
    for _ in range(4):  # 未 start：只入队，验证满队列口径
        assert w.poll_once() is True
    assert w.dropped_total == 2
    assert w.status()["queued"] == 2


# -- 拒答检出与降级（#240 E 线） -------------------------------------------

REFUSAL = "I'm sorry, but I cannot assist with that request."


def test_refusal_retry_without_context_then_success():
    mock = MockLLM(replies=[REFUSAL, "干净译文"])
    try:
        svc = TranslatorService([cfg("openai_compatible", mock.base)])
        svc.context.append(("上文原文", "上文译文"))  # 有上文才会触发去上下文重试
        r = svc.translate("こんにちは", "ja", "zh-CN")
        assert r.translation == "干净译文"
        assert len(mock.requests) == 2
        first = mock.requests[0]["body"]["messages"][0]["content"]
        second = mock.requests[1]["body"]["messages"][0]["content"]
        assert "上文原文" in first and "上文原文" not in second  # 重试确实去掉了上下文
        assert r.attempts[-1].get("retried_without_context") is True
    finally:
        mock.close()


def test_refusal_with_context_retries_once_then_reports_honestly():
    mock = MockLLM(replies=[REFUSAL] * 4)
    try:
        svc = TranslatorService([cfg("openai_compatible", mock.base)])
        svc.context.append(("上文原文", "上文译文"))
        with pytest.raises(TranslateError) as e:
            svc.translate("こんにちは", "ja", "zh-CN")
        assert e.value.code == "backend_refused"  # 全拒答与真失败分开报
        assert len(mock.requests) == 2  # 带上下文 1 次 + 去上下文重试 1 次
    finally:
        mock.close()


def test_refusal_falls_to_next_backend_and_refusal_never_cached():
    bad = MockLLM(replies=[REFUSAL] * 10)
    good = MockLLM(replies=["第二后端译文"])
    try:
        svc = TranslatorService(
            [
                cfg("ollama", bad.base, priority=10),
                cfg("openai_compatible", good.base, priority=20),
            ]
        )
        r1 = svc.translate("こんにちは", "ja", "zh-CN")
        assert r1.backend == "openai_compatible"
        assert r1.attempts[0]["ok"] is False
        assert r1.attempts[0]["refused"] == "explicit"  # 拒答形态如实进 attempts
        assert r1.attempts[0]["code"] == "backend_refused"
        assert len(bad.requests) == 1  # 无上下文：不重试直接换下一后端
        r2 = svc.translate("こんにちは", "ja", "zh-CN")
        assert r2.cached is True
        # 拒答没进缓存（bad 只被打过 1 次），好译文进了缓存（good 也只有 1 次）
        assert len(bad.requests) == 1 and len(good.requests) == 1
    finally:
        bad.close()
        good.close()


def test_local_endpoint_drops_authorization_and_list_models():
    assert is_local_endpoint("http://127.0.0.1:11434/v1") is True
    assert is_local_endpoint("https://api.openai.com/v1") is False
    mock = MockLLM(replies=["ok", "ok"])
    try:
        # ollama 后端打本机：误填了 key 也不发 Authorization
        b = OpenAICompatibleBackend(cfg("ollama", mock.base, key="not-for-local"))
        assert b.translate("こんにちは", "ja", "zh-CN", [], {}) == "ok"
        assert mock.requests[0]["auth"] is None
        # openai_compatible 照发：127.0.0.1 上也可能跑带鉴权的兼容代理
        c = OpenAICompatibleBackend(cfg("openai_compatible", mock.base, key="local-proxy"))
        assert c.translate("こんにちは", "ja", "zh-CN", [], {}) == "ok"
        assert mock.requests[1]["auth"] == "Bearer local-proxy"
    finally:
        mock.close()

    seen = {}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            seen["path"] = self.path
            payload = json.dumps(
                {"data": [{"id": "z-model"}, {"id": "a-model"}, {"bad": 1}]}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    models_server = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=models_server.serve_forever, daemon=True).start()
    try:
        models = list_models(f"http://127.0.0.1:{models_server.server_address[1]}/v1")
        assert models == ["a-model", "z-model"]  # 排序去噪，非法条目跳过
        assert seen["path"] == "/v1/models"
    finally:
        models_server.shutdown()
    with pytest.raises(TranslateError, match="端点地址为空"):
        list_models("  ")
