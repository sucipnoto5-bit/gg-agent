"""GG-Agent 包入口。

Day1 交付：可运行的 CLI + 版本号 + 子命令骨架。
后续 Day8 接入 Agent loop，Day9 接入 MCP server。
"""

from __future__ import annotations

__version__ = "0.1.0"

__all__ = ["__version__", "main"]


def main(argv: list[str] | None = None) -> int:
    """CLI 入口。

    用法:
        gg-agent --version          显示版本
        gg-agent db init <path>     初始化数据库
        gg-agent db selftest        数据库自检
        gg-agent mcp <root>         启动 stdio MCP server（注册表命令）
        gg-agent pipeline ...       下载/本地包→解压→部署（注册表命令）
        gg-agent --help             帮助
    """
    import argparse
    import sys

    from gg_agent import cli_registry
    from gg_agent.core import db

    # Windows 非中文控制台（cp1252 等）下中文 help/输出会 UnicodeEncodeError；
    # 统一 utf-8，编不出的字符替换而不是崩。mcp stdio 本来就要求 utf-8。
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        prog="gg-agent",
        description="GG-Agent (GalGame Agent): AI Agent 一站式 galgame 工作台",
    )
    parser.add_argument("--version", action="version", version=f"gg-agent {__version__}")

    sub = parser.add_subparsers(dest="cmd")

    # db 子命令
    db_p = sub.add_parser("db", help="数据库操作")
    db_sub = db_p.add_subparsers(dest="db_cmd")
    db_init = db_sub.add_parser("init", help="初始化数据库")
    db_init.add_argument("path", help="数据库文件路径")
    db_sub.add_parser("selftest", help="数据库自检（临时库）")

    # 注册表命令（cli_registry）：新命令注册进来即可，不改 main()。
    # 参数原样透传给注册函数（list[str]），各自解析。
    for name, (help_text, _fn) in sorted(cli_registry.COMMANDS.items()):
        cmd_p = sub.add_parser(name, help=help_text)
        cmd_p.add_argument("rest", nargs=argparse.REMAINDER)

    args = parser.parse_args(argv)

    if args.cmd in cli_registry.COMMANDS:
        return cli_registry.COMMANDS[args.cmd][1](args.rest)

    if args.cmd == "db":
        if args.db_cmd == "init":
            with db.connect(args.path) as conn:
                ver = db.get_schema_version(conn)
                tables = sorted(
                    r["name"]
                    for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
                    if r["name"] != "sqlite_sequence"
                )
            print(f"✓ 数据库初始化完成 (schema v{ver}): {args.path}")
            print(f"  表: {tables}")
            return 0
        elif args.db_cmd == "selftest":
            import tempfile

            with tempfile.TemporaryDirectory() as tmpdir:
                import os

                tmp = os.path.join(tmpdir, "selftest.db")
                with db.connect(tmp) as conn:
                    lid = db.log_op(conn, "core", "selftest", target="schema", status="success")
                    ver = db.get_schema_version(conn)
                    cnt = conn.execute("SELECT COUNT(*) FROM op_log").fetchone()[0]
                print(f"✓ 数据库自检通过 (schema v{ver})")
                print(f"  op_log 写入测试 id={lid}, 行数={cnt}")
                return 0
        else:
            db_p.print_help()
            return 1

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
