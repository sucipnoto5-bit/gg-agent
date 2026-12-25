"""安全护栏内核：备份/校验/回滚/隔离区（红线 1、2、6、7）。"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import stat
import sys
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path


def sha256_file(path: str | Path) -> str:
    """流式计算文件 SHA256。"""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class Backup:
    original: Path
    backup_path: Path
    sha256: str


class SafetyError(RuntimeError):
    pass


def backup_file(path: str | Path, backup_dir: str | Path) -> Backup:
    """写前备份：copy2 到备份区并记录 SHA256。"""
    src = Path(path)
    if not src.is_file():
        raise SafetyError(f"备份对象不存在: {src}")
    dest_dir = Path(backup_dir) / time.strftime("%Y-%m-%d")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{src.name}.{uuid.uuid4().hex[:8]}.bak"
    shutil.copy2(src, dest)
    digest = sha256_file(src)
    if sha256_file(dest) != digest:
        raise SafetyError("备份校验失败")
    return Backup(src, dest, digest)


def guarded_write(
    path: str | Path, data: bytes, backup_dir: str | Path, expected_sha256: str | None = None
) -> Backup | None:
    """四步写入：备份（已存在时）→ 原子写入 → SHA256 校验 → 失败回滚。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    bak = backup_file(target, backup_dir) if target.is_file() else None
    tmp = target.with_name(target.name + f".tmp-{uuid.uuid4().hex[:8]}")
    tmp.write_bytes(data)
    want = expected_sha256 or hashlib.sha256(data).hexdigest()
    if sha256_file(tmp) != want:
        _quarantine_raw(tmp, Path(backup_dir))
        raise SafetyError("写后校验失败，已保留原文件")
    os.replace(tmp, target)
    if sha256_file(target) != want:  # 极端情况：落盘后损坏
        if bak:
            shutil.copy2(bak.backup_path, target)
        raise SafetyError("落盘校验失败，已回滚")
    return bak


def rollback(bak: Backup) -> None:
    """从备份恢复原文件并校验。"""
    shutil.copy2(bak.backup_path, bak.original)
    if sha256_file(bak.original) != bak.sha256:
        raise SafetyError("回滚校验失败")


def drive_kind(path: str | Path) -> str:
    """盘类型：fixed/network/removable/unknown。Windows 用 GetDriveTypeW，待真机验。"""
    p = str(path)
    if p.startswith("\\\\"):
        return "network"
    if sys.platform == "win32":  # 待真机：ctypes 调 kernel32
        import ctypes

        root = Path(p).anchor or p[:3]
        code = ctypes.windll.kernel32.GetDriveTypeW(root)
        return {2: "removable", 3: "fixed", 4: "network"}.get(code, "unknown")
    return "fixed"


def _quarantine_raw(src: Path, quarantine_dir: Path) -> Path:
    dest_dir = quarantine_dir / time.strftime("%Y-%m-%d")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{src.name}.{uuid.uuid4().hex[:8]}"
    shutil.move(str(src), str(dest))
    return dest


@dataclass
class RecycleResult:
    original: Path
    location: Path
    method: str  # quarantine（回收站真路径待 Windows 真机，默认不用）


def recycle(
    path: str | Path,
    quarantine_dir: str | Path,
    *,
    kind: str | None = None,
    max_recycle_bytes: int = 2 << 30,
    scope: str | None = None,
) -> RecycleResult:
    """软删除唯一入口。红线：绝不真删。

    网络盘/USB/超配额在 Windows 回收站可能被系统直接永久删除，所以默认
    一律走自建隔离区（移动+保留期），行为可控且可撤销。kind 可注入便于测试。
    scope="external" 标出卸载时一并移入的工作区外关联目录，恢复校验据此
    放行受控的外部原路径；普通清理/存档恢复仍限工作区四区。
    """
    src = Path(path)
    if not src.exists():
        raise SafetyError(f"删除对象不存在: {src}")
    kind = kind or drive_kind(src)
    size = (
        src.stat().st_size
        if src.is_file()
        else sum(f.stat().st_size for f in src.rglob("*") if f.is_file())
    )
    reason = (
        kind
        if kind in ("network", "removable", "unknown")
        else ("oversize" if size > max_recycle_bytes else "quarantine-default")
    )
    dest = _quarantine_raw(src, Path(quarantine_dir))
    meta = f"original={src}\nreason={reason}\nts={time.time()}\n"
    if scope:
        meta += f"scope={scope}\n"
    (dest.parent / (dest.name + ".meta")).write_text(meta, encoding="utf-8")
    return RecycleResult(src, dest, "quarantine")


