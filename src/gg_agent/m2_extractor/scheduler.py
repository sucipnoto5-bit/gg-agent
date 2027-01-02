"""解压调度器：后端抽象 + 红线6 安全流程。

流程写死：detect → list → 校验清单 → 解到隔离目录 → 核对产物 → 移入目标。
内置 zip/tar 后端（标准库）保证 CI 可验；7z 优先走进程内的 py7zr
（装了才有，密码不用上命令行，见 docs/archive-formats.md 的评估），
解不了的（BCJ2 等）落到 7-Zip 外部进程；rar 走 unrar。

后端之间必须真能降级，不能只在 list 阶段降级。APK 的重叠条目就是
list 一切正常、解到一半才抛 BadZipFile（issue #27），当时 extract
只接 NotImplementedError/RuntimeError，于是整个任务崩掉。现在每个
后端用自己的隔离目录，失败就换下一个；密码错误和安全拦截不换，
换后端解决不了这两件事，只会把错误说得更含糊。

清单到手后先算 Windows 名字映射（winpaths），计划和落盘用同一份；
全部后端都失败时不把报错原文甩给用户，走 diagnose 归类，调用方
明确要求的话再走 recover 逐文件救援。拼包的偏移太大时外部工具
自己找不到包（实测 unrar 10MB 前缀就说 not RAR archive，7z 同样
有扫描上限），那种情况把内嵌段物化成临时文件再喂，见 _Source。
"""

from __future__ import annotations

import importlib.util
import inspect
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from gg_agent.core.cancel import JobCancelled, check_cancel
from gg_agent.core.safety import SafetyError, validate_archive_entries
from gg_agent.m2_extractor import diagnose as diag
from gg_agent.m2_extractor.detect import Detection, probe
from gg_agent.m2_extractor.disc import (
    ToolVersion,
    disc_siblings,
    find_rev_files,
    judge_disc,
    judge_rev,
    parse_unrar_banner,
    to_iso,
)
from gg_agent.m2_extractor.recover import reconcile, recover_zip
from gg_agent.m2_extractor.volumes import check_volumes, open_archive_stream, plan_volume_repair
from gg_agent.m2_extractor.winpaths import fix_name, guess_encoding, plan_names

__all__ = ["BackendUnavailable", "Entry", "ExtractResult", "PasswordRequired",
           "Py7zrBackend", "Scheduler", "SevenZipBackend", "TarBackend",
           "UnrarBackend", "ZipBackend", "fix_name", "guess_encoding"]  # fmt: skip


@dataclass
class Entry:
    name: str
    size: int
    is_link: bool = False
    is_dir: bool = False
    encrypted: bool = False
    # WinZip AES 加密的条目。encrypted 只说「要密码」；aes 说明是哪一种加密——
    # 标准库只会传统的 ZipCrypto，遇到 AES 密码再对也解不开（issue #220）。
    aes: bool = False


@dataclass
class ExtractResult:
    archive: Path
    format: str
    backend: str
    files: list[Path] = field(default_factory=list)
    degraded: str | None = None
    container: str | None = None  # sfx / jpeg / mp4…，包藏在哪儿
    diagnosis: dict | None = None  # diagnose.Diagnosis.as_dict()，GUI 分支用
    recovery: dict | None = None  # 救援报告：救回/残缺/丢失清单
    name_changes: list[dict] = field(default_factory=list)  # Windows 名字映射改了什么
    warnings: list[dict] = field(default_factory=list)  # 成功了但有话要说（文件消失之类）


class BackendUnavailable(RuntimeError):
    pass


class PasswordRequired(RuntimeError):
    """密码错误/缺失。与"后端不可用"分开，调用方才能试下一个候选。"""


class ExtractorBackend(Protocol):
    name: str
    formats: set[str]

    def list(self, archive: Path, password: str | None = None) -> list[Entry]: ...
    def extract(
        self, archive: Path, dest: Path, password: str | None = None, should_cancel=None
    ) -> None: ...
    def test(self, archive: Path, password: str | None = None) -> bool: ...


def _zip_test_pwd(z, password):
    for i in z.infolist():
        if i.flag_bits & 1 and not i.is_dir():
            with z.open(i, pwd=password.encode()) as fh:
                fh.read(1)
            return True
    return z.testzip() is None


# WinZip AES 在 ZIP 清单中使用方法号 99。只读清单，不打开条目内容。
_ZIP_AES_METHOD = 99


def _content_backend(backend, entries: list[Entry], cands) -> str | None:
    """能列清单不等于能解内容。计划和执行共用同一份后端选择。"""
    if backend.name == "zip-stdlib" and any(e.aes for e in entries):
        return next((b.name for b in cands if b.name == "7zip"), None)
    return backend.name


class TarBackend:
    """tar/tar.gz/tar.xz/tar.bz2 标准库后端，全平台一致。

    7z 解 tar.gz 只会得到内层 .tar（真机实测），所以压缩 tar 必须走这里，
    不能交给 7z。成员级校验在调度器做，解压时再逐成员核对一遍。
    """

    name = "tar-stdlib"
    formats = {"tar", "gzip", "xz", "bzip2"}
    available = True

    def list(self, archive, password=None, det=None):
        try:
            with tarfile.open(archive) as t:
                return [
                    Entry(m.name, m.size, is_link=m.islnk() or m.issym(), is_dir=m.isdir())
                    for m in t.getmembers()
                ]
        except tarfile.TarError as e:
            raise BackendUnavailable(f"tar 解析失败: {e}") from e

    def extract(self, archive, dest, password=None, det=None, names=None, should_cancel=None):
        with tarfile.open(archive) as t:
            for m in t.getmembers():
                check_cancel(should_cancel)  # 逐成员查：取消停在成员边界
                if m.islnk() or m.issym():
                    raise SafetyError(f"拒绝链接条目: {m.name}")
                rel = names.apply(m.name) if names else m.name
                if m.isdir():
                    (dest / rel).mkdir(parents=True, exist_ok=True)
                elif m.isfile():
                    src = t.extractfile(m)
                    target = dest / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with open(target, "wb") as out:
                        shutil.copyfileobj(src, out)

    def test(self, archive, password=None, det=None):
        try:
            with tarfile.open(archive) as t:
                return bool(t.getmembers()) or True
        except Exception:
            return False


class ZipBackend:
    name = "zip-stdlib"
    formats = {"zip"}
    available = True

    def _open(self, archive, det=None):
        # 图种/自解压/分卷都由流解决：跳过前缀、各卷接起来
        return open_archive_stream(archive, det.offset if det else 0)

    def list(self, archive, password=None, det=None):
        with self._open(archive, det) as stream, zipfile.ZipFile(stream) as z:
            enc = guess_encoding([i.filename for i in z.infolist()])
            return [
                Entry(
                    fix_name(i.filename, enc),
                    i.file_size,
                    is_link=(i.external_attr >> 16) & 0o170000 == 0o120000,
                    is_dir=i.is_dir(),
                    encrypted=bool(i.flag_bits & 1),
                    aes=i.compress_type == _ZIP_AES_METHOD,
                )
                for i in z.infolist()
            ]

    def extract(self, archive, dest, password=None, det=None, names=None, should_cancel=None):
        pwd = password.encode() if password else None
        with self._open(archive, det) as stream, zipfile.ZipFile(stream) as z:
            enc = guess_encoding([i.filename for i in z.infolist()])
            for i in z.infolist():
                check_cancel(should_cancel)  # 逐成员查；大成员 copyfileobj 内不停
                name = fix_name(i.filename, enc)
                # 名字在写盘前就映射好：Windows 上冒号和保留名等不到
                # 产物核对那步，open() 自己就先抛了
                target = dest / (names.apply(name) if names else name)
                if i.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    with z.open(i, pwd=pwd) as src, open(target, "wb") as out:
                        shutil.copyfileobj(src, out)
                except RuntimeError as e:
                    # "Bad password" / "password required"：换后端也没用，
                    # 明确告诉上层这是密码问题
                    if "password" in str(e).lower():
                        raise PasswordRequired("zip: 密码错误或缺失") from e
                    raise

    def test(self, archive, password=None, det=None):
        try:
            with self._open(archive, det) as stream, zipfile.ZipFile(stream) as z:
                return z.testzip() is None if not password else _zip_test_pwd(z, password)
        except Exception:
            return False


