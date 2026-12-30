"""转区启动（issue #35 二期，C1–C8 定版规格）。

Locale Emulator / Locale Remulator / Ntleas 一律当外部进程直调
（C4：LEProc.exe 带路径，不依赖右键菜单/注册表），不打包、不链接、
不静默下载。工具没装时只给官方发布页引导 + 哈希校验提醒。

降级链（C8 定版）：LE（仅 32 位）→ Locale Remulator → Ntleas →
改系统区域（最后手段，只提示、需重启、绝不自动改）。
64 位跳过 LE 直接 LR；32 位启动器可能拉起 64 位主程序（混合链）
时同样 LR 优先，因为 LE 的转区传不到 64 位子进程。

命令形态（上游核实，见 PR 说明）：
- LE：``LEProc.exe -runas <profile_guid> <exe> [args]``；无可用
  profile 且目标日区时退回裸路径形态（LE 自带默认 ja-JP profile）。
  profile 的 Parameter 非空会覆盖命令行 args——计划里明说并把
  被覆盖的参数列出来，绝不静默吞掉。
- LR：``LRProc.exe <profile_guid> <exe> [args]``。GUID 必须来自
  用户自己的 LRConfig.xml，不能编造；没有匹配区域的 profile 就
  跳过这一环并告诉用户去 LREditor 建。
- Ntleas：``ntleas.exe <exe> C<codepage> L<lcid> [F<font>] [A<args>]``。

Linux 能验的是探测、profile 解析、命令拼装、降级与失败分类；
真游戏转区后乱码消没消失、杀软隔离形态、管理员提升都归
Windows 真机（#40，Genna）。
"""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

# 区域表：codepage/LCID/时区是转区三件套。简中补丁默认仍走日区
# （#35 定版：繁中→台湾，简中/生肉→日区），zh-CN 只在用户显式选时用。
REGIONS = {
    "ja-JP": {
        "label": "日语（日本）",
        "codepage": 932,
        "lcid": 1041,
        "timezone": "Tokyo Standard Time",
        "font": "MS Gothic",
    },
    "zh-TW": {
        "label": "繁体中文（台湾）",
        "codepage": 950,
        "lcid": 1028,
        "timezone": "Taipei Standard Time",
        "font": "PMingLiU",
    },
    "zh-CN": {
        "label": "简体中文（中国）",
        "codepage": 936,
        "lcid": 2052,
        "timezone": "China Standard Time",
        "font": "SimSun",
    },
    "ko-KR": {
        "label": "韩语（韩国）",
        "codepage": 949,
        "lcid": 1042,
        "timezone": "Korea Standard Time",
        "font": "Gulim",
    },
}

VARIANTS = ("raw", "patched_cht", "patched_chs", "patched", "unknown")
MODES = ("auto", "direct", "locale")
TOOL_IDS = ("le", "lr", "ntleas")

_TOOL_SPECS = {
    "le": {
        "name": "Locale Emulator",
        "exe": "LEProc.exe",
        "env": "GG_AGENT_LEPROC",
        "config": "LEConfig.xml",
        "subdirs": ("Locale Emulator", "LocaleEmulator", "LE"),
        # 缺了就跑不起来，多半是杀软隔离（C5）；LEGUI 缺了只是没法改 profile
        "critical": ("LocaleEmulator.dll", "LoaderDll.dll", "LECommonLibrary.dll"),
        "optional": ("LEGUI.exe",),
        "runtime": ".NET Framework",
        "official_url": "https://github.com/xupefei/Locale-Emulator/releases",
        "note": "只支持 32 位目标；上游已归档停更（最新 v2.5.0.1），Win11 能否用看真机与降级链。",
    },
    "lr": {
        "name": "Locale Remulator",
        "exe": "LRProc.exe",
        "env": "GG_AGENT_LRPROC",
        "config": "LRConfig.xml",
        "subdirs": ("Locale Remulator", "LocaleRemulator", "LR"),
        "critical": ("LRHookx32.dll", "LRHookx64.dll"),
        "optional": ("LREditor.exe", "LRSubMenus.dll"),
        "runtime": ".NET Framework 4.8 + VC++ 运行库",
        "official_url": "https://github.com/InWILL/Locale_Remulator/releases",
        "note": "原生支持 64 位；调用必须带 LRConfig.xml 里真实存在的 profile GUID。",
    },
    "ntleas": {
        "name": "Ntleas",
        "exe": "ntleas.exe",
        "env": "GG_AGENT_NTLEAS",
        "config": None,
        "subdirs": ("ntleas", "ntlea", "Ntleas"),
        "critical": (),
        "optional": ("ntleasWin.exe",),
        "runtime": "无 .NET 依赖（原生程序）",
        "official_url": None,
        "note": "官方站已关闭、没有可核实的官方下载源；只用你自己已有的副本，不从陌生站点下。",
    },
}

