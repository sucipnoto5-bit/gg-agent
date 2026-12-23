"""python -m gg_agent 入口（#101 内置 MCP server 以此形态挂载）。

注：#96 ACP 内核也新增了同名文件，合并时保留一份即可，内容等价。
"""

from gg_agent import main

if __name__ == "__main__":
    raise SystemExit(main())
