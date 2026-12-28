"""诊断2：把目录条目直接传 addShareTasks，看引擎收不收。"""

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
    entries = opened.get("entries", [])
    print(f"entries 总数: {len(entries)}")
    r = eng.call(
        "addShareTasks",
        entries=entries,
        saveDir="E:/gg-tools/pan-downloads",
        sessionId=opened["sessionId"],
        repeatBatch="",
    )
    print("addShareTasks(含目录) 结果:", r)
except Exception as e:
    print(f"失败: {type(e).__name__}: {e}")
finally:
    eng.call("shutdown")
