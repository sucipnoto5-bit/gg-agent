"""卸载流程（Day 13）：计划 → 二次确认 → 隔离区软删除（零真删）。

卸载范围是「游戏本体 + 游戏内存档（明确勾选）+ 明确确认的外部关联目录」。
外部目录由规则探测（存档/配置/隐藏目录/其他盘同名目录）或用户/AI 补充，先在
计划里逐个列出，用户确认后才同批移入隔离区；每项在 .meta 标 scope=external，
隔离区页面可以按原路径恢复。游戏目录内的存档仍要 include_saves=true 才执行，
避免误删旧档；不勾选时计划阶段就标 blocked_by_saves。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path

from gg_agent.core.safety import (
    RecycleResult,
    external_path_depth_ok,
    protected_system_roots,
    public_user_roots,
    recycle,
    restore,
)


@dataclass
class UninstallPlan:
    game_name: str
    game_dir: Path
    size_bytes: int
    file_count: int
    saves_kept: list[str]
    plan_id: str
    external_dir_items: list[dict] | None = None
    include_saves: bool = False
    workspace_root: Path | None = None


def _is_link(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    return bool(is_junction and is_junction())


def _infer_workspace_root(game_dir: Path) -> Path | None:
    """游戏目录在 <ws>/games/<name> 下时推断工作区根；其它布局返回 None。"""
    root = game_dir.resolve()
    if root.parent.name == "games":
        return root.parent.parent
    return None


def _has_link_ancestor(path: Path) -> bool:
    """按字面路径逐层检查已存在的祖先是不是符号链接/junction。"""
    probe = Path(path.anchor)
    for part in path.parts[1:-1]:
        probe = probe / part
        if os.path.lexists(probe) and _is_link(probe):
            return True
    return False


def _dir_stats(root: Path) -> tuple[int, int]:
    """统计普通文件数量和字节数；不跟随符号链接/junction 进目录。"""
    files = 0
    total = 0
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        base = Path(dirpath)
        dirnames[:] = [name for name in dirnames if not _is_link(base / name)]
        for name in filenames:
            p = base / name
            try:
                if _is_link(p) or not p.is_file():
                    continue
                total += p.stat().st_size
                files += 1
            except OSError:
                continue
    return files, total


def _norm_key(path: Path | str) -> str:
    return os.path.normcase(str(path))


def _is_hidden(path: Path) -> bool:
    """跨平台隐藏目录判断：点开头或 Windows 隐藏属性。"""
    if any(part.startswith(".") for part in path.parts):
        return True
    try:
        attrs = getattr(path.stat(), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 0x2))


def _is_within(child: Path | str, parent: Path | str) -> bool:
    c = _norm_key(child).rstrip("\\/")
    p = _norm_key(parent).rstrip("\\/")
    return c == p or c.startswith(p + os.sep)


def _is_protected_external(
    resolved: Path,
    game_root: Path,
    workspace_root: Path | None,
) -> str | None:
    """返回拒绝原因；合法外部关联目录返回 None。"""
    if resolved == game_root or resolved.is_relative_to(game_root):
        return "不能选择游戏目录本身或其子目录"
    if game_root.is_relative_to(resolved):
        return "不能选择游戏目录的祖先目录"
    if workspace_root is not None:
        if resolved == workspace_root or resolved.is_relative_to(workspace_root):
            return "不能选择工作区内的目录"
        if workspace_root.is_relative_to(resolved):
            return "不能选择包含工作区的目录"
    if not external_path_depth_ok(resolved):
        return "外部目录层级过浅（不能是盘根或顶层目录）"
    public = {p.resolve() for p in public_user_roots()} | {game_root}
    if workspace_root is not None:
        public.add(workspace_root)
    if resolved in public:
        return "不能直接选择用户主目录或公共根目录"
    for sys_root in protected_system_roots():
        if resolved == sys_root or resolved.is_relative_to(sys_root):
            return "不能选择系统目录"
    return None


def _normalize_external_dir(
    raw: str | Path,
    game_dir: Path,
    workspace_root: str | Path | None = None,
) -> Path | None:
    p = Path(raw)
    if not p.is_absolute() or any(part == ".." for part in p.parts):
        return None
    lexical = Path(os.path.normpath(str(p)))
    if _is_link(lexical) or _has_link_ancestor(lexical) or not lexical.is_dir():
        return None
    try:
        resolved = lexical.resolve()
    except OSError:
        return None
    root = game_dir.resolve()
    ws = (
        Path(workspace_root).resolve()
        if workspace_root is not None
        else _infer_workspace_root(root)
    )
    if _is_protected_external(resolved, root, ws):
        return None
    return resolved


def validate_manual_external_dir(
    raw: str | Path,
    game_dir: str | Path,
    workspace_root: str | Path,
) -> Path:
    """校验用户/AI 补充的外部目录，拒根/公共根/系统目录/链接/工作区/本体。"""
    if not isinstance(raw, (str, Path)):
        raise ValueError("外部目录路径必须是字符串")
    text = str(raw).strip()
    if not text or "\x00" in text:
        raise ValueError("外部目录路径不能为空")
    p = Path(text).expanduser()
    if not p.is_absolute():
        raise ValueError(f"外部目录必须是绝对路径：{text}")
    if any(part == ".." for part in p.parts):
        raise ValueError(f"外部目录不能包含 ..：{text}")
    lexical = Path(os.path.normpath(str(p)))
    if _is_link(lexical) or _has_link_ancestor(lexical):
        raise ValueError(f"外部目录不能是符号链接/经过链接或 junction：{text}")
    if not lexical.exists():
        raise ValueError(f"外部目录不存在：{text}")
    if not lexical.is_dir():
        raise ValueError(f"外部路径不是目录：{text}")
    resolved = lexical.resolve()
    root = Path(game_dir).resolve()
    ws = Path(workspace_root).resolve()
    if resolved == root or resolved.is_relative_to(root):
        raise ValueError(f"外部目录不能是游戏目录本身或其子目录：{text}")
    if root.is_relative_to(resolved):
        raise ValueError(f"外部目录不能是游戏目录的祖先：{text}")
    if resolved == ws or resolved.is_relative_to(ws):
        raise ValueError(f"外部目录不能落在工作区内：{text}")
    if ws.is_relative_to(resolved):
        raise ValueError(f"外部目录不能包含工作区：{text}")
    env = os.environ
    profile = env.get("USERPROFILE") or env.get("HOME")
    profile_path = Path(profile).resolve() if profile else None
    if profile_path is not None and (
        resolved == profile_path or profile_path.is_relative_to(resolved)
    ):
        raise ValueError(f"外部目录不能是用户主目录或其父目录：{text}")
    reason = _is_protected_external(resolved, root, ws)
    if reason:
        raise ValueError(f"{reason}：{text}")
    return resolved


def collect_external_candidates(
    game_dir: str | Path,
    game_name: str,
    registered: list[tuple[str, str, str]] | None = None,
    *,
    workspace_root: str | Path | None = None,
) -> list[dict]:
    """只读汇总工作区外的关联目录候选，供 UI、Agent 和卸载计划复用。

    registered 是 DB save_locations 里的 (path, kind, source)；探测部分覆盖
    discover_save_locations + discover_game_data_dirs（隐藏/多盘/两级 AppData）。
    """
    from gg_agent.m5_library import save_backup

    root = Path(game_dir).resolve()
    ws = (
        Path(workspace_root).resolve()
        if workspace_root is not None
        else _infer_workspace_root(root)
    )
    out: list[dict] = []
    seen: set[str] = set()

    def add(path: Path, kind: str, reason: str) -> None:
        try:
            lexical = Path(os.path.normpath(str(path)))
        except (OSError, ValueError):
            return
        if not lexical.is_absolute() or any(part == ".." for part in lexical.parts):
            return
        if _is_link(lexical) or _has_link_ancestor(lexical) or not lexical.is_dir():
            return
        try:
            resolved = lexical.resolve()
        except OSError:
            return
        if _is_protected_external(resolved, root, ws):
            return
        key = _norm_key(resolved)
        if key in seen:
            return
        seen.add(key)
        stats = save_backup.location_stats(resolved)
        out.append(
            {
                "path": str(resolved),
                "kind": kind,
                "reason": reason,
                "hidden": _is_hidden(resolved),
                "file_count": stats.get("file_count", 0),
                "size_bytes": stats.get("total_bytes", 0),
            }
        )

    for raw_path, kind, source in registered or []:
        if raw_path:
            add(Path(raw_path), kind, f"存档位置（{source}）")
    for loc in save_backup.discover_save_locations(root, game_name):
        add(loc.path, loc.kind, "按游戏名探测到的存档/配置目录")
    for loc in save_backup.discover_game_data_dirs(root, game_name):
        add(loc.path, loc.kind, "按游戏名/路径规则探测到的关联目录")
    return _dedupe_paths(out)


def _inspect_entries(root: Path, limit: int = 80) -> list[dict]:
    entries: list[dict] = []
    try:
        children = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return entries
    for child in children:
        if len(entries) >= limit:
            break
        try:
            is_link = _is_link(child)
            kind = "link" if is_link else ("dir" if child.is_dir() else "file")
            size = None if kind != "file" else child.stat().st_size
            entries.append(
                {
                    "name": child.name,
                    "kind": kind,
                    "size": size,
                    "hidden": _is_hidden(child),
                }
            )
        except OSError:
            continue
    return entries


def inspect_external_dir(
    raw: str | Path,
    game_dir: str | Path,
    workspace_root: str | Path,
) -> dict:
    """只读取一个已校验的外部目录的顶层结构，供 AI 判断归属；不读文件内容。"""
    p = validate_manual_external_dir(raw, game_dir, workspace_root)
    entries = _inspect_entries(p)
    return {
        "path": str(p),
        "entries": entries,
        "truncated": len(entries) >= 80,
        "detail": "只列顶层名称/类型/大小，不读取文件内容，不修改任何东西",
    }


def uninstall_scan(
    game_dir: str | Path,
    game_name: str,
    registered: list[tuple[str, str, str]] | None = None,
    *,
    manual_dirs: list[str | dict] | None = None,
    workspace_root: str | Path | None = None,
) -> dict:
    """只读扫描：返回关联目录候选、已选目录、拒绝项和提示。

    供 GUI 与 Agent 工具共用：规则探测到的候选 + 用户/AI 指定的额外目录。
    额外目录必须通过 validate_manual_external_dir；被拒绝的不会进入可用列表。
    """
    from gg_agent.m5_library import save_backup

    root = Path(game_dir).resolve()
    registered_items = list(registered or [])
    ws = (
        Path(workspace_root).resolve()
        if workspace_root is not None
        else _infer_workspace_root(root)
    )
    candidates = collect_external_candidates(root, game_name, registered_items, workspace_root=ws)
    known = {_norm_key(Path(c["path"])): c for c in candidates}
    available = list(candidates)
    rejected: list[dict] = []
    for raw in manual_dirs or []:
        value = raw.get("path") if isinstance(raw, dict) else raw
        try:
            p = validate_manual_external_dir(
                str(value or ""), root, ws if ws is not None else root.parent
            )
        except ValueError as exc:
            rejected.append({"path": str(value or ""), "reason": str(exc)})
            continue
        key = _norm_key(p)
        if key in known:
            continue
        stats = save_backup.location_stats(p)
        item = {
            "path": str(p),
            "kind": str(raw.get("kind") or "manual") if isinstance(raw, dict) else "manual",
            "reason": (
                str(raw.get("reason") or "手动/AI 指定的关联目录")
                if isinstance(raw, dict)
                else "手动/AI 指定的关联目录"
            ),
            "hidden": _is_hidden(p),
            "file_count": stats.get("file_count", 0),
            "size_bytes": stats.get("total_bytes", 0),
        }
        available.append(item)
        known[key] = item
    deduped = _dedupe_paths(available)
    return {
        "game": Path(game_name).name,
        "candidates": deduped,
        "selected": deduped,
        "rejected": rejected,
        "count": len(deduped),
        "detail": (
            "候选按规则探测与手动/AI 补充合并，仅包含现有普通目录；不自动删除，需在卸载计划中确认"
        ),
    }


def _dedupe_paths(items: list[dict]) -> list[dict]:
    """按规范化路径去重；路径重叠时保留更深的具体目录（删除范围更小）。"""
    unique: dict[str, dict] = {}
    for item in items:
        resolved = Path(item["path"]).resolve()
        key = _norm_key(resolved)
        if key in unique:
            continue
        unique[key] = {**item, "path": str(resolved)}
    ordered = sorted(
        unique.values(),
        key=lambda item: (-len(Path(item["path"]).parts), item["path"].lower(), item["path"]),
    )
    kept: list[dict] = []
    for item in ordered:
        path = Path(item["path"])
        if any(_is_within(Path(parent["path"]), path) for parent in kept):
            continue
        kept.append(item)
    return sorted(kept, key=lambda item: item["path"])


def parse_ai_uninstall_candidates(text: str) -> tuple[list[dict], str]:
    """从 AI 回答里解析卸载候选 JSON；失败抛 ValueError，不把原文当路径执行。"""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("AI 没有返回内容")

    def pick(obj) -> tuple[list[dict], str] | None:
        notes = ""
        raw_items = None
        if isinstance(obj, list):
            raw_items = obj
        elif isinstance(obj, dict):
            raw_items = obj.get("candidates")
            if raw_items is None:
                raw_items = obj.get("paths")
            if raw_items is None:
                raw_items = obj.get("directories")
            notes = str(obj.get("notes") or obj.get("summary") or "").strip()
        if raw_items is None:
            return None
        if not isinstance(raw_items, list):
            return None
        out: list[dict] = []
        seen: set[str] = set()
        for raw in raw_items:
            if len(out) >= 50:
                break
            if isinstance(raw, str):
                path, reason = raw.strip(), ""
            elif isinstance(raw, dict):
                path = str(
                    raw.get("path") or raw.get("absolute_path") or raw.get("dir") or ""
                ).strip()
                reason = str(raw.get("reason") or raw.get("evidence") or "").strip()
            else:
                continue
            if not path:
                continue
            key = _norm_key(path)
            if key in seen:
                continue
            seen.add(key)
            out.append({"path": path, "reason": reason[:500]})
        return out, notes[:2000]

    blocks = re.findall(r"```(?:json)?\s*(.*?)```", text, flags=re.S | re.I)
    parser = json.JSONDecoder()
    for raw in [*blocks, text.strip()]:
        try:
            obj = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        picked = pick(obj)
        if picked is not None:
            return picked
    # 回答里夹了说明文字时，逐个尝试 { / [ 起始的 JSON 片段
    for idx, ch in enumerate(text):
        if ch not in "{[":
            continue
        try:
            obj, _end = parser.raw_decode(text[idx:])
        except json.JSONDecodeError:
            continue
        picked = pick(obj)
        if picked is not None:
            return picked
    # 少数模型不会严格转义 JSON 反斜杠：退一步抓绝对路径文本，结果仍由
    # 调用方逐条 validate_manual_external_dir 把关，误抓的路径会被拒绝。
    found: list[dict] = []
    seen: set[str] = set()
    patterns = (
        r"[A-Za-z]:\\[^\s\"'`<>|]+",
        r"(?<![\w:])/[^\s\"'`<>|,，。；;]+",
    )
    for pattern in patterns:
        for match in re.findall(pattern, text):
            path = match.strip().rstrip(".,;:!?)]}。，；：）】")
            if not path:
                continue
            key = _norm_key(path)
            if key in seen:
                continue
            seen.add(key)
            found.append({"path": path, "reason": ""})
            if len(found) >= 50:
                break
    if found:
        return found, ""
    raise ValueError("AI 返回里没有可解析的 JSON 候选列表（需要 candidates/paths 字段）")


def build_uninstall_plan(
    game_dir: str | Path,
    *,
    save_dirs: list[str] | None = None,
    external_dirs: list[str | dict] | None = None,
    include_saves: bool = False,
    workspace_root: str | Path | None = None,
) -> UninstallPlan:
    """生成卸载计划：本体 + 外部关联目录 + 旧存档清单。

    external_dirs 是用户确认要同批卸载的外部存档/配置目录：每项支持字符串
    或 {path, kind, reason}，只接受工作区外的普通目录，拒符号链接、游戏目录
    本身、公共/系统目录与工作区。saves/include_saves 进计划哈希；确认后改任
    何范围都会拒绝执行。
    """
    root = Path(game_dir)
    if _is_link(root):
        raise ValueError(f"游戏目录是符号链接，拒绝卸载（请传真实目录）: {root}")
    if not root.is_dir():
        raise FileNotFoundError(f"游戏目录不存在: {root}")
    ws = (
        Path(workspace_root).resolve()
        if workspace_root is not None
        else _infer_workspace_root(root)
    )
    file_count, size = _dir_stats(root)
    saves = sorted(
        {str(Path(s).resolve()) for s in (save_dirs or []) if str(s).strip() and Path(s).exists()}
    )
    external: list[dict] = []
    for raw in external_dirs or []:
        if isinstance(raw, str):
            raw = {"path": raw}
        if not isinstance(raw, dict):
            raise ValueError(f"外部关联目录格式无效：{raw!r}")
        raw_path = str(raw.get("path") or "")
        p = _normalize_external_dir(raw_path, root, ws)
        if p is None:
            raise ValueError(f"外部关联目录无效或已变化，拒绝生成计划：{raw_path or raw!r}")
        count, total = _dir_stats(p)
        external.append(
            {
                "path": str(p),
                "kind": str(raw.get("kind") or "external"),
                "reason": str(raw.get("reason") or "用户确认的关联目录"),
                "hidden": bool(raw.get("hidden", _is_hidden(p))),
                "file_count": count,
                "size_bytes": total,
            }
        )
    external = _dedupe_paths(external)
    body = json.dumps(
        {
            "game": str(root),
            "workspace": str(ws) if ws is not None else None,
            "files": file_count,
            "size": size,
            "saves": saves,
            "external": external,
            "include_saves": bool(include_saves),
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return UninstallPlan(
        game_name=root.name,
        game_dir=root,
        size_bytes=size,
        file_count=file_count,
        saves_kept=saves,
        plan_id=hashlib.sha256(body.encode()).hexdigest()[:16],
        external_dir_items=external,
        include_saves=include_saves,
        workspace_root=ws,
    )


class UninstallGate:
    """卸载确认门：token 一次性、绑定计划哈希。"""

    def __init__(self):
        self._tokens: dict[str, str] = {}

    def issue_confirmation(self, plan: UninstallPlan) -> str:
        token = secrets.token_hex(16)
        self._tokens[token] = plan.plan_id
        return token

    def execute(
        self, plan: UninstallPlan, confirmation_token: str, quarantine_dir: str | Path
    ) -> dict:
        quarantine = Path(quarantine_dir)
        ws = plan.workspace_root
        if ws is None:
            if quarantine.name == ".quarantine":
                ws = quarantine.parent.resolve()
            elif quarantine.parent.name == ".quarantine":
                ws = quarantine.parent.parent.resolve()
        rebuilt = build_uninstall_plan(
            plan.game_dir,
            save_dirs=plan.saves_kept,
            external_dirs=plan.external_dir_items or [],
            include_saves=plan.include_saves,
            workspace_root=ws,
        )
        if rebuilt.plan_id != plan.plan_id:
            raise ValueError("卸载计划与确认时不一致（范围已变化），拒绝执行")
        if self._tokens.get(confirmation_token) != plan.plan_id:
            raise ValueError("卸载需要 CLI 生成的一次性确认 token")
        root = plan.game_dir.resolve()
        inside = [s for s in plan.saves_kept if Path(s).resolve().is_relative_to(root)]
        if inside and not plan.include_saves:
            raise ValueError(f"游戏目录内有存档目录，需明确选择一并处理: {inside}")
        external_items = list(plan.external_dir_items or [])
        for item in external_items:
            src = Path(item["path"])
            if _is_link(src) or not src.is_dir():
                raise ValueError(f"外部关联目录已变化或不可用，拒绝执行：{src}")
        self._tokens.pop(confirmation_token, None)
        moved: list[dict] = []
        try:
            result = recycle(plan.game_dir, quarantine)
            moved.append(
                {
                    "path": str(plan.game_dir),
                    "kind": "game_dir",
                    "quarantined_to": str(result.location),
                    "size_bytes": plan.size_bytes,
                    "file_count": plan.file_count,
                }
            )
            for item in external_items:
                src = Path(item["path"])
                rec = recycle(src, quarantine, scope="external")
                moved.append(
                    {
                        "path": str(src),
                        "kind": item.get("kind", "external"),
                        "reason": item.get("reason", "用户确认的关联目录"),
                        "quarantined_to": str(rec.location),
                        "size_bytes": item.get("size_bytes", 0),
                        "file_count": item.get("file_count", 0),
                    }
                )
        except BaseException as exc:
            # 单次执行失败时尽量把已移动项恢复原位，避免留下半卸载状态。
            rollback_errors: list[str] = []
            for item in reversed(moved):
                try:
                    q = Path(item["quarantined_to"])
                    original = Path(item["path"])
                    if q.exists() and not original.exists():
                        original.parent.mkdir(parents=True, exist_ok=True)
                        restore(RecycleResult(original, q, "quarantine"))
                except Exception as rollback_exc:  # noqa: BLE001 - 回滚要尽力继续
                    rollback_errors.append(f"{item['path']}: {rollback_exc}")
            if rollback_errors:
                raise ValueError(
                    f"卸载失败且回滚不完整：{exc}；回滚问题：{'; '.join(rollback_errors)}"
                ) from exc
            raise
        external_moved = moved[1:]
        ext_paths = {_norm_key(item["path"]) for item in external_moved}
        included_saves = [
            s
            for s in plan.saves_kept
            if _norm_key(s) in ext_paths
            or (plan.include_saves and Path(s).resolve().is_relative_to(root))
        ]
        return {
            "game": plan.game_name,
            "quarantined_to": moved[0]["quarantined_to"] if moved else "",
            "moved": moved,
            "external_moved": external_moved,
            "included_saves": included_saves,
            "restorable": True,
            "files": plan.file_count,
            "size_bytes": plan.size_bytes,
        }