_PROFILE_CAP = 1 << 20  # profile XML 是小文件，超大当坏配置不整读


def default_region(variant: str) -> str:
    """区域按版本选：繁中补丁转台湾区域，其余默认日区（#35 定版）。"""
    return "zh-TW" if variant == "patched_cht" else "ja-JP"


def resolve_mode(mode: str, variant: str) -> tuple[str, str]:
    """C2 默认策略：生肉默认转区，补丁版作者没写转区先不转。"""
    if mode in ("direct", "locale"):
        return mode, "用户显式选择"
    if variant == "raw":
        return "locale", "生肉默认转区（C2）"
    if variant.startswith("patched"):
        return "direct", "汉化/机翻补丁版作者未写转区则先不转，误转可能无文字或报错（C2）"
    return "direct", "版本类型未知，先直启；乱码再转区不迟（C2）"


# ---------------------------------------------------------------------------
# profile 解析（LEConfig.xml / LRConfig.xml，只读）
# ---------------------------------------------------------------------------
def parse_profiles(config_path: str | Path) -> tuple[list[dict], str | None]:
    """解析 LE/LR 的 profile XML。返回 (profiles, error)。

    配置文件是用户机器上的外部数据：限大小、拒 DOCTYPE/ENTITY
    （实体展开攻击），解析失败如实报 error 不猜。
    """
    path = Path(config_path)
    try:
        raw = path.read_bytes()
    except OSError as e:
        return [], f"读不了 {path.name}：{e.strerror or e}"
    if len(raw) > _PROFILE_CAP:
        return [], f"{path.name} 超过 1MB，不像正常 profile 配置，拒绝解析"
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        return [], f"{path.name} 带 DOCTYPE/ENTITY 声明，拒绝解析（防实体展开）"
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        return [], f"{path.name} 不是合法 XML：{e}"
    profiles = []
    for el in root.iter("Profile"):
        fields = {child.tag: (child.text or "").strip() for child in el}
        guid = (el.get("Guid") or fields.get("Guid") or "").strip()
        if not guid:
            continue
        profiles.append(
            {
                "guid": guid,
                "name": (el.get("Name") or fields.get("Name") or "").strip(),
                "location": fields.get("Location", ""),
                "timezone": fields.get("Timezone", ""),
                "parameter": fields.get("Parameter", fields.get("Parameters", "")),
                "run_as_admin": fields.get("RunAsAdmin", "").lower() == "true",
                "codepage": fields.get("CodePage", ""),
                "lcid": fields.get("LCID", ""),
            }
        )
    return profiles, None


def _profile_matches(profile: dict, region: str) -> bool:
    spec = REGIONS[region]
    if profile["location"].lower() == region.lower():
        return True
    # LR 的 profile 可能只写 CodePage/LCID 不写 Location
    return profile["codepage"] == str(spec["codepage"]) or profile["lcid"] == str(spec["lcid"])


def _pick_profile(profiles: list[dict], region: str, *, args, timezone, guid=None):
    """挑匹配区域的 profile。传了 args 就优先 Parameter 为空的，
    免得参数被 profile 覆盖（LE 的已知行为）；时区对得上的优先。"""
    if guid:
        found = next((p for p in profiles if p["guid"].lower() == guid.lower()), None)
        if found is not None:
            return found
        # GUID 是另一个工具的 profile（每游戏记忆共用一列）时回落按区域挑，
        # 不因为 GUID 对不上就把这一环误杀
    candidates = [p for p in profiles if _profile_matches(p, region)]
    if not candidates:
        return None

    def rank(p):
        return (
            0 if (not args or not p["parameter"]) else 1,
            0 if (not timezone or p["timezone"] == timezone) else 1,
        )

    return sorted(candidates, key=rank)[0]


# ---------------------------------------------------------------------------
# 工具探测
# ---------------------------------------------------------------------------
def _common_dirs(environ: dict, platform: str) -> list[Path]:
    dirs: list[Path] = []
    for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA", "USERPROFILE"):
        value = environ.get(key)
        if value:
            dirs.append(Path(value))
    if platform == "win32":
        dirs += [Path(r"C:\LocaleEmulator"), Path(r"C:\Locale Remulator"), Path(r"C:\ntleas")]
    return dirs


