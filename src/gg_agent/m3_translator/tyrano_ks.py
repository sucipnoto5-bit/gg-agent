"""Tyrano .ks 脚本的明文提取与写回（#200 第一批）。

Tyrano .ks 是纯文本脚本：`[iscript]` 块里嵌 JS（对话常在里面），
`[cm]` 标记后是普通对话行。写回只改引号内的台词文本，标记、缩进、
块结构原样保留；写前哈希 + 备份 + 原子写 + SHA256 校验 + 失败回滚
（走 core.safety.guarded_write，与 unity_localization 同款护栏）。
"""

from __future__ import annotations

import re
from pathlib import Path

from gg_agent.core.safety import guarded_write

_PLACEHOLDER = re.compile(r"\{[^{}\n]*\}")
_TAG = re.compile(r"</?[a-zA-Z][^<>\n]*>")
# [iscript] ... [/iscript] 块：JS 里的字符串台词（单引号/双引号/模板串）
_SCRIPT_BLOCK = re.compile(r"\[iscript\](.*?)\[/iscript\]", re.S)
_JS_STRING = re.compile(r'("(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'|`(?:[^`\\]|\\.)*`)')
# 普通对话行：cm/tag 标记后到行尾的裸文本（不含引号包裹的）
_CMT_LINE = re.compile(r"^(\[cm[^\]]*\][ \t]*)(.*)$")
# 对话对象行：*message 等 Tyrano 内建标签后的参数串
_MSG_LINE = re.compile(r"^(\[message[^\]]*\])(.*)$", re.S)
# JS 字符串里可安全替换的台词（占位符与标签必须保留）
_QT = r"(?<=[\"'`])"


class TyranoKsError(ValueError):
    pass


def validate_text(original: str, translated: str) -> None:
    """占位符与标签必须保留：数量与内容一致。"""
    ph_o = sorted(m.group(0) for m in _PLACEHOLDER.finditer(original))
    ph_t = sorted(m.group(0) for m in _PLACEHOLDER.finditer(translated))
    if ph_o != ph_t:
        raise TyranoKsError(f"占位符丢失或被改：原 {ph_o} vs 译 {ph_t}")
    tg_o = sorted(m.group(0) for m in _TAG.finditer(original))
    tg_t = sorted(m.group(0) for m in _TAG.finditer(translated))
    if tg_o != tg_t:
        raise TyranoKsError(f"标签丢失或被改：原 {tg_o} vs 译 {tg_t}")


def extract(game_dir: str | Path) -> dict:
    """扫描目录里的 .ks 文件，列出可翻译的台词条目。

    返回 {"units": [{"file", "kind", "id", "text"}]}；kind 是
    script（[iscript] 块内 JS 字符串）或 cm（[cm] 对话行）。
    """
    root = Path(game_dir)
    if not root.is_dir():
        raise TyranoKsError(f"目录不存在：{root}")
    units = []
    for f in sorted(root.rglob("*.ks")):
        try:
            content = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = str(f.relative_to(root))
        # [iscript] 块内的 JS 字符串（全局连续编号，与 apply 对齐）
        g_idx = 0
        for m in _SCRIPT_BLOCK.finditer(content):
            for sm in _JS_STRING.finditer(m.group(1)):
                text = sm.group(0)[1:-1]  # 去引号
                if not text.strip():
                    g_idx += 1  # 跳过空串也要占号，保持与 apply 一致
                    continue
                units.append(
                    {"file": rel, "kind": "script", "id": f"{rel}:script:{g_idx}", "text": text}
                )
                g_idx += 1
        # [cm] 对话行
        for i, line in enumerate(content.splitlines()):
            cm = _CMT_LINE.match(line)
            if cm and cm.group(2).strip():
                units.append(
                    {"file": rel, "kind": "cm", "id": f"{rel}:cm:{i}", "text": cm.group(2).strip()}
                )
    return {"units": units, "engine": "tyrano"}


