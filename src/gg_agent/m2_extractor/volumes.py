"""分卷识别与拼读。

资源站的分卷命名五花八门，这里认这几家：

- ``game.part1.rar`` / ``game.part01.rar``（RAR 现在的默认）
- ``game.7z.001``、``game.zip.001``（7-Zip 分卷）
- ``game.001``（HJSplit / 各种分割器，包本身什么格式都有可能）
- ``game.rar`` + ``game.r00`` + ``game.r01``…（RAR 老式命名，RAR7 已经
  不这么造了，但旧资源一大把，unrar 还认）
- ``game.z01`` + … + ``game.zip``（zip 原生分卷，最后一卷叫 .zip）

缺卷只报告、不硬解。编号中间缺的能确证；最后一卷缺没缺编号看不出来，
只能给个提示：所有卷一样大通常意味着尾巴还没下完（正常最后一卷更小），
最终以解压后端的完整性错误为准。

拼读是为了标准库和 py7zr：它们吃文件对象，给它们一个把各卷接起来的
只读流，分卷 zip/7z 就不用等外部工具，也不用先在磁盘上拼出一份拷贝。
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from pathlib import Path

_PART = re.compile(r"^(?P<base>.+)\.part(?P<n>\d+)\.(?P<ext>rar|7z|zip)$", re.I)
_SPLIT = re.compile(r"^(?P<base>.+)\.(?P<n>\d{3,4})$")
_OLD_RAR = re.compile(r"^(?P<base>.+)\.(?:(?P<first>rar)|r(?P<n>\d{2}))$", re.I)
_ZIP_SPLIT = re.compile(r"^(?P<base>.+)\.(?:z(?P<n>\d{2})|(?P<last>zip))$", re.I)


@dataclass
class VolumeReport:
    base: str
    present: list[int]
    missing: list[int]
    paths: list[Path] = field(default_factory=list)  # 按卷序，现存的
    kind: str = ""
    suspect_truncated: bool = False

    @property
    def complete(self) -> bool:
        return not self.missing

    @property
    def first(self) -> Path | None:
        return self.paths[0] if self.paths and self.present[:1] == [1] else None


def _match(name: str) -> tuple[str, str, int] | None:
    """(kind, base, 卷号)。卷号从 1 起；zip 原生分卷的 .zip 尾卷先记 0。"""
    if m := _PART.match(name):
        return "part", f"{m.group('base')}.{m.group('ext').lower()}", int(m.group("n"))
    if m := _SPLIT.match(name):
        return "split", m.group("base"), int(m.group("n"))
    if m := _OLD_RAR.match(name):
        return "old-rar", m.group("base"), 1 if m.group("first") else int(m.group("n")) + 2
    if m := _ZIP_SPLIT.match(name):
        return "zip-split", m.group("base"), 0 if m.group("last") else int(m.group("n"))
    return None


_DOUBLE_SUFFIXES = (".tar.gz", ".tar.xz", ".tar.bz2", ".tar.zst", ".tar.lzma")


def archive_stem(name: str) -> str:
    """解压目标目录名：双后缀整段剥掉，分卷只留包名。

    game.tar.gz -> game（不是 game.tar）；game.7z.001 -> game；
    game.part01.rar -> game。普通包同 Path.stem。
    """
    lower = name.lower()
    for suffix in _DOUBLE_SUFFIXES:
        if lower.endswith(suffix):
            return name[: -len(suffix)] or name
    m = _match(name)
    if m:
        base = m[1]
        for suffix in _DOUBLE_SUFFIXES:
            if base.lower().endswith(suffix):
                return base[: -len(suffix)] or base
        return Path(base).stem if "." in base else base
    return Path(name).stem


def check_volumes(path: str | Path) -> VolumeReport | None:
    """分卷完整性。单个 .rar/.zip 不算分卷，要看见兄弟卷才算。"""
    p = Path(path)
    me = _match(p.name)
    if not me or not p.parent.is_dir():
        return None
    kind, base, _ = me
    found: dict[int, Path] = {}
    tail = None
    for sib in p.parent.iterdir():
        if not sib.is_file():
            continue
        m = _match(sib.name)
        if not m or m[0] != kind or m[1] != base:
            continue
        if m[2] == 0:  # zip 原生分卷的 .zip，卷号要等 zNN 数完才知道
            tail = sib
        else:
            found.setdefault(m[2], sib)
    if kind == "zip-split":
        if not found:
            return None  # 就一个 .zip，普通包
        if tail is not None:
            found[max(found) + 1] = tail
    if kind == "old-rar" and len(found) < 2:
        return None
    if not found:
        return None
    present = sorted(found)
    missing = [n for n in range(1, max(present) + 1) if n not in found]
    if kind == "zip-split" and tail is None:
        missing.append(max(present) + 1)  # 没 .zip 尾卷就是没下完，这个确证得了
    paths = [found[n] for n in present]
    sizes = [q.stat().st_size for q in paths]
    suspect = len(sizes) >= 2 and not missing and len(set(sizes)) == 1
    return VolumeReport(base, present, missing, paths, kind, suspect)


class VolumeStream(io.RawIOBase):
    """把分卷接成一个可 seek 的只读流，zipfile/py7zr 直接吃。

    只在需要时打开当前那一卷。offset 是内层包在第一卷里的起点，
    图种又分卷这种套娃也能读（虽然没见过，顺手的事）。
    """

    def __init__(self, paths: list[Path], offset: int = 0):
        self._paths = list(paths)
        self._sizes = [p.stat().st_size for p in self._paths]
        self._offset = offset
        self._total = sum(self._sizes) - offset
        self._pos = 0
        self._fh = None
        self._fh_index = -1
        self.name = str(self._paths[0])

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self._pos

    def seek(self, pos, whence=io.SEEK_SET):
        if whence == io.SEEK_CUR:
            pos += self._pos
        elif whence == io.SEEK_END:
            pos += self._total
        self._pos = max(0, pos)
        return self._pos

    def _locate(self, absolute: int) -> tuple[int, int] | None:
        for i, size in enumerate(self._sizes):
            if absolute < size:
                return i, absolute
            absolute -= size
        return None

    def readinto(self, b):
        want = min(len(b), self._total - self._pos)
        if want <= 0:
            return 0
        done = 0
        while done < want:
            got = self._locate(self._offset + self._pos)
            if got is None:
                break
            i, within = got
            if i != self._fh_index:
                if self._fh:
                    self._fh.close()
                self._fh = open(self._paths[i], "rb")  # noqa: SIM115 流自己管句柄生命周期
                self._fh_index = i
            self._fh.seek(within)
            n = self._fh.readinto(memoryview(b)[done : min(want, done + self._sizes[i] - within)])
            if not n:
                break
            done += n
            self._pos += n
        return done

    def close(self):
        if self._fh:
            self._fh.close()
            self._fh = None
        super().close()


def open_archive_stream(path: str | Path, offset: int = 0):
    """给吃文件对象的后端开流：分卷拼起来，内嵌包跳过前缀，普通包原样。

    分卷不完整时不拼（拼了也解不出，还会把错误变得莫名其妙），
    调用方应该先看 check_volumes 的报告。
    """
    p = Path(path)
    vol = check_volumes(p)
    if vol and vol.complete and len(vol.paths) > 1:
        return io.BufferedReader(VolumeStream(vol.paths, offset))
    if offset:
        return io.BufferedReader(VolumeStream([p], offset))
    return open(p, "rb")


# -- 分卷命名修复 ----------------------------------------------------------
#
# 网盘和浏览器下载最爱干的事就是改名：重名加 " (1)"、空格挤进点号
# 两边、扩展名掉了一个、part2 被某个工具补成 part02。最后一种最阴：
# 编号看着齐全，unrar 按第一卷的位宽去找第二卷，找不到就报
# "Cannot find volume"（UnRAR 7.30 实测）。
#
# 修复走计划，不静默改用户文件。plan_volume_repair 只读目录、给出
# 改名清单和理由、缺哪几卷、哪些撞了车；apply 要调用方拿着同一份
# 计划来，执行前再核对磁盘没变过。下载中的临时后缀（.crdownload
# 之类）不进修复——那不是改名问题，是还没下完，改了名也解不开。

_INCOMPLETE = (".crdownload", ".bdclouddownload", ".downloading", ".xltd", ".tmp", ".part")
_DUP = re.compile(r"(?:\s*[-_ ]\s*(?:副本|copy)|\s*[\(（]\d{1,2}[\)）])(?=\.|$)", re.I)
_PART_NOEXT = re.compile(r"^(?P<base>.+)\.part(?P<n>\d+)$", re.I)
_SPLIT_SHORT = re.compile(r"^(?P<base>.+\.(?:7z|zip|rar))\.?(?P<n>\d{1,2})$", re.I)


@dataclass
class RepairPlan:
    kind: str
    base: str
    renames: list[dict] = field(default_factory=list)  # {from, to, volume, reasons}
    missing: list[int] = field(default_factory=list)
    present: list[int] = field(default_factory=list)
    conflicts: list[dict] = field(default_factory=list)
    incomplete: list[str] = field(default_factory=list)  # 还在下载的

    @property
    def needed(self) -> bool:
        return bool(self.renames or self.conflicts or self.incomplete)

    def as_dict(self) -> dict:
        return {
            "kind": self.kind, "base": self.base, "renames": self.renames,
            "missing": self.missing, "present": self.present,
            "conflicts": self.conflicts, "incomplete": self.incomplete,
            "complete_after_repair": not self.missing and not self.conflicts,
        }  # fmt: skip


def _loosen(name: str) -> tuple[str, list[str]]:
    """把网盘改过的名字还原成可识别的形状，记下动过什么。"""
    reasons, s = [], name
    if s != s.strip(" ."):
        s = s.strip(" .")
        reasons.append("去掉首尾空格/点")
    if "。" in s:
        s = s.replace("。", ".")
        reasons.append("全角句号换回点号")
    s2 = re.sub(r"\s*\.\s*", ".", s)
    s2 = re.sub(r"(?i)\.part\s+(\d+)", r".part\1", s2)
    if s2 != s:
        s, _ = s2, reasons.append("去掉点号和 part 编号周围的空格")
    while True:
        s2 = _DUP.sub("", s, count=1)
        if s2 == s:
            break
        s = s2
        if "去掉重名下载的 (1)/副本标记" not in reasons:
            reasons.append("去掉重名下载的 (1)/副本标记")
    s2 = re.sub(r"(?i)\.(rar|7z|zip)\.\1$", r".\1", s)
    if s2 != s:
        s = s2
        reasons.append("去掉重复的扩展名")
    s2 = re.sub(r"(?i)[-_](part\d+\.(?:rar|7z|zip))$", r".\1", s)
    if s2 != s:
        s = s2
        reasons.append("part 前的下划线/横线换回点号")
    return s, reasons


def _interpret(name: str) -> dict | None:
    incomplete = next((x for x in _INCOMPLETE if name.lower().endswith(x)), None)
    core = name[: -len(incomplete)] if incomplete else name
    loose, reasons = _loosen(core)
    m = _match(loose)
    if m:
        return {"kind": m[0], "base": m[1], "n": m[2], "loose": loose,
                "reasons": reasons, "incomplete": bool(incomplete)}  # fmt: skip
    if m := _PART_NOEXT.match(loose):
        return {"kind": "part-noext", "base": m.group("base"), "n": int(m.group("n")),
                "loose": loose, "reasons": [*reasons, "缺扩展名，按兄弟卷补"],
                "incomplete": bool(incomplete)}  # fmt: skip
    if m := _SPLIT_SHORT.match(loose):
        return {"kind": "split", "base": m.group("base"), "n": int(m.group("n")),
                "loose": loose, "reasons": [*reasons, "分卷编号位宽不对"],
                "incomplete": bool(incomplete)}  # fmt: skip
    return None


def _width(loose: str, kind: str) -> int:
    m = re.search(r"(?i)\.part(\d+)\.", loose) or re.search(r"\.(\d+)$", loose)
    return len(m.group(1)) if m else (3 if kind == "split" else 1)


def _canonical(kind: str, base: str, n: int, width: int, last: int) -> str:
    if kind == "part":
        stem, _, ext = base.rpartition(".")
        return f"{stem}.part{n:0{width}d}.{ext}"
    if kind == "split":
        return f"{base}.{n:0{max(width, 3)}d}"
    if kind == "old-rar":
        return f"{base}.rar" if n == 1 else f"{base}.r{n - 2:02d}"
    return f"{base}.zip" if n == last else f"{base}.z{n:02d}"  # zip-split


def plan_volume_repair(path: str | Path) -> RepairPlan | None:
    """看 target 所在目录，给分卷改名计划。没毛病或不是分卷回 None。

    干净且齐全的一套直接放行——标题里本来就有 (1) 的游戏不该被
    建议改名。位宽不一致除外：编号齐全但 unrar 找不到下一卷。
    """
    p = Path(path)
    if not p.parent.is_dir():
        return None
    siblings = [q for q in p.parent.iterdir() if q.is_file()]
    clean = check_volumes(p)
    if clean and clean.complete:
        widths = {_width(q.name, clean.kind) for q in clean.paths}
        others = [q for q in siblings if q not in clean.paths]
        # 干净那套看着齐全不代表没问题：旁边可能躺着被改名的下一卷
        # 或重复下载，编号的"齐全"只是因为缺的那卷根本没被认出来
        stray = [q for q in others if (i := _interpret(q.name))
                 and i["kind"] == clean.kind and i["base"] == clean.base]  # fmt: skip
        if len(widths) <= 1 and not stray:
            return None
    groups: dict[tuple[str, str], list[dict]] = {}
    noext: list[dict] = []
    for q in siblings:
        i = _interpret(q.name)
        if not i:
            continue
        i = {**i, "path": q}
        (noext if i["kind"] == "part-noext" else groups.setdefault((i["kind"], i["base"]), [])
         ).append(i)  # fmt: skip
    for i in noext:  # 缺扩展名的 part 卷归到同词干的 part 组，没组就自成一组先挂着
        host = [k for k in groups if k[0] == "part" and k[1].rpartition(".")[0] == i["base"]]
        if len(host) == 1:
            groups[host[0]].append({**i, "kind": "part", "base": host[0][1]})
    # split 缺第一卷、而 base 本体躺在旁边（game.7z + game.7z.002）：
    # 本体多半就是被改掉 .001 的第一卷，进计划让用户确认，不直接认
    claimed = {i["path"] for g in groups.values() for i in g}
    for (kind, base), items in groups.items():
        if (
            kind == "split"
            and 1 not in {i["n"] for i in items}
            and (q := p.parent / base).is_file()
            and q not in claimed
        ):
            items.append(
                {
                    "kind": kind,
                    "base": base,
                    "n": 1,
                    "loose": base,
                    "path": q,
                    "incomplete": False,
                    "reasons": ["缺第一卷，这个同名本体多半就是它（.001 被改掉了）"],
                }
            )
    mine = [(k, g) for k, g in groups.items() if any(i["path"] == p for i in g)]
    if not mine:
        return None
    (kind, base), items = mine[0]
    if len(items) < 2 and not items[0]["reasons"] and not items[0]["incomplete"]:
        return None  # 就一个干净的文件，不是分卷问题
    numbered = [i for i in items if i["n"] > 0]
    last = max((i["n"] for i in numbered), default=0)
    tail = [i for i in items if i["n"] == 0]  # zip-split 的 .zip 尾卷
    for i in tail:
        i["n"] = last + 1
    last = max((i["n"] for i in items), default=0)
    first = next((i for i in items if i["n"] == 1), None)
    width = (
        _width(first["loose"], kind)
        if first
        else max((_width(i["loose"], kind) for i in items), default=3)
    )
    width = max(width, len(str(last)))
    plan = RepairPlan(kind, base)
    by_n: dict[int, list[dict]] = {}
    for i in items:
        by_n.setdefault(i["n"], []).append(i)
    for n, got in sorted(by_n.items()):
        live = [i for i in got if not i["incomplete"]]
        plan.incomplete += [i["path"].name for i in got if i["incomplete"]]
        if not live:
            continue
        plan.present.append(n)
        want = _canonical(kind, base, n, width, last)
        exact = [i for i in live if i["path"].name == want]
        if exact:
            extra = [i for i in live if i not in exact]
            if extra:
                plan.conflicts.append({"volume": n, "keep": want,
                    "duplicates": [i["path"].name for i in extra],
                    "sizes": [i["path"].stat().st_size for i in [exact[0], *extra]],
                    "why": "正确名字的那卷已经在了，多出来的是重复下载，我不动它"})  # fmt: skip
            continue
        if len(live) > 1:
            plan.conflicts.append({"volume": n, "keep": None,
                "duplicates": [i["path"].name for i in live],
                "sizes": [i["path"].stat().st_size for i in live],
                "why": "同一卷有两个候选且都不是正确名字，哪份是真的我分不出来"})  # fmt: skip
            continue
        i = live[0]
        reasons = list(i["reasons"])
        if not reasons:
            reasons.append("编号位宽和第一卷不一致，后端按第一卷的位宽找不到它")
        if (p.parent / want).exists():
            plan.conflicts.append({"volume": n, "keep": None, "duplicates": [i["path"].name],
                "why": f"目标名 {want} 已被别的东���占着"})  # fmt: skip
            continue
        plan.renames.append({"from": i["path"].name, "to": want, "volume": n, "reasons": reasons})
    plan.missing = [n for n in range(1, last + 1) if n not in plan.present]
    if kind == "zip-split" and not tail and last:
        plan.missing.append(last + 1)
    return plan if plan.needed or plan.missing else None


def apply_volume_repair(directory: str | Path, renames: list[dict]) -> list[dict]:
    """执行一份已确认的改名计划。两阶段改名（先全挪到临时名），
    免得 A→B、B→C 这种链在半路撞上；任何一步失败就把改过的挪回去。
    绝不覆盖已有文件——目标被占着说明磁盘在计划之后变过，整份拒绝。
    """
    import uuid

    root = Path(directory)
    pairs = []
    for r in renames:
        src, dst = root / Path(r["from"]).name, root / Path(r["to"]).name
        if not src.is_file():
            raise FileNotFoundError(f"计划里的源文件不在了: {src.name}")
        if dst.exists():
            raise FileExistsError(f"目标名已被占用，磁盘在计划之后变过: {dst.name}")
        pairs.append((src, dst))
    staged: list[tuple[Path, Path, Path]] = []
    try:
        for src, dst in pairs:
            tmp = root / f".gg-repair-{uuid.uuid4().hex[:8]}"
            src.rename(tmp)
            staged.append((src, tmp, dst))
        for _src, tmp, dst in staged:
            tmp.rename(dst)
    except OSError:
        for src, tmp, dst in staged:  # 尽力挪回去，别留一地临时名
            here = dst if dst.exists() else tmp
            if here.exists() and not src.exists():
                here.rename(src)
        raise
    return [{"from": s.name, "to": d.name} for s, d in pairs]
