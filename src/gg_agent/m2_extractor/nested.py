"""嵌套解压编排 + 分卷完整性（D4）。深度与跨层总字节双上限。"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from gg_agent.core.safety import SafetyError, recycle
from gg_agent.m2_extractor.detect import detect_format
from gg_agent.m2_extractor.scheduler import BackendUnavailable, Entry, Scheduler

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
    start = 1 if _PART.match(p.name) else min(present)
    missing = [n for n in range(start, max(present) + 1) if n not in present]
    return VolumeReport(m.group("base"), present, missing)


class UnrarBackend:
    """unrar 外部进程（RAR5 加密/分卷）。真路径待 Windows 真机。"""

    name = "unrar"
    formats = {"rar", "rar5"}

    def __init__(self, exe: str | None = None):
        self.exe = exe or shutil.which("unrar") or shutil.which("UnRAR.exe")

    def _run(self, args):
        if not self.exe:
            raise BackendUnavailable("unrar 未安装（待真机）")
        return subprocess.run(
            [self.exe, *args], capture_output=True, text=True, timeout=600, check=False
        )

    def list(self, archive, password=None):
        r = self._run(["lt", "-p" + (password or "-"), str(archive)])
        if r.returncode != 0:
            raise BackendUnavailable(f"unrar list 失败 rc={r.returncode}")
        out, name = [], None
        for line in r.stdout.splitlines():
            line = line.strip()
            if line.startswith("Name:"):
                name = line[5:].strip()
            elif line.startswith("Size:") and name:
                out.append(Entry(name, int(line[5:].strip() or 0)))
                name = None
        return out

    def extract(self, archive, dest, password=None):
        dest.mkdir(parents=True, exist_ok=True)
        r = self._run(["x", "-y", "-p" + (password or "-"), str(archive), str(dest) + "/"])
        if r.returncode != 0:
            raise BackendUnavailable(f"unrar extract 失败 rc={r.returncode}")

    def test(self, archive, password=None):
        return (
            bool(self.exe)
            and self._run(["t", "-p" + (password or "-"), str(archive)]).returncode == 0
        )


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
) -> NestedResult:
    """递归解压：产物里还有压缩包就继续，中间包进隔离区（红线1）。

    password_for(path)->str|None 由 D5 密码库注入。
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
        r = s.extract(path, out, password=pwd, budget=budget[0])
        if r.degraded:
            result.reports.append(f"{path.name}: {r.degraded}")
            return
        result.layers = max(result.layers, depth)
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