def apply(
    game_dir: str | Path,
    translations: dict[str, str],
    backup_dir: str | Path,
) -> dict:
    """把译文按 id 写回 .ks：只改引号内台词与 [cm] 行文本，结构原样保留。"""
    if not isinstance(translations, dict) or not translations:
        raise TyranoKsError("translations 必须是非空的 id 到译文对象")
    root = Path(game_dir)
    if not root.is_dir():
        raise TyranoKsError(f"目录不存在：{root}")
    # 按文件分组，避免同文件多次读写
    by_file: dict[str, dict[str, str]] = {}
    for key, text in translations.items():
        if not isinstance(text, str):
            raise TyranoKsError(f"id {key} 的译文不是字符串")
        # id 格式 file:kind:idx：从右拆两次冒号（文件名可含冒号）
        head, _, idx_s = key.rpartition(":")
        rel, _, kind = head.rpartition(":")
        if kind not in ("script", "cm") or not idx_s.isdigit():
            raise TyranoKsError(f"id 格式不对（应为 file:kind:idx）：{key}")
        by_file.setdefault(rel, {})[key] = text
    written = 0
    for rel, items in by_file.items():
        target = root / rel
        content = target.read_text(encoding="utf-8", errors="replace")
        new_content = _apply_file(content, items)
        if new_content == content:
            continue  # 无实际改动
        payload = new_content.encode("utf-8")
        guarded_write(target, payload, backup_dir)
        written += 1
    return {"engine": "tyrano", "files_written": written, "units": len(translations)}


def _apply_file(content: str, items: dict[str, str]) -> str:
    """确定性替换：按 id 的 kind+idx 反查并替换。"""
    return _apply_deterministic(content, items)


def _apply_deterministic(content: str, items: dict[str, str]) -> str:
    """确定性替换：id 格式 file:kind:idx。

    script 的 idx 是跨块全局连续编号（与 extract 一致）；
    cm 的 idx 是行号。script 块整体重建避免偏移漂移。
    """
    text_map = {}
    for key, text in items.items():
        # id 格式 file:kind:idx：从右拆两次冒号（文件名可含冒号）
        head, _, idx_s = key.rpartition(":")
        rel, _, kind = head.rpartition(":")
        text_map[(kind, int(idx_s))] = text

    # 替换 [iscript] 块内 JS 字符串：逐块重建，全局编号跨块连续
    new_content = content
    global_idx = 0
    rebuilt_parts = []
    last_end = 0
    for m in _SCRIPT_BLOCK.finditer(content):
        rebuilt_parts.append(content[last_end : m.start()])
        inner = m.group(1)
        inner_new_parts = []
        inner_last = 0
        for sm in _JS_STRING.finditer(inner):
            if ("script", global_idx) in text_map:
                new_text = text_map[("script", global_idx)]
                validate_text(sm.group(0)[1:-1], new_text)
                inner_new_parts.append(inner[inner_last : sm.start()])
                inner_new_parts.append(sm.group(0)[0] + new_text + sm.group(0)[-1])
                inner_last = sm.end()
            global_idx += 1
        inner_new_parts.append(inner[inner_last:])
        rebuilt_parts.append(
            m.group(0)[: m.group(0).index(inner)]
            + "".join(inner_new_parts)
            + m.group(0)[m.group(0).index(inner) + len(inner) :]
        )
        last_end = m.end()
    rebuilt_parts.append(content[last_end:])
    new_content = "".join(rebuilt_parts)

    # 替换 [cm] 对话行（按行号）
    result_lines = []
    for i, line in enumerate(new_content.splitlines(keepends=True)):
        cm = _CMT_LINE.match(line.rstrip("\n"))
        key = ("cm", i)
        if cm and key in text_map:
            new_text = text_map[key]
            validate_text(cm.group(2).strip(), new_text)
            prefix = cm.group(1)
            suffix = line[len(line.rstrip("\n")) :]
            result_lines.append(prefix + new_text + suffix)
        else:
            result_lines.append(line)
    return "".join(result_lines)
