"""Agent 计划卡的两段式状态（issue #179），存工作区 `.gg-agent/plans/`。

HTTP 侧车（界面确认/签发码）与 MCP stdio 进程（出计划/执行）是两个
进程，确认状态必须双方都能读写——每张计划一个 JSON 文件、原子替换
（写临时文件后 os.replace），跟 `.gg-agent/mcp.json` 开关同一目录模式。

状态机：active → confirmed（界面签发码）→ executed（一次性）；
active → cancelled（取消零写入）；过期（expires）等同不存在。
参数（含密码）只留在文件里，卡面 card 永不回显它。

目录级互斥用进程内锁 + 写前重读：桌面单用户下频率极低，文件原子替换
保证不会读到半截 JSON；极端并发下最坏是丢一次状态翻转，靠
「执行一次性 + 确认码一次性」兜底，不产生任何额外落盘。
"""

from __future__ import annotations

import json
import os
import re
import secrets
import time
from pathlib import Path

_PLANS_DIR = ".gg-agent/plans"
_ID_RE = re.compile(r"[0-9a-f]{16}")
_ON = 1
_OFF = 0


class PlanNotFound(Exception):
    """计划不存在 / 已过期 / 已取消。"""


class PlanAlreadyExecuted(Exception):
    """计划已经执行过，确认码不能重放。"""


class TokenInvalid(Exception):
    """确认码缺失、不属于该计划或已用过。"""


def _plans_dir(workspace_root: str | Path) -> Path:
    return Path(workspace_root) / _PLANS_DIR


def _plan_path(workspace_root: str | Path, plan_id: str) -> Path:
    if not isinstance(plan_id, str) or not _ID_RE.fullmatch(plan_id):
        raise PlanNotFound("这张计划卡不存在、已取消或已过期，请让 Agent 重新生成")
    return _plans_dir(workspace_root) / f"{plan_id}.json"


def _read(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _live(data: dict | None) -> bool:
    return bool(data) and not data.get("cancelled") and data.get("expires", 0) >= time.time()


def _card_of(data: dict) -> dict:
    card = data.get("card") or {}
    return {
        "plan_id": data.get("plan_id", ""),
        "kind": data.get("kind", ""),
        "summary": card.get("summary", ""),
        "fields": card.get("fields", []),
        "warnings": card.get("warnings", []),
        "needs_password": bool(card.get("needs_password")),
        "created": data.get("created", 0),
        "expires": data.get("expires", 0),
        "confirmed": bool(data.get("confirmed")),
    }


def save_plan(
    workspace_root: str | Path,
    *,
    plan_id: str,
    kind: str,
    params: dict,
    card: dict,
    ttl: int = 30 * 60,
) -> dict:
    """写入/覆盖计划（同 plan_id 重出计划视为刷新有效期）。"""
    now = time.time()
    expires = now + ttl
    path = _plan_path(workspace_root, plan_id)
    data = _read(path) or {
        "plan_id": plan_id,
        "kind": kind,
        "created": now,
        "expires": expires,
        "confirmed": False,
        "executed": False,
        "cancelled": False,
        "codes": [],
        "params": params,
    }
    # 刷新卡面与有效期；已执行/已取消的计划不允许借重出复活
    if data.get("executed") or data.get("cancelled"):
        raise PlanAlreadyExecuted("这个计划已经执行过或已取消，不能重复出卡")
    data["card"] = card
    data["expires"] = expires
    data["params"] = params
    _write(path, data)
    return {**_card_of(data), "created": now, "expires": expires}


def get_active(workspace_root: str | Path, plan_id: str) -> dict | None:
    """未取消、未过期的计划（含执行参数）；否则 None。"""
    try:
        path = _plan_path(workspace_root, plan_id)
    except PlanNotFound:
        return None
    data = _read(path)
    return data if _live(data) else None


def list_pending(workspace_root: str | Path) -> list[dict]:
    """给界面的待确认清单：未执行、未取消、未过期，按创建时间正序。"""
    out = []
    directory = _plans_dir(workspace_root)
    try:
        files = sorted(directory.glob("*.json"))
    except OSError:
        return out
    for path in files:
        data = _read(path)
        if not _live(data) or data.get("executed"):
            continue
        out.append(_card_of(data))
    out.sort(key=lambda c: c.get("created", 0))
    return out


def confirm(workspace_root: str | Path, plan_id: str) -> str:
    """用户在界面确认：标记 confirmed 并签发一次性确认码。

    任何门不过都抛对应异常，调用方转人话；全程零落盘。
    """
    data = get_active(workspace_root, plan_id)
    if data is None:
        raise PlanNotFound("这张计划卡不存在、已取消或已过期，请让 Agent 重新生成")
    if data.get("executed"):
        raise PlanAlreadyExecuted("这个计划已经执行过了")
    code = secrets.token_hex(16)
    path = _plan_path(workspace_root, plan_id)
    data = _read(path) or {}
    data["confirmed"] = True
    data.setdefault("codes", []).append({"code": code, "used": _OFF})
    _write(path, data)
    return code


def cancel(workspace_root: str | Path, plan_id: str) -> bool:
    """取消：标记 cancelled，作废未用确认码；不碰任何文件。"""
    try:
        path = _plan_path(workspace_root, plan_id)
    except PlanNotFound:
        return False
    data = _read(path)
    if not data or data.get("executed"):
        return False
    data["cancelled"] = True
    for code in data.get("codes", []):
        code["used"] = _ON
    _write(path, data)
    return True


def consume_gate(workspace_root: str | Path, plan_id: str, code: str) -> dict:
    """execute 的统一门：存在 / 未取消 / 未过期 / 已确认 / 码一次性有效。

    通过则返回执行参数并销毁确认码；任一门不过都抛异常，零落盘。
    """
    try:
        path = _plan_path(workspace_root, plan_id)
    except PlanNotFound:
        raise PlanNotFound("这张计划卡不存在、已取消或已过期，请让 Agent 重新生成") from None
    data = _read(path)
    if not _live(data):
        raise PlanNotFound("这张计划卡不存在、已取消或已过期，请让 Agent 重新生成")
    if data.get("executed"):
        raise PlanAlreadyExecuted("这个计划已经执行过了，不再重复执行")
    if not data.get("confirmed"):
        raise TokenInvalid("需要用户在 GG-Agent 界面确认后拿到的一次性确认码")
    for code_entry in data.get("codes", []):
        if code_entry.get("code") == str(code or "") and not code_entry.get("used"):
            code_entry["used"] = _ON
            break
    else:
        raise TokenInvalid("确认码无效或已经用过，请在界面重新确认一次")
    _write(path, data)
    return data.get("params") or {}


def mark_executed(workspace_root: str | Path, plan_id: str) -> None:
    try:
        path = _plan_path(workspace_root, plan_id)
    except PlanNotFound:
        return
    data = _read(path)
    if data is None:
        return
    data["executed"] = True
    _write(path, data)