def _find_in_dirs(spec: dict, dirs: list[Path]) -> Path | None:
    for base in dirs:
        candidates = [base / spec["exe"], *(base / sub / spec["exe"] for sub in spec["subdirs"])]
        if spec["exe"] == "ntleas.exe":
            # Ntleas 本体在 x86/x64 子目录里，根目录只有 ntleasWin.exe
            candidates += [base / bits_dir / spec["exe"] for bits_dir in ("x86", "x64")] + [
                base / sub / bits_dir / spec["exe"]
                for sub in spec["subdirs"]
                for bits_dir in ("x86", "x64")
            ]
        for candidate in candidates:
            if candidate.is_file():
                return candidate
    return None


def _ntleas_variants(path: Path) -> dict[str, str]:
    """Ntleas 按位数分 x86/x64 两份。path 可能是任一份或根目录。"""
    variants: dict[str, str] = {}
    roots = [path.parent, path.parent.parent] if path.is_file() else [path]
    for root in roots:
        for bits, sub in (("32", "x86"), ("64", "x64")):
            candidate = root / sub / "ntleas.exe"
            if candidate.is_file():
                variants.setdefault(bits, str(candidate))
    if path.is_file() and not variants:
        # 单份拷贝看不出位数，两个位数都先认它，真机失败再降级
        variants = {"32": str(path), "64": str(path)}
    elif path.is_file():
        parent_name = path.parent.name.lower()
        if parent_name in ("x86", "x64"):
            variants.setdefault("32" if parent_name == "x86" else "64", str(path))
    return variants


def _windows_runtime_status(tool_id: str) -> dict:
    """C6 运行库体检的 Windows 半边：读注册表。Linux 上如实 unknown。

    这段只在 win32 执行，Linux 开发机验不了，归 #40 真机清单。
    """
    requirement = _TOOL_SPECS[tool_id]["runtime"]
    if sys.platform != "win32" or tool_id == "ntleas":
        return {"requirement": requirement, "status": "unknown", "verified": False}
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full",
        ) as key:
            release = winreg.QueryValueEx(key, "Release")[0]
        dotnet_ok = release >= 461808  # .NET Framework 4.7.2+；LR 要 4.8（528040）
        if tool_id == "lr":
            dotnet_ok = release >= 528040
        return {
            "requirement": requirement,
            "status": "ok" if dotnet_ok else "missing",
            "verified": True,
            "dotnet_release": release,
            "detail": "VC++ 运行库安装状态未查，缺失时按失败分类提示装",
        }
    except OSError:
        return {"requirement": requirement, "status": "missing", "verified": True}


def detect_locale_tools(
    *,
    configured: dict | None = None,
    search_dirs: list | None = None,
    environ: dict | None = None,
    platform: str | None = None,
    which=shutil.which,
) -> dict:
    """探测 LE/LR/Ntleas 是否已安装、文件齐不齐、有哪些 profile。

    查找顺序：显式配置（参数 > GG_AGENT_LEPROC 等环境变量）→
    GG_AGENT_LOCALE_TOOL_DIRS → PATH → 常见安装目录。只读探测，
    不下载、不执行工具本体。
    """
    environ = os.environ if environ is None else environ
    platform = platform or sys.platform
    configured = configured or {}
    dirs = [Path(d) for d in (search_dirs or [])]
    raw_dirs = environ.get("GG_AGENT_LOCALE_TOOL_DIRS", "")
    if raw_dirs:
        sep = ";" if platform == "win32" else os.pathsep
        dirs += [Path(d) for d in raw_dirs.split(sep) if d.strip()]
    dirs += _common_dirs(environ, platform)

    tools = []
    for tool_id in TOOL_IDS:
        spec = _TOOL_SPECS[tool_id]
        entry = {
            "id": tool_id,
            "name": spec["name"],
            "found": False,
            "path": None,
            "source": None,
            "paths_by_bits": {},
            "companions": {"present": [], "missing_critical": [], "missing_optional": []},
            "profiles": [],
            "config_path": None,
            "config_missing": False,
            "profile_error": None,
            "runtime": _windows_runtime_status(tool_id),
            "official_url": spec["official_url"],
            "note": spec["note"],
            "download_guidance": (
                "未检测到。GG-Agent 不随包分发、不静默下载转区工具；"
                + (
                    f"请到官方发布页 {spec['official_url']} 下载，"
                    "下载后对照发布页的哈希校验再解压，许可证以官方仓库为准。"
                    if spec["official_url"]
                    else "该工具没有可核实的官方下载源，只使用你自己已有的副本，"
                    "不要从陌生站点下载来历不明的版本。"
                )
            ),
        }
        path: Path | None = None
        explicit = configured.get(tool_id) or environ.get(spec["env"])
        if explicit:
            candidate = Path(explicit)
            if candidate.is_dir():
                candidate = candidate / spec["exe"]
                if not candidate.is_file() and tool_id == "ntleas":
                    candidate = Path(explicit) / "x86" / spec["exe"]
            if candidate.is_file():
                path, entry["source"] = candidate, "configured"
            else:
                entry["configured_invalid"] = str(explicit)
        if path is None:
            found = _find_in_dirs(spec, dirs)
            if found:
                path, entry["source"] = found, "search_dirs"
        if path is None and which is not None:
            on_path = which(spec["exe"]) or which(spec["exe"].lower())
            if on_path:
                path, entry["source"] = Path(on_path), "path"
        if path is None:
            tools.append(entry)
            continue
        entry["found"] = True
        entry["path"] = str(path)
        if tool_id == "ntleas":
            entry["paths_by_bits"] = _ntleas_variants(path)
        home = path.parent
        # Ntleas 的 ntleasWin 在根目录，exe 在 x86/x64 子目录，两边都看
        homes = [home, home.parent]
        for name in spec["critical"]:
            bucket = "present" if any((h / name).is_file() for h in homes) else "missing_critical"
            entry["companions"][bucket].append(name)
        for name in spec["optional"]:
            bucket = "present" if any((h / name).is_file() for h in homes) else "missing_optional"
            entry["companions"][bucket].append(name)
        if spec["config"]:
            config = home / spec["config"]
            if config.is_file():
                entry["config_path"] = str(config)
                entry["profiles"], entry["profile_error"] = parse_profiles(config)
            else:
                entry["config_missing"] = True
        tools.append(entry)
    return {"tools": tools, "regions": REGIONS}


