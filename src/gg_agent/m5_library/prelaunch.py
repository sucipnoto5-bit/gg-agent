"""启动前体检：把论坛里的「玄学」排查变成自动检查。

中文路径乱码、杀软隔离 DLL、管理员权限不匹配、缺 VC++/RTP、改了
exe 名找不到 _Data——启动失败就那么十几样，之前全靠玩家翻帖子。
这里能静态查清的全部查清（文件清单、PE 导入表、清单 XML、路径
形状、权限位、磁盘），每项给人话结论 + 严重度 + 建议动作。

两条红线：

- 只读。体检绝不改名、绝不挪文件、绝不写探针文件；建议归建议，
  动手永远是用户（或走确认门的其它流程）。
- 不假装。VC++ 装没装在注册表里、Defender 隔离了什么、Windows
  真实 ACL、Locale Emulator 装没装——静态和 Linux 都看不到，
  这些进 manual_checks 清单如实列着，不给假绿灯。

路径形状（中文/非法字符/260/系统目录）默认查实际路径；传
target_path 可以查「打算部署到的 Windows 路径」，Linux 上也能
在部署前预演 D:\\Games\\... 会不会踩雷。文件类检查永远查真实目录。
"""

from __future__ import annotations

import getpass
import os
import re
import shutil
import stat
import sys
from pathlib import Path

from gg_agent.m3_translator.realtime import detect_engine
from gg_agent.m5_library.library import SAVE_DIR_NAMES as _SAVE_DIR_NAMES
from gg_agent.m5_library.pe_inspect import PeError, PeInfo, inspect_pe

SEVERITIES = ("ok", "info", "warning", "error")
WINDOWS_MAX_PATH = 260  # 含结尾 NUL，实际可用 259
_WINDOWS_ILLEGAL = set('<>:"|?*')
_RESERVED = {"con", "prn", "aux", "nul"} | {f"{p}{i}" for p in ("com", "lpt") for i in range(1, 10)}
# 合法但老程序/脚本经常翻车的字符。方括号是汉化组发布名的标配，
# 也是乱码重灾区；空格不算——满世界都是，报了只会让用户无视体检。
_RISKY_CHARS = set("#%&!';=[]")
_MILD_CHARS = set("()@+~`$,^{}")

_AUX_EXE = re.compile(
    r"(?i)^(unins|uninstall|setup|install|config|settings?|update|updater|"
    r"unitycrashhandler|crashhandler|vcredist|vc_redist|dxsetup|dxwebsetup|"
    r"directx|redist|autorun|7z|leproc|ntleas|locale|regedit|keygen|crack)"
)
_PATCH_HINT = re.compile(r"(?i)(_chs|_cht|_cn|chs\.exe|汉化|繁体|简体|中文)")
_SAVE_SUFFIXES = (".sav", ".rpgsave", ".rmmzsave", ".rvdata2", ".rvdata", ".rxdata", ".kdt", ".ksd")
_PARTIAL_SUFFIXES = (
    ".part",
    ".partial",
    ".crdownload",
    ".download",
    ".tmp",
    ".!qb",
    ".td",
    ".xltd",
)
_ARCHIVE_SUFFIXES = (".7z", ".rar", ".zip", ".iso")

# Windows 自带、导入了不用管的 DLL。宁可多列系统名，也别把 kernel32
# 报成「缺文件」吓人；认不出的才进「可能被杀软隔离」那一栏。
_SYSTEM_DLLS = {
    "kernel32.dll", "kernelbase.dll", "ntdll.dll", "user32.dll", "gdi32.dll",
    "gdi32full.dll", "advapi32.dll", "shell32.dll", "ole32.dll", "oleaut32.dll",
    "combase.dll", "comdlg32.dll", "comctl32.dll", "winmm.dll", "ws2_32.dll",
    "wsock32.dll", "imm32.dll", "version.dll", "shlwapi.dll", "rpcrt4.dll",
    "setupapi.dll", "winspool.drv", "crypt32.dll", "bcrypt.dll", "ncrypt.dll",
    "msvcrt.dll", "ucrtbase.dll", "sechost.dll", "cfgmgr32.dll", "devobj.dll",
    "uxtheme.dll", "dwmapi.dll", "msimg32.dll", "hid.dll", "psapi.dll",
    "dbghelp.dll", "iphlpapi.dll", "dnsapi.dll", "powrprof.dll", "wininet.dll",
    "urlmon.dll", "winhttp.dll", "netapi32.dll", "userenv.dll", "profapi.dll",
    "d3d9.dll", "d3d11.dll", "d3d12.dll", "d3d10.dll", "d3d8.dll", "ddraw.dll",
    "dxgi.dll", "dsound.dll", "dinput8.dll", "dinput.dll", "dplayx.dll",
    "opengl32.dll", "glu32.dll", "d3dcompiler_47.dll", "xinput1_4.dll",
    "xinput9_1_0.dll", "xaudio2_9.dll", "mf.dll", "mfplat.dll", "mfreadwrite.dll",
    "evr.dll", "quartz.dll", "msacm32.dll", "avifil32.dll", "vfw32.dll",
    "gdiplus.dll", "msvfw32.dll", "dwrite.dll", "d2d1.dll", "windowscodecs.dll",
    "shcore.dll", "propsys.dll", "wtsapi32.dll", "secur32.dll", "sspicli.dll",
    "credui.dll", "mpr.dll", "rasapi32.dll", "wldap32.dll", "normaliz.dll",
    "msvbvm60.dll", "pdh.dll", "wevtapi.dll", "bcryptprimitives.dll",
    "olepro32.dll", "stdole2.tlb", "xinput1_2.dll",
}  # fmt: skip

_VC_YEARS = {
    "71": "2003", "80": "2005", "90": "2008", "100": "2010", "110": "2012",
    "120": "2013", "140": "2015-2022", "150": "2015-2022", "160": "2015-2022",
}  # fmt: skip
_RUNTIME_PATTERNS = [
    (re.compile(r"(?i)^(msvcr|msvcp|vcruntime|mfc|atl|vcomp|concrt)(\d+)"),
     lambda m, bits: f"Microsoft Visual C++ {_VC_YEARS.get(m.group(2), m.group(2))} "
     f"{'x86' if bits == 32 else 'x64' if bits == 64 else ''} 运行库".strip()),
    (re.compile(r"(?i)^(d3dx9|d3dx10|d3dx11|d3dcompiler_43|xinput1_3|xactengine|"
                r"xaudio2_7|xapofx|d3dcsx)"),
     lambda m, bits: "DirectX End-User Runtime（June 2010，Win10/11 不自带老组件）"),
    (re.compile(r"(?i)^mscoree\.dll$"), lambda m, bits: ".NET Framework"),
    (re.compile(r"(?i)^rgss\d+\w*\.dll$"),
     lambda m, bits: "RPG Maker RTP（或把 DLL 拷进游戏目录）"),
    (re.compile(r"(?i)^openal32\.dll$"), lambda m, bits: "OpenAL"),
    (re.compile(r"(?i)^(physx|nx)"), lambda m, bits: "NVIDIA PhysX System Software"),
    (re.compile(r"(?i)^(cc3260|borlndmm|cp3245)"),
     lambda m, bits: "Borland C++ 运行库（一般该随游戏自带，缺了多半是包不全）"),
]  # fmt: skip


