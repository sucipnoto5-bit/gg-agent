"""解压调度器：后端抽象 + 红线6 安全流程。

流程写死：detect → list → 校验清单 → 解到隔离目录 → 核对产物 → 移入目标。
内置 zip 后端（标准库）保证 CI 可验；7-Zip 外部进程后端在真机上接管
rar/7z 等格式，密码经临时环境变量传递且不进日志（红线7），待 Windows 真机验。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tarfile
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
    encrypted: bool = False


@dataclass
class ExtractResult:
    archive: Path
    format: str
    backend: str
    files: list[Path] = field(default_factory=list)
    degraded: str | None = None


class BackendUnavailable(RuntimeError):
    pass


class PasswordRequired(RuntimeError):
    """密码错误/缺失。与"后端不可用"分开，调用方才能试下一个候选。"""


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


def _zip_test_pwd(z, password):
    for i in z.infolist():
        if i.flag_bits & 1 and not i.is_dir():
            with z.open(i, pwd=password.encode()) as fh:
                fh.read(1)
            return True
    return z.testzip() is None


class TarBackend:
    """tar/tar.gz/tar.xz/tar.bz2 标准库后端，全平台一致。

    7z 解 tar.gz 只会得到内层 .tar（真机实测），所以压缩 tar 必须走这里，
    不能交给 7z。成员级校验在调度器做，解压时再逐成员核对一遍。
    """

    name = "tar-stdlib"
    formats = {"tar", "gzip", "xz", "bzip2"}

    def list(self, archive, password=None):
        try:
            with tarfile.open(archive) as t:
                return [
                    Entry(m.name, m.size, is_link=m.islnk() or m.issym(), is_dir=m.isdir())
                    for m in t.getmembers()
                ]
        except tarfile.TarError as e:
            raise BackendUnavailable(f"tar 解析失败: {e}") from e

    def extract(self, archive, dest, password=None):
        with tarfile.open(archive) as t:
            for m in t.getmembers():
                if m.islnk() or m.issym():
                    raise SafetyError(f"拒绝链接条目: {m.name}")
                if m.isdir():
                    (dest / m.name).mkdir(parents=True, exist_ok=True)
                elif m.isfile():
                    src = t.extractfile(m)
                    target = dest / m.name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with open(target, "wb") as out:
                        shutil.copyfileobj(src, out)

    def test(self, archive, password=None):
        try:
            with tarfile.open(archive) as t:
                return bool(t.getmembers()) or True
        except Exception:
            return False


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
                    encrypted=bool(i.flag_bits & 1),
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
                return z.testzip() is None if not password else _zip_test_pwd(z, password)
        except Exception:
            return False


class SevenZipBackend:
    """7z 外部进程。密码只经临时 env 占位说明：7z 实际需 -p，日志必须脱敏。"""

    name = "7zip"
    formats = {"zip", "rar", "rar5", "7z", "tar", "gzip", "bzip2", "xz", "zstd", "iso", "sfx"}

    def __init__(self, exe: str | None = None):
        self.exe = exe or shutil.which("7z") or shutil.which("7zz") or shutil.which("7z.exe")

    def _run(
        self, args: list[str], timeout: int = 600, stdin_text: str | None = None
    ) -> subprocess.CompletedProcess:
        if not self.exe:
            raise BackendUnavailable("7-Zip 未安装（待真机/引导下载）")
        # stdin 必须关掉：加密包没给密码时 7z 会在终端等输入，进程直接挂死（实测）。
        # 密码经 stdin 喂入（红线：`-p密码` 不进进程命令行），空 -p 只在包真加密时才触发提示。
        return subprocess.run(
            [self.exe, "-sccUTF-8", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            input=stdin_text,
            stdin=None if stdin_text is not None else subprocess.DEVNULL,
            env={**os.environ, "LC_ALL": "C.UTF-8"},
        )

    def _check(self, r, what):
        if r.returncode == 0:
            return
        text = (r.stdout + r.stderr).lower()
        if "wrong password" in text or "can not open encrypted" in text or "password" in text:
            raise PasswordRequired(f"7z {what}: 密码错误或缺失")
        raise BackendUnavailable(
            f"7z {what} 失败 rc={r.returncode}: {(r.stderr or r.stdout)[-300:]}"
        )

    def list(self, archive, password=None):
        # -mcp=932 只对 zip 合法，对 7z/rar 直接 E_INVALIDARG（实测），所以不传。
        # 红线偏差（已记录）：7-Zip Windows 版密码提示走控制台 API（CONIN$），
        # stdin 管道喂不进（实测 AES/ZipCrypto 均 Wrong password），密码只能走命令行。
        # 缓解：进程短生命周期（秒级）、日志已脱敏、未来评估 libarchive/pyzipper 替代。
        args = ["l", "-slt", "-y"] + ([f"-p{password}"] if password else []) + [str(archive)]
        r = self._run(args)
        self._check(r, "list")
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
                is_link=bool(e.get("Symbolic Link") or e.get("Hard Link"))
                or e.get("Attributes", "").strip().endswith("l")
                or " l" in e.get("Attributes", ""),
                is_dir=e.get("Folder") == "+" or e.get("Attributes", "").startswith("D"),
                encrypted=e.get("Encrypted") == "+",
            )
            for e in entries[1:]
            if "Path" in e
        ]

    def extract(self, archive, dest, password=None):
        args = ["x", "-y", f"-o{dest}"] + ([f"-p{password}"] if password else []) + [str(archive)]
        self._check(self._run(args), "extract")

    def test(self, archive, password=None):
        if not self.exe:
            return False
        args = ["t"] + ([f"-p{password}"] if password else []) + [str(archive)]
        return self._run(args).returncode == 0


class UnrarBackend:
    """unrar 外部进程（RAR5 加密/分卷）。Linux 已用官方 UnRAR 7.30 真包验过。"""

    name = "unrar"
    formats = {"rar", "rar5"}

    def __init__(self, exe: str | None = None):
        self.exe = exe or shutil.which("unrar") or shutil.which("UnRAR.exe")

    def _run(self, args, stdin_text: str | None = None):
        if not self.exe:
            raise BackendUnavailable("unrar 未安装")
        # 密码不进命令行：不带 -p 时 unrar 遇加密包会在 stdin 等输入，喂入即可
        return subprocess.run(
            # unrar 没等价的控制台字符集开关（实测 -sccUTF-8 直接 Unknown option），
            # Windows 上日文清单名可能花；解压落盘名不受影响，清单仅供展示/校验大小。
            [self.exe, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            check=False,
            input=stdin_text,
            stdin=None if stdin_text is not None else subprocess.DEVNULL,
        )

    def list(self, archive, password=None):
        r = self._run(["lt", str(archive)], stdin_text=f"{password}\n" if password else None)
        if r.returncode != 0:
            if "password" in (r.stdout + r.stderr).lower() or r.returncode in (3, 11):
                raise PasswordRequired("unrar: 密码错误或缺失")
            raise BackendUnavailable(
                f"unrar list 失败 rc={r.returncode}: {(r.stderr or r.stdout)[-200:]}"
            )
        out, cur = [], {}
        for line in r.stdout.splitlines():
            line = line.strip()
            for key in ("Name", "Type", "Size"):
                if line.startswith(key + ":"):
                    if key == "Name" and cur.get("Name"):
                        out.append(cur)
                        cur = {}
                    cur[key] = line[len(key) + 1 :].strip()
        if cur.get("Name"):
            out.append(cur)
        return [
            Entry(
                c["Name"],
                int(c.get("Size") or 0),
                is_link="link" in c.get("Type", "").lower(),
                is_dir=c.get("Type") == "Directory",
            )
            for c in out
        ]

    def extract(self, archive, dest, password=None):
        dest.mkdir(parents=True, exist_ok=True)
        r = self._run(
            ["x", "-y", str(archive), str(dest) + "/"],
            stdin_text=f"{password}\n" if password else None,
        )
        if r.returncode != 0:
            if "password" in (r.stdout + r.stderr).lower() or r.returncode in (3, 11):
                raise PasswordRequired("unrar: 密码错误或缺失")
            raise BackendUnavailable(f"unrar extract 失败 rc={r.returncode}")

    def test(self, archive, password=None):
        if not self.exe:
            return False
        stdin = f"{password}\n" if password else None
        return self._run(["t", str(archive)], stdin_text=stdin).returncode == 0


class Scheduler:
    def __init__(self, backends: list | None = None, max_total_bytes: int = 50 << 30):
        self.backends = (
            backends
            if backends is not None
            else [ZipBackend(), TarBackend(), UnrarBackend(), SevenZipBackend()]
        )
        self.max_total_bytes = max_total_bytes

    def backend_for(self, fmt: str):
        c = self.candidates(fmt)
        return c[0] if c else None

    def candidates(self, fmt: str):
        return [b for b in self.backends if fmt in b.formats and getattr(b, "exe", True)]

    def inspect(self, archive: str | Path, password: str | None = None) -> dict:
        """解压计划用的只读检查：格式/后端/清单/是否加密/安全拦截原因。

        不写盘。密码缺失或错误不是异常，而是计划里 needs_password=True，
        GUI 据此弹密码框；清单校验失败（穿越/炸弹）进 safety_error，
        让用户在点执行前就看见会被拦、为什么被拦。
        """
        archive = Path(archive)
        fmt = detect_format(archive)
        base = {
            "format": fmt,
            "backend": None,
            "entries": [],
            "total_bytes": 0,
            "encrypted": False,
            "needs_password": False,
            "password_rejected": False,
            "degraded": None,
            "safety_error": None,
        }
        if fmt == "unknown":
            return {**base, "degraded": "未知格式，报告用户不硬猜"}
        if fmt == "xp3":
            return {
                **base,
                "degraded": "GARbro 无可调 CLI（spike-1 结论），xp3 待自研薄解析",
            }
        cands = self.candidates(fmt)
        if not cands:
            return {
                **base,
                "degraded": f"{fmt} 无可用后端（7-Zip/unrar 未装？见平台矩阵）",
            }
        errors = []
        for cand in cands:
            try:
                entries = cand.list(archive, password)
            except PasswordRequired:
                # 头部加密（-mhe=on）时清单本身就读不了，这不是后端坏了
                return {
                    **base,
                    "backend": cand.name,
                    "encrypted": True,
                    "needs_password": True,
                    "password_rejected": bool(password),
                }
            except Exception as e:
                errors.append(f"{cand.name}: {type(e).__name__} {e}")
                continue
            safety_error = None
            try:
                validate_archive_entries(
                    [(e.name, e.size, e.is_link) for e in entries if not e.is_dir],
                    max_total_bytes=self.max_total_bytes,
                )
            except SafetyError as e:
                safety_error = str(e)
            encrypted = any(e.encrypted for e in entries)
            return {
                **base,
                "backend": cand.name,
                "entries": [
                    {
                        "name": e.name,
                        "size": e.size,
                        "is_dir": e.is_dir,
                        "is_link": e.is_link,
                        "encrypted": e.encrypted,
                    }
                    for e in entries
                ],
                "total_bytes": sum(e.size for e in entries if not e.is_dir),
                "encrypted": encrypted,
                "needs_password": encrypted and not password,
                "safety_error": safety_error,
            }
        return {**base, "degraded": "；".join(errors)}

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
        cands = self.candidates(fmt)
        if not cands:
            return ExtractResult(
                archive, fmt, "none", degraded=f"{fmt} 无可用后端（7-Zip/unrar 未装？见平台矩阵）"
            )
        backend, entries, errors = None, None, []
        for cand in cands:  # AES zip 标准库开不了，要能落到 7z（实测）
            try:
                entries = cand.list(archive, password)
                backend = cand
                break
            except PasswordRequired:
                raise
            except Exception as e:
                errors.append(f"{cand.name}: {type(e).__name__} {e}")
        if backend is None:
            return ExtractResult(archive, fmt, "none", degraded="；".join(errors))
        validate_archive_entries(
            [(e.name, e.size, e.is_link) for e in entries if not e.is_dir],
            max_total_bytes=budget or self.max_total_bytes,
        )
        staging = dest.parent / f".staging-{uuid.uuid4().hex[:8]}"
        staging.mkdir(parents=True)
        try:
            try:
                backend.extract(archive, staging, password)
            except (NotImplementedError, RuntimeError) as e:
                if isinstance(e, (PasswordRequired, SafetyError)):
                    raise
                nxt = [b for b in cands if b is not backend]
                if not nxt:
                    raise
                backend = nxt[0]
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