# ---------------------------------------------------------------------------
# 启动计划：选工具、拼命令、降级链
# ---------------------------------------------------------------------------
def _attempt(tool, status, reason_code, message, command=None, profile=None, warnings=None):
    return {
        "tool": tool,
        "status": status,  # ready / skipped
        "reason_code": reason_code,
        "message": message,
        "command": command,
        "profile": profile,
        "warnings": warnings or [],
    }


def _le_attempt(tool, exe, bits, region, timezone, args, profile_guid):
    if bits == 64:
        return _attempt(
            "le",
            "skipped",
            "bits_64",
            "Locale Emulator 只支持 32 位，64 位程序右键没有 LE 选项不代表没装上（C1）；"
            "这一环跳过，走 Locale Remulator。",
        )
    if bits != 32:
        return _attempt(
            "le",
            "skipped",
            "bits_unknown",
            "主程序位数没判出来，不敢用只认 32 位的 Locale Emulator，先走 Locale Remulator。",
        )
    missing = tool["companions"]["missing_critical"]
    if missing:
        return _attempt(
            "le",
            "skipped",
            "companion_missing",
            f"Locale Emulator 目录缺 {'、'.join(missing)}，多半被杀软隔离了（C5）。"
            "先去隔离区恢复并把 LE 目录加白名单，不要全关杀软；这一环先降级。",
        )
    profile = _pick_profile(
        tool["profiles"], region, args=args, timezone=timezone, guid=profile_guid
    )
    warnings = []
    if profile is None and tool["profiles"]:
        return _attempt(
            "le",
            "skipped",
            "profile_missing",
            f"LEConfig.xml 里没有 {REGIONS[region]['label']} 的 profile。"
            "先用 LEGUI 建一个对应区域的 profile（Parameter 留空），或降级到下一环。",
        )
    if profile is None:
        if region != "ja-JP":
            return _attempt(
                "le",
                "skipped",
                "profile_missing",
                "没读到 LE 的 profile 配置，裸路径形态只能用 LE 默认的日区 profile，"
                f"对不上你要的 {REGIONS[region]['label']}；先用 LEGUI 建 profile，或降级。",
            )
        warnings.append(
            "没读到 LEConfig.xml，用 LEProc 裸路径形态走 LE 默认日区 profile，未经真机确认。"
        )
        return _attempt(
            "le",
            "ready",
            "ok",
            "LEProc.exe 直调（默认日区 profile）",
            [tool["path"], exe, *args],
            warnings=warnings,
        )
    command = [tool["path"], "-runas", profile["guid"], exe]
    if profile["parameter"] and args:
        # 上游行为：Parameter 非空覆盖命令行 args。明说，不静默吞。
        warnings.append(
            f"所选 LE profile「{profile['name'] or profile['guid']}」的 Parameter 非空"
            f"（{profile['parameter']}），会覆盖命令行参数 {' '.join(args)}，"
            "本次不传命令行参数；要传参先在 LEGUI 里把该 profile 的 Parameter 清空。"
        )
    else:
        command += list(args)
    if timezone and profile["timezone"] and profile["timezone"] != timezone:
        warnings.append(
            f"profile 时区是 {profile['timezone']}，与期望的 {timezone} 不一致，"
            "查时区的游戏可能仍报错；改 profile 时区或换 profile。"
        )
    return _attempt(
        "le",
        "ready",
        "ok",
        "LEProc.exe -runas 直调（C4，不走右键菜单）",
        command,
        profile=profile,
        warnings=warnings,
    )


