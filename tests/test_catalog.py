"""#198 第 5 片资源目录：数据、加载、覆盖、搜索链接、API/MCP。"""

import json
import threading
import urllib.request
from pathlib import Path

from gg_agent.agent.mcp_server import handle
from gg_agent.agent.tools import ToolRegistry, Workspace
from gg_agent.catalog import list_sources

ROOT = Path(__file__).resolve().parent.parent


def test_catalog_entries_legal_metadata_only():
    data = list_sources()
    ids = {s["id"] for s in data["sources"]}
    assert {"vndb", "itchio", "renpy", "dlsite", "steam"} <= ids
    for s in data["sources"]:
        assert s["url"].startswith("https://")
        assert s["kind"] in {"metadata", "store", "engine"}
    vndb = next(s for s in data["sources"] if s["id"] == "vndb")
    assert vndb["experimental"] is False  # 已接入 search_resources
    assert all(
        s["experimental"] for s in data["sources"] if s["id"] != "vndb"
    )  # 其余仅链接入口，实验标注
    assert "不分发游戏本体" in data["note"]


def test_catalog_query_fills_search_url():
    data = list_sources(query="海风 来信")
    itch = next(s for s in data["sources"] if s["id"] == "itchio")
    assert "{query}" not in itch["search_url"] and "itch.io/search" in itch["search_url"]


def test_catalog_workspace_override_and_bad_entries(tmp_path):
    cfg = tmp_path / ".gg-agent" / "catalog.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(
        json.dumps(
            {
                "sources": [
                    {"id": "vndb", "name": "我的 VNDB", "url": "https://vndb.org/"},
                    {"id": "evil", "name": "坏条目", "url": "http://example.com/"},
                    {"id": "broken"},
                ]
            }
        ),
        encoding="utf-8",
    )
    data = list_sources(tmp_path)
    names = {s["id"]: s["name"] for s in data["sources"]}
    assert names["vndb"] == "我的 VNDB"
    assert "evil" not in names and "broken" not in names  # 非 https/缺字段丢弃


def test_catalog_packaging_and_mcp_api(tmp_path):
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "catalog_data" in release
    reg = ToolRegistry(Workspace(tmp_path / "ws"))
    r = handle(
        reg,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "resource_catalog", "arguments": {"query": "test"}},
        },
    )
    listed = json.loads(r["result"]["content"][0]["text"])
    assert listed["sources"]

    from gg_agent.server import make_server

    srv, _ = make_server(token="t" * 24, workspace=tmp_path / "ws2", pan_cmd=[])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{srv.server_address[1]}/api/catalog?q=test",
            headers={"X-GG-Token": "t" * 24},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.load(resp)
        assert resp.status == 200 and len(data["sources"]) >= 5
    finally:
        srv.shutdown()
