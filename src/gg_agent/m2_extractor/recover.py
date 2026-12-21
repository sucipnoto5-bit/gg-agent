"""损坏包救援：能救多少救多少，救不回的列清单。

正常后端是全有全无的——一个条目 CRC 对不上，整个任务失败。但下坏了
尾巴的 zip 里前面几十个文件通常完好，用户真正想要的是"先把能用的
给我，告诉我哪几个得重下"。救援就是这个降级，而且只在调用方明确
要求时跑（``recover=True``），因为残缺的游戏和完整的游戏不该长得
一样：残文件带 ``.partial`` / ``.corrupt`` 后缀，报告逐文件列状态。

三条路，按包的坏法分：

- **zip 中央目录还在**（中途字节翻转）：逐条目解，坏的那条单独
  标记，其余照常。标准库的 CRC 校验还在，"完好"是验过的完好。
- **zip 尾部截断**（中央目录没了，最常见的没下完）：顺序扫本地
  文件头。长度写在头里的直接切数据；流式写的（数据描述符）靠
  zlib 自己知道流在哪儿结束。截在半个文件中间时，那个文件能
  解出多少给多少，标 partial；它后面的文件连名字都不知道，
  报告里 ``tail_unknown`` 明说，不编清单。
- **rar/7z**：让官方工具自己尽力（unrar ``-kb`` 留残文件，7z
  本来就逐文件报错继续），再拿清单对产物。7z 尾部截断救不回——
  它的头在文件尾，头没了工具连包都打不开（26.06 实测），这条
  如实报，不假装试过很多办法。

安全门在救援时不放松：路径穿越的条目跳过并记名，字节预算按实际
写出量累计（截断包的清单大小信不得），加密条目没密码不碰。
"""

from __future__ import annotations

import binascii
import bz2
import struct
import zipfile
import zlib
from pathlib import Path

from gg_agent.core.safety import SafetyError, validate_archive_entries
from gg_agent.m2_extractor.volumes import open_archive_stream
from gg_agent.m2_extractor.winpaths import fix_name, guess_encoding, plan_names

_LFH = b"PK\x03\x04"
_CHUNK = 1 << 20


def _report(files: list[dict], *, tail_unknown: bool = False, note: str = "") -> dict:
    by = {s: [f for f in files if f["status"] == s]
          for s in ("ok", "partial", "corrupt", "lost", "blocked")}  # fmt: skip
    return {
        "recovered": by["ok"], "partial": by["partial"], "corrupt": by["corrupt"],
        "lost": by["lost"], "blocked": by["blocked"],
        "tail_unknown": tail_unknown, "note": note,
        "summary": (
            f"救回 {len(by['ok'])} 个完好文件"
            + (f"，{len(by['partial'])} 个只有前半截（.partial）" if by["partial"] else "")
            + (f"，{len(by['corrupt'])} 个校验对不上（.corrupt）" if by["corrupt"] else "")
            + (f"，{len(by['lost'])} 个救不回" if by["lost"] else "")
            + ("；包的尾巴没了，后面原本还有什么不知道" if tail_unknown else "")
        ),
    }  # fmt: skip


def _entry(name, status, size=0, expected=0, why="", stored_as=None):
    out = {"name": name, "status": status, "size": size, "expected": expected, "why": why}
    if stored_as and stored_as != name:
        out["stored_as"] = stored_as
    return out


def _blocked(name: str, size: int, budget: int) -> str | None:
    try:
        validate_archive_entries([(name, 0, False)], max_total_bytes=budget)
    except SafetyError as e:
        return str(e)
    return None


def _land(dest: Path, rel: str, status: str) -> tuple[Path, str]:
    """残文件带后缀落盘，免得游戏拿半个数据文件当真的读。"""
    if status in ("partial", "corrupt"):
        rel = f"{rel}.{status}"
    target = dest / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    return target, rel


# -- zip --------------------------------------------------------------------