def remove_empty_tree(path: str | Path) -> bool:
    """清掉只剩空目录的树（无任何文件/链接时才动手），返回是否已清。

    这是 recycle 的例外口：没有数据可保留，进隔离区只会堆无意义条目
    （issue #53 的解压暂存空壳）。只要树里还有文件或链接就拒绝，
    调用方应改走 recycle。删除函数仍只集中在本模块。
    """
    root = Path(path)
    if not root.is_dir() or root.is_symlink():
        return False
    entries = list(root.rglob("*"))
    if any(p.is_file() or p.is_symlink() for p in entries):
        return False
    for d in sorted(entries, key=lambda p: len(p.parts), reverse=True):
        d.rmdir()
    root.rmdir()
    return True


class RestoreConflict(SafetyError):
    """原处已有文件（包括断链符号链接），恢复拒绝覆盖。"""


def restore(result: RecycleResult) -> Path:
    """把隔离区文件移回原处；原处已有文件则拒绝，不覆盖。

    原处判断用 lexists：断链符号链接 exists() 是 False，但它实实在在
    占着那个名字，move 过去等于把用户的链接顶掉，一样算覆盖。
    .meta 不在这里删——文件真删的唯一入口是 purge（见下），恢复后
    留下的孤儿 .meta 过保留期由 purge 一并清。
    """
    if not os.path.lexists(result.location):
        raise SafetyError(f"隔离区条目不存在: {result.location}")
    if os.path.lexists(result.original):
        raise RestoreConflict("原处已有文件，拒绝覆盖")
    result.original.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(result.location), str(result.original))
    return result.original


# ---------------------------------------------------------------------------
# 隔离区浏览 / 恢复校验 / 过期真删（issue #59）
#
# 真删是全应用唯一入口，就在本模块的 purge_quarantine_entries：
# - 只删调用方给的快照里、执行时复核仍过期且身份未变的条目；
# - 路径必须严格落在已知隔离区根内（根目录 .quarantine 与各区
#   <zone>/.quarantine，口径同 m5_library.storage_report），中间层
#   是符号链接/junction、解析后逃出隔离区，一律拒绝；
# - 递归删除不跟随链接：链接只删链接本身，绝不碰目标。
# safety_scan 对本文件放行删除调用、对其余文件继续全拦，就是为了
# 让「真删只此一处」是 CI 强制而不是文档承诺。
# ---------------------------------------------------------------------------

QUARANTINE_RETAIN_DAYS = 30
_DATE_DIR = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _is_link(path: Path) -> bool:
    """符号链接或 Windows junction。junction is_symlink() 为 False，
    不单独认就会被当普通目录递归进去，删到区外。"""
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    return bool(is_junction and is_junction())


