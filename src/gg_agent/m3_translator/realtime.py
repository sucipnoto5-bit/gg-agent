"""路线C：游戏内实时翻译（Day 12）。

引擎自动检测（文件特征 → 引擎类型）→ LunaTranslator 配置模板 →
Ollama 本地翻译后端 → 一键启动（拉起游戏 + Luna 外部进程）。
"""

from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

# 引擎特征（顺序即优先级）。只收强特征：单独的 Game.exe、.arc、.pack、
# .int、.pfs 这类多引擎共用名不判——unknown 走 Luna 自动 HOOK，
# 比错判成某引擎再套错专用码强。共用扩展名靠文件头魔数区分（见下）。
ENGINE_MARKERS = [
    ("unityplayer.dll", "unity"),
    ("tyrano/tyrano.js", "tyranoscript"),
    (".rpa", "renpy"),
    ("rpg_core.js", "rpgmaker"),
    ("rmmz_core.js", "rpgmaker"),
    ("scene.pck+gameexe.dat", "siglus"),
    ("rio.arc", "advhd"),
    ("sysprg.arc", "bgi"),
    ("majiro.env", "majiro"),
    (".cst", "catsystem"),
    ("root.pfs", "artemis"),
    (".ypf", "yuris"),
    ("nscript.dat", "nscripter"),
    (".wolf", "wolf_rpg"),
    (".lpb/.lsb", "livemaker"),
    (".xp3", "kirikiri"),
]

# 共用扩展名 → (魔数前缀, 引擎)。只读文件头 64 字节、只查候选扩展名，
# 且每类最多查 32 个文件，避免大目录全量读盘。
_MAGIC_MARKERS = [
    (".arc", b"MajiroArcV", "majiro"),
    (".mjo", b"MajiroObj", "majiro"),
    (".int", b"KIF", "catsystem"),
    (".cst", b"CatScene", "catsystem"),
    (".pfs", b"pf6", "artemis"),
    (".pfs", b"pf8", "artemis"),
    (".pack", b"PackFile", "qlie"),
    (".pack", b"FilePackVer", "qlie"),
    (".ypf", b"YPF", "yuris"),
]


def _has_magic(files: list[Path], suffix: str, magic: bytes) -> bool:
    # 不设个数上限：detect_engine 已全量 rglob，候选文件各读 64 字节
    # 成本远低于遍历本身；设上限会静默漏判（#199）。
    for f in files:
        if f.suffix.lower() != suffix:
            continue
        try:
            with f.open("rb") as fh:
                if fh.read(64).startswith(magic):
                    return True
        except OSError:
            continue
    return False


