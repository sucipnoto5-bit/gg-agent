"""自研轻量 MCP server：网页抓取 fetch + 文件系统（限工作区）（issue #101）。

不引重依赖：fetch 用 urllib + html.parser 转纯文本，限响应大小；
文件系统所有路径 resolve 后必须落在工作区根内，穿越一律拒绝。
写文件是破坏性能力：fs_write 必须先 fs_plan 出计划卡、用户确认
拿到一次性 token 才执行（#179 同一套门），无 token 一律拒绝。
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

MAX_FETCH_BYTES = 2_000_000
MAX_TEXT_CHARS = 50_000
MAX_READ_BYTES = 1_000_000


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip and data.strip():
            self.parts.append(data.strip())


def fetch_url(url: str, max_chars: int = MAX_TEXT_CHARS) -> dict:
    if not re.match(r"^https?://", url or ""):
        raise ValueError("只接受 http/https URL")
    req = urllib.request.Request(url, headers={"User-Agent": "gg-agent-fetch/0.1"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read(MAX_FETCH_BYTES + 1)
        ctype = resp.headers.get_content_type()
        final_url = resp.geturl()
    truncated = len(raw) > MAX_FETCH_BYTES
    text = raw[:MAX_FETCH_BYTES].decode("utf-8", errors="replace")
    if "html" in ctype:
        parser = _TextExtractor()
        parser.feed(text)
        text = "\n".join(parser.parts)
    return {
        "url": final_url,
        "content_type": ctype,
        "truncated": truncated or len(text) > max_chars,
        "text": text[:max_chars],
    }


class WorkspaceFs:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()

    def _resolve(self, rel: str) -> Path:
        if not isinstance(rel, str) or "\x00" in rel:
            raise ValueError("路径必须是非空字符串")
        target = (self.root / rel).resolve()
        if target != self.root and self.root not in target.parents:
            raise ValueError(f"路径越界，拒绝：{rel}")
        return target

    def list_dir(self, rel: str = ".") -> dict:
        target = self._resolve(rel)
        if not target.is_dir():
            raise ValueError(f"不是目录：{rel}")
        entries = [
            {
                "name": p.name,
                "kind": "dir" if p.is_dir() else "file",
                "size": p.stat().st_size if p.is_file() else None,
            }
            for p in sorted(target.iterdir(), key=lambda p: p.name)
        ]
        return {"path": rel, "entries": entries}

    def read_file(self, rel: str) -> dict:
        target = self._resolve(rel)
        if not target.is_file():
            raise ValueError(f"不是文件：{rel}")
        raw = target.read_bytes()[: MAX_READ_BYTES + 1]
        return {
            "path": rel,
            "truncated": len(raw) > MAX_READ_BYTES,
            "text": raw[:MAX_READ_BYTES].decode("utf-8", errors="replace"),
        }

    def write_file(self, rel: str, content: str) -> dict:
        target = self._resolve(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return {"path": rel, "bytes": len(content.encode("utf-8"))}

    def search(self, query: str, rel: str = ".") -> dict:
        base = self._resolve(rel)
        hits = []
        for p in base.rglob("*"):
            if len(hits) >= 100:
                break
            if p.is_file() and query.lower() in p.name.lower():
                hits.append(p.relative_to(self.root).as_posix())
        return {"query": query, "hits": hits}


def _tool(name, description, properties, required):
    return {
        "name": name,
        "description": description,
        "inputSchema": {"type": "object", "properties": properties, "required": required},
    }


FETCH_TOOLS = [
    _tool(
        "fetch_url",
        "抓取公开网页转纯文本",
        {"url": {"type": "string"}, "max_chars": {"type": "integer"}},
        ["url"],
    )
]

FS_TOOLS = [
    _tool("fs_list", "列工作区目录", {"path": {"type": "string"}}, []),
    _tool("fs_read", "读工作区文件（限 1MB）", {"path": {"type": "string"}}, ["path"]),
    _tool(
        "fs_plan",
        "为 fs_write 出计划卡（只出计划不写、不含 token）；用户确认后拿 token 再 fs_write",
        {"path": {"type": "string"}, "content": {"type": "string"}},
        ["path", "content"],
    ),
    _tool(
        "fs_write",
        "写工作区文件（破坏性）：必须带 fs_plan 的计划卡与用户确认的一次性 token",
        {
            "path": {"type": "string"},
            "content": {"type": "string"},
            "plan": {"type": "object"},
            "confirmation_token": {"type": "string"},
        },
        ["path", "content", "plan", "confirmation_token"],
    ),
    _tool(
        "fs_search",
        "按文件名搜索工作区",
        {"query": {"type": "string"}, "path": {"type": "string"}},
        ["query"],
    ),
]


def make_handler(kind: str, root: str | Path | None = None):
    fs = WorkspaceFs(root) if kind == "fs" else None
    tools = FETCH_TOOLS if kind == "fetch" else FS_TOOLS
    server_name = "gg-fetch" if kind == "fetch" else "gg-filesystem"

    def call(name: str, args: dict):
        if kind == "fetch" and name == "fetch_url":
            return fetch_url(args["url"], int(args.get("max_chars") or MAX_TEXT_CHARS))
        if kind == "fs":
            if name == "fs_list":
                return fs.list_dir(args.get("path") or ".")
            if name == "fs_read":
                return fs.read_file(args["path"])
            if name == "fs_plan":
                from gg_agent.agent.tools import ToolRegistry, Workspace

                content = args.get("content", "")
                return ToolRegistry(Workspace(fs.root)).action_plan(
                    "fs_write",
                    {
                        "path": args["path"],
                        "content_sha256": hashlib.sha256(content.encode()).hexdigest(),
                    },
                )
            if name == "fs_write":
                from gg_agent.agent.tools import ToolRegistry, Workspace

                content = args.get("content", "")
                params = {
                    "path": args["path"],
                    "content_sha256": hashlib.sha256(content.encode()).hexdigest(),
                }
                ToolRegistry(Workspace(fs.root))._verify_gate(
                    "fs_write",
                    params,
                    args.get("plan"),
                    str(args.get("confirmation_token") or ""),
                )
                return fs.write_file(args["path"], content)
            if name == "fs_search":
                return fs.search(args["query"], args.get("path") or ".")
        raise ValueError(f"unknown tool {name}")

    def handle(msg: dict) -> dict | None:
        method, rid = msg.get("method"), msg.get("id")
        if rid is None:
            return None
        try:
            if method == "initialize":
                result = {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": server_name, "version": "0.1.0"},
                }
            elif method == "tools/list":
                result = {"tools": tools}
            elif method == "tools/call":
                p = msg.get("params", {})
                out = call(p.get("name"), p.get("arguments", {}))
                result = {
                    "content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}]
                }
            elif method == "ping":
                result = {}
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {"code": -32601, "message": f"unknown method {method}"},
                }
        except Exception as e:
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}],
                },
            }
        return {"jsonrpc": "2.0", "id": rid, "result": result}

    return handle


def serve_extra(kind: str, root: str | Path | None = None, stdin=None, stdout=None) -> None:
    handle = make_handler(kind, root)
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    for stream in (stdin, stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    for line in stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            reply = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "parse error"},
            }
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()
            continue
        reply = handle(msg) if isinstance(msg, dict) else None
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()