@dataclass
class QuarantineEntry:
    """隔离区一条：<隔离区>/<日期>/<名字>.<hash>（或直接挂在隔离区根下）。

    ts 优先取 .meta 里的隔离时间，缺 meta/坏 meta 时退回条目 mtime；
    expired 按 ts 与保留期算。identity 是执行前复核用的身份快照
    （设备/inode/mtime/大小/文件数/meta 身份），计划后条目被换过
    就对不上，purge/restore 都会拒绝拿旧计划动新文件。
    """

    location: Path
    quarantine_dir: Path
    zone: str
    original: Path | None
    reason: str | None
    ts: float
    size: int
    is_dir: bool
    expired: bool
    meta_path: Path | None = None
    meta_size: int = 0
    orphan_meta: bool = False
    is_link: bool = False
    file_count: int = 0
    scope: str | None = None
    _dev: int = 0
    _ino: int = 0
    _mtime_ns: int = 0
    _meta_mtime_ns: int = 0
    _content_mtime_ns: int = 0

    @property
    def identity(self) -> tuple:
        return (
            self._dev,
            self._ino,
            self._mtime_ns,
            self.size,
            self.file_count,
            self.is_dir,
            self.is_link,
            self.orphan_meta,
            self.meta_size,
            self._meta_mtime_ns,
            self._content_mtime_ns,
        )


@dataclass
class QuarantineScan:
    entries: list[QuarantineEntry] = field(default_factory=list)
    orphan_metas: list[QuarantineEntry] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _parse_meta(meta_path: Path) -> dict[str, str]:
    """读 .meta（original=/reason=/ts=）。链接 meta 不读目标：目标可能
    在区外，读它等于让区外文件决定恢复目的地。坏文件返回空 dict。"""
    if _is_link(meta_path) or not meta_path.is_file():
        return {}
    try:
        text = meta_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    out: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() in ("original", "reason", "ts", "scope"):
            out[key.strip()] = value.strip()
    return out


def _entry_size(path: Path) -> tuple[int, int, int]:
    """条目大小、文件数、内容最新 mtime_ns。目录递归但不跟随链接
    （链接不计大小，口径同 storage_report 的 _dir_size）；读不了的
    子项跳过不拖死列表。内容 mtime 进身份快照：目录条目内部文件
    同大小被改过，顶层 mtime 不变也能在执行前复核时发现。"""
    if _is_link(path) or not path.is_dir():
        try:
            st = path.lstat()
        except OSError:
            return 0, 0, 0
        return (0 if _is_link(path) else st.st_size), 1, st.st_mtime_ns
    total = 0
    count = 0
    latest = 0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            children = list(current.iterdir())
        except OSError:
            continue
        for child in children:
            if _is_link(child):
                continue
            if child.is_dir():
                stack.append(child)
            elif child.is_file():
                try:
                    child_st = child.stat()
                    total += child_st.st_size
                    count += 1
                    latest = max(latest, child_st.st_mtime_ns)
                except OSError:
                    continue
    return total, count, latest


def _make_entry(
    location: Path, quarantine_dir: Path, zone: str, cutoff: float, *, orphan_meta: bool = False
) -> QuarantineEntry:
    st = location.lstat()
    is_link = _is_link(location)
    is_dir = stat.S_ISDIR(st.st_mode) and not is_link
    if orphan_meta:
        meta_path: Path | None = location
    else:
        sibling = location.parent / (location.name + ".meta")
        meta_path = sibling if os.path.lexists(sibling) else None
    meta = _parse_meta(meta_path) if meta_path is not None else {}
    meta_size = 0
    meta_mtime_ns = 0
    if meta_path is not None:
        try:
            meta_st = meta_path.lstat()
            meta_size = 0 if _is_link(meta_path) else meta_st.st_size
            meta_mtime_ns = meta_st.st_mtime_ns
        except OSError:
            pass
    if orphan_meta:
        # 孤儿 .meta 按自身 mtime 算年龄，不看内容里的 ts：内容 ts 是
        # 本体进隔离区的时间，本体刚被恢复走时 meta 不该立刻可清。
        ts = st.st_mtime
    else:
        try:
            ts = float(meta["ts"])
        except (KeyError, ValueError):
            ts = st.st_mtime
    original = Path(meta["original"]) if meta.get("original") else None
    size, file_count, content_mtime_ns = _entry_size(location)
    if orphan_meta:
        size, file_count = meta_size, 1
    return QuarantineEntry(
        location=location,
        quarantine_dir=quarantine_dir,
        zone=zone,
        original=original,
        reason=meta.get("reason") or None,
        ts=ts,
        size=size,
        is_dir=is_dir,
        expired=ts < cutoff,
        meta_path=meta_path,
        meta_size=meta_size,
        orphan_meta=orphan_meta,
        is_link=is_link,
        file_count=file_count,
        scope=meta.get("scope") or None,
        _dev=st.st_dev,
        _ino=st.st_ino,
        _mtime_ns=st.st_mtime_ns,
        _meta_mtime_ns=meta_mtime_ns,
        _content_mtime_ns=content_mtime_ns,
    )