def _check(cid, title, severity, message, suggestion="", evidence=None, verified=True):
    return {
        "id": cid,
        "title": title,
        "severity": severity,
        "message": message,
        "suggestion": suggestion,
        "evidence": evidence or {},
        "verified": verified,  # False = 这台机器上查不了，只能提示
    }


def _split_path(text: str) -> tuple[bool, str | None, list[str]]:
    """拆 Windows 或 POSIX 形状的路径。返回 (是否 UNC, 盘符, 各段)。"""
    unc = text.startswith(("\\\\", "//"))
    parts = [p for p in re.split(r"[\\/]+", text) if p not in ("", ".")]
    drive = None
    if parts and re.fullmatch(r"[A-Za-z]:", parts[0]):
        drive = parts[0]
        parts = parts[1:]
    return unc, drive, parts


def _path_checks(checked: str, rel_files: list[str], basis: str) -> list[dict]:
    unc, drive, parts = _split_path(checked)
    out = []
    where = "打算部署到的路径" if basis == "target" else "游戏路径"

    non_ascii = [p for p in parts if any(ord(c) > 127 for c in p)]
    if non_ascii:
        out.append(
            _check(
                "path_non_ascii",
                "路径里的中文/日文",
                "warning",
                f"{where}有非英文段落（{'、'.join(non_ascii[:4])}）。老日文游戏走系统代码页读路径，"
                "中文和日文混排是最常见的乱码、打不开、存档写飞的原因，新引擎一般没事。",
                "把游戏放到全英文路径，比如 D:\\Games\\game-name；实在要中文名，先小范围试启动。",
                {"segments": non_ascii},
            )
        )
    else:
        out.append(
            _check(
                "path_non_ascii",
                "路径里的中文/日文",
                "ok",
                f"{where}全是英文字符，老游戏读路径不会乱码。",
            )
        )

    illegal = []
    for p in parts:
        bad = sorted({c for c in p if c in _WINDOWS_ILLEGAL or ord(c) < 32})
        if bad:
            illegal.append({"segment": p, "problem": f"含 Windows 非法字符 {' '.join(bad)}"})
        elif p != p.rstrip(" ."):
            illegal.append(
                {"segment": p, "problem": "以空格或点结尾，Windows 会悄悄削掉，路径就对不上了"}
            )
        elif p.split(".")[0].lower() in _RESERVED:
            illegal.append(
                {"segment": p, "problem": "是 Windows 保留名（CON/PRN/AUX/NUL/COM1…），建不出来"}
            )
    # 游戏内部文件也要过同一关：Linux 解压出来的 CON.txt 拷不进 Windows
    inner = []
    for rel in rel_files:
        for seg in rel.split("/"):
            if (
                {c for c in seg if c in _WINDOWS_ILLEGAL or ord(c) < 32}
                or seg != seg.rstrip(" .")
                or seg.split(".")[0].lower() in _RESERVED
            ):
                inner.append(rel)
                break
    if illegal or inner:
        names = [f"{i['segment']}（{i['problem']}）" for i in illegal[:3]]
        extra = f"；游戏内部还有 {len(inner)} 个这样的文件（如 {inner[0]}）" if inner else ""
        out.append(
            _check(
                "path_windows_illegal",
                "Windows 非法名字",
                "error",
                f"这条路径在 Windows 上根本建不出来：{'；'.join(names) or '路径本身没事'}{extra}。",
                "改成普通英文名再部署。Linux 能建不代表 Windows 能建，这不是警告是硬伤。",
                {"segments": illegal, "inner_files": inner[:20], "inner_count": len(inner)},
            )
        )
    else:
        out.append(
            _check(
                "path_windows_illegal",
                "Windows 非法名字",
                "ok",
                "路径和游戏内部文件名都过 Windows 命名规则。",
            )
        )

    risky = sorted({c for p in parts for c in p if c in _RISKY_CHARS})
    mild = sorted({c for p in parts for c in p if c in _MILD_CHARS})
    if risky:
        out.append(
            _check(
                "path_special_chars",
                "路径里的特殊符号",
                "warning",
                f"{where}带 {' '.join(risky)}。方括号多半是汉化组发布名留下的，"
                "批处理、转区工具和一部分老引擎解析到这些符号就翻车。",
                "部署时把目录名简化成字母、数字、连字符。",
                {"risky": risky, "mild": mild},
            )
        )
    elif mild:
        out.append(
            _check(
                "path_special_chars",
                "路径里的特殊符号",
                "info",
                f"{where}带 {' '.join(mild)}，多数程序没事，启动异常时它算一个嫌疑。",
                "",
                {"risky": [], "mild": mild},
            )
        )
    else:
        out.append(
            _check("path_special_chars", "路径里的特殊符号", "ok", "路径里没有容易惹事的符号。")
        )

    spaced = [p for p in parts if " " in p]
    if spaced:
        out.append(
            _check(
                "path_spaces",
                "路径里的空格",
                "warning",
                f"{where}带空格（{'、'.join(spaced[:3])}）。多数程序没事，但转区工具、"
                "批处理和一部分老引擎传参时不加引号就会把路径拆开，典型失败是"
                "有进程无窗口、只生成崩溃记录、点 exe 无反应（C3）。",
                "能挪到无空格的英文路径最省事，比如 D:\\Games\\game-name。",
                {"segments": spaced},
            )
        )
    else:
        out.append(_check("path_spaces", "路径里的空格", "ok", "路径里没有空格。"))

    base = checked.rstrip("\\/")
    longest_rel = max(rel_files, key=len, default="")
    longest_full = len(base) + (1 + len(longest_rel) if longest_rel else 0)
    longest_seg = max((len(p) for p in parts), default=0)
    ev = {
        "dir_length": len(base),
        "longest_file_length": longest_full,
        "longest_file": longest_rel,
        "limit": WINDOWS_MAX_PATH,
        "longest_segment": longest_seg,
    }
    if longest_seg > 255:
        out.append(
            _check(
                "path_length",
                "路径长度",
                "error",
                f"有单段名字 {longest_seg} 字符，超过文件系统 255 的上限。",
                "先把那段名字改短。",
                ev,
            )
        )
    elif longest_full >= WINDOWS_MAX_PATH:
        out.append(
            _check(
                "path_length",
                "路径长度",
                "error",
                f"游戏里最深的文件全路径 {longest_full} 字符，撞上 Windows 传统的 260 上限"
                "（没开长路径支持的程序直接报找不到文件）。",
                "把游戏挪到更浅的地方（比如 D:\\Games\\x），或缩短游戏目录名。",
                ev,
            )
        )
    elif longest_full >= 240:
        out.append(
            _check(
                "path_length",
                "路径长度",
                "warning",
                f"最深的文件全路径 {longest_full} 字符，离 260 上限没多远了，"
                "游戏自己再拼存档/截图路径就可能超。",
                "能挪浅一点就挪浅一点。",
                ev,
            )
        )
    else:
        out.append(
            _check(
                "path_length",
                "路径长度",
                "ok",
                f"最深的文件全路径 {longest_full} 字符，离 260 上限还远。",
                "",
                ev,
            )
        )

    lower = [p.lower() for p in parts]
    risks = []
    if any(p in ("windows", "system32", "syswow64") for p in lower):
        risks.append(("error", "游戏放在 Windows 系统目录里，权限和杀软都会跟它过不去"))
    if any(p.startswith("program files") for p in lower):
        risks.append(
            (
                "warning",
                "Program Files 默认不让普通程序写自己的目录，老游戏往目录里写存档/设置会静默失败",
            )
        )
    if any(p in ("downloads", "下载") for p in lower):
        risks.append(
            (
                "warning",
                "下载目录是清理工具和杀软的重点关照区，DLL 被隔离、整包被当垃圾清掉都发生过",
            )
        )
    if any(p in ("desktop", "桌面") for p in lower):
        risks.append(("info", "桌面路径常带中文用户名，还容易被同步/清理误伤"))
    if any(p in ("temp", "tmp", "$recycle.bin") for p in lower):
        risks.append(("warning", "临时目录随时可能被系统或清理工具清空，存档跟着没"))
    if any(p in ("onedrive", "dropbox", "google drive", "icloud", "icloud drive") for p in lower):
        risks.append(
            ("warning", "云同步目录会锁文件、占位符按需下载，游戏读到一半文件还没拉下来是经典假死")
        )
    if unc:
        risks.append(
            ("warning", "网络路径（UNC）上很多老引擎和转区工具直接拒绝运行，延迟也会让读盘卡顿")
        )
    if drive and drive.lower() == "c:" and len(parts) <= 1:
        risks.append(("info", "直接放 C 盘根目录能跑，但重装系统时最容易被忘掉"))
    if risks:
        worst = max((s for s, _ in risks), key=SEVERITIES.index)
        out.append(
            _check(
                "location",
                "存放位置",
                worst,
                "；".join(t for _, t in risks) + "。",
                "挪到独立的游戏目录，比如 D:\\Games\\，并把整个目录加进杀软白名单。",
                {"risks": [t for _, t in risks], "unc": unc, "drive": drive},
            )
        )
    else:
        out.append(
            _check(
                "location",
                "存放位置",
                "ok",
                "不在系统/下载/临时/同步目录里，位置没毛病。",
                "",
                {"unc": unc, "drive": drive},
            )
        )
    return out


