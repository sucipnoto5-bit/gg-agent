"""RPG Maker MV/MZ 的 JSON 文本提取与写回（#200 第一批）。

MV/MZ 的文本在 data/*.json 里：
- `act*.json`：技能/物品描述（`description` 字段）
- `troop*.json`：敌人行动（通常无文本，跳过）
- `system.json`：游戏标题、币种等
- 其余 json 多为数据表，文本字段不固定，只认 `description`/`name`/`message`
  这类明确文本字段，避免改到代码或键名。

写回只改 JSON 字符串值里的 `description`/`name`/`message` 字段，
结构与键序原样保留（json.dumps 按原顺序），写前哈希 + 备份 + 原子写
+ SHA256 校验 + 失败回滚（core.safety.guarded_write）。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from gg_agent.core.safety import guarded_write

_PLACEHOLDER = re.compile(r"\{[^{}\n]*\}|%[1-9]s")
_TAG = re.compile(r"</?[a-zA-Z][^<>\n]*>|\\[?[A-Za-z0-9]+\]?\\[?[a-zA-Z0-9]*\]?")
_TEXT_FIELDS = ("description", "name", "message", "text", "title", "description")
_MAX_BYTES = 20 * 1024 * 1024  # 单个 json 上限，防超大表拖垮


class RpgMakerError(ValueError):
    pass


def validate_text(original: str, translated: str) -> None:
    """占位符与转义码必须保留。"""
    ph_o = sorted(m.group(0) for m in _PLACEHOLDER.finditer(original))
    ph_t = sorted(m.group(0) for m in _PLACEHOLDER.finditer(translated))
    if ph_o != ph_t:
        raise RpgMakerError(f"占位符丢失或被改：原 {ph_o} vs 译 {ph_t}")
    tg_o = sorted(m.group(0) for m in _TAG.finditer(original))
    tg_t = sorted(m.group(0) for m in _TAG.finditer(translated))
    if tg_o != tg_t:
        raise RpgMakerError(f"转义码丢失或被改：原 {tg_o} vs 译 {tg_t}")


def _walk_json(obj, path: str, units: list[dict], key_hint: str) -> None:
    """递归遍历 JSON，收集文本字段条目。"""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in _TEXT_FIELDS and isinstance(v, str) and v.strip():
                units.append(
                    {"file": key_hint, "kind": "json", "id": f"{key_hint}:{path}/{k}", "text": v}
                )
            _walk_json(v, f"{path}/{k}", units, key_hint)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _walk_json(v, f"{path}[{i}]", units, key_hint)


def extract(game_dir: str | Path) -> dict:
    """扫描 data/*.json，列出可翻译文本条目。"""
    root = Path(game_dir) / "data"
    if not root.is_dir():
        raise RpgMakerError(f"data 目录不存在：{root}")
    units = []
    for f in sorted(root.glob("*.json")):
        if f.stat().st_size > _MAX_BYTES:
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            continue
        rel = f"data/{f.name}"
        _walk_json(data, "", units, rel)
    return {"units": units, "engine": "rpgmaker"}


def _set_at(obj, path_parts: list, value: str) -> None:
    """按路径片段（dict 键或 list 下标）定位并设值。"""
    cur = obj
    for part in path_parts[:-1]:
        cur = cur[part]
    cur[path_parts[-1]] = value


def _parse_id(full_id: str) -> tuple[str, list]:
    """从 id（file:jsonpath）解析文件相对路径与 JSON 路径片段。

    path 段形如 `traits` 或 `traits[0]`（下标）或 `switches[2]`；
    `traits[0]` 拆成 ("traits", 0) 两步，取值与设值都按片段逐个走。
    """
    file_part, _, path_part = full_id.partition(":")
    parts = []
    for seg in path_part.split("/"):
        if not seg:
            continue
        if "[" in seg:
            key, _, rest = seg.partition("[")
            idx = int(rest.rstrip("]"))
            parts.append(key)
            parts.append(idx)
        else:
            parts.append(seg)
    return file_part, parts


def apply(
    game_dir: str | Path,
    translations: dict[str, str],
    backup_dir: str | Path,
) -> dict:
    """把译文按 id 写回 data/*.json：只改文本字段值，结构原样保留。"""
    if not isinstance(translations, dict) or not translations:
        raise RpgMakerError("translations 必须是非空的 id 到译文对象")
    root = Path(game_dir)
    if not (root / "data").is_dir():
        raise RpgMakerError(f"data 目录不存在：{root / 'data'}")
    # 按文件分组
    by_file: dict[str, dict[str, str]] = {}
    for key, text in translations.items():
        if not isinstance(text, str):
            raise RpgMakerError(f"id {key} 的译文不是字符串")
        rel, _ = _parse_id(key)
        by_file.setdefault(rel, {})[key] = text
    written = 0
    for rel, items in by_file.items():
        target = root / rel
        data = json.loads(target.read_text(encoding="utf-8"))
        for key, text in items.items():
            _, path_parts = _parse_id(key)
            # 取原值做校验
            cur = data
            for p in path_parts[:-1]:
                cur = cur[p]
            orig = cur[path_parts[-1]]
            validate_text(orig, text)
            _set_at(data, path_parts, text)
        payload = json.dumps(data, ensure_ascii=False, indent=0).encode("utf-8")
        guarded_write(target, payload, backup_dir)
        written += 1
    return {"engine": "rpgmaker", "files_written": written, "units": len(translations)}