def detect_engine(game_dir: str | Path) -> str:
    """扫描游戏目录文件特征判断引擎类型；认不出返回 unknown。

    路径感知：Tyrano 与吉里吉里都用 data/scenario/*.ks +
    data/system/Config.tjs，靠 tyrano/ 目录区分；Wolf 未加密版靠
    Data/BasicData + Data/MapData 双目录；RPG Maker MZ 的核心是
    rmmz_core.js（MV 是 rpg_core.js），旧版只认 MV 会漏 MZ。
    Kirikiri2/Z 与旧吉里吉里同为 .xp3，静态分不开，统一报 kirikiri，
    版本细分等 Windows 真机样本（见引擎矩阵 issue）。
    """
    root = Path(game_dir)
    if not root.is_dir():
        return "unknown"
    # backup 类目录与 .bak 文件是旧副本，不是当前游戏本体：不参与判定，
    # 否则 backup/UnityPlayer.dll 会抢判主目录的 Ren'Py（#199）。
    # patch 目录不排除——合法补丁资源常放那里。
    files = [
        f
        for f in root.rglob("*")
        if f.is_file()
        and not f.name.lower().endswith(".bak")
        and not {"backup", "backups", "bak", "old"}
        & {part.lower() for part in f.relative_to(root).parts[:-1]}
    ]
    rels = {f.relative_to(root).as_posix().lower() for f in files}
    names = {f.name.lower() for f in files}

    def any_suffix(*suffixes: str) -> bool:
        return any(n.endswith(suffixes) for n in names)

    def any_rel(pred) -> bool:
        return any(pred(r) for r in rels)

    if "unityplayer.dll" in names:
        return "unity"
    # Tyrano 先于吉里吉里：两者脚本布局相同，tyrano/ 是分水岭
    if any_rel(lambda r: r.startswith("tyrano/") or "/tyrano/" in r) and (
        "tyrano.js" in names or "libs.js" in names or any_suffix(".ks")
    ):
        return "tyranoscript"
    if any_suffix(".rpa", ".rpy", ".rpyc"):
        return "renpy"
    if (
        any_suffix(".rgss3a", ".rgss2a", ".rgssad", ".rgssa")
        or "rpg_core.js" in names
        or "rmmz_core.js" in names
        or "game.rmmzproject" in names
        or "game.rpgproject" in names
    ):
        return "rpgmaker"
    if "siglusengine.exe" in names or {"scene.pck", "gameexe.dat"} <= names:
        return "siglus"
    # 裸 .ws2 只是弱证据（脚本残留/同名文件都可能），不单独判 advhd
    if "rio.arc" in names or "advhd.exe" in names or "advhd.dll" in names:
        return "advhd"
    if "bgi.exe" in names or any(n.startswith("sysprg") and n.endswith(".arc") for n in names):
        return "bgi"
    if "majiro.env" in names or any_suffix(".mjo"):
        return "majiro"
    # .cst 靠 CatScene 魔数（见 _MAGIC_MARKERS），裸后缀不判
    if any(n == "root.pfs" or (n.startswith("root.pfs.") and n[9:].isdigit()) for n in names) or (
        any_suffix(".ast") and "system.ini" in names
    ):
        return "artemis"
    # .ypf 靠 YPF 魔数（见 _MAGIC_MARKERS），裸后缀不判
    if any_suffix(".ybn"):
        return "yuris"
    if (
        "nscript.dat" in names
        or "nscr_sec.dat" in names
        or "arc.nsa" in names
        or "arc.sar" in names
        or any_suffix(".ns2")
    ):
        return "nscripter"
    if any_suffix(".wolf") or (
        any_rel(lambda r: "/basicdata/" in f"/{r}") and any_rel(lambda r: "/mapdata/" in f"/{r}")
    ):
        return "wolf_rpg"
    if any_suffix(".lpb", ".lsb"):
        return "livemaker"
    # 共用扩展名靠魔数；查不到魔数就不猜（.arc 可能是 BGI/AdvHD/Majiro）
    for suffix, magic, engine in _MAGIC_MARKERS:
        if _has_magic(files, suffix, magic):
            return engine
    if (
        any_suffix(".xp3")
        or "startup.tjs" in names
        or any(n.startswith("krkr") and n.endswith(".exe") for n in names)
    ):
        return "kirikiri"
    # 松散 KAG 脚本（无 xp3、无 tyrano/）：data/scenario/*.ks + Config.tjs
    if any_rel(lambda r: "/scenario/" in f"/{r}" and r.endswith(".ks")) and "config.tjs" in names:
        return "kirikiri"
    # 不拿 Game.exe 当兜底：自制引擎/改名游戏全会被误判，
    # unknown 让上层走自动 HOOK，比错的专用码强。
    return "unknown"


# LunaTranslator 对不同引擎的 HOOK 策略模板（嵌入引擎码/特殊码）
LUNA_HOOK_TEMPLATE = {
    "unity": {"mode": "embed", "special_code": "LUNA-UNITY-IL2CPP"},
    "rpgmaker": {"mode": "hook", "special_code": "LUNA-RPGMAKER"},
    "kirikiri": {"mode": "hook", "special_code": "LUNA-KRKR"},
    "renpy": {"mode": "hook", "special_code": "LUNA-RENPY"},
    "unknown": {"mode": "hook", "special_code": "LUNA-AUTO"},
}


def _realtime_prompt() -> str:
    from gg_agent import prompt_pack

    return prompt_pack.load_prompt("translate_realtime")["text"]