def _mode_writable(path: Path) -> bool | None:
    """按权限位判当前用户能不能写。root 下 os.access 永远真，骗不过权限位。

    ACL 不在权限位里，所以这是下限判断：位上说不能写就是真不能（普通
    用户），位上说能写仍可能被 ACL/只读挂载拦下，再叠一层 os.access。
    """
    try:
        st = path.stat()
    except OSError:
        return None
    if not hasattr(os, "geteuid"):
        return None
    if st.st_uid == os.geteuid():
        need = stat.S_IWUSR
    elif st.st_gid in [os.getegid(), *os.getgroups()]:
        need = stat.S_IWGRP
    else:
        need = stat.S_IWOTH
    return bool(st.st_mode & need) and os.access(path, os.W_OK)


def _write_checks(game_dir: Path, files: list[tuple[str, Path]], platform: str) -> list[dict]:
    out = []
    if platform == "win32":
        access = os.access(game_dir, os.W_OK)
        out.append(
            _check(
                "write_permission",
                "目录写权限",
                "error" if not access else "info",
                "目录带只读属性，游戏写不了存档和设置。"
                if not access
                else "只读属性没拦着，但 Windows 真正管事的是 ACL，静态检查看不到——"
                "这项在真机上要靠实际启动写存档确认，我不给假绿灯。",
                "存档写不进去时：把游戏挪出 Program Files，或给当前用户目录的修改权限。",
                {"os_access_w_ok": access},
                verified=not access,
            )
        )
    else:
        writable = _mode_writable(game_dir)
        if writable is False:
            out.append(
                _check(
                    "write_permission",
                    "目录写权限",
                    "error",
                    "当前用户对游戏目录没有写权限，往目录里写存档/设置/日志的游戏会启动失败或不存档。",
                    "给目录加写权限，或把游戏挪到自己的目录下；别靠管理员硬跑，存档归属会乱。",
                    {"mode": oct(game_dir.stat().st_mode & 0o777)},
                )
            )
        elif writable:
            out.append(
                _check(
                    "write_permission",
                    "目录写权限",
                    "ok",
                    "权限位上当前用户能写游戏目录（没写探针文件，ACL/只读挂载不在静态视野里）。",
                )
            )
        else:
            out.append(
                _check(
                    "write_permission",
                    "目录写权限",
                    "info",
                    "这台机器上判不了写权限。",
                    "",
                    {},
                    verified=False,
                )
            )
    locked = []
    for rel, p in files:
        if p.suffix.lower() in (".ini", ".json", ".cfg", ".xml") or rel.lower().endswith(
            _SAVE_SUFFIXES
        ):
            try:
                writable = os.access(p, os.W_OK) if platform == "win32" else _mode_writable(p)
                if writable is False:
                    locked.append(rel)
            except OSError:
                continue
    if locked:
        out.append(
            _check(
                "readonly_files",
                "只读的配置/存档文件",
                "warning",
                f"{len(locked)} 个配置或存档文件是只读的（如 {'、'.join(locked[:3])}），"
                "设置改了存不住、读档报错常是它。从只读介质/ISO 直接拷出来的包最容易这样。",
                "把这些文件的只读去掉；数据文件只读没事，不用全目录乱改权限。",
                {"files": locked[:20], "count": len(locked)},
            )
        )
    else:
        out.append(
            _check("readonly_files", "只读的配置/存档文件", "ok", "配置和存档文件没有被只读锁住。")
        )
    return out


