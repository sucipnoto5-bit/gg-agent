"""诊断：openShare 返回的原始 entries 结构（#40 下载链路排查）。"""

import json
import sys

sys.path.insert(0, "src")
from gg_agent.m1_downloader.pan_engine import PanEngineClient

URL = "https://pan.baidu.com/s/1JAz9ZlrwLpMcjtB5nBxYCw?pwd=1868"

eng = PanEngineClient(["E:/gg-tools/pan-engine.exe", "--data", "E:/gg-tools/pan-data"])
try:
    shares = eng.detect(URL)
    share = shares[0]
    opened = eng.call(
        "openShare",
        link={"provider": share.provider, "id": share.id, "url": share.url},
        pwd=share.pwd,
    )
    print("openShare keys:", list(opened.keys()))
    entries = opened.get("entries", [])
    print(f"entries 总数: {len(entries)}")
    print(json.dumps(entries, ensure_ascii=False, indent=1)[:1500])
    print("sessionId:", opened.get("sessionId", ""))
except Exception as e:
    print(f"失败: {type(e).__name__}: {e}")
finally:
    eng.call("shutdown")
