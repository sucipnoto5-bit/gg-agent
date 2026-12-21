"""嵌套解压编排 + 分卷完整性（D4）。深度与跨层总字节双上限。"""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from gg_agent.core.safety import SafetyError, recycle
from gg_agent.m2_extractor.detect import detect_format
from gg_agent.m2_extractor.scheduler import Scheduler, UnrarBackend  # noqa: F401

_PART = re.compile(r"^(?P<base>.+)\.part(?P<n>\d+)\.(?P<ext>rar|7z|zip)$", re.I)
_SPLIT = re.compile(r"^(?P<base>.+\.(?:7z|zip|rar))\.(?P<n>\d{3})$", re.I)


@dataclass
class VolumeReport:
    base: str
    present: list[int]
    missing: list[int]

    @property
    def complete(self) -> bool:
        return not self.missing


def check_volumes(path: str | Path) -> VolumeReport | None:
    """分卷完整性：缺卷只报告，不硬解压。非分卷返回 None。"""
    p = Path(path)
    m = _PART.match(p.name) or _SPLIT.match(p.name)
    if not m:
        return None
    present = []
    for sib in p.parent.iterdir():
        mm = _PART.match(sib.name) or _SPLIT.match(sib.name)
        if mm and mm.group("base") == m.group("base"):
            present.append(int(mm.group("n")))
    present.sort()
    start = 1  # .001 缺了也要报，不能从现存最小卷算起
    missing = [n for n in range(start, max(present) + 1) if n not in present]
    return VolumeReport(m.group("base"), present, missing)


@dataclass
class NestedResult:
    files: list[Path] = field(default_factory=list)
    layers: int = 0
    reports: list[str] = field(default_factory=list)


def extract_nested(
    archive: str | Path,
    dest: str | Path,
    *,
    scheduler: Scheduler | None = None,
    max_depth: int = 5,
    max_total_bytes: int = 50 << 30,
    password_for=None,
    on_progress=None,
) -> NestedResult:
    """递归解压：产物里还有压缩包就继续，中间包进隔离区（红线1）。

    password_for(path)->str|None 由 D5 密码库注入。
    on_progress(dict) 可选进度回调（侧车转 SSE）；回调抛错不能杀解压。
    """
    s = scheduler or Scheduler()
    result = NestedResult()
    budget = [max_total_bytes]

    def one(path: Path, out: Path, depth: int) -> None:
        if depth > max_depth:
            result.reports.append(f"深度超限停止: {path.name}")
            return
        vol = check_volumes(path)
        if vol and not vol.complete:
            result.reports.append(f"分卷缺卷 {vol.base}: 缺 {vol.missing}，不硬解压")
            return
        pwd = password_for(path) if password_for else None
        if on_progress:
            with contextlib.suppress(Exception):  # 进度回调不能杀正事
                on_progress({"stage": "extracting", "archive": path.name, "depth": depth})
        r = s.extract(path, out, password=pwd, budget=budget[0])
        if r.degraded:
            result.reports.append(f"{path.name}: {r.degraded}")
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
        for f in r.files:
            budget[0] -= f.stat().st_size
            if budget[0] < 0:
                raise SafetyError("跨层总字节超预算")
            if detect_format(f) in ("zip", "rar", "rar5", "7z", "tar"):
                sub = out / (f.stem + "_extracted")
                one(f, sub, depth + 1)
                recycle(f, out.parent / ".quarantine")  # 中间包软删
            else:
                result.files.append(f)

    one(Path(archive), Path(dest), 1)
    return result
