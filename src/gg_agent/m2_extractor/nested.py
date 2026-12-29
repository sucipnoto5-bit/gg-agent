"""嵌套解压编排（D4）。深度与跨层总字节双上限。

分卷完整性搬去了 volumes.py——调度器也要用它（点 .003 要归一到
第一卷），放这儿会循环导入。check_volumes 在这儿仍可导入，旧调用方不用改。
"""

from __future__ import annotations

import contextlib
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from gg_agent.core.cancel import check_cancel
from gg_agent.core.safety import SafetyError, recycle
from gg_agent.m2_extractor.detect import detect_format
from gg_agent.m2_extractor.scheduler import Scheduler, UnrarBackend  # noqa: F401
from gg_agent.m2_extractor.volumes import VolumeReport, _match, check_volumes  # noqa: F401


@dataclass
class NestedResult:
    files: list[Path] = field(default_factory=list)
    layers: int = 0
    reports: list[str] = field(default_factory=list)
    details: list[dict] = field(default_factory=list)  # 逐包诊断/救援/改名，侧车透传
    # 逐包失败（结构化）：reports 是给人看的句子，调用方判成败要看这里。
    # 以前失败只进 reports，任务层照常报 done、files=[]（BCJ2 无外部
    # 7-Zip 时实测），假成功就是这么来的。
    failures: list[dict] = field(default_factory=list)


def _assemble_scattered(path: Path, vol, dest: Path, scheduler, password_for):
    """分卷散落找齐（学 DeepUnzip 编排，不嵌其代码）。

    第一卷在 a/、其余卷藏在兄弟目录的 wrapper 包里是资源站常见形态。
    在 path 的上两级内找：散落的同组卷文件 + 能打开的 wrapper 包
    （解到暂存区再挑卷）。找到新卷才拼一套副本到 dest/.assemble，
    原文件不动；找不到返回 None，调用方按原诊断走。
    """
    if vol is None or vol.kind not in ("split", "part"):
        return None
    if not vol.missing and len(vol.present) > 1:
        return None
    root = path.parent.parent
    if not root.is_dir():
        return None
    staging = dest.parent / ".assemble" / vol.base
    found: dict[int, Path] = {}
    wrappers = []
    for cand in sorted(root.rglob("*")):
        if not cand.is_file() or cand == path:
            continue
        if ".quarantine" in cand.parts or ".assemble" in cand.parts:
            continue
        if len(cand.relative_to(root).parts) > 3:
            continue
        m = _match(cand.name)
        if m and m[0] == vol.kind and m[1] == vol.base and m[2] not in vol.present:
            found.setdefault(m[2], cand)
        elif detect_format(cand) in ("zip", "7z", "rar", "rar5", "tar"):
            wrappers.append(cand)
    for i, wrapper in enumerate(wrappers[:20]):
        wout = staging / f"wrapper{i}"
        try:
            r = scheduler.extract(
                wrapper, wout, password=password_for(wrapper) if password_for else None
            )
        except Exception:
            continue
        for f in r.files:
            m = _match(f.name)
            if m and m[0] == vol.kind and m[1] == vol.base and m[2] not in vol.present:
                found.setdefault(m[2], f)
    if not found:
        return None
    assembled = staging / "set"
    assembled.mkdir(parents=True, exist_ok=True)
    for src in list(vol.paths) + [found[n] for n in sorted(found)]:
        shutil.copy2(src, assembled / src.name)
    first = assembled / vol.paths[0].name
    return first, sorted(found)


