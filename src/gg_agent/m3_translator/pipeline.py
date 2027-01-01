"""Ren'Py 整包机翻流水线（issue #240 T1）：扫描 → 批量机翻 → 写回中文补丁。

与 Luna 实时线完全独立（docs/translation-boundary.md：整包机翻属内置层
批量线）：只在启动前读 ``game/tl/<模板>/`` 的静态翻译模板，经可注入的
翻译后端批量机翻，再走 renpy_patch.install 写回独立的 ``gga_<目标>`` 语言
目录。不启动游戏、不注入进程、不碰运行时文本——原脚本一个字节不改，
renpy_patch.install 也只新增文件、拒绝覆盖，所以写回前不存在会被改动的
原文件；「备份」保护的是写回产物：回滚把整个补丁目录移进工作区备份区
（rename 移动，不真删），游戏回到打补丁前的状态。

- 断点续翻：逐条进度落工作区库（迁移 012 两张表）。已翻好的条目不重翻；
  进程重启（上个进程留下的 running 由启动对账标成 interrupted）、中途取消
  或部分失败后重开，都只补没翻完的条目。
- 部分失败如实计数：哪条失败就记哪条，整包绝不带失败条目写回补丁。
- 质量线（#240 E 线）：每游戏 glossary.json 术语表做译后校验（漏翻计
  warning，不影响写回）；占位符/标签校验失败可选单条重试一次，仍坏如实
  失败并计 warning；后端拒答的检出、批次重试与降级链在 quality 层（
  生产由侧车把内置翻译层包成 BatchChainTranslator 注入）。
- 抽检：完成后随机抽 N 条原文/译文，供人工核对。
翻译后端一律由调用方注入（生产从内置翻译层构造，测试用假后端），本模块
自己不发网络。
"""

from __future__ import annotations

import hashlib
import random
import re
import shutil
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from gg_agent.core import db
from gg_agent.core.safety import SafetyError
from gg_agent.m3_translator.quality import glossary_violations, placeholder_diff
from gg_agent.m3_translator.renpy_patch import (
    LocalizationError,
    Plan,
    TextUnit,
    install,
    load_template,
    validate_translation,
)

# 与 renpy_patch 的批次口径一致（条数/字符上限）；那边改了这边要同步。
MAX_BATCH_ITEMS = 24
MAX_BATCH_CHARS = 6_000

# status：running（在跑）/ completed（补丁已写回）/ failed（有失败或出错，
# 未写回）/ cancelled（用户取消）/ interrupted（侧车重启对账）/ rolled_back
# （补丁已回滚）。failed/cancelled/interrupted/rolled_back 重开都会续翻。
# stage：scan → translate → install → done。
RESUMABLE_STATUSES = ("failed", "cancelled", "interrupted", "rolled_back")

_LANG_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
_BATCH_FN = Callable[[tuple[TextUnit, ...]], dict[str, str]]


class PipelineError(RuntimeError):
    """流水线的可预期错误；message 是给人看的人话，status 是建议的 HTTP 码。"""

    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code = code
        self.status = status


def validate_target(target: str) -> str:
    """目标语言标识与 renpy_patch 同口径：小写字母开头的短标识，不能 gga_ 前缀。"""
    if not isinstance(target, str) or not _LANG_RE.fullmatch(target) or target.startswith("gga_"):
        raise PipelineError(
            "invalid_target",
            "目标语言标识无效：用小写字母开头的短标识（如 zh_hans、en），且不能以 gga_ 开头",
            status=422,
        )
    return target


def list_templates(game: Path) -> list[str]:
    """列出可用的翻译模板语言：game/tl/ 下含 .rpy 的非 gga 普通目录。"""
    tl = Path(game) / "game" / "tl"
    if not tl.is_dir() or tl.is_symlink():
        return []
    return sorted(
        entry.name
        for entry in tl.iterdir()
        if entry.is_dir()
        and not entry.is_symlink()
        and not entry.name.startswith("gga_")
        and any(p.is_file() for p in entry.rglob("*.rpy"))
    )


def find_project(start: Path, *, max_depth: int = 2) -> Path | None:
    """从 start 向下最多 max_depth 层找含 game/tl 的 Ren'Py 工程目录。

    start 本身是工程就返回它；只沿普通目录走，不进符号链接。找不到返回
    None，调用方给用户人话提示，不猜。
    """
    start = Path(start)
    if not start.is_dir() or start.is_symlink():
        return None
    if (start / "game" / "tl").is_dir() and not (start / "game").is_symlink():
        return start
    if max_depth <= 0:
        return None
    for child in sorted(start.iterdir()):
        if child.is_dir() and not child.is_symlink():
            found = find_project(child, max_depth=max_depth - 1)
            if found is not None:
                return found
    return None


