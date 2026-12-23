"""Luna 中文化输出自动验证（#40，无人工点击）：
WS 收原文 + 剪贴板轮询译文。"""

import ctypes
import sys
import time

sys.path.insert(0, "src")
from gg_agent.m3_translator.luna_ws import LunaWsConsumer

kernel32 = ctypes.windll.kernel32
user32 = ctypes.windll.user32


def get_clipboard() -> str:
    if not user32.OpenClipboard(0):
        return ""
    try:
        h = user32.GetClipboardData(13)  # CF_UNICODETEXT
        if not h:
            return ""
        p = kernel32.GlobalLock(h)
        if not p:
            return ""
        try:
            size = kernel32.GlobalSize(h)
            return ctypes.wstring_at(p, size // 2).rstrip("\x00")
        except Exception:
            return ""
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


texts: list[str] = []
consumer = LunaWsConsumer(2333, on_text=lambda t: texts.append(t))
consumer.start()

last_clip = ""
trans_snips: list[str] = []
print("== 采集 120 秒（WS 原文 + 剪贴板译文）", flush=True)
deadline = time.time() + 120
while time.time() < deadline:
    time.sleep(5)
    clip = get_clipboard()
    if clip and clip != last_clip and len(clip) > 1:
        last_clip = clip
        trans_snips.append(clip)
        print(f"[剪贴板新译文] {clip[:60]}", flush=True)
    left = int(deadline - time.time())
    if left % 30 < 5:
        msg = f"WS 原文 {len(texts)} 条 / 剪贴板译文 {len(trans_snips)} 条"
        print(f"[{120 - left}s] {msg}", flush=True)
consumer.stop()

print("== 结果")
print(f"WS 原文 {len(texts)} 条:")
for t in texts[:8]:
    print("  -", t[:50])
print(f"剪贴板译文 {len(trans_snips)} 条:")
for t in trans_snips[:8]:
    print("  -", t[:60])
with open("E:/GG-Agent/scripts/luna_captured.txt", "w", encoding="utf-8") as f:
    f.write("=== 原文 ===\n" + "\n".join(texts) + "\n=== 译文 ===\n" + "\n".join(trans_snips))
has_cjk = any("\u4e00" <= ch <= "\u9fff" for t in trans_snips for ch in t)
print("剪贴板含中文:", has_cjk)
