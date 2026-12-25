"""存档多位置探测 / 备份打包 / 恢复（issue #35 存档段）。

形态背景（调研定版，见 #35 评论 7929754188）：
- Ren'Py 双写：游戏内 game/saves 与 %APPDATA%\\RenPy\\<save_dir> 同时
  写、启动取较新一份，只备份一处会被旧档盖回——多位置必须全收。
- VirtualStore：老游戏装进 Program Files 写不进去时，Windows 把存档
  转存 %LOCALAPPDATA%\\VirtualStore\\Program Files\\... 镜像路径，
  安装目录里看不到，迁移必漏。
- Documents/AppData/LocalLow：现代作品存游戏目录外；OneDrive 会把
  Documents 重定向到同步目录，拼 %USERPROFILE%\\Documents 可能指错
  地方，所以两个候选根都探、命中全列（真机 Known Folder 形态待验）。

备份包是 zip：manifest.json（游戏名/版本/时间/每位置来源绝对路径/
逐文件 size+SHA256）+ locations/<序号>/<相对路径> 载荷。恢复前逐
文件验哈希，清单外多余条目、路径穿越、符号链接条目一律拒绝，且在
动目标目录之前验完。恢复是精确替换：现有目标目录整棵移入隔离区
（可复原、不真删）再写入备份内容，写后逐文件复验哈希。

本模块只做文件层；三段式确认门（计划-确认-执行、一次性 token）在
server.py，目标路径是否允许写由 server 按登记/探测/手选核准，
manifest 里的 original_path 是不可信数据，不能直接当写入目标。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import time
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path

from gg_agent.core.safety import recycle, sha256_file
from gg_agent.m5_library.library import SAVE_DIR_NAMES

MANIFEST_NAME = "manifest.json"
FORMAT = "gg-agent-save-backup/1"
_DRIVE = re.compile(r"^[a-zA-Z]:")
_BRACKET_TAG = re.compile(r"\[[^\]]*\]|【[^】]*】|\([^)]*\)|（[^）]*）")


class SaveBackupError(Exception):
    """带稳定 code 的存档备份错误，server 直接映射到错误信封。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class SaveLocation:
    path: Path
    kind: str  # in_game/documents/appdata_*/locallow/virtualstore/renpy_appdata/manual
    source: str  # scan/probe/manual


def _norm_name(name: str) -> str:
    """目录名比对用归一化：剥 [会社][汉化组] 标签，保留 Unicode 字母数字。"""
    cleaned = _BRACKET_TAG.sub("", name).casefold()
    return "".join(ch for ch in cleaned if ch.isalnum())


def _name_variants(game_name: str) -> list[str]:
    stripped = _BRACKET_TAG.sub("", game_name).strip(" -_")
    out = [game_name]
    if stripped and stripped != game_name:
        out.append(stripped)
    return out


def default_probe_roots(environ: dict | None = None) -> dict:
    """目录外探测根。Windows 环境变量优先；缺失时按用户目录推导。

    Documents 给两个候选：%USERPROFILE%\\Documents 与
    %ONEDRIVE%\\Documents（OneDrive 重定向后实际落点，待真机确认
    Known Folder API 口径）。Linux 上只有 ~/Documents，探不到就是
    没有，不编造 AppData。
    """
    env = os.environ if environ is None else environ
    documents: list[Path] = []
    profile = env.get("USERPROFILE") or env.get("HOME")
    if profile:
        documents.append(Path(profile) / "Documents")
    onedrive = env.get("ONEDRIVE") or env.get("OneDrive")
    if onedrive:
        documents.append(Path(onedrive) / "Documents")
    roaming = Path(env["APPDATA"]) if env.get("APPDATA") else None
    local = Path(env["LOCALAPPDATA"]) if env.get("LOCALAPPDATA") else None
    locallow = None
    if profile:
        locallow = Path(profile) / "AppData" / "LocalLow"
    elif local is not None:
        locallow = local.parent / "LocalLow"
    return {
        "documents": documents,
        "appdata_roaming": roaming,
        "appdata_local": local,
        "locallow": locallow,
    }