def run_id_for(game: Path, template: str, target: str) -> str:
    """run_id 由（游戏路径, 模板, 目标语言）决定：同游戏同目标重开即续翻同一行。"""
    key = "\x00".join((str(Path(game).resolve()), template, target))
    return "pl_" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


# -- 进度落盘（迁移 012 的两张表） ----------------------------------------


def _upsert_run(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    game_path: str,
    game_name: str,
    template: str,
    target: str,
    backend: str,
    status: str,
    stage: str,
    total: int,
    translated: int,
    failed: int,
    warnings: int,
    patch: str,
    backup_path: str,
    detail: str,
) -> None:
    conn.execute(
        "INSERT INTO translate_pipeline_runs(run_id,game_path,game_name,template,target,"
        "backend,status,stage,total,translated,failed,warnings,patch,backup_path,detail,"
        "updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,datetime('now')) "
        "ON CONFLICT(run_id) DO UPDATE SET status=excluded.status,stage=excluded.stage,"
        "total=excluded.total,translated=excluded.translated,failed=excluded.failed,"
        "warnings=excluded.warnings,patch=excluded.patch,backup_path=excluded.backup_path,"
        "detail=excluded.detail,backend=excluded.backend,updated_at=datetime('now')",
        (
            run_id,
            game_path,
            game_name,
            template,
            target,
            backend,
            status,
            stage,
            total,
            translated,
            failed,
            warnings,
            patch,
            backup_path,
            detail,
        ),
    )


def _row_to_status(row: sqlite3.Row) -> dict:
    return {
        "run_id": row["run_id"],
        "game": row["game_name"] or Path(row["game_path"]).name,
        "game_path": row["game_path"],
        "template": row["template"],
        "target": row["target"],
        "backend": row["backend"],
        "status": row["status"],
        "stage": row["stage"],
        "total": row["total"],
        "translated": row["translated"],
        "failed": row["failed"],
        "warnings": row["warnings"],
        "patch": row["patch"],
        "backup_path": row["backup_path"],
        "detail": row["detail"],
        "updated_at": row["updated_at"],
    }


def load_status(db_path: str | Path, run_id: str) -> dict | None:
    with db.connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM translate_pipeline_runs WHERE run_id=?", (run_id,)
        ).fetchone()
    return _row_to_status(row) if row else None


def latest_status(db_path: str | Path) -> dict | None:
    with db.connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM translate_pipeline_runs ORDER BY updated_at DESC, run_id LIMIT 1"
        ).fetchone()
    return _row_to_status(row) if row else None


def reconcile_interrupted(
    db_path: str | Path, *, active_ids: set[str] | frozenset[str] = frozenset()
) -> list[str]:
    """启动对账：上个进程留下的 running 是中断，不是还在跑，标 interrupted。

    active_ids 是本进程真在跑的 run_id（同进程第二个 SidecarApp 构造时豁免，
    与 jobs 的 _ACTIVE_JOB_IDS 同思路）。
    """
    marked: list[str] = []
    with db.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT run_id FROM translate_pipeline_runs WHERE status='running'"
        ).fetchall()
        for row in rows:
            if row["run_id"] in active_ids:
                continue
            conn.execute(
                "UPDATE translate_pipeline_runs SET status='interrupted',"
                "detail='侧车重启时流水线没跑完，已标记中断；重新开始会自动续翻',"
                "updated_at=datetime('now') WHERE run_id=? AND status='running'",
                (row["run_id"],),
            )
            marked.append(row["run_id"])
        conn.commit()
    return marked


