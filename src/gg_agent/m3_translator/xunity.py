"""Unity 游戏自动装 BepInEx + XUnity.AutoTranslator 的判定与安装（issue #36）。

Linux 侧能真验的是「判定 + 选包 + 本地包安全落盘」这一段：

- 后端判定：IL2CPP 看根目录 ``GameAssembly.dll`` / ``<游戏>_Data/il2cpp_data``，
  Mono 看 ``<游戏>_Data/Managed/Assembly-CSharp.dll``（或 Managed 下的
  UnityEngine.dll）/ ``MonoBleedingEdge``。两者同时出现是残留/拼凑目录，
  标冲突不猜；两者都没有标 unknown 不猜。选错包的后果是 Doorstop 静默
  不加载、没有任何报错，所以判定宁可拦下也不许错装。
- 选包：Mono → BepInEx 5 + ``XUnity.AutoTranslator-BepInEx``；
  IL2CPP → BepInEx 6（Unity.IL2CPP bleeding-edge）+
  ``XUnity.AutoTranslator-BepInEx-IL2CPP``；位数按主 exe 的 PE machine
  读（x86/x64 必须与游戏一致，错位同样静默失败）。不硬编码版本号与
  哈希：计划只给官方来源与包名形态，下载后校验哈希是安装前置步骤，
  版本钉死等 Windows 真机（Genna）实测组合后再定。
- 已有加载器：认 BepInEx 5/6（core 下的特征 DLL）、已装 XUnity、
  ReiPatcher、MelonLoader、来历不明的 winhttp.dll、被禁用的
  doorstop_config。冲突一律拦下说明，不叠装第二套加载器。
- 安装：只吃本地已下载的官方 zip（下载本身不在本模块），校验条目
  （路径穿越/符号链接/重复条目/包内布局特征），逐文件走
  ``core.safety.guarded_write``（覆盖前备份+哈希校验），全程记清单
  （新建/覆盖+备份路径/原样相同），失败回滚。卸载按清单走
  ``core.safety.recycle``（软删进隔离区）并恢复被覆盖的原文件；
  安装后被用户改过的文件不删、如实报告保留。

未验（Windows 真机）：Doorstop 真加载、XUnity 真出中文、配置路径
``BepInEx/config/AutoTranslatorConfig.ini`` 在目标版本的确切形态、
杀软隔离 winhttp.dll 的提示。配置只生成/合并 [Service]/[General]
两节的键，不覆盖用户其它设置。
"""

from __future__ import annotations

import hashlib
import json
import re
import struct
import time
import zipfile
from pathlib import Path

from gg_agent.core.safety import (
    Backup,
    guarded_write,
    recycle,
    remove_empty_tree,
    rollback,
    sha256_file,
)

CONFIG_RELATIVE_PATH = "BepInEx/config/AutoTranslatorConfig.ini"
MANIFEST_NAME = "xunity-install-manifest.json"

_BEPINEX_RELEASES = "https://github.com/BepInEx/BepInEx/releases"
_BEPINEX_BE_BUILDS = "https://builds.bepinex.dev/projects/bepinex_be"
_XUNITY_RELEASES = "https://github.com/bbepis/XUnity.AutoTranslator/releases"

# 主 exe 候选里要排除的 Unity 附属程序（不是游戏本体）
_NON_GAME_EXES = {
    "unitycrashhandler32.exe",
    "unitycrashhandler64.exe",
    "crashhandler.exe",
    "setupreipatcherandautotranslator.exe",
}

_PE_MACHINES = {0x014C: ("x86", 32), 0x8664: ("x64", 64), 0xAA64: ("arm64", 64)}


