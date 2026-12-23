"""真游戏全链路验证第一步：百度分享真实下载（#40 大文件实测）。"""

import sys
import time

sys.path.insert(0, "src")
from gg_agent.m1_downloader.pan_engine import PanEngineClient

URL = "https://pan.baidu.com/s/1JAz9ZlrwLpMcjtB5nBxYCw?pwd=1868"
SAVE = "E:/gg-tools/pan-downloads"

eng = PanEngineClient(["E:/gg-tools/pan-engine.exe", "--data", "E:/gg-tools/pan-data"])
try:
    shares = eng.detect(URL)
    if not shares:
        print("未检测到分享链接")
        sys.exit(1)
    share = shares[0]
    print(f"分享: {share.provider} | {share.url} | pwd={share.pwd}")
    task_id = eng.download(share, SAVE)
    print(f"任务已建: {task_id}")
    # 轮询进度直到完成（最多 40 分钟）
    deadline = time.time() + 40 * 60
    while time.time() < deadline:
        tasks = eng.call("listTasks")
        entries = tasks.get("tasks", tasks.get("entries", []))
        for t in entries:
            if t.get("id") == task_id or len(entries) == 1:
                print(
                    f"[{t.get('status', '?')}] {t.get('progress', t.get('percent', '?'))} "
                    f"{t.get('message', '')}",
                    flush=True,
                )
                status = t.get("status", "")
                if status in ("done", "completed", "failed", "error"):
                    print(f"最终状态: {status}")
                    sys.exit(0 if status in ("done", "completed") else 1)
        time.sleep(15)
    print("下载超时（40 分钟）")
finally:
    eng.call("shutdown")
