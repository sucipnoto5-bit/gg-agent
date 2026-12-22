"""安全护栏内核：备份/校验/回滚/隔离区（红线 1、2、6、7）。"""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
import time
import uuid
from dataclasses import dataclass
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
) -> RecycleResult:
    """软删除唯一入口。红线：绝不真删。

    网络盘/USB/超配额在 Windows 回收站可能被系统直接永久删除，所以默认
    一律走自建隔离区（移动+保留期），行为可控且可撤销。kind 可注入便于测试。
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
    (dest.parent / (dest.name + ".meta")).write_text(
        f"original={src}\nreason={reason}\nts={time.time()}\n", encoding="utf-8"
    )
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


def restore(result: RecycleResult) -> Path:
    """把隔离区文件移回原处；原处已有文件则拒绝，不覆盖。"""
    if result.original.exists():
        raise SafetyError("原处已有文件，拒绝覆盖")
    result.original.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(result.location), str(result.original))
    return result.original


def expired_quarantine(quarantine_dir: str | Path, retain_days: int = 30) -> list[Path]:
    """列出超过保留期的隔离文件。只列不删：真删必须用户确认后另走流程。"""
    cutoff = time.time() - retain_days * 86400
    root = Path(quarantine_dir)
    if not root.exists():
        return []
    return [
        p
        for p in root.rglob("*")
        if p.is_file() and p.suffix != ".meta" and p.stat().st_mtime < cutoff
    ]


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
