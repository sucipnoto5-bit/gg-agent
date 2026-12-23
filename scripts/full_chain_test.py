"""全链路验证（#40）：解压→入库游戏区→启动（zip 第 1 步已建好）。"""

import sys
import time
from pathlib import Path

sys.path.insert(0, "src")
from gg_agent.agent.tools import ToolRegistry, Workspace

ws = Workspace("E:/gg-tools/ws-selftest")
reg = ToolRegistry(ws)
game_zip = ws.root / "downloads" / "给我记住！厕所的花子.zip"

# 第 2 步：解压（产品解压调度器）
print("== 第 2 步：解压")
result = reg.extract(str(game_zip), str(ws.root / "extracted"))
print(f"解压完成: {len(result['files'])} 文件, {result['layers']} 层, dest={result['dest']}")

# 第 3 步：入库游戏区（deploy）
print("== 第 3 步：入库游戏区")
dest = Path(result["dest"])
exe_list = list(dest.rglob("*.exe"))
exe_list = [e for e in exe_list if "CrashHandler" not in e.name]
print(f"解压后 exe: {[e.name[:30] for e in exe_list][:3]}")
if exe_list:
    game_root = exe_list[0].parent
    rel = game_root.relative_to(dest.parent)
    deploy = reg.deploy(str(game_root), rel.name)
    print("deploy 完成:", deploy.get("dest", "已入库") if isinstance(deploy, dict) else "已入库")
else:
    print("未找到游戏 exe，中止")
    sys.exit(1)

# 第 4 步：从游戏区启动
print("== 第 4 步：从游戏区启动")
games_dir = ws.root / "games"
exe_list = [e for e in games_dir.rglob("*.exe") if "CrashHandler" not in e.name]
print("游戏区 exe:", [e.name[:30] for e in exe_list][:3])
if exe_list:
    import subprocess

    exe = exe_list[0]
    proc = subprocess.Popen([str(exe)], cwd=str(exe.parent))
    time.sleep(10)
    alive = proc.poll() is None
    print(f"启动 {'成功' if alive else '失败'}（进程存活 10 秒: {alive}）")
    if alive:
        proc.terminate()
        print("测试毕，已关闭游戏进程")
else:
    print("游戏区无 exe")