def _run_cancellable(argv, *, timeout, stdin_data, should_cancel, **popen_kw):
    """subprocess.run 的可取消版（issue #57）：轮询等待，取消就 kill。

    只在调用方给了 should_cancel 时走这条；没给的保持 subprocess.run
    原路径，行为一寸不变。communicate 超时后可重复调用（官方文档的
    重试姿势），input 只在第一次传。kill 后等进程真退出再抛
    JobCancelled，免得暂存目录还在被写就被移进隔离区。
    """
    check_cancel(should_cancel)
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **popen_kw,
    )
    deadline = time.monotonic() + timeout
    data = stdin_data
    while True:
        try:
            out, err = proc.communicate(input=data, timeout=0.2)
            return subprocess.CompletedProcess(argv, proc.returncode, out, err)
        except subprocess.TimeoutExpired:
            data = None  # 已喂过/正在喂，重复传 input 会报错
            if should_cancel is not None and should_cancel():
                proc.kill()
                proc.wait()
                raise JobCancelled("任务已取消，外部解压进程已终止") from None
            if time.monotonic() > deadline:
                proc.kill()
                proc.wait()
                raise subprocess.TimeoutExpired(argv, timeout) from None


# 外部后端的可执行文件发现。以前在构造函数里 shutil.which 一次就定死：
# 侧车起来之后才装 7-Zip 的用户，重启应用前永远 backend_missing（issue #219）。
# 现在改成惰性解析：显式传入的路径优先；否则每次用到时查 PATH + 平台默认
# 安装目录（官方安装器不改 PATH），找到了缓存到文件消失为止，找不到的
# 60 秒内不重扫，免得每个文件都白扫一遍 PATH。

_DISCOVERY_RETRY_SECONDS = 60.0
_discovered: dict[str, str | None] = {}
_next_scan_at: dict[str, float] = {}

# 默认目录展开后必须是绝对路径，缺少环境变量时不能回退到当前目录。
_SEVENZIP_DEFAULT_DIRS = (
    r"%ProgramFiles%\7-Zip",
    r"%ProgramFiles(x86)%\7-Zip",
    r"%LocalAppData%\Programs\7-Zip",
    "/usr/local/bin",
    "/opt/homebrew/bin",
)
_UNRAR_DEFAULT_DIRS = (
    r"%ProgramFiles%\WinRAR",
    r"%ProgramFiles(x86)%\WinRAR",
    "/usr/local/bin",
    "/opt/homebrew/bin",
)
# .rev 缺卷重建要用完整版 rar 的 rc（unrar 没有这条命令），发现逻辑同款
_RAR_DEFAULT_DIRS = (
    r"%ProgramFiles%\WinRAR",
    r"%ProgramFiles(x86)%\WinRAR",
    r"%ProgramFiles%\RAR",
    "/usr/local/bin",
    "/opt/homebrew/bin",
)
_RAR_LOOKUP_NAMES = ("rar", "Rar.exe", "WinRAR.exe")


def _bundled_dirs() -> tuple[str, ...]:
    """随包内置的可执行目录：优先于 PATH 与系统安装目录。

    打包后 7z.exe/UnRAR.exe 经 PyInstaller --add-binary 落在侧车
    同目录或 _internal（PyInstaller 6 onedir 约定）；开发态用仓库
    assets/bin/ 里 vendored 的一份。零外置依赖（Sato 2026-12-30
    拍板）：优先用应用自带的一体化模块，系统装没装都不影响。
    """
    dirs: list[str] = []
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(sys.executable)
        dirs.append(exe_dir)
        dirs.append(os.path.join(exe_dir, "_internal"))
        # onefile 模式：--add-binary 的文件运行时解到临时目录
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            dirs.append(meipass)
    source = Path(__file__).resolve()
    if len(source.parents) >= 4:
        dirs.append(str(source.parents[3] / "assets" / "bin"))
    return tuple(dirs)


def discover_exe(
    key: str, names: tuple[str, ...], default_dirs: tuple[str, ...] = ()
) -> str | None:
    """按 names 找可执行文件：随包内置目录 → PATH → default_dirs，带缓存。

    随包目录最优先（每次都看，目录小命中即回，不受负缓存影响）——
    应用自带的一体化模块，不依赖系统装没装 7-Zip/WinRAR。正缓存只在
    文件还在时有效（卸载了立刻重找）；负缓存 60 秒，让「装完不用
    重启」成为事实的同时，不在没有 7-Zip 的机器上每个包扫一遍 PATH。
    """
    cached = _discovered.get(key)
    if cached is not None and os.path.isfile(cached) and os.access(cached, os.X_OK):
        return cached
    now = time.monotonic()
    # 只缓存 PATH 未命中；官方安装器不一定改 PATH，默认目录每次都要看。
    scan_path = cached is not None or now >= _next_scan_at.get(key, 0.0)
    found: str | None = None
    for d in _bundled_dirs():
        directory = Path(d)
        if not directory.is_absolute() or not directory.is_dir():
            continue
        for name in names:
            cand = directory / name
            if cand.is_file() and os.access(cand, os.X_OK):
                found = str(cand)
                break
        if found:
            break
    if not found and scan_path:
        for name in names:
            found = shutil.which(name)
            if found:
                break
    if not found:
        for d in default_dirs:
            directory = Path(os.path.expandvars(d))
            if not directory.is_absolute():
                continue
            for name in names:
                cand = directory / name
                if cand.is_file() and os.access(cand, os.X_OK):
                    found = str(cand)
                    break
            if found:
                break
    _discovered[key] = found
    if found is None and scan_path:
        _next_scan_at[key] = now + _DISCOVERY_RETRY_SECONDS
    return found