def recover_zip(archive, det, dest: Path, password, budget: int, dest_label: str = "") -> dict:
    dest.mkdir(parents=True, exist_ok=True)
    try:
        with open_archive_stream(archive, det.offset if det else 0) as stream, \
                zipfile.ZipFile(stream) as z:  # fmt: skip
            return _zip_by_central(z, dest, password, budget, dest_label)
    except (zipfile.BadZipFile, OSError, EOFError, struct.error):
        pass  # 中央目录读不了，落到本地头扫描
    with open_archive_stream(archive, det.offset if det else 0) as stream:
        return _zip_by_local(stream, dest, password, budget, dest_label)


def _zip_by_central(z, dest, password, budget, dest_label) -> dict:
    infos = [i for i in z.infolist() if not i.is_dir()]
    enc = guess_encoding([i.filename for i in infos])
    names = [fix_name(i.filename, enc) for i in infos]
    plan = plan_names(names, dest_label)
    files, spent = [], 0
    for info, name in zip(infos, names, strict=True):
        if why := _blocked(name, info.file_size, budget):
            files.append(_entry(name, "blocked", expected=info.file_size, why=why))
            continue
        if info.flag_bits & 1 and not password:
            files.append(_entry(name, "lost", expected=info.file_size, why="加密条目，没密码"))
            continue
        rel = plan.apply(name)
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        got, error = 0, ""
        try:
            with z.open(info, pwd=password.encode() if password else None) as src, \
                    open(target, "wb") as out:  # fmt: skip
                while chunk := src.read(_CHUNK):
                    got += len(chunk)
                    if spent + got > budget:
                        raise SafetyError("救援写出量超预算，停在这儿")
                    out.write(chunk)
        except SafetyError:
            raise
        except Exception as e:  # CRC 对不上、流坏了、方法不支持——都只坏这一条
            error = f"{type(e).__name__}: {e}"
            if got < info.file_size and not info.flag_bits & 1:
                # 标准库 CRC 对不上时整块数据都不吐出来。救援要的
                # 恰恰是那份坏数据本身，绕过它直接读本地记录
                got, raw_error = _raw_entry(z.fp, info, target, max(0, budget - spent))
                error = error or raw_error
        spent += got
        if not error and got == info.file_size:
            files.append(_entry(name, "ok", got, info.file_size, stored_as=rel))
        elif got:
            status = "partial" if got < info.file_size else "corrupt"
            landed, rel2 = _land(dest, rel, status)
            target.replace(landed)
            files.append(_entry(name, status, got, info.file_size, error, rel2))
        else:
            if target.exists():
                target.replace(dest.parent / f".gg-empty-{len(files)}")  # 空壳不冒充文件
            files.append(_entry(name, "lost", 0, info.file_size, error or "一条都读不出来"))
    return _report(files, note="中央目录还在，清单是全的；完好指 CRC 验过")


def _raw_entry(fh, info, target, cap) -> tuple[int, str]:
    fh.seek(info.header_offset)
    head = fh.read(30)
    if len(head) < 30 or head[:4] != _LFH:
        return 0, "本地头也读不了"
    nlen, elen = struct.unpack_from("<HH", head, 26)
    with open(target, "wb") as out:
        got, _crc, _used, error = _inflate(
            fh,
            info.header_offset + 30 + nlen + elen,
            info.compress_size,
            info.compress_type,
            out,
            cap,
        )
    return got, error


def _resync(fh, start: int, size: int) -> int | None:
    pos, carry = start, b""
    while pos < size:
        fh.seek(pos)
        chunk = fh.read(min(_CHUNK, size - pos))
        if (i := (carry + chunk).find(_LFH)) >= 0:
            return pos - len(carry) + i
        carry = chunk[-3:]
        pos += len(chunk)
    return None