def sample_units(db_path: str | Path, run_id: str, count: int, *, seed: int | None = None) -> dict:
    """抽检：随机抽 N 条翻好的原文/译文，供人工核对。seed 给了就可复现。"""
    try:
        count = int(count)
    except (TypeError, ValueError) as exc:
        raise PipelineError("invalid_count", "count 必须是整数", status=422) from exc
    if count < 1:
        raise PipelineError("invalid_count", "count 至少为 1", status=422)
    if seed in (None, ""):
        seed = None
    else:
        try:
            seed = int(seed)
        except (TypeError, ValueError) as exc:
            raise PipelineError("invalid_seed", "seed 必须是整数", status=422) from exc
    run = load_status(db_path, run_id)
    if run is None:
        raise PipelineError("pipeline_not_found", f"没有这条流水线的记录：{run_id}", status=404)
    with db.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT unit_id,source,speaker,translation FROM translate_pipeline_units "
            "WHERE run_id=? AND ok=1",
            (run_id,),
        ).fetchall()
    if not rows:
        raise PipelineError("nothing_to_sample", "这条流水线还没有翻好的条目，没有可抽检的内容")
    picked = random.Random(seed).sample([dict(r) for r in rows], min(count, len(rows)))
    return {
        "run_id": run_id,
        "status": run["status"],
        "total": run["total"],
        "count": len(picked),
        "items": picked,
        "note": "抽检是随机样本；机器翻译质量要人工核对，抽检通过不代表全部无误",
    }


def rollback_patch(db_path: str | Path, run_id: str, backups_dir: str | Path) -> dict:
    """一键回滚：把游戏里的 gga_<目标> 补丁目录整体移进工作区备份区。

    只 rename 移动、不真删；游戏回到打补丁前的状态，补丁本体留在备份区
    可查证。已回滚过/还没写回的流水线如实拒绝，不假装成功。
    """
    run = load_status(db_path, run_id)
    if run is None:
        raise PipelineError("pipeline_not_found", f"没有这条流水线的记录：{run_id}", status=404)
    patch = Path(run["patch"]) if run["patch"] else None
    if run["status"] == "rolled_back" or patch is None or not patch.is_dir():
        raise PipelineError(
            "nothing_to_rollback",
            "这条流水线没有留在游戏里的补丁可回滚（还没写回，或已经回滚过）",
        )
    if patch.is_symlink() or not _is_patch_dir(patch, run["target"]):
        raise PipelineError(
            "invalid_patch_path", f"补丁路径不像流水线写回的目录，拒绝移动：{patch}"
        )
    dest_root = Path(backups_dir) / "translate-pipeline"
    dest_root.mkdir(parents=True, exist_ok=True)
    dest = dest_root / f"{run_id}-{time.strftime('%Y%m%d-%H%M%S')}"
    if dest.exists():
        dest = dest_root / f"{dest.name}-{uuid.uuid4().hex[:6]}"
    shutil.move(str(patch), str(dest))
    with db.connect(db_path) as conn:
        conn.execute(
            "UPDATE translate_pipeline_runs SET status='rolled_back',patch='',"
            "backup_path=?,detail='已回滚：补丁整体移到备份区，游戏回到打补丁前状态；"
            "重新开始会用已存的译文直接重装',updated_at=datetime('now') WHERE run_id=?",
            (str(dest), run_id),
        )
        conn.commit()
    return {
        "run_id": run_id,
        "status": "rolled_back",
        "backup_path": str(dest),
        "detail": "已回滚：游戏里的补丁目录已移进工作区备份区，原文件从未被改动过",
    }


def _is_patch_dir(path: Path, target: str) -> bool:
    """回滚安全栓：只动形如 game/tl/gga_<目标> 的目录，别的一律不碰。"""
    return (
        path.name == f"gga_{target}"
        and path.parent.name == "tl"
        and path.parent.parent.name == "game"
    )


def iter_batches(units: list[TextUnit]):
    """按条数/字符上限切批（口径同 renpy_patch 的批次上限）。

    超长单条单独成批，让后端或校验给出明确的单条失败，不拖垮整包。
    """
    batch: list[TextUnit] = []
    size = 0
    for unit in units:
        if len(unit.text) > MAX_BATCH_CHARS:
            if batch:
                yield tuple(batch)
                batch, size = [], 0
            yield (unit,)
            continue
        if batch and (len(batch) == MAX_BATCH_ITEMS or size + len(unit.text) > MAX_BATCH_CHARS):
            yield tuple(batch)
            batch, size = [], 0
        batch.append(unit)
        size += len(unit.text)
    if batch:
        yield tuple(batch)


