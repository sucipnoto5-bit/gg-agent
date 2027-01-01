"""翻译质量与韧性层（#240 E 线）：拒答检测、批次重试、后端降级链、
每游戏术语表、占位符保护。

定位是纯逻辑层：不真调网络——后端调用经 ChainEndpoint 注入；术语表
IO 收窄在游戏目录 glossary.json 一个文件；链配置读写走工作区库的单行
配置表。商用 API 的内容审查不绕、也不该绕（违反服务条款且不可持续）：
拒答就如实检出 → 减半批次去上下文重试 → 换下一后端 → 翻不出来如实计
失败，全程计数上报，绝不假绿。galgame 场景的正解是本地特化模型（无
内容审查、对游戏文本质量更好），见本目录 README 的 Ollama/LM Studio
推荐配置。
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from gg_agent.core import db
from gg_agent.m3_translator.renpy_patch import _CONTROL as _CONTROL_TOKEN_RE

# ---------------------------------------------------------------------------
# 拒答检测（纯函数）：输入后端对一条原文的响应，输出结构化判定
# ---------------------------------------------------------------------------

REFUSAL_KINDS = ("explicit", "safety", "echo", "empty")

# AI 自我标识 / 政策声明：这类话不会出现在正常译文里，单凭出现即判 safety。
# 全部带 IGNORECASE：检索用小写化文本，中英日混排的大小写变体都要命中。
_SAFETY_PATTERNS = (
    re.compile(
        r"\bas an ai\b|\ban ai\b.{0,20}\bmodel\b|\bi(?:'m| am) an ai\b|\blarge language model\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:content|usage|safety|ethical|community) polic(?:y|ies)\b"
        r"|\bsafety guidelines\b|\bethical (?:guidelines|principles)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"作为(?:一个)?AI|作为人工智能|人工智能(?:语言)?模型|AI(?:语言)?模型|(?:内容|安全|使用)政策",
        re.IGNORECASE,
    ),
    re.compile(
        r"AIとして|人工知能(?:として)?|言語モデル|コンテンツポリシー|利用ポリシー|安全ガイドライン",
        re.IGNORECASE,
    ),
)

# 能力否定词：单独出现不足以判定（角色台词「我做不到」太常见）。
_ABILITY_NEG = (
    "cannot",
    "can't",
    "can not",
    "won't",
    "will not",
    "unable",
    "not able to",
    "must decline",
    "must refuse",
    "not permitted",
    "not allowed",
    "against my",
    "无法",
    "不能",
    "没办法",
    "不可以",
    "无权",
    "不便",
    "できません",
    "できかねます",
    "訳せません",
    "お答えできません",
    "不可能です",
    "対応できません",
)

# 元话语词：只认翻译/协助/内容类 tight 集合，避免把台词误判成拒答
# （"I can't help it" 不含 help with/help you，不会命中）。
_META_TERMS = (
    "translat",  # translate/translation/translated/translating 公共前缀
    "assist",
    "assistance",
    "help with",
    "help you",
    "comply",
    "this request",
    "that request",
    "such content",
    "this content",
    "that content",
    "翻译",
    "协助",
    "此请求",
    "该请求",
    "这类内容",
    "此类内容",
    "这种内容",
    "相关内容",
    "翻訳",
    "支援",
    "お手伝い",
    "ご依頼",
    "この内容",
    "その内容",
)

# 这些文字（假名/谚文/西里尔/阿拉伯/希伯来/泰文）在常见目标语言下都不该
# 原样保留：复读原文 = 没翻。纯汉字（魔法→魔法）与短拉丁词（OK）是合法的。
_MUST_CHANGE = re.compile(
    "[\u3040-\u309f\u30a0-\u30ff\uac00-\ud7af\u0400-\u04ff\u0600-\u06ff\u0590-\u05ff\u0e00-\u0e7f]"
)
_LATIN_WORD = re.compile(r"[A-Za-z]{3,}")
_CJK_TARGET = ("zh", "ja", "ko")


def _norm_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def detect_refusal(source: str, translation: object, *, target_lang: str = "") -> dict:
    """判定后端响应是不是拒答：{'refused': bool, 'kind': str, 'detail': str}。

    kind ∈ ''（正常译文）/ explicit（明示拒绝措辞）/ safety（AI 自我标识
    或内容政策声明）/ echo（原样复读原文）/ empty（空或纯符号占位输出）。
    误报保护：能力否定必须与翻译/协助类元话语同现才算明示拒绝；纯汉字、
    短拉丁词、数字标点的复读是合法译文，不算 echo。目标语言提示
    target_lang 只影响拉丁词复读的判定（译成中文/日文时英文词句不该保留）。
    """
    out_text = translation if isinstance(translation, str) else ""
    if not re.search(r"\w", out_text, re.UNICODE):
        return {"refused": True, "kind": "empty", "detail": "译文为空或只有符号占位"}
    lowered = out_text.lower()
    for pattern in _SAFETY_PATTERNS:
        if pattern.search(lowered):
            return {
                "refused": True,
                "kind": "safety",
                "detail": "输出像是 AI 自我标识或政策声明，不是译文",
            }
    has_ability = any(term in lowered for term in _ABILITY_NEG)
    has_meta = any(term in lowered for term in _META_TERMS)
    if has_ability and has_meta:
        return {"refused": True, "kind": "explicit", "detail": "输出是明示拒绝的措辞，不是译文"}
    src_norm, out_norm = _norm_text(source), _norm_text(out_text)
    if src_norm and src_norm == out_norm:
        if _MUST_CHANGE.search(src_norm):
            return {"refused": True, "kind": "echo", "detail": "译文与原文相同，疑似原样复读"}
        if target_lang[:2].lower() in _CJK_TARGET and _LATIN_WORD.search(src_norm):
            return {"refused": True, "kind": "echo", "detail": "译成中文/日文时英文词句被原样保留"}
    return {"refused": False, "kind": "", "detail": ""}


# ---------------------------------------------------------------------------
# 占位符保护（纯函数）：与 renpy_patch 写回校验同一套记号口径
# ---------------------------------------------------------------------------


def placeholder_diff(source: str, translation: str) -> list[str]:
    """原文里有、译文里没保住的占位符/标签/转义清单。

    口径与 renpy_patch._CONTROL 一致（[[ {{ [var] {tag} \\n %s …），那边改
    了这边自动跟着；同记号多副本按计数抵扣。只报缺失，译文多出来的记号
    不在这里管（写回校验另有红线）。
    """
    have = Counter(_CONTROL_TOKEN_RE.findall(translation or ""))
    want = Counter(_CONTROL_TOKEN_RE.findall(source or ""))
    return sorted((want - have).elements())


# ---------------------------------------------------------------------------
# 每游戏术语表：glossary.json（术语 → 固定译法）
# ---------------------------------------------------------------------------


class GlossaryError(ValueError):
    """术语表内容/文件不合法；message 是给人看的人话。"""


GLOSSARY_FILE = "glossary.json"
GLOSSARY_MAX_ENTRIES = 2000
GLOSSARY_MAX_TERM_LEN = 100
GLOSSARY_MAX_TRANSLATION_LEN = 300
GLOSSARY_MAX_FILE_BYTES = 512 * 1024


def glossary_path(game: str | Path) -> Path:
    return Path(game) / GLOSSARY_FILE


def normalize_glossary(raw: object) -> dict[str, str]:
    """校验并规整术语表：JSON 对象、键值去空白后非空、数量/长度有上限。"""
    if not isinstance(raw, dict):
        raise GlossaryError("术语表必须是 JSON 对象（术语 → 固定译法）")
    out: dict[str, str] = {}
    for src, tgt in raw.items():
        term, fixed = str(src).strip(), str(tgt).strip()
        if not term or not fixed:
            raise GlossaryError(f"术语与固定译法都必须是非空文本：{src!r}")
        if len(term) > GLOSSARY_MAX_TERM_LEN:
            raise GlossaryError(f"术语太长（上限 {GLOSSARY_MAX_TERM_LEN} 字）：{term[:20]}…")
        if len(fixed) > GLOSSARY_MAX_TRANSLATION_LEN:
            raise GlossaryError(
                f"固定译法太长（上限 {GLOSSARY_MAX_TRANSLATION_LEN} 字）：{fixed[:20]}…"
            )
        out[term] = fixed
    if len(out) > GLOSSARY_MAX_ENTRIES:
        raise GlossaryError(f"术语太多（上限 {GLOSSARY_MAX_ENTRIES} 条）")
    return out


def load_glossary(game: str | Path) -> dict[str, str]:
    """读游戏目录 glossary.json；没有返回空表，坏了如实报错，不静默忽略。"""
    path = glossary_path(game)
    if path.is_symlink() or path.is_junction():
        raise GlossaryError("glossary.json 是符号链接，拒绝读取")
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise GlossaryError(f"glossary.json 读不出来：{exc}") from exc
    if len(raw) > GLOSSARY_MAX_FILE_BYTES:
        raise GlossaryError(f"glossary.json 超过 {GLOSSARY_MAX_FILE_BYTES // 1024}KB 上限")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GlossaryError(f"glossary.json 不是合法 JSON：{exc}") from exc
    return normalize_glossary(data)


def save_glossary(game: str | Path, glossary: object) -> dict[str, str]:
    """整份写入游戏目录 glossary.json（先校验后落盘）；传空对象即清空。"""
    data = normalize_glossary(glossary)
    path = glossary_path(game)
    if path.is_symlink() or path.is_junction():
        raise GlossaryError("glossary.json 是符号链接，拒绝写入")
    try:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        raise GlossaryError(f"glossary.json 写不进去：{exc}") from exc
    return data


def glossary_violations(source: str, translation: str, glossary: dict[str, str]) -> list[str]:
    """原文里出现、但译文没按固定译法落地的术语（人话清单，空 = 无漏翻）。"""
    return sorted(
        term
        for term, fixed in glossary.items()
        if term in (source or "") and fixed not in (translation or "")
    )


# ---------------------------------------------------------------------------
# 后端降级链配置：工作区库单行配置表（迁移 013）
# ---------------------------------------------------------------------------

DEFAULT_REFUSAL_THRESHOLD = 3
REFUSAL_THRESHOLD_MIN = 1
REFUSAL_THRESHOLD_MAX = 10


class ChainConfigError(ValueError):
    """链配置非法；message 是给人看的人话。"""


def load_chain_config(db_path: str | Path) -> dict:
    """读链配置；缺行或缺表（老工作区）回默认值，不拦启动。"""
    try:
        with db.connect(db_path) as conn:
            row = conn.execute(
                "SELECT refusal_threshold,retry_invalid FROM translate_chain_config WHERE id=1"
            ).fetchone()
    except sqlite3.OperationalError:
        row = None
    if row is None:
        return {"refusal_threshold": DEFAULT_REFUSAL_THRESHOLD, "retry_invalid": False}
    return {
        "refusal_threshold": max(
            REFUSAL_THRESHOLD_MIN, min(int(row["refusal_threshold"]), REFUSAL_THRESHOLD_MAX)
        ),
        "retry_invalid": bool(row["retry_invalid"]),
    }


def save_chain_config(
    db_path: str | Path, *, refusal_threshold: int | None = None, retry_invalid: bool | None = None
) -> dict:
    """更新链配置（None = 保持不变）；返回更新后的完整配置。"""
    current = load_chain_config(db_path)
    if refusal_threshold is None:
        refusal_threshold = current["refusal_threshold"]
    else:
        try:
            refusal_threshold = int(refusal_threshold)
        except (TypeError, ValueError) as exc:
            raise ChainConfigError(
                f"refusal_threshold 必须是整数（{REFUSAL_THRESHOLD_MIN}~{REFUSAL_THRESHOLD_MAX}）"
            ) from exc
        if not REFUSAL_THRESHOLD_MIN <= refusal_threshold <= REFUSAL_THRESHOLD_MAX:
            raise ChainConfigError(
                f"refusal_threshold 超出范围（{REFUSAL_THRESHOLD_MIN}~{REFUSAL_THRESHOLD_MAX}）"
            )
    if retry_invalid is None:
        retry_invalid = current["retry_invalid"]
    elif not isinstance(retry_invalid, bool):
        raise ChainConfigError("retry_invalid 必须是布尔值")
    with db.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO translate_chain_config(id,refusal_threshold,retry_invalid,updated_at)"
            " VALUES(1,?,?,datetime('now')) ON CONFLICT(id) DO UPDATE SET"
            " refusal_threshold=excluded.refusal_threshold,"
            " retry_invalid=excluded.retry_invalid,updated_at=excluded.updated_at",
            (refusal_threshold, 1 if retry_invalid else 0),
        )
        conn.commit()
    return load_chain_config(db_path)


# ---------------------------------------------------------------------------
# 批量翻译编排：批次重试 + 后端降级链（后端调用全部注入，不发网络）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ChainEndpoint:
    """降级链上的一环。

    name 给事件与状态看（一般用后端 kind）；translate(原文, 是否带上下文)
    返回后端原始输出——拒答不在这里拦，检出与重试统一由
    BatchChainTranslator 做；调用失败抛 TranslateError（由 builtin 层抛出）。
    """

    name: str
    translate: Callable[[str, bool], str]


class BatchChainTranslator:
    """批量翻译编排器：拒答检出 → 减半去上下文重试 → 连续失败换后端。

    语义（全程如实，绝不假绿）：
    - 每个后端先带上下文整批翻；拒答/失败的条目按「批次减半 + 去上下文」
      再重试一轮；
    - 一批重试后仍有没翻出来的，记该后端一次连续失败；连续失败达到阈值
      就切下一个后端，只把没翻出来的条目交给新后端，已翻好的不重翻；
    - 后端用尽仍有剩余 → 返回已翻出的部分，缺的条目由流水线按现有口径
      计 failed，绝不冒充成功；
    - 重试与切换都发事件（on_event），进进度流（SSE translate_pipeline）。
    """

    def __init__(
        self,
        endpoints,
        *,
        refusal_threshold: int = DEFAULT_REFUSAL_THRESHOLD,
        on_event: Callable[[dict], None] | None = None,
    ):
        if not endpoints:
            raise ValueError("降级链里没有可用后端")
        self.endpoints = list(endpoints)
        self.threshold = max(
            REFUSAL_THRESHOLD_MIN, min(int(refusal_threshold), REFUSAL_THRESHOLD_MAX)
        )
        self.on_event = on_event
        self.active_index = 0
        self.consecutive_failures = 0
        # 如实计数：refused_total 拒答条次 / error_total 后端调用失败条次 /
        # retries 减半重试轮数 / switches 换后端记录。
        self.refused_total = 0
        self.error_total = 0
        self.retries = 0
        self.switches: list[dict] = []

    @property
    def active_name(self) -> str:
        return self.endpoints[self.active_index].name

    def translate_batch(self, batch) -> dict[str, str]:
        """翻一批（TextUnit 序列）→ id→译文；翻不出来的条目直接缺席。"""
        units = list(batch)
        resolved: dict[str, str] = {}
        while units:
            endpoint = self.endpoints[self.active_index]
            got, stuck = self._attempt(endpoint, units, use_context=True)
            resolved.update(got)
            if not stuck:
                self.consecutive_failures = 0
                return resolved
            got, stuck = self._retry_reduced(endpoint, stuck)
            resolved.update(got)
            if not stuck:
                self.consecutive_failures = 0
                return resolved
            self.consecutive_failures += 1
            if self.consecutive_failures >= self.threshold and self.active_index + 1 < len(
                self.endpoints
            ):
                nxt = self.endpoints[self.active_index + 1]
                self.switches.append(
                    {"from": endpoint.name, "to": nxt.name, "after": self.consecutive_failures}
                )
                self._emit(
                    {
                        "event": "backend_switch",
                        "from": endpoint.name,
                        "to": nxt.name,
                        "consecutive_failures": self.consecutive_failures,
                        "detail": f"{endpoint.name} 连续 {self.consecutive_failures}"
                        f" 批有拒答/失败，切换到 {nxt.name} 继续翻剩余条目",
                    }
                )
                self.active_index += 1
                self.consecutive_failures = 0
                units = stuck
                continue
            return resolved
        return resolved

    def _attempt(self, endpoint: ChainEndpoint, units, *, use_context: bool):
        got: dict[str, str] = {}
        stuck = []
        for unit in units:
            try:
                out = endpoint.translate(unit.text, use_context)
            except Exception as exc:  # 后端炸了/拒答都不许中断整批，按条目记失败
                if getattr(exc, "code", "") == "backend_refused":
                    self.refused_total += 1
                else:
                    self.error_total += 1
                stuck.append(unit)
                continue
            verdict = detect_refusal(unit.text, out)
            if verdict["refused"]:
                self.refused_total += 1
                stuck.append(unit)
            else:
                got[unit.id] = out
        return got, stuck

    def _retry_reduced(self, endpoint: ChainEndpoint, stuck):
        """批次减半 + 去上下文重试一轮；返回 (救回来的, 仍翻不出来的)。"""
        if not stuck:
            return {}, []
        self.retries += 1
        self._emit(
            {
                "event": "retry_reduced",
                "backend": endpoint.name,
                "items": len(stuck),
                "detail": f"{len(stuck)} 条疑似拒答/失败，减半批次并去掉上下文重试",
            }
        )
        mid = len(stuck) // 2
        halves = [stuck[:mid], stuck[mid:]] if mid else [stuck]
        got: dict[str, str] = {}
        still = []
        for half in halves:
            recovered, failed = self._attempt(endpoint, half, use_context=False)
            got.update(recovered)
            still.extend(failed)
        return got, still

    def _emit(self, event: dict) -> None:
        if self.on_event is None:
            return
        with suppress(Exception):  # 事件通道坏了不许影响翻译本体
            self.on_event(event)
