"""监控：起引擎让已排队任务继续下载，轮询到全部完成（不 shutdown）。"""

import sys
import time

sys.path.insert(0, "src")
from gg_agent.m1_downloader.pan_engine import PanEngineClient

eng = PanEngineClient(["E:/gg-tools/pan-engine.exe", "--data", "E:/gg-tools/pan-data"])
try:
    deadline = time.time() + 30 * 60
    while time.time() < deadline:
        tasks = eng.call("listTasks")
        entries = tasks if isinstance(tasks, list) else tasks.get("tasks", [])
        if not entries:
            print("任务列表为空（可能需重新添加）")
            sys.exit(1)
        pending = [
            t
            for t in entries
            if t.get("status") not in ("done", "completed", "failed", "error")
        ]
        for t in entries:
            print(
                f"[{t.get('status', '?')}] {t.get('name', '?')} "
                f"{t.get('downloaded', 0)}/{t.get('size', 0)} "
                f"speed={t.get('speed', 0)}",
                flush=True,
            )
        if not pending:
            failed = [t for t in entries if t.get("status") in ("failed", "error")]
            print("全部完成" if not failed else f"有失败任务: {failed}")
            sys.exit(1 if failed else 0)
        time.sleep(20)
    print("监控超时（30 分钟）")
finally:
    pass  # 引擎保持运行，不 shutdown