def _in_game_save_dirs(game_dir: Path) -> list[Path]:
    if not game_dir.is_dir():
        return []
    found = sorted(
        (
            f
            for f in game_dir.rglob("*")
            if f.is_dir()
            and not f.is_symlink()
            and f.name.lower() in SAVE_DIR_NAMES
            and not any(p.startswith(".") for p in f.relative_to(game_dir).parts)
        ),
        key=lambda f: (len(f.relative_to(game_dir).parts), str(f).lower()),
    )
    # 嵌套在另一个存档目录里的不单列（父目录整棵已收）。
    out: list[Path] = []
    for d in found:
        if not any(d.is_relative_to(parent) for parent in out):
            out.append(d)
    return out


def _virtualstore_mirror(game_dir: Path, local: Path | None) -> Path | None:
    """Program Files 下游戏的 VirtualStore 镜像目录（不存在返回 None）。"""
    if local is None:
        return None
    parts = game_dir.parts
    for i, part in enumerate(parts):
        if part.lower() in ("program files", "program files (x86)"):
            mirror = local / "VirtualStore" / Path(*parts[i:])
            return mirror if mirror.is_dir() and not mirror.is_symlink() else None
    return None


def discover_save_locations(
    game_dir: str | Path,
    game_name: str,
    *,
    roots: dict | None = None,
    environ: dict | None = None,
) -> list[SaveLocation]:
    """探测一款游戏的全部存档位置，命中多个全列、不擅自选一。

    顺序：游戏目录内 → VirtualStore 影子 → Ren'Py AppData 双写份 →
    Documents（含 OneDrive 候选）→ AppData Roaming/Local → LocalLow。
    目录外只认与游戏名（或剥标签名）同名的目录，不扫整个 AppData
    猜归属；吉里吉里 datapath 这类可配置位置靠手选登记，不猜。
    """
    game_dir = Path(game_dir)
    roots = default_probe_roots(environ) if roots is None else roots
    found: list[SaveLocation] = []
    seen: set[str] = set()

    def add(path: Path, kind: str) -> None:
        if not path.is_dir() or path.is_symlink():
            return
        key = str(path.resolve())
        if sys.platform == "win32":
            key = key.lower()
        if key in seen:
            return
        seen.add(key)
        found.append(SaveLocation(path.resolve(), kind, "probe"))

    in_game = _in_game_save_dirs(game_dir)
    for d in in_game:
        add(d, "in_game")

    mirror = _virtualstore_mirror(game_dir, roots.get("appdata_local"))
    if mirror is not None:
        # 镜像里同名存档目录 + 游戏内每个存档位置的镜像对应份全收；
        # 镜像里没有存档目录但有文件时整棵收（老游戏常直接写根下）。
        mirror_saves = _in_game_save_dirs(mirror)
        for d in mirror_saves:
            add(d, "virtualstore")
        for d in in_game:
            add(mirror / d.relative_to(game_dir), "virtualstore")
        if not mirror_saves and any(f.is_file() for f in mirror.rglob("*")):
            add(mirror, "virtualstore")

    variants = _name_variants(game_name)
    roaming = roots.get("appdata_roaming")
    if roaming is not None:
        renpy_root = roaming / "RenPy"
        if renpy_root.is_dir():
            wanted = {_norm_name(v) for v in variants}
            for child in sorted(renpy_root.iterdir()):
                if child.is_dir() and _norm_name(child.name) in wanted and wanted != {""}:
                    add(child, "renpy_appdata")

    candidates: list[tuple[Path, str]] = []
    for docs in roots.get("documents") or []:
        for v in variants:
            candidates.append((docs / v, "documents"))
            candidates.append((docs / "My Games" / v, "documents"))
    for key, kind in (
        ("appdata_roaming", "appdata_roaming"),
        ("appdata_local", "appdata_local"),
        ("locallow", "locallow"),
    ):
        root = roots.get(key)
        if root is not None:
            for v in variants:
                candidates.append((root / v, kind))
    for path, kind in candidates:
        # 目录外同名空目录多半是别的程序留的壳，有文件才认。
        if path.is_dir() and any(f.is_file() for f in path.rglob("*")):
            add(path, kind)
    return found


