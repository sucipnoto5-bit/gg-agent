"""路线A：找现成中文（Day 11，issue #38 补标注层）。

流程固化：搜索词 → 资源站搜索（fetch 可注入）→ 解析分享链接+提取码 →
补丁类型/发行版标注（patch_types）→ 质量排序（类型 > 通关验证 >
发行版/版本匹配 > 下载量）→ 兼容检查（版本 + 发行版，人话说明）。

在线数据源本身还没接（等 Sato 拍板与站点许可，issue #38 第 3 项）；
这里只做数据结构与纯逻辑，fetch 注入什么就排什么，不假装有源。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from gg_agent.m3_translator.patch_types import (
    AnnotationSource,
    Compatibility,
    EditionKind,
    PatchAnnotation,
    PatchType,
    annotate_from_text,
)

# 常见网盘链接形态（夸克/百度/123/Mega）
_PAN_URL = re.compile(
    r"(?:https?://)?(?:pan\.quark\.cn|pan\.baidu\.com|www\.(?:123pan|123865)\.com|mega\.nz|www\.alipan\.com|drive\.uc\.cn|cloud\.189\.cn|yun\.139\.com|115\.com|drive\.google\.com|onedrive\.live\.com|1drv\.ms|www\.dropbox\.com|mypikpak\.com|pan\.xunlei\.com)"
    r"/[^\s\u4e00-\u9fff\u3010\u3011\uff0c\u3002\"']+",
    re.IGNORECASE,
)
# 提取码常见标注：提取码:xxxx / 提取码：xxxx / 密码:xxxx
_PWD = re.compile(r"(?:提取码|密码|访问码|pwd)\s*[:：]?\s*([0-9a-zA-Z]{4,8})")


@dataclass
class PatchResource:
    """一条汉化/中文版资源。verified=社区通关验证；downloads=站点热度。

    annotation 是补丁类型标注层（人工/AI 润色/纯机翻/未知 + 适用发行版）；
    没标注就是 unknown，展示与排序都不许冒充人工（issue #38 红线）。
    """

    name: str
    urls: list[str] = field(default_factory=list)
    pwd: str = ""
    version: str = ""
    verified: bool = False
    downloads: int = 0
    source: str = ""
    annotation: PatchAnnotation = field(default_factory=PatchAnnotation)

    @property
    def patch_type(self) -> PatchType:
        return self.annotation.patch_type

    @property
    def editions(self) -> tuple[EditionKind, ...]:
        return self.annotation.editions

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "urls": self.urls,
            "pwd": self.pwd,
            "version": self.version,
            "verified": self.verified,
            "downloads": self.downloads,
            "source": self.source,
            "annotation": self.annotation.to_dict(),
        }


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


def check_patch_compatibility(
    patch: PatchResource,
    *,
    game_version: str = "",
    game_edition: EditionKind | str = EditionKind.UNKNOWN,
) -> Compatibility:
    """版本 + 发行版双查。发行版对不上直接拦（装了大概率没效果），
    任一侧未标注只警告不拦——没标注不等于不兼容，但也不能说已确认。"""
    reasons: list[str] = []
    warnings: list[str] = []
    edition = EditionKind.parse(game_edition)
    if game_version and patch.version:
        if not patch_covers(game_version, patch.version):
            reasons.append(
                f"补丁版本 {patch.version} 低于本体版本 {game_version}，覆盖上去可能文本错位或闪退"
            )
    elif game_version and not patch.version:
        warnings.append("补丁没标注适用本体版本，版本兼容未确认")
    if patch.editions and edition is not EditionKind.UNKNOWN:
        if edition not in patch.editions:
            applies = "、".join(e.label for e in patch.editions)
            reasons.append(
                f"补丁适用于{applies}，你的本体是{edition.label}，"
                "发行版不同装了大概率没效果（文件布局/入口不同）"
            )
    elif patch.editions:
        applies = "、".join(e.label for e in patch.editions)
        warnings.append(f"补丁标注适用于{applies}，但本体发行版未知，未能核对")
    elif edition is not EditionKind.UNKNOWN:
        warnings.append("补丁没标注适用发行版，发行版兼容未确认")
    if patch.patch_type is PatchType.UNKNOWN:
        warnings.append("补丁类型未标注（人工/AI/机翻未知），别默认当人工汉化")
    return Compatibility(ok=not reasons, reasons=reasons, warnings=warnings)


def quality_key(
    r: PatchResource,
    game_version: str = "",
    game_edition: EditionKind | str = EditionKind.UNKNOWN,
) -> tuple[int, int, int, int, int]:
    """排序键（降序）：补丁类型 > 通关验证 > 发行版匹配 > 版本匹配 > 下载量。

    类型优先是 issue #38 的口径：人工 > AI 润色 > 未知 > 纯机翻，
    未知不冒充人工。发行版明确对不上排到所有对得上/未标注之后。
    """
    edition = EditionKind.parse(game_edition)
    if r.editions and edition is not EditionKind.UNKNOWN:
        edition_ok = 2 if edition in r.editions else 0
    else:
        edition_ok = 1  # 任一侧未标注：中立，不奖不罚
    ver_ok = 1 if not game_version or patch_covers(game_version, r.version) else 0
    return (
        r.patch_type.rank,
        1 if r.verified else 0,
        edition_ok,
        ver_ok,
        r.downloads,
    )


def _annotation_from_item(item: dict, text: str) -> PatchAnnotation:
    """标注优先级：显式 annotation dict > patch_type/editions 字段 > 文案推断。

    显式字段是站点声明（declared，置信度封顶 0.8，自报不封满分），
    文案抽取同封顶；manual=True 表示人工纠正，来源记 manual、才给 1.0。
    """
    if isinstance(item.get("annotation"), dict):
        return PatchAnnotation.from_dict(item["annotation"])
    if item.get("patch_type") is not None or item.get("editions"):
        return PatchAnnotation(
            patch_type=PatchType.parse(item.get("patch_type")),
            editions=tuple(EditionKind.parse(e) for e in item.get("editions") or []),
            source=AnnotationSource.MANUAL if item.get("manual") else AnnotationSource.DECLARED,
            confidence=1.0 if item.get("manual") else 0.8,
            evidence="patch_type/editions 字段",
        )
    return annotate_from_text(text or str(item.get("name") or ""))


def search_localization(
    title: str,
    fetch,
    *,
    game_version: str = "",
    game_edition: EditionKind | str = EditionKind.UNKNOWN,
    max_results: int = 20,
) -> list[PatchResource]:
    """搜索现成中文资源并按质量排序。fetch(标题)->list[dict] 可注入（测试/换站）。

    fetch 返回的每条 dict 支持：name/urls/pwd/version/verified/downloads/source，
    以及标注字段 patch_type/editions/annotation（缺省从 text/name 文案抽）。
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
                annotation=_annotation_from_item(item, text),
            )
        if res.urls:
            results.append(res)
    results.sort(
        key=lambda x: quality_key(x, game_version, game_edition),
        reverse=True,
    )
    return results[:max_results]