def _lr_attempt(tool, exe, bits, region, timezone, args, profile_guid):
    missing = tool["companions"]["missing_critical"]
    needed_hook = {32: "LRHookx32.dll", 64: "LRHookx64.dll"}.get(bits)
    if needed_hook and needed_hook in missing:
        return _attempt(
            "lr",
            "skipped",
            "companion_missing",
            f"Locale Remulator 目录缺 {needed_hook}，多半被杀软隔离（C5）。"
            "先去隔离区恢复并把 LR 目录加白名单；这一环先降级。",
        )
    profile = _pick_profile(
        tool["profiles"], region, args=args, timezone=timezone, guid=profile_guid
    )
    if profile is None:
        detail = (
            f"LRConfig.xml 里没有 {REGIONS[region]['label']} 的 profile"
            if tool["profiles"]
            else "没读到 LRConfig.xml 的 profile"
        )
        return _attempt(
            "lr",
            "skipped",
            "profile_missing",
            f"{detail}。LRProc 必须带真实存在的 profile GUID，不能编造；"
            "先用 LREditor 建一个对应区域的 profile，或降级到 Ntleas。",
        )
    warnings = []
    if missing:
        warnings.append(f"LR 目录还缺 {'、'.join(missing)}（本次位数用不到，先记着）。")
    if args:
        warnings.append("LRProc 尾随参数是否原样传给游戏未经真机确认（#40 待验）。")
    if profile["parameter"] and args:
        warnings.append(
            "所选 LR profile 带 Parameter，是否覆盖命令行参数未经真机确认；参数没生效时先查这里。"
        )
    if timezone and profile["timezone"] and profile["timezone"] != timezone:
        warnings.append(f"profile 时区是 {profile['timezone']}，与期望的 {timezone} 不一致。")
    return _attempt(
        "lr",
        "ready",
        "ok",
        "LRProc.exe 带 profile GUID 直调",
        [tool["path"], profile["guid"], exe, *args],
        profile=profile,
        warnings=warnings,
    )


def _ntleas_attempt(tool, exe, region, args):
    variants = tool["paths_by_bits"] or {}
    # 位数在调用方已按链顺序处理；这里拿到的是选好的路径或 None
    path = variants.get("_selected")
    if not path:
        return _attempt(
            "ntleas",
            "skipped",
            "bits_variant_missing",
            "Ntleas 没有与主程序位数对应的那份（x86/x64），这一环跳过。",
        )
    spec = REGIONS[region]
    command = [path, exe, f"C{spec['codepage']}", f"L{spec['lcid']}", f"F{spec['font']}"]
    warnings = ["Ntleas 是降级链的报错兜底环，时区不随转区改；查时区的游戏可能仍报错。"]
    if args:
        command.append("A" + subprocess.list2cmdline(list(args)))
        warnings.append("Ntleas 的 A 参数拼法未经真机确认（#40 待验），参数没生效时先查这里。")
    return _attempt(
        "ntleas", "ready", "ok", "ntleas.exe 直调（代码页+区域+字体）", command, warnings=warnings
    )


