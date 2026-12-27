"""存档只读解析（P0-3，ADR-0002 决策三 MVP 边界）。

严格只读：所有文件仅 ``open(path, "rb")``，不创建、不重命名、不写入任何文件。
禁止反序列化不可信对象：不调用 ``pickle.loads`` / ``marshal.loads`` / ``eval``；
Ren'Py ``.save`` 二进制与 Ruby Marshal（``.rvdata2`` 等）本轮只归类为
``unknown_binary``，绝不盲扫或猜测字段。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import zlib
from pathlib import Path
from typing import Any

# 硬限制
MAX_FILE_SIZE = 32 * 1024 * 1024  # 单文件 ≤ 32MB
MAX_JSON_DEPTH = 32
MAX_ARRAY_ELEMENTS = 10000
MAX_STRING_LENGTH = 200

# Ren'Py / Ruby Marshal 等已知二进制签名（本轮不解析）
_UNKNOWN_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"\x8a\x1b\x8d\x81", "renpy_save"),  # Ren'Py .save 魔数
    (b"\x04\x08", "ruby_marshal"),  # Ruby Marshal 4.8（.rvdata2 等）
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def detect_format(path: Path, head: bytes) -> str:
    """格式识别先于解析：按扩展名/文件名/魔数判定，三档之一。"""
    name = path.name.lower()
    suffix = path.suffix.lower()
    if suffix == ".rpgsave" or (suffix == ".json" and name.startswith("save")):
        return "rpgmaker_mv_mz_json"
    stripped = head.lstrip()
    if stripped.startswith(b"{") or stripped.startswith(b"[") or stripped.startswith(b"<?xml"):
        return "es3_json"
    if suffix in {".rvdata2", ".rvdata", ".save"}:
        return "unknown_binary"
    return "unknown_binary"


class _LimitExceeded(Exception):
    """内部控制流：触达硬限制时携带原因上抛，最终转成 truncated=True。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _extract_scalars(node: Any, prefix: str, out: dict[str, Any], warnings: list[str]) -> None:
    """只提取标量与 ≤200 字符短串；超限返回 truncated 与原因。"""
    if len(out) > MAX_ARRAY_ELEMENTS:
        raise _LimitExceeded("field count exceeds limit")
    if isinstance(node, dict):
        if len(node) > MAX_ARRAY_ELEMENTS:
            raise _LimitExceeded(f"object at {prefix!r} has more than {MAX_ARRAY_ELEMENTS} keys")
        for key, value in node.items():
            _extract_scalars(value, f"{prefix}.{key}" if prefix else str(key), out, warnings)
    elif isinstance(node, list):
        if len(node) > MAX_ARRAY_ELEMENTS:
            warnings.append(
                f"array at {prefix!r} truncated: {len(node)} > {MAX_ARRAY_ELEMENTS} elements"
            )
            node = node[:MAX_ARRAY_ELEMENTS]
        for index, value in enumerate(node):
            _extract_scalars(value, f"{prefix}[{index}]", out, warnings)
    elif isinstance(node, bool) or node is None or isinstance(node, (int, float)):
        out[prefix] = node
    elif isinstance(node, str):
        if len(node) > MAX_STRING_LENGTH:
            out[prefix] = node[:MAX_STRING_LENGTH]
            warnings.append(f"string at {prefix!r} truncated to {MAX_STRING_LENGTH} chars")
        else:
            out[prefix] = node
    # 其余类型（bytes 等）跳过，不出现在 JSON 中


def _parse_json_text(text: str, warnings: list[str]) -> dict[str, Any]:
    # 直接 loads 后用 _json_depth 校验深度
    data = json.loads(text)
    if _json_depth(data) > MAX_JSON_DEPTH:
        raise _LimitExceeded(f"json depth exceeds {MAX_JSON_DEPTH}")
    return data