def _is_link(path: Path) -> bool:
    """符号链接或 Windows junction；外部关联目录发现与校验都要认。"""
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    return bool(is_junction and is_junction())


def _related_roots(environ: dict | None = None) -> dict:
    env = os.environ if environ is None else environ
    roots = default_probe_roots(env)
    profile = env.get("USERPROFILE") or env.get("HOME")
    roots["profile"] = [Path(profile)] if profile else []
    roots["saved_games"] = [Path(profile) / "Saved Games"] if profile else []
    roots["program_data"] = [Path(env["PROGRAMDATA"])] if env.get("PROGRAMDATA") else []
    return roots


def _default_drive_roots() -> list[Path]:
    """Windows 固定盘根（只用于找出其他盘上的同名数据目录）。"""
    if sys.platform != "win32":
        return []
    out: list[Path] = []
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        root = Path(f"{letter}:\\")
        try:
            if root.exists():
                out.append(root)
        except OSError:
            continue
    return out


def discover_game_data_dirs(
    game_dir: str | Path,
    game_name: str,
    *,
    roots: dict | None = None,
    environ: dict | None = None,
    drive_roots: list[str | Path] | None = None,
) -> list[SaveLocation]:
    """只读探测与游戏明确相关的目录：存档、配置、隐藏目录、其他盘数据。

    与 discover_save_locations 相比覆盖更广：Saved Games、ProgramData、
    AppData 下的 公司/游戏 两级目录、隐藏目录（名称归一化后仍匹配），以及
    Windows 固定盘根和常见游戏目录。只返回已存在且含文件的普通目录；
    符号链接/游戏本体目录/本体的祖先目录均跳过。
    """
    game_dir = Path(game_dir).resolve()
    roots = _related_roots(environ) if roots is None else roots
    wanted = {_norm_name(v) for v in _name_variants(game_name)} - {""}
    found: list[SaveLocation] = []
    seen: set[str] = set()

    def add(path: Path, kind: str) -> None:
        if _is_link(path) or not path.is_dir():
            return
        resolved = path.resolve()
        if resolved == game_dir or resolved.is_relative_to(game_dir):
            return
        if game_dir.is_relative_to(resolved):
            return
        key = str(resolved).lower()
        if key in seen:
            return
        try:
            has_file = any(f.is_file() for f in resolved.rglob("*"))
        except OSError:
            return
        if not has_file:
            return
        seen.add(key)
        found.append(SaveLocation(resolved, kind, "probe"))

    def match_children(root: Path, kind: str, *, depth: int = 1) -> None:
        if _is_link(root) or not root.is_dir():
            return
        try:
            children = sorted(root.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return
        for child in children:
            if _is_link(child) or not child.is_dir():
                continue
            if _norm_name(child.name) in wanted:
                add(child, kind)
            if depth > 1:
                try:
                    grandchildren = sorted(child.iterdir(), key=lambda p: p.name.lower())
                except OSError:
                    continue
                for grand in grandchildren:
                    if not _is_link(grand) and grand.is_dir() and _norm_name(grand.name) in wanted:
                        add(grand, kind)

    for docs in roots.get("documents") or []:
        match_children(Path(docs), "documents")
        match_children(Path(docs) / "My Games", "documents")
    for key, kind, depth in (
        ("profile", "profile", 1),
        ("saved_games", "saved_games", 1),
        ("appdata_roaming", "appdata_roaming", 2),
        ("appdata_local", "appdata_local", 2),
        ("locallow", "locallow", 2),
        ("program_data", "program_data", 2),
    ):
        value = roots.get(key)
        if value is None:
            continue
        raw_roots = value if isinstance(value, (list, tuple, set)) else [value]
        for raw_root in raw_roots:
            match_children(Path(raw_root), kind, depth=depth)

    drives = [Path(p) for p in (drive_roots if drive_roots is not None else _default_drive_roots())]
    for drive in drives:
        match_children(drive, "drive_root")
        for sub in ("Games", "Game", "GameData", "Games Data"):
            match_children(drive / sub, "drive_data")

    for loc in discover_save_locations(game_dir, game_name, roots=roots, environ=environ):
        if loc.kind in ("virtualstore", "renpy_appdata") or loc.path not in [f.path for f in found]:
            add(loc.path, loc.kind)
    found.sort(key=lambda loc: (loc.kind, str(loc.path).lower()))
    return found


def location_stats(path: str | Path) -> dict:
    p = Path(path)
    if not p.is_dir() or _is_link(p):
        return {"exists": False, "file_count": 0, "total_bytes": 0}
    files = [f for f in p.rglob("*") if f.is_file() and not _is_link(f)]
    return {
        "exists": True,
        "file_count": len(files),
        "total_bytes": sum(f.stat().st_size for f in files),
    }


def _collect(location: Path) -> tuple[list[dict], list[str]]:
    """枚举位置内文件（相对 posix 路径+size+sha256）与空目录。

    符号链接一律拒绝：备份不跟随链接把区外文件打包进来，恢复也不
    造链接。存档目录里出现链接多半是用户手动同步手段，报错明说。
    """
    files: list[dict] = []
    empty_dirs: list[str] = []
    for entry in sorted(location.rglob("*")):
        rel = entry.relative_to(location).as_posix()
        if entry.is_symlink():
            raise SaveBackupError(
                "save_symlink_unsupported",
                f"存档位置里有符号链接，拒绝打包（怕把链接指向的区外文件带进来）：{rel}",
            )
        if entry.is_dir():
            if not any(entry.iterdir()):
                empty_dirs.append(rel)
        elif entry.is_file():
            files.append({"path": rel, "size": entry.stat().st_size, "sha256": sha256_file(entry)})
    files.sort(key=lambda f: f["path"])
    return files, sorted(empty_dirs)


def _safe_label(label: str | None) -> str:
    cleaned = re.sub(r"[^\w\-]+", "-", (label or "").strip(), flags=re.UNICODE).strip("-")
    return cleaned[:40]


def create_backup_archive(
    game_name: str,
    version: str | None,
    locations: list[SaveLocation],
    dest_dir: str | Path,
    *,
    label: str | None = None,
    now: float | None = None,
) -> dict:
    """把多位置存档打成 zip 备份包（导出即这个文件），返回清单摘要。

    不存在的位置跳过并在结果里点名；一个文件都没有时拒绝造空包。
    先写临时名再原子改名，半截包不会冒充完整备份。
    """
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    if dest_dir.is_symlink():
        raise SaveBackupError("invalid_backup_dir", "备份目录是符号链接，拒绝写入")
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now or time.time()))
    suffix = _safe_label(label)
    base = f"{stamp}-{suffix}" if suffix else stamp
    archive = dest_dir / f"{base}.zip"
    n = 2
    while archive.exists():
        archive = dest_dir / f"{base}-{n}.zip"
        n += 1

    manifest_locations: list[dict] = []
    skipped: list[str] = []
    payload: list[tuple[str, Path]] = []  # (zip 内名, 源文件)
    for loc in locations:
        if not loc.path.is_dir() or loc.path.is_symlink():
            skipped.append(str(loc.path))
            continue
        files, empty_dirs = _collect(loc.path)
        index = len(manifest_locations)
        manifest_locations.append(
            {
                "index": index,
                "kind": loc.kind,
                "source": loc.source,
                "original_path": str(loc.path),
                "files": files,
                "empty_dirs": empty_dirs,
            }
        )
        payload.extend(
            (f"locations/{index}/{f['path']}", loc.path / Path(f["path"])) for f in files
        )
    total_files = sum(len(loc["files"]) for loc in manifest_locations)
    if not manifest_locations or total_files == 0:
        raise SaveBackupError(
            "no_save_files",
            "没有可备份的存档文件：登记/探测到的位置都不存在或全是空目录，先确认存档位置",
        )
    manifest = {
        "format": FORMAT,
        "game": game_name,
        "version": version,
        "label": suffix or None,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now or time.time())),
        "locations": manifest_locations,
        "total_files": total_files,
        "total_bytes": sum(f["size"] for loc in manifest_locations for f in loc["files"]),
    }
    tmp = dest_dir / f".{archive.name}.tmp-{uuid.uuid4().hex[:8]}"
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                MANIFEST_NAME,
                json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
            )
            for arcname, src in payload:
                zf.write(src, arcname)
        os.replace(tmp, archive)
    except BaseException:
        if tmp.exists() and not tmp.is_symlink():
            recycle(tmp, dest_dir / ".quarantine")
        raise
    return {"archive": archive, "manifest": manifest, "skipped": skipped}


