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
