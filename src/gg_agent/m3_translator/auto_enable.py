"""issue #103 编排：VNDB 判定 → 自动选翻译路线 → 自动启用。

零件（VNDB 判定、内置翻译层、Luna WS 消费端）都在，这里只做"按开关"：
游戏入库/启动前调一次，判定有中文资源就自动启用对应路线——
内置翻译层优先（开了后端即可自动翻），Luna WS 次之；没有中文资源就
如实返回"该游戏暂无中文方案"，不假装、不硬开。

纯函数 ``decide_cn_route`` 不碰网络不碰库，方便单测；``auto_enable``
是编排入口，把 KanaClient 的 MatchResult 变成结论。
"""

from __future__ import annotations

from gg_agent.m3_translator.patch_types import EditionKind
from gg_agent.m3_translator.vndb import ReleaseInfo

# status：matched / no_cn / not_found / ambiguous / degraded / rate_limited
ROUTE_BUILTIN = "builtin"
ROUTE_LUNA = "luna_ws"


def _classify_releases(releases: list[ReleaseInfo]) -> dict:
    """把 release 列表按中文资源分桶。官方中文 > 汉化补丁 > 机翻。"""
    official: list[ReleaseInfo] = []
    patch: list[ReleaseInfo] = []
    mtl: list[ReleaseInfo] = []
    for r in releases:
        zh = [lang for lang in r.languages if lang.lower().startswith("zh")]
        if not zh:
            continue
        if r.patch is True:
            patch.append(r)
        elif r.official is True:
            official.append(r)
        if any(lang.lower().startswith("zh") for lang in r.mtl_languages):
            mtl.append(r)
    return {"official": official, "patch": patch, "mtl": mtl}


def decide_cn_route(releases: list[ReleaseInfo], builtin_ready: bool) -> dict:
    """判定中文资源并选路线。builtin_ready=已有启用的内置后端。

    返回 {cn, kinds, route, detail}；cn=False 时 route 为空、detail 如实。
    """
    buckets = _classify_releases(releases)
    kinds = [k for k in ("official", "patch", "mtl") if buckets[k]]
    if not kinds:
        return {
            "cn": False,
            "kinds": [],
            "route": "",
            "detail": "VNDB 发行版里没有中文（zh-Hans/zh-Hant）记录，该游戏暂无中文方案",
        }
    # 内置翻译层优先：不挑资源形态，它翻的是运行时原文，官方/补丁/机翻都适用；
    # 只有内置后端没就绪才推荐 Luna 路线。
    route = ROUTE_BUILTIN if builtin_ready else ROUTE_LUNA
    labels = {"official": "官方中文", "patch": "汉化补丁", "mtl": "机翻资源"}
    detail = "VNDB 检测到中文资源：" + "、".join(labels[k] for k in kinds)
    if route == ROUTE_BUILTIN:
        detail += "；已自动启用内置翻译层"
    else:
        detail += "；内置翻译后端未就绪，建议启用 LunaTranslator 路线"
    return {"cn": True, "kinds": kinds, "route": route, "detail": detail}


def match_to_route(match: dict, builtin_ready: bool) -> dict:
    """KanaClient.find_game().to_dict() → 编排结论。失败/无方案都如实。"""
    status = match.get("status")
    if status == "matched":
        pass
    elif status == "not_found":
        return {
            "status": status,
            "cn": False,
            "route": "",
            "enabled": False,
            "detail": "VNDB 没找到标题足够接近的条目，无法判定中文方案（可人工绑定后再试）",
        }
    elif status == "ambiguous":
        return {
            "status": status,
            "cn": False,
            "route": "",
            "enabled": False,
            "detail": "多个候选标题接近，不自动绑定；人工选定后可重试自动启用",
        }
    elif status == "rate_limited":
        return {
            "status": status,
            "cn": False,
            "route": "",
            "enabled": False,
            "retry_after": match.get("retry_after"),
            "detail": f"VNDB 限流中，稍后自动重试：{match.get('detail')}",
        }
    else:  # degraded
        return {
            "status": status,
            "cn": False,
            "route": "",
            "enabled": False,
            "detail": f"连不上 VNDB，无法判定：{match.get('detail')}",
        }
    releases = [
        ReleaseInfo(
            id=r["id"],
            title=r["title"],
            alttitle=r.get("alttitle", ""),
            languages=tuple(r.get("languages", ())),
            patch=r.get("patch"),
            official=r.get("official"),
            mtl_languages=tuple(r.get("mtl_languages", ())),
            edition_kind=EditionKind.parse(r.get("edition_kind")),
        )
        for r in match.get("releases", [])
    ]
    verdict = decide_cn_route(releases, builtin_ready)
    return {
        "status": "matched",
        "vndb_id": (match.get("vn") or {}).get("id", ""),
        **verdict,
    }
