"""解压失败的人话诊断：错在哪儿，下一步做什么。

后端报错原文对用户没用——``unrar extract 失败 rc=3`` 谁看得懂。
这里把失败归成稳定的类，每类带一句人话和一个能照做的下一步。
``code`` 给 GUI 分支（弹密码框、显示"救援"按钮、提示清空间），
``message`` 和 ``suggestion`` 给人看，``detail`` 留后端原文，
报告问题时贴得出来。

分类靠上下文加错误文本，两样都要。光靠文本会误判：unrar 的 rc=3
是 CRC 错误，旧代码把它和 rc=11（密码错）归成一类，于是损坏的包
一直被报成"密码错误"，用户对着一个没密码的包反复输密码。实测的
退出码和报错词都在下面，标注了是哪个工具说的。
"""

from __future__ import annotations

import errno
import shutil
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Diagnosis:
    code: str
    message: str
    suggestion: str
    detail: str = ""
    recoverable: bool = False
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "code": self.code,
            "message": self.message,
            "suggestion": self.suggestion,
            "detail": self.detail,
            "recoverable": self.recoverable,
            **self.extra,
        }

    @property
    def text(self) -> str:
        """塞进旧 degraded 字段的整句：不认识 diagnosis 的界面也看得全。"""
        return f"{self.message}。{self.suggestion}" if self.suggestion else self.message


# Windows 杀毒拦截的典型签名。225 = ERROR_VIRUS_INFECTED，226 是
# "文件含病毒或潜在有害软件"；中文系统上消息文本是中文，两个都认。
_ANTIVIRUS = (
    "contains a virus", "potentially unwanted", "winerror 225", "winerror 226",
    "0x800711", "文件包含病毒", "潜在的有害", "病毒或潜在",
)  # fmt: skip
_PASSWORD = (
    "wrong password", "password is incorrect", "incorrect password", "can not open encrypted",
    "password required", "bad password", "密码错误", "需要密码",
)  # fmt: skip
_CORRUPT = (
    "checksum error", "crc failed", "data error", "unexpected end", "is not a zip",
    "badzipfile", "archive is corrupt", "headers error", "corrupt input",
    "cannot open the file as", "can't open as archive", "eof of archive",
    "file is not a zip file", "truncated", "rc=3", "bad magic", "invalid header",
)  # fmt: skip
_PERMISSION = ("permission denied", "access is denied", "拒绝访问", "eacces", "eperm")
_SPACE = ("no space left", "disk full", "磁盘空间不足", "enospc", "not enough space")
_MISSING_VOLUME = (
    "cannot find volume", "missing volume", "next volume", "找不到分卷",
    "insert disk",
)  # fmt: skip


def _hit(text: str, needles: tuple[str, ...]) -> bool:
    low = text.lower()
    return any(n in low for n in needles)


