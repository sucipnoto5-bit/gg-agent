"""Unity Localization 字符串表（Addressables bundle）的预览与写回。

每个语言一个 `localization-string-tables-<语言名>_assets_all.bundle`，里面是
若干 StringTable MonoBehaviour，条目按 m_Id 对应、m_Localized 是译文。写回只改
条目的 m_Localized，其余对象原样保留并重载校验。需要可选依赖 UnityPy（MIT）。
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from pathlib import Path

from gg_agent.core.safety import guarded_write, rollback

# 游戏随包的语言标识 → bundle 文件名里的语言名
LOCALE_SUFFIX = {
    "en": "english",
    "ja": "日本語",
    "ko": "한국어",
    "zh-CN": "简体中文",
    "zh-TW": "繁體中文",
}
_PREFIX = "localization-string-tables-"
_BUNDLE_SUFFIX = "_assets_all.bundle"
_PLACEHOLDER = re.compile(r"\{[^{}\n]*\}")
_TAG = re.compile(r"</?[a-zA-Z][^<>\n]*>")


class UnityLocalizationError(ValueError):
    pass


def _bundle_path(game_dir: Path, locale: str) -> Path:
    suffix = LOCALE_SUFFIX.get(locale)
    if not suffix:
        raise UnityLocalizationError(
            f"不支持的语言标识：{locale}（可用：{', '.join(LOCALE_SUFFIX)}）"
        )
    want = unicodedata.normalize("NFC", f"{_PREFIX}{suffix}{_BUNDLE_SUFFIX}")
    for aa in sorted(game_dir.glob("*_Data/StreamingAssets/aa/*")):
        for path in sorted(aa.glob(f"{_PREFIX}*")):
            if path.is_file() and unicodedata.normalize("NFC", path.name) == want:
                return path
    raise UnityLocalizationError(f"找不到 {locale} 的字符串表资源包")


def _require_unitypy():
    try:
        import UnityPy
    except ImportError as exc:
        raise UnityLocalizationError("需要可选依赖 UnityPy，请先安装后重试") from exc
    return UnityPy


def _table_name(base: str, locale: str) -> str:
    return f"{base}_{locale}"


def _tables(env) -> dict[str, tuple[object, dict]]:
    """m_Name → (UnityPy 对象, typetree)，只收带 m_TableData 的 MonoBehaviour。"""
    tables = {}
    for obj in env.objects:
        if obj.type.name != "MonoBehaviour":
            continue
        try:
            data = obj.read_typetree()
        except Exception:  # noqa: BLE001 — 不是字符串表的对象跳过
            continue
        if (
            isinstance(data, dict)
            and isinstance(data.get("m_TableData"), list)
            and data.get("m_Name")
        ):
            tables[data["m_Name"]] = (obj, data)
    return tables


def validate_text(source: str, translated: str) -> None:
    """占位符按多重集合比对（可换序），标签按序列比对（不能丢、不能错位）。"""
    if not isinstance(translated, str) or not translated.strip():
        raise UnityLocalizationError("译文为空")
    if len(translated) > 4000:
        raise UnityLocalizationError("译文过长")
    if sorted(_PLACEHOLDER.findall(source)) != sorted(_PLACEHOLDER.findall(translated)):
        raise UnityLocalizationError(f"占位符不一致：{source[:40]!r}")
    if _TAG.findall(source) != _TAG.findall(translated):
        raise UnityLocalizationError(f"标签不一致：{source[:40]!r}")


def preview(
    game_dir: str | Path,
    locale: str,
    table: str | None = None,
    offset: int = 0,
    limit: int = 80,
) -> dict:
    """读某语言的字符串表：不给 table 只列表；给了就返回该表一段待译条目（只读）。"""
    if not isinstance(offset, int) or offset < 0:
        raise UnityLocalizationError("offset 必须是非负整数")
    if not isinstance(limit, int) or not 1 <= limit <= 200:
        raise UnityLocalizationError("limit 需在 1 到 200 之间")
    UnityPy = _require_unitypy()
    env = UnityPy.load(str(_bundle_path(Path(game_dir), locale)))
    tables = _tables(env)
    bases = {name[: -len(locale) - 1]: name for name in tables if name.endswith("_" + locale)}
    if not bases:
        raise UnityLocalizationError(f"{locale} 的字符串表里没有以 _{locale} 结尾的表")
    if table is None:
        return {
            "locale": locale,
            "tables": [
                {"table": base, "rows": len(tables[full][1]["m_TableData"])}
                for base, full in sorted(bases.items())
            ],
        }
    full = _table_name(table, locale)
    if full not in tables:
        raise UnityLocalizationError(f"没有表 {table}（可用：{', '.join(sorted(bases))}）")
    rows = tables[full][1]["m_TableData"]
    units = [
        {"id": str(row["m_Id"]), "text": row["m_Localized"]}
        for row in rows[offset : offset + limit]
        if (row.get("m_Localized") or "").strip()
    ]
    nxt = offset + limit if offset + limit < len(rows) else None
    return {
        "locale": locale,
        "table": table,
        "offset": offset,
        "total": len(rows),
        "units": units,
        "next_offset": nxt,
    }


def apply(
    game_dir: str | Path,
    locale: str,
    table: str,
    translations: dict[str, str],
    backup_dir: str | Path,
) -> dict:
    """把译文按 id 写回该语言表：只改 m_Localized，保存后重载校验。"""
    if not isinstance(translations, dict) or not translations:
        raise UnityLocalizationError("translations 必须是非空的 id 到译文对象")
    if len(translations) > 200:
        raise UnityLocalizationError("一次最多写回 200 条")
    UnityPy = _require_unitypy()
    bundle = _bundle_path(Path(game_dir), locale)
    env = UnityPy.load(str(bundle))
    tables = _tables(env)
    full = _table_name(table, locale)
    if full not in tables:
        raise UnityLocalizationError(f"没有表 {table}（{locale}）")
    obj, data = tables[full]
    rows = {str(row["m_Id"]): row for row in data["m_TableData"]}
    unknown = [key for key in translations if key not in rows]
    if unknown:
        raise UnityLocalizationError(f"有 {len(unknown)} 个 id 不在表 {table} 里：{unknown[:3]}")
    for key, text in translations.items():
        if not isinstance(text, str):
            raise UnityLocalizationError(f"id {key} 的译文不是字符串")
        validate_text(rows[key].get("m_Localized") or "", text)
        rows[key]["m_Localized"] = text
    obj.save_typetree(data)
    payload = env.file.save(packer="lz4")
    # 写前哈希：任何修改之前算，写后才会变化，可作变更审计与回滚比对
    before = hashlib.sha256(bundle.read_bytes()).hexdigest()
    # 四步护栏（core.safety）：备份 → 原子写 → SHA256 校验 → 失败回滚
    bak = guarded_write(bundle, payload, backup_dir, expected_sha256=None)
    # 重载校验：表还在、条数没变、写入的 id 译文一致；失败回滚原 bundle
    check = _tables(UnityPy.load(str(bundle)))
    if full not in check or len(check[full][1]["m_TableData"]) != len(data["m_TableData"]):
        if bak:
            rollback(bak)
        raise UnityLocalizationError("写回后重载校验失败：表不见了或条数变了（已回滚）")
    after = {str(row["m_Id"]): row for row in check[full][1]["m_TableData"]}
    if any(after[key].get("m_Localized") != translations[key] for key in translations):
        if bak:
            rollback(bak)
        raise UnityLocalizationError("写回后重载校验失败：译文不一致（已回滚）")
    return {
        "locale": locale,
        "table": table,
        "updated": len(translations),
        "bundle": str(bundle),
        "sha256_before": before,
        "sha256_after": hashlib.sha256(bundle.read_bytes()).hexdigest(),
        "backup_path": str(bak.backup_path) if bak else None,
    }
