r"""全局测试隔离：把 GG_AGENT_CONFIG 钉到临时目录。

sidecar 相关测试会以子进程拉起 server.py，子进程继承本进程环境——
不隔离的话，测试会把真实用户配置（%APPDATA%\gg-agent\workspaces.json）
的「上次工作区」覆盖成 pytest 临时目录（2026-12-24 真机发现）。
"""

import os
import tempfile

_cfg_dir = tempfile.mkdtemp(prefix="gg-agent-tests-")
os.environ["GG_AGENT_CONFIG"] = os.path.join(_cfg_dir, "workspaces.json")
