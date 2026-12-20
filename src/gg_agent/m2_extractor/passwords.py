"""密码库（D5）：匹配策略 + 自动试密码 + 用户库加密存储。

内置字典只建结构：具体资源站密码要不要进公开仓库等 Sato 拍板（人工清单），
所以 assets 占位为空，测试用临时字典。密码绝不进日志/op_log（红线7）。
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from gg_agent.core.crypto import Crypto, default_crypto


class PasswordVault:
    def __init__(
        self,
        conn: sqlite3.Connection,
        crypto: Crypto | None = None,
        builtin: dict[str, list[str]] | None = None,
    ):
        self.conn = conn
        self.crypto = crypto or default_crypto()
        self.builtin = builtin or {}

    def add_user_password(self, site_pattern: str, password: str) -> None:
        self.conn.execute(
            "INSERT INTO pwd_entries(site_pattern, encrypted, source, user_confirmed) "
            "VALUES (?,?,?,1)",
            (site_pattern, self.crypto.encrypt(password.encode()), "user"),
        )
        self.conn.commit()

    def candidates(self, archive: str | Path, source_hint: str = "") -> list[str]:
        """按文件名/站点模式排序候选：命中的模式在前，其余在后，去重。"""
        hay = f"{Path(archive).name} {source_hint}".lower()
        matched, rest = [], []
        pools: dict[str, list[str]] = dict(self.builtin)
        for row in self.conn.execute("SELECT site_pattern, encrypted FROM pwd_entries"):
            pools.setdefault(row[0], []).append(self.crypto.decrypt(row[1]).decode())
        for pattern, pwds in pools.items():
            key = re.sub(r"\.(com|net|cn|org)$", "", pattern.lower())
            (matched if key and key in hay else rest).extend(pwds)
        seen, out = set(), []
        for p in matched + rest:
            if p not in seen:
                seen.add(p)
                out.append(p)
        return out


def try_passwords(archive, candidates: list[str], test_fn) -> str | None:
    """低成本逐个验证；无密码能开返回空串，全失败返回 None（报告用户）。"""
    if test_fn(archive, None):
        return ""
    for pwd in candidates:
        if test_fn(archive, pwd):
            return pwd
    return None


def load_builtin(path: str | Path) -> dict[str, list[str]]:
    p = Path(path)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