def build_luna_config(
    engine: str,
    *,
    ollama_model: str = "qwen2.5:7b",
    ollama_host: str = "http://127.0.0.1:11434",
    prompt_template: str | None = None,
) -> dict:
    """生成 LunaTranslator 真实格式的配置片段（对齐上游 chatgpt-3rd-party schema）。

    返回值里：
    - fanyi_entry：config.json 的 fanyi[fanyi_uid]（顶层就是 globalconfig，无外层键）
    - translatorsetting_entry：translatorsetting.json 的 [fanyi_uid]，argstype 合并时
      从现有 chatgpt-3rd-party 条目深拷贝；另需把 translator/chatgpt-3rd-party.py
      拷为 copyed/<uid>.py，JSON 本身不足以让 Luna 加载实例（真机验）
    - hook/launch 是 GG-Agent 自用元数据，不写进 Luna 配置

    字段名逐一对齐上游 files/defaultconfig/translatorsetting.json 的
    chatgpt-3rd-party 条目（中文键名是 Luna 自己的 schema，不是打错字）。
    Ollama 走 OpenAI 兼容端点 /v1/chat/completions。
    """
    hook = LUNA_HOOK_TEMPLATE.get(engine, LUNA_HOOK_TEMPLATE["unknown"])
    uid = "ggagent-ollama"
    # 上游 fanyi 是 {uid: entry} 字典，复制实例靠 copyfrom 指回原翻译器
    # （myutils/config.py copyllmapi），type 是类别 "api" 不是翻译器 id。
    # 注意：并入 JSON 还不够，上游复制时还会把 translator/chatgpt-3rd-party.py
    # 拷成 copyed/<uid>.py，模块文件缺了 Luna 加载不到这个实例。
    fanyi_entry = {
        "type": "api",
        "use": True,
        "color": "blue",
        "name": "GG-Agent 本地Ollama",
        "is_gpt_like": True,
        "copyfrom": "chatgpt-3rd-party",
    }
    # args 全键对齐上游 defaultconfig（syncconfig 只补默认条目缺键，
    # 新 uid 不在默认里、不会被补，漏键会在 gptcommon 直取时 KeyError）。
    # argstype 是上游 UI 元数据，合并时从 Luna 现有 chatgpt-3rd-party 条目
    # 深拷贝，不在我们这边复制一份（GPL 且会漂移）。
    translatorsetting_entry = {
        "args": {
            "model": ollama_model,
            "modellistcache": [],
            "附带上下文个数": 0,
            "use_max_completion_tokens": False,
            "API接口地址": f"{ollama_host.rstrip('/')}/v1/chat/completions",
            "SECRET_KEY": "local-ollama",  # Ollama 不校验，但 Luna 要求非空
            "使用自定义promt": True,
            # 提示词包可编辑模板（#198）；{srclang}/{tgtlang} 由 Luna 替换
            "自定义promt": prompt_template or _realtime_prompt(),
            "流式输出": True,
            "max_tokens": 1024,
            "Temperature": 0,
            "Temperature.use": True,
            "top_p": 0.3,
            "top_p_use": True,
            "frequency_penalty": 0,
            "frequency_penalty_use": False,
            "reasoning_effort": "medium",
            "reasoning_effort_use": False,
            "user_user_prompt": "",
            "use_user_user_prompt": False,
            "s": "",
            "s2": "",
            "prefill": "",
            "prefill_use": False,
            "markdown2html": False,
            "customparams": [],
        }
    }
    return {
        "engine": engine,
        "hook": hook,
        "fanyi_entry": fanyi_entry,
        "fanyi_uid": uid,
        "translatorsetting_entry": translatorsetting_entry,
        "translate": {
            "backend": "ollama",
            "host": ollama_host,
            "model": ollama_model,
            "source_lang": "ja",
            "target_lang": "zh",
        },
        "launch": {"start_game": True, "attach_first": True},
    }


