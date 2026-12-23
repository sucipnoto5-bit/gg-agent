"""PyInstaller 入口：打包后的侧车可执行文件从这里启动。

与 `python -m gg_agent.server` 等价，单独成文件是因为 PyInstaller
需要一个脚本入口，且不能把包内模块当 __main__ 直接冻。
"""

from gg_agent.server import main

if __name__ == "__main__":
    raise SystemExit(main())
