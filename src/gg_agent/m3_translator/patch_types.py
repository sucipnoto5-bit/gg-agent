"""补丁类型标注层（issue #38 第 1 项）。

VNDB / 资源站都没有现成的「补丁类型」字段：人工汉化、AI 润色、纯机翻
只能靠文案声明、规则推断或人工标注。这一层把标注做成显式数据结构，
每条标注都带来源与置信度，红线是「未知不冒充人工、AI 补丁永远明标」：
- ``unknown`` 是合法状态，排序与展示都不能把它当人工；
- 文案里没写就不猜，``detect_patch_type`` 只认明确字样；
- 显式声明（站点字段/人工纠正）优先于文案推断，来源如实记录；
- 置信度封顶（D4）：declared/inferred/unknown 上限 0.8，1.0 只留给
  manual 人工确认。调用方自报、文案声明都不能自封满分；脏值
  （NaN/Infinity/布尔/字符串数字）一律回退 0.0，防 NaN 穿透排序。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from enum import StrEnum


class PatchType(StrEnum):
    """补丁翻译类型。rank 只用于排序：人工 > AI 润色 > 未知 > 纯机翻。

    未知排在纯机翻之前不是优待未知——是纯机翻已被明确标注为低质量，
    未知只是还没标注；但未知永远排在已确认的人工/AI 润色之后。
    """

    HUMAN = "human"
    AI_POLISHED = "ai_polished"
    MACHINE = "machine"
    UNKNOWN = "unknown"

    @property
    def label(self) -> str:
        return {
            PatchType.HUMAN: "人工汉化",
            PatchType.AI_POLISHED: "AI 润色",
            PatchType.MACHINE: "纯机翻",
            PatchType.UNKNOWN: "类型未标注",
        }[self]

    @property
    def rank(self) -> int:
        return {
            PatchType.HUMAN: 3,
            PatchType.AI_POLISHED: 2,
            PatchType.UNKNOWN: 1,
            PatchType.MACHINE: 0,
        }[self]

    @classmethod
    def parse(cls, value: object) -> PatchType:
        """宽容解析外部输入（站点字段/GUI）：认不出的回 UNKNOWN，不抛错冒充。"""
        if isinstance(value, cls):
            return value
        if not isinstance(value, str):
            return cls.UNKNOWN
        v = value.strip().lower()
        aliases = {
            "human": cls.HUMAN,
            "人工": cls.HUMAN,
            "人工汉化": cls.HUMAN,
            "人工翻译": cls.HUMAN,
            "精翻": cls.HUMAN,
            "ai_polished": cls.AI_POLISHED,
            "ai润色": cls.AI_POLISHED,
            "ai 润色": cls.AI_POLISHED,
            "machine": cls.MACHINE,
            "机翻": cls.MACHINE,
            "纯机翻": cls.MACHINE,
            "机器翻译": cls.MACHINE,
            "unknown": cls.UNKNOWN,
            "未知": cls.UNKNOWN,
            "": cls.UNKNOWN,
        }
        return aliases.get(v, cls.UNKNOWN)


class EditionKind(StrEnum):
    """发行版形态。补丁装不上最常见的原因是发行版不同（Steam/DL/Package）。"""

    STEAM = "steam"
    DOWNLOAD = "download"  # DL 版（DMM/FANZA/DLsite 等下载发行）
    PACKAGE = "package"  # 实体打包版（光盘/通常版/限定版）
    UNKNOWN = "unknown"

    @property
    def label(self) -> str:
        return {
            EditionKind.STEAM: "Steam 版",
            EditionKind.DOWNLOAD: "DL 下载版",
            EditionKind.PACKAGE: "实体打包版",
            EditionKind.UNKNOWN: "发行版未标注",
        }[self]

    @classmethod
    def parse(cls, value: object) -> EditionKind:
        if isinstance(value, cls):
            return value
        if not isinstance(value, str):
            return cls.UNKNOWN
        v = value.strip().lower()
        aliases = {
            "steam": cls.STEAM,
            "download": cls.DOWNLOAD,
            "dl": cls.DOWNLOAD,
            "dl版": cls.DOWNLOAD,
            "dmm版": cls.DOWNLOAD,
            "dmm": cls.DOWNLOAD,
            "fanza版": cls.DOWNLOAD,
            "dlsite版": cls.DOWNLOAD,
            "下载版": cls.DOWNLOAD,
            "package": cls.PACKAGE,
            "打包版": cls.PACKAGE,
            "实体版": cls.PACKAGE,
            "光盘版": cls.PACKAGE,
            "通常版": cls.PACKAGE,
            "限定版": cls.PACKAGE,
            "初回版": cls.PACKAGE,
            "豪華版": cls.PACKAGE,
            "豪华版": cls.PACKAGE,
            "unknown": cls.UNKNOWN,
            "未知": cls.UNKNOWN,
            "": cls.UNKNOWN,
        }
        return aliases.get(v, cls.UNKNOWN)


AUTO_CONFIDENCE_CAP = 0.8  # 非 manual 来源的置信度上限，与 VNDB 自动匹配置信度同口径


def sanitize_confidence(value: object, source: AnnotationSource) -> float:
    """置信度清洗+封顶：只有真数字能进来，manual 上限 1.0，其余 0.8。

    布尔是 int 子类（isinstance(True, int) 为真）必须先排除；字符串
    数字不认（JSON 里写成字符串多半是上游 bug，认了等于替它圆谎）；
    NaN/Infinity 回退 0.0。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    v = float(value)
    if not math.isfinite(v):
        return 0.0
    cap = 1.0 if source is AnnotationSource.MANUAL else AUTO_CONFIDENCE_CAP
    return min(cap, max(0.0, v))


