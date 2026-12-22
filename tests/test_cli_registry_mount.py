"""CLI 注册表挂载回归（issue #75）：注册了的命令必须真能从入口跑。

真子进程走 gg_agent:main 入口（与 console script gg-agent 同一函数），
不 mock：--help 列出注册表命令，mcp 起 stdio server 并应答 initialize。
"""

import json
import os
import subprocess
import sys

ENTRY = "from gg_agent import main; raise SystemExit(main())"


def _run_cli(*args, **kwargs):
    return subprocess.run(
        [sys.executable, "-c", ENTRY, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        **kwargs,
    )


def test_help_lists_registry_commands():
    # cp1252 模拟 Windows 非中文控制台：中文 help 不得 UnicodeEncodeError
    r = _run_cli("--help", env={**os.environ, "PYTHONIOENCODING": "cp1252"})
    assert r.returncode == 0, r.stderr
    assert "mcp" in r.stdout
    assert "pipeline" in r.stdout
    assert "db" in r.stdout


def test_mcp_subcommand_serves_initialize(tmp_path):
    proc = subprocess.Popen(
        [sys.executable, "-c", ENTRY, "mcp", str(tmp_path / "ws")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n"
        )
        proc.stdin.flush()
        resp = json.loads(proc.stdout.readline())
        assert resp["result"]["serverInfo"]["name"] == "gg-agent"
        proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n"
        )
        proc.stdin.flush()
        names = [t["name"] for t in json.loads(proc.stdout.readline())["result"]["tools"]]
        assert "search_resources" in names
    finally:
        proc.stdin.close()
        proc.wait(timeout=10)
    assert proc.returncode == 0, proc.stderr.read()