def scan_quarantine(
    roots: Iterable[tuple[str | Path, str]],
    *,
    retain_days: int = QUARANTINE_RETAIN_DAYS,
    now: float | None = None,
) -> QuarantineScan:
    """枚举已知隔离区根下的条目。roots 是 (隔离区目录, 所在区名)。

    只认两层形状：<根>/<条目> 与 <根>/<YYYY-MM-DD>/<条目>，条目目录
    内部不再拆条目。隔离区根是链接/不是目录时整根跳过并进 warnings，
    绝不顺着链接去列（更不去删）区外文件。.meta 不单独成条目；
    本体已不在的孤儿 .meta 单独列在 orphan_metas，过保留期可清。
    """
    cutoff = (now if now is not None else time.time()) - retain_days * 86400
    scan = QuarantineScan()
    for raw_root, zone in roots:
        root = Path(raw_root)
        if not os.path.lexists(root):
            continue
        if _is_link(root) or not root.is_dir():
            scan.warnings.append(f"隔离区不是普通目录，已跳过: {root}")
            continue
        candidates: list[Path] = []
        metas: list[Path] = []
        try:
            children = sorted(root.iterdir(), key=lambda p: p.name)
        except OSError as e:
            scan.warnings.append(f"隔离区读不了，已跳过: {root}（{e}）")
            continue
        for child in children:
            if child.name.endswith(".meta"):
                metas.append(child)
            elif _DATE_DIR.match(child.name) and _is_link(child):
                # 日期层是链接是结构异常（正常 recycle 只建普通目录），
                # 整层跳过并警告，绝不顺着它列/删区外文件。
                scan.warnings.append(f"隔离区日期层是符号链接，已跳过: {child}")
            elif _DATE_DIR.match(child.name) and child.is_dir():
                try:
                    dated = sorted(child.iterdir(), key=lambda p: p.name)
                except OSError as e:
                    scan.warnings.append(f"隔离区日期目录读不了，已跳过: {child}（{e}）")
                    continue
                for item in dated:
                    (metas if item.name.endswith(".meta") else candidates).append(item)
            else:
                candidates.append(child)
        candidate_set = set(candidates)
        for location in candidates:
            try:
                scan.entries.append(_make_entry(location, root, zone, cutoff))
            except OSError as e:
                scan.warnings.append(f"隔离区条目读不了，已跳过: {location}（{e}）")
        for meta in metas:
            base = meta.parent / meta.name[: -len(".meta")]
            if base in candidate_set:
                continue
            try:
                scan.orphan_metas.append(_make_entry(meta, root, zone, cutoff, orphan_meta=True))
            except OSError as e:
                scan.warnings.append(f"隔离区 .meta 读不了，已跳过: {meta}（{e}）")
    scan.entries.sort(key=lambda e: (-e.ts, str(e.location)))
    scan.orphan_metas.sort(key=lambda e: str(e.location))
    return scan


