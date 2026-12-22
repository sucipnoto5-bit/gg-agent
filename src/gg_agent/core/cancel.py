"""协作式取消（issue #57）：长任务在检查点自己停下，不强杀线程。

Python 线程没有安全的强杀手段，外部解压进程可以 kill、下载可以断流、
标准库解压可以逐成员查，但这些都得任务自己配合。所以取消的形状是：
侧车置位一个事件，各层在检查点调 check_cancel()，命中就抛 JobCancelled
一路冒泡到任务层，清理（暂存进隔离区、.part 保留）由各层自己的
finally/钩子做，绝不在取消路径上真删用户文件。

检查点覆盖不到的地方（如实标注，不假装即时）：py7zr 的 extractall
没有逐文件钩子，单包内只能等它返回后在包边界停；已经部署到游戏区
的不回滚（issue #57 的语义），取消请求晚于部署完成时任务记 done
并在 message 里说明。
"""

from __future__ import annotations

from collections.abc import Callable


class JobCancelled(Exception):
    """用户请求取消且任务已在检查点停下。这不是失败，状态记 cancelled。"""


def check_cancel(should_cancel: Callable[[], bool] | None) -> None:
    """should_cancel 为真就抛 JobCancelled；None 表示这条路不支持取消。"""
    if should_cancel is not None and should_cancel():
        raise JobCancelled("任务已取消")
