"""卸载流程（Day 13）：计划 → 二次确认 → 回收站软删除（零真删）。

卸载 = 明示删除范围（本体+可保留存档）→ 用户二次确认 → 整目录进隔离区（可复原）。
存档默认不进删除面（save_dirs 里的路径只提示、不自动删）。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from pathlib import Path

from gg_agent.core.safety import recycle


@dataclass
class UninstallPlan:
    game_name: str
    game_dir: Path
    size_bytes: int
    file_count: int
    saves_kept: list[str]
    plan_id: str


def build_uninstall_plan(
    game_dir: str | Path, *, save_dirs: list[str] | None = None
) -> UninstallPlan:
    """生成卸载计划：明示范围与体积；存档目录只列出不删除。"""
    root = Path(game_dir)
    if root.is_symlink():
        raise ValueError(f"游戏目录是符号链接，拒绝卸载（请传真实目录）: {root}")
    if not root.is_dir():
        raise FileNotFoundError(f"游戏目录不存在: {root}")
    files = [f for f in root.rglob("*") if f.is_file()]
    size = sum(f.stat().st_size for f in files)
    saves = sorted(str(Path(s).resolve()) for s in (save_dirs or []) if Path(s).exists())
    # 存档清单必须进哈希：否则确认后清空 saves_kept 就能绕过存档保护（攻击用例实测）
    body = json.dumps(
        {"game": str(root), "files": len(files), "size": size, "saves": saves},
        sort_keys=True,
    )
    return UninstallPlan(
        game_name=root.name,
        game_dir=root,
        size_bytes=size,
        file_count=len(files),
        saves_kept=saves,
        plan_id=hashlib.sha256(body.encode()).hexdigest()[:16],
    )


class UninstallGate:
    """卸载确认门：token 只由本地 CLI 生成，一次性、绑定计划哈希。"""

    def __init__(self):
        self._tokens: dict[str, str] = {}

    def issue_confirmation(self, plan: UninstallPlan) -> str:
        token = secrets.token_hex(16)
        self._tokens[token] = plan.plan_id
        return token

    def execute(
        self, plan: UninstallPlan, confirmation_token: str, quarantine_dir: str | Path
    ) -> dict:
        # 重算哈希：计划被改（换目录/换范围）即拒绝
        rebuilt = build_uninstall_plan(plan.game_dir, save_dirs=plan.saves_kept)
        if rebuilt.plan_id != plan.plan_id:
            raise ValueError("卸载计划与确认时不一致（范围已变化），拒绝执行")
        if self._tokens.get(confirmation_token) != plan.plan_id:
            raise ValueError("卸载需要 CLI 生成的一次性确认 token")
        # 只有落在游戏目录内的存档才挡；外部存档（文档/AppData）不在删除面，不该拒绝。
        # 拒绝时不消耗 token，用户处理完存档还能用同一张确认。
        root = plan.game_dir.resolve()
        inside = [s for s in plan.saves_kept if Path(s).resolve().is_relative_to(root)]
        if inside:
            raise ValueError(f"存档目录在删除面内，请先手动确认存档处理方式: {inside}")
        self._tokens.pop(confirmation_token, None)
        result = recycle(plan.game_dir, Path(quarantine_dir))
        return {
            "game": plan.game_name,
            "quarantined_to": str(result.location),
            "restorable": True,
            "files": plan.file_count,
            "size_bytes": plan.size_bytes,
        }