def ollama_translate(
    text: str,
    *,
    model: str = "qwen2.5:7b",
    host: str = "http://127.0.0.1:11434",
    timeout: float = 120,
) -> str:
    """Ollama /api/generate 同步调用（本地后端，红线：文本不出本机）。"""
    req = urllib.request.Request(
        f"{host.rstrip('/')}/api/generate",
        data=json.dumps(
            {
                "model": model,
                "prompt": f"把下面的日文翻译成中文，只输出译文：\n{text}",
                "stream": False,
            }
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            out = json.load(r)
    except urllib.error.HTTPError as e:
        # 错误体带完整响应（CUDA 分配失败等关键词在 body 里，str(e) 只有状态码）
        try:
            body = e.read().decode("utf-8", "replace")[:300]
        except Exception:  # noqa: BLE001
            body = ""
        raise RuntimeError(f"ollama {e.code}: {body}") from e
    return out.get("response", "").strip()


def apply_luna_config(luna_userconfig: str | Path, cfg: dict) -> dict:
    """把 GG-Agent 生成的 Luna 配置真正注入 Luna 的 userconfig（#238）。

    与 build_luna_config 的区别：后者只产出「配置片段预览」，本函数把
    片段写进 Luna 真实读取的文件——config.json 的 fanyi[uid] 与
    translatorsetting.json[uid]，并复制 translator 模块文件（copyfrom
    机制要求，否则 Luna 加载不到实例）。

    红线：只增不删——不动 Luna 现有条目，只新增 ggagent-ollama 一个
    实例；重复调用幂等（覆盖同 uid）。写入前备份原文件（.ggagent.bak）。
    """
    usercfg = Path(luna_userconfig)
    if not usercfg.is_dir():
        raise FileNotFoundError(f"Luna userconfig 目录不存在: {usercfg}")
    cfg_path = usercfg / "config.json"
    ts_path = usercfg / "translatorsetting.json"
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Luna config.json 不存在: {cfg_path}")
    uid = cfg["fanyi_uid"]
    report: dict = {"injected": uid, "files": [], "backup": [], "errors": []}

    # 1) 备份
    for p in (cfg_path, ts_path):
        if p.is_file():
            bak = p.with_suffix(p.suffix + ".ggagent.bak")
            bak.write_bytes(p.read_bytes())
            report["backup"].append(str(bak))

    # 2) config.json 的 fanyi[uid]（use=True 让它成为当前激活引擎）
    try:
        config = json.loads(cfg_path.read_text(encoding="utf-8"))
        fanyi = config.setdefault("fanyi", {})
        entry = dict(cfg["fanyi_entry"])
        entry["use"] = True  # 激活：GG-Agent 实例成为当前翻译引擎
        fanyi[uid] = entry
        # 顶层指针：让 Luna 用这个实例（对齐上游 fix_translate_rank 语义）
        config["fix_translate_rank"] = True
        config["fix_translate_rank_rank"] = [uid]
        cfg_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
        report["files"].append(str(cfg_path))
    except Exception as e:  # noqa: BLE001
        report["errors"].append(f"config.json: {type(e).__name__} {e}")

    # 3) translatorsetting.json[uid]（argstype 从现有 chatgpt-3rd-party 深拷贝）
    try:
        ts = json.loads(ts_path.read_text(encoding="utf-8")) if ts_path.is_file() else {}
        template = ts.get("chatgpt-3rd-party", {})
        entry = dict(cfg["translatorsetting_entry"])
        # argstype 合并：上游 UI 元数据从模板深拷贝，不在我们这边复制（GPL 且漂移）
        if "argstype" in template:
            entry.setdefault("argstype", {})
            merged = dict(template["argstype"])
            merged.update(entry.get("argstype", {}))
            entry["argstype"] = merged
        ts[uid] = entry
        ts_path.write_text(json.dumps(ts, ensure_ascii=False, indent=2), encoding="utf-8")
        report["files"].append(str(ts_path))
    except Exception as e:  # noqa: BLE001
        report["errors"].append(f"translatorsetting.json: {type(e).__name__} {e}")

    # 4) 复制 translator 模块文件（copyfrom 机制要求：Luna 加载实例靠
    #    copyed/<uid>.py 存在，JSON 本身不够——上游 myutils/config.py copyllmapi）。
    #    自解压版 Luna 的 translator 在 LunaTranslator/ 子目录下，多探一层。
    translator_src = None
    for cand in (
        usercfg.parent / "translator" / "chatgpt-3rd-party.py",
        usercfg.parent / "LunaTranslator" / "translator" / "chatgpt-3rd-party.py",
    ):
        if cand.is_file():
            translator_src = cand
            break
    copyed_dir = usercfg.parent / "copyed"
    try:
        if translator_src is not None:
            copyed_dir.mkdir(parents=True, exist_ok=True)
            dst = copyed_dir / f"{uid}.py"
            dst.write_bytes(translator_src.read_bytes())
            report["files"].append(str(dst))
        else:
            report["errors"].append("translator 模块源不存在（Luna 可能加载不到实例）")
    except Exception as e:  # noqa: BLE001
        report["errors"].append(f"copyed: {type(e).__name__} {e}")

    return report


def launch_oneclick(
    game_exe: str | Path,
    luna_exe: str | Path,
    *,
    config_dir: str | Path,
    luna_userconfig: str | Path | None = None,
    engine: str | None = None,
    ollama_model: str = "qwen2.5:7b",
    spawner=subprocess.Popen,
) -> tuple[subprocess.Popen, subprocess.Popen, dict]:
    """一键启动（#238 AI 代操作）：注入 Luna 配置 → 拉起游戏 → 拉起 Luna。

    luna_userconfig 给了就把配置真正注入 Luna userconfig（AI 代操作路径），
    否则只写独立 luna_ggagent.json（旧路径，Luna 不读）。
    ollama_model 用用户在翻译设置里配的模型（6GB 卡跑不动 7b 时用 3b）。
    返回 (game, luna, inject_report)。
    """
    for exe, what in ((game_exe, "游戏"), (luna_exe, "LunaTranslator")):
        if not Path(exe).exists():
            raise FileNotFoundError(f"{what} 程序不存在: {exe}")
    Path(config_dir).mkdir(parents=True, exist_ok=True)
    engine = engine or detect_engine(Path(game_exe).parent)
    cfg = build_luna_config(engine, ollama_model=ollama_model)
    (Path(config_dir) / "luna_ggagent.json").write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    inject_report: dict = {"injected": None, "note": "未注入（无 luna_userconfig）"}
    if luna_userconfig:
        try:
            inject_report = apply_luna_config(luna_userconfig, cfg)
        except Exception as e:  # noqa: BLE001
            inject_report = {"injected": None, "errors": [f"{type(e).__name__} {e}"]}
    game = spawner([str(game_exe)], cwd=str(Path(game_exe).parent))
    luna = spawner([str(luna_exe)], cwd=str(Path(luna_exe).parent))
    return game, luna, inject_report