def _validate_rel_path(raw: object, what: str) -> str:
    if (
        not isinstance(raw, str)
        or not raw
        or "\x00" in raw
        or "\\" in raw
        or raw.startswith("/")
        or _DRIVE.match(raw)
        or any(part in ("", ".", "..") for part in raw.split("/"))
    ):
        raise SaveBackupError("backup_path_traversal", f"备份包里{what}含非法路径，拒绝：{raw!r}")
    return raw


def read_manifest(archive: str | Path) -> dict:
    """读并校验备份包结构（不验哈希）：清单形状、条目穿越/链接/重复/
    多余/缺失。manifest 是不可信数据，逐字段核类型再用。"""
    archive = Path(archive)
    try:
        zf = zipfile.ZipFile(archive)
    except (zipfile.BadZipFile, OSError) as e:
        raise SaveBackupError("backup_invalid", f"不是可读的备份包 zip：{e}") from e
    with zf:
        names = zf.namelist()
        if len(names) != len(set(names)):
            raise SaveBackupError("backup_invalid", "备份包有重复条目，拒绝")
        for info in zf.infolist():
            _validate_rel_path(info.filename.rstrip("/"), "条目名")
            # unix 符号链接条目：external_attr 高位文件类型 0o120000
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise SaveBackupError(
                    "backup_path_traversal",
                    f"备份包含符号链接条目，拒绝：{info.filename}",
                )
        if MANIFEST_NAME not in names:
            raise SaveBackupError("backup_invalid", "备份包缺 manifest.json，不是存档备份包")
        try:
            manifest = json.loads(zf.read(MANIFEST_NAME).decode("utf-8"))
        except (ValueError, UnicodeDecodeError, KeyError) as e:
            raise SaveBackupError("backup_invalid", f"manifest.json 读不了：{e}") from e
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise SaveBackupError("backup_invalid", "manifest format 不对，不是本应用的存档备份包")
    locations = manifest.get("locations")
    if not isinstance(locations, list) or not locations:
        raise SaveBackupError("backup_invalid", "manifest 没有 locations")
    expected = {MANIFEST_NAME}
    for i, loc in enumerate(locations):
        if not isinstance(loc, dict) or loc.get("index") != i:
            raise SaveBackupError("backup_invalid", f"manifest locations[{i}] 形状不对")
        if not isinstance(loc.get("original_path"), str) or not loc["original_path"]:
            raise SaveBackupError("backup_invalid", f"manifest locations[{i}] 缺 original_path")
        files = loc.get("files")
        if not isinstance(files, list):
            raise SaveBackupError("backup_invalid", f"manifest locations[{i}] 缺 files 列表")
        seen: set[str] = set()
        for f in files:
            if not isinstance(f, dict):
                raise SaveBackupError("backup_invalid", "manifest files 条目形状不对")
            rel = _validate_rel_path(f.get("path"), "文件路径")
            if rel in seen:
                raise SaveBackupError("backup_invalid", f"manifest 文件重复：{rel}")
            seen.add(rel)
            if not isinstance(f.get("size"), int) or f["size"] < 0:
                raise SaveBackupError("backup_invalid", f"manifest 文件 size 不对：{rel}")
            digest = f.get("sha256")
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise SaveBackupError("backup_invalid", f"manifest 文件 sha256 不对：{rel}")
            expected.add(f"locations/{i}/{rel}")
        empty_dirs = loc.get("empty_dirs") or []
        if not isinstance(empty_dirs, list):
            raise SaveBackupError("backup_invalid", f"manifest locations[{i}] empty_dirs 不对")
        for d in empty_dirs:
            _validate_rel_path(d, "空目录路径")
    actual = {n for n in names if not n.endswith("/")}
    if actual != expected:
        extra = sorted(actual - expected)
        missing = sorted(expected - actual)
        raise SaveBackupError(
            "backup_invalid",
            f"备份包条目与清单不一致（多余 {extra[:3]}，缺失 {missing[:3]}），拒绝",
        )
    manifest["total_files"] = sum(len(loc["files"]) for loc in locations)
    manifest["total_bytes"] = sum(f["size"] for loc in locations for f in loc["files"])
    return manifest