def diagnose(
    errors: list[str] | str = "",
    *,
    fmt: str = "",
    volume=None,
    password_supplied: bool = False,
    encrypted: bool = False,
) -> Diagnosis:
    """把后端错误归类。顺序有讲究：杀毒和空间的签名最具体，先判；
    损坏排在密码前面是不行的——加密包密码错时 7z 也报 data error，
    所以密码签名优先，但只认明确说密码的词，不认退出码凑数。

    例外是问号形态：7z 对加密文件数据区损坏打「Data Error in encrypted
    file. Wrong password?」，旧版 unrar 打「CRC failed in the encrypted
    file. Wrong password?」——问号是工具自己在说「不确定是不是密码」
    （26.07/7.30 实测：密码真错时两家的输出都是确定版，不带问号）。
    问号提示不单独构成密码证据：同时有损坏证据时归损坏（#210 真机
    实测，密码正确的坏包不能再被送去要密码），没有损坏证据时维持
    原判（问号形态本身还是偏向密码问题）。
    """
    text = errors if isinstance(errors, str) else "；".join(errors)
    if volume is not None and not volume.complete:
        return missing_volumes(volume)
    if _hit(text, _MISSING_VOLUME) or (volume is not None and volume.suspect_truncated):
        if volume is not None and volume.suspect_truncated:
            return Diagnosis(
                "volumes_incomplete",
                f"分卷编号没缺，但 {len(volume.present)} 卷一样大，最后一卷多半还没下完"
                "（正常的最后一卷更小）",
                "回下载工具确认所有卷都下完了，尤其最后一卷；下完再解",
                text,
                extra={"present": volume.present},
            )
        return Diagnosis(
            "volumes_incomplete",
            "后端找不到下一卷，分卷没齐或名字对不上",
            "把所有卷放同一个目录，检查有没有被网盘改名的（计划里有修复建议）",
            text,
        )
    if _hit(text, _ANTIVIRUS):
        return antivirus(text)
    if _hit(text, _SPACE):
        return Diagnosis(
            "disk_full",
            "磁盘空间不够，解到一半写不进去了",
            "清出空间或把工作区挪到大盘上再重试；半成品在隔离区，不占目标目录",
            text,
        )
    if _hit(text, _PERMISSION):
        return Diagnosis(
            "permission_denied",
            "没有写入权限",
            "确认工作区目录可写、没被只读或同步软件锁住；别用管理员身份硬闯，换个目录更干净",
            text,
        )
    if _hit(text, _PASSWORD) and not (
        ("wrong password?" in text.lower() or "wrong password？" in text.lower())
        and _hit(text, _CORRUPT)
    ):
        return Diagnosis(
            "password_required",
            "密码不对" if password_supplied else "这个包加密了，还没给密码",
            "看看分享文案、包注释和旁边的说明文件——计划里会报我在这些地方找到的候选来源。"
            "提取码不是解压密码，别拿它试",
            text,
        )
    if "overlapped entries" in text.lower():
        return Diagnosis(
            "backend_missing",
            "这个包的条目区间互相重叠（APK 的 zipalign 填充就长这样），"
            "Python 标准库会当 zip bomb 拒掉",
            "装上 7-Zip 就能解，不用换包",
            text,
        )
    # 同一份 RAR 的不同条目可能同时报 CRC Failed 和 Unsupported Method。
    # 明确的校验失败要交给下方损坏/救援分支，不能告诉用户「包没坏」。
    rar_checksum_failed = fmt in ("rar", "rar5") and _hit(
        text,
        (
            "checksum error",
            "crc failed",
            "校验和错误",
            "unrar extract 失败 rc=3:",
            "unrar list 失败 rc=3:",
        ),
    )
    if not rar_checksum_failed and _hit(
        text, ("bcj2", "unsupported method", "unsupportedcompression", "不支持这个包的压缩")
    ):
        return Diagnosis(
            "unsupported_method",
            "包没坏，是压缩方法超出进程内后端的能力（多半是 BCJ2 滤镜）",
            "装上官方 7-Zip 就能解，不用重新下载，也别救援——救援对好包没有意义",
            text,
        )
    if _hit(text, ("未安装", "no such file or directory: '7z", "无可用后端")):
        return Diagnosis(
            "backend_missing",
            f"{fmt or '这个格式'} 没有可用的解压后端",
            "装 7-Zip（覆盖面最全）或 unrar，装完不用重启，重新计划一次就行",
            text,
        )
    if _hit(text, _CORRUPT) or text:
        # 走到这里的未知错误多半也是包的问题，但别说满：code 区分开
        known = rar_checksum_failed or _hit(text, _CORRUPT)
        if encrypted and not password_supplied:
            return Diagnosis(
                "password_required",
                "包是加密的，后端没能读开它",
                "先给密码再判断包坏没坏——没密码时损坏和加密长得一模一样",
                text,
            )
        return Diagnosis(
            "archive_corrupt" if known else "extract_failed",
            "包损坏或没下完整" if known else "所有后端都解不开这个包",
            "先重新下载这一份（网盘续传错位很常见）。下不到原份的话可以试救援："
            "能救的文件逐个救出来，救不回的会列清单，不会拿残文件冒充成功",
            text,
            recoverable=fmt in ("zip", "rar", "rar5", "7z"),
        )
    return Diagnosis("extract_failed", "解压失败，原因不明", "把 detail 里的后端原文贴出来看", text)


def aes_without_backend() -> Diagnosis:
    """仅根据 ZIP 清单判断后端能力，不推断文件是否完整。"""
    return Diagnosis(
        "backend_missing",
        "这个 ZIP 使用 WinZip AES 加密，当前没有可用的 7-Zip 后端",
        "请安装官方 7-Zip。支持自动检测的版本无需重启，稍后重新计划即可（最多等 60 秒）。",
        "ZIP 清单包含 WinZip AES 条目（方法号 99）",
    )


def missing_volumes(volume) -> Diagnosis:
    return Diagnosis(
        "volumes_missing",
        f"分卷不完整：{volume.base} 缺第 {volume.missing} 卷（现有 {volume.present}）",
        "补齐缺的卷再解。缺卷也可能是网盘改名造成的——计划里看 volumes.repair，"
        "我找到的改名候选和修复计划在那儿",
        extra={"missing": volume.missing, "present": volume.present, "kind": volume.kind},
    )


