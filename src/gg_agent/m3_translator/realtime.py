"""路线C：游戏内实时翻译（Day 12）。

引擎自动检测（文件特征 → 引擎类型）→ LunaTranslator 配置模板 →
Ollama 本地翻译后端 → 一键启动（拉起游戏 + Luna 外部进程）。
"""

from __future__ import annotations

import json
import subprocess
import urllib.request
from pathlib import Path

# 引擎特征：文件名片段 → 引擎类型（顺序即优先级）
ENGINE_MARKERS = [
    ("unityplayer.dll", "unity"),
    (".rpa", "renpy"),
    ("game.rgss3a", "rpgmaker"),
    ("data.xp3", "kirikiri"),
    ("krkr.exe", "kirikiri"),
    ("game.exe", "rpgmaker"),  # 兜底：RPG Maker 默认主程序名
]


def detect_engine(game_dir: str | Path) -> str:
    """扫描游戏目录文件特征判断引擎类型；认不出返回 unknown。"""
    root = Path(game_dir)
    names = {f.name.lower() for f in root.rglob("*") if f.is_file()}
    if "unityplayer.dll" in names:
        return "unity"
    if any(n.endswith(".rpa") for n in names):
        return "renpy"
    if any(n.endswith((".rgss3a", ".rgss2a", ".rgssa")) for n in names) or "rpg_core.js" in names:
        return "rpgmaker"  # VX Ace 及以前看封包，MV/MZ 看 rpg_core.js
    if any(n.endswith(".xp3") for n in names):
        return "kirikiri"  # 封包不一定叫 data.xp3（arc.xp3 等）
    # 不拿 Game.exe 当兜底：Wolf/自制引擎/改名游戏全会被误判成 rpgmaker，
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
    with urllib.request.urlopen(req, timeout=timeout) as r:
        out = json.load(r)
    return out.get("response", "").strip()


def launch_oneclick(
    game_exe: str | Path,
    luna_exe: str | Path,
    *,
    config_dir: str | Path,
    engine: str | None = None,
    spawner=subprocess.Popen,
) -> tuple[subprocess.Popen, subprocess.Popen]:
    """一键启动：先拉起游戏，再拉起 LunaTranslator（外部进程，分离进程组）。"""
    for exe, what in ((game_exe, "游戏"), (luna_exe, "LunaTranslator")):
        if not Path(exe).exists():
            raise FileNotFoundError(f"{what} 程序不存在: {exe}")
    Path(config_dir).mkdir(parents=True, exist_ok=True)
    engine = engine or detect_engine(Path(game_exe).parent)
    cfg = build_luna_config(engine)
    (Path(config_dir) / "luna_ggagent.json").write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    game = spawner([str(game_exe)], cwd=str(Path(game_exe).parent))
    luna = spawner([str(luna_exe), str(Path(config_dir) / "luna_ggagent.json")])
    return game, luna
