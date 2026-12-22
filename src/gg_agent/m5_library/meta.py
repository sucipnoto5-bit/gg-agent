"""游戏资料与封面（issue #58）：本机 meta 校验 + 封面三档识别。

只存本机库，不联网、不抓元数据。封面优先级：
1. 用户手选（cover_path 四区文件，或 cover_data_url 上传落 .covers/）；
2. 游戏目录里按文件名规则认出的图（cover.*/title.* 等）；
3. 都没有 → source="placeholder"，前端继续用标题生成占位图。

图片真伪不看后缀：解析 PNG/JPEG/GIF/WebP/BMP 的文件头拿真实尺寸，
后缀与头对不上、尺寸不合规则的候选直接淘汰。没有 Pillow 依赖，
服务端不做缩放——靠文件大小上限控制 data URL 体积，卡片宽高比
由返回的 width/height/aspect_ratio 决定。
"""

from __future__ import annotations

import base64
import binascii
import re
import struct
import zlib
from dataclasses import dataclass
from datetime import date
from pathlib import Path

# 字段上限：meta 是给人看的短资料，不是文档库；超限直接 422 不截断，
# 截断会让用户以为存进去了。
MAX_MAKER_LEN = 200
MAX_TITLE_LEN = 200
MAX_MEMO_LEN = 2000
MAX_TAGS = 32
MAX_TAG_LEN = 50
# 封面文件上限：data URL 进 JSON 要膨胀 4/3，4MB 原图约 5.3MB 响应，
# 单款游戏的 meta 请求还能接受；再大就不是封面是原画集了。
MAX_COVER_BYTES = 4 << 20
# 上传走 JSON 请求体（侧车上限 1MB），解码后封顶 700KB，前端应先
# 像壁纸那样 canvas 缩小再传（见 frontend Appearance.resizeWallpaper）。
MAX_UPLOAD_BYTES = 700_000
# 目录识别的尺寸规则：太小的是图标/按钮，太扁太长的是横幅/截图条。
MIN_COVER_DIM = 160
MAX_COVER_DIM = 8000
MIN_ASPECT = 0.3
MAX_ASPECT = 3.0
# 手选封面是用户明确点的，尺寸规则放宽到只防退化图。
MIN_USER_DIM = 16
# 目录扫描预算：游戏目录可能上万文件，只看顶层+一层子目录，
# 且条目数封顶，避免列表接口被一个巨型目录拖住。
MAX_SCAN_ENTRIES = 4000

META_FIELDS = ("maker", "title", "release_date", "tags", "memo")
PATCH_FIELDS = (*META_FIELDS, "cover_path", "cover_data_url")

_EXT_FORMAT = {
    ".png": "png",
    ".jpg": "jpeg",
    ".jpeg": "jpeg",
    ".gif": "gif",
    ".webp": "webp",
    ".bmp": "bmp",
}
_FORMAT_MIME = {
    "png": "image/png",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "bmp": "image/bmp",
}
# 文件名规则按优先级分组：组号越小越优先。同组内浅层优先、面积大优先。
_NAME_RULES = [
    re.compile(r"^cover($|[-_ ]?\d*$)"),
    re.compile(
        r"^(jacket|package|boxart|box_art|box|poster|keyvisual|key_visual|"
        r"mainvisual|main_visual)($|[-_ ]?\d*$)"
    ),
    re.compile(r"^title($|[-_ ].*)"),
    re.compile(r"^(thumb|thumbnail)($|[-_ ]?\d*$)"),
]
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATA_URL_RE = re.compile(r"^data:image/(png|jpeg|gif|webp|bmp);base64,([A-Za-z0-9+/=]+)$")
_DRIVE_RE = re.compile(r"^[a-zA-Z]:")