def _json_depth(node: Any, depth: int = 0) -> int:
    if depth > MAX_JSON_DEPTH + 1:  # 提前剪枝
        return depth
    if isinstance(node, dict):
        return max((_json_depth(v, depth + 1) for v in node.values()), default=depth + 1)
    if isinstance(node, list):
        return max((_json_depth(v, depth + 1) for v in node), default=depth + 1)
    return depth + 1


def _extract_fields(data: Any, warnings: list[str]) -> tuple[dict[str, Any], bool]:
    fields: dict[str, Any] = {}
    before = len(warnings)
    try:
        _extract_scalars(data, "", fields, warnings)
    except _LimitExceeded as exc:
        warnings.append(exc.reason)
        return fields, True
    except RecursionError:
        warnings.append("structure too deep to walk")
        return fields, True
    # 字符串/数组级截断走 warnings（_extract_scalars 不抛异常），也要算 truncated
    truncated = any("truncated" in w for w in warnings[before:])
    return fields, truncated


def inspect_save_file(path: Path) -> dict[str, Any]:
    """只读解析单个存档文件，返回 {format, sha256, size, truncated, fields, warnings}。"""
    path = Path(path)
    result: dict[str, Any] = {
        "format": "unknown_binary",
        "sha256": "",
        "size": 0,
        "truncated": False,
        "fields": {},
        "warnings": [],
    }
    warnings: list[str] = result["warnings"]

    if not path.is_file():
        warnings.append("file does not exist")
        return result

    size = path.stat().st_size
    result["size"] = size
    with open(path, "rb") as fh:  # 严格只读
        head = fh.read(4096)
    result["sha256"] = _sha256_file(path)

    if size > MAX_FILE_SIZE:
        result["truncated"] = True
        warnings.append(f"file size {size} exceeds {MAX_FILE_SIZE} bytes; not parsed")
        result["format"] = "unknown_binary"
        return result

    fmt = detect_format(path, head)
    result["format"] = fmt

    if fmt == "unknown_binary":
        for magic, label in _UNKNOWN_SIGNATURES:
            if head.startswith(magic):
                warnings.append(f"identified as {label}; parser intentionally not implemented")
                break
        else:
            warnings.append("binary file; parser not implemented")
        result["fields"] = {
            "signature_hex": head[:16].hex(),
        }
        return result

    # rpgmaker_mv_mz_json / es3_json：明文 JSON 或 base64+zlib 包裹的 JSON
    try:
        if path.suffix.lower() == ".rpgsave":
            with open(path, "rb") as fh:
                raw = fh.read()
            decoded = base64.b64decode(raw, validate=False)
            try:
                text = zlib.decompress(decoded).decode("utf-8")
            except (zlib.error, binascii.Error):
                text = decoded.decode("utf-8")
            data = _parse_json_text(text, warnings)
        else:
            with open(path, "rb") as fh:
                text = fh.read().decode("utf-8")
            data = _parse_json_text(text, warnings)
    except (UnicodeDecodeError, ValueError, RecursionError, zlib.error, OSError) as exc:
        warnings.append(f"parse failed: {type(exc).__name__}")
        result["format"] = "unknown_binary"
        return result
    except _LimitExceeded as exc:
        warnings.append(exc.reason)
        result["truncated"] = True
        return result

    fields, truncated = _extract_fields(data, warnings)
    result["fields"] = fields
    result["truncated"] = truncated
    return result


def inspect_save_location(path: Path) -> dict[str, Any]:
    """遍历一个存档目录（或单文件），对其中每个存档文件做只读解析。"""
    path = Path(path)
    summary: dict[str, Any] = {
        "path": str(path),
        "files": {},
        "truncated": False,
        "warnings": [],
    }
    if path.is_file():
        summary["files"][path.name] = inspect_save_file(path)
        summary["truncated"] = summary["files"][path.name]["truncated"]
        return summary
    if not path.is_dir():
        summary["warnings"].append("path does not exist")
        return summary
    for child in sorted(path.iterdir()):
        if child.is_file():
            parsed = inspect_save_file(child)
            summary["files"][child.name] = parsed
            if parsed["truncated"]:
                summary["truncated"] = True
    return summary
