"""逐卷校验列表比对：粘贴发布页的 MD5/SHA 列表，点名坏卷/缺卷/多余卷。

没有校验列表时本模块什么都不宣称——后端报错只能点名包内文件，
点不到卷（见 issue #39 判定表），硬猜只会让用户白重下几十 GB。
有列表时逐卷流式算哈希（1 MiB 一块，不全载内存），只点名对不上的
那几卷：坏的、缺的、列表外多出来的分别列，不静默、不合并成
「整包重下」。

解析认发布页常见形态，容错但不乱猜：

- ``hash  filename`` / ``hash *filename``（GNU coreutils，星号是二进制标记）
- ``filename  hash`` / ``filename: hash`` / ``filename = hash``
- ``MD5 (filename) = hash``（BSD）、``SHA256(filename)=hash``
- ``filename MD5: hash SHA256: hash``（一卷给两个算法，都验）
- 纯 hash 一行一个，按卷序对位；条数与本地卷数对不上时不硬对位
  （中间缺一卷会把后面全错位成「坏卷」），只报无法区分缺/坏/多
- 大小写 hash、全角空格、中文文件名、引号包裹、Markdown 表格/列表

认不出的行进 ``unparsed_lines`` 原样回报，不猜它想说什么。同一文件
同一算法给出两个不同 hash 是冲突，报 ``ambiguous`` 不挑一个信。

路径限定：条目里的文件名只取 basename，在锚点文件所在目录内找；
带 ``../`` 或绝对路径也只落到同目录同名文件。符号链接一律拒绝
跟随（打开时带 O_NOFOLLOW，防检查后被换成链接的竞态），哪怕它
指向区内——与侧车 zone_path 的口径一致。
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from gg_agent.m2_extractor.volumes import _match as _volume_match

_ALGOS = {32: "md5", 40: "sha1", 64: "sha256"}
_LABEL_ALGO = {"md5": "md5", "sha1": "sha1", "sha-1": "sha1",
               "sha256": "sha256", "sha-256": "sha256"}  # fmt: skip
_HASH = r"[0-9a-fA-F]{32}(?:[0-9a-fA-F]{8}(?:[0-9a-fA-F]{24})?)?"
_LABEL = r"(?:MD5|SHA-?1|SHA-?256)"
_SEP = r"(?:\s+|\s*[:=：|]\s*|\s*[-—]\s+)"
_MAX_TEXT = 1_000_000
_MAX_ENTRIES = 10_000
_CHUNK = 1 << 20

_BSD = re.compile(rf"^({_LABEL})\s*\(\s*(.+?)\s*\)\s*[=:：]\s*({_HASH})$", re.I)
_LABELLED_PURE = re.compile(
    rf"^(?:({_LABEL})(?:值|校验值|校验)?|校验值|哈希值)\s*[=:：]?\s*({_HASH})$", re.I
)
_LABELLED_NAMED = re.compile(
    rf"^({_LABEL})(?:值)?\s*[=:：]\s*({_HASH})(?:{_SEP}\*?\s*(.+))?$", re.I
)
_HASH_FIRST = re.compile(rf"^({_HASH})(?:{_SEP}\*?\s*(.+))?$")
_NAME_FIRST = re.compile(rf"^(.+?){_SEP}(?:({_LABEL})(?:值)?\s*[=:：]?\s*)?({_HASH})$", re.I)
_MULTI_LABEL = re.compile(rf"({_LABEL})(?:值)?\s*[=:：]\s*({_HASH})(?![0-9a-fA-F])", re.I)
_HEXISH = re.compile(r"[0-9a-fA-F]{16,}")
_BULLET = re.compile(r"^(?:[-*•·]\s+|\d{1,3}[.)、]\s*)")
_NAME_LABEL = re.compile(r"^(?:文件名|文件|名称)\s*[=:：]\s*")
_BRACKET_LABEL = re.compile(rf"^[【\[(（]\s*({_LABEL})\s*[】\])）]\s*[=:：]?\s*", re.I)
_CN_IS = re.compile(rf"^(.+?)(?:的)?\s*({_LABEL})(?:值)?\s*(?:是|为)\s*({_HASH})$", re.I)
_SIZE_TAIL = re.compile(r"\s*[\(（]\s*[\d,.]+\s*(?:[KMGT]i?B|字节)?\s*[\)）]$", re.I)
_NUM_TAIL = re.compile(rf"^(.+?{_HASH})\s+\d[\d,]*\s*(?:字节|bytes?)?$", re.I)


@dataclass
class HashEntry:
    name: str | None  # None = 纯 hash，按卷序对位
    algorithm: str
    expected: str  # 小写
    line: int


@dataclass
class ParseResult:
    entries: list[HashEntry] = field(default_factory=list)
    unparsed: list[dict] = field(default_factory=list)  # {line, text}
    issues: list[str] = field(default_factory=list)


def _clean_name(raw: str) -> str | None:
    """条目里的文件名收成同目录 basename；收不出来回 None（不猜）。"""
    s = raw.strip().strip("`").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'“”‘’「」『』":
        s = s[1:-1].strip()
    if len(s) >= 2 and s[0] == "(" and s[-1] == ")":
        s = s[1:-1].strip()
    s = _NAME_LABEL.sub("", s)
    s = _SIZE_TAIL.sub("", s).strip()  # 发布页常在文件名后挂 (1.2 GB)
    # 发布页的路径只认最后一段：../、盘符、子目录都不许把查找带出锚点目录
    s = s.replace("\\", "/").rstrip("/")
    s = s.rsplit("/", 1)[-1].strip()
    if not s or s in (".", "..") or "\x00" in s:
        return None
    return s


def _entry(out: ParseResult, name: str | None, label: str | None, digest: str, line: int) -> bool:
    algo = _ALGOS.get(len(digest))
    if algo is None:
        return False
    if label and _LABEL_ALGO[label.lower()] != algo:
        out.issues.append(
            f"第 {line} 行标的是 {label.upper()}，hash 长度却是 {algo.upper()} 的，没采信这一行"
        )
        return False
    cleaned = _clean_name(name) if name is not None else None
    if name is not None and cleaned is None:
        out.issues.append(f"第 {line} 行的文件名收不出来，没采信这一行")
        return False
    out.entries.append(HashEntry(cleaned, algo, digest.lower(), line))
    return True


def _parse_line(out: ParseResult, raw: str, line: int) -> None:
    s = raw.replace("\u3000", " ").replace("\xa0", " ").strip()
    if not s or s.startswith(("#", ";", "//")):
        return
    if s.startswith("|") and s.endswith("|"):  # Markdown 表格行
        cells = [c.strip().strip("`") for c in s.strip("|").split("|")]
        hashes = [c for c in cells if re.fullmatch(_HASH, c)]
        names = [c for c in cells if c and c not in hashes
                 and not re.fullmatch(_LABEL, c, re.I)
                 and not re.fullmatch(r"[-: ]+", c)]  # fmt: skip
        if len(hashes) == 1 and len(names) == 1 and _entry(out, names[0], None, hashes[0], line):
            return
        if all(
            re.fullmatch(r"[-: ]+", c)
            or re.fullmatch(_LABEL, c, re.I)
            or c in ("文件名", "文件", "名称", "校验值", "哈希")
            for c in cells
            if c
        ):
            return  # 表头/分隔行，不是数据
        out.unparsed.append({"line": line, "text": raw.strip()[:200]})
        return
    s = _BULLET.sub("", s, count=1)
    s = _BRACKET_LABEL.sub(r"\1: ", s, count=1)  # 【MD5】hash name
    if m := _NUM_TAIL.match(s):  # name hash 1234567（尾巴是字节数）
        s = m.group(1)
    # 一行两个带标签的 hash：filename MD5: … SHA256: …
    labelled = list(_MULTI_LABEL.finditer(s))
    if len(labelled) >= 2:
        name = s[: labelled[0].start()].strip(" \t:=：|-—")
        ok = bool(name) and all(_entry(out, name, m.group(1), m.group(2), line) for m in labelled)
        if ok:
            return
        out.entries = [e for e in out.entries if e.line != line]
        out.unparsed.append({"line": line, "text": raw.strip()[:200]})
        return
    if m := _CN_IS.match(s):
        if _entry(out, m.group(1), m.group(2), m.group(3), line):
            return
    elif m := _BSD.match(s):
        if _entry(out, m.group(2), m.group(1), m.group(3), line):
            return
    elif m := _LABELLED_PURE.match(s):
        if _entry(out, None, m.group(1), m.group(2), line):
            return
    elif m := _LABELLED_NAMED.match(s):
        if _entry(out, m.group(3), m.group(1), m.group(2), line):
            return
    elif m := _HASH_FIRST.match(s):
        if _entry(out, m.group(2), None, m.group(1), line):
            return
    elif m := _NAME_FIRST.match(s):
        name = m.group(1).strip()
        # 名字那截本身是算法标签或纯 hash 的，是上面几种形态没对上，不硬拆
        if (
            not re.fullmatch(_LABEL, name, re.I)
            and not re.fullmatch(_HASH, name)
            and _entry(out, name, m.group(2), m.group(3), line)
        ):
            return
    # 只有标题/说明、没有 hash 的行不算「认不出」——发布页文案本来就多；
    # 带一长串十六进制却对不上形态的才回报，那多半是用户贴的校验值
    if _HEXISH.search(s):
        out.unparsed.append({"line": line, "text": raw.strip()[:200]})


def parse_checklist(text: str) -> ParseResult:
    """解析粘贴的校验列表。超限直接报 issue，不截断了还假装验全。"""
    out = ParseResult()
    if not isinstance(text, str) or not text.strip():
        return out
    if len(text) > _MAX_TEXT:
        out.issues.append(f"校验列表太长（{len(text)} 字符，上限 {_MAX_TEXT}），没有解析")
        return out
    for i, raw in enumerate(text.splitlines(), 1):
        _parse_line(out, raw, i)
        if len(out.entries) > _MAX_ENTRIES:
            out.issues.append(f"校验条目超过 {_MAX_ENTRIES} 条，没有继续解析")
            out.entries = out.entries[:_MAX_ENTRIES]
            break
    return out


def _hash_file(path: Path, algos: set[str], on_bytes=None) -> tuple[dict, int]:
    """流式算哈希，一遍读算全部算法。回 (algo->hexdigest, 字节数)。

    符号链接拒绝跟随：lstat 先看，打开带 O_NOFOLLOW 防竞态换链，
    fstat 确认是普通文件。读的过程中文件变了（大小/mtime）抛
    ValueError——那份哈希对不上任何一个版本，不能拿来定罪。
    """
    if path.is_symlink():
        raise PermissionError(f"{path.name} 是符号链接，拒绝跟随")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise ValueError(f"{path.name} 不是普通文件")
        hashers = {}
        for algo in algos:
            try:
                hashers[algo] = hashlib.new(algo, usedforsecurity=False)
            except TypeError:  # 老 Python 的 hashlib.new 不认这个参数
                hashers[algo] = hashlib.new(algo)
        total = 0
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            while chunk := fh.read(_CHUNK):
                for h in hashers.values():
                    h.update(chunk)
                total += len(chunk)
                if on_bytes:
                    on_bytes(len(chunk))
        after = path.lstat()
        if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
            raise ValueError(f"{path.name} 在校验途中被改动，这次结果作废，重跑一次")
        return {a: h.hexdigest() for a, h in hashers.items()}, total
    finally:
        if fd >= 0:
            os.close(fd)


def _volume_no(name: str, tail_no: int) -> int | None:
    m = _volume_match(name)
    if not m:
        return None
    return tail_no if m[2] == 0 else m[2]  # zip 原生分卷的 .zip 尾卷


def _siblings(directory: Path) -> list[Path]:
    try:
        return sorted((p for p in directory.iterdir()), key=lambda p: p.name)
    except OSError:
        return []


def _volume_set(anchor: Path, named: list[HashEntry]) -> tuple[str, str] | None:
    """这套分卷的 (kind, base)：锚点优先，锚点不是分卷名时看列表里
    出现最多的那套。定不出来回 None，多余卷就不报——没把握不点名。"""
    if m := _volume_match(anchor.name):
        return m[0], m[1]
    kinds = Counter((m[0], m[1]) for e in named if e.name and (m := _volume_match(e.name)))
    return kinds.most_common(1)[0][0] if kinds else None


def _local_volumes(directory: Path, identity: tuple[str, str] | None) -> list[Path]:
    if not identity:
        return []
    out = []
    for p in _siblings(directory):
        m = _volume_match(p.name)
        if m and (m[0], m[1]) == identity:
            out.append(p)
    tail = max((m[2] for p in out if (m := _volume_match(p.name))), default=0)
    return sorted(out, key=lambda p: (_volume_no(p.name, tail + 1) or 0, p.name))


def verify_checklist(anchor: str | Path, text: str, on_progress=None) -> dict:
    """拿校验列表逐卷比对锚点所在目录。结果结构化，诊断在 diagnosis 里。

    anchor 可以是任意一卷（缺的那卷也可以当锚点，目录在就行）。
    on_progress(done_bytes, total_bytes, current_name) 给任务进度用。
    """
    from gg_agent.m2_extractor import diagnose as diag

    anchor = Path(anchor)
    directory = anchor.parent
    parsed = parse_checklist(text)
    report: dict = {
        "status": "no_checklist",
        "entries": [],
        "ok": [],
        "bad_volumes": [],
        "missing": [],
        "extra": [],
        "ambiguous": [],
        "unparsed_lines": parsed.unparsed,
        "issues": parsed.issues,
    }
    if not parsed.entries:
        report["diagnosis"] = diag.volume_hash_diagnosis(report).as_dict()
        return report

    named = [e for e in parsed.entries if e.name is not None]
    pure = [e for e in parsed.entries if e.name is None]
    identity = _volume_set(anchor, named)
    local_volumes = _local_volumes(directory, identity)
    tail_no = (
        max(
            [m[2] for p in local_volumes if (m := _volume_match(p.name))]
            + [m[2] for e in named if e.name and (m := _volume_match(e.name))],
            default=0,
        )
        + 1
    )

    # 本地文件名索引：精确名优先，其次大小写/NFC 归一后唯一命中
    # （Windows 上大小写不敏感、macOS 上 NFC/NFD 混着，发布页名字
    # 和本地差一口气不该报缺卷；归一后撞车两份的就不猜）
    by_exact = {p.name: p for p in _siblings(directory)}
    by_fold: dict[str, list[Path]] = {}
    for p in by_exact.values():
        by_fold.setdefault(unicodedata.normalize("NFC", p.name).casefold(), []).append(p)

    def locate(name: str) -> tuple[Path | None, str | None]:
        if name in by_exact:
            return by_exact[name], None
        hits = by_fold.get(unicodedata.normalize("NFC", name).casefold(), [])
        if len(hits) == 1:
            return hits[0], f"本地文件名是 {hits[0].name}，与列表里的写法差大小写/归一化"
        if len(hits) > 1:
            return None, "ambiguous"
        return None, None

    # 同名同算法冲突：两个不同 hash 都不信；完全重复的只留一条
    seen: dict[tuple, HashEntry] = {}
    conflicts: set[tuple] = set()
    work: list[HashEntry] = []
    for e in named:
        key = (unicodedata.normalize("NFC", e.name or "").casefold(), e.algorithm)
        if key in seen:
            if seen[key].expected != e.expected:
                conflicts.add(key)
            continue
        seen[key] = e
        work.append(e)

    # 纯 hash 对位：与具名混贴时不知道纯的那几条对应哪几卷，不猜；
    # 纯贴时条数必须与本地卷数相等才按卷序对位
    pure_ambiguous: list[HashEntry] = []
    if pure and named:
        pure_ambiguous = pure
        report["issues"].append(
            "列表里具名条目和纯 hash 混在一起，纯 hash 对应哪几卷我分不出来，没拿它们定罪"
        )
    elif pure:
        candidates = local_volumes or ([anchor] if anchor.name in by_exact else [])
        # 同一卷号两份文件（part1 与 part01 并存）时卷序本身就含糊
        numbers = [_volume_no(p.name, tail_no) for p in candidates]
        if len(pure) == len(candidates) and len(set(numbers)) == len(numbers):
            work = [
                HashEntry(p.name, e.algorithm, e.expected, e.line)
                for e, p in zip(pure, candidates, strict=True)
            ]
        else:
            pure_ambiguous = pure
            report["issues"].append(
                f"纯 hash 有 {len(pure)} 条，本地这套卷有 {len(candidates)} 份，"
                "条数对不上时按序对位会把缺卷后面的全错报成坏卷，"
                "所以只报对不上、不断言哪卷坏/缺/多——贴带文件名的列表就能点名"
            )
    for e in pure_ambiguous:
        report["ambiguous"].append(
            {"name": None, "algorithm": e.algorithm, "expected": e.expected, "line": e.line}
        )

    # 先把要算的文件和算法攒齐：同一文件多个算法一遍读算完，
    # 总字节数也先知道，进度才报得准
    rows: list[dict] = []
    to_hash: dict[Path, set[str]] = {}
    for e in work:
        row = {
            "name": e.name,
            "local_name": None,
            "volume": _volume_no(e.name or "", tail_no),
            "algorithm": e.algorithm,
            "expected": e.expected,
            "actual": None,
            "status": "missing",
            "size": None,
            "note": None,
            "line": e.line,
        }
        key = (unicodedata.normalize("NFC", e.name or "").casefold(), e.algorithm)
        if key in conflicts:
            row["status"] = "ambiguous"
            row["note"] = "列表里同一文件同一算法给了两个不同的 hash，哪个是真的分不出来"
            report["ambiguous"].append(
                {"name": e.name, "algorithm": e.algorithm, "expected": e.expected, "line": e.line}
            )
            rows.append(row)
            continue
        path, note = locate(e.name or "")
        if note == "ambiguous":
            row["status"] = "ambiguous"
            row["note"] = "本地有多个仅大小写/归一化不同的同名文件，对应哪份分不出来"
            report["ambiguous"].append(
                {"name": e.name, "algorithm": e.algorithm, "expected": e.expected, "line": e.line}
            )
        elif path is None:
            row["status"] = "missing"
        elif path.is_symlink():
            row["status"] = "symlink_refused"
            row["local_name"] = path.name
            row["note"] = "是符号链接，拒绝跟随——把真文件放进这个目录再验"
        elif not path.is_file():
            row["status"] = "not_a_file"
            row["local_name"] = path.name
            row["note"] = "同名的是目录或特殊文件，不是卷文件"
        else:
            row["local_name"] = path.name
            row["note"] = note
            row["size"] = path.lstat().st_size
            row["status"] = "pending"
            to_hash.setdefault(path, set()).add(e.algorithm)
        rows.append(row)

    total_bytes = sum(p.lstat().st_size for p in to_hash)
    done_bytes = 0
    digests: dict[Path, dict] = {}
    hash_errors: dict[Path, str] = {}
    for path, algos in to_hash.items():

        def _tick(n: int, _name: str = path.name) -> None:
            nonlocal done_bytes
            done_bytes += n
            if on_progress:
                on_progress(done_bytes, total_bytes, _name)

        try:
            digests[path], _ = _hash_file(path, algos, _tick)
        except (OSError, ValueError) as exc:
            hash_errors[path] = str(exc)

    for row in rows:
        if row["status"] != "pending":
            continue
        path = by_exact[row["local_name"]]
        if path in hash_errors:
            row["status"] = "unreadable"
            row["note"] = hash_errors[path]
            continue
        row["actual"] = digests[path][row["algorithm"]]
        row["status"] = "ok" if row["actual"] == row["expected"] else "mismatch"

    # 多余：这套分卷在本地有、列表里没提到的。具名模式按名字对，
    # 纯 hash 对位成功时卷数相等、没有多余；对位失败已在 ambiguous 里说清
    if named:
        listed = {unicodedata.normalize("NFC", e.name or "").casefold() for e in named}
        for p in local_volumes:
            if unicodedata.normalize("NFC", p.name).casefold() not in listed:
                report["extra"].append(
                    {
                        "name": p.name,
                        "volume": _volume_no(p.name, tail_no),
                        "size": p.lstat().st_size if not p.is_symlink() else None,
                        "symlink": p.is_symlink(),
                    }  # fmt: skip
                )

    report["entries"] = rows
    report["ok"] = sorted({r["local_name"] or r["name"] for r in rows if r["status"] == "ok"})
    report["bad_volumes"] = sorted(
        {r["local_name"] or r["name"] for r in rows if r["status"] == "mismatch"}
    )
    report["missing"] = sorted({r["name"] for r in rows if r["status"] == "missing"})
    problems = (
        report["bad_volumes"] or report["missing"] or report["extra"]
        or report["ambiguous"]
        or any(r["status"] in ("symlink_refused", "not_a_file", "unreadable") for r in rows)
    )  # fmt: skip
    report["status"] = "problems" if problems else "ok"
    report["diagnosis"] = diag.volume_hash_diagnosis(report).as_dict()
    return report