class AnnotationSource(StrEnum):
    """标注从哪来。declared=站点/文案明说，inferred=规则推断，
    manual=人工纠正，unknown=没标注。展示时要能区分，别把推断当事实。"""

    DECLARED = "declared"
    INFERRED = "inferred"
    MANUAL = "manual"
    UNKNOWN = "unknown"


@dataclass
class PatchAnnotation:
    """一条补丁的类型+发行版标注。

    ``editions`` 为空 = 适用发行版未标注（不是「全发行版通用」），
    兼容检查时只能警告、不能放行成已确认。
    """

    patch_type: PatchType = PatchType.UNKNOWN
    editions: tuple[EditionKind, ...] = ()
    source: AnnotationSource = AnnotationSource.UNKNOWN
    confidence: float = 0.0  # 0..1；manual 上限 1.0，declared/inferred 封顶 0.8
    evidence: str = ""  # 命中的原文片段/字段名，方便人工复核

    def __post_init__(self) -> None:
        self.patch_type = PatchType.parse(self.patch_type)
        raw_editions = self.editions
        if isinstance(raw_editions, (str, EditionKind)):
            raw_editions = (raw_editions,)  # 单个字符串别逐字迭代
        elif not isinstance(raw_editions, (list, tuple)):
            raw_editions = ()
        seen: list[EditionKind] = []
        for e in raw_editions:
            kind = EditionKind.parse(e)
            if kind is not EditionKind.UNKNOWN and kind not in seen:
                seen.append(kind)
        self.editions = tuple(seen)
        if not isinstance(self.source, AnnotationSource):
            try:
                self.source = AnnotationSource(str(self.source))
            except ValueError:
                self.source = AnnotationSource.UNKNOWN
        # 不凭 confidence==1.0 反推人工：source 不是 manual 就封顶 0.8，
        # 历史数据里自报的 1.0 在这里被钳住（界面可提示待人工确认）。
        self.confidence = sanitize_confidence(self.confidence, self.source)
        self.evidence = str(self.evidence or "")
        if self.patch_type is PatchType.UNKNOWN and not self.editions:
            # 什么都没标出来时来源只能是 unknown，不许留假出处
            self.source = AnnotationSource.UNKNOWN
            self.confidence = 0.0

    @property
    def type_label(self) -> str:
        return self.patch_type.label

    @property
    def is_ai(self) -> bool:
        """AI 相关补丁（润色/纯机翻）展示必须明标，GUI 用这个判断。"""
        return self.patch_type in (PatchType.AI_POLISHED, PatchType.MACHINE)

    def to_dict(self) -> dict:
        return {
            "patch_type": self.patch_type.value,
            "patch_type_label": self.type_label,
            "is_ai": self.is_ai,
            "editions": [e.value for e in self.editions],
            "edition_labels": [e.label for e in self.editions],
            "source": self.source.value,
            "confidence": self.confidence,
            "evidence": self.evidence,
        }

    @classmethod
    def from_dict(cls, data: object) -> PatchAnnotation:
        if isinstance(data, cls):
            return data
        if not isinstance(data, dict):
            return cls()
        editions = data.get("editions")
        return cls(
            patch_type=PatchType.parse(data.get("patch_type")),
            editions=editions if isinstance(editions, (list, tuple, str)) else (),
            source=data.get("source") or AnnotationSource.UNKNOWN,
            # 原样透传给 __post_init__ 清洗封顶：这里 `or 0.0` 会把
            # False/"" 洗掉却放行 True/NaN，口径必须只有一处。
            confidence=data.get("confidence"),
            evidence=str(data.get("evidence") or ""),
        )


