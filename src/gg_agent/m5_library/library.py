"""D10 游戏库：四区扫描登记、存储分析、垃圾候选、长路径规范化。

垃圾只进候选清单，绝不自动删。扫描认游戏目录的启发式写明：
顶层子目录里有可执行文件（.exe 或 Linux 可执行位）才登记，
避免把下载残留和空目录当游戏。
"""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path

JUNK_PATTERNS = [
    re.compile(r"(?i)(vpn|网址|发布页|最新地址|收藏|防走失|官网)"),
    re.compile(r"(?i)\.(url|lnk)$"),
]
JUNK_NAMES = {"thumbs.db", ".ds_store", "desktop.ini"}

# 游戏目录内的存档目录名（小写比对）。体检（prelaunch）与游戏库扫描共用
# 同一份，避免一边认 savedata、另一边漏认。目录外存档（AppData/文档/
# VirtualStore/Steam userdata）不在这里猜，见 issue #35 三期。
SAVE_DIR_NAMES = {
    "save",
    "saves",
    "savedata",
    "savefile",
    "savefiles",
    "sav",
    "存档",
    "save_data",
}


def normalize_path(path: str | Path) -> Path:
    """长路径规范化层。Windows 超 240 字符加 \\\\?\\ 前缀，Linux 原样绝对化。

    Windows 前缀逻辑有单元测试覆盖字符串形状，真机行为待验。
    """
    p = Path(path)
    if sys.platform == "win32":
        s = str(p)
        if len(s) > 240 and not s.startswith("\\\\?\\"):
            return Path("\\\\?\\" + s)
        return p
    return p if p.is_absolute() else Path.cwd() / p


def _is_executable(p: Path) -> bool:
    return p.suffix.lower() == ".exe" or (
        sys.platform != "win32" and p.is_file() and os.access(p, os.X_OK) and not p.suffix
    )


def _has_dot_part(rel: Path) -> bool:
    return any(part.startswith(".") for part in rel.parts)


def _dir_size(d: Path, *, exclude_dot: bool = False) -> int:
    total = 0
    try:
        for f in d.rglob("*"):
            try:
                if not f.is_file() or f.is_symlink():
                    continue
                if exclude_dot and _has_dot_part(f.relative_to(d)):
                    continue
                total += f.stat().st_size
            except OSError:
                # 扫描期间文件被卸载/清理移走是正常的，跳过而不是让统计接口 500。
                continue
    except OSError:
        pass
    return total


def scan_library(conn: sqlite3.Connection, games_dir: str | Path) -> list[dict]:
    """扫描游戏区自动登记，返回登记结果。重复扫描更新大小不重复建行。"""
    root = Path(games_dir)
    out = []
    if not root.exists():
        return out
    for d in sorted(root.iterdir()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        exes = [f for f in d.rglob("*") if f.is_file() and _is_executable(f)]
        if not exes:
            continue
        size = _dir_size(d)
        saves = sorted(
            (f for f in d.rglob("*") if f.is_dir() and f.name.lower() in SAVE_DIR_NAMES),
            key=lambda f: (len(f.relative_to(d).parts), str(f).lower()),
        )
        conn.execute(
            "INSERT INTO installed_games(name,path,size_mb,save_path) VALUES (?,?,?,?) "
            "ON CONFLICT(path) DO UPDATE SET size_mb=excluded.size_mb, "
            "save_path=COALESCE(excluded.save_path, installed_games.save_path)",
            (d.name, str(d), size / 1e6, str(saves[0]) if saves else None),
        )
        # 多位置登记（迁移 007）：目录内全部存档目录进 save_locations，
        # 不再只留第一个。只增不删——手选/探测登记的位置重扫不能清掉，
        # 消失的位置由 exists 标记呈现，不静默丢记录。
        row = conn.execute("SELECT id FROM installed_games WHERE path=?", (str(d),)).fetchone()
        if row is not None:
            for save_dir in saves:
                conn.execute(
                    "INSERT OR IGNORE INTO save_locations(game_id,path,kind,source) "
                    "VALUES (?,?,?,?)",
                    (row[0], str(save_dir), "in_game", "scan"),
                )
        out.append(
            {
                "name": d.name,
                "path": str(d),
                "size_bytes": size,
                "executables": [str(e) for e in exes],
                "save_path": str(saves[0]) if saves else None,
                "save_paths": [str(s) for s in saves],
            }
        )
    conn.commit()
    return out


def storage_report(root: str | Path) -> dict:
    """四区占用 + 游戏排行 + 实际路径（issue #148：新手要看得见
    文件存在哪）。zone_paths 与 zones 同键；disk 是工作区所在盘
    的总量/余量，读不到回 None 不编数。"""
    root = Path(root)
    zones = {}
    for name in ("downloads", "extracted", "games", "backups"):
        d = root / name
        zones[name] = _dir_size(d, exclude_dot=True) if d.exists() else 0
    # 隔离区有两处落点：根目录（清理/卸载）与各区内（解压暂存残留）。
    # 统一计入 .quarantine，区占用已排除点目录，总量不重复计。
    quarantine = _dir_size(root / ".quarantine") if (root / ".quarantine").exists() else 0
    for name in ("downloads", "extracted", "games", "backups"):
        q = root / name / ".quarantine"
        if q.exists():
            quarantine += _dir_size(q)
    zones[".quarantine"] = quarantine
    games = []
    gdir = root / "games"
    if gdir.exists():
        try:
            children = list(gdir.iterdir())
        except OSError:
            children = []
        for d in children:
            try:
                if d.is_dir() and not d.name.startswith("."):
                    games.append(
                        {"name": d.name, "size_bytes": _dir_size(d), "mtime": d.stat().st_mtime}
                    )
            except OSError:
                continue
    games.sort(key=lambda g: -g["size_bytes"])
    zone_paths = {name: str(root / name) for name in zones}
    try:
        usage = shutil.disk_usage(root)
        disk = {"total_bytes": usage.total, "free_bytes": usage.free}
    except OSError:
        disk = None
    return {
        "workspace": str(root),
        "zones": zones,
        "zone_paths": zone_paths,
        "disk": disk,
        "total_bytes": sum(zones.values()),
        "games": games,
        "ts": time.time(),
    }


def junk_candidates(root: str | Path) -> list[dict]:
    """广告 txt/url 类进清理候选。只列不删，执行走确认门。"""
    out = []
    base = Path(root)
    try:
        paths = list(base.rglob("*"))
    except OSError:
        return out
    for p in paths:
        try:
            if not p.is_file() or _has_dot_part(p.relative_to(base)):
                continue
            if p.name.lower() in JUNK_NAMES or any(rx.search(p.name) for rx in JUNK_PATTERNS):
                out.append(
                    {"path": str(p), "size": p.stat().st_size, "reason": "广告/系统垃圾文件名"}
                )
        except OSError:
            continue
    return out