def extract_nested(
    archive: str | Path,
    dest: str | Path,
    *,
    scheduler: Scheduler | None = None,
    max_depth: int = 5,
    max_total_bytes: int = 50 << 30,
    password_for=None,
    on_progress=None,
    recover: bool = False,
    should_cancel=None,
) -> NestedResult:
    """递归解压：产物里还有压缩包就继续，中间包进隔离区（红线1）。

    password_for(path)->str|None 由 D5 密码库注入。
    on_progress(dict) 可选进度回调（侧车转 SSE）；回调抛错不能杀解压。
    should_cancel（issue #57）每层入口和产物遍历时查，透传调度器；
    命中抛 JobCancelled，已解出的外层产物留在 dest，由任务层隔离。
    """
    s = scheduler or Scheduler()
    result = NestedResult()
    budget = [max_total_bytes]

    def one(path: Path, out: Path, depth: int) -> None:
        check_cancel(should_cancel)
        if depth > max_depth:
            msg = f"嵌套太深（超过 {max_depth} 层），这一层没解：{path.name}"
            result.reports.append(f"深度超限停止: {path.name}")
            result.failures.append(
                {"archive": path.name, "depth": depth, "degraded": msg, "diagnosis": None}
            )
            return
        vol = check_volumes(path)
        if depth == 1 and vol is not None:
            got = _assemble_scattered(path, vol, out, s, password_for)
            if got is not None:
                path, extra = got
                result.reports.append(
                    f"分卷散落已找齐拼装：补回卷 {extra}（原文件未动，拼装副本在 .assemble）"
                )
                vol = check_volumes(path)
        if vol and not vol.complete:
            msg = f"分卷不完整：{vol.base} 缺第 {vol.missing} 卷，补齐了再解"
            result.reports.append(f"分卷缺卷 {vol.base}: 缺 {vol.missing}，不硬解压")
            result.failures.append(
                {"archive": path.name, "depth": depth, "degraded": msg, "diagnosis": None}
            )
            return
        pwd = password_for(path) if password_for else None
        if on_progress:
            with contextlib.suppress(Exception):  # 进度回调不能杀正事
                on_progress({"stage": "extracting", "archive": path.name, "depth": depth})
        r = s.extract(
            path,
            out,
            password=pwd,
            budget=budget[0],
            recover=recover,
            should_cancel=should_cancel,
        )
        if r.diagnosis or r.recovery or r.name_changes or r.warnings:
            result.details.append(
                {
                    "archive": path.name,
                    "diagnosis": r.diagnosis,
                    "recovery": r.recovery,
                    "name_changes": r.name_changes,
                    "warnings": r.warnings,
                }
            )
        if r.recovery:
            # 救援产物照常往下走（内层包还能继续解），但报告必须
            # 明说这是残的，不能和完整解压一个样子
            result.reports.append(f"{path.name}: 包已损坏，救援结果——{r.recovery['summary']}")
        for w in r.warnings:
            result.reports.append(f"{path.name}: {w['message']}。{w['suggestion']}")
        if r.degraded:
            result.reports.append(f"{path.name}: {r.degraded}")
            result.failures.append(
                {
                    "archive": path.name,
                    "depth": depth,
                    "degraded": r.degraded,
                    "diagnosis": r.diagnosis,
                }
            )
            return
        result.layers = max(result.layers, depth)
        if on_progress:
            with contextlib.suppress(Exception):  # 进度回调不能杀正事
                on_progress(
                    {
                        "stage": "layer_done",
                        "archive": path.name,
                        "depth": depth,
                        "files": len(r.files),
                        "backend": r.backend,
                        "format": r.format,
                    }
                )
        consumed: set[Path] = set()
        for f in r.files:
            check_cancel(should_cancel)
            if f in consumed or not f.exists():
                continue
            budget[0] -= f.stat().st_size
            if budget[0] < 0:
                raise SafetyError("跨层总字节超预算")
            if detect_format(f) in ("zip", "rar", "rar5", "7z", "tar", "iso", "nsis", "cab"):
                # 图种/自解压的内层格式已经是 zip/7z/rar 了，自动跟进去；
                # 普通 exe 是 pe，不会被当包再解一层
                sub = out / (f.stem + "_extracted")
                volumes = check_volumes(f)
                one(f, sub, depth + 1)
                # 分卷整套一起退场，不然 .002… 会作为"游戏文件"留在产物里
                for part in volumes.paths if volumes and volumes.complete else [f]:
                    consumed.add(part)
                    if part.exists():
                        recycle(part, out.parent / ".quarantine")  # 中间包软删
            else:
                result.files.append(f)

    one(Path(archive), Path(dest), 1)
    return result