def _pick_exes(game_dir: Path, files: list[tuple[str, Path]]) -> tuple[list[dict], list[str]]:
    """候选主程序打分排序 + 附属程序清单。unins000/Config 不该被一键启动。"""
    rels = {rel for rel, _ in files}
    dirs = set()
    for rel in rels:
        parts = rel.split("/")[:-1]
        for i in range(len(parts)):
            dirs.add("/".join(parts[: i + 1]))
    candidates, auxiliary = [], []
    for rel, p in files:
        if p.suffix.lower() != ".exe":
            continue
        if _AUX_EXE.match(p.name):
            auxiliary.append(rel)
            continue
        score, reasons = 0, []
        depth = rel.count("/")
        score -= depth * 3
        if depth == 0:
            reasons.append("在游戏根目录")
        stem = p.stem.lower()
        sibling = "/".join(rel.split("/")[:-1])
        data_dir = f"{sibling + '/' if sibling else ''}{p.stem}_Data"
        if any(d.lower() == data_dir.lower() for d in dirs):
            score += 10
            reasons.append("旁边有同名 _Data，Unity 主程序实锤")
        if stem == "game":
            score += 6
            reasons.append("Game.exe 是 RPG Maker 默认主程序名")
        if stem == game_dir.name.lower():
            score += 5
            reasons.append("和目录同名")
        if _PATCH_HINT.search(p.name):
            score += 4
            reasons.append("看起来是汉化版主程序")
        if re.search(r"(?i)(launcher|start|play|启动)", p.name):
            score += 2
            reasons.append("名字像启动器")
        candidates.append(
            {
                "path": rel,
                "score": score,
                "reasons": reasons,
                "size": p.stat().st_size if p.exists() else 0,
            }
        )
    candidates.sort(key=lambda c: (-c["score"], c["path"].lower()))
    return candidates, sorted(auxiliary)


def _engine_file_check(engine: str, rels: set[str], main_rel: str | None, game_dir: Path) -> dict:
    lower = {r.lower(): r for r in rels}
    names = {r.rsplit("/", 1)[-1].lower() for r in rels}
    problems, notes = [], []
    severity = "ok"
    if engine == "unity":
        stem = Path(main_rel).stem if main_rel else ""
        parent = "/".join(main_rel.split("/")[:-1]) if main_rel else ""
        prefix = f"{parent}/" if parent else ""
        data_dirs = {
            r.split("/")[len(parent.split("/")) if parent else 0]
            for r in rels
            if r.startswith(prefix)
            and "/" in r[len(prefix) :]
            and r[len(prefix) :].split("/")[0].endswith("_Data")
        }
        if main_rel and f"{stem}_Data" not in data_dirs:
            severity = "error"
            if data_dirs:
                problems.append(
                    f"主程序叫 {Path(main_rel).name}，数据目录却叫 {'、'.join(sorted(data_dirs))}——"
                    "Unity 按 exe 名找 _Data，改过名的 exe 必然报找不到数据"
                )
            else:
                problems.append(f"没有 {stem}_Data 数据目录，包不全或解压没完成")
        if "gameassembly.dll" in names:
            notes.append("IL2CPP 构建（有 GameAssembly.dll）")
        elif any("/managed/" in f"/{r.lower()}" for r in rels):
            notes.append("Mono 构建（有 Managed 程序集）")
        elif severity != "error":
            severity = "warning"
            problems.append("既没有 GameAssembly.dll 也没有 Managed 目录，代码部分可能缺了")
    elif engine == "rpgmaker":
        if "rpg_core.js" in names:
            notes.append("MV/MZ（NW.js）")
            if main_rel and "nw.dll" not in names:
                severity = "warning"
                problems.append(
                    "有 Game.exe 却没 nw.dll，桌面版 NW.js 运行时不全（纯网页版没 exe 属正常）"
                )
        else:
            notes.append("VX Ace 或更早（RGSS）")
            ini = next((lower[r] for r in lower if r.rsplit("/", 1)[-1] == "game.ini"), None)
            library = None
            if ini:
                try:
                    text = (game_dir / ini).read_bytes()[:8192].decode("utf-8", "replace")
                    m = re.search(r"(?im)^\s*Library\s*=\s*(\S+)", text)
                    library = m.group(1).strip() if m else None
                except OSError:
                    pass
            if library and library.lower().rsplit("\\", 1)[-1] not in names:
                severity = "warning"
                problems.append(
                    f"Game.ini 指定要 {library}，游戏目录里没有——要么装对应 RPG Maker RTP，"
                    "要么把这个 DLL 拷进目录，系统里装没装 RTP 我静态看不到"
                )
            elif library:
                notes.append(f"Game.ini 要的 {library} 随包自带了，不依赖 RTP")
            elif not ini:
                severity = "warning"
                problems.append("没有 Game.ini，RGSS 游戏缺它起不来")
    elif engine == "kirikiri":
        xp3 = [r for r in rels if r.lower().endswith(".xp3")]
        notes.append(f"{len(xp3)} 个 .xp3 封包")
        if not xp3:
            severity, problems = "warning", ["认出吉里吉里却没找到 .xp3，资源可能没解全"]
    elif engine == "renpy":
        if not any(
            r.lower().startswith(("renpy/", "lib/")) or "/renpy/" in r.lower() for r in rels
        ):
            severity = "warning"
            problems.append("没看到 renpy/ 或 lib/ 运行时目录，可能只解出了 game 数据")
    else:
        return _check(
            "engine_files",
            "引擎文件完整性",
            "info",
            "引擎没认出来，就不硬套完整性规则了——缺文件会由导入表和空文件检查兜底。",
        )
    if problems:
        return _check(
            "engine_files",
            "引擎文件完整性",
            severity,
            "；".join(problems) + ("。（" + "；".join(notes) + "）" if notes else "。"),
            "先补齐/重新解压再启动；改过名的 exe 改回和数据目录同名。",
            {"problems": problems, "notes": notes},
        )
    return _check(
        "engine_files",
        "引擎文件完整性",
        "ok",
        f"{engine} 的关键文件齐了" + (f"（{'；'.join(notes)}）。" if notes else "。"),
        "",
        {"notes": notes},
    )