class MetaValidationError(ValueError):
    """校验失败，code 给 GUI 分支，message 给人看。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _bad(message: str) -> MetaValidationError:
    return MetaValidationError("invalid_meta", message)


def validate_game_name(name: object) -> str:
    """URL 里的 <name> 是单个目录名，不是路径。

    拒空、.、..、分隔符、NUL、控制字符、盘符形状。冒号等 Linux 合法
    文件名字符不拒——扫描登记过的游戏名不能因为 meta 接口打不开。
    """
    if not isinstance(name, str) or not name.strip():
        raise MetaValidationError("invalid_game_name", "游戏名不能为空")
    if (
        name != name.strip()
        or name in (".", "..")
        or len(name) > 255
        or any(c in name for c in "/\\\x00")
        or any(ord(c) < 32 for c in name)
        or _DRIVE_RE.match(name)
    ):
        raise MetaValidationError("invalid_game_name", f"游戏名不是单个目录名：{name!r}")
    return name


def _clean_text(value: object, field: str, max_len: int, *, multiline: bool = False):
    if value is None:
        return None
    if not isinstance(value, str):
        raise _bad(f"{field} 必须是字符串或 null")
    text = value.strip()
    if not text:
        return None
    if len(text) > max_len:
        raise _bad(f"{field} 最多 {max_len} 字，收到 {len(text)} 字")
    allowed_controls = {"\n", "\t"} if multiline else set()
    if any(ord(c) < 32 and c not in allowed_controls for c in text) or "\x7f" in text:
        raise _bad(f"{field} 含控制字符")
    return text


def _clean_release_date(value: object):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str) or not _DATE_RE.match(value.strip()):
        raise _bad("release_date 必须是 YYYY-MM-DD 或 null")
    text = value.strip()
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        raise _bad(f"release_date 不是真实日期：{text}") from None
    if not 1950 <= parsed.year <= 2100:
        raise _bad("release_date 年份应在 1950-2100 之间")
    return text


def _clean_tags(value: object) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise _bad("tags 必须是字符串数组或 null")
    if len(value) > MAX_TAGS:
        raise _bad(f"tags 最多 {MAX_TAGS} 个，收到 {len(value)} 个")
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        tag = _clean_text(item, "tags[]", MAX_TAG_LEN)
        if tag is None:
            raise _bad("tags 不能含空字符串")
        key = tag.casefold()
        if key not in seen:
            seen.add(key)
            out.append(tag)
    return out


def validate_meta_patch(body: dict) -> dict:
    """校验 PATCH 体，返回只含已提供字段的清洗结果（cover_* 原样透传给服务层）。

    未知字段直接拒：拼错字段名时静默忽略会让用户以为改成功了。
    """
    if not isinstance(body, dict):
        raise _bad("请求体必须是 JSON 对象")
    unknown = sorted(set(body) - set(PATCH_FIELDS))
    if unknown:
        raise _bad(f"未知字段：{', '.join(unknown)}（只认 {', '.join(PATCH_FIELDS)}）")
    if not body:
        raise _bad("PATCH 体不能为空，至少给一个要改的字段")
    if "cover_path" in body and "cover_data_url" in body:
        raise MetaValidationError(
            "invalid_cover", "cover_path 与 cover_data_url 只能给一个，手选封面来源要明确"
        )
    out: dict = {}
    if "maker" in body:
        out["maker"] = _clean_text(body["maker"], "maker", MAX_MAKER_LEN)
    if "title" in body:
        out["title"] = _clean_text(body["title"], "title", MAX_TITLE_LEN)
    if "release_date" in body:
        out["release_date"] = _clean_release_date(body["release_date"])
    if "tags" in body:
        out["tags"] = _clean_tags(body["tags"])
    if "memo" in body:
        out["memo"] = _clean_text(body["memo"], "memo", MAX_MEMO_LEN, multiline=True)
    for field in ("cover_path", "cover_data_url"):
        if field in body:
            out[field] = body[field]
    return out


@dataclass(frozen=True)
class ImageInfo:
    format: str
    width: int
    height: int

    @property
    def mime(self) -> str:
        return _FORMAT_MIME[self.format]

    @property
    def aspect_ratio(self) -> float:
        return round(self.width / self.height, 4)


def _dims_ok(width: int, height: int) -> bool:
    return 0 < width <= 20000 and 0 < height <= 20000 and width * height <= 120_000_000


def _sniff_png(data: bytes) -> ImageInfo | None:
    if len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    length, chunk = struct.unpack(">I4s", data[8:16])
    if chunk != b"IHDR" or length != 13:
        return None
    # IHDR 的 CRC 对不上说明头是拼的/坏的，不认。
    if zlib.crc32(data[12:29]) & 0xFFFFFFFF != struct.unpack(">I", data[29:33])[0]:
        return None
    width, height = struct.unpack(">II", data[16:24])
    return ImageInfo("png", width, height) if _dims_ok(width, height) else None


def _sniff_jpeg(data: bytes) -> ImageInfo | None:
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return None
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            return None
        marker = data[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:  # 无长度段
            i += 2
            continue
        if marker == 0xDA:  # SOS：熵编码开始，还没见到 SOF 就不是正常 JPEG
            return None
        seg_len = struct.unpack(">H", data[i + 2 : i + 4])[0]
        if seg_len < 2 or i + 2 + seg_len > len(data):
            return None
        if marker in (0xC0, 0xC1, 0xC2):  # SOF0/1/2
            if seg_len < 7:
                return None
            height, width = struct.unpack(">HH", data[i + 5 : i + 9])
            return ImageInfo("jpeg", width, height) if _dims_ok(width, height) else None
        i += 2 + seg_len
    return None


def _sniff_gif(data: bytes) -> ImageInfo | None:
    if len(data) < 13 or data[:6] not in (b"GIF87a", b"GIF89a"):
        return None
    width, height = struct.unpack("<HH", data[6:10])
    return ImageInfo("gif", width, height) if _dims_ok(width, height) else None


def _sniff_webp(data: bytes) -> ImageInfo | None:
    if len(data) < 21 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    chunk = data[12:16]
    if chunk == b"VP8X" and len(data) >= 30:
        width = int.from_bytes(data[24:27], "little") + 1
        height = int.from_bytes(data[27:30], "little") + 1
    elif chunk == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
        bits = int.from_bytes(data[21:25], "little")
        width, height = (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    elif chunk == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
        width = struct.unpack("<H", data[26:28])[0] & 0x3FFF
        height = struct.unpack("<H", data[28:30])[0] & 0x3FFF
    else:
        return None
    return ImageInfo("webp", width, height) if _dims_ok(width, height) else None


def _sniff_bmp(data: bytes) -> ImageInfo | None:
    if len(data) < 26 or data[:2] != b"BM":
        return None
    dib = struct.unpack("<I", data[14:18])[0]
    if dib < 40:
        return None
    width, height = struct.unpack("<ii", data[18:26])
    height = abs(height)  # 负高是 top-down BMP，合法
    return ImageInfo("bmp", width, height) if _dims_ok(width, height) else None


def sniff_image(data: bytes) -> ImageInfo | None:
    """按文件头认图并拿真实尺寸；认不出/头坏了返回 None，不看后缀。"""
    for sniff in (_sniff_png, _sniff_jpeg, _sniff_gif, _sniff_webp, _sniff_bmp):
        info = sniff(data)
        if info is not None:
            return info
    return None


def decode_cover_data_url(value: object) -> tuple[bytes, ImageInfo]:
    """校验手选上传的 data URL：声明的 mime 必须和文件头一致。"""
    if not isinstance(value, str):
        raise MetaValidationError("invalid_cover", "cover_data_url 必须是 data URL 字符串或 null")
    match = _DATA_URL_RE.match(value.strip())
    if not match:
        raise MetaValidationError(
            "invalid_cover", "cover_data_url 只认 data:image/(png|jpeg|gif|webp|bmp);base64,…"
        )
    try:
        data = base64.b64decode(match.group(2), validate=True)
    except (binascii.Error, ValueError):
        raise MetaValidationError("invalid_cover", "cover_data_url 的 base64 解不开") from None
    if not data or len(data) > MAX_UPLOAD_BYTES:
        raise MetaValidationError(
            "invalid_cover", f"上传封面解码后须在 1-{MAX_UPLOAD_BYTES} 字节内，先缩小再传"
        )
    info = sniff_image(data)
    if info is None or info.format != match.group(1):
        raise MetaValidationError("invalid_cover", "cover_data_url 内容不是声明的图片格式")
    if info.width < MIN_USER_DIM or info.height < MIN_USER_DIM:
        raise MetaValidationError("invalid_cover", f"封面宽高至少 {MIN_USER_DIM}px")
    return data, info


def cover_rule_group(filename: str) -> int | None:
    """文件名命中哪组封面规则；后缀不在图片名单里直接不认。"""
    stem, dot, ext = filename.rpartition(".")
    if not dot or f".{ext.lower()}" not in _EXT_FORMAT:
        return None
    lowered = stem.lower()
    for group, rule in enumerate(_NAME_RULES):
        if rule.match(lowered):
            return group
    return None


def _candidate_ok(info: ImageInfo) -> bool:
    return (
        MIN_COVER_DIM <= info.width <= MAX_COVER_DIM
        and MIN_COVER_DIM <= info.height <= MAX_COVER_DIM
        and MIN_ASPECT <= info.width / info.height <= MAX_ASPECT
    )


def discover_cover(game_dir: Path) -> tuple[Path, ImageInfo, int] | None:
    """在游戏目录顶层+一层子目录里按规则找封面，返回 (路径, 信息, 文件大小)。

    符号链接（文件或中间目录）一律跳过：封面识别不该顺着链接读到
    游戏目录外。点目录（隔离区/暂存）不进。
    """
    if not game_dir.is_dir() or game_dir.is_symlink():
        return None
    found: list[tuple[int, int, int, str, Path, ImageInfo, int]] = []
    seen = 0
    stack: list[tuple[Path, int]] = [(game_dir, 0)]
    while stack:
        current, depth = stack.pop()
        try:
            entries = sorted(current.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for entry in entries:
            seen += 1
            if seen > MAX_SCAN_ENTRIES:
                break
            if entry.name.startswith(".") or entry.is_symlink():
                continue
            if entry.is_dir():
                if depth == 0:
                    stack.append((entry, depth + 1))
                continue
            if not entry.is_file():
                continue
            group = cover_rule_group(entry.name)
            if group is None:
                continue
            try:
                size = entry.stat().st_size
                if not 0 < size <= MAX_COVER_BYTES:
                    continue
                info = sniff_image(entry.read_bytes())
            except OSError:
                continue
            if info is None or info.format != _EXT_FORMAT[entry.suffix.lower()]:
                continue  # 后缀和文件头对不上：改名冒充，不认
            if not _candidate_ok(info):
                continue
            found.append(
                (group, depth, -(info.width * info.height), entry.name.lower(), entry, info, size)
            )
    if not found:
        return None
    found.sort(key=lambda item: item[:4])
    _, _, _, _, path, info, size = found[0]
    return path, info, size


def placeholder_cover() -> dict:
    """占位信号：前端据此继续用标题生成占位图（GameCoverCard 的 Landscape）。"""
    return {
        "source": "placeholder",
        "path": None,
        "data_url": None,
        "format": None,
        "width": None,
        "height": None,
        "aspect_ratio": None,
        "size_bytes": None,
    }


def cover_payload(
    source: str, rel_path: str, info: ImageInfo, size: int, data: bytes | None
) -> dict:
    """封面返回形状。data_url 给 <img src> 直接用（前端只对 data:/blob:
    取色，本地路径在浏览器/Tauri 里也加载不了，所以不回本地路径当图源；
    path 只是工作区相对路径，供界面说明来源）。列表接口传 data=None
    只报来源与尺寸，不把每款游戏的图塞进列表响应。"""
    return {
        "source": source,
        "path": rel_path,
        "data_url": (
            f"data:{info.mime};base64,{base64.b64encode(data).decode()}"
            if data is not None
            else None
        ),
        "format": info.format,
        "width": info.width,
        "height": info.height,
        "aspect_ratio": info.aspect_ratio,
        "size_bytes": size,
    }