def _zip64_sizes(extra: bytes, comp: int, raw: int) -> tuple[int, int]:
    p = 0
    while p + 4 <= len(extra):
        tag, length = struct.unpack_from("<HH", extra, p)
        body = extra[p + 4 : p + 4 + length]
        if tag == 0x0001:
            q = 0
            if raw == 0xFFFFFFFF and len(body) >= q + 8:
                (raw,) = struct.unpack_from("<Q", body, q)
                q += 8
            if comp == 0xFFFFFFFF and len(body) >= q + 8:
                (comp,) = struct.unpack_from("<Q", body, q)
        p += 4 + length
    return comp, raw


def _inflate(fh, start: int, comp: int | None, method: int, out, cap: int):
    """解一条数据流。comp 为 None 表示长度未知（数据描述符），
    靠解压器报告流的结束位置。回 (写出字节, CRC, 消耗的压缩字节, 错误)。
    """
    if method == 0:
        if comp is None:
            return 0, 0, 0, "存储条目没写长度，找不到它在哪儿结束"
        fh.seek(start)
        data, crc = 0, 0
        left = comp
        while left:
            chunk = fh.read(min(_CHUNK, left))
            if not chunk:
                break
            left -= len(chunk)
            data += len(chunk)
            crc = binascii.crc32(chunk, crc)
            out.write(chunk[: max(0, cap - (data - len(chunk)))])
        return min(data, cap), crc & 0xFFFFFFFF, comp - left, "" if not left else "数据被截断"
    if method not in (8, 12):
        return 0, 0, comp or 0, f"压缩方法 {method} 标准库救援不了（deflate64/LZMA 之类）"
    d = zlib.decompressobj(-zlib.MAX_WBITS) if method == 8 else bz2.BZ2Decompressor()
    fh.seek(start)
    fed, written, crc, error = 0, 0, 0, ""
    while not d.eof:
        want = _CHUNK if comp is None else min(_CHUNK, comp - fed)
        if want <= 0:
            error = "压缩流没结束就没数据了"
            break
        chunk = fh.read(want)
        if not chunk:
            error = "数据被截断"
            break
        fed += len(chunk)
        try:
            plain = d.decompress(chunk)
        except Exception as e:
            error = f"{type(e).__name__}: {e}"
            break
        crc = binascii.crc32(plain, crc)
        if written + len(plain) > cap:
            plain = plain[: cap - written]
            error = "写出量超预算"
        out.write(plain)
        written += len(plain)
        if error:
            break
    consumed = fed - len(getattr(d, "unused_data", b""))
    return written, crc & 0xFFFFFFFF, consumed, error