def validate_quarantine_location(
    location: str | Path, roots: Iterable[tuple[str | Path, str]]
) -> tuple[Path, Path, str]:
    """把条目路径钉死在已知隔离区内，返回 (条目, 隔离区根, 所在区)。

    拒：相对路径、不在任何隔离区根内、层级不是 <根>/<条目> 或
    <根>/<日期>/<条目>、隔离区根或日期层是链接、条目不存在、非链接
    条目解析后逃出隔离区根。条目本身是链接时只认字面位置（删/移的
    都是链接本身，不碰目标），所以不拿解析后的目标判逃逸。
    """
    loc = Path(os.path.normpath(str(location)))
    if not loc.is_absolute():
        raise SafetyError(f"隔离区条目路径必须是绝对路径: {location}")
    for raw_root, zone in roots:
        root = Path(os.path.normpath(str(raw_root)))
        try:
            rel = loc.relative_to(root)
        except ValueError:
            continue
        if len(rel.parts) not in (1, 2) or (
            len(rel.parts) == 2 and not _DATE_DIR.match(rel.parts[0])
        ):
            raise SafetyError(f"隔离区条目路径层级不对，拒绝: {loc}")
        if _is_link(root) or not root.is_dir():
            raise SafetyError(f"隔离区不是普通目录，拒绝: {root}")
        if len(rel.parts) == 2 and _is_link(root / rel.parts[0]):
            raise SafetyError(f"隔离区日期层是符号链接，拒绝: {root / rel.parts[0]}")
        if not os.path.lexists(loc):
            raise SafetyError(f"隔离区条目不存在: {loc}")
        if not _is_link(loc):
            resolved_root = root.resolve()
            resolved = loc.resolve()
            if resolved == resolved_root or not resolved.is_relative_to(resolved_root):
                raise SafetyError(f"隔离区条目解析后逃出隔离区，拒绝: {loc}")
        return loc, root, zone
    raise SafetyError(f"路径不在隔离区内，拒绝: {loc}")


def quarantine_entry_at(
    location: str | Path,
    roots: Iterable[tuple[str | Path, str]],
    *,
    retain_days: int = QUARANTINE_RETAIN_DAYS,
    now: float | None = None,
) -> QuarantineEntry:
    """按路径重读一条（执行前复核用）：先过位置校验，再读当前状态。"""
    loc, root, zone = validate_quarantine_location(location, roots)
    cutoff = (now if now is not None else time.time()) - retain_days * 86400
    return _make_entry(loc, root, zone, cutoff, orphan_meta=loc.name.endswith(".meta"))


def protected_system_roots(environ: dict | None = None) -> list[Path]:
    """系统保护目录：外部关联目录校验与外部恢复都排除这些路径及其子目录。"""
    env = os.environ if environ is None else environ
    candidates: list[str | None] = [
        env.get("WINDIR"),
        env.get("PROGRAMFILES"),
        env.get("PROGRAMFILES(X86)"),
    ]
    if sys.platform == "win32":
        candidates = [
            candidates[0] or "C:/Windows",
            candidates[1] or "C:/Program Files",
            candidates[2] or "C:/Program Files (x86)",
        ]
    elif sys.platform != "win32":
        candidates += ["/etc", "/usr", "/bin", "/sbin", "/System", "/Library", "/Applications"]
    out: list[Path] = []
    for raw in candidates:
        if not raw:
            continue
        p = Path(raw)
        if not p.exists():
            continue
        with contextlib.suppress(OSError):
            out.append(p.resolve())
    return out


def public_user_roots(environ: dict | None = None) -> set[Path]:
    """用户主目录及公共数据根（只拒绝根本身；子目录里的游戏数据仍可处理）。"""
    env = os.environ if environ is None else environ
    profile = env.get("USERPROFILE") or env.get("HOME")
    out: set[Path] = {Path.home().resolve()}
    if profile:
        p = Path(profile)
        out.add(p)
        for rel in (
            ("Documents",),
            ("Documents", "My Games"),
            ("AppData",),
            ("AppData", "Roaming"),
            ("AppData", "Local"),
            ("AppData", "Local", "LocalLow"),
            ("AppData", "Local", "Temp"),
            ("AppData", "Local", "VirtualStore"),
            ("Saved Games",),
            ("Desktop",),
            ("Downloads",),
        ):
            out.add(p.joinpath(*rel))
    for key in ("APPDATA", "LOCALAPPDATA", "PROGRAMDATA"):
        if env.get(key):
            out.add(Path(env[key]))
    return out


