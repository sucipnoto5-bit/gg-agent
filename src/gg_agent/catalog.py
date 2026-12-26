"""资源目录（#198 第 5 片）：合法官方/社区索引入口。

只提供元数据与跳转链接，不分发游戏本体、不抓取盗版站。
experimental 条目仅链接入口，尚未接入站内搜索，如实标注。
数据随包 catalog_data/sources.json，用户可在工作区
.gg-agent/catalog.json 覆盖/增删（同 id 覆盖）。
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

_DATA = Path(__file__).resolve().parent / "catalog_data" / "sources.json"
_KINDS = {"metadata", "store", "engine"}


def _load_file(path: Path) -> list[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    sources = data.get("sources") if isinstance(data, dict) else None
    if not isinstance(sources, list):
        return []
    out = []
    for item in sources:
        if not isinstance(item, dict):
            continue
        if not all(isinstance(item.get(k), str) and item[k] for k in ("id", "name", "url")):
            continue
        if not item["url"].startswith("https://"):
            continue
        out.append(
            {
                "id": item["id"],
                "name": item["name"],
                "kind": item.get("kind") if item.get("kind") in _KINDS else "store",
                "url": item["url"],
                "search_url": item.get("search_url")
                if isinstance(item.get("search_url"), str)
                else "",
                "description": item.get("description")
                if isinstance(item.get("description"), str)
                else "",
                "experimental": bool(item.get("experimental", True)),
            }
        )
    return out


def list_sources(workspace_root: str | Path | None = None, query: str = "") -> dict:
    merged: dict[str, dict] = {s["id"]: s for s in _load_file(_DATA)}
    if workspace_root is not None:
        for source in _load_file(Path(workspace_root) / ".gg-agent" / "catalog.json"):
            merged[source["id"]] = source
    sources = list(merged.values())
    if query:
        for source in sources:
            template = source["search_url"]
            source["search_url"] = (
                template.replace("{query}", quote(query)) if template else source["url"]
            )
    return {
        "sources": sources,
        "note": "合法官方/社区索引入口，只提供元数据与跳转，不分发游戏本体；"
        "实验标注的条目仅链接入口、未接入站内搜索。",
    }
