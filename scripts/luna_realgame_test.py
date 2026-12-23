"""Luna 真游戏出中文验证（#40）：WS 消费端采集 Luna 原文流，跑 90 秒。"""

import sys
import time

sys.path.insert(0, "src")
from gg_agent.m3_translator.luna_ws import LunaWsConsumer, probe

print("== 1. 探活 Luna 网络服务（ws://127.0.0.1:2333）")
probe_result = probe(2333)
print("probe:", probe_result)

texts: list[str] = []
consumer = LunaWsConsumer(2333, on_text=lambda t: texts.append(t))
print("== 2. 启动 WS 消费端，采集 90 秒（去游戏里点对话出文本）")
consumer.start()
deadline = time.time() + 90
while time.time() < deadline:
    time.sleep(15)
    print(f"[{90 - int(deadline - time.time())}s] 已收 {len(texts)} 条", flush=True)
consumer.stop()

print("== 3. 采集结果")
print(f"共 {len(texts)} 条原文")
for t in texts[:10]:
    print(f"  - {t[:60]}")
if texts:
    with open("E:/GG-Agent/scripts/luna_captured.txt", "w", encoding="utf-8") as f:
        f.write("\n".join(texts))
    print("已存 luna_captured.txt")