def external_path_depth_ok(path: Path) -> bool:
    """外部目录层级：拒盘根/根下顶层目录；Windows 允许盘符下具体目录（D:\\游戏数据）。"""
    if path.parent == path:
        return False
    if os.name == "nt":
        return len(path.parts) >= 2
    return len(path.parts) >= 3


def validate_external_restore_target(original: str | Path, workspace_root: str | Path) -> Path:
    """外部关联目录的恢复校验（仅限卸载时标了 scope=external 的条目）。

    不把恢复面扩大到任意路径：拒绝盘符/根目录、用户目录/文档/AppData 等
    公共根、系统目录、工作区及祖先、隔离/备份目录，且任一已存在祖先层
    是链接/junction 或文件就拒。规则与唯一入口 validate_manual_external_dir 对齐。
    """
    root = Path(workspace_root).resolve()
    raw = Path(original)
    if not raw.is_absolute():
        raise SafetyError(f"原路径不是绝对路径，拒绝恢复: {original}")
    lexical = Path(os.path.normpath(str(raw)))
    if lexical == Path(lexical.anchor) or raw == Path(raw.anchor):
        raise SafetyError(f"原路径是磁盘根目录，拒绝恢复: {original}")
    if lexical == root or lexical.is_relative_to(root) or root.is_relative_to(lexical):
        raise SafetyError(f"外部路径在工作区内或包含工作区，拒绝恢复: {original}")
    if not external_path_depth_ok(lexical):
        raise SafetyError(f"原路径层级过浅，拒绝恢复: {original}")
    try:
        resolved = lexical.resolve()
    except OSError as e:
        raise SafetyError(f"原路径无法解析，拒绝恢复: {original}（{e}）") from e
    public = {p.resolve() for p in public_user_roots()}
    public.add(root)
    if lexical in public or resolved in public:
        raise SafetyError(f"原路径是公共目录，拒绝恢复: {original}")
    env = os.environ
    profile = env.get("USERPROFILE") or env.get("HOME")
    profile_path = Path(profile).resolve() if profile else Path.home().resolve()
    if lexical == profile_path or resolved == profile_path or profile_path.is_relative_to(lexical):
        raise SafetyError(f"原路径是用户主目录或其父目录，拒绝恢复: {original}")
    for sys_root in protected_system_roots():
        if (
            lexical == sys_root
            or lexical.is_relative_to(sys_root)
            or resolved.is_relative_to(sys_root)
        ):
            raise SafetyError(f"原路径在系统目录内，拒绝恢复: {original}")
    if any(part.lower() in (".quarantine", "backups") for part in lexical.parts):
        raise SafetyError(f"原路径在隔离/备份目录内，拒绝恢复: {original}")
    probe = Path(lexical.anchor)
    for part in lexical.parts[1:-1]:
        probe = probe / part
        if os.path.lexists(probe):
            if _is_link(probe):
                raise SafetyError(f"原路径经过符号链接，拒绝恢复: {original}")
            if not probe.is_dir():
                raise SafetyError(f"原路径的父层被文件占着，拒绝恢复: {original}")
    return lexical