class TranslatePipeline:
    """一次整包机翻的执行器：run() 阻塞跑完；cancel() 协作式打断；进度逐批落库。"""

    def __init__(
        self,
        *,
        game: Path,
        template: str,
        target: str,
        translate_batch: _BATCH_FN,
        db_path: str | Path,
        backups_dir: str | Path,
        backend: str = "",
        game_name: str = "",
        on_event: Callable[[dict], None] | None = None,
        run_id: str | None = None,
        glossary: dict[str, str] | None = None,
        retry_invalid: bool = False,
    ):
        validate_target(target)
        self.game = Path(game)
        self.template = template
        self.target = target
        self.backend = backend
        self.game_name = game_name or self.game.name
        self.run_id = run_id or run_id_for(self.game, template, target)
        self._translate_batch = translate_batch
        self._db_path = Path(db_path)
        self._backups_dir = Path(backups_dir)
        self._on_event = on_event
        self._cancel = threading.Event()
        # 质量线（#240 E 线）：术语表做译后校验（漏翻计 warning，不影响写回）；
        # 占位符校验失败可选单条重试一次（写回有硬校验，坏译文绝不上屏）。
        self._glossary = dict(glossary or {})
        self._retry_invalid = bool(retry_invalid)

    # -- 对外控制 ---------------------------------------------------------
    def cancel(self) -> None:
        """协作式取消：当前批次翻完收尾后停下，进度已落库。"""
        self._cancel.set()

    @property
    def cancel_requested(self) -> bool:
        return self._cancel.is_set()

    def status(self) -> dict:
        row = load_status(self._db_path, self.run_id)
        if row is None:
            raise PipelineError("pipeline_not_found", f"没有这条流水线的记录：{self.run_id}", 404)
        return row

    def rollback(self) -> dict:
        return rollback_patch(self._db_path, self.run_id, self._backups_dir)

    def run(self) -> dict:
        try:
            return self._run()
        except Exception as exc:  # 防后台线程静默死亡：任何意外都如实落库为失败
            return self._finish(
                status="failed",
                stage="translate",
                detail=f"流水线内部错误：{type(exc).__name__}: {exc}",
            )

    # -- 主流程 -----------------------------------------------------------
    def _run(self) -> dict:
        self._finish(status="running", stage="scan", detail="")
        try:
            plan: Plan = load_template(self.game, self.template)
        except (LocalizationError, OSError, SafetyError, UnicodeError) as exc:
            return self._finish(status="failed", stage="scan", detail=f"扫描翻译模板失败：{exc}")
        total = len(plan.units)
        done = self._load_done()
        pending = [unit for unit in plan.units if unit.id not in done]
        translated, failed, warnings = len(done), 0, self._count_warnings()
        self._finish(
            status="running",
            stage="translate",
            total=total,
            translated=translated,
            warnings=warnings,
            detail="",
        )
        for batch in iter_batches(pending):
            if self._cancel.is_set():
                return self._finish(
                    status="cancelled",
                    stage="translate",
                    total=total,
                    translated=translated,
                    failed=failed,
                    warnings=warnings,
                    detail="已取消：翻好的条目已保存，重新开始会接着翻剩余部分",
                )
            translated, failed, warnings = self._run_batch(
                batch, total=total, translated=translated, failed=failed, warnings=warnings
            )
        if failed:
            return self._finish(
                status="failed",
                stage="translate",
                total=total,
                translated=translated,
                failed=failed,
                warnings=warnings,
                detail=f"{failed} 条翻译失败，补丁没有写回；重新开始会只补失败条目",
            )
        if self._cancel.is_set():
            return self._finish(
                status="cancelled",
                stage="translate",
                total=total,
                translated=translated,
                warnings=warnings,
                detail="已取消：翻好的条目已保存，重新开始会接着翻剩余部分",
            )
        self._finish(
            status="running",
            stage="install",
            total=total,
            translated=translated,
            warnings=warnings,
            detail="",
        )
        try:
            output = install(plan, self.target, self._load_done())
        except (LocalizationError, OSError, SafetyError, UnicodeError) as exc:
            return self._finish(
                status="failed",
                stage="install",
                total=total,
                translated=translated,
                warnings=warnings,
                detail=f"补丁写回失败：{exc}",
            )
        return self._finish(
            status="completed",
            stage="done",
            total=total,
            translated=translated,
            warnings=warnings,
            patch=str(output.parent),
            detail="补丁已写回 game/tl/ 下的独立语言目录，原文件没有改动",
        )

    def _run_batch(
        self,
        batch: tuple[TextUnit, ...],
        *,
        total: int,
        translated: int,
        failed: int,
        warnings: int,
    ) -> tuple[int, int, int]:
        """翻一批并逐条落库；返回推进后的 (translated, failed, warnings)。

        失败如实计数；占位符/标签坏了写回去游戏会炸，可选单条重试一次，
        仍坏就如实失败并计 warning；术语表漏翻不影响写回（结构没坏），计
        warning 供人工核对。
        """
        try:
            results = self._translate_batch(batch)
        except Exception as exc:  # 后端整批失败：这一批如实记失败，继续下一批
            for unit in batch:
                self._record(unit, None, f"翻译后端调用失败：{type(exc).__name__}: {exc}")
            return translated, failed + len(batch), warnings
        for unit in batch:
            value = results.get(unit.id) if isinstance(results, dict) else None
            if not isinstance(results, dict):
                self._record(unit, None, "后端返回的不是 id→译文的 JSON 对象")
                failed += 1
                continue
            if value is None:
                self._record(unit, None, "后端没有返回这条的译文")
                failed += 1
                continue
            try:
                validate_translation(unit, value)
            except LocalizationError as exc:
                retried = self._retry_unit(unit) if self._retry_invalid else None
                if retried is None:
                    missing = placeholder_diff(unit.text, value if isinstance(value, str) else "")
                    warning = "占位符/标签校验未通过" + (
                        f"（缺失：{'、'.join(missing)}）" if missing else ""
                    )
                    self._record(unit, None, str(exc), warning=warning)
                    failed += 1
                    warnings += 1
                    continue
                value = retried
            missing_terms = glossary_violations(unit.text, value, self._glossary)
            warning = "术语表漏翻：" + "、".join(missing_terms) if missing_terms else ""
            self._record(unit, value, "", warning=warning)
            translated += 1
            if missing_terms:
                warnings += 1
        self._finish(
            status="running",
            stage="translate",
            total=total,
            translated=translated,
            failed=failed,
            warnings=warnings,
            detail="",
        )
        return translated, failed, warnings

    def _retry_unit(self, unit: TextUnit) -> str | None:
        """占位符校验失败后的单条重试；返回过校验的译文，仍失败返回 None。"""
        try:
            results = self._translate_batch((unit,))
        except Exception:
            return None
        value = results.get(unit.id) if isinstance(results, dict) else None
        if not isinstance(value, str):
            return None
        try:
            validate_translation(unit, value)
        except LocalizationError:
            return None
        return value

    # -- 落盘 -------------------------------------------------------------
    def _record(
        self, unit: TextUnit, translation: str | None, error: str, warning: str = ""
    ) -> None:
        with db.connect(self._db_path) as conn:
            conn.execute(
                "INSERT INTO translate_pipeline_units(run_id,unit_id,source,speaker,"
                "translation,ok,error,warning,updated_at) VALUES(?,?,?,?,?,?,?,?,datetime('now')) "
                "ON CONFLICT(run_id,unit_id) DO UPDATE SET source=excluded.source,"
                "speaker=excluded.speaker,translation=excluded.translation,ok=excluded.ok,"
                "error=excluded.error,warning=excluded.warning,updated_at=datetime('now')",
                (
                    self.run_id,
                    unit.id,
                    unit.text,
                    unit.speaker or "",
                    translation or "",
                    0 if error else 1,
                    error,
                    warning,
                ),
            )
            conn.commit()

    def _load_done(self) -> dict[str, str]:
        with db.connect(self._db_path) as conn:
            rows = conn.execute(
                "SELECT unit_id,translation FROM translate_pipeline_units WHERE run_id=? AND ok=1",
                (self.run_id,),
            ).fetchall()
        return {row["unit_id"]: row["translation"] for row in rows}

    def _count_warnings(self) -> int:
        """续翻时把库里已带警告的条目数接上，计数不因重启清零。"""
        with db.connect(self._db_path) as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM translate_pipeline_units WHERE run_id=? AND warning!=''",
                (self.run_id,),
            ).fetchone()
        return int(row["n"])

    def _finish(
        self,
        *,
        status: str,
        stage: str,
        total: int = 0,
        translated: int = 0,
        failed: int = 0,
        warnings: int = 0,
        patch: str = "",
        backup_path: str = "",
        detail: str = "",
    ) -> dict:
        with db.connect(self._db_path) as conn:
            _upsert_run(
                conn,
                run_id=self.run_id,
                game_path=str(self.game),
                game_name=self.game_name,
                template=self.template,
                target=self.target,
                backend=self.backend,
                status=status,
                stage=stage,
                total=total,
                translated=translated,
                failed=failed,
                warnings=warnings,
                patch=patch,
                backup_path=backup_path,
                detail=detail,
            )
            conn.commit()
        snapshot = load_status(self._db_path, self.run_id)
        if self._on_event is not None and snapshot is not None:
            self._on_event(snapshot)
        return snapshot