def build_launch_plan(
    *,
    exe_path: str,
    bits: int | None,
    tools: list[dict],
    mode: str = "auto",
    variant: str = "unknown",
    region: str | None = None,
    timezone: str | None = None,
    args=(),
    preferred_tool: str | None = None,
    exclude_tools=(),
    profile_guid: str | None = None,
    run_as_admin: bool = False,
    mixed_chain: bool = False,
) -> dict:
    """拼一份启动计划：模式、区域、降级链每一环的命令或跳过原因。

    只拼计划不执行。selected 是第一个 ready 的环；全跳过时给
    系统区域提示（只提示不自动改，C8）。
    """
    if mode not in MODES:
        raise ValueError(f"mode 必须是 {'/'.join(MODES)}")
    if variant not in VARIANTS:
        raise ValueError(f"variant 必须是 {'/'.join(VARIANTS)}")
    region = region or default_region(variant)
    if region not in REGIONS:
        raise ValueError(f"region 必须是 {'/'.join(REGIONS)}")
    timezone = timezone or REGIONS[region]["timezone"]
    resolved_mode, mode_reason = resolve_mode(mode, variant)
    args = list(args)
    by_id = {t["id"]: t for t in tools}
    warnings: list[str] = []
    attempts: list[dict] = []

    if resolved_mode == "direct":
        attempts.append(_attempt("direct", "ready", "ok", "直接启动，不转区", [exe_path, *args]))
    else:
        # C8 降级链；混合链（32 拉 64）与 64 位都 LR 优先
        order = ["lr", "ntleas", "le"] if (bits == 64 or mixed_chain) else ["le", "lr", "ntleas"]
        if mixed_chain and bits == 32:
            warnings.append(
                "目录里同时有 64 位候选程序，疑似 32 位启动器拉 64 位主程序："
                "LE 的转区传不到 64 位子进程，降级链改 LR 优先。"
            )
        if preferred_tool in TOOL_IDS and preferred_tool in order:
            order.remove(preferred_tool)
            order.insert(0, preferred_tool)
            warnings.append(f"按每游戏记忆/用户选择优先试 {_TOOL_SPECS[preferred_tool]['name']}。")
        for tool_id in order:
            tool = by_id.get(tool_id) or {"id": tool_id, "found": False}
            if tool_id in exclude_tools:
                attempts.append(
                    _attempt(
                        tool_id, "skipped", "excluded", "这一环刚失败过或被用户排除，降级到下一环。"
                    )
                )
                continue
            if not tool.get("found"):
                attempts.append(
                    _attempt(
                        tool_id,
                        "skipped",
                        "not_installed",
                        f"没检测到 {_TOOL_SPECS[tool_id]['name']}。"
                        + (tool.get("download_guidance") or ""),
                    )
                )
                continue
            if tool_id == "le":
                attempt = _le_attempt(tool, exe_path, bits, region, timezone, args, profile_guid)
            elif tool_id == "lr":
                attempt = _lr_attempt(tool, exe_path, bits, region, timezone, args, profile_guid)
            else:
                variants = dict(tool.get("paths_by_bits") or {})
                variants["_selected"] = variants.get(str(bits)) or (
                    variants.get("32") if bits is None else None
                )
                attempt = _ntleas_attempt(
                    {**tool, "paths_by_bits": variants}, exe_path, region, args
                )
            attempts.append(attempt)

    selected = next((a for a in attempts if a["status"] == "ready"), None)
    system_locale_hint = None
    if resolved_mode == "locale" and selected is None:
        system_locale_hint = (
            f"转区工具这一链都用不了。最后手段是把系统区域改成{REGIONS[region]['label']}"
            "（控制面板→区域→管理→更改系统区域设置），需要重启且会影响所有非 Unicode 程序；"
            "GG-Agent 只提示、绝不自动改系统设置（C8）。"
        )
    if run_as_admin:
        profile_admin = bool(
            selected and selected.get("profile") and selected["profile"].get("run_as_admin")
        )
        if not profile_admin:
            warnings.append(
                "要求管理员运行：Windows 上会走 UAC 提权启动；翻译/HOOK 工具也要同权限，"
                "存档归属可能与普通权限不一致。提权路径未经真机确认（#40）。"
            )
    return {
        "mode": resolved_mode,
        "mode_reason": mode_reason,
        "variant": variant,
        "region": region,
        "region_label": REGIONS[region]["label"],
        "timezone": timezone,
        "bits": bits,
        "exe": exe_path,
        "args": args,
        "run_as_admin": run_as_admin,
        "attempts": attempts,
        "selected_tool": selected["tool"] if selected else None,
        "command": selected["command"] if selected else None,
        "warnings": warnings,
        "system_locale_hint": system_locale_hint,
        "garbled_hints": [
            "转区后文件名仍乱码：多半是解压时编码就错了，重新按 GBK/Shift-JIS 解压（C7a）。",
            "转区后部分文字乱码：混合编码游戏转区解决不了，要看补丁说明（C7b）。",
            "字体名从注册表读的游戏 LE 可能无效，只能改系统区域（C7c，只提示不自动改）。",
        ]
        if resolved_mode == "locale"
        else [],
    }