def validate_restore_target(
    original: str | Path,
    workspace_root: str | Path,
    zones: Iterable[str],
    *,
    scope: str | None = None,
) -> Path:
    """恢复目的地校验：.meta 里的原路径不能把文件写到工作区外。

    原路径必须是工作区四区之内的绝对路径、不能指回隔离区、已存在的
    祖先层不能是链接（否则 mkdir/move 会顺着链接落到区外）、中间层
    不能被普通文件占着。工作区搬过家导致原路径不在当前工作区时
    直接拒绝，不按后缀猜新位置。
    scope=external 仅用于卸载时明确移入的关联目录（恢复校验走
    validate_external_restore_target），普通隔离条目仍只能恢复四区内。
    """
    root = Path(workspace_root).resolve()
    raw = Path(original)
    if not raw.is_absolute():
        raise SafetyError(f"原路径不是绝对路径，拒绝恢复: {original}")
    # 先按字面路径判（.meta 里记的就是隔离时的字面原路径，服务端工作区
    # 根已 resolve，正常条目都走这条）：逐层查链接才查得到后来被换成
    # 链接的祖先层，先 resolve 会把链接悄悄展开、检查落空。
    lexical = Path(os.path.normpath(str(raw)))
    try:
        rel = lexical.relative_to(root)
    except ValueError:
        if scope == "external":
            return validate_external_restore_target(lexical, root)
        # 字面不在工作区下：可能是工作区路径本身经链接别名记录的，
        # 解析后在区内才放行，但祖先层有链接一律拒绝（保守）。
        resolved = raw.resolve()
        try:
            rel = resolved.relative_to(root)
        except ValueError:
            raise SafetyError(f"原路径不在工作区内，拒绝恢复: {original}") from None
        probe = Path(lexical.anchor)
        for part in lexical.parts[1:-1]:
            probe = probe / part
            if os.path.lexists(probe) and _is_link(probe):
                raise SafetyError(f"原路径经过符号链接，拒绝恢复: {original}") from None
    if len(rel.parts) < 2 or rel.parts[0] not in set(zones):
        raise SafetyError(f"原路径不在四区内，拒绝恢复: {original}")
    if ".quarantine" in rel.parts:
        raise SafetyError(f"原路径指回隔离区，拒绝恢复: {original}")
    probe = root
    for part in rel.parts[:-1]:
        probe = probe / part
        if os.path.lexists(probe):
            if _is_link(probe):
                raise SafetyError(f"原路径经过符号链接，拒绝恢复: {original}")
            if not probe.is_dir():
                raise SafetyError(f"原路径的父层被文件占着，拒绝恢复: {original}")
    return root.joinpath(*rel.parts)


def _delete_quarantine_tree(path: Path) -> None:
    """真删隔离区内一棵树。调用前顶层已过 validate_quarantine_location；
    递归逐层复查链接，链接只删本身、绝不 descend 到目标。只读文件
    （游戏文件常见）先加写位再删，Windows 上 unlink 只读文件会拒。"""
    if _is_link(path):
        try:
            path.unlink()
        except OSError:
            path.rmdir()  # Windows junction/symlink-to-dir 用 rmdir 摘链接本身
        return
    if path.is_dir():
        for child in sorted(path.iterdir(), key=lambda p: p.name):
            _delete_quarantine_tree(child)
        try:
            path.rmdir()
        except PermissionError:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
            path.rmdir()
        return
    try:
        path.unlink()
    except PermissionError:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        path.unlink()