def _dll_checks(
    pe: PeInfo | None, exe_dir_rels: dict[str, str], all_rels: dict[str, list[str]]
) -> list[dict]:
    if pe is None:
        return [
            _check(
                "runtime_dlls",
                "运行库需求",
                "info",
                "主程序没解析成 PE，运行库需求看不了。",
                "",
                {},
                verified=False,
            ),
            _check(
                "missing_dlls",
                "导入的 DLL 齐不齐",
                "info",
                "主程序没解析成 PE，导入表看不了。",
                "",
                {},
                verified=False,
            ),
        ]
    runtimes, missing, bundled, elsewhere = {}, [], [], {}
    for dll in pe.all_imports():
        low = dll.lower()
        if low.startswith(("api-ms-win-", "ext-ms-")) or low in _SYSTEM_DLLS:
            continue
        present = low in exe_dir_rels
        runtime = None
        for pattern, label in _RUNTIME_PATTERNS:
            m = pattern.match(dll)
            if m:
                runtime = label(m, pe.bits)
                break
        if runtime:
            entry = runtimes.setdefault(runtime, {"dlls": [], "bundled": []})
            entry["dlls"].append(dll)
            if present:
                entry["bundled"].append(dll)
        elif present:
            bundled.append(dll)
        elif low in all_rels:
            elsewhere[dll] = all_rels[low][:3]
        else:
            missing.append(dll)
    need_install = {k: v for k, v in runtimes.items() if len(v["bundled"]) < len(v["dlls"])}
    if pe.is_dotnet and ".NET Framework" not in runtimes:
        need_install[".NET Framework"] = {"dlls": ["(CLR 目录)"], "bundled": []}
    out = []
    if need_install:
        listing = "；".join(f"{k}（{', '.join(v['dlls'][:4])}）" for k, v in need_install.items())
        out.append(
            _check(
                "runtime_dlls",
                "运行库需求",
                "info",
                f"导入表说它要这些运行库：{listing}。系统里装没装在注册表/System32 里，"
                "静态检查看不到，我不假装查过——启动报缺 DLL 就照清单装，位数要和游戏一致。",
                "装运行库时认准位数（32 位游戏装 x86 版，哪怕系统是 64 位）。",
                {
                    "required": {k: v["dlls"] for k, v in runtimes.items()},
                    "not_bundled": list(need_install),
                },
                verified=False,
            )
        )
    elif runtimes:
        out.append(
            _check(
                "runtime_dlls",
                "运行库需求",
                "ok",
                f"要的运行库 DLL 都随包自带了（{'、'.join(runtimes)}），不依赖系统安装。",
                "",
                {"required": {k: v["dlls"] for k, v in runtimes.items()}},
            )
        )
    else:
        out.append(
            _check(
                "runtime_dlls",
                "运行库需求",
                "ok",
                "导入表里只有 Windows 自带组件，不需要另装运行库。",
            )
        )
    if missing or elsewhere:
        parts = []
        if missing:
            parts.append(f"{', '.join(missing[:6])} 既不在游戏里也不是系统组件")
        if elsewhere:
            parts.append(
                "、".join(f"{k} 在 {v[0]}" for k, v in list(elsewhere.items())[:3])
                + "（不在 exe 旁边，Windows 默认找不到）"
            )
        out.append(
            _check(
                "missing_dlls",
                "导入的 DLL 齐不齐",
                "warning",
                "；".join(parts) + "。最常见的原因是杀软把汉化/破解 DLL 隔离了，"
                "其次是包本身不全或解压漏文件；也可能是插件式延迟加载、实际用不到。",
                "先去杀软隔离区看看有没有它，有就恢复并把游戏目录加白名单；没有再考虑重新解压/补包。",
                {
                    "missing": missing,
                    "elsewhere": elsewhere,
                    "bundled": bundled,
                    "import_errors": pe.import_errors,
                },
            )
        )
    elif pe.import_errors:
        out.append(
            _check(
                "missing_dlls",
                "导入的 DLL 齐不齐",
                "info",
                f"能读的导入项都齐，但导入表有问题：{'；'.join(pe.import_errors)}。"
                "加壳程序常这样，不代表坏。",
                "",
                {"bundled": bundled, "import_errors": pe.import_errors},
            )
        )
    else:
        out.append(
            _check(
                "missing_dlls",
                "导入的 DLL 齐不齐",
                "ok",
                f"导入的非系统 DLL 都在 exe 旁边（{len(bundled)} 个），没被杀软掏走的迹象。"
                if bundled
                else "它没导入系统和运行库之外的 DLL，没有被杀软掏走的东西。",
                "",
                {"bundled": bundled},
            )
        )
    return out


MANUAL_CHECKS = [
    {
        "title": "杀软/Defender 隔离与白名单",
        "detail": "静态检查能发现 DLL 不见了，看不到是谁拿走的。"
        "真机上查隔离区、把游戏目录加排除项需要 Windows 接口。",
    },
    {
        "title": "VC++/DirectX/RTP 实际安装状态",
        "detail": "体检从导入表列出需求清单，装没装要读注册表和 System32，Linux 和静态都看不到。",
    },
    {
        "title": "Windows 真实 ACL 与管理员",
        "detail": "权限位/只读属性只是下限。ACL、UAC 提升、"
        "游戏管理员运行时 Luna 也得管理员，都要在真机确认。",
    },
    {
        "title": "转区工具安装与选择",
        "detail": "体检按位数给出该用 Locale Emulator 还是 Locale Remulator/Ntleas；"
        "工具探测与 LEProc 直调在转区启动模块，64 位右键没有 LE 选项不代表没装上，"
        "真机效果（乱码消没消失、杀软隔离）要实际启动确认。",
    },
    {
        "title": "独占全屏与 HOOK",
        "detail": "独占全屏会让 Luna 悬浮窗和 HOOK 失效，这要真启动才看得到。",
    },
    {
        "title": "补丁版本与覆盖顺序",
        "detail": "汉化补丁和本体版本对不对、覆盖顺序错没错，"
        "没有版本数据库之前静态判不了；部署记录攒起来之后再做。",
    },
    {
        "title": "时区与系统区域",
        "detail": "个别游戏查时区。转区工具一般能顺带设，体检不读系统设置。",
    },
]