# 文案类型标注：只认明确字样，顺序即优先级。
# AI 润色必须排在机翻之前（「AI 机翻润色」是润色过的），
# 「非机翻/不是机翻」是否定声明，不能命中机翻。
_AI_POLISHED = re.compile(
    r"AI\s*(?:润色|校对|精修)|机翻\s*(?:润色|校对|精修)|润色版|AI\s*翻译\s*\+\s*人工",
    re.IGNORECASE,
)
_MACHINE = re.compile(r"(?<!非)(?<!不是)纯?机翻|机器翻译|AI\s*(?:直译|翻译)(?!\s*\+)")
_HUMAN = re.compile(r"人工(?:汉化|翻译|精翻)|精翻|汉化组(?:制作|出品)|非机翻|不是机翻")

_EDITION_PATTERNS: tuple[tuple[EditionKind, re.Pattern], ...] = (
    (EditionKind.STEAM, re.compile(r"steam\s*版|steam\s*专用|仅限\s*steam", re.IGNORECASE)),
    (
        EditionKind.DOWNLOAD,
        re.compile(r"DL\s*版|下载版|DMM\s*版|FANZA\s*版|DLsite\s*版", re.IGNORECASE),
    ),
    (
        EditionKind.PACKAGE,
        re.compile(r"打包版|实体版|光盘版|package\s*版|通常版|限定版", re.IGNORECASE),
    ),
)


def detect_patch_type(text: str) -> tuple[PatchType, str]:
    """从文案抽补丁类型，返回 (类型, 命中片段)。没明说回 UNKNOWN。"""
    if not text:
        return PatchType.UNKNOWN, ""
    for pattern, kind in (
        (_AI_POLISHED, PatchType.AI_POLISHED),
        (_MACHINE, PatchType.MACHINE),
        (_HUMAN, PatchType.HUMAN),
    ):
        m = pattern.search(text)
        if m:
            return kind, m.group(0)
    return PatchType.UNKNOWN, ""


def detect_editions(text: str) -> tuple[tuple[EditionKind, ...], str]:
    """从文案抽适用发行版（可多选，如「Steam/DL 版通用」）。"""
    if not text:
        return (), ""
    found: list[EditionKind] = []
    hits: list[str] = []
    for kind, pattern in _EDITION_PATTERNS:
        m = pattern.search(text)
        if m:
            found.append(kind)
            hits.append(m.group(0))
    return tuple(found), "、".join(hits)


def annotate_from_text(text: str) -> PatchAnnotation:
    """文案 → 标注。类型/发行版任一命中即 declared（文案明说），
    置信度封顶 0.8（文案可能写错，满分只留人工确认）；都没命中回 unknown。"""
    patch_type, type_hit = detect_patch_type(text)
    editions, edition_hit = detect_editions(text)
    if patch_type is PatchType.UNKNOWN and not editions:
        return PatchAnnotation()
    evidence = "；".join(h for h in (type_hit, edition_hit) if h)
    return PatchAnnotation(
        patch_type=patch_type,
        editions=editions,
        source=AnnotationSource.DECLARED,
        confidence=AUTO_CONFIDENCE_CAP,
        evidence=evidence,
    )


@dataclass
class Compatibility:
    """补丁与本体（版本+发行版）的兼容结论。人话原因必须给全：
    拦下来时玩家要知道为什么装了可能没用，而不是只看到一个 false。"""

    ok: bool
    reasons: list[str] = field(default_factory=list)  # 不兼容原因（ok=False 时）
    warnings: list[str] = field(default_factory=list)  # 能装但没确认的项

    def to_dict(self) -> dict:
        return {"ok": self.ok, "reasons": self.reasons, "warnings": self.warnings}