def purge_quarantine_entries(
    snapshot: Iterable[QuarantineEntry],
    roots: Iterable[tuple[str | Path, str]],
    *,
    retain_days: int = QUARANTINE_RETAIN_DAYS,
    now: float | None = None,
) -> dict:
    """真删快照里仍过期的条目（全应用文件真删的唯一入口）。

    每条执行时重读复核：位置仍在隔离区内、身份与快照一致、仍超过
    保留期，三样有一条不对就跳过不删（计划后被恢复/换过/改过 meta
    的条目不拿旧确认删）。条目连同它的 .meta 一起删；删完日期目录
    空了顺手摘掉空壳。返回 purged/skipped/failed 三份清单，单条失败
    不拖死整批，但如实报出来。
    """
    roots = list(roots)
    purged: list[QuarantineEntry] = []
    skipped: list[dict] = []
    failed: list[dict] = []
    purged_bytes = 0
    for snap in snapshot:
        try:
            current = quarantine_entry_at(snap.location, roots, retain_days=retain_days, now=now)
        except SafetyError as e:
            skipped.append({"entry": snap, "reason": str(e)})
            continue
        if current.identity != snap.identity or current.orphan_meta != snap.orphan_meta:
            skipped.append({"entry": snap, "reason": "条目在计划后已变化，重新生成计划再确认"})
            continue
        if not current.expired:
            skipped.append({"entry": snap, "reason": "条目未超过保留期，不删"})
            continue
        if (
            current.meta_path is not None
            and not current.orphan_meta
            and os.path.lexists(current.meta_path)
            and current.meta_path.is_dir()
            and not _is_link(current.meta_path)
        ):
            failed.append({"entry": snap, "error": ".meta 是目录，形状不对，拒绝删除"})
            continue
        try:
            _delete_quarantine_tree(current.location)
            if (
                current.meta_path is not None
                and not current.orphan_meta
                and os.path.lexists(current.meta_path)
            ):
                validate_quarantine_location(current.meta_path, roots)
                _delete_quarantine_tree(current.meta_path)
        except (OSError, SafetyError) as e:
            failed.append({"entry": snap, "error": str(e)})
            continue
        purged.append(current)
        purged_bytes += current.size + (0 if current.orphan_meta else current.meta_size)
        parent = current.location.parent
        if _DATE_DIR.match(parent.name):
            with contextlib.suppress(OSError):
                parent.rmdir()  # 只摘空壳，非空自动失败，不强删
    return {
        "purged": purged,
        "skipped": skipped,
        "failed": failed,
        "purged_bytes": purged_bytes,
    }


def expired_quarantine(
    quarantine_dir: str | Path, retain_days: int = QUARANTINE_RETAIN_DAYS
) -> list[Path]:
    """列出超过保留期的隔离文件。只列不删：真删走 purge_quarantine_entries
    的确认流程。不跟随链接：链接只按自身 lstat 时间列，目标在区外也
    不会把区外文件列进来。"""
    cutoff = time.time() - retain_days * 86400
    root = Path(quarantine_dir)
    if _is_link(root) or not root.is_dir():
        return []
    out: list[Path] = []
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            children = list(current.iterdir())
        except OSError:
            continue
        for child in children:
            if child.name.endswith(".meta"):
                continue
            if _is_link(child):
                if child.lstat().st_mtime < cutoff:
                    out.append(child)
            elif child.is_dir():
                stack.append(child)
            elif child.is_file() and child.stat().st_mtime < cutoff:
                out.append(child)
    return sorted(out)


def validate_archive_entries(
    entries: list[tuple[str, int, bool]], *, max_total_bytes: int, max_files: int = 100000
) -> None:
    """解压前校验清单（红线6）：拒路径穿越/绝对路径/链接，限总大小和文件数。

    entries: (名称, 解压后大小, 是否链接)
    """
    if len(entries) > max_files:
        raise SafetyError(f"文件数超限: {len(entries)} > {max_files}")
    total = 0
    for name, size, is_link in entries:
        n = name.replace("\\", "/")
        if is_link:
            raise SafetyError(f"拒绝链接条目: {name}")
        # 盘符只认 "C:/" 和裸 "C:"。以前第一段里有冒号就拒，
        # "标题:副标题.txt" 这种日文游戏常见名被当穿越拦下；
        # 它其实只是 Windows 不收的字符，名字映射会换成全角，
        # 不该和穿越一个待遇。ADS（file:stream）同理，映射后没冒号。
        drive = len(n) >= 2 and n[0].isalpha() and n[1] == ":" and n[2:3] in ("/", "")
        if n.startswith("/") or drive or ".." in n.split("/"):
            raise SafetyError(f"拒绝路径穿越条目: {name}")
        total += max(size, 0)
        if total > max_total_bytes:
            raise SafetyError(f"解压总大小超预算: {total} > {max_total_bytes}")


def redact(text: str, secrets: list[str]) -> str:
    """日志脱敏（红线7）：把已知密码/token 从文本里抹掉。"""
    out = text
    for s in secrets:
        if s:
            out = out.replace(s, "***")
    return out