class SevenZipBackend:
    """7-Zip 外部进程，格式覆盖最全的那一个。

    图种、自解压、分卷它自己都认（实测 26.06 会报 Offset 和 Split），
    所以内嵌包不用先切出来。普通 PE 不能给它：它会把 .text/.rdata
    当条目列出来，这道门在 detect 那边关。
    """

    name = "7zip"
    needs_file = True  # 吃路径不吃流，大偏移要 _Source 物化
    formats = {
        "zip", "rar", "rar5", "7z", "tar", "gzip", "bzip2", "xz", "zstd",
        "iso", "nsis", "cab", "lzh", "arj", "wim", "dmg",
    }  # fmt: skip

    _LOOKUP_NAMES = ("7z", "7zz", "7z.exe")
    _DISCOVER_KEY = "7zip"

    def __init__(self, exe: str | None = None):
        self._exe = exe

    @property
    def exe(self) -> str | None:
        """显式传入的路径优先；否则惰性发现（PATH + 默认安装目录）。"""
        return self._exe or discover_exe(
            self._DISCOVER_KEY, self._LOOKUP_NAMES, _SEVENZIP_DEFAULT_DIRS
        )

    @property
    def available(self):
        return bool(self.exe)

    def _run(
        self,
        args: list[str],
        timeout: int = 600,
        stdin_text: str | None = None,
        should_cancel=None,
    ) -> subprocess.CompletedProcess:
        if not self.exe:
            raise BackendUnavailable("7-Zip 未安装（待真机/引导下载）")
        # stdin 口径：没给密码时必须关成 DEVNULL——加密包会让 7z 等输入，不关就挂死（实测）。
        # 给了密码时也不带 -p 开关（issue #276：密码不进命令行）：7z 只在包真加密时提示，
        # 从 stdin 首行读密码；未加密包根本不提示，stdin 被忽略。裸 -p 是「空密码」不是
        # 「提示」（官方 26.06 实测喂不进），所以开关整个不传。
        if should_cancel is not None:
            return _run_cancellable(
                [self.exe, "-sccUTF-8", *args],
                timeout=timeout,
                stdin_data=stdin_text,
                should_cancel=should_cancel,
                text=True,
                encoding="utf-8",
                errors="replace",
                env={**os.environ, "LC_ALL": "C.UTF-8"},
            )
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

    def _check(self, r, what, fmt="", fed_password=False):
        if r.returncode == 0:
            return
        text = (r.stdout + r.stderr).lower()
        if fed_password:
            # 密码是经 stdin 喂的（issue #276），7z 会把「Enter password:」提示原样打进
            # 输出——那是我们喂入引发的回显不是诊断。留着它，「password」兜底会把与
            # 密码无关的失败误诊成密码错。没喂密码时提示行本身就是「需要密码」的信号
            # （加密包 + stdin EOF），必须保留，所以只在喂过密码时剔除。
            text = "\n".join(ln for ln in text.splitlines() if not ln.startswith("enter password"))
        # 加密文件数据区损坏时 7z 会打「Data Error in encrypted file.
        # Wrong password?」——问号是它在说「不确定是不是密码」。这个
        # 形态能不能当损坏看格式：RAR5 的加密头带密码校验值，7z 先验
        # 密码再解数据（26.07 实测：密码真错是确定版 Wrong password :
        # 文件名，不带问号；问号形态只在密码通过、坏在数据时出现），
        # 所以 rar5 的问号形态归损坏，不把密码正确的坏包送去要密码
        # （#210 真机实测误诊）。7z/zip 没有可靠的头校验，实测错误密码
        # 和正确密码+损坏打的是同一种问号形态，分不出来——维持密码
        # 优先的旧口径。
        uncertain_hint = "wrong password?" in text
        if not (uncertain_hint and fmt in ("rar", "rar5")) and (
            "wrong password" in text or "can not open encrypted" in text or "password" in text
        ):
            raise PasswordRequired(f"7z {what}: 密码错误或缺失")
        raise BackendUnavailable(
            f"7z {what} 失败 rc={r.returncode}: {(r.stderr or r.stdout)[-300:]}"
        )

    def _run_bytes(self, args: list[str], timeout: int = 120) -> subprocess.CompletedProcess:
        if not self.exe:
            raise BackendUnavailable("7-Zip 未安装")
        return subprocess.run(
            [self.exe, *args],
            capture_output=True,
            timeout=timeout,
            check=False,
            stdin=subprocess.DEVNULL,
            env={**os.environ, "LC_ALL": "C.UTF-8"},
        )

    def read_entry(self, archive, name: str, limit: int, det=None) -> bytes | None:
        # -so 写到 stdout，不落盘；-spd 关通配符，免得文件名里的 * 展开
        r = self._run_bytes(["e", "-so", "-spd", "-bso0", "-bse0", str(archive), name])
        return r.stdout[:limit] if r.returncode == 0 and r.stdout else None

    def list(self, archive, password=None, det=None):
        # -mcp=932 只对 zip 合法，对 7z/rar 直接 E_INVALIDARG（实测），所以不传。
        # 密码不进命令行（issue #276）：不带 -p 时 7z 只在包真加密时提示，从 stdin
        # 首行读密码（官方 26.06 实测：AES-256 zip、ZipCrypto zip、-mhe=on 7z 都通）；
        # 未加密包忽略 stdin。旧记录「Windows 提示走 CONIN$ 喂不进」的实测口径是
        # 裸 -p 被当空密码，Windows 真机复核记在 issue #276。
        args = ["l", "-slt", "-y", str(archive)]
        r = self._run(args, stdin_text=f"{password}\n" if password else None)
        self._check(r, "list", fmt=det.format if det else "", fed_password=bool(password))
        return self._parse_list(r.stdout)

    def list_tolerant(self, archive, password=None, det=None):
        """救援用清单：退出码非零也把列出来的条目拿回来，附报错原文。"""
        args = ["l", "-slt", "-y", str(archive)]
        r = self._run(args, stdin_text=f"{password}\n" if password else None)
        return self._parse_list(r.stdout), r.returncode, (r.stdout + r.stderr)[-2000:]

    @staticmethod
    def _parse_list(stdout: str) -> list[Entry]:
        # 条目在 "----------" 之后。前面是包头，分卷时有两段（Split +
        # 内层包），以前按"跳过第一段"解析，分卷清单里会混进两个幽灵
        # 条目——压缩包自己也算进了解压预算（实测 split.7z.001）。
        _, sep, body = stdout.partition("\n----------\n")
        if not sep:
            return []
        entries, cur = [], {}
        for line in body.splitlines():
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
            for e in entries
            if "Path" in e
        ]

    def extract(self, archive, dest, password=None, det=None, names=None, should_cancel=None):
        # names 用不上：7-Zip 没有改名钩子，产物在调度器移动时再映射。
        # 密码经 stdin 喂入不带 -p（issue #276），见 list 的注释。
        args = ["x", "-y", f"-o{dest}", str(archive)]
        self._check(
            self._run(
                args,
                stdin_text=f"{password}\n" if password else None,
                should_cancel=should_cancel,
            ),
            "extract",
            fmt=det.format if det else "",
            fed_password=bool(password),
        )

    def extract_best_effort(self, archive, dest, password=None, should_cancel=None):
        """救援：7z 本来就逐文件报错继续解，退出码 2 时产物已经在盘上。
        回 (点名报错的文件, 原文)。"""
        args = ["x", "-y", f"-o{dest}", str(archive)]
        r = self._run(
            args,
            stdin_text=f"{password}\n" if password else None,
            should_cancel=should_cancel,
        )
        text = r.stdout + r.stderr
        errored = {
            m.group(2).strip(): m.group(1)
            for m in re.finditer(
                r"ERROR:\s*(Data Error|CRC Failed|Unsupported Method|Headers Error)"
                r"[^:\n]*:\s*(.+)",
                text,
            )
        }
        return errored, text[-2000:]

    def test(self, archive, password=None, det=None):
        if not self.exe:
            return False
        args = ["t", str(archive)]
        return self._run(args, stdin_text=f"{password}\n" if password else None).returncode == 0


def _decode_console(data: bytes) -> str:
    """解 UnRAR 的控制台输出：先 UTF-8，中文 Windows 的 GBK 解不动再退。"""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("gbk", errors="replace")


def find_rar_tool() -> str | None:
    """完整版 rar/WinRAR。.rev 缺卷重建是它的 rc 命令，unrar 没有这条。"""
    return discover_exe("rar", _RAR_LOOKUP_NAMES, _RAR_DEFAULT_DIRS)


def probe_rar_version(tool: str) -> ToolVersion | None:
    """banner 自报版本；取不到回 None——未知不许碰 .rev，同 unrar 门。"""
    try:
        r = subprocess.run(
            [tool],
            capture_output=True,
            timeout=10,
            check=False,
            stdin=subprocess.DEVNULL,
        )
        return parse_unrar_banner(_decode_console(r.stdout + r.stderr))
    except Exception:
        return None


