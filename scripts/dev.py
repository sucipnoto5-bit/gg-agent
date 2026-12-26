"""开发模式一键启动：侧车 + 前端，token 自动随机生成，用户不用填。

用法（仓库根目录）:
    uv run python scripts/dev.py [--workspace ~/GG-Agent] [--port 8765]

每次启动用 secrets 随机生成 token，同时传给侧车（GG_AGENT_TOKEN）和
Vite 代理（同名环境变量，代理在服务端注入 X-GG-Token 头）。token 不进
浏览器包、不打印、不落盘。打开 http://127.0.0.1:1420 即用，登录即打开。
Ctrl+C 一起停掉两个进程。
"""

from __future__ import annotations

import argparse
import os
import secrets
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def wait_sidecar_ready(
    port: int, token: str, proc: subprocess.Popen, timeout: float = 25.0
) -> bool:
    """等后端 /health 真正常 200 再启动前端，避免页面先打开闪“后台没有启动成功”。"""
    deadline = time.monotonic() + timeout
    url = f"http://127.0.0.1:{port}/health"
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            req = urllib.request.Request(url, headers={"X-GG-Token": token})
            with urllib.request.urlopen(req, timeout=0.5) as resp:  # noqa: S310 仅本机回环
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.1)
    return False


def build_env(workspace: str, port: int, token: str) -> dict[str, str]:
    env = dict(os.environ)
    env["GG_AGENT_WORKSPACE"] = workspace
    env["GG_AGENT_PORT"] = str(port)
    env["GG_AGENT_TOKEN"] = token
    env["GG_AGENT_SIDECAR_URL"] = f"http://127.0.0.1:{port}"
    src = str(ROOT / "src")
    env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def main() -> int:
    parser = argparse.ArgumentParser(description="GG-Agent 开发模式一键启动")
    parser.add_argument("--workspace", default=str(Path.home() / "GG-Agent"))
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    npm = shutil.which("npm")
    if not npm:
        print("没找到 npm，先装 Node.js。", file=sys.stderr)
        return 1

    token = secrets.token_hex(16)  # 每次启动随机生成，不打印、不落盘
    env = build_env(args.workspace, args.port, token)
    sidecar = subprocess.Popen(
        [sys.executable, "-m", "gg_agent.server"],
        cwd=ROOT,
        env=env,
    )
    frontend = None
    try:
        # 顺序必须是：后端绑定端口并通过 /health → 再启动 Vite/浏览器入口。
        # 以前两者同时拉起，Vite 先就绪时页面首次 /api/status 会连到空端口，
        # 界面就闪“后台没有启动成功”。
        if not wait_sidecar_ready(args.port, token, sidecar):
            print(
                f"后台侧车没有在 25 秒内就绪（端口 {args.port}），前端先不启动；"
                "请看上面的侧车日志。",
                file=sys.stderr,
            )
            return 1
        frontend = subprocess.Popen(
            [npm, "run", "dev"],
            cwd=ROOT / "frontend",
            env=env,
        )
    except KeyboardInterrupt:
        return 0
    print("打开 http://127.0.0.1:1420 即可，不用填任何密钥。Ctrl+C 停止。")
    try:
        return frontend.wait()
    except KeyboardInterrupt:
        return 0
    finally:
        for proc in (frontend, sidecar):
            if proc is not None and proc.poll() is None:
                proc.terminate()
        for proc in (frontend, sidecar):
            if proc is None:
                continue
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