class XunityError(RuntimeError):
    """判定/安装被拦下。code 供 GUI 分流，message 给人看。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _pe_arch(path: Path) -> tuple[str, int | None]:
    """只读 PE 头的 machine 字段判位数；读不出回 unknown，不猜。"""
    try:
        with path.open("rb") as fh:
            head = fh.read(0x40)
            if len(head) < 0x40 or head[:2] != b"MZ":
                return "unknown", None
            (pe_off,) = struct.unpack_from("<I", head, 0x3C)
            fh.seek(pe_off)
            sig = fh.read(6)
            if len(sig) < 6 or sig[:4] != b"PE\x00\x00":
                return "unknown", None
            (machine,) = struct.unpack_from("<H", sig, 4)
    except OSError:
        return "unknown", None
    return _PE_MACHINES.get(machine, ("unknown", None))


def _data_dirs(root: Path) -> list[Path]:
    return (
        sorted(
            (p for p in root.iterdir() if p.is_dir() and p.name.lower().endswith("_data")),
            key=lambda p: p.name.lower(),
        )
        if root.is_dir()
        else []
    )


def _main_exe(root: Path, data_dirs: list[Path]) -> Path | None:
    """主 exe：优先与 <游戏>_Data 同名的 exe，其次根目录唯一候选。"""
    exes = (
        [
            p
            for p in root.iterdir()
            if p.is_file() and p.suffix.lower() == ".exe" and p.name.lower() not in _NON_GAME_EXES
        ]
        if root.is_dir()
        else []
    )
    stems = {d.name[: -len("_Data")].lower() for d in data_dirs}
    for exe in exes:
        if exe.stem.lower() in stems:
            return exe
    return exes[0] if len(exes) == 1 else None


def _existing_loader(root: Path) -> dict:
    """已有加载器/插件形态。只认特征文件，认不出不冒充。"""
    core = root / "BepInEx" / "core"
    generation = ""
    variant = ""
    if (core / "BepInEx.Unity.IL2CPP.dll").is_file():
        generation, variant = "6", "il2cpp"
    elif (core / "BepInEx.Unity.Mono.dll").is_file():
        generation, variant = "6", "mono"
    elif (core / "BepInEx.dll").is_file():
        generation, variant = "5", "mono"
    xunity = (root / "BepInEx" / "plugins" / "XUnity.AutoTranslator").is_dir() and any(
        (root / "BepInEx" / "plugins" / "XUnity.AutoTranslator").glob(
            "XUnity.AutoTranslator.Plugin*.dll"
        )
    )
    doorstop_enabled: bool | None = None
    cfg = root / "doorstop_config.ini"
    if cfg.is_file():
        try:
            text = cfg.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        m = re.search(r"(?im)^\s*enabled\s*=\s*(\S+)", text)
        if m:
            doorstop_enabled = m.group(1).strip().lower() in ("true", "1", "yes")
    return {
        "bepinex_generation": generation,
        "bepinex_variant": variant,
        "bepinex_dir": (root / "BepInEx").is_dir(),
        "xunity_installed": bool(xunity),
        "reipatcher": (root / "ReiPatcher").is_dir()
        or (root / "SetupReiPatcherAndAutoTranslator.exe").is_file(),
        "melonloader": (root / "MelonLoader").is_dir(),
        "winhttp_dll": (root / "winhttp.dll").is_file(),
        "doorstop_config": cfg.is_file(),
        "doorstop_enabled": doorstop_enabled,
    }


def inspect_unity_game(game_dir: str | Path) -> dict:
    """Unity 游戏目录判定：是不是 Unity、Mono/IL2CPP、位数、已有加载器。

    纯只读。evidence 列命中的特征文件，blockers 是「装了也会静默失败
    或叠装冲突」必须先解决的项，warnings 是能装但要知道的事。
    """
    root = Path(game_dir)
    evidence: list[str] = []
    blockers: list[str] = []
    warnings: list[str] = []
    if not root.is_dir():
        return {
            "is_unity": False,
            "backend": "unknown",
            "arch": "unknown",
            "bits": None,
            "main_exe": "",
            "data_dir": "",
            "evidence": [],
            "existing": _existing_loader(root),
            "blockers": ["游戏目录不存在或不是目录"],
            "warnings": [],
        }
    data_dirs = _data_dirs(root)
    exe = _main_exe(root, data_dirs)
    arch, bits = _pe_arch(exe) if exe else ("unknown", None)

    unity_player = (root / "UnityPlayer.dll").is_file()
    if unity_player:
        evidence.append("UnityPlayer.dll")
    for d in data_dirs:
        for marker in ("globalgamemanagers", "resources.assets", "data.unity3d"):
            if (d / marker).is_file():
                evidence.append(f"{d.name}/{marker}")
                break
    is_unity = unity_player or bool(data_dirs and evidence)

    il2cpp_hits: list[str] = []
    mono_hits: list[str] = []
    if (root / "GameAssembly.dll").is_file():
        il2cpp_hits.append("GameAssembly.dll")
    for d in data_dirs:
        if (d / "il2cpp_data").is_dir():
            il2cpp_hits.append(f"{d.name}/il2cpp_data")
        managed = d / "Managed"
        if (managed / "Assembly-CSharp.dll").is_file():
            mono_hits.append(f"{d.name}/Managed/Assembly-CSharp.dll")
        elif (managed / "UnityEngine.dll").is_file():
            mono_hits.append(f"{d.name}/Managed/UnityEngine.dll")
    if (root / "MonoBleedingEdge").is_dir():
        mono_hits.append("MonoBleedingEdge")
    evidence.extend(il2cpp_hits + mono_hits)

    if il2cpp_hits and mono_hits:
        backend = "conflict"
        blockers.append(
            "同时有 IL2CPP 与 Mono 特征（"
            + "、".join(il2cpp_hits + mono_hits)
            + "），多半是旧版本残留或拼凑目录；选错包会静默不加载，先清理残留再装"
        )
    elif il2cpp_hits:
        backend = "il2cpp"
    elif mono_hits:
        backend = "mono"
    else:
        backend = "unknown"
        if is_unity:
            blockers.append(
                "认出 Unity 但分不清 Mono/IL2CPP（无 GameAssembly.dll/il2cpp_data，"
                "也无 Managed/Assembly-CSharp.dll），不猜后端、不选包"
            )
    if not is_unity:
        blockers.append("没认出 Unity 特征（无 UnityPlayer.dll 与 <游戏>_Data），不装 XUnity")
    if is_unity and exe is None:
        blockers.append(
            "找不到确定的游戏主 exe（根目录多个 exe 且与 _Data 目录对不上），位数无从判定"
        )
    if is_unity and exe is not None and arch == "unknown":
        blockers.append(f"主 exe {exe.name} 的 PE 位数读不出，不猜 x86/x64 包")
    if arch == "arm64":
        blockers.append("主 exe 是 arm64，BepInEx/XUnity 无对应 Windows 包，不装")

    existing = _existing_loader(root)
    if existing["reipatcher"]:
        blockers.append("已装 ReiPatcher 版 XUnity，与 BepInEx 版叠装会互相冲突；先卸载 ReiPatcher")
    if existing["melonloader"]:
        blockers.append("已装 MelonLoader，不再叠装 BepInEx；如需 XUnity 请走 MelonLoader 版包")
    if existing["winhttp_dll"] and not existing["bepinex_dir"]:
        blockers.append(
            "根目录已有 winhttp.dll 但无 BepInEx 目录，来历不明（可能是别的注入器/汉化补丁），"
            "覆盖它可能弄坏现有汉化，先确认来源"
        )
    if existing["doorstop_enabled"] is False:
        warnings.append("doorstop_config.ini 里 enabled=false，BepInEx 当前被禁用，装完也不会加载")
    gen, variant = existing["bepinex_generation"], existing["bepinex_variant"]
    if gen and backend in ("mono", "il2cpp"):
        want = ("5", "mono") if backend == "mono" else ("6", "il2cpp")
        if (gen, variant) != want:
            blockers.append(
                f"已有 BepInEx {gen}（{variant}）与本游戏后端 {backend} 不匹配"
                f"（需要 BepInEx {want[0]} {want[1]}），叠装/覆盖会静默失败，先卸载旧的"
            )
    return {
        "is_unity": is_unity,
        "backend": backend,
        "arch": arch,
        "bits": bits,
        "main_exe": exe.name if exe else "",
        "data_dir": data_dirs[0].name if data_dirs else "",
        "evidence": evidence,
        "existing": existing,
        "blockers": blockers,
        "warnings": warnings,
    }


def build_xunity_config(
    *, endpoint: str = "GoogleTranslate", language: str = "zh-CN", from_language: str = "ja"
) -> str:
    """XUnity 配置模板（[Service]/[General] 两节，键名对齐上游 README）。

    只写这两节：其余节由插件首次启动生成，预写整份默认配置会随上游
    版本漂移。endpoint 默认 GoogleTranslate 是上游默认端点（联网翻译，
    界面须明说文本会发到该服务）；本地/自备端点等真机验证后再接。
    """
    return (
        "[Service]\n"
        f"Endpoint={endpoint}\n"
        "FallbackEndpoint=\n"
        "\n"
        "[General]\n"
        f"Language={language}\n"
        f"FromLanguage={from_language}\n"
    )


def merge_xunity_config(
    existing_text: str,
    *,
    endpoint: str = "GoogleTranslate",
    language: str = "zh-CN",
    from_language: str = "ja",
) -> str:
    """把目标键合并进已有 AutoTranslatorConfig.ini，保留其它节/键/注释。

    逐行处理：命中的节内同名键就地改值（保留行尾注释），缺的键补在
    节末，缺的节补在文件末。重复键只改第一处，其余原样保留并由
    调用方在真机核对——不静默删用户配置。
    """
    wanted = {
        "service": [("Endpoint", endpoint), ("FallbackEndpoint", None)],
        "general": [("Language", language), ("FromLanguage", from_language)],
    }
    # FallbackEndpoint 只在缺失时补空值，已有值不动
    lines = existing_text.splitlines()
    out: list[str] = []
    section = ""
    seen: set[tuple[str, str]] = set()
    sections_seen: set[str] = set()

    def flush_missing(sec: str) -> None:
        for key, value in wanted.get(sec, []):
            if (sec, key.lower()) not in seen:
                out.append(f"{key}={value or ''}")
                seen.add((sec, key.lower()))

    for line in lines:
        m = re.match(r"^\s*\[([^\]]+)\]\s*(;.*)?$", line)
        if m:
            flush_missing(section)
            section = m.group(1).strip().lower()
            sections_seen.add(section)
            out.append(line)
            continue
        km = re.match(r"^(\s*)([A-Za-z0-9_]+)(\s*=\s*)([^;]*?)(\s*;.*)?$", line)
        if km and section in wanted:
            key = km.group(2)
            for want_key, want_value in wanted[section]:
                if key.lower() == want_key.lower() and (section, key.lower()) not in seen:
                    seen.add((section, key.lower()))
                    if want_value is None:
                        out.append(line)
                    else:
                        out.append(f"{key}={want_value}{km.group(5) or ''}")
                    break
            else:
                out.append(line)
            continue
        out.append(line)
    flush_missing(section)
    for sec, keys in wanted.items():
        if sec not in sections_seen:
            if out and out[-1].strip():
                out.append("")
            out.append(f"[{sec.capitalize()}]")
            for key, value in keys:
                out.append(f"{key}={value or ''}")
    return "\n".join(out) + "\n"


def plan_xunity_install(
    game_dir: str | Path,
    *,
    endpoint: str = "GoogleTranslate",
    language: str = "zh-CN",
    from_language: str = "ja",
) -> dict:
    """安装计划：判定结论 + 要下的官方包 + 配置 + 步骤。不写任何文件。

    status: ready（可下包安装）/ already_installed / blocked（blockers
    说明原因）/ not_unity。包只给官方来源与包名形态，不钉版本/哈希，
    下载后校验哈希在 steps 里明说。
    """
    info = inspect_unity_game(game_dir)
    existing = info["existing"]
    packages: list[dict] = []
    steps: list[str] = []
    if not info["is_unity"]:
        status = "not_unity"
    elif existing["xunity_installed"] and not info["blockers"]:
        status = "already_installed"
        steps.append("已检测到 XUnity.AutoTranslator 插件，不重复安装；如需重装先按清单卸载")
    elif info["blockers"]:
        status = "blocked"
    else:
        status = "ready"
        arch = info["arch"]
        if not existing["bepinex_generation"]:
            if info["backend"] == "mono":
                packages.append(
                    {
                        "name": "BepInEx 5（Mono）",
                        "asset_pattern": f"BepInEx_win_{arch}_5.x.zip",
                        "source_url": _BEPINEX_RELEASES,
                        "license": "LGPL-2.1",
                    }
                )
            else:
                packages.append(
                    {
                        "name": "BepInEx 6（Unity.IL2CPP bleeding-edge）",
                        "asset_pattern": f"BepInEx-Unity.IL2CPP-win-{arch}-6.0.0-be.*.zip",
                        "source_url": _BEPINEX_BE_BUILDS,
                        "license": "LGPL-2.1",
                    }
                )
        packages.append(
            {
                "name": "XUnity.AutoTranslator",
                "asset_pattern": (
                    "XUnity.AutoTranslator-BepInEx-{VERSION}.zip"
                    if info["backend"] == "mono"
                    else "XUnity.AutoTranslator-BepInEx-IL2CPP-{VERSION}.zip"
                ),
                "source_url": _XUNITY_RELEASES,
                "license": "MIT",
            }
        )
        steps = [
            "从官方来源下载上列包（不随 GG-Agent 分发），下载后核对发布页哈希再安装",
            "安装前备份将被覆盖的文件，逐文件校验 SHA256，记安装清单供一键卸载",
            f"写/合并翻译配置 {CONFIG_RELATIVE_PATH}（Endpoint={endpoint}，"
            f"{from_language}→{language}；该端点联网翻译，文本会发到对应服务）",
            "启动游戏一次让 BepInEx/XUnity 生成配置与日志；无 LogOutput.log 多半是"
            "Doorstop 被杀软隔离或位数不对（Windows 真机确认）",
        ]
    return {
        "status": status,
        "inspection": info,
        "packages": packages,
        "config_path": CONFIG_RELATIVE_PATH,
        "config_preview": build_xunity_config(
            endpoint=endpoint, language=language, from_language=from_language
        ),
        "steps": steps,
        "blockers": info["blockers"],
        "warnings": info["warnings"],
        "detail": (
            "判定与选包已就绪，下载与真游戏出中文待 Windows 真机验证"
            if status == "ready"
            else "见 blockers/steps"
        ),
    }


def _zip_entries(zip_path: Path, kind: str) -> list[tuple[str, bytes]]:
    """读官方包 zip 并校验布局，返回 [(相对路径, 内容)]。

    拒绝：路径穿越/绝对路径/符号链接/大小写重复条目/布局特征对不上
    （下错包时在这里拦下，而不是装进游戏目录才静默失败）。单层包装
    目录（解压工具常见的多套一层）自动剥掉。
    """
    try:
        zf = zipfile.ZipFile(zip_path)
    except (OSError, zipfile.BadZipFile) as e:
        raise XunityError("bad_archive", f"{kind} 包打不开：{e}") from e
    raw: list[tuple[str, zipfile.ZipInfo]] = []
    for info in zf.infolist():
        name = info.filename.replace("\\", "/")
        if name.endswith("/"):
            continue
        parts = [p for p in name.split("/") if p not in ("", ".")]
        if name.startswith("/") or ".." in parts or re.match(r"^[A-Za-z]:", name):
            raise XunityError("unsafe_archive", f"{kind} 包含不安全路径条目：{info.filename}")
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise XunityError("unsafe_archive", f"{kind} 包含符号链接条目：{info.filename}")
        if info.flag_bits & 0x1:
            raise XunityError("bad_archive", f"{kind} 包是加密 zip，官方包不加密，先确认来源")
        raw.append(("/".join(parts), info))
    if not raw:
        raise XunityError("bad_archive", f"{kind} 包是空的")
    # 单层包装目录剥离：所有条目同属一个顶层目录且剥掉后布局成立才剥
    tops = {name.split("/")[0] for name, _ in raw}
    if len(tops) == 1 and all("/" in name for name, _ in raw):
        stripped = [(name.split("/", 1)[1], info) for name, info in raw]
        if _layout_ok([n for n, _ in stripped], kind):
            raw = stripped
    names = [n for n, _ in raw]
    if len({n.lower() for n in names}) != len(names):
        raise XunityError("bad_archive", f"{kind} 包含大小写重复条目，Windows 上会互相覆盖")
    if not _layout_ok(names, kind):
        want = (
            "winhttp.dll + doorstop_config.ini + BepInEx/core/"
            if kind == "bepinex"
            else "BepInEx/plugins/XUnity.AutoTranslator/ 下的插件 DLL"
        )
        raise XunityError(
            "wrong_package", f"{kind} 包布局对不上（应含 {want}），可能下错了包，未写入任何文件"
        )
    return [(name, zf.read(info)) for name, info in raw]


def _layout_ok(names: list[str], kind: str) -> bool:
    lower = [n.lower() for n in names]
    if kind == "bepinex":
        return (
            "winhttp.dll" in lower
            and "doorstop_config.ini" in lower
            and any(n.startswith("bepinex/core/") and n.endswith(".dll") for n in lower)
        )
    return any(
        n.startswith("bepinex/plugins/xunity.autotranslator/")
        and n.rsplit("/", 1)[-1].startswith("xunity.autotranslator.plugin")
        and n.endswith(".dll")
        for n in lower
    )


def install_xunity_packages(
    game_dir: str | Path,
    *,
    bepinex_zip: str | Path | None = None,
    xunity_zip: str | Path | None = None,
    backup_dir: str | Path,
    quarantine_dir: str | Path,
    endpoint: str = "GoogleTranslate",
    language: str = "zh-CN",
    from_language: str = "ja",
) -> dict:
    """把本地官方包安全装进游戏目录，返回安装清单（含清单文件路径）。

    前置：计划 status 必须 ready；缺包/下错包/判定冲突都在写文件前拦下。
    覆盖已有文件走 guarded_write 备份；任一步失败回滚已写文件。
    清单写 backup_dir，供 uninstall_xunity 按清单干净卸载。
    """
    root = Path(game_dir)
    plan = plan_xunity_install(
        root, endpoint=endpoint, language=language, from_language=from_language
    )
    if plan["status"] != "ready":
        raise XunityError(
            f"plan_{plan['status']}",
            "当前状态不能安装：" + ("；".join(plan["blockers"]) or plan["status"]),
        )
    need_bepinex = any(p["name"].startswith("BepInEx") for p in plan["packages"])
    if need_bepinex and not bepinex_zip:
        raise XunityError("missing_package", "还缺 BepInEx 包，先按计划从官方来源下载")
    if not xunity_zip:
        raise XunityError(
            "missing_package", "还缺 XUnity.AutoTranslator 包，先按计划从官方来源下载"
        )
    entries: list[tuple[str, bytes]] = []
    if need_bepinex:
        entries += _zip_entries(Path(bepinex_zip), "bepinex")  # type: ignore[arg-type]
    entries += _zip_entries(Path(xunity_zip), "xunity")
    # 配置：已有则合并保留用户设置，没有则写模板
    config_target = root / CONFIG_RELATIVE_PATH
    if config_target.is_file():
        config_text = merge_xunity_config(
            config_target.read_text(encoding="utf-8", errors="replace"),
            endpoint=endpoint,
            language=language,
            from_language=from_language,
        )
    else:
        config_text = build_xunity_config(
            endpoint=endpoint, language=language, from_language=from_language
        )
    entries = [(n, d) for n, d in entries if n.lower() != CONFIG_RELATIVE_PATH.lower()]
    entries.append((CONFIG_RELATIVE_PATH, config_text.encode()))

    backup_root = Path(backup_dir)
    records: list[dict] = []
    created_dirs: set[str] = set()
    try:
        for rel, data in entries:
            target = root / rel
            digest = hashlib.sha256(data).hexdigest()
            parent = target.parent
            while parent != root and not parent.exists():
                created_dirs.add(parent.relative_to(root).as_posix())
                parent = parent.parent
            if target.is_file() and sha256_file(target) == digest:
                records.append({"path": rel, "action": "identical", "sha256": digest})
                continue
            existed = target.is_file()
            bak = guarded_write(target, data, backup_root)
            records.append(
                {
                    "path": rel,
                    "action": "overwritten" if existed else "created",
                    "sha256": digest,
                    "backup_path": str(bak.backup_path) if bak else "",
                    "original_sha256": bak.sha256 if bak else "",
                }
            )
    except Exception:
        _rollback_records(root, records, Path(quarantine_dir))
        raise
    manifest = {
        "version": 1,
        "game_dir": str(root),
        "backend": plan["inspection"]["backend"],
        "arch": plan["inspection"]["arch"],
        "installed_at": time.time(),
        "files": records,
        "created_dirs": sorted(created_dirs, key=lambda p: -p.count("/")),
    }
    backup_root.mkdir(parents=True, exist_ok=True)
    manifest_path = backup_root / MANIFEST_NAME
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return {**manifest, "manifest_path": str(manifest_path)}


def _rollback_records(root: Path, records: list[dict], quarantine_dir: Path) -> None:
    for rec in reversed(records):
        target = root / rec["path"]
        if rec["action"] == "created" and target.is_file():
            recycle(target, quarantine_dir)
        elif rec["action"] == "overwritten" and rec.get("backup_path"):
            rollback(
                Backup(
                    original=target,
                    backup_path=Path(rec["backup_path"]),
                    sha256=rec["original_sha256"],
                )
            )


def uninstall_xunity(manifest_path: str | Path, *, quarantine_dir: str | Path) -> dict:
    """按安装清单卸载：新建文件软删进隔离区，覆盖文件恢复原版。

    安装后被用户改过的新建文件不删（保留并报告）；identical（装前
    就有且内容相同）不动。目录与装前一致靠清单，不靠猜文件名。
    """
    mp = Path(manifest_path)
    try:
        manifest = json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise XunityError("bad_manifest", f"安装清单读不了：{e}") from e
    root = Path(str(manifest.get("game_dir") or ""))
    if not root.is_dir():
        raise XunityError("bad_manifest", "清单里的游戏目录不存在，无法卸载")
    removed: list[str] = []
    restored: list[str] = []
    kept: list[dict] = []
    for rec in reversed(manifest.get("files") or []):
        rel = str(rec.get("path") or "")
        target = root / rel
        # 清单被篡改时不许越出游戏目录
        if not rel or ".." in Path(rel).parts or Path(rel).is_absolute():
            kept.append({"path": rel, "reason": "清单路径不安全，跳过"})
            continue
        action = rec.get("action")
        if action == "identical":
            continue
        if action == "created":
            if not target.is_file():
                continue
            if sha256_file(target) != rec.get("sha256"):
                kept.append({"path": rel, "reason": "安装后被改过，保留不删"})
                continue
            recycle(target, Path(quarantine_dir))
            removed.append(rel)
        elif action == "overwritten":
            backup_path = Path(str(rec.get("backup_path") or ""))
            if not backup_path.is_file():
                kept.append({"path": rel, "reason": "原文件备份不在了，保留当前文件"})
                continue
            if target.is_file():
                recycle(target, Path(quarantine_dir))  # 当前版进隔离区，不真删
            rollback(
                Backup(
                    original=target,
                    backup_path=backup_path,
                    sha256=str(rec.get("original_sha256") or ""),
                )
            )
            restored.append(rel)
    for rel_dir in manifest.get("created_dirs") or []:
        if ".." not in Path(rel_dir).parts and not Path(rel_dir).is_absolute():
            remove_empty_tree(root / rel_dir)
    return {
        "game_dir": str(root),
        "removed": removed,
        "restored": restored,
        "kept": kept,
        "detail": "卸载完成；删除的文件在隔离区保留期内可恢复",
    }
