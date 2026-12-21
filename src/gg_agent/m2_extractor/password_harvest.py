"""从包的周边文字里抽解压密码候选。

密码其实经常就在手边：分享文案里写着、zip 注释里写着、旁边躺着个
"说明.txt"、包里没加密的 readme 里写着（外层包套内层加密包时最常见）。
以前这些全靠用户自己翻出来再粘进来，现在先替他翻一遍。

边界写死三条：

1. 抽到的只是候选，只活在这一次解压的内存里，不自动进密码库。
   入库要用户点头——密码库里躺着一堆没确认过的东西，以后试密码
   会越来越慢，还说不清来路。每条候选都标了来源，成功之后上层
   可以拿来源去问用户"要不要记住"。
2. 密码值不进日志、不进错误消息、不回给 GUI（红线7）。上层对外
   只报来源和条数。
3. 包内文件只读小的、没加密的 txt，条数和字节都有上限。为了找
   密码把包先解一遍就本末倒置了，而且那等于绕过清单校验。

提取码不算解压密码。文案里"提取码：ab12 解压密码：xyz"两个都在时，
把提取码混进候选只会白试一次全量校验。
"""

from __future__ import annotations

import re
import tarfile
import unicodedata
import zipfile
from dataclasses import dataclass
from pathlib import Path

_MAX_CANDIDATES = 16
_MAX_TXT_BYTES = 256 << 10
_MAX_INNER_FILES = 8

_LABEL = (
    r"(?:解压密码|解壓密碼|解压码|压缩包密码|压缩密码|解凍パスワード|解凍パス|"
    r"パスワード|パス|密码|密碼|口令|password|passwd|pw|pass)"
)
# 标签后面必须有分隔（冒号/是/为/空白），不然"密码错误请重试"、"密码库"
# 这种句子会被当成密码。值允许域名形态（www.xxx.com 是资源站最常见的
# 密码）、@、符号和中文，停在空白和中文标点上。
_SEP = r"(?:\s*(?:[:：=]|是|为|為|就是)\s*|\s+)"
_VALUE = r"([^\s，。、；！？「」『』【】（）()\[\]\"'<>|]{1,64})"
_PATTERNS = [
    re.compile(_LABEL + _SEP + r"[「『【\[(（\"']?\s*" + _VALUE, re.I),
    # 【解压密码xxx】这种没分隔但有括号兜底的
    re.compile(r"[【\[(（]\s*" + _LABEL + r"\s*[:：]?\s*" + _VALUE + r"\s*[】\])）]", re.I),
]
_EXTRACTION_CODE = re.compile(r"(?:提取码|访问码|分享码|校验码)")
_NOT_A_PASSWORD = {
    "无",
    "没有",
    "无需",
    "不用",
    "空",
    "none",
    "no",
    "null",
    "n/a",
    "-",
    "错误",
    "不对",
    "忘了",
    "未知",
    "见",
    "看",
    "在",
    "请",
    "不要",
    "别",
}
_TXT_HINT = re.compile(
    r"(readme|说明|說明|密码|密碼|解压|解壓|password|info|必读|注意|読んで|はじめに)", re.I
)


@dataclass(frozen=True)
class HarvestedPassword:
    value: str
    source: str  # share-text / zip-comment / rar-comment / sidecar:<名> / inner:<名>

    def __repr__(self) -> str:  # 红线7：repr 进了日志也不能漏值
        return f"HarvestedPassword(source={self.source!r})"


def passwords_from_text(text: str, source: str) -> list[HarvestedPassword]:
    """从一段文字里抽密码。全角先归一，文案里全角字母数字很常见。"""
    text = unicodedata.normalize("NFKC", text or "")
    out: list[HarvestedPassword] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        if value and value not in seen:
            seen.add(value)
            out.append(HarvestedPassword(value, source))

    for pattern in _PATTERNS:
        for m in pattern.finditer(text):
            # "提取码/密码：ab12" 这种标签前面紧挨着提取码的，跳过
            if _EXTRACTION_CODE.search(text[max(0, m.start() - 8) : m.start()]):
                continue
            value = m.group(1).strip().rstrip(".,;:!?~…·")
            value = value.strip("「」『』【】（）()[]\"'")
            if not value or value.lower() in _NOT_A_PASSWORD:
                continue
            if re.fullmatch(r"https?://\S+", value):
                # 文案常写成 https://www.x.com/，真密码多半是裸域名，
                # 两个形态都收，裸的排前面
                add(re.sub(r"^https?://", "", value).rstrip("/"))
                add(value)
            else:
                add(value)
    return out