def verify_archive(archive: str | Path) -> dict:
    """结构校验 + 逐文件 SHA256。哈希不符在动任何目标之前拒绝。"""
    manifest = read_manifest(archive)
    with zipfile.ZipFile(archive) as zf:
        for loc in manifest["locations"]:
            for f in loc["files"]:
                arcname = f"locations/{loc['index']}/{f['path']}"
                digest = hashlib.sha256()
                size = 0
                with zf.open(arcname) as fh:
                    while chunk := fh.read(1 << 20):
                        digest.update(chunk)
                        size += len(chunk)
                if size != f["size"] or digest.hexdigest() != f["sha256"]:
                    raise SaveBackupError(
                        "backup_hash_mismatch",
                        f"备份文件哈希不符，拒绝恢复：{arcname}（包可能损坏或被改过）",
                    )
    return manifest


def restore_archive(
    archive: str | Path,
    targets: dict[int, Path],
    quarantine_dir: str | Path,
) -> dict:
    """精确恢复：验包 → 现有目标整棵进隔离区 → 写入 → 写后复验。

    targets 由调用方（server）核准后传入；这里再核形状：每位置都有
    目标、目标互不嵌套、不是符号链接、已存在时必须是目录。写入中途
    失败尽力回滚（半成品进隔离区、原目录移回），不留半新半旧。
    """
    manifest = verify_archive(archive)
    indexes = [loc["index"] for loc in manifest["locations"]]
    if sorted(targets) != indexes:
        raise SaveBackupError("invalid_restore_targets", "恢复目标与备份位置对不上")
    resolved = {i: Path(t) for i, t in targets.items()}
    for i, target in resolved.items():
        if target.is_symlink():
            raise SaveBackupError("invalid_restore_targets", f"恢复目标是符号链接，拒绝：{target}")
        if target.exists() and not target.is_dir():
            raise SaveBackupError("invalid_restore_targets", f"恢复目标已存在且不是目录：{target}")
        for j, other in resolved.items():
            if i != j and target.resolve().is_relative_to(other.resolve()):
                raise SaveBackupError("invalid_restore_targets", "恢复目标互相嵌套，拒绝")

    quarantined: dict[int, Path] = {}
    written: list[int] = []
    started: list[int] = []
    try:
        with zipfile.ZipFile(archive) as zf:
            for loc in manifest["locations"]:
                i = loc["index"]
                target = resolved[i]
                started.append(i)
                if target.exists():
                    quarantined[i] = recycle(target, quarantine_dir).location
                target.mkdir(parents=True, exist_ok=True)
                for d in loc.get("empty_dirs") or []:
                    (target / Path(d)).mkdir(parents=True, exist_ok=True)
                for f in loc["files"]:
                    dest = target / Path(f["path"])
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(f"locations/{i}/{f['path']}") as src, open(dest, "wb") as out:
                        shutil.copyfileobj(src, out, 1 << 20)
                    if sha256_file(dest) != f["sha256"]:
                        raise SaveBackupError(
                            "restore_verify_failed",
                            f"恢复写入后哈希不符：{dest}",
                        )
                written.append(i)
    except BaseException:
        # 回滚：已写/半写目标进隔离区，原目录移回原处。
        for i in started:
            target = resolved[i]
            if target.exists() and not target.is_symlink():
                recycle(target, quarantine_dir)
            if i in quarantined and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(quarantined[i]), str(target))
        raise
    return {
        "manifest": manifest,
        "restored": [
            {"index": loc["index"], "target": str(resolved[loc["index"]])}
            for loc in manifest["locations"]
        ],
        "quarantined_previous": [str(p) for p in quarantined.values()],
    }