def volume_hash_diagnosis(report: dict) -> Diagnosis:
    """逐卷校验列表比对结果的人话版（issue #39 判定表定版口径）。

    缺卷与坏卷分别列、分别给下一步，不继承 archive_corrupt 的
    「整包重下」；没有校验列表时明说定位不了，不拿后端报错猜卷。
    code 用判定表的内部判定键：archive_ok / archive_missing_volumes /
    archive_crc_mismatch，缺坏都有时 archive_volume_problems 一并列。
    """
    bad = report.get("bad_volumes") or []
    missing = report.get("missing") or []
    extra = [e["name"] for e in report.get("extra") or []]
    ambiguous = report.get("ambiguous") or []
    extra_fields = {"bad_volumes": bad, "missing": missing, "extra": extra}
    if report.get("status") == "no_checklist":
        return Diagnosis(
            "volume_hash_no_checklist",
            "没有可用的校验列表，我定位不了是哪一卷坏",
            "把发布页的 MD5/SHA1/SHA256 校验列表贴进来（带文件名的最好），"
            "我逐卷比对只点名坏的那几卷；没有列表时解压报错只能点名包内文件，"
            "点不到卷，别按猜测重下",
            extra=extra_fields,
        )
    if not (bad or missing or extra or ambiguous):
        return Diagnosis(
            "archive_ok",
            f"校验通过：列表里的 {len(report.get('ok') or [])} 份文件逐卷哈希全对上",
            "卷没问题，解压还失败就不是下载损坏——看密码和后端那边的诊断",
            extra=extra_fields,
        )
    parts, steps = [], []
    if missing:
        parts.append(f"缺少 {missing}")
        steps.append("把缺的卷补下回来")
    if bad:
        parts.append(f"损坏（哈希对不上）{bad}")
        steps.append("只重下坏的那几卷，不用整包重下；重下后先再验一遍再解")
    if extra:
        parts.append(f"列表外多出 {extra}")
        steps.append("多出的可能是重复下载或旧版本卷，确认前先别删、也别混进这套解")
    if ambiguous:
        parts.append(f"有 {len(ambiguous)} 条对位含糊、没法定罪（见 issues）")
        steps.append("贴带文件名的完整列表能消除含糊")
    if missing and bad:
        code = "archive_volume_problems"
    elif missing:
        code = "archive_missing_volumes"
    elif bad:
        code = "archive_crc_mismatch"
    else:
        code = "archive_volume_problems"
    return Diagnosis(
        code,
        "逐卷校验结果：" + "；".join(parts),
        "；".join(steps),
        recoverable=bool(bad),
        extra=extra_fields,
    )


def antivirus(detail: str = "", vanished: list[str] | None = None) -> Diagnosis:
    what = f"清单里的 {vanished} 解完就不见了" if vanished else "系统报了病毒/潜在有害软件拦截"
    return Diagnosis(
        "antivirus_suspected",
        f"杀毒软件可能把游戏文件扣下了：{what}。同人游戏的 exe 和汉化补丁被误报很常见，"
        "但也可能是真有问题，我分不出来",
        "去杀毒软件的隔离区看一眼扣的是不是这个文件、报的什么名。信得过来源再恢复并加白名单，"
        "信不过就删包换源，别直接关杀毒",
        detail,
        extra={"vanished": vanished or []},
    )


def unsupported(message: str, fmt: str = "") -> Diagnosis:
    return Diagnosis("archive_unsupported", message.rstrip("。"), "", extra={"format": fmt})


def space_check(dest: str | Path, needed: int) -> Diagnosis | None:
    """解压前看空间。staging 和目标在同一个父目录下、移动不复制，
    所以要的空间就是产物本身，不用乘二。"""
    if needed <= 0:
        return None
    probe = Path(dest)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        free = shutil.disk_usage(probe).free
    except OSError:
        return None  # 查不到就别拦，写的时候自然会报错
    if free >= needed:
        return None
    gib = 1 << 30
    return Diagnosis(
        "disk_full",
        f"空间不够：这个包解出来约 {needed / gib:.1f} GiB，{probe} 所在盘只剩 {free / gib:.1f} GiB",
        "清空间或把工作区挪到大盘上。清单大小是包自己报的，实际可能略有出入",
        extra={"needed_bytes": needed, "free_bytes": free},
    )


def from_os_error(e: OSError) -> Diagnosis:
    if e.errno == errno.ENOSPC:
        return diagnose("no space left on device")
    if e.errno in (errno.EACCES, errno.EPERM):
        return diagnose("permission denied")
    if getattr(e, "winerror", None) in (225, 226):
        return antivirus(str(e))
    # Windows 长路径的 winerror 是 206（ERROR_FILENAME_EXCED_RANGE），
    # errno 却常是 2/3 这类通用值，只认 ENAMETOOLONG 会漏判成损坏包
    if e.errno == errno.ENAMETOOLONG or getattr(e, "winerror", None) == 206:
        return Diagnosis(
            "path_too_long",
            "路径太长，系统不收",
            "把工作区挪到浅一点的目录（比如 D:\\GG），包里的长名我已经削过了，"
            "剩下的长度是目标目录本身占的",
            str(e),
        )
    return diagnose(str(e))