def prelaunch_check(
    game_dir: str | Path,
    *,
    exe: str | None = None,
    target_path: str | None = None,
    platform: str | None = None,
    disk_usage=shutil.disk_usage,
    username: str | None = None,
) -> dict:
    """对一个游戏目录做启动前体检。只读，返回可直接 JSON 化的报告。

    exe: 用户指定的主程序（游戏内相对路径），不给就按候选打分挑。
    target_path: 预演部署路径（比如 r'D:\\Games\\x'），只影响路径形状检查。
    """
    platform = platform or sys.platform
    root = Path(game_dir)
    checks: list[dict] = []
    if not root.is_dir():
        checks.append(
            _check(
                "game_dir",
                "游戏目录",
                "error",
                f"目录不存在或不是目录：{root}",
                "确认游戏还在原地；被挪走的话重新扫描游戏库。",
            )
        )
        return _report(root, target_path, None, None, None, checks)

    files: list[tuple[str, Path]] = []
    dirs: list[str] = []
    unreadable = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not (Path(dirpath) / d).is_symlink())
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        if rel_dir != ".":
            dirs.append(rel_dir)
        for name in sorted(filenames):
            p = Path(dirpath) / name
            if p.is_symlink():
                continue
            files.append((p.relative_to(root).as_posix(), p))
    rel_files = [r for r, _ in files]
    rels = set(rel_files)
    checks.append(
        _check(
            "game_dir",
            "游戏目录",
            "ok" if files else "error",
            f"目录在，里面 {len(files)} 个文件。" if files else "目录是空的。",
            "" if files else "重新解压或重新部署。",
            {"file_count": len(files), "unreadable": unreadable},
        )
    )

    basis = "target" if target_path else "actual"
    checked_path = target_path.strip() if target_path else str(root.resolve())
    checks += _path_checks(checked_path, rel_files, basis)
    if username is None:
        try:
            username = getpass.getuser()
        except Exception:  # noqa: BLE001 - 拿不到用户名就如实 unknown
            username = ""
    if username and any(ord(c) > 127 for c in username):
        checks.append(
            _check(
                "username_non_ascii",
                "用户名非 ASCII",
                "warning",
                f"当前用户名「{username}」含非英文字符。存档/配置常写到用户目录下，"
                "老日文游戏走系统代码页读这条路径会乱码，存档可能写飞或读不到（C3）。",
                "游戏本体放全英文路径；存档异常时先怀疑这条，必要时用英文名账户玩老游戏。",
                {"username": username},
            )
        )
    elif username:
        checks.append(
            _check(
                "username_non_ascii",
                "用户名非 ASCII",
                "ok",
                f"用户名「{username}」是纯英文，存档路径不会因用户名乱码。",
            )
        )
    else:
        checks.append(
            _check(
                "username_non_ascii",
                "用户名非 ASCII",
                "info",
                "这台机器上拿不到用户名，存档路径风险判不了。",
                "",
                {},
                verified=False,
            )
        )
    checks += _write_checks(root, files, platform)

    candidates, auxiliary = _pick_exes(root, files)
    main_rel, picked_by = None, None
    if exe:
        wanted = exe.replace("\\", "/").strip("/")
        if wanted in rels and wanted.lower().endswith(".exe"):
            main_rel, picked_by = wanted, "user"
        else:
            checks.append(
                _check(
                    "main_exe",
                    "主程序",
                    "error",
                    f"指定的主程序不在游戏里：{exe}",
                    "从候选里选一个，或确认文件没被杀软隔离。",
                    {"candidates": candidates, "auxiliary": auxiliary},
                )
            )
    if main_rel is None and candidates and not exe:
        main_rel, picked_by = candidates[0]["path"], "auto"
    if main_rel:
        extra = (
            f"另外还有 {len(candidates) - 1} 个候选，挑错了可以手动指定。"
            if len(candidates) > 1
            else ""
        )
        patch = [c["path"] for c in candidates if _PATCH_HINT.search(c["path"])]
        patch_note = (
            f"看到疑似汉化主程序 {'、'.join(patch[:2])}——启动原版 exe 可能还是日文，"
            "汉化 exe 也可能因为补丁覆盖顺序读到日文资源，那要真启动才知道。"
            if patch and main_rel not in patch
            else ""
        )
        deep = main_rel.count("/") >= 2
        checks.append(
            _check(
                "main_exe",
                "主程序",
                "info" if (deep or patch_note) else "ok",
                f"主程序是 {main_rel}"
                + ("（你指定的）。" if picked_by == "user" else "（自动挑的）。")
                + extra
                + patch_note
                + ("它埋得挺深，常见于多套了一层目录，路径也跟着变长。" if deep else ""),
                "多套的目录层可以在部署时压平。" if deep else "",
                {
                    "main_exe": main_rel,
                    "picked_by": picked_by,
                    "candidates": candidates,
                    "auxiliary": auxiliary,
                    "patch_candidates": patch,
                },
            )
        )
    elif not exe:
        checks.append(
            _check(
                "main_exe",
                "主程序",
                "error",
                (
                    "只有卸载/配置类程序（" + "、".join(auxiliary[:3]) + "），没有能玩的主程序。"
                    if auxiliary
                    else "整个目录里一个 .exe 都没有。"
                ),
                "多半是解压没完成、还差一层压缩包没拆，或主程序被杀软隔离了。先查隔离区，再重新解压。",
                {"candidates": [], "auxiliary": auxiliary},
            )
        )

    pe: PeInfo | None = None
    if main_rel:
        try:
            pe = inspect_pe(root / main_rel)
        except PeError as e:
            checks.append(
                _check(
                    "exe_bitness",
                    "主程序位数",
                    "error",
                    f"{main_rel} 解析不成 Windows 程序：{e}",
                    "重新解压这个文件；如果来源包就是这样，包大概率坏了或不是游戏本体。",
                    {"code": e.code},
                )
            )
        except OSError as e:
            checks.append(
                _check(
                    "exe_bitness", "主程序位数", "error", f"读不了 {main_rel}：{e.strerror or e}"
                )
            )
    if pe:
        bits_text = f"{pe.bits} 位（{pe.arch}）" if pe.bits else f"架构 {pe.arch}，位数不确定"
        checks.append(
            _check(
                "exe_bitness",
                "主程序位数",
                "ok" if pe.bits else "info",
                f"主程序是 {bits_text}"
                + ("，.NET 程序。" if pe.is_dotnet else "。")
                + (
                    "转区的话 32 位能用 Locale Emulator。"
                    if pe.bits == 32
                    else "转区要注意：Locale Emulator 只支持 32 位，这个得用 Locale Remulator。"
                    if pe.bits == 64
                    else ""
                ),
                "",
                {
                    "arch": pe.arch,
                    "bits": pe.bits,
                    "is_dotnet": pe.is_dotnet,
                    "is_dll": pe.is_dll,
                    "subsystem": pe.subsystem,
                    "imports": pe.imports,
                    "delay_imports": pe.delay_imports,
                },
            )
        )
        level = pe.execution_level
        if level == "requireAdministrator":
            checks.append(
                _check(
                    "admin_manifest",
                    "管理员需求",
                    "warning",
                    "程序清单里写着必须管理员运行（requireAdministrator）。翻译工具要挂它的话，"
                    "Luna 也得用管理员开，不然 HOOK 注入会静默失败。",
                    "游戏和 Luna 用同一权限级别启动；能不管理员就别管理员，存档归属会乱。",
                    {"execution_level": level},
                )
            )
        elif level == "highestAvailable":
            checks.append(
                _check(
                    "admin_manifest",
                    "管理员需求",
                    "info",
                    "清单写的是 highestAvailable，有管理员就用管理员——"
                    "注意和 Luna 的权限级别保持一致。",
                    "",
                    {"execution_level": level},
                )
            )
        elif level:
            checks.append(
                _check(
                    "admin_manifest",
                    "管理员需求",
                    "ok",
                    f"清单写着 {level}，普通权限就能跑。",
                    "",
                    {"execution_level": level},
                )
            )
        else:
            checks.append(
                _check(
                    "admin_manifest",
                    "管理员需求",
                    "info",
                    "清单里没看见权限声明（老游戏常这样，加壳的也搜不到）。"
                    "没看见不等于不需要——写 Program Files 之类的地方照样会被 UAC 拦。",
                    "",
                    {"execution_level": None, "manifest_scanned": pe.manifest_scanned},
                    verified=pe.manifest_scanned,
                )
            )
    elif main_rel:
        checks.append(
            _check(
                "admin_manifest",
                "管理员需求",
                "info",
                "主程序没解析成 PE，清单看不了。",
                "",
                {},
                verified=False,
            )
        )

    engine = detect_engine(root)
    engine_names = {
        "unity": "Unity",
        "rpgmaker": "RPG Maker",
        "kirikiri": "吉里吉里（KiriKiri）",
        "renpy": "Ren'Py",
        "tyranoscript": "TyranoScript",
        "wolf_rpg": "Wolf RPG",
        "nscripter": "NScripter",
        "artemis": "Artemis",
        "catsystem": "CatSystem",
        "majiro": "Majiro",
        "yuris": "YU-RIS",
        "livemaker": "LiveMaker",
        "bgi": "BGI/Ethornell",
        "qlie": "QLIE",
        "siglus": "Siglus",
        "advhd": "AdvHD",
        "unknown": "没认出来",
    }
    checks.append(
        _check(
            "engine",
            "游戏引擎",
            "ok" if engine != "unknown" else "info",
            f"引擎是 {engine_names[engine]}。"
            if engine != "unknown"
            else "引擎没认出来（自制引擎或特征不全，强特征库见 m3_translator/realtime.py），"
            "体检的通用项照常查，"
            "翻译走 Luna 自动 HOOK。",
            "",
            {"engine": engine},
        )
    )
    checks.append(_engine_file_check(engine, rels, main_rel, root))

    exe_parent = "/".join(main_rel.split("/")[:-1]) if main_rel else ""
    exe_dir_rels = {}
    all_by_name: dict[str, list[str]] = {}
    for rel in rel_files:
        name = rel.rsplit("/", 1)[-1].lower()
        all_by_name.setdefault(name, []).append(rel)
        if "/".join(rel.split("/")[:-1]) == exe_parent:
            exe_dir_rels[name] = rel
    checks += _dll_checks(pe, exe_dir_rels, all_by_name)

    save_dirs = [d for d in dirs if d.rsplit("/", 1)[-1].lower() in _SAVE_DIR_NAMES]
    save_files = [
        r
        for r in rel_files
        if r.lower().endswith(_SAVE_SUFFIXES) or r.rsplit("/", 1)[-1].lower() == "persistent"
    ]
    if save_dirs or save_files:
        checks.append(
            _check(
                "save_dir",
                "存档位置",
                "ok",
                f"存档在游戏目录里：{'、'.join(save_dirs[:3]) or save_files[0]}"
                f"（{len(save_files)} 个存档文件）。卸载/挪动之前记得单独备份。",
                "",
                {
                    "save_dirs": save_dirs,
                    "save_files": save_files[:20],
                    "save_file_count": len(save_files),
                },
            )
        )
    else:
        expected = {
            "unity": "Unity 多半把存档写到 AppData\\LocalLow\\<公司>\\<游戏>，不在游戏目录里",
            "renpy": "Ren'Py 通常写 game/saves，也会在 AppData\\Roaming\\RenPy 留一份",
            "rpgmaker": "RPG Maker 一般写游戏目录的 save/，没看到多半是还没玩过",
            "kirikiri": "吉里吉里一般写 savedata/，没看到多半是还没玩过",
        }.get(engine, "没看到存档目录，多半是还没玩过，或存档写在用户目录")
        checks.append(
            _check(
                "save_dir",
                "存档位置",
                "info",
                expected + "。",
                "第一次启动存个档之后再体检，备份范围就准了。",
                {"save_dirs": [], "save_file_count": 0},
            )
        )

    try:
        usage = disk_usage(root)
        free = usage.free
        gb = free / 1e9
        if free < 100 * 1024 * 1024:
            checks.append(
                _check(
                    "disk_space",
                    "磁盘空间",
                    "error",
                    f"这块盘只剩 {free / 1e6:.0f} MB，存档、截图、解压缓存都可能写不进去。",
                    "先清空间或把游戏挪到宽裕的盘。",
                    {"free_bytes": free},
                )
            )
        elif free < 1024**3:
            checks.append(
                _check(
                    "disk_space",
                    "磁盘空间",
                    "warning",
                    f"这块盘剩 {gb:.1f} GB，玩是够了，补丁和截图攒起来会紧。",
                    "",
                    {"free_bytes": free},
                )
            )
        else:
            checks.append(
                _check(
                    "disk_space",
                    "磁盘空间",
                    "ok",
                    f"这块盘还剩 {gb:.1f} GB。",
                    "",
                    {"free_bytes": free},
                )
            )
    except OSError:
        checks.append(
            _check("disk_space", "磁盘空间", "info", "读不到磁盘余量。", "", {}, verified=False)
        )

    partial = [r for r in rel_files if r.lower().endswith(_PARTIAL_SUFFIXES)]
    zero = [
        r for r, p in files if p.stat().st_size == 0 and p.suffix.lower() not in (".txt", ".md", "")
    ]
    inner_archives = [r for r in rel_files if r.lower().endswith(_ARCHIVE_SUFFIXES)]
    problems = []
    if partial:
        problems.append(f"{len(partial)} 个没下完的残片（{'、'.join(partial[:3])}）")
    if zero:
        problems.append(f"{len(zero)} 个 0 字节的数据文件（{'、'.join(zero[:3])}）")
    if problems:
        checks.append(
            _check(
                "incomplete_files",
                "文件完整性痕迹",
                "warning",
                "；".join(problems) + "。这是下载/解压没收尾的典型痕迹，游戏可能跑到一半才崩。",
                "重新解压或补下；确认没用的残片再手动清，体检不会替你删。",
                {
                    "partial": partial[:20],
                    "zero_byte": zero[:20],
                    "inner_archives": inner_archives[:20],
                },
            )
        )
    elif inner_archives:
        checks.append(
            _check(
                "incomplete_files",
                "文件完整性痕迹",
                "info",
                f"游戏里还留着 {len(inner_archives)} 个压缩包（{'、'.join(inner_archives[:3])}），"
                "可能是没拆的补丁，也可能只是没清的源包。",
                "确认补丁都装完了再启动。",
                {"inner_archives": inner_archives[:20]},
            )
        )
    else:
        checks.append(
            _check("incomplete_files", "文件完整性痕迹", "ok", "没有下载残片和 0 字节数据文件。")
        )

    if pe and pe.bits:
        # 老日文引擎（吉里吉里/NScripter/BGI/Siglus/AdvHD/CatSystem/Majiro/
        # YU-RIS/LiveMaker/QLIE/Artemis/Wolf）多为系统代码页时代产物，
        # 与 unknown 32 位同走转区提示；Unity/Ren'Py/Tyrano 一般不用。
        _locale_engines = {
            "kirikiri",
            "nscripter",
            "bgi",
            "siglus",
            "advhd",
            "catsystem",
            "majiro",
            "yuris",
            "livemaker",
            "qlie",
            "artemis",
            "wolf_rpg",
        }
        if engine in _locale_engines or (engine == "unknown" and pe.bits == 32):
            tool = (
                "Locale Emulator 就能转"
                if pe.bits == 32
                else "64 位要 Locale Remulator 或 Ntleas，Locale Emulator 用不了"
            )
            checks.append(
                _check(
                    "locale_hint",
                    "转区提示",
                    "info",
                    f"这类日文游戏不转区常乱码或直接报错。主程序 {pe.bits} 位，{tool}；"
                    "个别游戏还要连时区一起改。转区启动走 LEProc.exe 等外部进程直调，"
                    "不依赖右键菜单；64 位右键没有 LE 选项不代表没装上（C1/C4）。"
                    "生肉默认转区，汉化补丁版作者没写转区先不转（C2）。",
                    "乱码时先转区再怀疑补丁；工具探测与降级链见转区启动计划。",
                    {"bits": pe.bits, "engine": engine},
                    verified=False,
                )
            )
        elif engine == "rpgmaker" and pe.bits == 32:
            checks.append(
                _check(
                    "locale_hint",
                    "转区提示",
                    "info",
                    "老 RPG Maker 日文版偶尔要转区（32 位，Locale Emulator 即可），"
                    "中文系统下多数能直接跑，乱码了再转不迟。",
                    "",
                    {"bits": pe.bits, "engine": engine},
                    verified=False,
                )
            )
        else:
            checks.append(
                _check(
                    "locale_hint",
                    "转区提示",
                    "ok",
                    f"{engine_names[engine]} 这代一般不用转区。",
                    "",
                    {"bits": pe.bits, "engine": engine},
                )
            )
    # C6/C7 与典型失败形态（#35 定版小项）：静态判不了安装状态，
    # 如实 info + unverified，不给假绿灯；文案让用户能照着分型。
    checks.append(
        _check(
            "locale_runtime",
            "转区工具运行库",
            "info",
            "转区工具本身要运行库：Locale Emulator 需 .NET Framework，"
            "Locale Remulator 需 .NET Framework 4.8 + VC++ 运行库（C6）。"
            "装没装在注册表里，静态体检看不到；启动报 0xc0000135 多半就是缺它。",
            "缺了按位数装（32 位游戏装 x86 版 VC++）；转区计划里会带工具的运行库状态。",
            {"le": ".NET Framework", "lr": ".NET Framework 4.8 + VC++"},
            verified=False,
        )
    )
    checks.append(
        _check(
            "locale_garbled_types",
            "转区后仍乱码分型",
            "info",
            "转区后仍乱码分三型（C7）：(a) 文件名乱码多是解压编码问题，与解压编码联动，"
            "转区治不了；(b) 混合编码游戏转区解决不了，看补丁说明；"
            "(c) 字体名从注册表读的游戏 LE 可能无效，只能改系统区域"
            "（只提示、需重启、绝不自动改）。",
            "先对号入座再动手，别在三型之间乱试工具。",
            {},
            verified=False,
        )
    )
    checks.append(
        _check(
            "launch_failure_shapes",
            "典型启动失败形态",
            "info",
            "启动失败先认形态（C3）：有进程无窗口、只生成崩溃记录、点 exe 无反应，"
            "多半是路径含中文/日文/空格/特殊字符、文件被杀软隔离，或位数与转区工具对不上。",
            "对照上面路径、DLL、位数三项逐个排除；已知 LE 不兼容含 C# P/Invoke 调 C++ dll、"
            "部分 Livemaker 只认真日区、老旧安装程序，撞上直接降级 LR/Ntleas。",
            {},
            verified=False,
        )
    )
    return _report(
        root,
        checked_path if basis == "target" else None,
        engine,
        main_rel,
        pe,
        checks,
        basis=basis,
        checked_path=checked_path,
    )


def _report(root, target_path, engine, main_rel, pe, checks, *, basis="actual", checked_path=None):
    counts = {s: sum(1 for c in checks if c["severity"] == s) for s in SEVERITIES}
    overall = max((c["severity"] for c in checks), key=SEVERITIES.index, default="ok")
    blockers = [c["id"] for c in checks if c["severity"] == "error"]
    if blockers:
        summary = f"有 {len(blockers)} 项硬伤，修完再启动，不然大概率白等。"
    elif counts["warning"]:
        summary = f"能启动，但 {counts['warning']} 项警告值得先看一眼，论坛里的玄学多半藏在里面。"
    else:
        summary = "静态能查的都干净。真机那几项（杀软、运行库安装状态）体检看不到，列在清单里了。"
    return {
        "game_dir": str(root),
        "checked_path": checked_path or str(root),
        "path_basis": basis,
        "engine": engine,
        "main_exe": main_rel,
        "bits": pe.bits if pe else None,
        "arch": pe.arch if pe else None,
        "overall": overall,
        "summary": summary,
        "counts": counts,
        "blockers": blockers,
        "checks": checks,
        "manual_checks": MANUAL_CHECKS,
        "read_only": True,
    }
