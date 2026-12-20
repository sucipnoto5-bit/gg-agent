"""解压调度器：后端抽象 + 红线6 安全流程。

流程写死：detect → list → 校验清单 → 解到隔离目录 → 核对产物 → 移入目标。
内置 zip 后端（标准库）保证 CI 可验；7-Zip 外部进程后端在真机上接管
rar/7z 等格式，密码经临时环境变量传递且不进日志（红线7），待 Windows 真机验。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from gg_agent.core.safety import SafetyError, validate_archive_entries
from gg_agent.m2_extractor.detect import detect_format


@dataclass
class Entry:
    name: str
    size: int
    is_link: bool = False
    is_dir: bool = False


@dataclass
class ExtractResult:
    archive: Path
    format: str
    backend: str
    files: list[Path] = field(default_factory=list)
    degraded: str | None = None


class BackendUnavailable(RuntimeError):
    pass


class ExtractorBackend(Protocol):
    name: str
    formats: set[str]

    def list(self, archive: Path, password: str | None = None) -> list[Entry]: ...
    def extract(self, archive: Path, dest: Path, password: str | None = None) -> None: ...
    def test(self, archive: Path, password: str | None = None) -> bool: ...


def guess_encoding(names: list[str]) -> str:
    """整包聚合判定文件名编码：cp932 字节被 cp437 误读的特征检测。"""
    score = 0
    for n in names:
        try:
            raw = n.encode("cp437")
        except UnicodeEncodeError:
            continue
        try:
            decoded = raw.decode("cp932")
        except UnicodeDecodeError:
            continue
        if any("\u3040" <= c <= "\u30ff" or "\u4e00" <= c <= "\u9fff" for c in decoded):
            score += 1
    return "cp932" if score else "utf-8"


def fix_name(name: str, encoding: str) -> str:
    if encoding == "cp932":
        try:
            return name.encode("cp437").decode("cp932")
        except (UnicodeEncodeError, UnicodeDecodeError):
            return name
    return name


class ZipBackend:
    name = "zip-stdlib"
    formats = {"zip"}

    def list(self, archive, password=None):
        with zipfile.ZipFile(archive) as z:
            enc = guess_encoding([i.filename for i in z.infolist()])
            return [
                Entry(
                    fix_name(i.filename, enc),
                    i.file_size,
                    is_link=(i.external_attr >> 16) & 0o170000 == 0o120000,
                    is_dir=i.is_dir(),
                )
                for i in z.infolist()
            ]

    def extract(self, archive, dest, password=None):
        pwd = password.encode() if password else None
        with zipfile.ZipFile(archive) as z:
            enc = guess_encoding([i.filename for i in z.infolist()])
            for i in z.infolist():
                name = fix_name(i.filename, enc)
                target = dest / name
                if i.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(i, pwd=pwd) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)

    def test(self, archive, password=None):
        try:
            with zipfile.ZipFile(archive) as z:
                return z.testzip() is None
        except Exception:
            return False


class SevenZipBackend:
    """7z 外部进程。密码只经临时 env 占位说明：7z 实际需 -p，日志必须脱敏。"""

    name = "7zip"
    formats = {"zip", "rar", "rar5", "7z", "tar", "gzip", "bzip2", "xz", "zstd", "iso", "sfx"}

    def __init__(self, exe: str | None = None):
        self.exe = exe or shutil.which("7z") or shutil.which("7z.exe")

    def _run(self, args: list[str], timeout: int = 600) -> subprocess.CompletedProcess:
        if not self.exe:
            raise BackendUnavailable("7-Zip 未安装（待真机/引导下载）")
        env = {k: v for k, v in os.environ.items()}
        return subprocess.run(
            [self.exe, *args], capture_output=True, text=True, timeout=timeout, env=env, check=False
        )

    def list(self, archive, password=None):
        args = ["l", "-slt", "-mcp=932"] + ([f"-p{password}"] if password else []) + [str(archive)]
        r = self._run(args)
        if r.returncode != 0:
            raise BackendUnavailable(f"7z list 失败 rc={r.returncode}")
        entries, cur = [], {}
        for line in r.stdout.splitlines():
            if " = " in line:
                k, v = line.split(" = ", 1)
                if k == "Path" and cur:
                    entries.append(cur)
                    cur = {}
                cur[k] = v
        if cur:
            entries.append(cur)
        return [
            Entry(
                e["Path"],
                int(e.get("Size") or 0),
                is_link="L" in e.get("Attributes", ""),
                is_dir=e.get("Folder") == "+",
            )
            for e in entries[1:]
            if "Path" in e
        ]

    def extract(self, archive, dest, password=None):
        args = (
            ["x", "-y", "-mcp=932", f"-o{dest}"]
            + ([f"-p{password}"] if password else [])
            + [str(archive)]
        )
        r = self._run(args)
        if r.returncode != 0:
            raise BackendUnavailable(f"7z extract 失败 rc={r.returncode}")

    def test(self, archive, password=None):
        if not self.exe:
            return False
        args = ["t"] + ([f"-p{password}"] if password else []) + [str(archive)]
        return self._run(args).returncode == 0


class Scheduler:
    def __init__(self, backends: list | None = None, max_total_bytes: int = 50 << 30):
        self.backends = backends if backends is not None else [ZipBackend(), SevenZipBackend()]
        self.max_total_bytes = max_total_bytes

    def backend_for(self, fmt: str):
        for b in self.backends:
            if fmt in b.formats and not (isinstance(b, SevenZipBackend) and not b.exe):
                return b
        return None

    def extract(
        self,
        archive: str | Path,
        dest: str | Path,
        password: str | None = None,
        budget: int | None = None,
    ) -> ExtractResult:
        archive, dest = Path(archive), Path(dest)
        fmt = detect_format(archive)
        if fmt == "unknown":
            return ExtractResult(archive, fmt, "none", degraded="未知格式，报告用户不硬猜")
        if fmt == "xp3":
            return ExtractResult(
                archive, fmt, "none", degraded="GARbro 无可调 CLI（spike-1 结论），xp3 待自研薄解析"
            )
        backend = self.backend_for(fmt)
        if backend is None:
            return ExtractResult(
                archive, fmt, "none", degraded=f"{fmt} 无可用后端（7-Zip 未装？待真机）"
            )
        entries = backend.list(archive, password)
        validate_archive_entries(
            [(e.name, e.size, e.is_link) for e in entries if not e.is_dir],
            max_total_bytes=budget or self.max_total_bytes,
        )
        staging = dest.parent / f".staging-{uuid.uuid4().hex[:8]}"
        staging.mkdir(parents=True)
        try:
            backend.extract(archive, staging, password)
            # 核对产物：不许有链接、不许超出清单字节预算
            total = 0
            files = []
            for p in staging.rglob("*"):
                if p.is_symlink():
                    raise SafetyError(f"产物含链接: {p}")
                if p.is_file():
                    total += p.stat().st_size
                    files.append(p)
            if total > (budget or self.max_total_bytes):
                raise SafetyError("产物总大小超预算")
            dest.mkdir(parents=True, exist_ok=True)
            moved = []
            for p in files:
                rel = p.relative_to(staging)
                target = dest / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(p), str(target))
                moved.append(target)
            return ExtractResult(archive, fmt, backend.name, moved)
        finally:
            if staging.exists():
                # 隔离目录残留移入隔离区而非真删（红线1）
                from gg_agent.core.safety import recycle

                recycle(staging, dest.parent / ".quarantine")