def _decode(raw: bytes) -> str:
    """txt 的编码看运气：UTF-8 先，退 GBK，再退 Shift_JIS。"""
    for enc in ("utf-8-sig", "gbk", "cp932"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _sidecar_texts(archive: Path) -> list[tuple[str, str]]:
    """包旁边的说明文件：同名 txt，或者名字像说明/密码的小 txt。"""
    out = []
    if not archive.parent.is_dir():
        return out
    stem = archive.name.split(".")[0].lower()
    for sib in sorted(archive.parent.iterdir()):
        if len(out) >= _MAX_INNER_FILES:
            break
        if not sib.is_file() or sib.suffix.lower() not in (".txt", ".md", ".nfo"):
            continue
        if not (sib.name.lower().startswith(stem) or _TXT_HINT.search(sib.name)):
            continue
        if sib.stat().st_size > _MAX_TXT_BYTES:
            continue
        out.append((f"sidecar:{sib.name}", _decode(sib.read_bytes())))
    return out


def _wanted(name: str, size: int) -> bool:
    return (
        size <= _MAX_TXT_BYTES
        and name.lower().endswith((".txt", ".md", ".nfo"))
        and bool(_TXT_HINT.search(name))
    )


def _zip_texts(archive: Path, offset: int) -> list[tuple[str, str]]:
    from gg_agent.m2_extractor.volumes import open_archive_stream

    out = []
    try:
        with open_archive_stream(archive, offset) as stream, zipfile.ZipFile(stream) as z:
            if z.comment:
                out.append(("zip-comment", _decode(z.comment)))
            for info in z.infolist():
                if len(out) >= _MAX_INNER_FILES:
                    break
                # 加密条目读不了，也不该试
                if (
                    info.is_dir()
                    or info.flag_bits & 1
                    or not _wanted(info.filename, info.file_size)
                ):
                    continue
                try:
                    raw = z.read(info)[:_MAX_TXT_BYTES]
                except Exception:
                    continue  # 重叠/损坏条目，找密码不值得为它崩
                out.append((f"inner:{info.filename}", _decode(raw)))
    except Exception:
        return out
    return out


def _tar_texts(archive: Path) -> list[tuple[str, str]]:
    out = []
    try:
        with tarfile.open(archive) as t:
            for m in t.getmembers():
                if len(out) >= _MAX_INNER_FILES:
                    break
                if not m.isfile() or not _wanted(m.name, m.size):
                    continue
                fh = t.extractfile(m)
                if fh:
                    out.append((f"inner:{m.name}", _decode(fh.read(_MAX_TXT_BYTES))))
    except Exception:
        return out
    return out


def harvest_passwords(
    archive: str | Path,
    *,
    share_text: str | None = None,
    scheduler=None,
) -> list[HarvestedPassword]:
    """按可信度排候选：文案 > 包注释 > 包内 readme > 包旁说明。

    7z/rar 的包内 readme 要经后端读单条，没给 scheduler 就只走标准库
    能读的那几样。任何一步失败都只是少几个候选，找密码不该把解压
    本身带崩。
    """
    from gg_agent.m2_extractor.detect import probe

    archive = Path(archive)
    texts: list[tuple[str, str]] = []
    if share_text:
        texts.append(("share-text", share_text))
    det = probe(archive)
    if det.format == "zip":
        texts += _zip_texts(archive, det.offset)
    elif det.format in ("tar", "gzip", "xz", "bzip2"):
        texts += _tar_texts(archive)
    elif scheduler is not None and det.format in ("7z", "rar", "rar5", "iso", "nsis", "cab"):
        texts += scheduler.comment_and_readmes(archive, det, _wanted, _MAX_TXT_BYTES, _decode)
    texts += _sidecar_texts(archive)

    out: list[HarvestedPassword] = []
    seen: set[str] = set()
    for source, text in texts:
        for cand in passwords_from_text(text, source):
            if cand.value not in seen:
                seen.add(cand.value)
                out.append(cand)
    return out[:_MAX_CANDIDATES]