def rebuild_missing_from_rev(archive: Path, vol, workdir: Path, should_cancel=None) -> Path | None:
    """#210：缺卷 × 有 .rev × 完整版 rar/WinRAR 且版本门过 → rc 重建。

    现有卷和恢复卷先拷进暂存副本再重建，源目录一个字节不碰——
    并发下载可能正在补同一卷。任何条件不满足都回 None，调用方按
    原样出缺卷诊断，恢复卷一个字节不去碰；成功回副本里的第一卷。
    """
    revs = find_rev_files(archive)
    if not revs or not vol.missing:
        return None
    tool = find_rar_tool()
    if tool is None:
        return None
    j = judge_rev(
        missing=len(vol.missing),
        rev_count=len(revs),
        total_volumes=max([*vol.present, *vol.missing]),
        version=probe_rar_version(tool),
    )
    if not j.may_run_unrar:
        return None
    check_cancel(should_cancel)
    workdir.mkdir(parents=True, exist_ok=True)
    for f in [*vol.paths, *revs]:
        shutil.copy2(f, workdir / f.name)
    first_copy = workdir / vol.paths[0].name
    argv = [tool, "rc", "-y", str(first_copy)]
    if should_cancel is not None:
        r = _run_cancellable(
            argv,
            timeout=600,
            stdin_data=None,
            should_cancel=should_cancel,
            cwd=str(workdir),
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    else:
        r = subprocess.run(
            argv,
            cwd=str(workdir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    if r.returncode != 0:
        return None
    rebuilt = check_volumes(first_copy)
    if rebuilt is None or not rebuilt.complete:
        return None
    return first_copy


def _discard_staging_copy(workdir: Path, dest: Path) -> None:
    """修复副本收尾：空了删空目录，有残留进隔离区，绝不真删（红线1）。"""
    from gg_agent.core.safety import recycle, remove_empty_tree

    if not workdir.exists():
        return
    if not remove_empty_tree(workdir):
        recycle(workdir, dest.parent / ".quarantine")


class UnrarBackend:
    """unrar 外部进程（RAR5 加密/分卷）。Linux 已用官方 UnRAR 7.30 真包验过。"""

    name = "unrar"
    needs_file = True
    formats = {"rar", "rar5"}

    _LOOKUP_NAMES = ("unrar", "UnRAR.exe")
    _DISCOVER_KEY = "unrar"

    def __init__(self, exe: str | None = None):
        self._exe = exe

    @property
    def exe(self) -> str | None:
        """显式传入的路径优先；否则惰性发现（PATH + 默认安装目录）。"""
        return self._exe or discover_exe(
            self._DISCOVER_KEY, self._LOOKUP_NAMES, _UNRAR_DEFAULT_DIRS
        )

    @property
    def available(self):
        return bool(self.exe)

    def version(self):
        """banner 首行自报版本（.rev 硬门/软门判定用，见 disc.py）。
        取不到回 None，按未知处理——未知不许碰 .rev。发现到新的
        exe 时重探一次（以前只在首次调用时探，惰性发现后 exe 可能
        晚一些才出现）。"""
        exe = self.exe
        # 每个 exe 只探一次（跑不动也缓存住，别在 .rev 路径上反复起进程）；
        # 惰性发现晚一点才找到 exe 时，换 exe 会重新探。
        if getattr(self, "_probed_exe", object()) != exe:
            self._probed_exe = exe
            self._version = None
            if exe:
                try:
                    r = subprocess.run(
                        [exe],
                        capture_output=True,
                        timeout=10,
                        check=False,
                        stdin=subprocess.DEVNULL,
                    )
                    self._version = parse_unrar_banner(_decode_console(r.stdout + r.stderr))
                except Exception:
                    self._version = None
        return self._version

    def comment(self, archive) -> str | None:
        """包注释。资源站爱把密码写这儿。

        Windows UnRAR 的输出跟系统区域走：中文系统上是 GBK 编码的
        "压缩文件注释:"，不是英文 "Archive comment:"，所以两种标记都
        要认；编码先按 UTF-8 解，解不动退 GBK。
        """
        if not self.exe:
            return None
        try:
            r = subprocess.run(
                [self.exe, "l", str(archive)],
                capture_output=True,
                timeout=600,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except Exception:
            return None
        for enc in ("utf-8", "gbk"):
            try:
                text = r.stdout.decode(enc)
            except UnicodeDecodeError:
                continue
            for head, tail in (
                ("Archive comment:", "\nArchive:"),
                ("压缩文件注释:", "\n压缩文件:"),
            ):
                _, sep, rest = text.partition(head)
                if sep:
                    return rest.split(tail)[0].strip() or None
        return None

    def read_entry(self, archive, name: str, limit: int, det=None) -> bytes | None:
        if not self.exe:
            return None
        r = subprocess.run(
            [self.exe, "p", "-inul", str(archive), name],
            capture_output=True,
            timeout=120,
            check=False,
            stdin=subprocess.DEVNULL,
        )
        return r.stdout[:limit] if r.returncode == 0 and r.stdout else None

    def _run(self, args, stdin_text: str | None = None, should_cancel=None):
        if not self.exe:
            raise BackendUnavailable("unrar 未安装")
        # 密码不进命令行：不带 -p 时 unrar 遇加密包会在 stdin 等输入，喂入即可
        if should_cancel is not None:
            r = _run_cancellable(
                [self.exe, *args],
                timeout=600,
                stdin_data=stdin_text.encode() if stdin_text is not None else None,
                should_cancel=should_cancel,
            )
        else:
            r = subprocess.run(
                [self.exe, *args],
                capture_output=True,
                timeout=600,
                check=False,
                input=stdin_text.encode() if stdin_text is not None else None,
                stdin=None if stdin_text is not None else subprocess.DEVNULL,
            )
        # Windows UnRAR 的输出跟系统区域走：中文系统是 GBK，Linux 是
        # UTF-8。先按 UTF-8 解，解不动退 GBK——键名、文件名、错误短语
        # 都要能读，否则清单解析和密码检测全瞎（实测 utf-8/replace 全变
        # 乱码，诊断和救援跟着失效）。
        r.stdout = _decode_console(r.stdout)
        r.stderr = _decode_console(r.stderr)
        return r

    def list(self, archive, password=None, det=None):
        r = self._run(["lt", str(archive)], stdin_text=f"{password}\n" if password else None)
        if r.returncode != 0:
            # rc=3 是 CRC 错误，不是密码。旧代码把 3 和 11 一起归成
            # 密码错误，损坏的包于是永远在要密码（UnRAR 7.30 实测：
            # 3=CRC、6=缺卷、11=密码错、12=密码提示读不到中止）。
            # 旧版 unrar 对加密文件 CRC 失败还会打「CRC failed in the
            # encrypted file. Wrong password?」——问号是它自己在说
            # 「不确定是不是密码」，7.30 密码真错时是确定版 Incorrect
            # password（rc=11）。rc=3 和问号形态都走损坏，不进密码桶。
            text = r.stdout + r.stderr
            low = text.lower()
            if (
                r.returncode != 3
                and "wrong password?" not in low
                and ("password" in low or "密码错误" in text or "需要密码" in text)
            ):
                raise PasswordRequired("unrar: 密码错误或缺失")
            raise BackendUnavailable(
                f"unrar list 失败 rc={r.returncode}: {(r.stderr or r.stdout)[-200:]}"
            )
        return self._parse_list(r.stdout)

    def list_tolerant(self, archive, password=None, det=None):
        r = self._run(["lt", str(archive)], stdin_text=f"{password}\n" if password else None)
        return self._parse_list(r.stdout), r.returncode, (r.stdout + r.stderr)[-2000:]

    @staticmethod
    def _parse_list(stdout: str) -> list[Entry]:
        # Windows 中文版的键名是「名称/类型/大小」，Linux/英文版是 Name/Type/Size
        field = {
            "Name": "Name",
            "名称": "Name",
            "Type": "Type",
            "类型": "Type",
            "Size": "Size",
            "大小": "Size",
        }
        out, cur = [], {}
        for line in stdout.splitlines():
            line = line.strip()
            for key in ("Name", "Type", "Size", "名称", "类型", "大小"):
                if line.startswith(key + ":"):
                    if field[key] == "Name" and cur.get("Name"):
                        out.append(cur)
                        cur = {}
                    cur[field[key]] = line[len(key) + 1 :].strip()
        if cur.get("Name"):
            out.append(cur)
        return [
            Entry(
                c["Name"],
                int(c.get("Size") or 0),
                is_link="link" in c.get("Type", "").lower() or "链接" in c.get("Type", ""),
                is_dir=c.get("Type", "") in ("Directory", "目录"),
            )
            for c in out
        ]

    def extract(self, archive, dest, password=None, det=None, names=None, should_cancel=None):
        dest.mkdir(parents=True, exist_ok=True)
        r = self._run(
            ["x", "-y", str(archive), str(dest) + "/"],
            stdin_text=f"{password}\n" if password else None,
            should_cancel=should_cancel,
        )
        if r.returncode != 0:
            # 与 list 同一条退出码口径：3=CRC/损坏、11=密码错、12=无密码中止。
            # 旧版对加密文件 CRC 失败打「CRC failed in the encrypted file.
            # Wrong password?」——问号形态不进密码桶，密码正确的坏包才会
            # 被送去要密码（#210 真机实测误诊）。
            text = r.stdout + r.stderr
            low = text.lower()
            if (
                r.returncode != 3
                and "wrong password?" not in low
                and ("password" in low or "密码错误" in text or "需要密码" in text)
            ):
                raise PasswordRequired("unrar: 密码错误或缺失")
            tail = text.strip().splitlines()
            raise BackendUnavailable(
                f"unrar extract 失败 rc={r.returncode}: {' / '.join(tail[-3:])}"
            )

    def extract_best_effort(self, archive, dest, password=None, should_cancel=None):
        """救援：-kb 让 unrar 把 CRC 对不上和截断的残文件留在盘上，
        不加这个开关它会自己删掉，我们连残文件都拿不到。"""
        dest.mkdir(parents=True, exist_ok=True)
        r = self._run(
            ["x", "-y", "-kb", str(archive), str(dest) + "/"],
            stdin_text=f"{password}\n" if password else None,
            should_cancel=should_cancel,
        )
        text = r.stdout + r.stderr
        # 错误行的措辞跟系统区域走：英文 checksum error，中文 校验和错误/数据错误
        errored = {
            m.group(1).strip(): "checksum error"
            for m in re.finditer(
                r"(?m)^(.+?)\s+- (?:checksum error|校验和错误|数据错误|CRC failed)", text
            )
        }
        return errored, text[-2000:]

    def test(self, archive, password=None, det=None):
        if not self.exe:
            return False
        stdin = f"{password}\n" if password else None
        return self._run(["t", str(archive)], stdin_text=stdin).returncode == 0


class Py7zrBackend:
    """py7zr 进程内解 7z。装了才启用，评估见 docs/archive-formats.md。

    它排在外部 7-Zip 前面：进程内解没有子进程，密码连进程间通道都不过。
    代价是慢约一倍（128MB 加密包实测 4.4s 对 2.1s），而且 BCJ2 滤镜它
    不支持——那种包会抛 UnsupportedCompressionMethodError，调度器接着
    落到 7-Zip（外部进程那边密码同样不上命令行，经 stdin 喂，见
    SevenZipBackend._run），不用在这里预判。

    安全上不信它自己的防护：清单照样过 validate_archive_entries，
    产物照样核对链接和字节预算。它自带的路径清洗只是第二道。
    """

    name = "py7zr"
    formats = {"7z"}

    @property
    def available(self):
        return importlib.util.find_spec("py7zr") is not None

    def _open(self, archive, password, det):
        import lzma

        import py7zr
        from py7zr.exceptions import PasswordRequired as Py7zrPasswordRequired

        stream = open_archive_stream(archive, det.offset if det else 0)
        try:
            return stream, py7zr.SevenZipFile(stream, "r", password=password or None)
        except Py7zrPasswordRequired as e:
            stream.close()
            raise PasswordRequired("7z 文件名加密，需要密码") from e
        except lzma.LZMAError as e:
            stream.close()
            # 文件名加密时密码错，头解出来是垃圾，py7zr 只会说 LZMA 坏了
            if password:
                raise PasswordRequired("7z: 密码错误，或包已损坏") from e
            raise

    def list(self, archive, password=None, det=None):
        stream, z = self._open(archive, password, det)
        with stream, z:
            encrypted = z.needs_password()
            return [
                Entry(
                    f.filename,
                    f.uncompressed or 0,
                    is_link=bool(f.is_symlink),
                    is_dir=bool(f.is_directory),
                    encrypted=encrypted and not f.is_directory,
                )
                for f in z.list()
            ]

    def extract(self, archive, dest, password=None, det=None, names=None, should_cancel=None):
        import lzma

        from py7zr.exceptions import PasswordRequired as Py7zrPasswordRequired
        from py7zr.exceptions import UnsupportedCompressionMethodError

        # extractall 没有逐文件钩子（issue #57 如实标注）：单包内不可
        # 中断，取消在它返回后的调度器检查点生效，暂存照样进隔离区。
        check_cancel(should_cancel)
        stream, z = self._open(archive, password, det)
        with stream, z:
            try:
                z.extractall(dest)
            except UnsupportedCompressionMethodError as e:
                # 原始消息里带着滤镜链和加密盐，又长又没用，换成人话
                raise BackendUnavailable(
                    "py7zr 不支持这个包的压缩滤镜（多半是 BCJ2），交给 7-Zip"
                ) from e
            except Py7zrPasswordRequired as e:
                raise PasswordRequired("7z: 需要密码") from e
            except lzma.LZMAError as e:
                if z.needs_password():
                    raise PasswordRequired("7z: 密码错误，或包已损坏") from e
                raise

    def read_entry(self, archive, name: str, limit: int, det=None) -> bytes | None:
        stream, z = self._open(archive, None, det)
        with stream, z, tempfile.TemporaryDirectory() as tmp:
            if z.needs_password():
                return None
            z.extract(tmp, targets=[name])
            got = Path(tmp) / name
            return got.read_bytes()[:limit] if got.is_file() else None

    def test(self, archive, password=None, det=None):
        try:
            stream, z = self._open(archive, password, det)
            with stream, z:
                return z.testzip() is None
        except Exception:
            return False


_DEGRADED = {
    "xp3": "GARbro 无可调 CLI（spike-1 结论），xp3 待自研薄解析",
    "pe": "这是普通可执行文件，里面没有压缩包。如果它是游戏本体，直接部署它所在的目录",
}


def _degraded_for(det: Detection, archive: Path | None = None) -> str | None:
    if det.format in _DEGRADED:
        return _DEGRADED[det.format]
    if det.format in ("bin", "mds") and archive is not None:
        # 判定层先行（#39/#210）：可剥扇区的走自动转换（剥成 ISO 交给
        # 可用后端），不可剥的说清为什么、给挂载/转 ISO 的下一步。
        j = judge_disc(archive)
        if j.extractable:
            warn = "；".join(j.warnings)
            return (
                f"光盘镜像（{j.kind}）：判定可剥扇区转 ISO"
                f"（扇区 {j.sector_size}，数据轨 {j.sector_count} 扇区）"
                + (f"。注意：{warn}" if warn else "")
                + "。自动转换需要可用的解压后端（7-Zip 或 py7zr），没有就先装一个再来"
            )
        return f"光盘镜像（{j.kind}）判定不可直接提取：{j.summary}。先挂载虚拟光驱或转成 ISO"
    if det.format == "inno":
        return (
            f"Inno Setup 安装包（{det.detail or '版本不明'}）。7-Zip 解不了它，"
            "innoextract 只支持到 6.0.5（2020 年），新包照样解不开，"
            "所以还没接后端。暂时请手动运行安装包，再把装好的目录加进游戏库"
        )
    if det.format == "unknown":
        if det.container:
            noun = {
                "jpeg": "一张图片",
                "png": "一张图片",
                "gif": "一张图片",
                "bmp": "一张图片",
                "webp": "一张图片",
                "mp4": "一个视频",
                "mov": "一个视频",
                "avi": "一个视频",
                "mp3": "一段音频",
                "wav": "一段音频",
                "pdf": "一份 PDF",
            }.get(det.container, det.container)
            return f"看起来就是{noun}（{det.container}），后面没拼压缩包"
        return "认不出这是什么格式，尾巴上也没找到压缩包。确认文件下完整了，或者换个源"
    return None


class _Source:
    """给吃路径的外部后端备文件。小偏移它们自己认（SFX 扫描），
    大偏移认不了：实测 unrar 面对 10MB 前缀直接说 not RAR archive，
    7-Zip 的扫描同样有上限，140MB 的 MP4 拼包两个都打不开。那种
    情况把内嵌段（分卷的话连各卷一起）流式物化成临时文件再喂，
    懒加载——标准库/py7zr 先解开的话，这份拷贝根本不会发生。
    """

    LIMIT = 1 << 20

    def __init__(self, archive: Path, det: Detection):
        self.archive, self.det = archive, det
        self._tmp: tempfile.TemporaryDirectory | None = None
        self._path: Path | None = None

    def path(self, backend) -> Path:
        if not getattr(backend, "needs_file", False) or self.det.offset <= self.LIMIT:
            return self.archive
        if self._path is None:
            self._tmp = tempfile.TemporaryDirectory(prefix="gg-embedded-")
            self._path = Path(self._tmp.name) / f"archive.{self.det.format}"
            with open_archive_stream(self.archive, self.det.offset) as src, \
                    open(self._path, "wb") as out:  # fmt: skip
                shutil.copyfileobj(src, out, 1 << 20)
        return self._path

    def close(self):
        if self._tmp:
            self._tmp.cleanup()
            self._tmp = None


class Scheduler:
    def __init__(self, backends: list | None = None, max_total_bytes: int = 50 << 30):
        self.backends = (
            backends
            if backends is not None
            else [ZipBackend(), TarBackend(), Py7zrBackend(), UnrarBackend(), SevenZipBackend()]
        )
        self.max_total_bytes = max_total_bytes

    def backend_for(self, fmt: str, archive: Path | None = None):
        c = self.candidates(fmt, archive)
        return c[0] if c else None

    def candidates(self, fmt: str, archive: Path | None = None):
        out = [b for b in self.backends if fmt in b.formats and getattr(b, "available", True)]
        if fmt == "zip" and archive is not None and archive.suffix.lower() == ".apk":
            # APK 的 zipalign 填充会让标准库在解到一半时报重叠条目（#27）。
            # 降级链本来也能救，但白解半个包没意义，7-Zip 直接排前面。
            # 后缀在这儿只影响顺序，不影响格式判定，所以不算信任后缀。
            out.sort(key=lambda b: b.name != "7zip")
        return out

    @staticmethod
    def _unrar_soft_warn(backend) -> list[dict]:
        """软门 7.30：低于先 warn 不拒绝（升拒绝等 Sato 拍板）。"""
        if getattr(backend, "name", "") != "unrar" or not hasattr(backend, "version"):
            return []
        j = judge_rev(missing=0, rev_count=0, version=backend.version())
        if not j.soft_warn:
            return []
        return [
            {
                "code": "unrar_below_soft_gate",
                "message": j.soft_warn,
                "suggestion": "从 rarlab 官网升级 UnRAR",
                "detail": "",
                "recoverable": False,
            }
        ]

    def _missing_volume_diagnosis(self, archive: Path, vol):
        """缺卷诊断并入 .rev 判定（#39）：有恢复卷就说清够不够、
        版本门过不过，不再只劝补下。硬门拦下时明说不会让 unrar 碰 .rev。"""
        d = diag.missing_volumes(vol)
        revs = find_rev_files(archive)
        if not revs:
            return d
        backend = next((b for b in self.backends if getattr(b, "name", "") == "unrar"), None)
        version = backend.version() if backend is not None and hasattr(backend, "version") else None
        total = max(vol.present + vol.missing) if vol.present or vol.missing else 0
        j = judge_rev(
            missing=len(vol.missing),
            rev_count=len(revs),
            total_volumes=total,
            version=version,
        )
        d.suggestion = j.message
        if j.may_run_unrar and find_rar_tool() is None:
            d.suggestion += "；这台机器只有 unrar，缺卷重建不了——装完整版 rar/WinRAR，或补下缺的卷"
        d.extra = {**d.extra, "rev": j.as_dict()}
        return d

    def _resolve(self, archive: Path) -> tuple[Path, Detection, object, str | None]:
        """分卷先归一到第一卷再探测。

        用户点 .003 是常事，那一卷的头是数据中间，探测只会说 unknown。
        缺卷直接降级说明缺哪几卷，不拿残包去试后端。
        """
        vol = check_volumes(archive)
        if vol and not vol.complete:
            return (
                archive,
                Detection("unknown"),
                vol,
                (
                    f"分卷不完整：{vol.base} 缺第 {vol.missing} 卷"
                    f"（现有 {vol.present}）。补齐了再解，残包解出来也是坏的"
                ),
            )
        if vol and vol.first is not None:
            archive = vol.first
        return archive, probe(archive), vol, None

    def comment_and_readmes(self, archive, det, wanted, limit, decode) -> list[tuple[str, str]]:
        """给密码抽取用：包注释 + 包里没加密的小说明文件。

        只列一次清单，只读名字像说明的小 txt。任何失败都回已拿到的部分。
        """
        out: list[tuple[str, str]] = []
        source = _Source(Path(archive), det)
        try:
            return self._comment_and_readmes(source, det, wanted, limit, decode, out)
        finally:
            source.close()

    def _comment_and_readmes(self, source, det, wanted, limit, decode, out):
        archive = source.archive
        for backend in self.candidates(det.format, archive):
            archive = source.path(backend)
            comment = getattr(backend, "comment", None)
            if comment:
                try:
                    if text := comment(archive):
                        out.append(("rar-comment", text))
                except Exception:
                    pass
            read = getattr(backend, "read_entry", None)
            if not read:
                continue
            try:
                entries = backend.list(archive, None, det)
            except Exception:
                continue  # 文件名加密之类，清单都读不了就没什么可找的
            for e in entries:
                if len(out) >= 8:
                    break
                if e.is_dir or e.encrypted or e.is_link or not wanted(e.name, e.size):
                    continue
                try:
                    raw = read(archive, e.name, limit, det)
                except Exception:
                    raw = None
                if raw:
                    out.append((f"inner:{e.name}", decode(raw)))
            if out:
                break
        return out

    def test_password(self, archive: str | Path, password: str | None) -> bool:
        """拿一个候选密码试包。图种/分卷的偏移和归一都在这儿处理好，
        调用方不用知道包长什么样。"""
        archive, det, _vol, error = self._resolve(Path(archive))
        if error or _degraded_for(det, archive):
            return False
        source = _Source(archive, det)
        try:
            return any(
                b.test(source.path(b), password, det) for b in self.candidates(det.format, archive)
            )
        finally:
            source.close()

    def inspect(
        self, archive: str | Path, password: str | None = None, dest: str | Path | None = None
    ) -> dict:
        """解压计划用的只读检查：格式/后端/清单/加密/安全拦截/诊断。

        密码缺失或错误不是异常，而是计划里 needs_password=True，GUI
        据此弹密码框；清单校验失败进 safety_error；Windows 名字映射
        和分卷修复建议也在计划里，用户点执行前就看得见会改什么。
        失败一律带 diagnosis（稳定 code + 人话 + 下一步），degraded
        保留整句文本给不认识 diagnosis 的界面。唯一的写盘例外是
        大偏移拼包要物化临时文件才能让外部工具读清单，用完即清。
        """
        original = Path(archive)
        archive, det, vol, volume_error = self._resolve(original)
        fmt = det.format
        repair = plan_volume_repair(original)
        base = {
            "format": fmt,
            "container": det.container,
            "container_end": det.container_end,
            "offset": det.offset,
            "detail": det.detail,
            "resolved_archive": str(archive),
            "suspect_truncated": bool(vol and vol.suspect_truncated),
            "volume_repair": repair.as_dict() if repair else None,
            "backend": None,
            "entries": [],
            "total_bytes": 0,
            "encrypted": False,
            "needs_password": False,
            "password_rejected": False,
            "degraded": None,
            "diagnosis": None,
            "safety_error": None,
            "name_changes": [],
            "disc_set": (ds.as_dict() if (ds := disc_siblings(original)) else None),
        }
        if volume_error:
            d = self._missing_volume_diagnosis(original, vol)
            return {**base, "degraded": d.text, "diagnosis": d.as_dict()}
        if degraded := _degraded_for(det, archive):
            d = diag.unsupported(degraded, fmt)
            return {**base, "degraded": degraded, "diagnosis": d.as_dict()}
        cands = self.candidates(fmt, archive)
        if not cands:
            d = diag.diagnose(f"{fmt} 无可用后端", fmt=fmt)
            return {**base, "degraded": d.text, "diagnosis": d.as_dict()}
        errors = []
        source = _Source(archive, det)
        try:
            for cand in cands:
                try:
                    entries = cand.list(source.path(cand), password, det)
                except PasswordRequired:
                    # 头部加密（-mhe=on）时清单本身就读不了，这不是后端坏了
                    d = diag.diagnose("wrong password", password_supplied=bool(password))
                    return {
                        **base, "backend": cand.name, "encrypted": True,
                        "needs_password": True, "password_rejected": bool(password),
                        "diagnosis": d.as_dict(),
                    }  # fmt: skip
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
                backend = _content_backend(cand, entries, cands)
                names = plan_names([e.name for e in entries], str(dest or ""))
                encrypted = any(e.encrypted for e in entries)
                total = sum(e.size for e in entries if not e.is_dir)
                d = None
                if safety_error:
                    d = diag.Diagnosis(
                        "safety_blocked",
                        safety_error,
                        "这个包我不会解。穿越路径或超预算的条目不是误报能解释的，换个源",
                    )
                elif backend is None:
                    d = diag.aes_without_backend()
                    base["degraded"] = d.text
                elif dest:
                    d = diag.space_check(dest, total)
                return {
                    **base,
                    "backend": backend,
                    "entries": [
                        {"name": e.name, "mapped_name": names.apply(e.name), "size": e.size,
                         "is_dir": e.is_dir, "is_link": e.is_link, "encrypted": e.encrypted}
                        for e in entries
                    ],
                    "total_bytes": total,
                    "encrypted": encrypted,
                    "needs_password": backend is not None and encrypted and not password,
                    "safety_error": safety_error,
                    "name_changes": names.changes,
                    "diagnosis": d.as_dict() if d else None,
                }  # fmt: skip
        finally:
            source.close()
        d = diag.diagnose(errors, fmt=fmt, volume=vol, password_supplied=bool(password))
        return {**base, "degraded": d.text, "diagnosis": d.as_dict()}

    # -- 解压 ---------------------------------------------------------------

    def _move_products(self, attempt: Path, dest: Path, limit: int):
        """核对产物再移入目标：不许有链接、不许超预算，名字过一遍
        Windows 映射。标准库后端写盘时已经映射过，映射幂等所以
        这遍无事发生；外部工具没改名钩子，靠这遍兜底。"""
        total, files = 0, []
        for p in attempt.rglob("*"):
            if p.is_symlink():
                raise SafetyError(f"产物含链接: {p}")
            if p.is_file():
                total += p.stat().st_size
                files.append(p)
        if total > limit:
            raise SafetyError("产物总大小超预算")
        rels = [p.relative_to(attempt).as_posix() for p in files]
        plan = plan_names(rels, str(dest))
        dest.mkdir(parents=True, exist_ok=True)
        moved = []
        for p, rel in zip(files, rels, strict=True):
            target = dest / plan.apply(rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(target))
            moved.append(target)
        return moved, plan

    @staticmethod
    def _vanished(entries, names, dest: Path, moved: list[Path]) -> list[dict]:
        """清单里的 exe/dll 解完不见了，多半是杀毒扣的。只提醒、
        不下结论——汉化补丁被误报常见，真带毒的包也长这样。"""
        have = {p.relative_to(dest).as_posix() for p in moved}
        gone = [
            names.apply(e.name)
            for e in entries
            if not e.is_dir
            and e.name.lower().endswith((".exe", ".dll", ".sys", ".ocx"))
            and names.apply(e.name) not in have
        ]
        return [diag.antivirus(vanished=gone).as_dict()] if gone else []

    @staticmethod
    def _cancel_kw(fn, should_cancel) -> dict:
        """后端支持 should_cancel 才传；旧签名后端（测试替身/外部注入）
        不该因为新参数 TypeError，取消退化为调度器检查点生效。"""
        if should_cancel is None:
            return {}
        params = inspect.signature(fn).parameters
        if "should_cancel" in params or any(
            v.kind is inspect.Parameter.VAR_KEYWORD for v in params.values()
        ):
            return {"should_cancel": should_cancel}
        return {}

    def extract(
        self,
        archive: str | Path,
        dest: str | Path,
        password: str | None = None,
        budget: int | None = None,
        recover: bool = False,
        should_cancel=None,
    ) -> ExtractResult:
        """recover=True 时，全部后端都失败就逐文件救援（见 recover.py）。

        默认关：残缺的游戏不该在用户没点头时落进目标目录。密码错误
        和安全拦截永远不救援——前者救出来是垃圾，后者是门本身。

        should_cancel（issue #57）：检查点在每个后端尝试前、产物移入
        dest 前；后端内部能停的（zip/tar 逐成员、7z/unrar kill 子进程）
        透传进去。命中抛 JobCancelled，finally 照常把暂存残留移入
        隔离区，绝不真删。
        """
        check_cancel(should_cancel)
        archive, dest = Path(archive), Path(dest)
        archive, det, vol, volume_error = self._resolve(archive)
        fmt = det.format
        if volume_error:
            # #210：缺卷但有 .rev 恢复卷、这台机器有完整版 rar 且版本门
            # 过——先在暂存副本里 rc 重建缺的卷，修好了当正常包继续
            # （递归一次；副本卷齐不会再进这条）。修不动按原样报缺哪卷，
            # 恢复卷一个字节不去碰。
            first = None
            workdir = dest.parent / f".staging-{uuid.uuid4().hex[:8]}"
            try:
                first = rebuild_missing_from_rev(archive, vol, workdir, should_cancel)
            finally:
                if first is None:
                    _discard_staging_copy(workdir, dest)
            if first is not None:
                try:
                    result = self.extract(
                        first,
                        dest,
                        password=password,
                        budget=budget,
                        recover=recover,
                        should_cancel=should_cancel,
                    )
                finally:
                    _discard_staging_copy(workdir, dest)
                if result.warnings is None:
                    result.warnings = []
                result.warnings.append(
                    {"code": "rar_repaired", "message": "已用 .rev 恢复卷重建缺失的分卷"}
                )
                return result
            d = self._missing_volume_diagnosis(archive, vol)
            return ExtractResult(archive, fmt, "none", degraded=d.text, diagnosis=d.as_dict())
        # #210：BIN/MDF 判定可剥扇区时走自动转换（剥成 ISO 交给可用后端），
        # 判定不可剥或无可用后端时降级话术照旧（_degraded_for）。
        if fmt in ("bin", "mds") and archive is not None:
            j = judge_disc(archive)
            if j.extractable:
                return self._extract_disc_image(
                    archive, det, dest, budget or self.max_total_bytes, should_cancel
                )
        if degraded := _degraded_for(det, archive):
            return ExtractResult(
                archive,
                fmt,
                "none",
                degraded=degraded,
                container=det.container,
                diagnosis=diag.unsupported(degraded, fmt).as_dict(),
            )
        cands = self.candidates(fmt, archive)
        if not cands and not recover:
            d = diag.diagnose(f"{fmt} 无可用后端", fmt=fmt)
            return ExtractResult(archive, fmt, "none", degraded=d.text, diagnosis=d.as_dict())
        limit = budget or self.max_total_bytes
        staging: Path | None = None

        def staging_dir() -> Path:
            # 清单已能判定缺后端时，不创建目标父目录或暂存目录。
            nonlocal staging
            if staging is None:
                path = dest.parent / f".staging-{uuid.uuid4().hex[:8]}"
                path.mkdir(parents=True)
                staging = path
            return staging

        errors: list[str] = []
        source = _Source(archive, det)
        try:
            for backend in cands:
                check_cancel(should_cancel)
                try:
                    entries = backend.list(source.path(backend), password, det)
                    validate_archive_entries(
                        [(e.name, e.size, e.is_link) for e in entries if not e.is_dir],
                        max_total_bytes=limit,
                    )
                    selected = _content_backend(backend, entries, cands)
                    if selected is None:
                        d = diag.aes_without_backend()
                    elif selected != backend.name:
                        continue  # 标准库只能列清单，交给可用的 7-Zip
                    else:
                        d = diag.space_check(dest, sum(e.size for e in entries if not e.is_dir))
                    if d:
                        return ExtractResult(
                            archive,
                            fmt,
                            "none",
                            degraded=d.text,
                            container=det.container,
                            diagnosis=d.as_dict(),
                        )
                    # 每个后端独立暂存，前一次的残留不能混进下一次产物。
                    attempt = staging_dir() / backend.name
                    attempt.mkdir()
                    # 名字预算按实际写盘的 attempt 算：staging 比 dest
                    # 长一截（.staging-xxxxxxxx/<backend>），只按 dest
                    # 削名会在 Windows 上写进隔离区时超 MAX_PATH（#45
                    # 实测 dest 刚好 259、attempt 280）。取两者较长者，
                    # 搬进 dest 后只会更短。
                    budget_dir = max((dest, attempt), key=lambda p: len(str(p)))
                    names = plan_names([e.name for e in entries], str(budget_dir))
                    backend.extract(
                        source.path(backend),
                        attempt,
                        password,
                        det,
                        names=names,
                        **self._cancel_kw(backend.extract, should_cancel),
                    )
                except (PasswordRequired, SafetyError, JobCancelled):
                    raise  # 换后端解决不了，见模块 docstring
                except OSError as e:
                    d = diag.from_os_error(e)
                    if d.code in (
                        "disk_full",
                        "permission_denied",
                        "antivirus_suspected",
                        "path_too_long",
                    ):
                        return ExtractResult(
                            archive,
                            fmt,
                            "none",
                            degraded=d.text,
                            container=det.container,
                            diagnosis=d.as_dict(),
                        )
                    errors.append(f"{backend.name}: {type(e).__name__} {e}")
                    continue
                except Exception as e:
                    errors.append(f"{backend.name}: {type(e).__name__} {e}")
                    continue
                check_cancel(should_cancel)  # 产物还没进 dest：取消就整块进隔离区
                moved, product_plan = self._move_products(attempt, dest, limit)
                return ExtractResult(
                    archive,
                    fmt,
                    backend.name,
                    moved,
                    container=det.container,
                    name_changes=names.changes or product_plan.changes,
                    warnings=self._vanished(entries, names, dest, moved)
                    + self._unrar_soft_warn(backend),
                )
            d = diag.diagnose(errors, fmt=fmt, volume=vol, password_supplied=bool(password))
            if recover and d.recoverable:
                got = self._recover(
                    archive, det, source, staging_dir(), dest, password, limit, d, should_cancel
                )
                if got is not None:
                    return got
            return ExtractResult(
                archive,
                fmt,
                "none",
                degraded=d.text,
                container=det.container,
                diagnosis=d.as_dict(),
            )
        finally:
            source.close()
            if staging is not None and staging.exists():
                # 产物已全部移走只剩空壳时清掉空目录（无数据，issue #53）；
                # 有残留文件仍移入隔离区而非真删（红线1）
                from gg_agent.core.safety import recycle, remove_empty_tree

                if not remove_empty_tree(staging):
                    recycle(staging, dest.parent / ".quarantine")

    def _recover(self, archive, det, source, staging, dest, password, limit, d, should_cancel=None):
        check_cancel(should_cancel)
        attempt = staging / "recovery"
        attempt.mkdir()
        if det.format == "zip":
            budget_dir = max((dest, attempt), key=lambda p: len(str(p)))
            report = recover_zip(archive, det, attempt, password, limit, str(budget_dir))
            backend = "zip-recovery"
        else:
            want = "unrar" if det.format in ("rar", "rar5") else "7zip"
            backend_obj = next(
                (b for b in self.candidates(det.format, archive) if b.name == want), None
            )
            if backend_obj is None:
                return None
            # #210：缺卷重建走 extract 入口的 rc 路径（完整版 rar +
            # 版本门）；坏卷（卷在但数据坏）的恢复记录修复需要完整
            # rar 的 r 命令，未接——这里只做如实救援。
            path = source.path(backend_obj)
            entries, rc, text = backend_obj.list_tolerant(path, password, det)
            if not entries:
                # 7z 的头在文件尾，截断了工具连清单都列不出来；
                # 没清单就没法先过安全门，这条路到此为止
                d2 = diag.Diagnosis(
                    "archive_corrupt",
                    "包的头读不了，清单都列不出来，没法安全地救援"
                    + ("（7z 的头在文件尾，尾部截断基本救不回）" if det.format == "7z" else ""),
                    "只能重新下载这一份",
                    text[-400:],
                )
                return ExtractResult(
                    archive,
                    det.format,
                    "none",
                    degraded=d2.text,
                    container=det.container,
                    diagnosis=d2.as_dict(),
                )
            try:
                validate_archive_entries(
                    [(e.name, e.size, e.is_link) for e in entries if not e.is_dir],
                    max_total_bytes=limit,
                )
            except SafetyError as e:
                d2 = diag.Diagnosis("safety_blocked", str(e), "救援也不绕安全门，这个包我不会碰")
                return ExtractResult(
                    archive,
                    det.format,
                    "none",
                    degraded=d2.text,
                    container=det.container,
                    diagnosis=d2.as_dict(),
                )
            errored, text2 = backend_obj.extract_best_effort(
                path,
                attempt,
                password,
                **self._cancel_kw(backend_obj.extract_best_effort, should_cancel),
            )
            tail = rc != 0 or "unexpected end" in (text + text2).lower()
            report = reconcile(
                entries,
                attempt,
                errored,
                tail_unknown=tail,
                note=f"{want} 尽力解压后拿清单对产物；清单本身可能不全",
            )
            backend = f"{want}-recovery"
        check_cancel(should_cancel)
        moved, plan = self._move_products(attempt, dest, limit)
        if not moved:
            return ExtractResult(
                archive,
                det.format,
                "none",
                degraded=d.text,
                container=det.container,
                diagnosis=d.as_dict(),
                recovery=report,
            )
        return ExtractResult(
            archive,
            det.format,
            backend,
            moved,
            container=det.container,
            diagnosis=d.as_dict(),
            recovery=report,
            name_changes=plan.changes,
        )

    def _extract_disc_image(
        self,
        archive: Path,
        det: Detection,
        dest: Path,
        limit: int,
        should_cancel=None,
    ) -> ExtractResult:
        """#210：BIN/MDF 判定可剥时自动转换——剥扇区成 ISO，交给可用后端提取。

        判定不可剥或没有可用后端时降级话术（_degraded_for 已给），这里只管
        能转的路径：暂存剥 ISO → 候选后端 list/校验/extract → 产物移入 dest。
        """
        j = judge_disc(archive)
        if not j.extractable:
            msg = _degraded_for(det, archive) or j.summary
            return ExtractResult(
                archive,
                det.format,
                "none",
                degraded=msg,
                diagnosis=diag.unsupported(msg, det.format).as_dict(),
            )
        cands = [b for b in self.backends if "iso" in b.formats and getattr(b, "available", True)]
        if not cands:
            msg = _degraded_for(det, archive) or "光盘镜像判定可剥，但没有可用的 ISO 后端"
            return ExtractResult(
                archive,
                det.format,
                "none",
                degraded=msg,
                diagnosis=diag.unsupported(msg, det.format).as_dict(),
            )
        staging: Path | None = None

        def staging_dir() -> Path:
            nonlocal staging
            if staging is None:
                path = dest.parent / f".staging-{uuid.uuid4().hex[:8]}"
                path.mkdir(parents=True)
                staging = path
            return staging

        errors: list[str] = []
        try:
            check_cancel(should_cancel)
            # 产物要移入 dest：父目录先存在，隔离区（dest.parent/.quarantine）
            # 才落得下去，否则 finally 的 recycle 连 ISO 一起吞掉。
            dest.parent.mkdir(parents=True, exist_ok=True)
            iso = to_iso(j, staging_dir())
            for backend in cands:
                check_cancel(should_cancel)
                try:
                    entries = backend.list(iso, None, None)
                    validate_archive_entries(
                        [(e.name, e.size, e.is_link) for e in entries if not e.is_dir],
                        max_total_bytes=limit,
                    )
                    attempt = staging_dir() / backend.name
                    attempt.mkdir()
                    budget_dir = max((dest, attempt), key=lambda p: len(str(p)))
                    names = plan_names([e.name for e in entries], str(budget_dir))
                    backend.extract(iso, attempt, None, None, names=names)
                except (PasswordRequired, SafetyError, JobCancelled):
                    raise
                except OSError as e:
                    d = diag.from_os_error(e)
                    if d.code in (
                        "disk_full",
                        "permission_denied",
                        "antivirus_suspected",
                        "path_too_long",
                    ):
                        return ExtractResult(
                            archive,
                            det.format,
                            "none",
                            degraded=d.text,
                            diagnosis=d.as_dict(),
                        )
                    errors.append(f"{backend.name}: {type(e).__name__} {e}")
                    continue
                except Exception as e:
                    errors.append(f"{backend.name}: {type(e).__name__} {e}")
                    continue
                check_cancel(should_cancel)
                moved, product_plan = self._move_products(attempt, dest, limit)
                warn_list = [{"code": "disc_converted", "message": "光盘镜像已剥扇区转 ISO 提取"}]
                warn_list += [{"code": "disc_judge_warning", "message": w} for w in j.warnings]
                return ExtractResult(
                    archive,
                    det.format,
                    backend.name,
                    moved,
                    name_changes=names.changes or product_plan.changes,
                    warnings=warn_list,
                )
            d = diag.diagnose(errors, fmt=det.format, volume=None, password_supplied=False)
            return ExtractResult(
                archive,
                det.format,
                "none",
                degraded=d.text,
                diagnosis=d.as_dict(),
            )
        finally:
            if staging is not None and staging.exists():
                from gg_agent.core.safety import recycle, remove_empty_tree

                if not remove_empty_tree(staging):
                    recycle(staging, dest.parent / ".quarantine")