def _zip_by_local(fh, dest, password, budget, dest_label) -> dict:
    fh.seek(0, 2)
    size = fh.tell()
    files, spent, pos, tail_unknown = [], 0, 0, False
    taken_names: list[str] = []
    while pos + 30 <= size:
        fh.seek(pos)
        head = fh.read(30)
        if head[:4] in (b"PK\x01\x02", b"PK\x05\x06", b"PK\x06\x06", b"PK\x06\x07"):
            break
        if head[:4] != _LFH:
            nxt = _resync(fh, pos + 1, size)
            if nxt is None:
                tail_unknown = True
                break
            pos = nxt
            continue
        (_s, _v, flags, method, _t, _d, crc, comp, raw, nlen, elen) = struct.unpack(
            "<IHHHHHIIIHH", head
        )
        if not 0 < nlen <= 4096 or pos + 30 + nlen + elen > size:
            nxt = _resync(fh, pos + 1, size)
            if nxt is None:
                tail_unknown = True
                break
            pos = nxt
            continue
        fh.seek(pos + 30)
        name_raw, extra = fh.read(nlen), fh.read(elen)
        comp, raw = _zip64_sizes(extra, comp, raw)
        encoding = "utf-8" if flags & 0x800 else "cp437"
        name = name_raw.decode(encoding, "replace")
        if encoding == "cp437":
            name = fix_name(name, guess_encoding([name]))
        data = pos + 30 + nlen + elen
        descriptor = bool(flags & 0x08)
        known = comp if not (descriptor and comp == 0) else None
        if name.endswith("/"):
            pos = data + (known or 0)
            continue
        if flags & 1:
            files.append(_entry(name, "lost", expected=raw,
                                why="加密条目，中央目录没了就没法逐条开"))  # fmt: skip
            if known is None:
                tail_unknown = True
                break
            pos = data + known + _descriptor_len(fh, data + known, descriptor)
            continue
        if why := _blocked(name, raw, budget):
            files.append(_entry(name, "blocked", expected=raw, why=why))
            if known is None:
                tail_unknown = True
                break
            pos = data + known + _descriptor_len(fh, data + known, descriptor)
            continue
        taken_names.append(name)
        rel = plan_names(taken_names, dest_label).apply(name)
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "wb") as out:
            got, got_crc, consumed, error = _inflate(
                fh, data, known, method, out, max(0, budget - spent)
            )
        spent += got
        expected = raw if raw or not descriptor else 0
        if not error and (not expected or got == expected) and (not crc or got_crc == crc):
            files.append(_entry(name, "ok", got, expected or got, stored_as=rel))
        elif got:
            status = "partial" if error or (expected and got < expected) else "corrupt"
            if not error and crc and got_crc != crc:
                status, error = "corrupt", "CRC 对不上"
            landed, rel2 = _land(dest, rel, status)
            target.replace(landed)
            files.append(_entry(name, status, got, expected, error, rel2))
        else:
            if target.exists():
                target.replace(dest.parent / f".gg-empty-{len(files)}")
            files.append(_entry(name, "lost", 0, expected, error or "一条都读不出来"))
        nxt = data + (known if known is not None else consumed)
        nxt += _descriptor_len(fh, nxt, descriptor)
        if nxt <= pos or nxt > size:
            tail_unknown = nxt > size or bool(error)
            break
        pos = nxt
        if error and known is None:
            tail_unknown = True  # 流断在哪儿不知道，后面找不回来了
            break
    else:
        tail_unknown = tail_unknown or pos < size
    if pos >= size and files and files[-1]["status"] in ("partial", "lost"):
        tail_unknown = True
    return _report(files, tail_unknown=tail_unknown,
                   note="中央目录没了，清单是顺序扫本地文件头扫出来的")  # fmt: skip


def _descriptor_len(fh, pos: int, descriptor: bool) -> int:
    if not descriptor:
        return 0
    fh.seek(pos)
    head = fh.read(4)
    return 16 if head == b"PK\x07\x08" else 12


# -- rar / 7z：官方工具尽力，清单对产物 -------------------------------------


def reconcile(
    expected: list, dest: Path, errored: dict[str, str], *, tail_unknown: bool, note: str
) -> dict:
    """拿（可能不全的）清单对救援产物。工具报错点名的文件就算
    大小对得上也是 corrupt——固实 7z 里 CRC 坏的文件就是满大小的。
    """
    products = {p.relative_to(dest).as_posix(): p for p in dest.rglob("*") if p.is_file()}
    files = []
    for e in expected:
        if e.is_dir:
            continue
        name = e.name.replace("\\", "/")
        p = products.pop(name, None)
        why = errored.get(name, "")
        if p is None:
            files.append(_entry(name, "lost", expected=e.size, why=why or "工具没把它解出来"))
            continue
        got = p.stat().st_size
        if not why and got == e.size:
            files.append(_entry(name, "ok", got, e.size))
        else:
            status = "partial" if got < e.size else "corrupt"
            landed, rel = _land(dest, name, status)
            p.replace(landed)
            files.append(_entry(name, status, got, e.size,
                                why or f"大小 {got}，清单说 {e.size}", rel))  # fmt: skip
    for name, p in sorted(products.items()):
        files.append(_entry(name, "ok", p.stat().st_size, p.stat().st_size,
                            "清单里没有它（清单本身不全），工具解出来了"))  # fmt: skip
    return _report(files, tail_unknown=tail_unknown, note=note)
