"""路线A：找现成中文（Day 11）。

流程固化：搜索词 → 资源站搜索（fetch 可注入）→ 解析分享链接+提取码 →
质量排序（通关验证 > 版本匹配 > 下载量）→ 版本兼容检查（存档兼容）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# 常见网盘链接形态（夸克/百度/123/Mega）
_PAN_URL = re.compile(
    r"(?:https?://)?(?:pan\.quark\.cn|pan\.baidu\.com|www\.(?:123pan|123865)\.com|mega\.nz)"
    r"/[^\s\u4e00-\u9fff\u3010\u3011\uff0c\u3002\"']+",
    re.IGNORECASE,
)
# 提取码常见标注：提取码:xxxx / 提取码：xxxx / 密码:xxxx
_PWD = re.compile(r"(?:提取码|密码|访问码|pwd)\s*[:：]?\s*([0-9a-zA-Z]{4,8})")


@dataclass
class PatchResource:
    """一条汉化/中文版资源。verified=社区通关验证；downloads=站点热度。"""

    name: str
    urls: list[str] = field(default_factory=list)
    pwd: str = ""
    version: str = ""
    verified: bool = False
    downloads: int = 0
    source: str = ""


def parse_share_text(text: str) -> tuple[list[str], str]:
    """从资源站文案里抽网盘链接与提取码（找得到的才收）。"""
    urls = [m.group(0).rstrip(".，。、") for m in _PAN_URL.finditer(text)]
    pwd_m = _PWD.search(text)
    return urls, (pwd_m.group(1) if pwd_m else "")


def parse_version(v: str) -> tuple[int, ...]:
    """'v1.3.1'/'1.3.1' → (1,3,1)；解析不了的回 (0,)。"""
    m = re.search(r"\d+(?:\.\d+)*", v)
    return tuple(int(x) for x in m.group(0).split(".")) if m else (0,)


def patch_covers(base: str, patch: str) -> bool:
    """版本兼容：补丁版本 >= 本体版本才可用（v1.0 本体配 v1.3.1 补丁 OK，反之不行）。

    存档兼容的常见前提是补丁向后覆盖本体版本；同大版本内小版本差一位视为兼容，
    跨大版本（主版本号不同且补丁更低）直接不兼容。
    """
    b, p = parse_version(base), parse_version(patch)
    if b == (0,) or p == (0,):
        return False
    pad = max(len(b), len(p))
    b += (0,) * (pad - len(b))
    p += (0,) * (pad - len(p))
    return p >= b


def quality_key(r: PatchResource, game_version: str = "") -> tuple[int, int, int]:
    """排序键：通关验证 > 版本匹配（补丁能覆盖本体）> 下载量。降序用。"""
    ver_ok = 1 if not game_version or patch_covers(game_version, r.version) else 0
    return (1 if r.verified else 0, ver_ok, r.downloads)


def search_localization(
    title: str, fetch, *, game_version: str = "", max_results: int = 20
) -> list[PatchResource]:
    """搜索现成中文资源并按质量排序。fetch(标题)->list[dict] 可注入（测试/换站）。

    fetch 返回的每条 dict 支持：name/urls/pwd/version/verified/downloads/source。
    """
    results: list[PatchResource] = []
    for item in fetch(title) or []:
        if isinstance(item, PatchResource):
            res = item
        else:
            text = item.get("text", "")
            urls, pwd = parse_share_text(text)
            urls = item.get("urls", urls)
            res = PatchResource(
                name=item.get("name", ""),
                urls=urls,
                pwd=item.get("pwd", pwd),
                version=item.get("version", ""),
                verified=bool(item.get("verified", False)),
                downloads=int(item.get("downloads", 0)),
                source=item.get("source", ""),
            )
        if res.urls:
            results.append(res)
    results.sort(key=lambda x: quality_key(x, game_version), reverse=True)
    return results[:max_results]