# ---------------------------------------------------------------------------
# 失败分类（人话 + 下一步）
# ---------------------------------------------------------------------------
_FAILURE_RULES = [
    (
        re.compile(r"enum.*parse|parse.*error", re.I),
        "profile_parse_error",
        "转区工具解析 profile/枚举值失败（LE 的已知形态）。",
        "降级到 Locale Remulator 或 Ntleas；或删掉坏 profile 用 LEGUI 重建。",
    ),
    (
        re.compile(r"0xc0000135|dll.*not found|找不到.*dll|缺失.*dll", re.I),
        "runtime_missing",
        "缺运行库 DLL（0xc0000135 典型形态）：LE 要 .NET Framework，LR 要 .NET 4.8 + VC++（C6）。",
        "按位数装运行库（32 位游戏装 x86 版）；装完重试同一环。",
    ),
    (
        re.compile(r"time ?zone not found|时区.*(找不到|无效)", re.I),
        "timezone_invalid",
        "profile 里的时区名系统不认（Time Zone Not Found）。",
        "把 profile 时区改成系统认的名字（如 Tokyo Standard Time），或换 profile。",
    ),
    (
        re.compile(r"localeemulator\.dll|lrhook|quarantin|隔离|virus|病毒|threat", re.I),
        "antivirus_blocked",
        "转区工具的注入 DLL 疑似被杀软隔离/拦截（C5）。",
        "去隔离区恢复并把工具目录+游戏目录加白名单，不要全关杀软；或降级下一环。",
    ),
    (
        re.compile(r"0xc000007b|bad image|不是有效的.*应用程序", re.I),
        "bits_mismatch",
        "位数不匹配（0xc000007b）：工具与目标程序位数对不上，或 32 位启动器拉了 64 位主程序。",
        "64 位改用 Locale Remulator；混合链也直接 LR。",
    ),
    (
        re.compile(r"access.*denied|拒绝访问|permission|权限", re.I),
        "permission_denied",
        "权限被拒：游戏要管理员而工具是普通权限（或反过来），HOOK 会静默失败。",
        "游戏与转区/翻译工具用同一权限级别启动；能不管理员就别管理员。",
    ),
]


def classify_failure(text: str = "", exit_code: int | None = None) -> dict:
    """把工具报错/退出码映射成人话。认不出就说认不出，不猜。"""
    haystack = f"{text} {exit_code if exit_code is not None else ''}"
    for pattern, kind, message, suggestion in _FAILURE_RULES:
        if pattern.search(haystack):
            return {"kind": kind, "message": message, "suggestion": suggestion}
    return {
        "kind": "unknown",
        "message": "没认出这个失败形态。" + (f"退出码 {exit_code}。" if exit_code else ""),
        "suggestion": "先看启动前体检的路径/文件完整性项；典型形态是有进程无窗口、"
        "只生成崩溃记录、点 exe 无反应，多半是路径含中文/空格或文件被隔离。",
    }


# ---------------------------------------------------------------------------
# 执行（降级链真跑）
# ---------------------------------------------------------------------------
def _shell_execute_admin(command: list[str], cwd: str) -> None:
    """Windows UAC 提权启动。只在 win32 调用，Linux 验不了，归 #40。"""
    import ctypes

    params = subprocess.list2cmdline(command[1:])
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", command[0], params, cwd, 1)
    if rc <= 32:
        raise OSError(f"ShellExecuteW runas 失败，返回码 {rc}")


def execute_plan(
    plan: dict,
    *,
    cwd: str,
    wait_seconds: float = 1.0,
    popen=subprocess.Popen,
    platform: str | None = None,
    admin_launcher=None,
    on_direct_running=None,
) -> dict:
    """按降级链依次真启动：工具进程在宽限期内非零退出就降级下一环。

    LEProc/LRProc 拉起游戏后自己会退出（退出码 0）；宽限期后还活着
    也算已启动（不杀它）。直启时可通过 on_direct_running 跟踪子进程；
    转区工具只报工具本身的 pid，不推断游戏子进程。
    """
    platform = platform or sys.platform
    tried = []
    for attempt in plan["attempts"]:
        if attempt["status"] != "ready":
            continue
        command = attempt["command"]
        profile_admin = bool(attempt.get("profile") and attempt["profile"].get("run_as_admin"))
        try:
            if plan.get("run_as_admin") and not profile_admin and platform == "win32":
                (admin_launcher or _shell_execute_admin)(command, cwd)
                tried.append(
                    {
                        "tool": attempt["tool"],
                        "status": "launched_admin",
                        "exit_code": None,
                        "pid": None,
                    }
                )
                return {
                    "launched": True,
                    "tool": attempt["tool"],
                    "pid": None,
                    "command": command,
                    "tried": tried,
                }
            proc = popen(command, cwd=cwd)
        except OSError as e:
            tried.append(
                {
                    "tool": attempt["tool"],
                    "status": "spawn_failed",
                    "exit_code": None,
                    "pid": None,
                    "classification": classify_failure(str(e)),
                }
            )
            continue
        try:
            exit_code = proc.wait(timeout=wait_seconds)
        except subprocess.TimeoutExpired:
            # 只把仍在运行的直启进程交给记账端，不把转区启动器当作游戏。
            if attempt["tool"] == "direct" and on_direct_running is not None:
                on_direct_running(proc)
            tried.append(
                {
                    "tool": attempt["tool"],
                    "status": "launched_running",
                    "exit_code": None,
                    "pid": proc.pid,
                }
            )
            return {
                "launched": True,
                "tool": attempt["tool"],
                "pid": proc.pid,
                "command": command,
                "tried": tried,
            }
        if exit_code == 0:
            tried.append(
                {
                    "tool": attempt["tool"],
                    "status": "launched_exited_zero",
                    "exit_code": 0,
                    "pid": proc.pid,
                }
            )
            return {
                "launched": True,
                "tool": attempt["tool"],
                "pid": proc.pid,
                "command": command,
                "tried": tried,
            }
        tried.append(
            {
                "tool": attempt["tool"],
                "status": "failed",
                "exit_code": exit_code,
                "pid": proc.pid,
                "classification": classify_failure("", exit_code),
            }
        )
    return {
        "launched": False,
        "tool": None,
        "pid": None,
        "command": None,
        "tried": tried,
        "system_locale_hint": plan.get("system_locale_hint"),
    }


