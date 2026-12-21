"""Windows 路径规则映射：在 Linux 上就把名字修成 Windows 能落的样子。

游戏包里的名字经常带 Windows 不收的字符——日文标题里的冒号问号、
Linux 上打包留下的尾部空格、``CON.txt`` 这种保留名、深目录加长名
超过 260 字符。以前这些名字原样交给后端：Linux 上解得好好的，
Windows 上要么整个任务在半路抛 OSError，要么被 7-Zip 悄悄改名，
计划里说的和盘上的对不上。

这里在计划阶段就把每个条目映射成确定性的安全名，并报清改了什么、
为什么改。映射原则：

- 非法字符换成全角同形字（``:`` → ``：``），标题还读得出来，
  比一律换下划线强；控制字符没同形字，换下划线。
- 保留名（CON/PRN/AUX/NUL/COM1-9/LPT1-9，含带扩展名和上标数字
  的写法）在词干后加下划线。尾部空格点换全角/下划线。
- 超长按 UTF-16 码元算（Windows 的计数方式，emoji 算 2），截词干
  保扩展名，尾巴带原名哈希，免得两个长名截完撞成一个。
- 撞名按大小写不敏感判定：``A.txt`` 和 ``a.txt`` 在 Linux 是两个
  文件，在 Windows 是同一个。后来的加哈希后缀。
- 映射是幂等的：已经安全的名原样回来。调度器对后端产物还会再
  映射一遍（外部工具不吃我们的名字表），幂等让两遍结果一致。

路径穿越不在这里管。``..`` 和绝对路径是安全门的事，必须拒绝；
这里只处理"合法但 Windows 不收"的名字，顺序是先过安全门再映射。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

# MAX_PATH 260 含结尾 NUL，实际可用 259。Windows 10+ 的长路径要
# 系统开关加 manifest 双开才有，游戏本体自己多半也不支持，所以
# 按 259 守，不赌用户机器开了开关。
MAX_PATH = 259
MAX_SEGMENT = 255

_FULLWIDTH = {
    "<": "＜", ">": "＞", ":": "：", '"': "＂",
    "|": "｜", "?": "？", "*": "＊",
}  # fmt: skip
_RESERVED = re.compile(r"(?i)^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])$")


def _units(text: str) -> int:
    """UTF-16 码元数，Windows 数路径长度的方式。"""
    return sum(2 if ord(c) > 0xFFFF else 1 for c in text)


def _clip(text: str, units: int) -> str:
    out, used = [], 0
    for c in text:
        w = 2 if ord(c) > 0xFFFF else 1
        if used + w > units:
            break
        out.append(c)
        used += w
    return "".join(out)


def _tag(original: str) -> str:
    return "~" + hashlib.sha256(original.encode("utf-8", "surrogatepass")).hexdigest()[:8]


def _split_ext(segment: str) -> tuple[str, str]:
    stem, dot, ext = segment.rpartition(".")
    # ".gitignore" 的点在开头、"a.verylongext..." 的扩展名长得不像
    # 扩展名，这两种都整段当词干
    if not stem or not dot or _units(ext) > 16:
        return segment, ""
    return stem, "." + ext


def _fix_segment(segment: str, reasons: list[str]) -> str:
    out = []
    for c in segment:
        if c in _FULLWIDTH:
            out.append(_FULLWIDTH[c])
            reasons.append(f"非法字符 {c!r} 换全角")
        elif ord(c) < 0x20 or ord(c) == 0x7F:
            out.append("_")
            reasons.append("控制字符换下划线")
        else:
            out.append(c)
    s = "".join(out)
    # 尾部空格点 Windows 会静默吞掉，吞完可能和别的文件撞名，
    # 所以显式换掉而不是删掉
    trimmed = s.rstrip(" .")
    if trimmed != s:
        reasons.append("尾部空格/点换成可见字符")
        s = trimmed + "".join("．" if c == "." else "_" for c in s[len(trimmed) :])
    if not s:
        reasons.append("空名补占位")
        s = "_"
    stem, ext = _split_ext(s)
    if _RESERVED.match(stem) or _RESERVED.match(s):
        reasons.append(f"{stem} 是 Windows 保留名")
        s = f"{stem}_{ext}"
    return s


def _shorten(segment: str, units: int, original: str) -> str:
    stem, ext = _split_ext(segment)
    tag = _tag(original)
    keep = units - _units(tag) - _units(ext)
    if keep < 1:  # 扩展名都放不下就连扩展名一起丢，哈希保唯一
        return _clip(segment, max(1, units - _units(tag))) + tag
    return _clip(stem, keep).rstrip(" .") + tag + ext


@dataclass
class NamePlan:
    """一个包的全部名字映射。mapping 是原名→安全相对路径（正斜杠）。"""

    mapping: dict[str, str] = field(default_factory=dict)
    changes: list[dict] = field(default_factory=list)  # 只列改过的

    def apply(self, name: str) -> str:
        return self.mapping.get(name, name)


def plan_names(names: list[str], dest: str = "", *, max_path: int = MAX_PATH) -> NamePlan:
    """给条目名算安全映射。dest 是目标目录的绝对路径字符串，长度
    预算要把它算进去——同一个包解到 ``D:\\g`` 没事，解到深目录就超。

    目录段在多个条目间共享映射：同个原目录名必须映射成同个安全名，
    不然一个目录会被拆成两个。撞名只在同一父目录内判。
    """
    plan = NamePlan()
    prefix = len(dest.replace("/", "\\").rstrip("\\")) + 1 if dest else 0
    # 节点以原路径前缀为键：同个目录在多少个条目里出现都是一个节点，
    # 后面因总长削短时全包一起削，不会把一个目录拆成两个
    nodes: dict[tuple[str, ...], str] = {}
    node_reasons: dict[tuple[str, ...], list[str]] = {}
    taken: dict[tuple[str, ...], dict[str, tuple[str, ...]]] = {}
    entries: list[tuple[str, bool, list[tuple[str, ...]]]] = []
    for name in dict.fromkeys(names):
        is_dir = name.endswith(("/", "\\"))
        parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
        keys = []
        for i, part in enumerate(parts):
            key = tuple(parts[: i + 1])
            keys.append(key)
            if key in nodes:
                continue
            reasons: list[str] = []
            seg = _fix_segment(part, reasons)
            if _units(seg) > MAX_SEGMENT:
                seg = _shorten(seg, MAX_SEGMENT, part)
                reasons.append(f"单段超 {MAX_SEGMENT} 码元，截断加哈希")
            here = taken.setdefault(key[:-1], {})
            if seg.lower() in here and here[seg.lower()] != key:
                stem, ext = _split_ext(seg)
                seg = stem + _tag("/".join(key)) + ext
                if _units(seg) > MAX_SEGMENT:
                    seg = _shorten(seg, MAX_SEGMENT, part)
                reasons.append("和同目录条目撞名（Windows 不分大小写），加哈希")
            here[seg.lower()] = key
            nodes[key], node_reasons[key] = seg, reasons
        entries.append((name, is_dir, keys))

    def total(keys: list[tuple[str, ...]]) -> int:
        return prefix + sum(_units(nodes[k]) for k in keys) + max(0, len(keys) - 1)

    # 总长超了就削最长的目录段，文件名最后动——目录名削短只是难看，
    # 文件名削短可能让游戏找不到它的数据文件
    for _ in range(len(nodes) + len(entries) + 1):
        over = [(total(k) - max_path, k) for _n, _d, k in entries if k and total(k) > max_path]
        if not over:
            break
        excess, keys = max(over, key=lambda t: t[0])
        dirs = [k for k in keys[:-1] if _units(nodes[k]) > 12]
        key = max(dirs, key=lambda k: _units(nodes[k]), default=keys[-1])
        keep = max(12, _units(nodes[key]) - excess)
        if keep >= _units(nodes[key]):
            break  # 削到下限了，剩下的是 dest 太深，诊断会说
        nodes[key] = _shorten(nodes[key], keep, key[-1])
        node_reasons[key].append(f"全路径超 {max_path} 码元，缩短加哈希")

    for name, is_dir, keys in entries:
        mapped = "/".join(nodes[k] for k in keys) + ("/" if is_dir and keys else "")
        plan.mapping[name] = mapped
        reasons = [r for k in keys for r in node_reasons[k]]
        if keys and total(keys) > max_path:
            reasons.append(f"削到下限仍有 {total(keys)} 码元，目标目录太深")
        if mapped != name or reasons:
            plan.changes.append({"from": name, "to": mapped, "reasons": sorted(set(reasons))})
    return plan


def windows_violations(name: str, dest: str = "", *, max_path: int = MAX_PATH) -> list[str]:
    """只检不修：这个名字在 Windows 上哪里不合法。测试和诊断用。"""
    out = []
    parts = [p for p in name.replace("\\", "/").split("/") if p]
    for p in parts:
        if any(c in _FULLWIDTH or ord(c) < 0x20 for c in p):
            out.append(f"{p!r} 含非法字符")
        if p != p.rstrip(" .") and p not in (".", ".."):
            out.append(f"{p!r} 尾部有空格或点")
        stem, _ext = _split_ext(p)
        if _RESERVED.match(stem):
            out.append(f"{p!r} 是保留名")
        if _units(p) > MAX_SEGMENT:
            out.append(f"{p!r} 单段超长")
    prefix = len(dest.replace("/", "\\").rstrip("\\")) + 1 if dest else 0
    if prefix + sum(_units(p) for p in parts) + max(0, len(parts) - 1) > max_path:
        out.append("全路径超长")
    return out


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
