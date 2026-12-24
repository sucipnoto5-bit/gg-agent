"""B3 剪贴板隐私过滤（issue #93，测试名按松果 2026-12-23 清单）。

过滤在入队之前：验证码/密码/密钥/链接/邮箱/过短过长不送翻译，
纯 ASCII 短文本只在云后端下跳过。原因必须是人话，进 status 给用户看。
"""

import re
import threading
import time

import pytest

from gg_agent.m3_translator.builtin import (
    BackendConfig,
    ClipboardWatcher,
    backend_scope,
    chain_scope,
    clipboard_skip_reason,
)

SKIP_CASES = [
    ("otp_6digit", "123456"),
    ("otp_4digit", "4821"),
    ("password_keyword_en", "my password is hunter2"),
    ("password_keyword_cn", "密码：abc12345"),
    ("verification_code_en", "Your verification code is 9981"),
    ("secret_sk_prefix", "sk-" + "x" * 24),
    ("secret_ghp_prefix", "ghp_" + "x" * 24),
    ("secret_akia_prefix", "AKIA" + "X" * 16),
    ("secret_bearer", "Bearer " + "x" * 24),
    ("url_only", "https://example.com/x?y=1"),
    ("email_only", "foo@bar.com"),
    ("too_short", "あ"),
    ("too_long", "あ" * 4001),
]

PASS_CASES = [
    ("jp_short", "そんなの許さないんだから！"),
    ("jp_with_kanji", "お兄ちゃん、どこに行くの？"),
    ("len_boundary_2", "ああ"),
    ("len_boundary_4000", "あ" * 4000),
]


@pytest.mark.parametrize("text", [c[1] for c in SKIP_CASES], ids=[c[0] for c in SKIP_CASES])
def test_clipboard_filter_skips_private_text(text):
    assert clipboard_skip_reason(text, "cloud") != ""
    assert clipboard_skip_reason(text, "local") != ""


@pytest.mark.parametrize("text", [c[1] for c in PASS_CASES], ids=[c[0] for c in PASS_CASES])
def test_clipboard_filter_passes_game_text(text):
    assert clipboard_skip_reason(text, "cloud") == ""
    assert clipboard_skip_reason(text, "local") == ""


def test_clipboard_filter_ascii_short_cloud_only():
    assert clipboard_skip_reason("Press Enter", "cloud") != ""
    assert clipboard_skip_reason("Press Enter", "local") == ""


@pytest.mark.parametrize(
    "cfg,expected",
    [
        (BackendConfig("ollama", enabled=True, base_url="http://127.0.0.1:11434/v1"), "local"),
        (
            BackendConfig("openai_compatible", enabled=True, base_url="http://localhost:11434/v1"),
            "local",
        ),
        (
            BackendConfig("openai_compatible", enabled=True, base_url="https://api.openai.com/v1"),
            "cloud",
        ),
        (BackendConfig("ollama", enabled=True, base_url="http://192.168.1.5:11434/v1"), "cloud"),
        (BackendConfig("microsoft_free", enabled=True), "cloud"),
        (BackendConfig("google_free", enabled=True), "cloud"),
    ],
    ids=[
        "ollama_loopback",
        "openai_loopback",
        "openai_public",
        "ollama_lan",
        "microsoft_free",
        "google_free",
    ],
)
def test_clipboard_scope_classification(cfg, expected):
    assert backend_scope(cfg) == expected


def test_chain_scope_any_cloud_wins_and_none_when_disabled():
    local = BackendConfig("ollama", enabled=True, base_url="http://127.0.0.1:11434/v1")
    cloud = BackendConfig("microsoft_free", enabled=True)
    assert chain_scope([local, cloud]) == "cloud"
    assert chain_scope([local]) == "local"
    assert chain_scope([BackendConfig("ollama", enabled=False)]) == "none"


def _watcher(texts, scope="cloud", queue_size=8):
    got = []
    it = iter(texts)
    w = ClipboardWatcher(
        got.append, reader=lambda: next(it, ""), scope=scope, queue_size=queue_size
    )
    return w, got


def test_clipboard_watcher_skipped_text_not_translated():
    w, got = _watcher(["123456"])
    assert w.poll_once() is False
    assert got == [] and w.skipped_total == 1 and w.dropped_total == 0


def test_clipboard_watcher_skip_reason_human_readable():
    w, _ = _watcher(["123456"])
    w.poll_once()
    assert w.last_skip_reason
    assert not re.search(r"[a-z]+_[a-z]+", w.last_skip_reason)


def test_clipboard_filtered_text_never_evicts_queue():
    w, _ = _watcher(["そんなの許さないんだから！", "123456"], queue_size=1)
    assert w.poll_once() is True
    assert w.poll_once() is False
    assert w.dropped_total == 0 and w.skipped_total == 1


def test_clipboard_watcher_passed_text_reaches_queue():
    w, got = _watcher(["お兄ちゃん、どこに行くの？"])
    assert w.poll_once() is True
    w._stop.clear()
    import threading

    t = threading.Thread(target=w._work, daemon=True)
    t.start()
    assert w.wait_idle(timeout=2)
    w.stop()
    assert got == ["お兄ちゃん、どこに行くの？"]


def test_windows_clipboard_reader_source_has_no_powershell():
    import gg_agent.m3_translator.builtin as mod

    with open(mod.__file__, encoding="utf-8") as f:
        src = f.read()
    assert "powershell" not in src.lower()
    assert "Get-Clipboard" not in src


def test_clipboard_reader_error_does_not_kill_worker():
    def boom():
        raise RuntimeError("clipboard busy")

    w = ClipboardWatcher(lambda t: None, reader=boom)
    assert w.poll_once() is False
    assert "clipboard busy" in w.last_error


def test_clipboard_stop_clears_memory_same_text_triggers_again():
    w, _ = _watcher(["第一句台词です", "第一句台词です"])
    assert w.poll_once() is True
    w.stop()
    assert w.poll_once() is True


def test_clipboard_stop_drains_queue_so_paused_texts_are_not_translated():
    # 小助 19:01 裁决：常驻指示点暂停 = stop 清 _last/队列，暂停前的旧句不再补翻
    w, got = _watcher(["第一句台词です", "第二句台词です", "第三句台词です"])
    for _ in range(3):
        assert w.poll_once() is True
    assert w.status()["queued"] == 3
    st = w.stop()
    assert st["queued"] == 0
    assert st["running"] is False
    assert w._queue.unfinished_tasks == 0
    # 暂停后工作线程哪怕再看队列，也没有旧句可翻
    w._stop.clear()
    t = threading.Thread(target=w._work, daemon=True)
    t.start()
    try:
        time.sleep(0.3)
        assert got == []
    finally:
        w.stop()
        t.join(timeout=2)