# ---------------------------------------------------------------------------
# 每游戏记忆（launch_profiles 表，迁移 007）
# ---------------------------------------------------------------------------
PROFILE_FIELDS = (
    "mode",
    "variant",
    "region",
    "timezone",
    "tool",
    "profile_guid",
    "args",
    "run_as_admin",
    "exe",
)


def get_launch_profile(conn: sqlite3.Connection, game_key: str) -> dict | None:
    row = conn.execute("SELECT * FROM launch_profiles WHERE game_key=?", (game_key,)).fetchone()
    if row is None:
        return None
    import json

    data = dict(row)
    data["args"] = json.loads(data.pop("args_json") or "[]")
    data["run_as_admin"] = bool(data["run_as_admin"])
    return data


def save_launch_profile(conn: sqlite3.Connection, game_key: str, fields: dict) -> dict:
    """存每游戏的区域/时区/工具/参数记忆。只认白名单字段，值先校验。"""
    import json

    clean: dict = {}
    for key, value in fields.items():
        if key not in PROFILE_FIELDS:
            raise ValueError(f"launch profile 不认字段 {key}")
        clean[key] = value
    if clean.get("mode") is not None and clean["mode"] not in MODES:
        raise ValueError(f"mode 必须是 {'/'.join(MODES)}")
    if clean.get("variant") is not None and clean["variant"] not in VARIANTS:
        raise ValueError(f"variant 必须是 {'/'.join(VARIANTS)}")
    if clean.get("region") is not None and clean["region"] not in REGIONS:
        raise ValueError(f"region 必须是 {'/'.join(REGIONS)}")
    if clean.get("tool") is not None and clean["tool"] not in TOOL_IDS:
        raise ValueError(f"tool 必须是 {'/'.join(TOOL_IDS)}")
    args = clean.get("args")
    if args is not None and (
        not isinstance(args, list) or not all(isinstance(a, str) and "\x00" not in a for a in args)
    ):
        raise ValueError("args 必须是字符串列表")
    existing = get_launch_profile(conn, game_key) or {}
    merged = {**existing, **clean}
    conn.execute(
        """INSERT INTO launch_profiles
           (game_key, mode, variant, region, timezone, tool, profile_guid,
            args_json, run_as_admin, exe, last_tool, last_outcome, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?, datetime('now'))
           ON CONFLICT(game_key) DO UPDATE SET
             mode=excluded.mode, variant=excluded.variant, region=excluded.region,
             timezone=excluded.timezone, tool=excluded.tool,
             profile_guid=excluded.profile_guid, args_json=excluded.args_json,
             run_as_admin=excluded.run_as_admin, exe=excluded.exe,
             updated_at=datetime('now')""",
        (
            game_key,
            merged.get("mode"),
            merged.get("variant"),
            merged.get("region"),
            merged.get("timezone"),
            merged.get("tool"),
            merged.get("profile_guid"),
            json.dumps(merged.get("args") or [], ensure_ascii=False),
            1 if merged.get("run_as_admin") else 0,
            merged.get("exe"),
            existing.get("last_tool"),
            existing.get("last_outcome"),
        ),
    )
    conn.commit()
    return get_launch_profile(conn, game_key)


def record_launch_outcome(
    conn: sqlite3.Connection, game_key: str, tool: str | None, outcome: str
) -> dict | None:
    """记成功方案：下次优先试上次成功的工具（每游戏记忆的一部分）。"""
    if outcome not in ("success", "failure"):
        raise ValueError("outcome 必须是 success/failure")
    if get_launch_profile(conn, game_key) is None:
        save_launch_profile(conn, game_key, {})
    conn.execute(
        "UPDATE launch_profiles SET last_tool=?, last_outcome=?, updated_at=datetime('now') "
        "WHERE game_key=?",
        (tool, outcome, game_key),
    )
    conn.commit()
    return get_launch_profile(conn, game_key)
