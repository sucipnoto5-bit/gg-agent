import sys

from gg_agent import main as cli_main
from gg_agent.server import main

if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] in {"mcp", "mcp-fetch", "mcp-fs"}:
        raise SystemExit(cli_main(args))
    raise SystemExit(main())
